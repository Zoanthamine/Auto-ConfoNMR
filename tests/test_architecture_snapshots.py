"""A01. Exercise both project builders and the frozen CLI, away from the installation."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import check_pbs_site
import layer_guard
import local_project
import project_console
from runtime_files import runtime_paths
from test_freeze_local import LocalCase, snapshot
from test_portable_project import StudioProjectCase


# LocalCase denies all external processes during project creation. The only process
# permitted by this test after freezing is a fresh, isolated Python interpreter.
PYTHON_PROCESS = subprocess.Popen
PROBE = """
import sys
from pathlib import Path
from unittest.mock import patch

def guard(event, args):
    if event in ("subprocess.Popen", "os.system", "socket.connect", "socket.getaddrinfo"):
        raise AssertionError(event)

sys.addaudithook(guard)
project = Path(sys.argv[1])
workflow = project / "workflow"
assert Path.cwd() != project and sys.flags.isolated and sys.flags.no_site
sys.path.insert(0, str(workflow))
import nmrflow
import pbs_qstat
import project_console
assert nmrflow.classify_job is project_console.classify_job is pbs_qstat.classify_job
assert pbs_qstat.classify_job("1.test", 1, "", "Invalid Job Id") is pbs_qstat.JobState.UNKNOWN
import project_config_reader
import pbs_scheduler
import report_publication
import sampling
assert nmrflow.ROOT == workflow and project_console.ROOT == workflow
sys.argv = ["nmrflow.py", "check", str(project / "job.json")]
with patch.object(nmrflow, "check_requirements") as tools:
    nmrflow.main()
    tools.assert_called_once()
    assert tools.call_args.kwargs["project_report"]
    assert tools.call_args.args[0]["candidates"][0]["id"] == "A"
assert "site_probes" not in sys.modules
for path in workflow.glob("*.py"):
    module = sys.modules.get(path.stem)
    if module:
        assert Path(module.__file__).resolve() == path, path.name
print("checked frozen CLI with fixture tools")
"""


def replay(case, *, pbs):
    project = case.project
    workflow = project / "workflow"
    expected = runtime_paths(pbs=pbs) | {"resources/isostat"}
    if pbs:
        expected |= {"cluster_runtime.sh", "config/cluster.json"}
    case.assertEqual({p.relative_to(workflow).as_posix() for p in workflow.rglob("*") if p.is_file()},
                     expected)
    case.assertEqual((workflow / "pbs_qstat.py").read_bytes(), (layer_guard.ROOT / "pbs_qstat.py").read_bytes())
    before = snapshot(project)
    with tempfile.TemporaryDirectory() as cwd, patch.object(subprocess, "Popen", PYTHON_PROCESS):
        # No project, source root, user site, site-packages, .pth or PATH fallback.
        env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}}
        env.update(HOME=cwd, USERPROFILE=cwd, TMPDIR=cwd, TEMP=cwd, TMP=cwd)
        result = subprocess.run([sys.executable, "-ISB", "-X", "utf8", "-c", PROBE, str(project)],
                                cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", timeout=45)
    case.assertEqual(result.returncode, 0, result.stderr)
    case.assertIn("checked frozen CLI with fixture tools", result.stdout)
    case.assertEqual(snapshot(project), before)


class ManifestTests(unittest.TestCase):
    def test_architecture_and_reviewed_runtime(self):
        info = layer_guard.audit(layer_guard.ROOT)
        rows = layer_guard.read_csv("runtime.csv")
        self.assertEqual(len(rows), len({r["path"] for r in rows}))
        for pbs in (False, True):
            names = runtime_paths(pbs=pbs)
            self.assertEqual(names, {r["path"] for r in rows if r["pbs" if pbs else "local"] == "yes"})
            layer_guard.runtime_closure(info, names)
            with self.assertRaisesRegex(ValueError, "pbs_qstat.py"):
                layer_guard.runtime_closure(info, names - {"pbs_qstat.py"})

    def test_scripts_reference_frozen_modules(self):
        def scripts(text):
            return set(re.findall(r"/([\w./]+\.py)\b", text))

        targets = {"00_new_project.sh": {"project_console.py"},
                   "submit.sh": {"nmrflow.py", "pbs_scheduler.py"},
                   "run_nmr.pbs": {"nmrflow.py", "project_views.py"}}
        for name, expected in targets.items():
            self.assertEqual(scripts((layer_guard.ROOT / name).read_text(encoding="utf-8")), expected)
            self.assertTrue(expected <= runtime_paths(pbs=True))
        for name, script in project_console.entry_scripts("python"):
            self.assertEqual(scripts(script), {"workflow/project_console.py"}, name)


class IsolatedLocalTests(LocalCase):
    def test_local_snapshot_reaches_fixture_and_rejects_private_addition(self):
        self.create(edits=dict(task_preset="conformers_only", modules=dict(conformer_weight="gfn2_energy")))
        local_project.check(self.project, site=self.site)
        replay(self, pbs=False)
        (self.project / "workflow/private.txt").write_bytes(b"synthetic")
        with self.assertRaisesRegex(ValueError, "Frozen files"):
            local_project.check(self.project, site=self.site)

    def test_missing_local_module_stops_before_publication(self):
        source = self.root / "incomplete"
        for name in runtime_paths(pbs=False) - {"sampling.py"}:
            dest = source / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((layer_guard.ROOT / name).read_bytes())
        with patch.object(project_console, "ROOT", source), self.assertRaisesRegex(ValueError, "sampling.py"):
            self.create()
        self.assertFalse(self.project.exists())


class IsolatedPBSTests(StudioProjectCase):
    def setUp(self):
        super().setUp()
        self.input = self.project.parent / "A.xyz"
        self.input.write_text("2\n-1.0\nH 0 0 0\nH 0 0 0.74\n", encoding="ascii")

    def create(self):
        with redirect_stdout(io.StringIO()), patch("subprocess.Popen", side_effect=AssertionError("spawn")):
            project_console.prepare(self.project, [self.input])

    def test_pbs_snapshot_reaches_fixture_and_rejects_private_addition(self):
        (self.source / "private.txt").write_bytes(b"synthetic")
        self.create()
        workflow = self.project / "workflow"
        check_pbs_site.check_manifest(self.project, workflow)
        replay(self, pbs=True)
        (workflow / "private.txt").write_bytes(b"synthetic")
        project_console.manifest(self.project, workflow)
        with self.assertRaises(ValueError):
            check_pbs_site.check_manifest(self.project, workflow)

    def test_missing_pbs_module_stops_before_publication(self):
        (self.source / "sampling.py").unlink()
        with self.assertRaisesRegex(ValueError, "sampling.py"):
            self.create()
        self.assertFalse(self.project.exists())
