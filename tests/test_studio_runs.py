"""T40. Real P14 project, HTTP controls and owner-private restartable history."""
from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import patch
from unittest.mock import Mock

import test_studio_projects as projects
from test_studio_control import start
from wsl_protocol import ChannelError


class Runs(projects.Fixture):
    def setUp(self):
        super().setUp()
        self.engine = Mock()
        self.engine.ledger_identity.return_value = "c"*32
        self.engine.call.side_effect = self.dispatch
        self.control.enable_runs("alice", {"desk": lambda record: self.engine}, submit=True)
        body = projects.sample()
        record = self.call("projects/create", projects.approve(self.call("projects/plan", body), body),
                           status=201)
        self.project = record["project_id"]
        self.plan = self.call("runs/project/" + self.project)
        self.intent = {k: self.plan[k] for k in ("project_id", "freeze_id", "key", "candidates")}
        self.intent["confirm"] = True
        self.run = "e" * 32
        self.detail = "runs/" + self.run
        self.subject = dict(candidate="A", attempt_id="a"*32, version=1, confirm=True)

    def dispatch(self, action, *, key, instance, run_id, after, **options):
        self.assertEqual(key, self.intent["key"])
        self.assertIn(run_id, (self.run, None))
        utc = "2026-12-29T00:00:00+00:00"
        attempts, events = [], []
        for i, c in enumerate(("A", "B"), 1):
            item = dict(run_id=self.run, candidate=c, attempt_id=c.lower()*32,
                        state="queued", uncertain=False)
            if i > after:
                events.append(dict(item, seq=i, utc=utc, kind="transition"))
            attempts.append(dict(item, version=i, heartbeat=None, outcome=None, connection="pending",
                                 cancelling=False, started=0, finished=0, stage=None, reason=None,
                                 verified=False, retryable=False, coverage=None))
        return dict(run_id=self.run, instance="c"*32, attempts=attempts, cursor=2, more=False,
                    events=events, confirmed_utc=utc, assessment="incomplete")

    def another(self, owner="alice", submit=False):
        other = start(self, local_control=True)
        self.configure(other.control)
        if owner != "alice":
            from studio_projects import Projects
            other.control.enable_projects(owner, Projects(self.state, {}))
            other.control.enable_runs(owner, {})
        else:
            other.control.enable_runs(owner, {"desk": lambda record: self.engine}, submit=submit)
        return dict(server=other, token=other.control.issue(owner))

    def test_double_admission_recovery_after_restart_and_independent_cursors(self):
        second = self.another(submit=True)
        with ThreadPoolExecutor(2) as workers:
            views = list(workers.map(lambda kw: self.call("runs", self.intent, status=202, **kw), [{}, second]))
        self.assertEqual([view["run_id"] for view in views], [self.run]*2)
        self.assertEqual([a.args[0] for a in self.engine.call.call_args_list], ["admit", "query"])
        self.assertNotIn("instance", views[0])
        self.assertEqual(len(self.call(self.detail + "?after=1")["events"]), 1)
        self.assertEqual(len(self.call(self.detail, **second)["events"]), 2)
        self.assertEqual(self.call("runs", **second)["runs"][0]["run_id"], self.run)
        self.assertEqual(self.call("runs/key/" + self.intent["key"])["run_id"], self.run)

    def test_no_response_means_lookup_only_even_across_hosts(self):
        self.engine.call.side_effect = ChannelError("operation_unknown")
        self.call("runs", self.intent, status=503)
        self.assertIsNone(self.call("runs")["runs"][0]["run_id"])
        other = self.another(submit=True)
        self.engine.call.side_effect = self.dispatch
        self.call("runs", self.intent, status=202, **other)
        self.assertEqual([a.args[0] for a in self.engine.call.call_args_list], ["admit", "query"])

    def test_unknown_first_reply_stays_bound_to_original_instance(self):
        self.engine.call.side_effect = ChannelError("operation_unknown")
        self.call("runs", self.intent, status=503)
        self.engine.call.side_effect = lambda *a, **k: dict(self.dispatch(*a, **k), instance="f"*32)
        self.call("runs", self.intent, status=503, **self.another(submit=True))
        self.assertIsNone(self.call("runs")["runs"][0]["run_id"])
        self.engine.call.side_effect = self.dispatch
        recovered = self.call("runs", self.intent, status=202)
        self.assertEqual(recovered["run_id"], self.run)
        calls = self.engine.call.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["admit", "query", "query"])
        self.assertEqual([c.kwargs["origin_instance"] for c in calls], ["c"*32]*3)

    def test_bad_body_or_foreign_owner_never_access_engine(self):
        for changed in (dict(confirm=False), dict(confirm=1), dict(candidates=["A"]),
                        dict(freeze_id="e"*64), dict(key="e"*64)):
            self.call("runs", dict(self.intent, **changed), status=409)
        for payload in (b'{"key":0,"key":1}', b'{"confirm":NaN}', dict(self.intent, command="run")):
            self.call("runs", payload, status=400)
        self.call("runs", self.intent, origin=False, status=403)
        self.call("runs", self.intent, extra=[("Content-Length","2")], status=403)
        self.engine.call.assert_not_called()
        self.call("runs", self.intent, status=202)
        bob = self.another("bob")
        self.assertFalse(self.call("runs", **bob)["runs"])
        for route, body in ((self.detail, None), ("runs/key/" + self.intent["key"], None),
                            ("runs", self.intent), (self.detail + "/cancel", self.subject)):
            self.call(route, body, **bob, status=404)
        self.assertEqual(self.engine.call.call_count, 1)

    def test_cached_observation_cannot_authorize_cancel_or_retry(self):
        view = self.call("runs", self.intent, status=202)
        self.engine.call.side_effect = ChannelError("timeout")
        offline = self.call(self.detail)
        self.assertFalse(offline["online"])
        self.assertEqual(view["confirmed_utc"], offline["confirmed_utc"])
        self.assertEqual(view["attempts"], offline["attempts"])
        for action in ("cancel", "retry"):
            self.call(self.detail + "/" + action, self.subject, status=409)
        self.assertEqual(self.engine.call.call_count, 2)

    def test_rollback_keeps_history_disables_new_work(self):
        self.call("runs", self.intent, status=202)
        closed = self.another()
        self.assertFalse(self.call("runs/project/" + self.project, **closed)["submit"])
        self.assertTrue(self.call(self.detail, **closed)["online"])
        self.call(self.detail + "/retry", self.subject, **closed, status=409)
        self.call("runs", self.intent, **closed, status=409)
        self.call(self.detail + "/cancel", dict(self.subject, version=2), status=409)
        self.call(self.detail + "/cancel", dict(self.subject, version=True), status=400)
        self.call(self.detail + "/cancel", dict(self.subject, signal=9), status=400)
        self.assertEqual(self.engine.call.call_count, 2)

    def test_changes_to_private_index_do_not_redirect_status(self):
        self.call("runs", self.intent, status=202)
        index, = self.state.glob("*-run-*.json")
        index.write_text(index.read_text().replace(self.run, "0"*32))
        self.call(self.detail, status=409)
        self.engine.call.assert_called_once()

    def test_read_only_rejects_first_request_without_creating_files(self):
        closed = self.another()
        before = set(self.state.iterdir())
        self.call("runs", self.intent, **closed, status=409)
        self.assertEqual(set(self.state.iterdir()), before)
        self.engine.call.assert_not_called()

    def test_rollback_current_owner_can_cancel_without_admission_or_publication(self):
        self.call("runs", self.intent, status=202)
        closed = self.another()
        self.call(self.detail, **closed)
        calls = self.engine.call.call_count
        self.call("runs", self.intent, **closed, status=409)
        self.call(self.detail + "/retry", self.subject, **closed, status=409)
        self.call(self.detail + "/cancel", dict(self.subject, version=20), **closed, status=409)
        self.assertEqual(self.engine.call.call_count, calls)
        self.call(self.detail + "/cancel", self.subject, **closed)
        self.assertEqual(self.engine.call.call_args.args[0], "cancel")
        self.assertEqual(self.engine.call.call_count, calls + 1)

    def test_unreadable_peer_does_not_block_lookup_and_counts_never_reverse(self):
        from site_probes import fingerprint
        peer = self.state / (fingerprint("alice") + "-run-" + "f"*64 + ".json")
        peer.write_bytes(b'{"entry":')
        def observe(*args, **kwargs):
            result = self.dispatch(*args, **kwargs)
            result["attempts"][0].update(started=3, finished=2)
            return result
        self.engine.call.side_effect = observe
        self.call("runs", self.intent, status=202)
        self.assertEqual(self.call("runs")["damaged"], 1)
        self.assertTrue(self.call(self.detail)["online"])
        self.engine.call.side_effect = self.dispatch
        view = self.call(self.detail)
        self.assertFalse(view["online"])
        self.assertEqual(view["attempts"][0]["finished"], 2)

    def test_host_policy_is_separate_from_profiles_and_rollback_is_readable(self):
        import studio_setup
        server = start(self, local_control=True)
        profiles = self.root / "profiles.json"
        profiles.write_text(json.dumps({"offline": dict(limits=projects.LIMITS, request=projects.REQUEST)}))
        catalog = studio_setup.profiles(self.state, profiles)
        policy = self.root / "limits.json"
        atomic = dict(output_bytes=4096, scratch_bytes=1024)
        with patch("studio_setup.sys.platform", "linux"):
            for bad in ({"unknown": atomic}, {"offline": dict(atomic, command="run")},
                        {"offline": dict(atomic, output_bytes=True)}):
                policy.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    studio_setup.engines(catalog, policy)
            policy.write_text(json.dumps({"offline": atomic}))
            server.control.enable_projects("alice", catalog)
            server.control.enable_runs("alice", studio_setup.engines(catalog, policy))
        view = self.call("runs", server=server, token=server.control.issue("alice"))
        self.assertFalse(view["submit"])
        self.assertEqual(view["sites"], ["offline"])
