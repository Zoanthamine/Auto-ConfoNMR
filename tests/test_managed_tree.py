"""Connect a genuine detached Linux descendant to a private SQLite ledger."""
from pathlib import Path
import subprocess
import sys
import time
import unittest

from ledger_fixtures import LedgerCase
from local_ledger import Ledger


@unittest.skipUnless(sys.platform == "linux", "Requires Linux wait and pidfd support")
class TreeTests(LedgerCase):
    def test_reconnect_after_leader_exit_preserves_charge_until_reaped(self):
        from managed_jobs import status, cancel
        run = self.admit(candidates=["A"])
        script = Path(__file__).resolve().with_name("managed_ledger_case.py")
        supervisor = subprocess.Popen([sys.executable, "-IB", str(script), run],
                                      start_new_session=True, cwd=self.root,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 5
            while not (self.root / "ready").exists() or not status(self.db, run)[0]["heartbeat"]:
                self.assertIsNone(supervisor.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
            ledger = Ledger()
            row, = status(ledger, run)
            self.assertEqual(row["state"], "consumed")
            self.assertEqual(len(ledger.reservations()), 1)
            cancel(ledger, **{k: row[k] for k in ("run_id", "candidate", "attempt_id", "version")})
            self.assertEqual(supervisor.wait(timeout=5), 0)
            final, = status(Ledger(), run)
            self.assertEqual(final["outcome"], "cancelled")
            self.assertEqual(final["receipt"]["returncode"], 0)
            adopted = int((self.root / "adopted").read_text())
            self.assertIn(dict(pid=adopted, returncode=-15), final["receipt"]["reaped"])
            self.assertEqual(ledger.reservations(), [])
        finally:
            (self.root / "done").touch()
            supervisor.wait(timeout=8)
