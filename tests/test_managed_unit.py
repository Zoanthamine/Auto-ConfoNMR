"""T21 and T22. Only short, private Linux process trees, no software jobs."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


CASE = Path(__file__).resolve().with_name("managed_unit_case.py")


@unittest.skipUnless(sys.platform == "linux", "Requires Linux child adoption and pidfds")
class UnitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.command = [sys.executable, "-IB", str(CASE)]

    def run_unit(self, case):
        result = subprocess.run([*self.command, case], cwd=self.root,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                start_new_session=True, timeout=12, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_baseline_wait_reports_exit_while_detached_descendant_is_alive(self):
        self.assertEqual(self.run_unit("baseline"),
                         dict(parent=0, detached=True, pending_after_wait=True))

    def test_arm_rejects_a_process_that_already_owns_children(self):
        self.assertTrue(self.run_unit("occupied")["refused"])

    def test_no_signals_for_natural_exit_or_nonzero_or_cancel_after_exit(self):
        for case, code in [("normal", 0), ("nonzero", 23), ("race", 0)]:
            with self.subTest(case=case):
                receipt = self.run_unit(case)
                self.assertTrue(receipt["empty"])
                self.assertEqual(receipt["returncode"], code)
                self.assertEqual(receipt["signals"], [])
                self.assertEqual([r["returncode"] for r in receipt["reaped"]], [code])

    def test_parent_exit_is_not_unit_exit_and_setsid_child_still_receives_term(self):
        receipt = self.run_unit("detached")
        self.assertTrue(receipt["empty"])
        self.assertEqual(receipt["returncode"], 0)
        self.assertEqual(len(receipt["reaped"]), 2)
        self.assertIn((receipt["adopted"], -15),
                      [(r["pid"], r["returncode"]) for r in receipt["reaped"]])
        sent, = receipt["signals"]
        self.assertEqual((sent["pid"], sent["pgid"], sent["signal"]),
                         (receipt["adopted"], receipt["adopted"], "SIGTERM"))

    def test_resistant_child_gets_grace_then_kill_outsider_gets_nothing(self):
        other = subprocess.Popen([*self.command, "payload", "outsider"], cwd=self.root,
                                 start_new_session=True, stdin=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 4
            while not (self.root / "outsider.ready").exists():
                if time.monotonic() > deadline:
                    self.fail("Unrelated child failed to start")
                time.sleep(.005)
            receipt = self.run_unit("resist")
        finally:
            (self.root / "outsider.done").touch()
            other.wait(timeout=7)
        self.assertEqual(other.returncode, 0)
        self.assertFalse((self.root / "outsider.signals").exists())
        self.assertTrue(receipt["empty"])
        self.assertEqual(receipt["returncode"], -9)
        self.assertEqual([r["signal"] for r in receipt["signals"]], ["SIGTERM", "SIGKILL"])
        self.assertEqual((self.root / "resist.signals").read_text().splitlines(), ["15"])
        first, second = receipt["authorization"]
        self.assertGreaterEqual(second - first, .099)

    def test_child_read_denied_while_waiting_for_signal_authorization(self):
        receipt = self.run_unit("unreadable")
        self.assertEqual(receipt["returncode"], 0)
        self.assertFalse((self.root / "unreadable.signals").exists())
        self.assertTrue(receipt["refused"])

    def test_lost_authority_stops_escalation(self):
        receipt = self.run_unit("fence")
        self.assertTrue(receipt["refused"])
        self.assertEqual(receipt["returncode"], 0)
        self.assertEqual((self.root / "fence.signals").read_text().splitlines(), ["15"])

    def test_process_identity_includes_uid_boot_group_start_and_read_access(self):
        import managed_unit as unit
        worker = unit.current("instance", "unit")
        self.assertTrue(unit.matches(worker))
        self.assertEqual((worker.pid, worker.pgid, worker.owner), (os.getpid(), os.getpgrp(), str(os.getuid())))
        for change in (dict(owner="other"), dict(boot_id="old"), dict(pgid=worker.pgid + 1),
                       dict(start_ticks=worker.start_ticks + 1), dict(pid=2**31 - 1)):
            with self.subTest(change=change):
                self.assertFalse(unit.matches(replace(worker, **change)))
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertFalse(unit.matches(worker))
