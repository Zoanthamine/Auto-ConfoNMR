"""T23 wiring. A real frozen V5 path with simulated tools, never native sign-off."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from local_ledger import Ledger, Conflict
from test_freeze_local import LocalCase
from test_plan_budget import LIMITS, REQUEST


class HostTests(LocalCase):
    def setUp(self):
        self.launcher = subprocess.Popen
        super().setUp()
        self.state = self.root / "private"
        self.enterContext(patch("ledger_store._directory", return_value=self.state))
        self.ledger = Ledger.initialize(LIMITS, max_groups=2)

    def test_unknown_run_has_no_process(self):
        import managed_host
        with self.assertRaises((Conflict, ValueError)):
            managed_host.launch(self.ledger, "unknown", site=self.site, output_bytes=10, scratch_bytes=10)

    def test_missing_managed_parent_refuses_v5(self):
        import managed_v5
        with self.assertRaises(Conflict):
            managed_v5._enter(self.ledger, "unapproved", ["run", "job.json", "--candidate", "A"])

    def run_fixture(self, candidates, width):
        import managed_host
        from managed_jobs import history, status
        from managed_views import refresh
        _, receipt = self.create(edits=dict(task_preset="conformers_only",
                                           modules=dict(conformer_weight="gfn2_energy")),
                                 request=dict(REQUEST, concurrent=width))
        run = self.ledger.admit(self.project, site=self.site, freeze_id=receipt["freeze_id"],
                                key="quick", candidates=candidates)
        script = str(Path(__file__).resolve().with_name("managed_host_case.py"))
        if width == 2:
            (self.root / "hold").touch()
        with patch.object(managed_host, "__file__", script), patch("subprocess.Popen", self.launcher), \
                patch.dict(os.environ, {"PBS_JOBID": "do-not-inherit", "PBS_NODEFILE": "untrusted"}):
            workers = managed_host.launch(self.ledger, run, site=self.site, output_bytes=1, scratch_bytes=1)
        self.assertEqual(len(workers), len(candidates))
        if width == 2:
            try:
                deadline = time.monotonic() + 30
                while not all((self.root / (c + ".ready")).exists() for c in candidates):
                    if time.monotonic() > deadline or any(w.poll() is not None for w in workers):
                        self.fail("Both V5 candidates did not reach the tool boundary")
                    time.sleep(.02)
                during = refresh(Ledger(), run)
                self.assertEqual(len(Ledger().reservations()), 2)
                self.assertEqual([c["started"] for c in during["candidates"]], [1, 1])
            finally:
                (self.root / "hold").unlink()
        for worker in workers:
            worker.wait(timeout=70)
        logs = "\n".join(f.read_text(errors="replace") for f in self.state.glob("*.log"))
        self.assertTrue(all(worker.returncode == 0 for worker in workers), logs)
        reopened = Ledger()
        rows = status(reopened, run)
        self.assertEqual([r["outcome"] for r in rows], ["verifying"] * len(candidates), logs)
        self.assertEqual(reopened.reservations(), [])
        events = history(reopened, run)
        charged = set()
        for e in events:
            if e["state"] == "reserved":
                charged.add(e["candidate"])
            if e["kind"] == "exit":
                charged.remove(e["candidate"])
            self.assertLessEqual(len(charged), width)
        self.assertFalse(charged)
        view = refresh(reopened, run)
        if width == 2:
            self.assertGreater(view["seq"], during["seq"])
        for cid in candidates:
            item = next(c for c in view["candidates"] if c["candidate"] == cid)
            self.assertGreater(item["finished"], 0)
            self.assertEqual(item["finished"], item["started"])
            manifest = self.project / "过程文件" / cid / "conformers.json"
            self.assertEqual(json.loads(manifest.read_bytes())["candidate"], cid)
        with self.assertRaises(Conflict):
            managed_host.launch(self.ledger, run, site=self.site, output_bytes=1, scratch_bytes=1)

    @unittest.skipUnless(sys.platform == "linux", "Linux detached supervision")
    def test_single(self):
        self.run_fixture(["A"], 1)

    @unittest.skipUnless(sys.platform == "linux", "Linux detached supervision")
    def test_two_share_one_slot(self):
        self.run_fixture(["A", "B"], 1)

    @unittest.skipUnless(sys.platform == "linux", "Linux detached supervision")
    def test_two_may_run_side_by_side(self):
        self.run_fixture(["A", "B"], 2)

    @unittest.skipUnless(sys.platform == "linux", "Linux private logs")
    def test_duplicate_watcher_and_linked_log_are_refused(self):
        import fcntl
        import managed_host
        with patch("local_ledger.verified_project") as verify:
            from ledger_fixtures import verified, FREEZE
            verify.side_effect = verified
            run = self.ledger.admit(self.project, site=self.site, freeze_id=FREEZE,
                                    key="test", candidates=["A"])
        aid = self.ledger.attempts(run)[0]["attempt_id"]
        log = self.state / (aid + ".log")
        with log.open("xb") as handle:
            log.chmod(0o600)
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertEqual(managed_host.launch(self.ledger, run, site=self.site,
                                                 output_bytes=1, scratch_bytes=1), [])
        saved = self.root / "other.log"
        log.rename(saved)
        log.symlink_to(saved)
        with self.assertRaises(OSError):
            managed_host.launch(self.ledger, run, site=self.site, output_bytes=1, scratch_bytes=1)
        self.assertEqual(saved.read_bytes(), b"")
