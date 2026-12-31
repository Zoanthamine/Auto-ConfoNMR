"""Compare the local plan, job, INI round trip, overview and rendered decks."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from effective_plan import preview_plan
import nmrflow
import project_console as pc
from portable_archive import read_zip
from studio_cases import case_zip
from test_plan_budget import LIMITS, REQUEST


class FreezeSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = read_zip(case_zip("merged"))

    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ini = self.project / "project.ini"
        self.job = self.project / "job.json"
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.enterContext(patch("project_console.load_site", side_effect=AssertionError))

    def plan(self, **edits):
        return preview_plan(self.files, site_fingerprint="a" * 64, limits=LIMITS,
                            request=dict(REQUEST, concurrent=2), edits=edits)

    def test_pbs_quick_overview(self):
        from protocol_options import overview
        cfg = dict(self.plan()["config"], modules={"base": "conformers", "conformer_weight": "gfn2_energy"})
        text = overview(cfg, ["notice"])
        self.assertIn("GFN2-xTB", text)
        self.assertIn(cfg["sampling_engine"], text)
        self.assertIn("notice", text)
        self.assertNotIn("ORCA 7.0.0", text)

    def save(self, plan):
        cfg = dict(plan["config"], software={"crest": "unused"})
        self.job.write_text(json.dumps(cfg), encoding="utf-8")
        self.ini.write_text(pc.settings_text(cfg, plan=plan), encoding="utf-8")
        pc.write_module_selection(self.project, cfg)
        return cfg

    def render(self, plan):
        cfg = self.save(plan)
        pc.publish_overview(self.project, cfg, plan=plan)
        pc.preview_inputs(self.project, cfg, pc.ROOT, plan=plan)
        snapshot = {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
        with (patch("project_console.atomic_text", side_effect=AssertionError),
              patch("project_render.atomic_text", side_effect=AssertionError),
              patch("nmrflow.resolve_calculation_paths", side_effect=AssertionError)):
            _, synced, settings = pc._sync(self.project, False, frozen=True)
        self.assertEqual(synced, json.loads(self.job.read_bytes()))
        self.assertEqual(synced, dict(plan["config"], software={"crest": "unused"}))
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()})
        self.assertNotIn("PBS", self.ini.read_text(encoding="utf-8"))
        overview = (self.project / "计算方案.md").read_text(encoding="utf-8")
        decks = {p.name: p.read_text(encoding="utf-8") for p in (self.project / "参数预览").glob("*")}
        return settings, overview, decks

    def test_full_evidence_follows_the_approved_budget_and_solvents(self):
        plan = self.plan(task_preset="full_evidence", solvent="pyridine", cap=13,
                         gfn2_energy_window_kcal=4.5, sampling_crest_quick=False,
                         modules=dict(ecd_methods=["03"], ecd_solvent="MeOH", ecd_states=33))
        ini, overview, decks = self.render(plan)
        self.assertEqual(ini["方案"]["sampling_solvation"], "none")
        self.assertFalse(ini["计算"].getboolean("sampling_crest_quick"))
        self.assertEqual(ini["计算"].getint("memory_gb"), 12)
        for expected in ("full_evidence", "4 核", "12 GiB", "2048 MB", "并发 2", "13", "4.5",
                         "crest_gff_gfn2", "pyridine", "none", "orca7_stx150_schemeC",
                         "DMSO", "JHH_fast", "2000 MB", "ECD", "03", "methanol", "33"):
            self.assertIn(expected, overview)
        self.assertEqual(set(decks), {"NMR_fast.inp", "NMR_acc.inp", "JHH_fast.inp",
                                      "07_orca_tem03_ecd.inp", "shermo_settings.ini"} |
                         {f"ORCA_{s}_模板_含坐标占位符.inp" for s in ("单点", "优化", "优化重试", "频率")})
        for name, text in decks.items():
            if name == "shermo_settings.ini":
                for key, value in plan["config"]["shermo"].items():
                    self.assertIn(f"{key}= {value}\n", text)
                continue
            self.assertIn("%pal nprocs 4 end", text)
            self.assertIn("%maxcore " + ("2000" if name == "JHH_fast.inp" else "2048"), text)
            self.assertIn("* xyz 0 1", text)
            if name.startswith("NMR_") or "单点" in name:
                self.assertIn("CPCM(pyridine)", text)
            if "优化" in name or "频率" in name:
                self.assertIn("B97-3c", text)
                self.assertNotIn("CPCM", text)
        self.assertIn("SlowConv", decks["ORCA_优化重试_模板_含坐标占位符.inp"])
        self.assertIn('smdsolvent "methanol"', decks["07_orca_tem03_ecd.inp"])
        self.assertIn("nroots 33", decks["07_orca_tem03_ecd.inp"])

    def test_explicit_nulls_keep_their_native_identity(self):
        plan = self.plan(sampling_ewin=None, sampling_crest_quick=None, sampling_gfn2_max_frames=None)
        ini, overview, _ = self.render(plan)
        self.assertEqual(ini["计算"]["sampling_crest_quick"], "auto")
        self.assertIn("200", overview)
        # The old PBS editor still treats these INI values as instructions to remove keys.
        with self.assertRaisesRegex(ValueError, "仅检查模式"):
            pc._sync(self.project, False)

    def test_display_spacing_does_not_rewrite_the_frozen_lexical_values(self):
        plan = self.plan(modules=dict(ecd=True, ecd_solvent=" MeOH "),
                         module_analysis=dict(anmr_files="a.dat, b.dat", spectrum_method=" all "))
        _, overview, decks = self.render(plan)
        self.assertIn("methanol", overview)
        self.assertIn('smdsolvent "methanol"', decks["07_orca_tem01_ecd.inp"])

    def test_polyol_and_cpcm_alias(self):
        _, overview, decks = self.render(self.plan(solvent="dcm", hbond_profile="polyol",
                                                 hbond_reserve_slots=3))
        self.assertIn("polyol", overview)
        self.assertIn("CPCM(CH2Cl2)", overview)
        for text in (value for key, value in decks.items() if key.endswith(".inp")):
            self.assertIn("CPCM(CH2Cl2)", text)

    def test_shermo_preview_matches_weighting_with_synthetic_receipts(self):
        plan = self.plan()
        _, _, decks = self.render(plan)
        cfg = dict(plan["config"], software={"shermo": "unused"})
        folder = self.project / "weights"
        folder.mkdir()
        settings = folder / "settings.ini"
        settings.write_text(decks["shermo_settings.ini"], encoding="utf-8")
        frequency = self.project / "frequency.log"
        frequency.write_text("fixture", encoding="utf-8")
        records = []
        for cid, energy in (("c1", -1.0), ("c2", -0.999)):
            records.append(dict(id=cid, frequency=str(frequency), sp_energy=energy))
            log = folder / f"Shermo_weight_{self.project.name}_{cid.upper()}.log"
            log.write_text(str(energy), encoding="utf-8")
            receipt = dict(frequency_sha256=nmrflow.digest(frequency), sp_energy=energy,
                           settings_sha256=nmrflow.digest(settings), output_sha256=nmrflow.digest(log))
            log.with_suffix(".receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
        with patch("nmrflow.shermo_gibbs", side_effect=lambda p: float(p.read_text())):
            first, second = nmrflow.populations(records, cfg, folder)
        self.assertGreater(first["weight"], second["weight"])
        self.assertAlmostEqual(first["weight"] + second["weight"], 1.0)

    def test_electronic_weighting_has_no_refinement_decks(self):
        self.render(self.plan())
        _, overview, decks = self.render(self.plan(task_preset="conformers_only",
                                                 modules=dict(conformer_weight="gfn2_energy")))
        self.assertEqual(decks, {})
        self.assertIn("gfn2_energy", overview)
        for disabled in ("Geometry", "ORCA 7.0.0", "NMR_fast", "B97-3c"):
            self.assertNotIn(disabled, overview)

    def test_frozen_rejects_report_and_module_drift_as_well_as_writes(self):
        self.save(self.plan())
        original = self.ini.read_text(encoding="utf-8")
        for before, after in (("top_n = 6", "top_n = 8"), ("noe = True", "noe = False"),
                              ("cores = 4", "cores = 3"), ("task_preset = standard_nmr", "task_preset = custom")):
            self.assertIn(before, original)
            self.ini.write_text(original.replace(before, after), encoding="utf-8")
            with self.subTest(before=before), self.assertRaises(ValueError):
                pc._sync(self.project, False, frozen=True)
        self.ini.write_text(original, encoding="utf-8")
        for options in (dict(write=True), dict(write=False, append_methods=["NMR_ctrl"]),
                        dict(write=False, dp5=False)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                pc._sync(self.project, frozen=True, **options)

    def test_ini_rejects_multiline_values_even_for_inactive_modules(self):
        plan = self.plan(modules=dict(spectra=False),
                         module_analysis=dict(spectrum_method="all\n[extra]"))
        with self.assertRaises(ValueError):
            pc.settings_text(plan["config"], plan=plan)
