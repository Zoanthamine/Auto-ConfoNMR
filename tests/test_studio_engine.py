"""T40. Exercise the real ledger and P11 transport with no guardian or real tools."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
import io
import subprocess
from unittest.mock import patch

from ledger_fixtures import LIMITS, REQUEST, FREEZE, NOW
from site_probes import fingerprint
from studio_projects import Site
from test_recovery_flow import FlowCase
from test_wsl_jobs import Boundary
from wsl_protocol import ChannelError
from studio_engine import Engine


def subject(row):
    return {k: row[k] for k in ("candidate", "attempt_id", "version")}


def call(engine, action, view=None, *, key="first", after=0, **options):
    return engine.call(action, key=key, run_id=view and view["run_id"],
                       instance=view and view["instance"], after=after, **options)


class EngineTests(Boundary):
    def setUp(self):
        super().setUp()
        self.launch = self.enterContext(patch("managed_host.launch"))
        self.enterContext(patch("local_project._read_record", return_value=dict(
            root=str(self.project), site=self.site["id"], backend="local", freeze_id=FREEZE)))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("no child")))
        self.engine = self.make(Site(lambda: self.site, LIMITS, REQUEST))
        self.remote = self.make(Site(None, LIMITS, REQUEST, channel=self.channel))

    def make(self, site):
        return Engine(site, "first", FREEZE, output_bytes=400, scratch_bytes=300)

    def test_concurrent_replay_one_launch_independent_cursors_and_cancel(self):
        def submit(_):
            return call(self.engine, "admit", candidates=["A", "B"])
        with ThreadPoolExecutor(3) as pool:
            replies = list(pool.map(submit, range(3)))
        self.launch.assert_called_once()
        first = replies[0]
        self.assertEqual(set(self.launch.call_args.kwargs["attempt_ids"]), set(self.ids(first["run_id"])))
        self.assertEqual({r["run_id"] for r in replies}, {first["run_id"]})
        self.assertEqual(first["assessment"], "incomplete")
        self.assertEqual(first["events"], call(self.remote, "query")["events"])
        self.assertFalse(call(self.engine, "query", first, after=first["cursor"])["events"])
        a = subject(first["attempts"][0])
        updated = call(self.remote, "cancel", first, after=first["cursor"], **a)
        self.assertEqual(updated["attempts"][0]["outcome"], "cancelled")
        self.assertEqual(len(updated["events"]), 1)
        self.error("conflict", call, self.engine, "cancel", first, **a)
        self.assertEqual(self.launch.call_count, 1)

    def test_wsl_lost_reply_is_query_only_and_rejected_views_do_not_launch(self):
        self.change = lambda action, reply: reply.clear()
        self.error("operation_unknown", call, self.remote, "admit", candidates=["A", "B"])
        self.change = None
        result = call(self.remote, "query")
        self.assertEqual(result["run_id"], self.db.lookup(self.project, "first"))
        self.assertEqual(call(self.remote, "admit", candidates=["A", "B"])["run_id"], result["run_id"])
        self.error("conflict", call, self.remote, "admit", candidates=["A"])
        for patch_row in (dict(started=4, finished=3), dict(connection="connected", heartbeat=None),
                          dict(started=False), dict(stage="/private"), dict(extra=True),
                          dict(verified=True), dict(retryable=True), dict(reason="private")):
            def change(action, reply):
                data = reply["result"]["payload"]
                data["attempts"][0].update(patch_row)
                reply["result"]["digest"] = fingerprint([self.process.requests[-1], data])
            self.change = change
            self.error("invalid_response", call, self.remote, "query")
        self.launch.assert_called_once()

    def test_host_only_fields_and_missing_identity_fail_before_side_effects(self):
        for engine in (self.engine, self.remote):
            for action, options in (("admit", dict(candidates=["A"], command="anything")),
                                    ("admit", dict(candidates=["A"], scratch_bytes=1)),
                                    ("admit", dict(candidates=["A", "A"])),
                                    ("query", dict(pid=9)), ("cancel", {}), ("retry", {}), ("launch", {})):
                self.error("invalid_request", call, engine, action, **options)
        self.assertFalse(self.process.calls)
        self.launch.assert_not_called()
        self.assertFalse(self.db.events())

    def test_launch_failure_does_not_authorize_replay(self):
        self.launch.side_effect = OSError()
        self.error("operation_unknown", call, self.engine, "admit", candidates=["A", "B"])
        view = call(self.engine, "query")
        self.assertEqual(view["run_id"], self.db.lookup(self.project, "first"))
        call(self.engine, "admit", candidates=["A", "B"])
        self.launch.assert_called_once()

    def test_partial_legacy_run_cannot_be_adopted_or_cancelled(self):
        run = self.admit("first", ["A"])
        self.error("conflict", call, self.engine, "admit", candidates=["A"])
        self.error("conflict", call, self.engine, "admit", key="second", candidates=["B"])
        old = self.client.query("first")
        self.error("conflict", call, self.remote, "cancel", old, **subject(old["attempts"][0]))
        self.assertEqual(self.db.attempts(run)[0]["state"], "queued")
        self.assertEqual(len(self.db.events()), 1)
        self.launch.assert_not_called()

    def test_stale_or_unknown_consumed_attempt_keeps_its_charge(self):
        run = self.admit("first")
        aid, _ = self.ids(run)
        manager = self.db.supervise()
        identity = replace(self.worker(), instance=self.db._store.instance, unit=aid)
        manager.reserve(aid, **NOW)
        manager.register(aid, identity)
        permit = manager.grant(aid, identity, **NOW)
        manager._consume(aid, identity, permit, **NOW, managed=True)
        with self.db._store.transaction("fixture") as db:
            db.execute("UPDATE units SET heartbeat='2000-01-01T00:00:00+00:00'")
        with patch("managed_unit.matches", return_value=True) as live, patch("os.kill") as kill:
            for available, state in ((True, "stale"), (False, "unknown")):
                live.return_value = available
                before = call(self.remote, "query")
                self.assertEqual(before["attempts"][0]["connection"], "stale")
                view = call(self.remote, "reconcile", before)
                self.assertEqual(view["attempts"][0]["connection"], state)
                self.error("conflict", call, self.engine, "cancel", view, **subject(view["attempts"][0]))
                self.assertEqual(len(self.db.reservations()), 1)
                self.assertNotIn(permit, str(view))
            kill.assert_not_called()
        self.launch.assert_not_called()


class RecoveryTests(FlowCase):
    def create(self, **options):
        self.project = self.root / "p1"
        return super().create(**options)

    def test_same_root_with_changed_site_may_not_cancel_by_key(self):
        engine = Engine(Site(lambda: self.site, LIMITS, REQUEST), "p1", self.freeze,
                        output_bytes=400, scratch_bytes=300)
        view = call(engine, "query")
        with patch.dict(self.site, id="different"), self.assertRaisesRegex(ChannelError, "conflict"):
            call(engine, "cancel", view, **subject(view["attempts"][0]))
        self.assertEqual(self.row("A")["state"], "queued")

    def test_real_partial_evidence_retry_only_failed_attempt(self):
        import wsl_channel
        import wsl_entry
        from test_wsl_channel import COST, TARGET
        channel = wsl_channel.Channel(replace(TARGET, site=self.site["id"]), self.root, COST)
        def receiver(args, *, data, timeout):
            return subprocess.CompletedProcess(args, 0, wsl_entry.respond(data), b"")
        self.enterContext(patch("wsl_entry._identity"))
        self.enterContext(patch("wsl_entry._on_distro_disk", return_value=True))
        self.enterContext(patch("personal_site.load_site", return_value=self.site))
        self.enterContext(patch.object(channel, "_connect", return_value=([], str(self.root), None)))
        preflight = self.enterContext(patch("wsl_channel.windows_volumes", return_value={}))
        self.enterContext(patch("wsl_channel._run", side_effect=receiver))
        engine = Engine(Site(None, LIMITS, REQUEST, channel=channel), "p1", self.freeze,
                        output_bytes=400, scratch_bytes=300)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.execute("A")
            self.execute("B", fail=True)
        state = call(engine, "query")
        preflight.assert_not_called()
        self.assertEqual(state["assessment"], "partial_failure")
        a, b = state["attempts"]
        self.assertTrue(a["verified"] and b["retryable"])
        self.assertEqual(a["coverage"]["coverage_within_computed_ensemble"], 1.0)
        self.assertGreater(a["started"], 0)
        self.assertEqual(a["started"], a["finished"])
        self.assertNotIn(str(self.root), str(state))
        self.assertEqual(b["reason"], "nonzero_exit")
        with patch("managed_host.launch") as launch:
            args = dict(retry_key="retry-B", **subject(b))
            new = call(engine, "retry", state, **args)
            preflight.assert_called_once_with(TARGET.distro, self.root, dict(COST, work=400))
            self.assertEqual(new, {**call(engine, "retry", state, **args), "confirmed_utc": new["confirmed_utc"]})
            launch.assert_called_once()
            self.assertEqual(new["attempts"][0], a)
            self.assertEqual(new["attempts"][1]["started"], 0)
            self.assertEqual(list(launch.call_args.kwargs["attempt_ids"]), [new["attempts"][1]["attempt_id"]])
            with self.assertRaisesRegex(ChannelError, "conflict"):
                call(engine, "retry", state, **dict(args, retry_key="another"))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.execute("B")
        self.assertEqual(call(engine, "query")["assessment"], "succeeded")
