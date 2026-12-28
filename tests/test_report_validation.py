"""Publication must check scientific values before trusting a file manifest."""
from contextlib import closing, contextmanager, redirect_stdout
import csv
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

import experiment_batch
import project_console
from test_gaussian_disabled import make_project


@contextmanager
def original(path):
    before = path.read_bytes()
    try:
        yield path
    finally:
        path.write_bytes(before)


def change(path, field, value):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    column = rows[0].index(field)
    rows[1][column] = value
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerows(rows)
    return column + 1


class ReportValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        with redirect_stdout(io.StringIO()):
            project, cls.cfg, cls.output, _, _ = make_project(root, full=True)
            cls.project = project
            _, cfg, settings = project_console.sync(project, False)
            batch = experiment_batch.run_batch(project, cfg, settings)
        cls.folder = root / "review"
        shutil.copytree(project / batch["samples"][0]["result"], cls.folder)
        cls.inputs = root / "_inputs_review"
        shutil.copytree(project / batch["samples"][0]["inputs"], cls.inputs)
        cls.modules = cls.folder / "module_exports"

    def validate(self):
        from report_validation import validate_report
        return validate_report(self.folder, self.cfg, self.output, paired=True)

    def test_complete_joint_report(self):
        counts = self.validate()
        self.assertEqual(counts["shieldings"], 112)
        self.assertEqual(counts["computed_peaks"], 56)
        self.assertEqual(counts["traces"], 8)
        self.assertEqual(counts["signals"], 28)
        self.assertEqual(counts["j_pairs"], 90)
        self.assertEqual(counts["ecd_curves"], 4)
        self.assertGreater(counts["noe_pairs"], 0)

    def test_module_pairing_must_match_the_checked_sample(self):
        import json
        for name, key in (("coupling/comparison_status.json", "experiment_status"),
                          ("spectra/spectrum_protocol.json", "j_experiment_status"),
                          ("noe/noe_summary.json", "experiment_status"),
                          ("ecd/metadata.json", "experiment_status")):
            with self.subTest(name=name), original(self.modules / name) as path:
                metadata = json.loads(path.read_bytes())
                self.assertEqual(metadata[key], "paired_experiment")
                metadata[key] = "theory_only"
                path.write_text(json.dumps(metadata), encoding="utf8")
                with self.assertRaises(ValueError):
                    self.validate()

    def test_copied_experiment_reference_survives_directory_rename(self):
        import json
        path = self.modules / "ecd/metadata.json"
        name = json.loads(path.read_bytes())["settings"]["ecd_experiment"]
        self.assertEqual((path.parent / name).read_bytes(), (self.inputs / "ecd_experiment.csv").read_bytes())

    def test_nonempty_does_not_mean_usable(self):
        for name in ("model_shift_results.csv", "module_exports/spectra/spectrum_peaks.csv",
                     "module_exports/conformers/A/populations.csv",
                     "module_exports/conformers/B/top_conformers.xyz"):
            with self.subTest(name=name), original(self.folder / name) as path:
                path.write_bytes(b"broken\n")
                with self.assertRaises(ValueError):
                    self.validate()

    def test_valid_headers_do_not_excuse_wrong_values(self):
        for name, column, value in (
            ("model_shift_results.csv", "signal", "unknown"),
            ("model_shift_results.csv", "fitted_ppm", "NaN"),
            ("weighted_shielding.csv", "candidate", "Z"),
            ("per_conformer_shielding.csv", "weight", "-1"),
            ("module_exports/conformers/B/populations.csv", "full_ensemble_percent", "61"),
            ("module_exports/conformers/A/populations.csv", "selected_normalized_percent", "inf"),
            ("module_exports/spectra/spectrum_peaks.csv", "atom", "9"),
            ("module_exports/spectra/spectrum_peaks.csv", "delta_ppm", "99"),
            ("module_exports/coupling/weighted_JHH_fast.csv", "JHH_fast_hz", "999"),
            ("module_exports/noe/noe_distances_A.csv", "r_eff_angstrom", "inf"),
            ("module_exports/ecd/A/method01/transitions.csv", "energy_ev", "nan"),
        ):
            with self.subTest(name=name, column=column), original(self.folder / name) as path:
                change(path, column, value)
                with self.assertRaises(ValueError):
                    self.validate()

    def test_xyz_frame_count_atom_count_and_geometry(self):
        path = self.modules / "conformers/A/top_conformers.xyz"
        lines = path.read_text(encoding="utf-8").splitlines()
        for altered in (lines[:int(lines[0])+2], ["1", *lines[1:]],
                        [*lines[:2], "C 0.0 0.0 0.0", *lines[3:]]):
            with self.subTest(lines=len(altered)), original(path):
                path.write_text("\n".join(altered)+"\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.validate()

    def test_correlated_csv_and_workbook_error(self):
        for name, sheet, column in (("v5_signals.csv", "逐信号", "sigma_ppm"),
                                    ("v5_candidates.csv", "候选比较", "STS_MAE")):
            with self.subTest(name=name), original(self.folder / name) as path, \
                    original(self.folder / "NMR_fast_comparison.xlsx") as excel:
                index = change(path, column, "999")
                with closing(load_workbook(excel)) as book:
                    self.assertEqual(book[sheet].cell(1, index).value, column)
                    book[sheet].cell(2, index).value = 999
                    book.save(excel)
                with self.assertRaises(ValueError):
                    self.validate()

    def test_missing_or_duplicate_signal(self):
        with original(self.folder / "model_shift_results.csv") as path:
            rows = path.read_bytes().splitlines(keepends=True)
            for bad in (rows[:-1], [*rows, rows[1]]):
                path.write_bytes(b"".join(bad))
                with self.assertRaises(ValueError):
                    self.validate()

    def test_workbook_only_corruption(self):
        with original(self.folder / "NMR_acc_comparison.xlsx") as path:
            with closing(load_workbook(path)) as book:
                book["逐信号"].delete_rows(2)
                book.save(path)
            with self.assertRaises(ValueError):
                self.validate()

    def test_j_matrix_is_compared_to_weighted_fc(self):
        with original(self.modules / "coupling/coupling_JHH_fast.xlsx") as path:
            with closing(load_workbook(path)) as book:
                book["Bally参考_A"]["C10"] = 0.05
                book.save(path)
            with self.assertRaises(ValueError):
                self.validate()

    def test_noe_header_alone_loses_pairs(self):
        with original(self.modules / "noe/noe_distances_B.csv") as path:
            path.write_bytes(path.read_bytes().splitlines(keepends=True)[0])
            with self.assertRaises(ValueError):
                self.validate()

    def test_experimental_copies_and_noe_comparison(self):
        for path, field in ((self.folder / "model_experiment.csv", "ppm"),
                            (self.folder / "model_assignments.csv", "atoms"),
                            (self.modules / "noe/noe_comparison.csv", "r_calc_angstrom")):
            with self.subTest(name=path.name), original(path):
                change(path, field, "999")
                with self.assertRaises(ValueError):
                    self.validate()
                path.unlink()
                with self.assertRaises(ValueError):
                    self.validate()

    def test_calibration_source_must_match_profile_bytes(self):
        with original(self.folder / "NMR_acc_comparison.xlsx") as path:
            with closing(load_workbook(path)) as book:
                book["标定来源"]["D2"] = "0"*64
                book.save(path)
            with self.assertRaises(ValueError):
                self.validate()

    def test_j_comparison_must_match_assigned_raw_pairs(self):
        with original(self.modules / "coupling/J_comparison_bally.csv") as path, \
                original(self.modules / "coupling/coupling_JHH_fast.xlsx") as excel:
            with closing(load_workbook(excel)) as book:
                book["Main"]["D2"] = 999
                book.save(excel)
            with self.assertRaises(ValueError):
                self.validate()
            change(path, "bally_j_hz", "999")
            with self.assertRaises(ValueError):
                self.validate()

    def test_bad_render_cannot_replace_a_committed_report(self):
        import report_evidence
        from report_publication import publish_pbs
        from report_store import latest

        render = report_evidence.render_sample

        def damage(project, cfg, sample, folder, *args, **kwargs):
            render(project, cfg, sample, folder, *args, **kwargs)
            change(folder / "model_shift_results.csv", "fitted_ppm", "999")

        with redirect_stdout(io.StringIO()), patch("nmrflow.command", side_effect=AssertionError("unexpected engine")):
            publish_pbs(self.project, self.cfg, prediction=True)
            old = latest(self.project)
            with patch.object(report_evidence, "render_sample", side_effect=damage):
                with self.assertRaisesRegex(ValueError, "fitted_ppm"):
                    publish_pbs(self.project, self.cfg)
            self.assertEqual(latest(self.project), old)
