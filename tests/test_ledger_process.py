"""Crash boundaries and concurrent requests across independent Python processes."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from ledger_fixtures import LedgerCase, NOW
from ledger_process import LOST


class LedgerProcessTests(LedgerCase):
    def client(self, point, index=0, count=1):
        script = Path(__file__).resolve().with_name("ledger_process.py")
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(script), point, str(index), str(count)],
            cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, timeout=90,
            env=dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1"),
            encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode, 0 if point == "race" else LOST, result.stderr)
        return result.stdout.strip()

    def check_batch(self, run):
        from local_ledger import Ledger
        db = Ledger()
        self.assertTrue(run)
        self.assertEqual(db.lookup(self.project, "client"), run)
        self.assertEqual(self.admit(candidates=["B", "A"]), run)
        self.assertEqual([a["candidate"] for a in db.attempts(run)], ["A", "B"])
        self.assertEqual([(e["run_id"], e["candidate"], e["state"]) for e in db.events()],
                         [(run, "A", "queued"), (run, "B", "queued")])
        self.assertEqual(db.reservations(), [])

    def test_admit_process_loss_before_commit_rolls_back_both_claims(self):
        from local_ledger import Ledger
        self.assertEqual(self.client("admit.before_commit"), "")
        db = Ledger()
        self.assertIsNone(db.lookup(self.project, "client"))
        self.assertEqual(db.events(), [])
        self.assertEqual(db.reservations(), [])
        self.check_batch(self.admit())

    def test_admit_process_loss_after_commit_recovers_the_original_run(self):
        from local_ledger import Ledger
        self.assertEqual(self.client("admit.after_commit"), "")
        self.check_batch(Ledger().lookup(self.project, "client"))

    def test_admit_independent_processes_contend_for_one_key(self):
        count = 4
        with ThreadPoolExecutor(count) as pool:
            runs = set(pool.map(lambda i: self.client("race", i, count), range(count)))
        self.assertEqual(len(runs), 1)
        self.check_batch(runs.pop())

    def check_consumed(self, point, calls):
        from local_ledger import Conflict, Ledger
        self.assertEqual(self.client(point), "")
        db = Ledger()
        run = db.lookup(self.project, "client")
        first, second = db.attempts(run)
        aid = first["attempt_id"]
        self.assertEqual((first["state"], second["state"]), ("consumed", "queued"))
        manager = db.supervise()
        permit = (self.root / "test-permit").read_text(encoding="ascii")
        with patch("ledger_dispatch._simulated_entry") as replay:
            with self.assertRaises(Conflict):
                manager.simulate(aid, self.worker(), permit, **NOW)
            replay.assert_not_called()
        claim, = db.reservations()
        self.assertEqual(claim["attempt_id"], aid)
        self.assertTrue(claim["uncertain"])
        entries = self.root / "entries"
        observed = entries.read_text(encoding="ascii").splitlines() if entries.exists() else []
        self.assertEqual(observed, [aid] * calls)

    def test_consume_loss_before_entry_holds_capacity_without_a_call(self):
        self.check_consumed("consume.after_commit", 0)

    def test_consume_loss_after_entry_holds_capacity_without_replay(self):
        self.check_consumed("entry.after", 1)
