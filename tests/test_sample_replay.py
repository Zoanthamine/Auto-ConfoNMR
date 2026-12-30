"""B47 isolated replay. All inputs and historical property logs are synthetic."""
import configparser
from contextlib import redirect_stdout
import html
import io
import json
import math
from pathlib import Path
from statistics import linear_regression
import tempfile
import unittest
from unittest.mock import patch

from rdkit import Chem
from scipy.stats import t

import diagnostic_report
import orca7
import report_evidence
import report_validation
from science_runtime import digest, save


def history(root, candidate_ids=("A", "B")):
    """Write an offline two-frame fixture directly. No job or engine adapter."""
    cfg = json.loads((Path(__file__).resolve().parents[1] / "job.example.json").read_bytes())
    output = root / "history"
    cfg.update(output=str(output), candidates=[], modules=dict(spectra=False, noe=True))
    # Schematic mirrored test geometries, in calculation atom order.
    coordinates = [(-1.8, 0., -1.8), (-.9, .9, -.9), (0., 0., 0.), (.82, .82, .82), (.9, -.9, -.9),
                   (-2.43, .63, -2.43), (-2.43, -.63, -1.17), (-1.17, -.63, -2.43),
                   (-.27, 1.53, -1.53), (-1.53, 1.53, -.27), (-.64, -.64, .64), (1.38, 1.38, .26),
                   (1.53, -1.53, -.27), (.27, -1.53, -1.53), (1.53, -.27, -1.53)]
    for cid in candidate_ids:
        sign = 1 if cid == "A" else -1
        path = root / (cid + ".sdf")
        mol = Chem.AddHs(Chem.MolFromSmiles("CCC(O)C"))
        conformer = Chem.Conformer(mol.GetNumAtoms())
        for i, (x, y, z) in enumerate(coordinates):
            conformer.SetAtomPosition(i, (sign*x, y, z))
        mol.AddConformer(conformer)
        Chem.MolToMolFile(mol, str(path))
        cfg["candidates"].append(dict(id=cid, input=str(path)))
    for item in cfg["candidates"]:
        cid = item["id"]
        mol = Chem.MolFromMolFile(item["input"], removeHs=False)
        geom = [[atom.GetSymbol(), *mol.GetConformer().GetAtomPosition(atom.GetIdx())]
                for atom in mol.GetAtoms()]
        records = []
        for frame, weight, offset in (("c0001", .75, -.1), ("c0002", .25, .3)):
            logs = {}
            for method in cfg["methods"]:
                base = output / cid / "conformers" / frame / ("nmr" + method)
                base.mkdir(parents=True)
                deck, log = base / "nmr.inp", base / "nmr.log"
                deck.write_bytes(orca7.deck(cfg, method, geom).encode())
                lines = ["SYNTHETIC TEST ONLY", "Program Version 7.0.0", "FINAL SINGLE POINT ENERGY -1",
                         "Solvent: ... CHLOROFORM", "CHEMICAL SHIELDING SUMMARY (ppm)"]
                for i, (element, *_) in enumerate(geom):
                    if element not in ("C", "H"):
                        continue
                    value = [173, 144, 122, None, 168][i] if i < 5 else 31 - .15*i
                    value += offset + (.07*i if method == "NMR_acc" else 0)
                    value += (i % 3)*.25 if cid == "B" else 0
                    lines.append(f"{i} {element} {value:.6f}")
                log.write_text("\n".join([*lines, "", "ORCA TERMINATED NORMALLY"]), encoding="utf8")
                save(base / "receipt.json", dict(stage=method, engine=orca7.REG["engine"], status="complete",
                                                 input_sha256=digest(deck), output_sha256=digest(log)))
                logs[method] = str(log)
            records.append(dict(id=frame, weight=weight, nmr_weight=weight, nmr=logs, geometry=geom,
                                gibbs_hartree=-100 - math.log(weight)*.00198720425864083*298.15/627.509474))
        save(output / cid / "conformers.json", dict(
            config=cfg, candidate=cid, records=records, nmr_ids=["c0001", "c0002"],
            coverage_within_computed_ensemble=1., ensemble_total=2, dft_selected=2))
    return cfg


def samples(root):
    assignments = "candidate,signal,atoms,hybridization,carbon_type,heavy_atom\n"
    for candidate in ("A", "B"):
        for atom in (1, 2, 3, 5):
            kind = "sp3-CH3" if atom in (1, 5) else "sp3-CH2/CH/C"
            assignments += f"{candidate},C{atom},{atom},sp3,{kind},None\n"
        for n, atoms in enumerate(("6;7;8", "9;10", "11"), 1):
            assignments += f"{candidate},H{n},{atoms},sp3,,None\n"
    for name, peak in (("red", 12), ("blue", 17), ("pending", 15)):
        (root / f"experiment_{name}.csv").write_text(
            f"signal,nucleus,ppm\nC1,C,{peak}\nC2,C,40\nC3,C,65\nC5,C,19\nH1,H,0.9\nH2,H,1.4\nH3,H,2.1\n",
            encoding="utf8")
        if name != "pending":
            (root / f"assignments_{name}.csv").write_text(assignments, encoding="utf8")
    (root / "experiment_noe_pending.csv").write_text(
        "signal,intensity,is_reference,ref_distance_angstrom\nN1,100,true,1.8\nN2,15,false,\n", encoding="utf8")
    (root / "assignments_noe_pending.csv").write_text(
        "candidate,signal,atoms_a,atoms_b\nA,N1,9,10\nB,N1,9,10\nA,N2,6;7;8,11\nB,N2,6;7;8,11\n",
        encoding="utf8")
    settings = configparser.ConfigParser(interpolation=None)
    settings["对比"] = dict(experiment="experiment.csv", assignments="assignments.csv")
    return settings


class SampleReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cfg = cls.cfg = history(root)
        cls.output = Path(cfg["output"])
        settings = samples(root)
        cls.original = {p: digest(p) for p in root.rglob("*") if p.is_file()}
        cls.samples = report_evidence.plan(root, cfg, settings) + report_evidence.plan(
            root, cfg, settings, prediction=True)
        with (redirect_stdout(io.StringIO()),
              patch("subprocess.Popen", side_effect=AssertionError("external command")) as process,
              patch("orca7.run", side_effect=AssertionError("new calculation")) as engine):
            for sample in cls.samples:
                name = sample["sample"]
                inputs = root / ("_inputs_" + name)
                report_evidence.render_sample(root, cfg, sample, root / name, inputs, source="synthetic")
                report_evidence.validate_snapshot(inputs, sample, cfg)
            process.assert_not_called()
            engine.assert_not_called()

    def test_mixed_batch_preserves_each_pair_and_original_inputs(self):
        self.assertEqual([(s["sample"], s["shift_status"], s["paired"]) for s in self.samples], [
            ("blue", "paired_experiment", True), ("pending", "assignment_required", False),
            ("red", "paired_experiment", True), ("single", "theory_only", False)])
        for sample in self.samples:
            name = sample["sample"]
            folder = self.root / name
            counts = report_validation.validate_report(folder, self.cfg, self.output, paired=sample["paired"])
            self.assertEqual(counts["shieldings"], 112)
            self.assertEqual(counts.get("signals", 0), 28 if sample["paired"] else 0)
            page = (folder / "诊断报告.html").read_text("utf8").split("<script>")[0]
            self.assertEqual('data-export-table="rankings"' in page, sample["paired"])
            self.assertEqual((folder / "module_exports/noe/noe_comparison.csv").is_file(), name == "pending")
            if not sample["paired"]:
                self.assertFalse((folder / "comparison_results.json").exists())
                self.assertIn("待补归属" if name == "pending" else "纯预测", page)
        self.assertEqual(self.original, {p: digest(p) for p in self.original})
        self.assertFalse(list((self.root / "_inputs_single").glob("*.csv")))

    def test_auto_assignment_uses_generated_table_and_discloses_its_origin(self):
        data = self.root / "auto_data"
        data.mkdir()
        (data / "experiment_auto.csv").write_bytes((self.root / "experiment_red.csv").read_bytes())
        cfg = dict(self.cfg, auto_assign_unassigned=True)
        settings = configparser.ConfigParser(interpolation=None)
        settings["对比"] = dict(experiment="experiment.csv", assignments="assignments.csv")
        sample, = report_evidence.plan(data, cfg, settings)
        self.assertEqual(sample["shift_status"], "auto_sorted_unassigned")
        folder, inputs = self.root / "auto", self.root / "_inputs_auto"
        with redirect_stdout(io.StringIO()), patch("subprocess.Popen", side_effect=AssertionError("external")):
            report_evidence.render_sample(self.root, cfg, sample, folder, inputs, source="synthetic")
            report_evidence.validate_snapshot(inputs, sample, cfg)
            report_validation.validate_report(folder, cfg, self.output, paired=True)
        self.assertFalse((inputs / "assignments.csv").exists())
        page = (folder / "诊断报告.html").read_text("utf8").split("</header>")[0]
        self.assertIn("自动排序（免归属）", page)
        (folder / "auto_assignments.csv").write_bytes(b"wrong table")
        with self.assertRaises(ValueError):
            report_validation.validate_report(folder, cfg, self.output, paired=True)

    def test_single_candidate_has_no_relative_ranking(self):
        root = self.root / "one"
        root.mkdir()
        cfg = history(root, candidate_ids=("A",))
        (root / "experiment.csv").write_bytes((self.root / "experiment_red.csv").read_bytes())
        lines = (self.root / "assignments_red.csv").read_text("utf8").splitlines(keepends=True)
        (root / "assignments.csv").write_text("".join(line for line in lines if not line.startswith("B,")),
                                              encoding="utf8")
        settings = configparser.ConfigParser(interpolation=None)
        settings["对比"] = dict(experiment="experiment.csv", assignments="assignments.csv")
        sample, = report_evidence.plan(root, cfg, settings)
        folder = root / "single"
        with redirect_stdout(io.StringIO()), patch("subprocess.Popen", side_effect=AssertionError("external")):
            report_evidence.render_sample(root, cfg, sample, folder, root / "_inputs_single", source="synthetic")
            report_validation.validate_report(folder, cfg, cfg["output"], paired=True)
        result = json.loads((folder / "comparison_results.json").read_bytes())
        self.assertEqual(result["statistics"]["sts_NMR_acc"]["status"], "single_candidate_absolute_only")
        self.assertNotIn("Prel_percent", result["statistics"]["sts_NMR_acc"]["result"]["A"])
        page = (folder / "诊断报告.html").read_text("utf8").split("<script>")[0]
        self.assertNotIn('data-export-table="rankings"', page)
        self.assertIn("单候选不做相对排名", page)
        for term in ("多候选排序", "领跑候选", "DP4+ 合计 (%)", "STS Prel (%)"):
            self.assertNotIn(term, page)

    def test_one_nucleus_and_too_few_peaks_and_stale_same_name_html(self):
        data = self.root / "partial"
        data.mkdir()
        settings = configparser.ConfigParser(interpolation=None)
        settings["对比"] = dict(experiment="experiment.csv", assignments="assignments.csv")
        assignment = (self.root / "assignments_red.csv").read_text("utf8").splitlines()
        shifts = (self.root / "experiment_red.csv").read_text("utf8").splitlines()
        for name, names in (("red", ["C1", "C2", "C3", "C5"]), ("h", ["H1", "H2", "H3"]),
                            ("few", ["C1", "C2"])):
            for prefix, rows, col in (("experiment", shifts, 0), ("assignments", assignment, 1)):
                chosen = [row for row in rows[1:] if row.split(",")[col] in names]
                (data / f"{prefix}_{name}.csv").write_text("\n".join([rows[0], *chosen]) + "\n", encoding="utf8")
        for sample in report_evidence.plan(data, self.cfg, settings):
            name = sample["sample"]
            folder = data / name
            with redirect_stdout(io.StringIO()), patch("subprocess.Popen", side_effect=AssertionError("external")):
                report_evidence.render_sample(self.root, self.cfg, sample, folder, data / ("_inputs_" + name),
                                              source="synthetic")
                report_validation.validate_report(folder, self.cfg, self.output, paired=True)
            page = (folder / "诊断报告.html").read_text("utf8").split("<script>")[0]
            self.assertEqual('data-export-table="rankings"' in page, name != "few")
            if name == "red":
                (folder / "诊断报告.html").write_bytes((self.root / "red/诊断报告.html").read_bytes())
                with self.assertRaisesRegex(ValueError, "sample"):
                    report_validation.validate_report(folder, self.cfg, self.output, paired=True)

    def test_html_from_another_paired_sample_is_rejected(self):
        page = self.root / "blue/诊断报告.html"
        self.addCleanup(page.write_bytes, page.read_bytes())
        page.write_bytes((self.root / "red/诊断报告.html").read_bytes())
        with self.assertRaisesRegex(ValueError, "sample"):
            report_validation.validate_report(page.parent, self.cfg, self.output, paired=True)

    def test_independent_shift_errors_and_sts_probabilities(self):
        method = "NMR_acc"
        spec = orca7.SHIELD[method]
        source = json.loads((orca7.ROOT / spec["sts_profile"]).read_bytes())
        buckets = source["methods"][spec["sts_method_key"]]["solvents"]["CDCl3"]["buckets"]
        for name, first in (("blue", 17), ("red", 12)):
            folder = self.root / name
            result = json.loads((folder / "comparison_results.json").read_bytes())
            audit = json.loads((folder / "comparison_evidence.json").read_bytes())
            sts = result["statistics"]["sts_NMR_acc"]["result"]
            self.assertEqual(set(sts), {"A", "B"})
            likelihood = {}
            for cid in ("A", "B"):
                # Weighted offsets cancel: .75*(-.1) + .25*.3 = 0.
                observed = [first, 40, 65, 19]
                sigma = [base + .07*i + (.25*(i % 3) if cid == "B" else 0)
                         for base, i in zip([173, 144, 122, 168], [0, 1, 2, 4])]
                slope, intercept = linear_regression(sigma, observed)
                errors = [slope*x + intercept - y for x, y in zip(sigma, observed)]
                metric, = [r for r in audit["shifts"] if (r["method"], r["candidate"], r["nucleus"])
                           == (method, cid, "C")]
                self.assertAlmostEqual(metric["mae"], sum(map(abs, errors))/4, places=9)
                self.assertAlmostEqual(metric["rmse"], math.hypot(*errors)/2, places=9)
                likelihood[cid] = 1
                for i, (x, y) in enumerate(zip(sigma, observed)):
                    bucket = buckets["sp3-CH3" if i in (0, 3) else "sp3-CH2/CH/C"]
                    dist = bucket["error_dist"]
                    error = bucket["slope"]*x + bucket["intercept_ppm"] - y
                    z = (error - dist["student_t_loc_ppm"])/dist["student_t_scale_ppm"]
                    likelihood[cid] *= 2*t.sf(abs(z), dist["student_t_df"])
            for cid, value in likelihood.items():
                self.assertAlmostEqual(sts[cid]["Prel_percent"], 100*value/sum(likelihood.values()), places=8)

    def test_wrong_sample_scope_blocks_publication_even_with_updated_file_hash(self):
        folder = self.root / "red"
        path, provenance = folder / "comparison_results.json", folder / "reproducibility_manifest.json"
        original, manifest = path.read_bytes(), provenance.read_bytes()
        self.addCleanup(path.write_bytes, original)
        self.addCleanup(provenance.write_bytes, manifest)
        page = folder / "诊断报告.html"
        original_html = page.read_bytes()
        self.addCleanup(page.write_bytes, original_html)
        checked = digest(self.root / "_inputs_red/data_check.json")
        marker = diagnostic_report.sample_marker(folder, checked).encode()
        failures = {
            "experiment": "Mismatched comparison inputs", "assignments": "Mismatched comparison inputs",
            "mode": "Mismatched comparison inputs", "candidate": "Mismatched comparison candidates",
            "method": "Mismatched comparison methods", "dp4": "Invalid candidate probabilities",
            "sts": "Invalid candidate probabilities", "missing_metric": "Invalid ranking metrics",
            "extra_metric": "Invalid ranking metrics", "range": "Invalid candidate probabilities",
            "total": "Invalid candidate probabilities",
        }
        for fault, message in failures.items():
            with self.subTest(fault=fault):
                result = json.loads(original)
                dp4 = result["statistics"]["dp4plus_NMR_acc"]["result"]["probabilities_percent"]
                sts = result["statistics"]["sts_NMR_acc"]["result"]
                if fault == "experiment":
                    result["experiment_sha256"] = digest(self.root / "experiment_blue.csv")
                elif fault == "assignments":
                    result["assignments_sha256"] = "0"*64
                elif fault == "mode":
                    result["assignment_mode"] = "auto_sorted_unassigned"
                elif fault == "candidate":
                    result["provenance"][0]["candidate"] = "foreign"
                elif fault == "method":
                    result["statistics"]["sts_foreign"] = result["statistics"]["sts_NMR_acc"]
                elif fault == "dp4":
                    dp4["all_combined"]["foreign"] = 0.
                elif fault == "sts":
                    sts["foreign"] = {"Prel_percent": 0.}
                elif fault == "missing_metric":
                    del dp4["H_scaled"]
                elif fault == "extra_metric":
                    dp4["other"] = {"A": 80., "B": 20.}
                elif fault == "range":
                    dp4["C_unscaled"]["A"] = 101.
                elif fault == "total":
                    dp4["C_scaled"] = {"A": 40., "B": 50.}
                save(path, result)
                evidence = json.loads(manifest)
                evidence["comparison_artifact_sha256"][path.name] = digest(path)
                save(provenance, evidence)
                # Even an internally consistent file inventory cannot legitimize a wrong comparison.
                page.write_bytes(original_html.replace(marker, diagnostic_report.sample_marker(folder, checked).encode()))
                with self.assertRaisesRegex(ValueError, message):
                    report_validation.validate_report(folder, self.cfg, self.output, paired=True)

    def test_summary_uses_errors_from_selected_method_only(self):
        scores = {"all_combined": {"A": 80., "B": 20.}}
        stats = {f"dp4plus_NMR_{m}": {"result": {"probabilities_percent": scores}} for m in ("fast", "acc")}
        branches = {"dp4plus_NMR_fast": dict(winner="A", C_CMAE=9.99),
                    "dp4plus_NMR_acc": dict(winner="A", C_CMAE=1.25)}
        data = dict(statistics=stats, absolute=dict(branches=branches), candidates=["A", "B"])
        summary = diagnostic_report._executive_summary(data, html.escape)
        self.assertIn("MAE 1.25 ppm", summary)
        self.assertNotIn("MAE 9.99 ppm", summary)
        del branches["dp4plus_NMR_acc"]
        self.assertNotIn("MAE 9.99 ppm", diagnostic_report._executive_summary(data, html.escape))
