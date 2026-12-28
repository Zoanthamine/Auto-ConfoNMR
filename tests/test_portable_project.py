"""Portable project creation with generated structures and a disposable site."""

import configparser
import contextlib
import csv
from functools import cache
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import experiment_batch
import project_console as pc
import web_studio as studio


ROOT = Path(__file__).resolve().parents[1]
# Synthetic signals, not experimental measurements. H2 is one merged group.
PEAKS = (
    ("C1", 12, "1"), ("C2", 40, "2"), ("C3", 65, "3"), ("C5", 19, "5"),
    ("H1", 0.9, "6;7;8"), ("H2", 1.4, "9;10"), ("H3", 2.1, "11"),
)


@cache
def _candidate(cid, smiles):
    variant = studio.api_custom_candidate({"name": cid, "structure": smiles})["variant"]
    return {key: variant[key] for key in ("id", "sdf_text", "pdb_text")}


def portable_payload():
    candidates = [_candidate("A", "CC[C@H](O)C").copy(), _candidate("B", "CC[C@@H](O)C").copy()]
    return {
        "task_preset": "standard_nmr",
        "candidates": candidates,
        "experiment_rows": [
            dict(signal=s, nucleus=s[0], ppm=ppm, ppm_text=str(ppm)) for s, ppm, _ in PEAKS
        ],
        "assignment_rows": [
            dict(candidate=c["id"], signal=s, atoms=atoms) for c in candidates for s, _, atoms in PEAKS
        ],
    }


class StudioProjectCase(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = root / "project"
        self.export = root / "bundle"
        self.manifest = self.export / "studio_export.json"
        self.source = root / "source"
        # prepare() freezes its source. Keep local site configuration and tools out.
        (self.source / "config").mkdir(parents=True)
        for pattern in ("*.py", "VERSION", "job.example.json", "00_new_project.sh", "run_nmr.pbs", "submit.sh",
                        "LICENSE", "LICENSE_NOTICE.md", "spectrum_scaling.json", "stereocheck_v03_model.json",
                        "resources/*.inp", "resources/shermo_settings.ini", "profiles/v5_orca7/*.json"):
            for path in ROOT.glob(pattern):
                target = self.source / path.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        site = json.loads((ROOT / "config/cluster.example.json").read_bytes())
        site.update(python=sys.executable, resource_bundle=str(root), projects_root=str(root),
                    scratch_root=str(root / "scratch"), modules=[], path_prepend=[],
                    software={key: str(root / "unused" / key) for key in site["software"]})
        (root / "isostat").touch()
        (self.source / "config/cluster.json").write_text(json.dumps(site), encoding="utf-8")
        self.enterContext(patch.object(pc, "ROOT", self.source))
        self.enterContext(patch.object(pc, "load_site", return_value=site))


class PortableProjectTests(StudioProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.payload = portable_payload()
        studio.api_prepare(dict(self.payload, mode="export", directory=str(self.export)))

    def assert_project(self):
        job = json.loads((self.project / "job.json").read_bytes())
        self.assertEqual([(c["id"], c["input"]) for c in job["candidates"]],
                         [("A", "inputs/A.sdf"), ("B", "inputs/B.sdf")])
        for cid in ("A", "B"):
            for ext in ("pdb", "sdf"):
                self.assertTrue((self.project / "inputs" / f"{cid}.{ext}").is_file())
        for key in ("experiment", "assignments"):
            name = f"{key}.csv"
            self.assertEqual(job[key], name)
            self.assertTrue((self.project / name).is_file(), f"Missing project file {name}")
            self.assertEqual((self.project / name).read_bytes(), (self.export / name).read_bytes())
        with (self.project / "experiment.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertCountEqual([(r["signal"], r["nucleus"], float(r["ppm"])) for r in csv.DictReader(f)],
                                  [(s, s[0], ppm) for s, ppm, _ in PEAKS])
        with (self.project / "assignments.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertCountEqual([(r["candidate"], r["signal"], r["atoms"]) for r in csv.DictReader(f)],
                                  [(cid, s, atoms) for cid in ("A", "B") for s, _, atoms in PEAKS])

    def test_prepare_from_export_includes_both_tables_before_any_legacy_copy(self):
        pc.prepare_from_export(self.project, self.manifest)
        self.assert_project()
        # An older wrapper may still repeat this harmless copy after preparation.
        shutil.copyfile(self.export / "assignments.csv", self.project / "assignments.csv")
        self.assert_project()

    def test_direct_studio_project(self):
        studio.api_prepare(dict(self.payload, mode="prepare", directory=str(self.project)))
        self.assert_project()

    def prepare_without_assignments(self, rows):
        folder = self.export.with_name("without-assignments")
        studio.api_prepare(dict(self.payload, mode="export", directory=str(folder),
                                experiment_rows=rows, assignment_rows=[]))
        pc.prepare_from_export(self.project, folder / "studio_export.json")
        self.assertFalse((self.project / "assignments.csv").exists())
        settings = configparser.ConfigParser(interpolation=None)
        settings.read_string((self.project / "project.ini").read_text(encoding="utf-8-sig"))
        return settings

    def test_zero_peaks_leave_no_experimental_sample(self):
        settings = self.prepare_without_assignments([])
        self.assertFalse((self.project / "experiment.csv").exists())
        self.assertEqual(experiment_batch.discover(self.project, settings, allow_empty=True,
                                                   require_assignments=True), [])

    def test_unassigned_peaks_stay_available_for_later_pairing(self):
        settings = self.prepare_without_assignments(self.payload["experiment_rows"])
        experiment = self.project / "experiment.csv"
        self.assertEqual(experiment.read_bytes(), (self.export / "experiment.csv").read_bytes())
        samples = experiment_batch.discover(self.project, settings, allow_empty=False, require_assignments=False)
        self.assertEqual(samples, [{"sample": "single", "experiment": experiment, "assignments": None}])
        with self.assertRaises(experiment_batch.MissingAssignments):
            experiment_batch.discover(self.project, settings, allow_empty=True, require_assignments=True)

    def assert_assignment_write_rollback(self, prepare):
        copy = shutil.copyfile
        assignments = self.export / "assignments.csv"
        original = assignments.read_bytes()
        stages = []

        def fail_assignment_write(src, dst, *args, **kwargs):
            if Path(dst).name == "assignments.csv":
                stage = Path(dst).parent
                self.assertEqual(stage.parent, self.project.parent)
                self.assertNotEqual(stage, self.project)
                self.assertFalse(self.project.exists())
                stages.append(stage)
                raise OSError("fixture: cannot install assignments")
            return copy(src, dst, *args, **kwargs)

        with patch.object(shutil, "copyfile", side_effect=fail_assignment_write):
            with self.assertRaisesRegex(OSError, "fixture: cannot install assignments"):
                prepare()
        self.assertFalse(self.project.exists())
        self.assertEqual(len(stages), 1)
        self.assertFalse(stages[0].exists())
        self.assertEqual(assignments.read_bytes(), original)

    def test_assignment_write_failure_rolls_back_the_new_project(self):
        self.assert_assignment_write_rollback(lambda: pc.prepare_from_export(self.project, self.manifest))

    def test_assignment_write_failure_rolls_back_direct_studio_project(self):
        payload = dict(self.payload, mode="prepare", directory=str(self.project))
        self.assert_assignment_write_rollback(lambda: studio.api_prepare(payload))

    def run_bash(self, *args):
        result = subprocess.run(
            ["bash", *args], cwd=self.project.parent, capture_output=True, timeout=60,
            text=True, encoding="utf-8",
            env={"PATH": "/usr/bin:/bin", "HOME": str(self.project.parent),
                 "CONFONMR_PYTHON": sys.executable, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_project()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux Bash")
    def test_new_project_from_export(self):
        self.run_bash(self.source / "00_new_project.sh", self.project, "--from-export", self.manifest)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux Bash")
    def test_generated_bootstrap(self):
        # Use only the template from this checkout, never an imported executable.
        bootstrap = self.export / "cluster_bootstrap.sh"
        bootstrap.write_text(studio._BOOTSTRAP_SH, encoding="utf-8")
        self.run_bash(bootstrap, self.source, self.project)
        self.assertNotIn("cp --", studio._BOOTSTRAP_SH)
