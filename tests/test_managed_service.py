"""A05. Exercise real claims and read-only SQL with no guardians or chemistry."""
import ast
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from ledger_fixtures import FREEZE, LIMITS, NOW, REQUEST, PowerLoss, interrupt
from managed_contract import ChannelError
from managed_service import operate
from task_query_observer import observe
from test_recovery_flow import FlowCase
from test_studio_engine import call, subject
from test_wsl_jobs import Boundary


ROOT = Path(__file__).resolve().parents[1]


def engine(profile, *, name="first", freeze=FREEZE, channel=None):
    from studio_projects import Site
    from studio_engine import Engine
    site = Site(None if channel else lambda: profile, LIMITS, REQUEST, channel=channel)
    return Engine(site, name, freeze, output_bytes=400, scratch_bytes=300)


def files(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, None if p.is_dir() else p.read_bytes())
            for p in root.rglob("*")}


class Contract(unittest.TestCase):
    def test_no_receiver_or_driver_imports_in_the_use_case(self):
        for name in ("managed_service", "managed_contract", "studio_engine", "wsl_control"):
            tree = ast.parse((ROOT / (name + ".py")).read_bytes())
            names = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
            names.update(a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names)
            if name == "wsl_control":
                self.assertNotIn("studio_engine", names)
            else:
                self.assertFalse(any(n.startswith(("wsl_", "studio_", "web_")) for n in names))
            self.assertFalse(names & {"sqlite3", "subprocess", "managed_host", "managed_jobs"})

    def test_application_only_p11_never_launches_and_query_never_reconciles(self):
        class Target:
            def __init__(self):
                self.events = []

            def admit(self, body, *, whole_project):
                self.events.append(("admit", whole_project))
                return ("attempt",)

            def bound(self, body, *, whole_project):
                self.events.append(("bound", whole_project))
                return "run"

            def snapshot(self, run, after, *, progress):
                self.events.append(("snapshot", run, after, progress))
                return {}

        target = Target()
        body = dict(project="first", freeze_id=FREEZE, key="first", run_id=None, instance=None, after=0)
        operate(target, "admit", dict(body, candidates=["A"]))
        operate(target, "query", body)
        self.assertEqual(target.events, [("admit", False), ("bound", False), ("snapshot", "run", 0, False),
                                        ("bound", False), ("snapshot", "run", 0, False)])
        with self.assertRaisesRegex(ChannelError, "invalid_request"):
            operate(target, "reconcile", body)


class Interruptions(Boundary):
    def setUp(self):
        super().setUp()
        self.launch = self.enterContext(patch("managed_host.launch"))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("no real process")))
        receipt = dict(root=str(self.project), site=self.site["id"], backend="local", freeze_id=FREEZE)
        self.enterContext(patch("local_project._read_record", return_value=receipt))
        self.local = engine(self.site)

    def remote(self):
        return engine(None, channel=self.channel)

    def submit(self, device=None):
        return call(device or self.local, "admit", candidates=["A", "B"])

    def state_of_target(self):
        return files(self.root), len(self.db.events())

    def test_native_cold_request_without_wsl_and_every_query_connection_readonly(self):
        blocked = {p.stem: None for p in ROOT.glob("wsl_*.py")}
        with patch.dict(sys.modules, blocked):
            for name in ("studio_engine", "studio_projects", "studio_runs", "studio_delivery",
                         "managed_service", "managed_linux"):
                sys.modules.pop(name, None)
            import studio_runs
            import studio_delivery
            first = self.submit(engine(self.site))
            fresh = engine(self.site)
            with observe(Inventory(self.root, self.db)) as counted:
                current = call(fresh, "query")
            self.assertGreater(counted["readonly_connections"], 0)
            self.assertEqual(first["attempts"], current["attempts"])
            self.assertFalse(self.process.calls)
            self.launch.assert_called_once()

    def test_claim_and_precommit_failures_leave_no_partial_admission(self):
        for point in ("admit.row", "admit.before_commit"):
            with self.subTest(point=point), interrupt(point), self.assertRaises(PowerLoss):
                self.submit()
            self.error("not_found", call, engine(self.site), "query")
            self.error("not_found", call, self.remote(), "query")
            self.assertFalse(self.db.events())
            self.launch.assert_not_called()

    def test_committed_claim_survives_crash_before_launch_and_is_not_redispatched(self):
        with interrupt("admit.after_commit"), self.assertRaises(PowerLoss):
            self.submit()
        first = call(self.remote(), "query")
        self.assertEqual(self.submit(engine(self.site))["run_id"], first["run_id"])
        self.assertEqual(call(engine(self.site), "query")["attempts"], first["attempts"])
        self.error("conflict", call, self.remote(), "admit", candidates=["A", "B"], key="another")
        self.assertEqual(len(self.db.events()), 2)
        self.launch.assert_not_called()

    def test_response_loss_after_launch_second_window_restart_and_replay(self):
        self.change = lambda action, reply: reply.clear()
        self.error("operation_unknown", self.submit, self.remote())
        self.change = None
        first = call(engine(self.site), "query")
        self.assertEqual(call(self.remote(), "query")["events"], first["events"])
        self.assertEqual(self.submit(self.remote())["attempts"], first["attempts"])
        self.assertEqual(self.submit(engine(self.site))["attempts"], first["attempts"])
        self.assertEqual(len(self.db.events()), 2)
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.kwargs["output_bytes"], 400)
        self.assertEqual(self.launch.call_args.kwargs["scratch_bytes"], 300)

    def test_reserved_launch_interrupted_after_commit_retains_capacity(self):
        def committed(ledger, run, **kwargs):
            ledger.supervise().reserve(kwargs["attempt_ids"][0], **NOW)
        self.launch.side_effect = committed
        with interrupt("reserve.after_commit"), self.assertRaises(PowerLoss):
            self.submit()
        view = call(self.remote(), "query")
        self.assertEqual(view["attempts"][0]["state"], "reserved")
        self.assertEqual(call(engine(self.site), "reconcile", view)["attempts"], view["attempts"])
        self.assertEqual(self.submit(self.remote())["run_id"], view["run_id"])
        self.assertEqual(len(self.db.reservations()), 1)
        self.launch.assert_called_once()

    def test_same_pid_different_start_cannot_cancel_and_only_reconcile_changes_state(self):
        run = self.admit("first")
        aid, _ = self.ids(run)
        manager = self.db.supervise()
        owner = replace(self.worker(), instance=self.db._store.instance, unit=aid)
        manager.reserve(aid, **NOW)
        manager.register(aid, owner)
        token = manager.grant(aid, owner, **NOW)
        with interrupt("consume.after_commit"), self.assertRaises(PowerLoss):
            manager._consume(aid, owner, token, **NOW, managed=True)
        before = self.state_of_target()
        with (patch("managed_unit.sys") as platform,
              patch("managed_unit._worker", return_value=replace(owner, start_ticks=owner.start_ticks + 1)) as probe,
              patch("os.kill") as kill, patch("managed_unit._pidfd") as pidfd):
            platform.platform = "linux"
            observed = call(engine(self.site), "query")
            self.assertEqual(call(self.remote(), "query")["attempts"], observed["attempts"])
            probe.assert_not_called()
            self.assertEqual(before, self.state_of_target())
            self.error("conflict", call, self.local, "cancel", observed, **subject(observed["attempts"][0]))
            self.assertEqual(before, self.state_of_target())
            active = call(self.remote(), "reconcile", observed)
            self.assertEqual(active["attempts"][0]["connection"], "unknown")
            self.assertEqual(self.db.reservations()[0]["uncertain"], True)
            self.assertEqual(len(self.db.events()), before[1] + 1)
            self.assertEqual(self.submit()["attempts"], active["attempts"])
            self.assertEqual(call(engine(self.site), "query")["attempts"], active["attempts"])
            self.assertNotIn(token, str(active))
            self.assertEqual(probe.call_count, 2)
            kill.assert_not_called()
            pidfd.assert_not_called()
            self.launch.assert_not_called()

    def test_conflicts_fail_before_reconciliation_or_change(self):
        first = self.submit()
        before = self.state_of_target()
        with patch("managed_jobs.reconcile") as check, patch("managed_jobs.cancel") as cancel:
            for device in (self.local, self.remote()):
                for field in ("instance", "run_id"):
                    self.error("conflict", call, device, "reconcile", dict(first, **{field: "b"*32}))
                self.error("invalid_request", call, device, "reconcile")
                self.error("conflict", call, device, "reconcile", first, after=999)
                self.error("invalid_request", call, device, "query", root_id="a"*64)
                self.error("invalid_request", call, device, "query", scratch_bytes=2)
                with patch.dict(self.site, id="other"):
                    expected = "conflict" if device is self.local else "site_unavailable"
                    self.error(expected, call, device, "cancel", first, **subject(first["attempts"][0]))
            check.assert_not_called()
            cancel.assert_not_called()
        self.assertEqual(before, self.state_of_target())
        self.launch.assert_called_once()

    def test_foreign_store_is_never_repaired_by_query(self):
        self.submit()
        with self.db._store.transaction("fixture") as db:
            db.execute("UPDATE pool SET owner='other'")
        before = files(self.root)
        self.error("ledger_unavailable", call, self.local, "query")
        self.error("ledger_unavailable", call, self.remote(), "query")
        self.assertEqual(before, files(self.root))
        self.launch.assert_called_once()

    def test_registration_disagreement_blocks_mutation_before_launch_or_cancel(self):
        first = self.submit()
        with self.db._store.transaction("fixture") as db:
            db.execute("UPDATE runs SET members=?", ('["A"]',))
        with patch("managed_jobs.cancel") as cancel:
            self.error("conflict", call, self.local, "cancel", first, **subject(first["attempts"][0]))
            self.error("conflict", self.client.query, "first")
            cancel.assert_not_called()
        self.launch.assert_called_once()

    def test_contradictory_control_event_blocks_every_mutation(self):
        first = self.submit()
        row = first["attempts"][0]
        with self.db._store.transaction("fixture") as db:
            db.execute("UPDATE events SET candidate='B' WHERE seq=?", (row["version"],))
        before = self.state_of_target()
        with patch("managed_jobs.cancel") as cancel, patch("managed_jobs.reconcile") as reconcile:
            for device in self.local, self.remote():
                self.error("conflict", call, device, "query")
                self.error("conflict", call, device, "cancel", first, **subject(row))
                self.error("conflict", call, device, "reconcile", first)
                self.error("conflict", self.submit, device)
            cancel.assert_not_called()
            reconcile.assert_not_called()
        self.assertEqual(before, self.state_of_target())
        self.launch.assert_called_once()

    def test_read_only_open_refuses_journal_and_all_write_transactions(self):
        from local_ledger import Ledger
        self.submit()
        read = Ledger(read_only=True)
        with self.assertRaises(ValueError):
            read.supervise()
        with read._store.transaction() as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
        journal = Path(str(read._store.path) + "-journal")
        journal.write_bytes(b"fixture only")
        before = files(self.root)
        self.error("ledger_unavailable", call, self.local, "query")
        self.assertEqual(before, files(self.root))
        self.launch.assert_called_once()


class Inventory:
    def __init__(self, root, ledger):
        self.root, self.ledger = root, ledger

    def state(self):
        return files(self.root), len(self.ledger.events())


class Completed(FlowCase):
    def create(self, **options):
        self.project = self.root / "p1"
        return super().create(**options)

    def test_terminal_observation_checks_files_without_probing_or_granting_retry(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.execute("A")
            self.execute("B", fail=True)
        device = engine(self.site, name="p1", freeze=self.freeze)
        with patch("site_doctor.diagnose", side_effect=AssertionError("active probe")):
            with observe(Inventory(self.root, self.ledger)) as counted:
                view = call(device, "query")
            self.assertGreater(counted["readonly_connections"], 0)
            self.assertEqual(view["assessment"], "partial_failure")
            self.assertEqual([r["retryable"] for r in view["attempts"]], [False, True])
        (self.project / "project.ini").write_bytes(b"drift")
        with observe(Inventory(self.root, self.ledger)):
            drift = call(device, "query")
        self.assertEqual(drift["assessment"], "blocked")
        self.assertFalse(any(a["retryable"] for a in drift["attempts"]))
        self.assertEqual([r["attempt_id"] for r in view["attempts"]],
                         [r["attempt_id"] for r in drift["attempts"]])
