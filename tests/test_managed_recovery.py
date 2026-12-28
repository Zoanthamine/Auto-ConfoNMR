"""T22. Missing identity or a stale producer must never manufacture an exit."""
from dataclasses import replace
import json
from unittest.mock import patch

from ledger_fixtures import LedgerCase, NOW
from local_ledger import Conflict, Ledger
import managed_jobs as jobs


class RecoveryTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.run_id = self.admit()
        self.aid, self.bid = self.ids(self.run_id)
        self.manager = self.db.supervise()
        self.worker_id = replace(self.worker(), instance=self.db._store.instance, unit=self.aid)
        self.matches = self.enterContext(patch("managed_unit.matches", return_value=True))
        self.current = self.enterContext(patch("managed_unit.current", return_value=self.worker_id))
        self.manager.reserve(self.aid, **NOW)
        self.manager.register(self.aid, self.worker_id)
        self.permit = self.manager.grant(self.aid, self.worker_id, **NOW)
        self.session = jobs.Session(self.manager, self.aid, self.worker_id)

    def consume(self):
        self.manager._consume(self.aid, self.worker_id, self.permit, managed=True, **NOW)
        self.session._claim_entry()
        self.session.pulse()

    def row(self):
        return jobs.status(Ledger(), self.run_id)[0]

    def cancel(self):
        jobs.cancel(self.db, run_id=self.run_id, candidate="A", attempt_id=self.aid,
                    version=self.row()["version"])

    def test_observation_loss_never_proves_exit_or_unlocks(self):
        self.consume()
        lock = self.root / ".workflow.guard_cand_A"
        lock.mkdir()
        self.matches.return_value = False
        with self.assertRaises(Conflict):
            self.cancel()
        jobs.reconcile(self.db, self.run_id)
        self.assertTrue(self.row()["uncertain"])
        self.assertEqual(self.row()["connection"], "unknown")
        self.assertIsNone(self.row()["receipt"])
        self.assertTrue(lock.is_dir())
        self.assertEqual(len(Ledger().reservations()), 1)
        with self.assertRaises(Conflict):
            self.manager.reserve(self.aid, **NOW)
        with self.assertRaises(Conflict):
            self.session.pulse()

    def test_apparent_reuse_or_changed_worker_is_not_authority(self):
        self.consume()
        self.cancel()
        for key, value in dict(owner="someone", pid=456, boot_id="later", start_ticks=1,
                               pgid=1, unit=self.bid, instance="different").items():
            self.current.return_value = replace(self.worker_id, **{key: value})
            with self.subTest(field=key), self.assertRaises(Conflict):
                with self.session.authorize():
                    self.fail("No signal allowed")
        self.assertEqual(len(self.db.reservations()), 1)

    def test_stale_heartbeat_is_not_an_exit(self):
        self.consume()
        self.assertEqual(self.row()["connection"], "connected")
        version = self.row()["version"]
        with self.db._store.transaction("fixture") as db:
            db.execute("UPDATE units SET heartbeat='2001-01-01T00:00:00+00:00'")
        self.assertEqual(self.row()["connection"], "stale")
        self.assertEqual(self.row()["version"], version)
        self.assertEqual(len(self.db.reservations()), 1)

    def test_takeover_fences_signal_and_late_events_but_allows_other_queue(self):
        self.consume()
        self.cancel()
        other = Ledger().supervise()
        other.reserve(self.bid, **NOW)
        before = jobs.status(self.db, self.run_id)
        with self.assertRaises(Conflict):
            self.session.pulse()
        with self.assertRaises(Conflict):
            with self.session.authorize():
                self.fail("Stale authority")
        self.assertFalse(self.session.report(2, "started", {"cwd": "old"}))
        self.assertEqual(before, jobs.status(self.db, self.run_id))
        self.assertEqual(jobs.history(self.db, self.run_id)[-1]["kind"], "late")
        self.assertEqual(len(self.db.reservations()), 2)

    def test_out_of_order_event_is_audited_without_changing_view(self):
        self.consume()
        old_version = self.row()["version"]
        self.assertTrue(self.session.report(2, "finished", {"returncode": 0}))
        self.assertFalse(self.session.report(1, "started", {}))
        self.assertFalse(self.session.report(2, "finished", {"returncode": 1}))
        events = jobs.history(self.db, self.run_id)
        self.assertEqual([e["kind"] for e in events[-3:]], ["software", "late", "late"])
        self.assertEqual(self.row()["version"], old_version)
        self.assertEqual(jobs.history(self.db, self.run_id, after=events[-2]["seq"]), events[-1:])
        self.assertEqual(events[-1]["candidate"], "A")
        self.assertEqual(events[-1]["attempt_id"], self.aid)
        self.assertEqual(events[-1]["run_id"], self.run_id)
        self.assertTrue(events[-1]["utc"].endswith("+00:00"))
        self.assertNotIn(self.permit, json.dumps(events))

    def test_failed_monitor_leaves_uncertain_charge(self):
        with patch("managed_unit.arm"), patch("managed_jobs._spawn"), \
                patch("managed_unit.monitor", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.session.run(self.permit, **NOW)
        self.assertTrue(self.row()["uncertain"])
        self.assertIsNone(self.row()["receipt"])
        self.assertTrue(self.db.reservations()[0]["uncertain"])


class LegacyTests(LedgerCase):
    def setUp(self):
        with patch("ledger_store.VERSION", 1):
            super().setUp()

    def test_explicit_upgrade_preserves_v1_charges_and_history(self):
        run_id = self.admit()
        aid, _ = self.ids(run_id)
        manager, worker = self.db.supervise(), self.worker()
        manager.reserve(aid, **NOW)
        manager.register(aid, worker)
        manager.grant(aid, worker, **NOW)
        before = self.db.events()
        reopened = Ledger()
        self.assertEqual(reopened.events(), before)
        jobs.upgrade(reopened)
        with self.assertRaisesRegex(ValueError, "Drain"):
            jobs.upgrade(Ledger())
        self.assertEqual(Ledger().events(), before)
        self.assertEqual(jobs.status(reopened, run_id)[0]["state"], "permitted")
        self.assertEqual(len(self.db.reservations()), 1)
