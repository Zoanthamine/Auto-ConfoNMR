"""Exercise a retry through detached P07 guardians. No external chemistry."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from local_ledger import Ledger, Conflict
import managed_host
import managed_jobs
import managed_recovery
import managed_views
from test_freeze_local import LocalCase, snapshot
from test_plan_budget import LIMITS


@unittest.skipUnless(sys.platform == "linux", "Linux guardian and kernel lock")
class LinuxFlow(LocalCase):
    def setUp(self):
        self.start_process = subprocess.Popen
        super().setUp()
        self.state = self.root / "private"
        self.enterContext(patch("ledger_store._directory", return_value=self.state))
        self.ledger = Ledger.initialize(LIMITS)
        _, receipt = self.create(edits=dict(task_preset="conformers_only",
                                           modules=dict(conformer_weight="gfn2_energy")))
        self.freeze = receipt["freeze_id"]
        self.run_id = self.ledger.admit(self.project, key="quick", candidates=["A", "B"],
                                        freeze_id=self.freeze, site=self.site)
        self.output = self.project / "过程文件"
        self.failure = self.root / "B.fail"
        self.failure.touch()
        self.launch(2)
        self.first = managed_recovery.assess(self.ledger, self.run_id, site=self.site)
        self.assertEqual(self.first["state"], "partial_failure", self.first)
        self.assertEqual(self.first["verified"], ["A"])
        self.failure.unlink()
        b = self.first["candidates"]["B"]
        self.request = dict(candidate="B", key="retry", run_id=self.run_id, site=self.site,
                            attempt_id=b["attempt_id"], freeze_id=self.freeze, version=b["version"])

    def launch(self, count):
        script = str(Path(__file__).resolve().with_name("managed_host_case.py"))
        with patch.object(managed_host, "__file__", script), patch("subprocess.Popen", self.start_process):
            workers = managed_host.launch(self.ledger, self.run_id, site=self.site, output_bytes=1,
                                          scratch_bytes=1)
        self.assertEqual(len(workers), count)
        for worker in workers:
            worker.wait(timeout=90)
        logs = "\n".join(f.read_text(errors="replace") for f in self.state.glob("*.log"))
        self.assertTrue(all(w.returncode == 0 for w in workers), logs)
        self.assertEqual(self.ledger.reservations(), [])

    def test_detached_retry_never_reenters_a(self):
        import fcntl
        initial = snapshot(self.output / "A")
        failed = snapshot(self.output / "B")
        lock = self.output / ".workflow.guard_cand_B.lock"
        with lock.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(Conflict):
                managed_recovery.retry(Ledger(), **self.request)
        self.assertEqual(snapshot(self.output / "B"), failed)
        with ThreadPoolExecutor(3) as pool:
            ids = list(pool.map(lambda _: managed_recovery.retry(Ledger(), **self.request), range(3)))
        self.assertEqual(len(set(ids)), 1)
        view = managed_views.refresh(Ledger(), self.run_id)
        self.assertEqual([c["started"] for c in view["candidates"]], [5, 0])
        self.launch(1)
        final = managed_recovery.assess(Ledger(), self.run_id, site=self.site)
        self.assertEqual(final["state"], "succeeded", final)
        self.assertEqual(self.first["candidates"]["A"], final["candidates"]["A"])
        self.assertEqual(initial, snapshot(self.output / "A"))
        self.assertEqual([c["started"] for c in managed_views.refresh(Ledger(), self.run_id)["candidates"]],
                         [5, 5])
        events = managed_jobs.history(Ledger(), self.run_id)
        self.assertEqual(sorted(e["candidate"] for e in events if e["kind"] == "v5"), ["A", "B", "B"])
        self.assertEqual(managed_recovery.retry(Ledger(), **self.request), ids[0])
        self.assertEqual(self.ledger.lookup(self.project, "retry"), self.run_id)

    def test_linked_output_and_lock_never_moved(self):
        for path in (self.output / "A/conformers.json", self.output / "B/state.json",
                     self.output / ".workflow.guard_cand_B.lock"):
            original = path.with_name("saved")
            data = path.read_bytes()
            path.rename(original)
            path.symlink_to(original)
            with self.subTest(name=str(path)), self.assertRaises(Conflict):
                managed_recovery.retry(self.ledger, **self.request)
            self.assertTrue(path.is_symlink())
            self.assertEqual(original.read_bytes(), data)
            path.unlink()
            original.rename(path)
        self.assertFalse(list(self.output.glob(".failed-*")))
