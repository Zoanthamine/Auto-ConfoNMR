"""T28. Evidence is scoped to one sample and frozen before comparison."""
import configparser
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import experiment_batch as batch
import nmrflow as nf
import postprocess
import project_console
import spectrum
import test_gaussian_disabled as demo


def statuses(sample):
    return {key: pair["status"] for key, pair in sample["module_evidence"].items()}


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = dict(modules=dict(coupling=True, ecd=True), experiment="experiment.csv",
                        assignments="assignments.csv")
        self.settings = configparser.ConfigParser(interpolation=None)
        self.settings["对比"] = dict(experiment="experiment.csv", assignments="assignments.csv")
        self.settings["模块后处理"] = {}

    def samples(self, prediction=False):
        from report_evidence import plan
        rows = plan(self.root, self.cfg, self.settings, prediction=prediction)
        self.assertEqual(rows, json.loads(json.dumps(rows, allow_nan=False)))
        return {row["sample"]: row for row in rows}

    def shifts(self, name="", mapping=True):
        suffix = "_" + name if name else ""
        (self.root / f"experiment{suffix}.csv").write_text("signal,nucleus,ppm\nC1,C,12\n")
        if mapping:
            (self.root / f"assignments{suffix}.csv").write_text(
                "candidate,signal,atoms,hybridization,carbon_type,heavy_atom\nA,C1,1,sp3,sp3-CH3,None\n")

    def test_incomplete_sample_pair_cannot_be_replaced_with_shared_data(self):
        demo.paired_inputs(self.root)
        (self.root / "experiment_j_X.csv").write_text("signal,j_hz\nother,42\n")
        self.settings["模块后处理"]["shared_j_experiment"] = "true"
        for multiple in (False, True):
            with self.subTest(multiple=multiple):
                pair = batch.sample_module_evidence(self.root, self.cfg, self.settings, "X", multiple)["j"]
                self.assertEqual(pair["files"], {})

    def test_no_evidence_then_missing_mapping_then_complete(self):
        sample = self.samples()["single"]
        self.assertFalse(sample["paired"])
        self.assertEqual(sample["shift_status"], "theory_only")
        self.assertEqual(set(statuses(sample).values()), {"theory_only"})
        self.shifts(mapping=False)
        pending = self.samples()["single"]
        self.assertFalse(pending["paired"])
        self.assertEqual(pending["shift_status"], "assignment_required")
        self.cfg["auto_assign_unassigned"] = True
        self.assertEqual(self.samples()["single"]["shift_status"], "auto_sorted_unassigned")
        self.shifts()
        demo.paired_inputs(self.root)
        complete = self.samples()["single"]
        self.assertTrue(complete["paired"])
        self.assertEqual(complete["shift_status"], "paired_experiment")
        self.assertEqual(set(statuses(complete).values()), {"paired_experiment"})

    def test_module_only_samples_and_mixed_evidence(self):
        demo.paired_inputs(self.root)
        for kind, name in (("j", "Alpha"), ("noe", "Beta"), ("ecd", "Gamma")):
            for path in self.root.glob(f"*_{kind}.csv"):
                path.rename(path.with_name(f"{path.stem}_{name}.csv"))
        samples = self.samples()
        self.assertEqual(set(samples), {"Alpha", "Beta", "Gamma"})
        for kind, name in (("j", "Alpha"), ("noe", "Beta"), ("ecd", "Gamma")):
            self.assertFalse(samples[name]["paired"])
            self.assertEqual(statuses(samples[name]), {
                key: "paired_experiment" if key == kind else "unpaired_for_sample"
                for key in ("j", "noe", "ecd")})
        self.shifts("Beta")
        self.shifts("Gamma", mapping=False)
        samples = self.samples()
        self.assertTrue(samples["Beta"]["paired"])
        self.assertFalse(samples["Gamma"]["paired"])
        self.assertEqual(statuses(samples["Gamma"])["ecd"], "paired_experiment")

    def test_multi_sample_defaults_require_opt_in_and_explicit_overrides_win(self):
        self.shifts("red")
        self.shifts("blue")
        demo.paired_inputs(self.root)
        for sample in self.samples().values():
            self.assertEqual(set(statuses(sample).values()), {"unpaired_for_sample"})
        self.settings["模块后处理"].update(shared_noe_experiment="true",
                                       ecd_experiment_red="experiment_ecd.csv")
        samples = self.samples()
        self.assertEqual(statuses(samples["red"])["ecd"], "paired_experiment")
        self.assertEqual(statuses(samples["blue"])["ecd"], "unpaired_for_sample")
        for sample in samples.values():
            self.assertEqual(sample["module_evidence"]["noe"]["origin"], "shared")
            self.assertEqual(statuses(sample)["noe"], "paired_experiment")

    def test_optional_j_column_is_still_a_shift_sample(self):
        (self.root / "experiment_red.csv").write_text("signal,nucleus,ppm,j_hz\nH1,H,1.23,6.2\n")
        (self.root / "assignments_red.csv").write_text(
            "candidate,signal,atoms,hybridization,carbon_type,heavy_atom\nA,H1,2,sp3,,None\n")
        self.assertTrue(self.samples()["red"]["paired"])

    def test_file_contents_and_absences_change_plan_without_changing_computation(self):
        self.shifts()
        demo.paired_inputs(self.root)
        self.cfg["module_analysis"] = {"anmr_files": "overlay.dat"}
        (self.root / "overlay.dat").write_text("1 2\n2 4\n")
        (self.root / "ch2_experimental_peaks.csv").write_text(
            "signal,nucleus,ppm,source\nC2-Ha,H,1.3,observed\nC2-Hb,H,1.1,observed\n")
        original = nf.calculation_config(self.cfg)
        first = self.samples()
        for path in self.root.iterdir():
            with self.subTest(name=path.name):
                data = path.read_bytes()
                path.write_bytes(data + b"\n")
                self.assertNotEqual(self.samples(), first)
                path.unlink()
                if path.suffix != ".dat":
                    self.assertNotEqual(self.samples(), first)
                path.write_bytes(data)
        self.assertEqual(self.samples(), first)
        self.assertEqual(nf.calculation_config(self.cfg), original)

    def test_prediction_never_discovers_or_opens_input_tables(self):
        self.shifts()
        demo.paired_inputs(self.root)
        self.cfg.update(auto_assign_unassigned=True, module_analysis={"anmr_files": "missing.dat"})
        with (patch.object(batch, "discover", side_effect=AssertionError("discovery")),
              patch.object(batch, "sample_module_evidence", side_effect=AssertionError("modules")),
              patch.object(Path, "open", side_effect=AssertionError("input read"))):
            sample = self.samples(prediction=True)["single"]
        self.assertFalse(sample["paired"])
        self.assertEqual(set(statuses(sample).values()), {"theory_only"})
        self.assertNotIn(str(self.root), json.dumps(sample))

    def test_report_only_module_path_overrides_the_frozen_default(self):
        self.settings["模块后处理"]["ecd_experiment"] = "experiment_ecd.csv"
        self.cfg["module_analysis"] = dict(ecd_experiment="curves/measured.csv")
        path = self.root / "curves/measured.csv"
        path.parent.mkdir()
        path.write_text("wavelength_nm,delta_epsilon\n200,1\n220,2\n")
        entry = self.samples()["single"]["module_evidence"]["ecd"]
        self.assertEqual(entry["files"]["ecd_experiment"]["sha256"], nf.digest(path))
        self.assertEqual(self.settings["模块后处理"]["ecd_experiment"], "experiment_ecd.csv")

    def test_invalid_evidence_location_is_rejected_before_reading(self):
        self.settings["对比"]["experiment"] = "../experiment.csv"
        with self.assertRaises(ValueError):
            self.samples()
        self.settings["对比"]["experiment"] = "experiment.csv"
        path = self.root / "experiment.csv"
        path.write_text("signal,nucleus,ppm\nC1,C,12\n")
        with patch.object(Path, "open", side_effect=AssertionError("read through link")):
            (self.root / "experiment_X.csv").hardlink_to(path)
            with self.assertRaisesRegex(ValueError, "Linked"):
                self.samples()

    def test_discovery_and_plan_use_the_same_directory_spelling(self):
        # The Windows runner's TEMP contains an 8.3 alias. Exercise the same
        # absolute vs resolved mismatch even on volumes without short names.
        self.shifts()
        demo.paired_inputs(self.root)
        expected = self.samples()
        (self.root / "nested").mkdir()
        self.root = self.root / "nested" / ".."
        self.assertEqual(self.samples(), expected)


class RenderingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project, self.cfg, self.out, _, _ = demo.make_project(self.root, full=True)
        _, _, self.settings = project_console.sync(self.project, False)
        self.data = self.root / "data"
        self.data.mkdir()
        self.folder = self.root / "report"
        self.inputs = self.root / "inputs"
        self.enterContext(patch("nmrflow.run_orca", side_effect=AssertionError("recalculation")))
        self.enterContext(patch("workflow_lock.postprocess_lock", side_effect=AssertionError("nested lock")))
        self.enterContext(patch("ecd.plot"))

    def plan(self, **options):
        from report_evidence import plan
        return plan(self.data, self.cfg, self.settings, **options)[0]

    def render(self, sample):
        from report_evidence import render_sample
        before = json.dumps(self.cfg, sort_keys=True)
        render_sample(self.project, self.cfg, sample, self.folder, self.inputs, source="published")
        self.assertEqual(json.dumps(self.cfg, sort_keys=True), before)
        self.assertTrue("published" in (self.folder / "诊断报告.html").read_text(encoding="utf8"))
        for kind, path in (("j", "coupling/comparison_status.json"), ("noe", "noe/noe_summary.json"),
                           ("ecd", "ecd/metadata.json")):
            metadata = json.loads((self.folder / "module_exports" / path).read_bytes())
            self.assertEqual(metadata["experiment_status"], statuses(sample)[kind])

    def test_staged_spectrum_does_not_read_previous_sample_fits(self):
        nf.save(self.out / "exports/comparison_results.json", {
            "descriptive_fits": {"NMR_fast": {"A": {"C": {"slope": -1, "intercept": 201}}}}})
        target = self.folder / "module_exports/spectra"
        spectrum.export_all(dict(self.cfg, experiment="absent.csv", assignments="none.csv"),
                            self.out, self.project, destination=target, evidence={"status": "theory_only", "files": {}})
        rows = postprocess.table(target / "spectrum_peaks.csv")
        self.assertEqual({row["note"].split(" · ")[-1] for row in rows}, {"STX150 scaling"})

    def test_prediction_excludes_ch2_module_tables_anmr_traces_and_all_ranking(self):
        self.data = self.project
        self.cfg["auto_assign_unassigned"] = True
        self.cfg["experiment"] = "private.csv"
        self.cfg["module_analysis"]["anmr_files"] = "missing.dat"
        (self.data / "ch2_experimental_peaks.csv").write_text("invalid")
        self.render(self.plan(prediction=True))
        for name in ("comparison_results.json", "v5_candidates.csv", "ch2_experimental_peaks.csv",
                     "module_exports/noe/noe_comparison.csv", "module_exports/coupling/J_comparison_bally.csv",
                     "module_exports/ecd/experiment_original.csv"):
            self.assertFalse((self.folder / name).exists(), name)
        self.assertFalse(list(self.inputs.glob("*.csv")))
        self.assertNotIn("private.csv", (self.folder / "comparison_status.json").read_text(encoding="utf8"))
        data = json.loads((self.folder / "module_exports/spectra/spectrum_protocol.json").read_bytes())
        self.assertFalse(data["experimental"] or data["external_anmr"])
        html = (self.folder / "诊断报告.html").read_text(encoding="utf8")
        self.assertFalse('id="v5-scores"' in html)
        self.assertFalse('data-export-table="rankings"' in html)

    def test_unassigned_shifts_do_not_suppress_independent_pairs(self):
        demo.paired_inputs(self.data)
        shutil.copyfile(self.project / "experiment.csv", self.data / "experiment.csv")
        self.render(self.plan())
        self.assertFalse((self.folder / "comparison_results.json").exists())
        status = json.loads((self.folder / "comparison_status.json").read_bytes())
        self.assertEqual(status["status"], "raw_exports_complete_assignment_required")
        for path in ("coupling/J_comparison_bally.csv", "noe/noe_comparison.csv", "ecd/experiment_original.csv"):
            self.assertTrue((self.folder / "module_exports" / path).is_file())

    def test_complete_pair_uses_independent_directory_and_refuses_changed_input(self):
        for name in ("experiment.csv", "assignments.csv"):
            shutil.copyfile(self.project / name, self.data / name)
        path = self.data / "experiment.csv"
        sample = self.plan()
        path.write_text(path.read_text().replace("C1,C,12", "C1,C,13"))
        with self.assertRaises(ValueError):
            self.render(sample)
        self.inputs = self.root / "new_inputs"
        self.render(self.plan())
        result = json.loads((self.folder / "comparison_results.json").read_bytes())
        self.assertTrue(result["statistics"])
        self.assertEqual(result["experiment_sha256"], nf.digest(path))
        self.assertEqual(nf.digest(self.inputs / path.name), nf.digest(path))
        self.assertFalse((self.folder / "module_exports/ecd/experiment_original.csv").exists())

    def test_two_samples_keep_their_module_evidence_and_shift_status(self):
        from report_evidence import plan
        for name in ("red", "blue"):
            shutil.copyfile(self.project / "experiment.csv", self.data / f"experiment_{name}.csv")
        shutil.copyfile(self.project / "assignments.csv", self.data / "assignments_red.csv")
        shutil.copyfile(self.project / "experiment_ecd.csv", self.data / "experiment_ecd_blue.csv")
        for key in ("experiment_j", "assignments_j"):
            shutil.copyfile(self.project / (key + ".csv"), self.data / (key + "_red.csv"))
        samples = plan(self.data, self.cfg, self.settings)
        self.assertEqual([s["sample"] for s in samples], ["blue", "red"])
        for sample in samples:
            with self.subTest(name=sample["sample"]):
                self.folder = self.root / sample["sample"]
                self.inputs = self.root / ("_inputs_" + sample["sample"])
                self.render(sample)
                red = sample["sample"] == "red"
                self.assertEqual((self.folder / "comparison_results.json").exists(), red)
                self.assertEqual((self.folder / "module_exports/coupling/J_comparison_bally.csv").exists(), red)
                self.assertEqual((self.folder / "module_exports/ecd/experiment_original.csv").exists(), not red)
                self.assertFalse((self.folder / "module_exports/noe/noe_comparison.csv").exists())
