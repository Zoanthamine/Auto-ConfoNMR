"""Review regressions for transient capacity and tool dispatch after cancellation."""
from dataclasses import replace
import io
from unittest.mock import patch

from ledger_fixtures import LedgerCase, NOW
from local_ledger import Conflict
import managed_host
import managed_jobs as jobs
import managed_v5


class BoundaryTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.run_id = self.admit()
        self.aid, self.bid = self.ids(self.run_id)
        self.manager = self.db.supervise()
        self.instance = self.db._store.instance
        self.owner = replace(self.worker(), instance=self.instance, unit=self.aid)
        self.enterContext(patch("managed_unit.current", return_value=self.owner))
        self.enterContext(patch("managed_unit.matches", return_value=True))
        self.enterContext(patch("managed_views.refresh"))
        self.enterContext(patch("managed_unit.arm"))
        self.enterContext(patch("managed_resources.costs", return_value={}))
        self.spawn = self.enterContext(patch("managed_jobs._spawn"))
        self.spawn.return_value.pid = 444
        self.monitor = self.enterContext(patch("managed_unit.monitor", return_value=dict(
            returncode=0, empty=True, signals=[], reaped=[dict(pid=444, returncode=0)])))

    def serve(self):
        managed_host._serve(self.db, instance=self.instance, epoch=self.manager._epoch, aid=self.aid,
                            site={}, estimates={})

    def cancel(self):
        row = jobs.status(self.db, self.run_id)[0]
        jobs.cancel(self.db, run_id=self.run_id, attempt_id=self.aid,
                    candidate="A", version=row["version"])

    def shortfall(self, phase):
        sufficient = NOW["observation"]
        short = dict(limits=dict(sufficient["limits"], available_bytes=1))
        seen = []

        def observe(*args):
            state = self.db.attempts(self.run_id)[0]["state"]
            seen.append(state)
            return short if state == phase and seen.count(state) == 1 else sufficient

        with patch("managed_resources.observe", side_effect=observe), patch("time.sleep"):
            self.serve()
        self.assertEqual(seen.count(phase), 2)
        self.spawn.assert_called_once()
        self.assertEqual(self.db.reservations(), [])

    def test_capacity_falls_before_grant(self):
        self.shortfall("registered")

    def test_capacity_falls_before_consumption(self):
        self.shortfall("permitted")

    def test_do_not_retry_a_failure_after_consumption(self):
        from ledger_capacity import CapacityError
        self.monitor.side_effect = CapacityError("post-entry")
        with patch("managed_resources.observe", return_value=NOW["observation"]), \
                self.assertRaises(CapacityError):
            self.serve()
        self.spawn.assert_called_once()
        self.assertTrue(self.db.reservations()[0]["uncertain"])

    def test_no_repeated_probes_when_project_is_full(self):
        # Make the global pool full with the sibling and an unrelated project.
        other = self.ids(self.admit(project=self.other))[0]
        for aid in (self.bid, other):
            self.manager.reserve(aid, **NOW)
        self.verify.reset_mock()
        with patch("managed_resources.observe", return_value=NOW["observation"]), \
                patch("time.sleep", side_effect=[None, TimeoutError]), self.assertRaises(TimeoutError):
            self.serve()
        self.verify.assert_not_called()
        self.spawn.assert_not_called()

    def test_no_started_event_for_a_new_tool_after_cancel(self):
        self.manager.reserve(self.aid, **NOW)
        self.manager.register(self.aid, self.owner)
        token = self.manager.grant(self.aid, self.owner, **NOW)
        self.manager._consume(self.aid, self.owner, token, managed=True, **NOW)
        jobs.Session(self.manager, self.aid, self.owner)._claim_entry()
        def v5(path, cid, event, **kwargs):
            event("started", argv=["first"])
            event("finished", argv=["first"], returncode=0)
            self.cancel()
            event("started", argv=["must-not-run"])
            self.fail("A cancelled attempt was allowed to launch another tool")
        argv = ["managed_v5.py", "run", str(self.project / "job.json"), "--candidate", "A"]
        with patch("os.getppid", return_value=self.owner.pid, create=True), \
                patch("sys.stdin", io.StringIO(self.aid)), patch("sys.argv", argv), \
                patch("managed_v5._frozen", side_effect=v5), self.assertRaises(Conflict):
            managed_v5._main()
        history = jobs.history(self.db, self.run_id)
        self.assertEqual([e["kind"] for e in history[-2:]], ["cancel", "tool_withheld"])

    def test_python_exit_is_not_proof_that_v5_was_reached(self):
        with patch("managed_resources.observe", return_value=NOW["observation"]):
            self.serve()
        row = jobs.status(self.db, self.run_id)[0]
        self.assertFalse(row["receipt"]["v5_authorized"])
        self.assertNotEqual(row["outcome"], "verifying")


    def test_only_matching_parent_can_claim_the_exact_approved_worker_once(self):
        self.manager.reserve(self.aid, **NOW)
        self.manager.register(self.aid, self.owner)
        token = self.manager.grant(self.aid, self.owner, **NOW)
        self.manager._consume(self.aid, self.owner, token, managed=True, **NOW)
        jobs.Session(self.manager, self.aid, self.owner)._claim_entry()
        args = managed_v5._argv(self.project, "A")
        with patch("os.getppid", return_value=self.owner.pid + 10, create=True):
            with self.assertRaises(Conflict):
                managed_v5._enter(self.db, self.aid, args)
        with patch("os.getppid", return_value=self.owner.pid, create=True):
            for wrong in (managed_v5._argv(self.project, "B"), managed_v5._argv(self.other, "A"),
                          [*args, "--force"]):
                with self.subTest(args=wrong), self.assertRaises(Conflict):
                    managed_v5._enter(self.db, self.aid, wrong)
            managed_v5._enter(self.db, self.aid, args)
            with self.assertRaises(Conflict):
                managed_v5._enter(self.db, self.aid, args)
        self.spawn.assert_not_called()
