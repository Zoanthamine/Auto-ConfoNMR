"""Check admission, reservation and one simulated lifecycle against an actual P05 freeze."""
from unittest.mock import patch

from test_freeze_local import LocalCase, snapshot
from test_plan_budget import LIMITS, REQUEST


class FrozenFlowTests(LocalCase):
    def setUp(self):
        super().setUp()
        from local_ledger import Ledger
        self.enterContext(patch("ledger_store._directory", return_value=self.root / "private"))
        self.db = Ledger.initialize(LIMITS)
        self.project = self.root / "本地　项目"
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.site["scratch_root"] = str(scratch)
        _, receipt = self.create(request=dict(REQUEST, concurrent=2))
        self.args = dict(key="user-request", candidates=["B", "A"], site=self.site,
                         freeze_id=receipt["freeze_id"])
        self.live = dict(site=self.site, observation=dict(limits=LIMITS))

    def test_drift_does_not_start_or_forget_accepted_work(self):
        run_id = self.db.admit(self.project, **self.args)
        attempt = self.db.attempts(run_id)[0]["attempt_id"]
        manager = self.db.supervise()
        job = self.project / "job.json"
        job.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            manager.reserve(attempt, **self.live)
        self.assertEqual(self.db.reservations(), [])
        self.assertEqual(self.db.lookup(self.project, "user-request"), run_id)

    def test_freeze_is_unchanged_after_simulated_exit(self):
        from ledger_dispatch import Worker
        from local_ledger import Conflict, Ledger
        before = snapshot(self.project)
        run = self.db.admit(self.project, **self.args)
        attempt = self.db.attempts(run)[0]["attempt_id"]
        manager = self.db.supervise()
        worker = Worker(owner=self.db.owner, instance="test", boot_id="boot", pid=123,
                        start_ticks=1, pgid=123, unit="test-1")
        manager.reserve(attempt, **self.live)
        manager.register(attempt, worker)
        token = manager.grant(attempt, worker, **self.live)
        manager.simulate(attempt, worker, token, **self.live)
        db = Ledger()
        self.assertEqual(db.admit(self.project, **self.args), run)
        with self.assertRaises(Conflict):
            db.admit(self.project, **dict(self.args, candidates=["A"], key="other"))
        self.assertEqual([r["state"] for r in db.attempts(run)], ["exited", "queued"])
        self.assertEqual([e["state"] for e in db.events() if e["candidate"] == "A"],
                         ["queued", "reserved", "registered", "permitted", "consumed", "exited"])
        self.assertNotIn(token, str(db.events()))
        self.assertEqual(db.reservations(), [])
        self.assertEqual(snapshot(self.project), before)
