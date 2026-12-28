"""T21. Exercise cancellation at each durable boundary without real software."""
from dataclasses import replace
from unittest.mock import patch

from ledger_fixtures import LedgerCase, NOW
from local_ledger import Conflict, Ledger


class CancelTests(LedgerCase):
    def setUp(self):
        super().setUp()
        import managed_jobs as jobs
        self.jobs = jobs
        self.run_id = self.admit()
        self.aid, self.bid = self.ids(self.run_id)
        self.manager = self.db.supervise()
        self.worker_id = replace(self.worker(), instance=self.db._store.instance, unit=self.aid)
        self.enterContext(patch("managed_unit.matches", return_value=True))
        self.enterContext(patch("managed_unit.current", return_value=self.worker_id))

    def row(self):
        return self.jobs.status(Ledger(), self.run_id)[0]

    def request(self):
        row = self.row()
        return {k: row[k] for k in ("run_id", "candidate", "attempt_id", "version")}

    def cancel(self, **changes):
        self.jobs.cancel(Ledger(), **{**self.request(), **changes})

    def grant(self):
        self.manager.reserve(self.aid, **NOW)
        self.manager.register(self.aid, self.worker_id)
        return self.manager.grant(self.aid, self.worker_id, **NOW)

    def test_queue_cancel_is_atomic_and_keeps_other_candidate(self):
        self.cancel()
        self.assertEqual(self.row()["outcome"], "cancelled")
        self.assertFalse(self.row()["receipt"]["started"])
        self.assertEqual(self.db.reservations(), [])
        with self.assertRaises(Conflict):
            self.manager.reserve(self.aid, **NOW)
        self.manager.reserve(self.bid, **NOW)
        self.assertEqual([a["attempt_id"] for a in self.db.reservations()], [self.bid])

    def test_stale_version_and_wrong_subject_cannot_cancel(self):
        old = self.request()
        self.grant()
        for change in [old, dict(candidate="B"), dict(attempt_id=self.bid),
                       dict(run_id="other"), dict(version=True)]:
            with self.assertRaises(Conflict):
                self.cancel(**change)
        self.assertEqual(self.row()["state"], "permitted")
        self.assertEqual(len(self.db.reservations()), 1)

    def test_reserved_cannot_register_after_cancel(self):
        self.manager.reserve(self.aid, **NOW)
        self.cancel()
        with self.assertRaises(Conflict):
            self.manager.register(self.aid, self.worker_id)

    def test_permitted_cannot_consume_after_cancel(self):
        token = self.grant()
        self.cancel()
        with self.assertRaises(Conflict):
            self.manager.simulate(self.aid, self.worker_id, token, **NOW)
        self.assertEqual(self.db.reservations(), [])

    def exercise(self, code=0, *, cancel=False, signal=False, empty=True):
        token = self.grant()
        session = self.jobs.Session(self.manager, self.aid, self.worker_id)

        def observe(process, *, pulse, authorize):
            with self.db._store.transaction("fixture") as db:
                db.execute("UPDATE units SET child='{}' WHERE attempt_id=?", (self.aid,))
            self.assertFalse(pulse())
            if cancel:
                self.cancel()
                self.assertTrue(pulse())
                self.assertEqual(len(self.db.reservations()), 1)
                self.assertIsNone(self.row()["outcome"])
                with self.assertRaises(Conflict):
                    self.cancel()
            if signal:
                with authorize():
                    pass
            return dict(returncode=code, empty=empty,
                        signals=[dict(signal="SIGTERM")] if signal else [],
                        reaped=[dict(pid=process.pid, returncode=code)])
        with patch("managed_unit.arm"), patch("managed_unit.monitor", side_effect=observe), \
                patch("managed_jobs._spawn") as launch:
            launch.return_value.pid = 123
            session.run(token, **NOW)
            launch.assert_called_once()

    def test_consumed_cancel_needs_full_exit_evidence(self):
        with self.assertRaises(Conflict):
            self.exercise(-15, cancel=True, signal=True, empty=False)
        self.assertEqual(len(self.db.reservations()), 1)
        self.assertIsNone(self.row()["receipt"])

    def test_signalled_and_reaped(self):
        self.exercise(-15, cancel=True, signal=True)
        self.assertEqual(self.row()["outcome"], "cancelled")
        self.assertEqual(self.row()["receipt"]["returncode"], -15)
        self.assertEqual(self.db.reservations(), [])

    def test_natural_exit_before_signal_stays_unverified(self):
        self.exercise(cancel=True)
        self.assertEqual(self.row()["outcome"], "verifying")
        self.assertEqual(self.db.reservations(), [])
        with self.assertRaises(Conflict):
            self.cancel()

    def test_nonzero_without_signal_is_failure(self):
        self.exercise(23)
        self.assertEqual(self.row()["outcome"], "failed")
        self.assertEqual(self.row()["receipt"]["returncode"], 23)

    def test_cancel_after_consume_before_entry(self):
        token = self.grant()
        session = self.jobs.Session(self.manager, self.aid, self.worker_id)
        with patch("managed_unit.arm", side_effect=self.cancel), patch("managed_jobs._spawn") as launch:
            session.run(token, **NOW)
            launch.assert_not_called()
        self.assertEqual(self.row()["outcome"], "cancelled")
        self.assertFalse(self.row()["receipt"]["started"])
        self.assertEqual(self.db.reservations(), [])
