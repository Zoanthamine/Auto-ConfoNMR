"""T20. Count entries outside SQLite at both sides of every durable transition."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
from unittest.mock import patch

from ledger_fixtures import GIB, LIMITS, NOW, LedgerCase, PowerLoss, interrupt


class PermitTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.entry = self.enterContext(patch("ledger_dispatch._simulated_entry"))
        self.manager = self.db.supervise()
        self.w = self.worker()

    def register(self, aid):
        self.manager.reserve(aid, **NOW)
        self.manager.register(aid, self.w)

    def test_competing_consumers_have_one_entry_and_no_transaction_during_callback(self):
        from local_ledger import Conflict
        run = self.admit()
        a, b = self.ids(run)
        self.register(a)
        permit = self.manager.grant(a, self.w, **NOW)
        gate = threading.Barrier(8, timeout=20)

        def callback(aid):
            self.assertEqual(aid, a)
            self.assertEqual(self.db.attempts(run)[0]["state"], "consumed")
            self.manager.reserve(b, **NOW)  # Must be able to commit from another connection.

        self.entry.side_effect = callback

        def invoke(_):
            gate.wait()
            try:
                self.manager.simulate(a, self.w, permit, **NOW)
                return True
            except Conflict:
                return False

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(invoke, range(8))).count(True), 1)
        self.entry.assert_called_once_with(a)
        self.assertEqual(self.db.attempts(run)[0]["state"], "exited")
        self.assertEqual([r["attempt_id"] for r in self.db.reservations()], [b])
        with self.assertRaises(Conflict):
            self.admit("new-key", ["A"])

    def test_no_grant_out_of_order_cross_worker_or_cross_attempt(self):
        from local_ledger import Conflict
        a, b = self.ids(self.admit())
        with self.assertRaises(Conflict):
            self.manager.register(a, self.w)
        self.register(a)
        self.manager.reserve(b, **NOW)
        with self.assertRaises(Conflict):
            self.manager.register(b, self.w)
        with self.assertRaises(Conflict):
            self.manager.grant(a, replace(self.w, start_ticks=999), **NOW)
        permit = self.manager.grant(a, self.w, **NOW)
        self.manager.register(b, self.worker(2))
        for aid, worker, token in ((a, self.w, "wrong"), (b, self.worker(2), permit),
                                   (a, replace(self.w, unit="wrong"), permit)):
            with self.subTest(aid=aid), self.assertRaises(Conflict):
                self.manager.simulate(aid, worker, token, **NOW)
        self.entry.assert_not_called()

    def test_capacity_and_freeze_rechecked_at_grant_and_consume(self):
        from ledger_capacity import CapacityError
        aid = self.ids(self.admit())[0]
        self.register(aid)
        low = dict(site={}, observation=dict(limits=dict(LIMITS, available_bytes=16*GIB-1)))
        with self.assertRaises(CapacityError):
            self.manager.grant(aid, self.w, **low)
        token = self.manager.grant(aid, self.w, **NOW)
        with self.assertRaises(CapacityError):
            self.manager.simulate(aid, self.w, token, **low)
        self.verify.side_effect = ValueError("tool drift")
        with self.assertRaisesRegex(ValueError, "drift"):
            self.manager.simulate(aid, self.w, token, **NOW)
        self.entry.assert_not_called()

    def test_invalid_worker_and_reused_process_cannot_claim_a_permit(self):
        from local_ledger import Conflict
        a, b = self.ids(self.admit())
        self.manager.reserve(a, **NOW)
        for fields in (dict(owner="somebody-else"), dict(start_ticks=True), dict(pid=0),
                       dict(boot_id=""), dict(unit=" "), dict(instance="bad\n"), dict(pgid=-1)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.manager.register(a, replace(self.w, **fields))
        self.manager.register(a, self.w)
        self.manager.reserve(b, **NOW)
        with self.assertRaises(Conflict):
            self.manager.register(b, replace(self.w, unit="different", pgid=777))
        token = self.manager.grant(a, self.w, **NOW)
        for invalid in (None, "", True, [token]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.manager.simulate(a, self.w, invalid, **NOW)
        self.entry.assert_not_called()

    def test_takeover_while_simulating_cannot_commit_a_late_exit(self):
        from local_ledger import Conflict
        run = self.admit()
        a = self.ids(run)[0]
        self.register(a)
        permit = self.manager.grant(a, self.w, **NOW)
        self.entry.side_effect = lambda _: self.db.supervise()
        with self.assertRaises(Conflict):
            self.manager.simulate(a, self.w, permit, **NOW)
        pending, = self.db.reservations()
        self.assertTrue(pending["uncertain"])
        self.assertEqual(pending["state"], "consumed")
        self.entry.assert_called_once_with(a)

    def test_takeover_between_commit_and_entry_blocks_stale_caller(self):
        from local_ledger import Conflict
        aid = self.ids(self.admit())[0]
        self.register(aid)
        permit = self.manager.grant(aid, self.w, **NOW)

        def takeover(name):
            if name == "entry.before":
                self.db.supervise()

        with patch("ledger_store._checkpoint", side_effect=takeover), self.assertRaises(Conflict):
            self.manager.simulate(aid, self.w, permit, **NOW)
        self.entry.assert_not_called()
        self.assertTrue(self.db.reservations()[0]["uncertain"])

    def test_unreadable_ledger_between_commit_and_entry_stops_dispatch(self):
        aid = self.ids(self.admit())[0]
        self.register(aid)
        permit = self.manager.grant(aid, self.w, **NOW)

        def disconnect(name):
            if name == "entry.before":
                (self.state / "instance").rename(self.state / "disconnected")

        with patch("ledger_store._checkpoint", side_effect=disconnect), self.assertRaises(OSError):
            self.manager.simulate(aid, self.w, permit, **NOW)
        self.entry.assert_not_called()

    def test_restart_fences_old_supervisor_and_retains_unknown_claims(self):
        from ledger_capacity import CapacityError
        from local_ledger import Ledger, Conflict
        a, b = self.ids(self.admit())
        self.register(a)
        token = self.manager.grant(a, self.w, **NOW)
        self.manager.reserve(b, **NOW)
        reopened = Ledger()
        new = reopened.supervise()
        self.assertTrue(all(row["uncertain"] for row in reopened.reservations()))
        for manager in (self.manager, new):
            with self.assertRaises(Conflict):
                manager.simulate(a, self.w, token, **NOW)
            with self.assertRaises(Conflict):
                manager.register(b, self.worker(2))
        other = self.ids(self.admit(project=self.other))[0]
        with self.assertRaises(CapacityError):
            new.reserve(other, **NOW)
        self.entry.assert_not_called()

    def test_callback_crash_never_retries_or_releases(self):
        from local_ledger import Conflict
        a = self.ids(self.admit())[0]
        self.register(a)
        token = self.manager.grant(a, self.w, **NOW)
        self.entry.side_effect = PowerLoss
        with self.assertRaises(PowerLoss):
            self.manager.simulate(a, self.w, token, **NOW)
        with self.assertRaises(Conflict):
            self.manager.simulate(a, self.w, token, **NOW)
        self.db.supervise()
        self.assertTrue(self.db.reservations()[0]["uncertain"])
        self.entry.assert_called_once_with(a)


class FaultMatrixTests(LedgerCase):
    def exercise(self, point, expected, calls):
        from local_ledger import Ledger, Conflict
        project = self.root / point
        manager = self.db.supervise()
        w = self.worker(self.index)
        with patch("ledger_dispatch._simulated_entry") as entry:
            with interrupt(point), self.assertRaises(PowerLoss):
                run = self.admit(project=project, candidates=["A"])
                a = self.ids(run)[0]
                manager.reserve(a, **NOW)
                manager.register(a, w)
                permit = manager.grant(a, w, **NOW)
                manager.simulate(a, w, permit, **NOW)
            db = Ledger()
            found = db.lookup(project, "client")
            if expected is None:
                self.assertIsNone(found)
                self.assertEqual(db.events(), [])
            else:
                self.assertEqual(self.admit(project=project, candidates=["A"]), found)
                row, = db.attempts(found)
                self.assertEqual(row["state"], expected)
                self.assertEqual(db.events()[-1]["state"], expected)
                takeover = db.supervise()
                active = expected not in ("queued", "exited")
                self.assertEqual(len(db.reservations()), int(active))
                self.assertEqual(db.attempts(found)[0]["uncertain"], active)
                with self.assertRaises(Conflict):
                    takeover.simulate(row["attempt_id"], w, "stale", **NOW)
            self.assertEqual(entry.call_count, calls)

    def test_both_sides_of_commit_and_lost_responses(self):
        from local_ledger import Ledger
        transitions = [("admit", "queued"), ("reserve", "reserved"), ("register", "registered"),
                       ("grant", "permitted"), ("consume", "consumed"), ("exit", "exited")]
        matrix = [("entry.before", "consumed", 0), ("entry.after", "consumed", 1)]
        previous = None
        for op, state in transitions:
            matrix.extend([(op + ".before_commit", previous, int(op == "exit")),
                           (op + ".after_commit", state, int(op == "exit"))])
            previous = state
        for self.index, (point, expected, calls) in enumerate(matrix, start=1):
            with self.subTest(point=point), patch("ledger_store._directory", return_value=self.root / str(self.index)):
                self.db = Ledger.initialize(LIMITS)
                self.exercise(point, expected, calls)
