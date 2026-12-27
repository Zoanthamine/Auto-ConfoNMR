"""Run the four documented offline commands and validate the exported demo."""

import argparse
from collections import Counter
import csv
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]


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
                    self.links.add(unquote(url.path))


def check_report(report):
    html = (report / "诊断报告.html").read_text(encoding="utf-8")
    assert "模拟数据" in html and "禁止用于科学结论" in html
    assert "模拟" in (report / "README.md").read_text(encoding="utf-8")
    for section in ("v5-scores", "conformers", "couplings", "spectra", "ecd"):
        assert f'id="{section}"' in html, section
    for name in ("coupling/comparison_status.json", "noe/noe_summary.json", "ecd/metadata.json"):
        status = json.loads((report / "module_exports" / name).read_bytes())
        assert status["experiment_status"] == "paired_experiment", name

    methods = ("NMR_fast", "NMR_acc")
    groups = {(method, cid) for method in methods for cid in ("A", "B")}
    for table, count in (("v5_candidates.csv", 1), ("v5_signals.csv", 7)):
        with (report / table).open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        totals = Counter((row["method"], row["candidate"]) for row in rows)
        assert totals == {key: count for key in groups}, (table, totals)
        if table == "v5_signals.csv":
            assert len({(r["method"], r["candidate"], r["signal"]) for r in rows}) == len(rows)
        print(f"{table}: {len(rows)} rows")
    for method in methods:
        assert (report / f"{method}_comparison.xlsx").stat().st_size > 0

    downloads = Downloads()
    downloads.feed(html)
    assert downloads.links, "Missing report links"
    for name in sorted(downloads.links):
        artifact = (report / name).resolve()
        assert artifact.is_relative_to(report) and artifact.is_file(), name
        assert artifact.stat().st_size > 0, name
    print(f"Simulated joint report: J, NOE, ECD paired; {len(downloads.links)} local links checked")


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
