"""No public half-project, stale staging paths or overwrite of an existing target."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import threading
import unittest
from unittest.mock import patch

import project_console as pc
from test_portable_project import StudioProjectCase


@unittest.skipUnless(os.sys.platform.startswith("linux"), "Linux shared storage only")
class PrivatePBSTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.target = Path(self.enterContext(tempfile.TemporaryDirectory())) / "candidate"

    def test_private_freeze(self):
        from project_staging import staged_project, require_pbs_project
        with staged_project(self.target, private_pbs=True) as stage:
            (stage / "workflow").mkdir()
            (stage / "workflow/test").write_bytes(b"content")
            self.assertFalse(self.target.exists())
        require_pbs_project(self.target)
        out = self.target / "workflow/test"
        self.assertEqual(out.read_bytes(), b"content")
        self.assertEqual(out.stat().st_nlink, 1)
        self.assertFalse(stage.exists())

    def test_collision(self):
        from project_staging import staged_project
        with self.assertRaises(FileExistsError), staged_project(self.target, private_pbs=True):
            self.target.mkdir()
        self.assertEqual(list(self.target.iterdir()), [])

    def test_interrupted_transfer_remains_blocked(self):
        from project_staging import staged_project, require_pbs_project
        with patch("os.link", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            with staged_project(self.target, private_pbs=True) as stage:
                (stage / "job.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Incomplete PBS"):
            require_pbs_project(self.target)

    def test_shared_parent(self):
        from project_staging import staged_project
        self.target.parent.chmod(0o750)
        with self.assertRaises(PermissionError), staged_project(self.target, private_pbs=True):
            pass
        self.assertFalse(self.target.exists())


class PublicationTests(StudioProjectCase):
    def setUp(self):
        super().setUp()
        self.enterContext(redirect_stdout(io.StringIO()))
        self.input = self.project.parent / "A.xyz"
        self.input.write_text("1\nfixture\nHe 0 0 0\n", encoding="ascii")

    def build(self, path=None):
        pc.prepare(path or self.project, [self.input])

    def test_python_entry_disables_bytecode_before_imports(self):
        for name, script in pc.entry_scripts("python path"):
            line, = [line for line in script.splitlines() if line.startswith("exec ")]
            self.assertEqual(shlex.split(line)[:4],
                             ["exec", "python path", "-B", "$PROJECT_DIR/workflow/project_console.py"], name)

    @unittest.skipUnless(os.sys.platform.startswith("linux"), "Linux PBS entry scripts")
    def test_fresh_bash_entries_leave_pending_project_untouched(self):
        from hashlib import sha256
        import shutil
        import subprocess

        root = self.project.parent
        tools = root / "bin"
        tools.mkdir()
        for tool in ("bash", "dirname"):
            (tools / tool).symlink_to(shutil.which(tool))
        marker = root / "scheduler-called"
        for tool in ("qstat", "qsub", "qdel"):
            stub = tools / tool
            stub.write_text('#!/bin/bash\n: > "$SCHEDULER_MARKER"\nexit 97\n', encoding="ascii")
            stub.chmod(0o700)
        env = dict(PATH=str(tools), HOME=str(root), PYTHONUTF8="1", SCHEDULER_MARKER=str(marker))
        if os.environ.get("LD_LIBRARY_PATH"):
            env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
        entries = ("01_submit.sh", "02_status.sh", "03_compare.sh", "04_collect.sh")

        def snapshot(project):
            return {p.relative_to(project): (p.stat().st_mtime_ns,
                    sha256(p.read_bytes()).digest() if p.is_file() else None)
                    for p in [project, *project.rglob("*")]}

        def invoke(project, name, settings):
            args = [tools / "bash", project / name]
            if name == "03_compare.sh":
                args.append("--check-only")
            return subprocess.run(args, cwd=root, env=settings, capture_output=True, timeout=45)

        for disable in (False, True):
            settings = dict(env, PYTHONDONTWRITEBYTECODE="1") if disable else env
            for name in entries:
                with self.subTest(entry=name, disable=disable):
                    project = root / f"fresh {disable} {name}"
                    self.build(project)
                    (project / ".pbs-publishing").touch()
                    before = snapshot(project)
                    result = invoke(project, name, settings)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(b"Incomplete PBS", result.stderr)
                    self.assertFalse(marker.exists())
                    self.assertEqual(snapshot(project), before)
        self.build()
        result = invoke(self.project, "04_collect.sh", env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())

    def test_pending_commands_preserve_every_file(self):
        self.build()
        (self.project / ".pbs-publishing").touch()

        def evidence():
            from hashlib import sha256
            return {f: (sha256(f.read_bytes()).digest(), f.stat().st_mtime_ns)
                    for f in self.project.rglob("*") if f.is_file()}

        before = evidence()
        with patch("subprocess.run") as run:
            for op in ("submit", "status", "compare", "collect"):
                argv = ["console", op, str(self.project)] + (["--check-only"] if op == "compare" else [])
                with self.subTest(op=op), patch("sys.argv", argv), self.assertRaisesRegex(ValueError, "Incomplete PBS"):
                    pc.main()
                self.assertEqual(evidence(), before)
            run.assert_not_called()
        other = self.project.parent / "control"
        self.build(other)
        with patch("sys.argv", ["console", "collect", str(other)]):
            pc.main()

    def test_pbs_missing_configuration_never_falls_back(self):
        from cluster_config import load_site
        with patch.object(pc, "load_site", lambda: load_site(self.project.parent / "absent.json")):
            with self.assertRaisesRegex(ValueError, "缺少集群配置"):
                self.build()
        self.assertFalse(self.project.exists())

    def test_windows_project_name_must_round_trip(self):
        from project_staging import destination
        with patch("sys.platform", "win32"):
            for name in ("trial.", "trial ", "aux.txt", "COM1"):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Windows"):
                    destination(self.project.with_name(name), self.source)

    def test_interruption_before_publication(self):
        start = set(self.project.parent.iterdir())

        def interrupted(stage, *args, **kwargs):
            self.assertFalse(self.project.exists())
            self.assertEqual(stage.parent, self.project.parent)
            self.assertTrue((stage / "job.json").is_file())
            raise KeyboardInterrupt

        with patch.object(pc, "preview_inputs", interrupted), self.assertRaises(KeyboardInterrupt):
            self.build()
        self.assertEqual(set(self.project.parent.iterdir()), start)

    def test_existing_empty_directory_wins_at_publish_time(self):
        def claim(*unused, **kwargs):
            self.project.mkdir()

        with patch.object(pc, "preview_inputs", claim), self.assertRaises(FileExistsError):
            self.build()
        self.assertTrue(self.project.is_dir())
        self.assertEqual(list(self.project.iterdir()), [])

    def test_pbs_uses_only_final_paths(self):
        extra = self.source / "private.log"
        extra.write_text("private fixture")
        project = self.project.with_name("case O'Brien $HOME")
        stages = []
        render = pc.preview_inputs

        def observe(stage, *args, **kwargs):
            stages.append(stage)
            render(stage, *args, **kwargs)

        with patch.object(pc, "preview_inputs", observe):
            self.build(project)
        self.assertNotEqual(stages, [project])
        workflow = project / "workflow"
        self.assertFalse((workflow / extra.name).exists())
        self.assertFalse((workflow / "test_studio_v5.py").exists())
        script = (workflow / "run_nmr.pbs").read_text(encoding="utf-8")
        line = next(s for s in script.splitlines() if s.startswith("readonly WORKFLOW_HOME="))
        self.assertEqual(shlex.split(line), ["readonly", "WORKFLOW_HOME=" + str(workflow)])
        for path in project.rglob("*"):
            if path.is_file():
                self.assertNotIn(stages[0].name.encode(), path.read_bytes(), path)
        self.assertEqual(json.loads((project / "job.json").read_bytes())["memory_gb"], 60)
        self.assertIn(str(project), (project / "文件索引.csv").read_text(encoding="utf8"))

    def test_same_target_only_one_winner(self):
        barrier = threading.Barrier(2, timeout=20)
        render = pc.preview_inputs

        def pause(*args, **kwargs):
            barrier.wait()
            render(*args, **kwargs)

        def attempt(_):
            try:
                self.build()
                return "published"
            except FileExistsError:
                return "exists"

        with patch.object(pc, "preview_inputs", pause), ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(attempt, range(2))), ["published", "exists"])
        self.assertTrue((self.project / "程序版本SHA256.json").is_file())
        self.assertTrue((self.project / "01_submit.sh").is_file())
        self.assertEqual([p for p in self.project.parent.glob(".*") if p.is_dir()], [])
