"""Compare the actual request with the proposal, including implicit changes."""
import copy
import unittest

import nmrflow
from plan_protocol import plan_protocol


CANDIDATES = [dict(id="A", input="inputs/A.sdf")]
RESOURCES = dict(cores=4, memory_gb=12, orca_maxcore_mb=2048)
FULL = dict(task_preset="custom", nmr_methods=["NMR_fast", "NMR_acc"],
            modules=dict(coupling=True, ecd=True))


def protocol(options=None, **kwargs):
    return plan_protocol(options or {}, CANDIDATES, RESOURCES, **kwargs)


def changes(result, kind="science"):
    return {row["field"]: (row["before"], row["after"])
            for row in result["changes"] if row["kind"] == kind}


class ProtocolTests(unittest.TestCase):
    def test_aliases_and_method_order(self):
        original = copy.deepcopy(FULL)
        result = protocol(dict(FULL, solvent="CDCl3"))
        self.assertEqual(changes(result), {})
        self.assertEqual(changes(result, "normalization")["task_preset"], ("custom", "full_evidence"))
        self.assertEqual(changes(result, "normalization")["solvent"], ("CDCl3", "chloroform"))
        self.assertEqual(result["config"]["task_preset"], "full_evidence")
        self.assertEqual(changes(protocol(FULL, append_methods=["NMR_fast"])), {})
        self.assertEqual(FULL, original)

    def test_pyridine_changes_only_the_sampling_solvent_model(self):
        result = protocol(dict(solvent="吡啶"))
        self.assertEqual(changes(result), {"sampling_solvation": ("alpb", "none")})
        self.assertEqual(result["config"]["solvent"], "pyridine")
        self.assertEqual(result["config"]["nmr_settings"]["solvent_model"], "CPCM")
        self.assertEqual(result["calibration_sources"]["NMR_fast"]["STS_source"], "DMSO")
        self.assertFalse(changes(protocol(dict(solvent="pyridine", sampling_solvation="none"))))

    def test_recommendation_is_not_the_cli_profile(self):
        result = protocol(FULL, recommend_polyol=True)
        science = changes(result)
        self.assertEqual(science["max_conformers"], (10, 15))
        self.assertEqual(science["opt_solvation"], ("none", "cpcm"))
        self.assertEqual(science["modules.coupling"], (True, False))
        self.assertEqual(science["modules.ecd"], (True, False))
        self.assertEqual(result["config"]["task_preset"], "standard_nmr")
        explicit = protocol(FULL, edits=dict(hbond_profile="polyol"))
        self.assertTrue(explicit["config"]["modules"]["coupling"])
        self.assertTrue(explicit["config"]["modules"]["ecd"])
        kept = protocol(dict(FULL, cap=21, gfn2_energy_window_kcal=7), recommend_polyol=True)
        self.assertEqual(kept["config"]["max_conformers"], 21)
        self.assertEqual(kept["config"]["gfn2_energy_window_kcal"], 7)

    def test_controls_are_compared_independently(self):
        result = protocol(FULL, edits=dict(cap=7, sampling_gfn2_max_frames=150,
                          gfn2_energy_window_kcal=4, sp_freq_window_kcal=2, solvent="water",
                          modules=dict(coupling=False)))
        self.assertTrue(result["config"]["modules"]["ecd"])
        self.assertTrue({"modules.coupling", "max_conformers", "sampling_gfn2_max_frames",
                         "gfn2_energy_window_kcal", "sp_freq_window_kcal", "solvent",
                         "calibration_sources"} <= changes(result).keys())
        with self.assertRaises(ValueError):
            protocol(edits=dict(calibration="unsupported"))

    def test_quick_has_two_different_defaults(self):
        quick = dict(sampling_engine="crest_gfn2_quick")
        implicit = protocol(quick)
        explicit = protocol(quick, edits=dict(sampling_crest_quick=True))
        self.assertEqual(implicit["sampling"], explicit["sampling"])
        self.assertFalse(changes(explicit))
        self.assertNotEqual(nmrflow.calculation_config(implicit["config"]),
                            nmrflow.calculation_config(explicit["config"]))
        self.assertTrue(changes(protocol(quick, edits=dict(sampling_crest_quick=False))))
        profile = protocol()["sampling"]
        self.assertEqual(profile["crest_gff"]["rigid"], dict(ewin=6, quick=False))
        self.assertEqual(profile["crest_gff"]["flexible"], dict(ewin=8, quick=True))
        self.assertEqual(profile["crest_gfn2"]["rigid"], dict(ewin=5, quick=True))
        self.assertTrue(changes(protocol(edits=dict(sampling_crest_quick=True))))

    def test_append_uses_sync_rules(self):
        result = protocol(FULL, append_methods=["NMR_ctrl", "NMR_fast"])
        cfg = result["config"]
        self.assertEqual(cfg["methods"], ["NMR_acc", "NMR_ctrl", "NMR_fast"])
        self.assertEqual(len(cfg["postprocessing"]), 6)
        self.assertIn("methods", changes(result))
        self.assertTrue(nmrflow.is_additive_config_extension(protocol(FULL)["config"], cfg))
        with self.assertRaises(ValueError):
            protocol(append_methods=["04"])
        with self.assertRaises(ValueError):
            protocol(append_methods=iter(["NMR_ctrl"]))
        electronic = dict(task_preset="conformers_only", modules=dict(conformer_weight="gfn2_energy"))
        with self.assertRaises(ValueError):
            protocol(electronic, append_methods=["NMR_fast"])

    def test_invalid_edits_do_not_weaken_the_request(self):
        for edits in (dict(allow_local_compute=True), dict(software={}), dict(cap=-1),
                      dict(sampling_crest_quick=1), dict(modules=dict(dp5=True)),
                      dict(sampling_solvation=False), dict(opt_engine=""),
                      dict(hbond_reserve_slots=3),
                      dict(sp_freq_window_kcal=float("nan"))):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                protocol(edits=edits)

    def test_compare_both_effective_and_requested_pyridine_sampling(self):
        source = dict(solvent="pyridine", sampling_solvation="none")
        converted = protocol(source, edits=dict(sampling_solvation="alpb"))
        self.assertEqual(changes(converted)["sampling_solvation"], ("alpb", "none"))
        restored = protocol(dict(solvent="pyridine"), edits=dict(solvent="chloroform"))
        self.assertEqual(changes(restored)["sampling_solvation"], ("none", "alpb"))

    def test_effective_defaults_and_solvent_aliases(self):
        result = protocol(FULL, edits=dict(sampling_gfn2_max_frames=None,
                                          modules=dict(ecd_solvent="MeOH")))
        self.assertEqual(changes(result), {})
        self.assertIn("modules.ecd_solvent", changes(result, "normalization"))
        self.assertIn("sampling_gfn2_max_frames", changes(result, "normalization"))

    def test_same_cap_can_change_tier_when_no_graph_is_available(self):
        self.assertEqual(changes(protocol(edits=dict(cap=10))), {})
        result = protocol(dict(budget_profile="flexible"), edits=dict(cap=15))
        self.assertEqual(changes(result)["fallback_tier"], ("flexible", "rigid"))

    def test_preserve_resolved_legacy_methods_and_reject_conflicting_overrides(self):
        result = protocol(dict(task_preset="economy_nmr"), edits=dict(task_preset="custom"))
        self.assertEqual(result["config"]["methods"], ["NMR_fast"])
        with self.assertRaises(ValueError):
            protocol(dict(hbond_profile="polyol"), edits=dict(opt_solvation="none"))

    def test_only_selected_stages_affect_sampling(self):
        disabled = protocol(edits=dict(sampling_auto_fallback=False))
        self.assertNotIn("crest_gfn2", disabled["sampling"])
        quick = protocol(dict(sampling_engine="crest_gfn2_quick"), edits=dict(sampling_tier="rigid"))
        self.assertEqual(quick["sampling"], {"crest_gfn2": {"rigid": dict(quick=True, ewin=5)}})
