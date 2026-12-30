"""T32. Real ledger, isolated receiver and a lossy wsl.exe double."""
from dataclasses import replace
import io
from contextlib import redirect_stderr, redirect_stdout
import os
import subprocess
import sys
from unittest.mock import patch

from ledger_fixtures import FREEZE, LedgerCase, LIMITS, NOW
from site_probes import fingerprint
from test_wsl_channel import COST, TARGET, Process
from test_recovery_flow import FlowCase
import managed_jobs
import wsl_channel
import wsl_entry
from wsl_jobs import WslProject
from wsl_protocol import ChannelError, decode, encode


class Boundary(LedgerCase):
    def setUp(self):
        super().setUp()
        self.project.mkdir(mode=0o700)
        self.site = dict(work_root=str(self.root), python=sys.executable, id=TARGET.site)
        self.enterContext(patch("personal_site.load_site", return_value=self.site))
        self.enterContext(patch("wsl_entry._identity"))
        self.enterContext(patch("wsl_entry._on_distro_disk", return_value=True))
        self.enterContext(patch("wsl_channel._launcher", return_value="wsl.exe"))
        self.preflight = self.enterContext(patch("wsl_channel.windows_volumes", return_value={}))
        self.process = Process()
        self.enterContext(patch("subprocess.run", side_effect=self.process))
        self.process.fail = self.respond
        self.change = None
        self.channel = wsl_channel.Channel(TARGET, self.root, COST)
        if os.name == "nt":
            connect = self.channel._connect
            self.channel._connect = lambda: (connect()[0], str(self.root), None)
        self.client = self.open()

    def open(self, project="first", freeze=FREEZE):
        return WslProject(self.channel, project, freeze)

    def respond(self, action, reply):
        msg = self.process.requests[-1]
        if action == "hello":
            # Windows fixture roots need a POSIX stand-in on the wire.
            reply["result"]["work_root"] = self.root.as_posix() if os.name == "posix" else "/work"
        else:
            reply = decode(wsl_entry.respond(encode(msg)))
            if self.change:
                self.change(action, reply)
        return subprocess.CompletedProcess([], 0, encode(reply), b"")

    def error(self, code, call, *args, **kwargs):
        with self.assertRaises(ChannelError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)


class JobTests(Boundary):
    def setUp(self):
        super().setUp()
        # This fixture synthesizes its ledger snapshot and matching P05 binding.
        self.enterContext(patch("local_project._read_record", return_value=dict(
            root=str(self.project), site=self.site["id"], backend="local", freeze_id=FREEZE)))

    def test_disconnect_after_commit_recovers_without_readmission(self):
        self.change = lambda action, reply: reply.clear() if action == "admit" else None
        self.error("operation_unknown", self.client.admit, "one", ["B", "A"])
        run = self.db.lookup(self.project, "one")
        self.assertTrue(run)
        self.assertIsNone(self.open().last("one"))
        self.change = None
        result = self.open().admit("one", ["A", "B"])
        self.assertEqual(result["run_id"], run)
        self.assertEqual(len(result["events"]), 2)
        refreshed = self.open().query("one")
        self.assertEqual(refreshed["events"], [])
        self.assertEqual(self.open().last("one")["last_event"], result["events"][-1])
        self.assertEqual([r["action"] for r in self.process.requests if r["action"] != "hello"],
                         ["ledger_identity", "admit", "query", "query"])
        self.assertFalse(self.db.reservations())

    def test_missing_response_and_missing_run_do_not_cause_an_automatic_write(self):
        respond = wsl_entry.respond
        with patch("wsl_entry.respond", side_effect=lambda raw:
                   b"{}" if decode(raw)["action"] == "admit" else respond(raw)):
            self.error("operation_unknown", self.client.admit, "one", ["A"])
        self.error("not_found", self.client.admit, "one", ["A"])
        self.assertIsNone(self.db.lookup(self.project, "one"))

    def test_last_confirmation_survives_failure(self):
        first = self.client.admit("one", ["A"])
        self.process.running = False
        self.error("distribution_stopped", self.open().query, "one")
        self.assertEqual(self.open().last("one"), first)
        self.assertTrue(first["confirmed_utc"])
        self.assertIsNone(self.open("other").last("one"))

    def test_key_ownership_is_authoritative_on_linux(self):
        self.client.admit("one", ["A"])
        self.error("conflict", self.client.admit, "one", ["B"])
        self.error("conflict", self.client.admit, "two", ["A"])
        self.error("conflict", self.open(freeze="b"*64).query, "one")
        self.error("not_found", self.open("other").query, "one")
        self.assertEqual(len(self.db.events()), 1)

    def test_only_committed_control_versions_cancel(self):
        first = self.client.admit("one", ["A"])
        a = first["attempts"][0]
        self.admit("other", ["B"])
        args = {k: a[k] for k in ("run_id", "candidate", "attempt_id", "version")}
        self.error("conflict", self.client.cancel, "one", **dict(args, version=2))
        self.error("conflict", self.client.cancel, "one", **dict(args, run_id="a"*32))
        self.error("invalid_request", self.client.cancel, "one", **dict(args, version=True))
        result = self.client.cancel("one", **args)
        self.assertEqual(result["attempts"][0]["outcome"], "cancelled")
        self.assertEqual([e["seq"] for e in result["events"]], [3])
        self.assertEqual(result["cursor"], 3)
        self.assertFalse(self.open().query("one")["events"])
        self.error("conflict", self.client.cancel, "one", **args)
        self.preflight.assert_not_called()

    def test_lost_worker_is_unknown_with_reservation_and_no_signal(self):
        result = self.client.admit("one", ["A"])
        aid = result["attempts"][0]["attempt_id"]
        supervisor = self.db.supervise()
        worker = replace(self.worker(), instance=self.db._store.instance, unit=aid)
        supervisor.reserve(aid, **NOW)
        supervisor.register(aid, worker)
        permit = supervisor.grant(aid, worker, **NOW)
        supervisor._consume(aid, worker, permit, **NOW, managed=True)
        with patch("managed_unit.matches", return_value=False), patch("os.kill") as kill:
            observed = self.client.query("one")
            self.assertFalse(observed["attempts"][0]["uncertain"])
            status = self.client.reconcile("one")
            a = status["attempts"][0]
            self.assertIs(a["uncertain"], True)
            self.assertEqual(a["connection"], "unknown")
            self.assertNotIn(permit, str(status))
            self.error("conflict", self.client.cancel, "one",
                       **{k: a[k] for k in ("run_id", "candidate", "attempt_id", "version")})
            kill.assert_not_called()
        self.assertEqual(len(self.db.reservations()), 1)
        self.assertEqual(len(self.db.attempts(result["run_id"])), 1)

    def test_invalid_or_regressing_replies_cannot_advance_cache(self):
        original = self.client.admit("one", ["A"])
        for mutation in (dict(cursor=False), dict(run_id="f"*32), dict(attempts=[]),
                         dict(events=original["events"]), dict(extra="bad")):
            def change(action, reply):
                result = reply["result"]
                result["payload"].update(mutation)
                result["digest"] = fingerprint([self.process.requests[-1], result["payload"]])
            self.change = change
            self.error("invalid_response", self.client.query, "one")
            self.assertEqual(self.client.last("one"), original)

    def test_audit_cursor_and_control_version_are_independent(self):
        run = self.client.admit("one", ["A"])["run_id"]
        aid, = self.ids(run)
        with self.db._store.transaction("audit") as db:
            for n in range(263):
                managed_jobs._detail(db, aid, "late", secret="must not cross")
        page = self.client.query("one")
        self.assertTrue(page["more"])
        self.assertNotIn("secret", str(page))
        tail = self.open().query("one")
        self.assertFalse(tail["more"])
        self.assertEqual([e["seq"] for e in page["events"] + tail["events"]], list(range(2, 265)))
        self.assertEqual(tail["attempts"][0]["version"], 1)

    def corrupt(self, change):
        def alter(action, reply):
            if action == "ledger_identity":
                return
            result = reply["result"]
            change(result["payload"])
            result["digest"] = fingerprint([self.process.requests[-1], result["payload"]])
        self.change = alter

    def test_mismatched_protocol_after_admission_is_unknown(self):
        self.change = lambda action, reply: reply.update(version=2) if action == "admit" else None
        self.error("operation_unknown", self.client.admit, "one", ["A"])
        self.assertTrue(self.db.lookup(self.project, "one"))
        self.assertIsNone(self.client.last("one"))

    def test_event_and_attempt_must_describe_the_same_admission(self):
        self.corrupt(lambda data: data["events"][0].update(attempt_id="d"*32))
        self.error("operation_unknown", self.client.admit, "one", ["A"])
        self.assertIsNone(self.client.last("one"))

    def test_old_receiver_cannot_skip_identity_or_create_an_intent(self):
        self.change = lambda action, reply: reply.clear()
        self.error("invalid_response", self.client.admit, "one", ["A"])
        self.assertFalse(self.client._path("one").exists())
        self.assertFalse(self.db.events())
        self.assertNotIn("admit", [r["action"] for r in self.process.requests])

    def test_matching_key_on_another_ledger_cannot_resolve_a_lost_receipt(self):
        from local_ledger import Ledger
        self.change = lambda action, reply: reply.clear() if action == "admit" else None
        self.error("operation_unknown", self.client.admit, "one", ["A"])
        self.change = None
        original = self.db.lookup(self.project, "one")
        self.assertTrue(original)
        with patch("ledger_store._directory", return_value=self.root / "unrelated"):
            other = Ledger.initialize(LIMITS)
            other.admit(self.project, key="one", site=self.site, candidates=["A"], freeze_id=FREEZE)
            before = other._store.path.read_bytes()
            self.error("conflict", self.open().admit, "one", ["A"])
            self.assertIsNone(self.open().last("one"))
            self.assertEqual(other._store.path.read_bytes(), before)
        self.assertEqual(self.open().admit("one", ["A"])["run_id"], original)
        self.assertEqual(sum(r["action"] == "admit" for r in self.process.requests), 1)

    def test_same_control_version_cannot_change_identity_or_outcome(self):
        before = self.client.admit("one", ["A"])
        for mutation in (dict(attempt_id="e"*32),
                         dict(state="exited", connection="closed", outcome="cancelled")):
            self.corrupt(lambda data: data["attempts"][0].update(mutation))
            self.error("invalid_response", self.client.query, "one")
            self.assertEqual(self.client.last("one"), before)

    def test_cancel_response_must_show_progress_on_requested_attempt(self):
        before = self.client.admit("one", ["A"])
        args = {k: before["attempts"][0][k] for k in ("run_id", "candidate", "attempt_id", "version")}
        self.corrupt(lambda data: data.update(attempts=before["attempts"], cursor=before["cursor"], events=[]))
        self.error("operation_unknown", self.client.cancel, "one", **args)
        self.assertEqual(self.client.last("one"), before)
        self.change = None
        self.assertEqual(self.client.query("one")["attempts"][0]["outcome"], "cancelled")

    def test_publication_requires_bound_run_and_complete_evidence(self):
        run = self.client.admit("one", ["A"])["run_id"]
        self.error("conflict", self.client.publish, "one", run_id="a"*32,
                   expected_version=None, prediction=True)
        self.error("publication_rejected", self.client.publish, "one", run_id=run,
                   expected_version=None, prediction=True)
        self.error("conflict", self.client.publish, "one", run_id=run,
                   expected_version="release_" + "1"*32, prediction=False)
        self.assertFalse((self.project / "results").exists())

    def test_no_path_or_execute_action(self):
        for name in ("../first", "/foo", "", "A", "x:y"):
            self.error("invalid_request", self.open, name)
        self.error("invalid_request", self.client.admit, "key", ["A", "A"])
        self.assertFalse(self.process.calls)
        self.assertFalse(hasattr(self.client, "launch"))


class PublicationTests(FlowCase):
    def create(self, **options):
        self.project = self.root / "p1"
        return super().create(**options)

    def test_full_managed_publication_compare_and_transfer_without_new_tools(self):
        import report_store
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for candidate in self.members:
                self.execute(candidate)
        calls = list(self.calls)
        channel = wsl_channel.Channel(replace(TARGET, site=self.site["id"]), self.root, COST)
        client = WslProject(channel, "p1", self.freeze)

        def receiver(args, *, data, timeout):
            return subprocess.CompletedProcess(args, 0, wsl_entry.respond(data), b"")

        with (patch("wsl_entry._identity"), patch("wsl_entry._on_distro_disk", return_value=True),
              patch("personal_site.load_site", return_value=self.site),
              patch.object(channel, "_connect", return_value=([], str(self.root), None)),
              patch("wsl_channel._run", side_effect=receiver)):
            self.assertEqual(client.query("first")["run_id"], self.run_id)
            request = dict(run_id=self.run_id, prediction=True)
            result = client.publish("first", expected_version=None, **request)
            with self.assertRaisesRegex(ChannelError, "conflict"):
                client.publish("first", expected_version=None, **request)
            version = result["version"]
            self.assertEqual(client.publish("first", expected_version=version, **request), result)
            client.transfer(version)
            self.assertEqual(report_store.latest(self.project), report_store.latest(client.root))
        self.assertEqual(self.calls, calls)
