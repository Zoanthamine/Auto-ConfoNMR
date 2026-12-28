"""The caller must re-read the current inputs and facts before confirmation."""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import orca7
from effective_plan import confirm_plan, preview_plan
from nmrflow import calculation_config
from portable_archive import read_zip
from studio_cases import case_zip
from test_plan_budget import GIB, LIMITS, REQUEST


FACTS = dict(site_fingerprint="a" * 64, limits=LIMITS, request=REQUEST)


class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = read_zip(case_zip("merged"))

    def test_deterministic_read_only_preview_and_confirmation(self):
        files, facts = copy.deepcopy((self.files, FACTS))
        with (patch("subprocess.Popen", side_effect=AssertionError),
              patch("project_console.prepare", side_effect=AssertionError),
              patch("nmrflow.execute", side_effect=AssertionError),
              patch.object(Path, "mkdir", side_effect=AssertionError),
              patch.object(Path, "write_bytes", side_effect=AssertionError),
              patch.object(Path, "write_text", side_effect=AssertionError)):
            plan = preview_plan(files, **facts)
            for _ in range(2):
                self.assertEqual(confirm_plan(plan["plan_id"], files, **facts), plan)
            with self.assertRaises(ValueError):
                preview_plan(files, **dict(facts, request=dict(REQUEST, memory_bytes=60 * 10**9)))
        self.assertEqual((files, facts), (self.files, FACTS))
        self.assertEqual(json.loads(json.dumps(plan, allow_nan=False)), plan)
        self.assertEqual(plan["version"], 1)
        self.assertEqual(set(plan["input_sha256"]), set(files))
        self.assertEqual(plan["config"]["memory_gb"], 12)
        self.assertNotIn("software", plan["config"])

    def test_same_name_and_same_length_are_not_enough(self):
        old = preview_plan(self.files, **FACTS)
        for name in ("inputs/A.sdf", "inputs/B.pdb", "experiment.csv", "assignments.csv",
                     "studio_export.json"):
            with self.subTest(name=name):
                text = self.files[name]
                modified = dict(self.files)
                # A textual change with the same length and the same chemical payload.
                if name.endswith(".csv"):
                    modified[name] = text.rstrip("\r\n") + "\r"
                    other = dict(modified, **{name: text.rstrip("\r\n") + "\n"})
                else:
                    modified[name] = text + " "
                    other = dict(modified, **{name: text + "\t"})
                first = preview_plan(modified, **FACTS)
                second = preview_plan(other, **FACTS)
                self.assertNotEqual(first["plan_id"], second["plan_id"])
                self.assertEqual(first["science_id"], old["science_id"])
                with self.assertRaisesRegex(ValueError, "stale"):
                    confirm_plan(first["plan_id"], other, **FACTS)

    def test_invalid_or_reordered_inputs(self):
        old = preview_plan(self.files, **FACTS)
        files = dict(self.files)
        manifest = json.loads(files["studio_export.json"])
        manifest["candidates"].reverse()
        manifest.update(software=dict(orca="external"), allow_local_compute=True)
        files["studio_export.json"] = json.dumps(manifest)
        new = preview_plan(files, **FACTS)
        self.assertNotEqual(new["science_id"], old["science_id"])
        self.assertNotIn("allow_local_compute", new["config"])
        self.assertNotIn("software", new["config"])
        del files["inputs/B.sdf"]
        with self.assertRaises(ValueError):
            confirm_plan(old["plan_id"], files, **FACTS)

    def test_current_facts_bind_even_when_capacity_is_unchanged(self):
        old = preview_plan(self.files, **FACTS)
        for change in (dict(site_fingerprint="b" * 64), dict(request=dict(REQUEST, cores=3)),
                       dict(request=dict(REQUEST, orca_maxcore_mb=2000)),
                       dict(request=dict(REQUEST, memory_bytes=11 * GIB)),
                       dict(request=dict(REQUEST, concurrent=2)),
                       dict(limits=dict(LIMITS, reserve_bytes=5 * GIB))):
            with self.subTest(change=change):
                facts = dict(FACTS, **change)
                new = preview_plan(self.files, **facts)
                self.assertEqual(old["science_id"], new["science_id"])
                with self.assertRaisesRegex(ValueError, "stale"):
                    confirm_plan(old["plan_id"], self.files, **facts, accept_concurrency=True)

    def test_approval_is_specific_to_the_proposal(self):
        facts = dict(FACTS, edits=dict(cap=8), request=dict(REQUEST, concurrent=2))
        plan = preview_plan(self.files, **facts)
        for approvals in ({}, dict(accept_changes=True), dict(accept_concurrency=True),
                          dict(accept_changes=1, accept_concurrency=True)):
            with self.subTest(approvals=approvals), self.assertRaises(ValueError):
                confirm_plan(plan["plan_id"], self.files, **facts, **approvals)
        both = dict(accept_changes=True, accept_concurrency=True)
        plan["config"]["max_conformers"] = 1
        actual = confirm_plan(plan["plan_id"], self.files, **facts, **both)
        self.assertEqual(actual["config"]["max_conformers"], 8)
        with self.assertRaisesRegex(ValueError, "stale"):
            confirm_plan(plan["plan_id"], self.files, **dict(facts, edits=dict(cap=9)), **both)

    def test_report_preferences_stay_out_of_native_config(self):
        old = preview_plan(self.files, **FACTS)
        for change in (dict(report_preferences={"language": "en"}),
                       dict(edits=dict(module_analysis=dict(top_n=11)))):
            new = preview_plan(self.files, **FACTS, **change)
            self.assertNotEqual(old["plan_id"], new["plan_id"])
            self.assertEqual(old["science_id"], new["science_id"])
            self.assertEqual(old["v5_config_id"], new["v5_config_id"])
            self.assertEqual(calculation_config(old["config"]), calculation_config(new["config"]))
            confirm_plan(new["plan_id"], self.files, **FACTS, **change)

    def test_distinguish_science_and_native_config(self):
        edits = dict(sampling_engine="crest_gfn2_quick")
        implicit = preview_plan(self.files, **FACTS, edits=edits)
        explicit = preview_plan(self.files, **FACTS, edits=dict(edits, sampling_crest_quick=True))
        changed = preview_plan(self.files, **FACTS, edits=dict(edits, sampling_crest_quick=False))
        self.assertEqual(implicit["science_id"], explicit["science_id"])
        self.assertNotEqual(implicit["v5_config_id"], explicit["v5_config_id"])
        self.assertNotEqual(implicit["science_id"], changed["science_id"])

    def test_calibration_values_and_templates_are_bound(self):
        old = preview_plan(self.files, **FACTS)
        load = orca7.load

        def changed_reference(name):
            data = load(name)
            if name == orca7.SHIELD["NMR_fast"]["dp4plus_profile"]:
                data["reference"]["sigma_C"] += 1
            return data

        for change in (patch("orca7.load", changed_reference),
                       patch("nmrflow.digest", return_value="f" * 64)):
            with change, self.subTest(change=change):
                with self.assertRaisesRegex(ValueError, "stale"):
                    confirm_plan(old["plan_id"], self.files, **FACTS)
                new = preview_plan(self.files, **FACTS)
                self.assertNotEqual(new["science_id"], old["science_id"])
                self.assertEqual(new["v5_config_id"], old["v5_config_id"])

    def test_spin_and_site_inputs_must_be_valid(self):
        with self.assertRaisesRegex(ValueError, "Electron count"):
            preview_plan(self.files, **FACTS, edits={"multiplicity": 2})
        for value in (False, "", "x" * 64):
            with self.subTest(value=value), self.assertRaises(ValueError):
                preview_plan(self.files, **dict(FACTS, site_fingerprint=value))

    def test_numeric_windows_have_one_identity(self):
        integer = preview_plan(self.files, **FACTS, edits=dict(sp_freq_window_kcal=3, sampling_ewin=5))
        decimal = preview_plan(self.files, **FACTS, edits=dict(sp_freq_window_kcal=3.0, sampling_ewin=5.0))
        self.assertEqual(integer, decimal)

    def test_explicit_scientific_consent_not_needed_for_normalization(self):
        files = dict(self.files)
        data = json.loads(files["studio_export.json"])
        data.update(task_preset="custom", nmr_methods=["NMR_acc", "NMR_fast"])
        data["modules"].update(coupling=True, ecd=True)
        files["studio_export.json"] = json.dumps(data)
        plan = preview_plan(files, **FACTS)
        self.assertEqual(confirm_plan(plan["plan_id"], files, **FACTS)["config"]["task_preset"],
                         "full_evidence")
        for edit in (dict(recommend_polyol=True), dict(append_methods=["NMR_ctrl"]),
                     dict(edits=dict(solvent="pyridine")), dict(edits=dict(modules={"noe": False})),
                     dict(edits=dict(gfn2_energy_window_kcal=7))):
            with self.subTest(edit=edit):
                proposal = preview_plan(files, **FACTS, **edit)
                with self.assertRaisesRegex(ValueError, "scientific"):
                    confirm_plan(proposal["plan_id"], files, **FACTS, **edit)
                confirm_plan(proposal["plan_id"], files, **FACTS, **edit, accept_changes=True)
