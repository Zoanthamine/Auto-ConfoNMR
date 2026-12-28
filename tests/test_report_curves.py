"""Reject corrupted split lines and ECD intensities before committing a report."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import project_console
from report_evidence import plan, render_sample
from test_gaussian_disabled import make_project


class CurveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with redirect_stdout(io.StringIO()), patch("ecd.plot"):
            project, cfg, cls.output, _, _ = make_project(root, full=True)
            _, _, settings = project_console.sync(project, False)
            cfg["module_analysis"].update(spectrum_field_mhz=500., ecd_energy_scale=1.04,
                                          ecd_shift_nm=1.3, ecd_gauge="length", ecd_step_nm=0.87)
            cls.cfg = cfg
            cls.states = {c: json.loads((cls.output / c / "conformers.json").read_bytes()) for c in ("A", "B")}
            cls.report = root / "paired"
            for folder in (cls.report, root / "pure"):
                sample, = plan(project, cfg, settings, prediction=folder != cls.report)
                render_sample(project, cfg, sample, folder, root / ("_inputs_" + folder.name), source="published")

    def validate(self, folder):
        from report_curves import validate_curves
        with patch("nmrflow.command", side_effect=AssertionError("external call")):
            validate_curves(folder, self.cfg, self.output, self.states)

    def test_raw_and_adjusted_curves_with_and_without_experiments(self):
        self.validate(self.report)
        self.validate(self.report.parent / "pure")

    def test_missing_duplicated_or_wrong_line(self):
        path = self.report / "module_exports/spectra/spectrum_peaks.csv"
        data = path.read_bytes()
        self.addCleanup(path.write_bytes, data)
        lines = data.splitlines(keepends=True)
        index = next(i for i, row in enumerate(lines) if b"computed_line" in row)
        cols = lines[index].split(b",")
        cols[4] = b"999"
        for substitute in (b"", lines[index]*2, b",".join(cols)):
            path.write_bytes(b"".join(lines[:index] + [substitute] + lines[index+1:]))
            with self.assertRaises(ValueError):
                self.validate(self.report)

    def test_display_and_self_consistent_raw_corruption(self):
        path = self.report / "module_exports/ecd/A/method01/curves.csv"
        self.addCleanup(path.write_bytes, path.read_bytes())
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        for columns in (("display_delta_epsilon",), ("raw_delta_epsilon", "c0001", "c0002")):
            altered = list(rows[1])
            for column in columns:
                altered[rows[0].index(column)] = "999"
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                csv.writer(stream).writerows([rows[0], altered, *rows[2:]])
            with self.assertRaises(ValueError):
                self.validate(self.report)

    def test_duplicate_ecd_column_cannot_hide_bad_data(self):
        path = self.report / "module_exports/ecd/A/method01/curves.csv"
        self.addCleanup(path.write_bytes, path.read_bytes())
        rows = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(rows[0].replace(b",raw_delta_epsilon", b",raw_delta_epsilon,raw_delta_epsilon")
                         + b"".join(row.replace(b",", b",999,", 1) for row in rows[1:]))
        with self.assertRaises(ValueError):
            self.validate(self.report)

    def test_measured_lines_come_from_this_samples_private_tables(self):
        path = self.report / "module_exports/spectra/spectrum_peaks.csv"
        data = path.read_bytes()
        self.addCleanup(path.write_bytes, data)
        remaining = [row for row in data.splitlines(keepends=True) if b"experimental_line" not in row]
        self.assertLess(len(b"".join(remaining)), len(data))
        path.write_bytes(b"".join(remaining))
        with self.assertRaises(ValueError):
            self.validate(self.report)

    def test_ecd_comparison_includes_copy_metrics_and_scan(self):
        root = self.report / "module_exports/ecd"
        for name in ("experiment_original.csv", "A/ecd_metrics.csv", "B/ecd_shift_scan.csv"):
            with self.subTest(file=name):
                path = root / name
                data = path.read_bytes()
                try:
                    path.write_bytes(b"damaged\n")
                    with self.assertRaises(ValueError):
                        self.validate(self.report)
                finally:
                    path.write_bytes(data)
