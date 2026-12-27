"""Run the four documented offline commands and validate the exported demo."""

import argparse
from contextlib import closing
import csv
import hashlib
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit

from openpyxl import load_workbook


ROOT = Path(__file__).resolve().parents[1]
METHODS = ("NMR_fast", "NMR_acc")
CANDIDATES = ("A", "B")
# Model labels for the joint example in test_gaussian_disabled.py.
# Each value gives the nucleus, assigned atoms and experimental shift.
SIGNALS = {
    "C1": ("C", "1", 12.0), "C2": ("C", "2", 40.0),
    "C3": ("C", "3", 65.0), "C5": ("C", "5", 19.0),
    "C1-Me": ("H", "6;7;8", 0.9), "H9/H10": ("H", "9;10", 1.4),
    "H3": ("H", "11", 2.1),
}
PERCENTAGES = ("DP4_C_pct", "DP4_H_pct", "DP4_CH_pct", "STS_Prel_pct")
SUMMARY_VALUES = PERCENTAGES + ("STS_Pmean", "STS_MAE", "STS_RMSD")
SHIFT_VALUES = ("experimental_ppm", "sigma_ppm", "TMS", "delta_u", "STX150_ppm",
                "STX150_error", "DP4_scaled", "DP4_error")
CARBON_VALUES = ("STS_ppm", "STS_error", "STS_p")


class Downloads(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href and not href.startswith("#"):
                url = urlsplit(href)
                if not (url.scheme or url.netloc) and url.path:
                    path = unquote(url.path)
                    assert not path.startswith("/") and "\\" not in path and ":" not in path, path
                    assert not path.endswith(("/", "/.")), path
                    relative = PurePosixPath(path)
                    assert ".." not in relative.parts, path
                    self.links.add(relative.as_posix())


def check_downloads(report, html):
    required = {
        "model_experiment.csv", "model_assignments.csv", "model_shift_results.csv",
        "comparison_evidence.json", "reproducibility_manifest.json",
        "module_exports/spectra/spectrum_peaks.csv",
    }
    for cid in CANDIDATES:
        for name in ("populations.csv", "top_conformers.xyz"):
            required.add(f"module_exports/conformers/{cid}/{name}")
    downloads = Downloads()
    downloads.feed(html)
    downloads.close()
    assert required <= downloads.links, ("Missing local downloads", required - downloads.links)
    for name in sorted(downloads.links):
        artifact = (report / name).resolve()
        assert artifact.is_relative_to(report) and artifact.is_file(), name
        assert artifact.stat().st_size > 0, name

    manifest = json.loads((report / "reproducibility_manifest.json").read_bytes())
    for name in ("model_experiment.csv", "model_assignments.csv", "model_numbering.json"):
        digest = hashlib.sha256((report / name).read_bytes()).hexdigest()
        assert digest == manifest["comparison_artifact_sha256"][name], name
    evidence = json.loads((report / "comparison_evidence.json").read_bytes())
    expected = {(m, cid, n) for m in METHODS for cid in CANDIDATES for n in ("C", "H")}
    shifts = evidence["shifts"]
    assert len(shifts) == len(expected)
    assert {(r["method"], r["candidate"], r["nucleus"]) for r in shifts} == expected
    return len(downloads.links)


def index_rows(rows, keys, label):
    """Index a CSV or worksheet without silently dropping duplicate rows or columns."""
    header = next(rows, ())
    assert all(header) and len(set(header)) == len(header), (label, header)
    assert set(keys) <= set(header), (label, keys)
    indexed = {}
    for values in rows:
        row = dict(zip(header, values, strict=True))
        key = tuple(row[k] for k in keys)
        assert key not in indexed, (label, "duplicate", key)
        indexed[key] = row
    return indexed


def read_table(report, name, keys, expected):
    with (report / name).open(encoding="utf-8-sig", newline="") as stream:
        rows = index_rows(csv.reader(stream), keys, name)
    assert rows.keys() == expected, (name, "missing", expected - rows.keys(),
                                    "unexpected", rows.keys() - expected)
    print(f"{name}: {len(rows)} rows")
    return rows


def number(row, column, key):
    value = row.get(column)
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise AssertionError((key, column, value)) from exc
    assert not isinstance(value, bool) and math.isfinite(result), (key, column, value)
    return result


def check_sheet(sheet, keys, expected):
    actual = index_rows(sheet.values, keys, sheet.title)
    assert actual.keys() == expected.keys(), (sheet.title, actual.keys() ^ expected.keys())
    for key, row in actual.items():
        reference = expected[key]
        columns = SUMMARY_VALUES
        if "signal" in keys:
            nucleus, atoms, ppm = SIGNALS[row["signal"]]
            for record in (reference, row):
                assert (record["nucleus"], record["atoms"]) == (nucleus, atoms), key
                assert math.isclose(number(record, "experimental_ppm", key), ppm), key
            # The demo's Scheme C only provides STS results for carbon.
            columns = SHIFT_VALUES + (CARBON_VALUES if nucleus == "C" else ())
        for column in columns:
            csv_value = number(reference, column, key)
            assert type(row.get(column)) in (int, float), (key, column, row.get(column))
            cell = number(row, column, key)
            assert math.isclose(cell, csv_value, abs_tol=1e-10), (key, column, cell, csv_value)


def check_sources(sheet, method):
    profiles = ROOT / "profiles/v5_orca7"
    required = {f"{method}_dp4plus_stx150.json", "sts2020_schemeC_profiles.json",
                "tms_6solv.json", "v5_registry.json"}
    if (profiles / "sts_heavy_exploratory.json").is_file():
        required.add("sts_heavy_exploratory.json")
    sources = index_rows(sheet.values, ("profile",), sheet.title)
    for name in sorted(required):
        assert (name,) in sources, (method, "missing profile", name)
        source = sources[(name,)]
        assert source["method"] == method and source["solvent"] == "acetone", name
        digest = hashlib.sha256((profiles / name).read_bytes()).hexdigest()
        assert source["sha256"] == digest, (method, name)


def check_tables(report):
    pair = ("method", "candidate")
    triple = pair + ("signal",)
    groups = {(method, cid) for method in METHODS for cid in CANDIDATES}
    candidates = read_table(report, "v5_candidates.csv", pair, groups)
    signals = read_table(report, "v5_signals.csv", triple,
                         {(*group, signal) for group in groups for signal in SIGNALS})
    for method in METHODS:
        summary = {k: v for k, v in candidates.items() if k[0] == method}
        shifts = {k: v for k, v in signals.items() if k[0] == method}
        for column in PERCENTAGES:
            values = [number(row, column, key) for key, row in summary.items()]
            assert all(0 <= v <= 100 for v in values), (method, column, values)
            assert math.isclose(sum(values), 100), (method, column, values)

        path = report / f"{method}_comparison.xlsx"
        with closing(load_workbook(path, read_only=True, data_only=True)) as book:
            required = {"候选比较", "逐信号", "标定来源"}
            assert required <= set(book.sheetnames), (method, required - set(book.sheetnames))
            check_sheet(book["候选比较"], pair, summary)
            check_sheet(book["逐信号"], triple, shifts)
            check_sources(book["标定来源"], method)


def check_report(report):
    html = (report / "诊断报告.html").read_text(encoding="utf-8")
    assert "模拟数据" in html and "禁止用于科学结论" in html
    assert "模拟" in (report / "README.md").read_text(encoding="utf-8")
    for section in ("v5-scores", "conformers", "couplings", "spectra", "ecd"):
        assert f'id="{section}"' in html, section
    for name in ("coupling/comparison_status.json", "noe/noe_summary.json", "ecd/metadata.json"):
        status = json.loads((report / "module_exports" / name).read_bytes())
        assert status["experiment_status"] == "paired_experiment", name

    count = check_downloads(report, html)
    check_tables(report)
    print(f"Simulated joint report: J, NOE, ECD paired; {count} local links checked")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="New directory outside the checkout to keep the demo")
    args = parser.parse_args()
    if not __debug__ or os.environ.get("PYTHONOPTIMIZE"):
        parser.error("The V5 scripts use assertions. Disable Python optimization.")
    with tempfile.TemporaryDirectory() as tmp:
        report = (args.report or Path(tmp) / "v5-demo-report").resolve()
        if report.is_relative_to(ROOT) or report.exists():
            parser.error("Choose a new report directory outside the repository.")
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                   PYTHONDONTWRITEBYTECODE="1", MPLBACKEND="Agg", MPLCONFIGDIR=str(Path(tmp) / "mpl"))
        for command in (
            ["test_studio_v5.py"],
            ["test_gaussian_disabled.py"],
            ["test_ecd_v5.py"],
            ["test_gaussian_disabled.py", "--joint", str(report)],
        ):
            print("Running:", sys.executable, *command, flush=True)
            subprocess.run([sys.executable, *command], cwd=ROOT, env=env, check=True, timeout=180)
            print("Exit code: 0", flush=True)
        check_report(report)


if __name__ == "__main__":
    main()
