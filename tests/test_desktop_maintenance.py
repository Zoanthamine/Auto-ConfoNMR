"""Controlled carriers and user files. Only exercise temporary targets."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import installer

SCRIPT = Path(__file__).resolve().parents[1] / "packaging/maintain.py"
spec = importlib.util.spec_from_file_location("maintain", SCRIPT)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def shortcut(image, folder):
    path = folder / setup.LINK
    path.write_bytes(image.name.encode())
    return path


class DesktopMaintenance(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = self.home / "App"
        self.jobs = Mock(return_value={"instance": "same", "active": 0})
        self.check = Mock()
        self.old = self.client("before")
        self.new = self.client("after")

    def client(self, name):
        src = self.home / name
        (src / "app").mkdir(parents=True)
        (src / "app/entry").write_text(name)
        (src / "runtime").write_bytes(b"private")
        return setup.Desktop(src, setup.inventory(src), self.target, self.home,
                             inspect=self.jobs, check=self.check, link=shortcut)

    def apply(self, app, remove=False):
        return app.apply(app.preview(remove)["confirmation"], remove)

    def test_confirmation_space_and_concurrent_copy(self):
        original = self.old.preview()
        self.assertFalse(original["compute_authority"])
        with self.assertRaises(ValueError):
            self.old.apply("")
        with patch("shutil.disk_usage", return_value=Mock(free=0)), self.assertRaisesRegex(ValueError, "low_space"):
            self.apply(self.old)
        self.assertFalse(self.target.exists())
        self.apply(self.new)
        with self.assertRaisesRegex(ValueError, "review"):
            self.old.apply(original["confirmation"])
        with installer._lock(self.target), self.assertRaisesRegex(RuntimeError, "Another installation"):
            self.apply(self.old)
        self.assertEqual(self.new.preview()["action"], "reuse")

    def test_kill_and_restart_copies_only_unfinished_members(self):
        script = """
import importlib.util, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("setup", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
source, target = map(Path, sys.argv[2:])
app = module.Desktop(source, module.inventory(source), target, target.parent)
original = app._copy
def interrupt(name, row):
    original(name, row)
    os._exit(71)
app._copy = interrupt
app.apply(app.preview()["confirmation"])
"""
        result = subprocess.run([sys.executable, "-B", "-c", script, SCRIPT, self.old.source, self.target],
                                cwd=SCRIPT.parents[1], timeout=40)
        self.assertEqual(result.returncode, 71)
        self.assertFalse(self.old.active.exists())
        with patch.object(self.old, "_copy", wraps=self.old._copy) as copy:
            self.apply(self.old)
            self.apply(self.old)
        self.assertEqual(copy.call_count, 1)
        self.check.assert_called_once()

    def test_corrupt_source_and_failed_upgrade_preserve_previous(self):
        self.apply(self.old)
        active = self.old.active.read_bytes()
        bad = self.new.source / "runtime"
        bad.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "carrier"):
            self.apply(self.new)
        bad.write_bytes(b"private")
        self.check.side_effect = RuntimeError("probe")
        with self.assertRaisesRegex(RuntimeError, "probe"):
            self.apply(self.new)
        self.assertEqual(active, self.new.active.read_bytes())
        self.assertEqual(self.old.preview()["action"], "reuse")

    def test_active_unknown_or_changed_ledger_cannot_switch(self):
        self.apply(self.old)
        for n in (1, None, False):
            self.jobs.return_value = {"active": n}
            for app, remove in ((self.new, False), (self.old, True)):
                with self.assertRaisesRegex(ValueError, "active_work"):
                    self.apply(app, remove)
        for late in ({"active": 1}, {"active": False}, None, {}, {"active": 0.0}):
            self.jobs.side_effect = [{"active": 0}] * 3 + [late]
            with self.assertRaisesRegex(ValueError, "active_work"):
                self.apply(self.new)
            self.assertEqual(self.old.preview()["action"], "reuse")
        self.jobs.side_effect = None
        self.jobs.return_value = None
        with self.assertRaisesRegex(ValueError, "active_work"):
            self.new.preview()

    def test_repair_then_rollback_remove_reinstall_preserves_all_user_data(self):
        personal = self.home / "personal"
        personal.mkdir()
        for name in setup.KEEP:
            (personal / name).write_text(name)
        before = setup.inventory(personal)
        self.apply(self.old)
        self.apply(self.new)
        runtime = (self.new.image / "runtime").stat()
        (self.new.image / "app/entry").write_bytes(b"wrong")
        self.assertEqual(self.new.preview()["changed"], 1)
        self.apply(self.new)
        self.assertEqual(runtime.st_ino, (self.new.image / "runtime").stat().st_ino)
        self.assertEqual(setup.inventory(self.new.image), self.new.files)
        self.apply(self.old)
        self.assertEqual(self.old.preview()["action"], "reuse")
        self.apply(self.old, True)
        self.assertFalse(self.old.shortcut.exists())
        self.assertFalse(self.old.image.exists())
        self.assertEqual(setup.inventory(self.new.image), self.new.files)
        self.apply(self.old)
        self.assertEqual(setup.inventory(personal), before)

    def test_unowned_content_and_link_block_removal(self):
        self.apply(self.old)
        consent = self.old.preview(True)["confirmation"]
        occupied = self.target / ("removed-" + consent)
        occupied.mkdir()
        with self.assertRaisesRegex(ValueError, "unowned"):
            self.old.apply(consent, True)
        self.assertFalse(self.old.pending.exists())
        self.assertEqual(self.old.preview()["action"], "reuse")
        self.assertTrue(occupied.is_dir())
        empty = self.old.image / "user-directory"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "unowned"):
            self.apply(self.old, True)
        empty.rmdir()
        extra = self.old.image / "mine"
        extra.write_bytes(b"personal")
        with self.assertRaisesRegex(ValueError, "unowned"):
            self.apply(self.old, True)
        self.assertEqual(extra.read_bytes(), b"personal")
        extra.unlink()
        self.old.shortcut.write_bytes(b"foreign")
        with self.assertRaisesRegex(ValueError, "shortcut"):
            self.apply(self.old, True)
        self.assertEqual(self.old.shortcut.read_bytes(), b"foreign")

    def test_windows_maintenance_queries_only_registered_approved_pin(self):
        from types import SimpleNamespace
        state = self.home / "Auto-ConfoNMR-local"
        state.mkdir()
        (state / "station.json").touch()
        station = dict(destination="test", record=dict(ledger="original"),
                       spec=dict(pin="previous", mode="sdf-quick", external_xtb=False))
        target = Mock()
        target.return_value.invoke.return_value = {"pool": dict(instance="original", active=0)}
        ports = SimpleNamespace(package=lambda: dict(pin="current", previous_pin="previous"), Target=target)
        with patch.object(setup, "WIN", True), patch.object(Path, "home", return_value=self.home), patch.dict(
                sys.modules, local_port=ports, local_provision=Mock(),
                local_desktop=SimpleNamespace(_station=lambda path: station)):
            self.assertEqual(setup.jobs()["active"], 0)
            self.assertEqual(target.call_args.args[0]["pin"], "previous")
            target.return_value.invoke.assert_called_once_with("maintain", operation="uninstall")
            station["spec"]["pin"] = "unknown"
            with self.assertRaisesRegex(ValueError, "ledger"):
                setup.jobs()
            self.assertEqual(target.call_count, 1)

    def test_restart_removal_rechecks_remaining_files_and_jobs(self):
        self.apply(self.old)
        original = Path.unlink
        def interrupt(path, *args, **kwargs):
            original(path, *args, **kwargs)
            if path.name == "entry":
                raise InterruptedError
        with patch.object(Path, "unlink", interrupt), self.assertRaises(InterruptedError):
            self.apply(self.old, True)
        self.jobs.return_value = {"active": 1}
        with self.assertRaisesRegex(ValueError, "active_work"):
            self.old.preview()
        self.jobs.return_value = {"instance": "same", "active": 0}
        original_plan = self.old.preview()
        self.assertEqual(original_plan["action"], "uninstall")
        self.jobs.return_value = {"instance": "different", "active": 0}
        with self.assertRaisesRegex(ValueError, "active_work"):
            self.old.preview()
        self.jobs.return_value = {"instance": "same", "active": 0, "projects": 3}
        with self.assertRaisesRegex(ValueError, "review"):
            self.old.apply(original_plan["confirmation"], True)
        self.assertEqual(self.old.preview()["removal_id"], original_plan["confirmation"])
        self.apply(self.old, True)
        self.assertFalse(list(self.target.glob("removed-*")))
        self.assertEqual(self.old.preview()["action"], "install")
