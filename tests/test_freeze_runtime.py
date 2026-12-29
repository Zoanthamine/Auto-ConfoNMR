"""Runtime snapshots contain reviewed dependencies, never a developer checkout."""
import ast
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

from runtime_files import copy_runtime, runtime_paths
from task_requirements import requirements


ROOT = Path(__file__).resolve().parents[1]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / "source"
        self.workflow = self.root / "workflow"
        for name in runtime_paths(pbs=True):
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())

    def test_preserve_runtime_imports_templates_and_models(self):
        names = runtime_paths(pbs=False)
        self.assertTrue({"nmrflow.py", "pbs_qstat.py", "project_console.py", "project_views.py", "VERSION",
                         "spectrum_scaling.json", "stereocheck_v03_model.json",
                         "profiles/v5_orca7/stereocheck_v02_model.json"} <= names)
        # Include lazy imports used by postprocessing and resumed jobs.
        modules = {p.stem for p in ROOT.glob("*.py")}
        for name in names:
            path = ROOT / name
            self.assertTrue(path.is_file(), name)
            if path.suffix != ".py":
                continue
            imports = set()
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Import):
                    imports.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    imports.add(node.module)
            self.assertFalse({m + ".py" for m in imports & modules} - names, name)
        modules = dict(base="nmr", coupling=True, ecd=True, ecd_methods=["01", "02", "03"])
        for template in requirements(modules, sampling=True)["templates"]:
            self.assertIn("resources/" + template, names)
        registry = json.loads((ROOT / "profiles/v5_orca7/v5_registry.json").read_bytes())
        for spec in registry["shielding_methods"].values():
            for key, name in spec.items():
                if key.endswith("_profile"):
                    self.assertIn("profiles/v5_orca7/" + name, names)

    def test_unlisted_files_and_existing_site_settings_never_travel(self):
        extras = {"tests/sample.py", "test_studio_v5.py", "check_sc03.py", "web_studio.py",
                  "private.py", "local_project.py", ".github/workflows/demo.yml", "private.log",
                  "config/cluster.json", "cluster_runtime.sh", "resources/isostat",
                  "resources/extra.inp", "profiles/v5_orca7/extra.json", "submissions.tsv"}
        for name in extras:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"private")
        self.assertEqual(runtime_paths(pbs=True) - runtime_paths(pbs=False),
                         {"run_nmr.pbs", "submit.sh"})
        for pbs in (False, True):
            with self.subTest(pbs=pbs):
                target = self.root / str(pbs)
                copy_runtime(self.source, target, pbs=pbs)
                files = {p.relative_to(target).as_posix(): p.read_bytes()
                         for p in target.rglob("*") if p.is_file()}
                self.assertEqual(set(files), runtime_paths(pbs=pbs))
                self.assertFalse(extras.intersection(files))
                self.assertTrue(all(content == name.encode() for name, content in files.items()))
                self.assertEqual((target / "config").is_dir(), pbs)

    def test_missing_pbs_parser_blocks_both_snapshots_before_copy(self):
        (self.source / "pbs_qstat.py").unlink()
        for pbs in (False, True):
            with self.subTest(pbs=pbs), self.assertRaisesRegex(ValueError, "pbs_qstat.py"):
                copy_runtime(self.source, self.workflow, pbs=pbs)
            self.assertFalse(self.workflow.exists())

    def test_missing_member_fails_before_copy(self):
        (self.source / "resources/shermo_settings.ini").unlink()
        with self.assertRaisesRegex(ValueError, "shermo_settings.ini"):
            copy_runtime(self.source, self.workflow, pbs=True)
        self.assertFalse(self.workflow.exists())

    def test_opened_file_must_match_the_checked_member(self):
        original = Path.open

        def swapped(path, *args, **kwargs):
            if path == self.source / "VERSION":
                path = self.source / "LICENSE"
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", swapped), self.assertRaisesRegex(ValueError, "changed.*VERSION"):
            copy_runtime(self.source, self.workflow, pbs=False)
        self.assertFalse(self.workflow.exists())

    def test_existing_destination_is_not_merged_or_replaced(self):
        self.workflow.mkdir()
        marker = self.workflow / "VERSION"
        marker.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            copy_runtime(self.source, self.workflow, pbs=False)
        self.assertEqual(list(self.workflow.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"original")

    def assert_reparse_refused(self, link):
        original = Path.lstat

        def lstat(path):
            metadata = original(path)
            if path == link:
                return Mock(st_mode=metadata.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return metadata

        with patch.object(Path, "lstat", lstat), self.assertRaisesRegex(ValueError, "links"):
            copy_runtime(self.source, self.workflow, pbs=False)
        self.assertFalse(self.workflow.exists())

    def test_reparse_points_in_any_component(self):
        for link in (self.source, self.source / "profiles", self.source / "resources/05_tem.inp"):
            with self.subTest(link=link):
                self.assert_reparse_refused(link)

    def test_external_file_and_directory_links(self):
        for name in ("VERSION", "resources"):
            member, external = self.source / name, self.root / name
            member.rename(external)
            try:
                member.symlink_to(external, target_is_directory=external.is_dir())
            except OSError as exc:
                if getattr(exc, "winerror", None) != 1314:
                    raise
                # Windows can restrict creation of real links. Exercise the
                # same refusal using the metadata exposed by the filesystem.
                external.rename(member)
                self.assert_reparse_refused(member)
                continue
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "links"):
                copy_runtime(self.source, self.workflow, pbs=True)
            self.assertFalse(self.workflow.exists())
            member.unlink()
            external.rename(member)
