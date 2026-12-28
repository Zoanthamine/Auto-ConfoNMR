"""T24. Explicit retries keep the exited attempt, its events and the original run."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sqlite3
from unittest.mock import patch

import ledger_store as store
from ledger_fixtures import FREEZE, LedgerCase, NOW, PowerLoss, interrupt
import local_ledger as local
import managed_jobs as jobs


class RetryTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.run_id = self.admit()
        self.a, self.b = self.ids(self.run_id)
        self.name = os.path.normcase(str(self.project))
        self.archive = {"files": {"log": "b" * 64}}
        self.request = dict(project=self.name, key="again", freeze_id=FREEZE, run_id=self.run_id,
                            candidate="B", attempt_id=self.b)

    def exit(self, aid, **changes):
        # Represent an authorized P07 child. No software is launched.
        receipt = dict(started=True, v5_authorized=True, returncode=7, empty=True,
                       signals=[], reaped=[dict(pid=101, returncode=7)])
        with self.db._store.transaction("fixture") as db:
            db.execute("INSERT INTO units(attempt_id,entry,child) VALUES(?,1,?)",
                       (aid, store.encode(dict(pid=101, unit=aid))))
            jobs._exit(db, aid, "failed", dict(receipt, **changes))
        self.request.update(attempt_id=aid, version=jobs.status(self.db, self.run_id)[1]["version"])

    def retry(self, **changes):
        with self.db._store.transaction("retry") as db:
            return local._retry_commit(db, archive=self.archive, **{**self.request, **changes})

    def test_default_version_and_active_claim_invariant(self):
        with self.db._store.transaction("fixture") as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE attempts SET current=NULL WHERE candidate='B'")

    def test_only_b_advances_without_losing_events_or_replaying_a(self):
        self.exit(self.b)
        before = jobs.history(self.db, self.run_id)
        new = self.retry()
        self.assertNotIn(new, (self.a, self.b))
        self.assertEqual(self.ids(self.run_id), [self.a, new])
        self.assertEqual(self.db.lookup(self.project, "again"), self.run_id)
        self.assertEqual(self.admit(), self.run_id)
        with self.assertRaises(local.Conflict):
            self.admit(key="fresh", candidates=["B"])
        with self.assertRaises(local.Conflict):
            self.retry(key="another")
        with self.db._store.transaction("late") as db:
            jobs._report(db, self.b, 1, "started", {}, active=False)
        statuses = jobs.status(local.Ledger(), self.run_id)
        self.assertEqual([row["attempt_id"] for row in statuses], [self.a, new])
        self.assertEqual(statuses[1]["state"], "queued")
        self.assertIsNone(statuses[1]["receipt"])
        history = jobs.history(self.db, self.run_id)
        self.assertEqual(history[:-2], before)
        self.assertEqual(history[-2]["data"], dict(previous=self.b, archive=self.archive))
        self.assertEqual(history[-1]["kind"], "late")
        with self.db._store.transaction() as db:
            self.assertEqual(json.loads(db.execute("SELECT receipt FROM units WHERE attempt_id=?",
                                                   (self.b,)).fetchone()[0])["returncode"], 7)

    def test_repeated_failure_does_not_change_previous_key(self):
        self.exit(self.b)
        old = self.request.copy()
        new = self.retry()
        self.exit(new)
        latest = self.retry(key="third")
        self.assertEqual(self.retry(**old), new)
        self.assertEqual(self.ids(self.run_id), [self.a, latest])

    def test_replay_is_exact_and_cannot_cross_request_namespaces(self):
        self.exit(self.b)
        with self.assertRaises(local.Conflict):
            self.retry(key="client")
        for args in (dict(candidate="A"), dict(attempt_id=self.a), dict(run_id="other"),
                     dict(freeze_id="d" * 64), dict(version=self.request["version"] + 1)):
            with self.subTest(args=args), self.assertRaises(local.Conflict):
                self.retry(**args)
        self.retry()
        with self.assertRaises(local.Conflict):
            self.admit(key="again", candidates=["B"])
        with self.assertRaises(local.Conflict):
            self.retry(version=self.request["version"] + 1)
        self.assertNotEqual(self.admit(key="again", project=self.other), self.run_id)

    def test_no_retry_of_active_or_uncertain_attempts(self):
        manager = self.db.supervise()
        manager.reserve(self.b, **NOW)
        for _ in range(2):
            row = jobs.status(self.db, self.run_id)[1]
            with self.assertRaises(local.Conflict):
                self.retry(version=row["version"])
            self.db.supervise()
        self.assertEqual(len(self.db.reservations()), 1)

    def test_never_retry_cancelled(self):
        row = jobs.status(self.db, self.run_id)[1]
        jobs.cancel(self.db, run_id=self.run_id, candidate="B", attempt_id=self.b, version=row["version"])
        with self.assertRaises(local.Conflict):
            self.retry(version=jobs.status(self.db, self.run_id)[1]["version"])

    def test_no_retry_without_authorized_failure_and_exact_exit(self):
        for changes in (dict(started=False), dict(v5_authorized=False), dict(empty=False),
                        dict(returncode=0), dict(returncode=True), dict(reaped=[]),
                        dict(signals=[dict(pid=101, signal="SIGTERM")])):
            with self.subTest(changes=changes):
                self.exit(self.b, **changes)
                with self.assertRaises(local.Conflict):
                    self.retry()
                with self.db._store.transaction("fixture") as db:
                    db.execute("DELETE FROM units WHERE attempt_id=?", (self.b,))
        self.exit(self.b)
        with self.db._store.transaction("fixture") as db:
            db.execute("DELETE FROM details WHERE seq=?", (self.request["version"],))
        with self.assertRaises(local.Conflict):
            self.retry()

    def test_only_zero_clean_exit_enters_verification(self):
        with self.db._store.transaction("fixture") as db:
            db.execute("INSERT INTO units(attempt_id,entry,child) VALUES(?,1,?)",
                       (self.b, store.encode(dict(pid=101, unit=self.b))))
            for code, signals, valid in ((0, [], True), (0, [dict(pid=101)], False),
                                         (3, [], False), (False, [], False)):
                jobs._exit(db, self.b, "verifying",
                           dict(started=True, v5_authorized=True, returncode=code, empty=True,
                                signals=signals, reaped=[dict(pid=101, returncode=code)]))
                row = jobs._rows(db, self.run_id)[1]
                self.assertEqual(local._confirmed_exit(db, row, "verifying"), valid)
                self.assertFalse(local._confirmed_exit(db, row, "failed"))

    def test_same_key_race_recovers_one_attempt(self):
        self.exit(self.b)
        with ThreadPoolExecutor(6) as pool:
            winners = set(pool.map(lambda _: self.retry(), range(6)))
        self.assertEqual(winners, {self.ids(self.run_id)[1]})
        self.assertEqual(len(jobs.history(self.db, self.run_id)), 4)

    def test_different_keys_race_has_only_one_winner(self):
        self.exit(self.b)

        def request(n):
            try:
                return self.retry(key=str(n))
            except local.Conflict:
                return None

        with ThreadPoolExecutor(6) as pool:
            winners = list(filter(None, pool.map(request, range(6))))
        self.assertEqual(winners, [self.ids(self.run_id)[1]])

    def test_commit_boundaries_preserve_claim_or_retry_response(self):
        self.exit(self.b)
        with interrupt("retry.before_commit"), self.assertRaises(PowerLoss):
            self.retry()
        self.assertEqual(self.ids(self.run_id), [self.a, self.b])
        self.assertIsNone(self.db.lookup(self.project, "again"))
        with interrupt("retry.after_commit"), self.assertRaises(PowerLoss):
            self.retry()
        self.db = local.Ledger()
        self.verify.side_effect = AssertionError("lost response must not probe")
        with self.db._store.transaction() as db:
            self.assertEqual(local._retry_existing(db, **self.request), self.ids(self.run_id)[1])
        self.assertEqual(self.retry(), self.ids(self.run_id)[1])


class UpgradeTests(LedgerCase):
    def setUp(self):
        with patch.object(store, "VERSION", 2, create=True):
            super().setUp()

    def test_old_ledger_reads_without_upgrade_and_rebuild_requires_quiescence(self):
        run = self.admit()
        aid, _ = self.ids(run)
        self.db.supervise().reserve(aid, **NOW)
        before = self.db.events()
        with self.assertRaises(ValueError):
            jobs.upgrade(local.Ledger())
        self.assertEqual(local.Ledger().events(), before)
        self.assertEqual(len(self.db.reservations()), 1)
        with self.db._store.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_explicit_atomic_upgrade_keeps_all_foreign_keys_and_retry_guards(self):
        run = self.admit()
        for row in jobs.status(self.db, run):
            jobs.cancel(self.db, **{key: row[key] for key in ("run_id", "candidate", "attempt_id", "version")})
        before = jobs.history(self.db, run)
        with interrupt("upgrade.before_commit"), self.assertRaises(PowerLoss):
            jobs.upgrade(self.db)
        self.assertEqual(jobs.history(local.Ledger(), run), before)
        with self.db._store.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
        jobs.upgrade(self.db)
        jobs.upgrade(local.Ledger())
        with self.db._store.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
        self.assertEqual(jobs.history(local.Ledger(), run), before)
        self.assertEqual(self.admit(), run)
        with self.assertRaises(local.Conflict):
            self.admit(key="new")
