"""T40–T42. Real Studio sessions, HTTP handlers and Chromium, with an inert execution engine."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

import nmrflow
import studio_setup
import test_studio_projects as projects
from test_studio_control import start
from wsl_protocol import ChannelError


def utc():
    return datetime.now(timezone.utc).isoformat()


class Engine:
    """Script guardian observations. Only the HTTP service can admit, cancel or retry."""
    run = "1" * 32
    instance = "2" * 32

    def ledger_identity(self):
        return self.instance

    def __init__(self):
        self.calls, self.events, self.rows = [], [], {}
        self.admissions = 0
        self.assessment = "incomplete"

    def queue(self, candidate, aid, kind="transition"):
        self.rows[candidate] = dict(candidate=candidate, run_id=self.run, attempt_id=aid,
                                    heartbeat=None, outcome=None, connection="pending",
                                    state="queued", uncertain=False, cancelling=False,
                                    started=0, finished=0, stage=None, reason=None, verified=False,
                                    retryable=False, coverage=None)
        self.observe(candidate, kind)

    def observe(self, candidate, kind, **changes):
        row = self.rows[candidate]
        if changes.get("outcome") == "cancelled":
            changes["reason"] = "cancelled"
        row.update(changes)
        seq = len(self.events) + 1
        if kind != "software":
            row["version"] = seq
        self.events.append(dict(run_id=self.run, candidate=candidate, attempt_id=row["attempt_id"],
                                state=row["state"], uncertain=row["uncertain"], kind=kind, seq=seq, utc=utc()))

    def call(self, action, *, key, run_id, instance, after, **options):
        self.calls.append(action)
        if action == "admit":
            self.admissions += 1
            for name in options["candidates"]:
                self.queue(name, name.lower() * 32)
        elif action in ("cancel", "retry"):
            name = options["candidate"]
            row = self.rows[name]
            assert all(options[k] == row[k] for k in ("attempt_id", "version"))
            if action == "retry":
                assert row["retryable"]
                self.assessment = "incomplete"
                self.queue(name, "c" * 32, "retry")
            elif row["state"] == "queued":
                self.observe(name, "exit", state="exited", connection="closed", outcome="cancelled")
            else:
                self.observe(name, "cancel", cancelling=True)
        else:
            assert action == "query"
        page = self.events[after:after + 256]
        cursor = page[-1]["seq"] if page else after
        return dict(instance=self.instance, run_id=self.run, attempts=deepcopy(list(self.rows.values())),
                    cursor=cursor, more=cursor < len(self.events), confirmed_utc=utc(), events=page,
                    assessment=self.assessment)


class TaskBrowser(projects.Fixture):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        self.urls, self.errors, self.credentials = [], [], []
        self.engine = Engine()
        self.control.enable_runs("alice", {"desk": lambda record: self.engine}, submit=True)
        body = projects.sample()
        review = self.call("projects/plan", body)
        self.record = self.call("projects/create", projects.approve(review, body), status=201)
        self.page = self.open_window()

    def tearDown(self):
        super().tearDown()
        self.assertEqual(self.errors, [])
        page = self.page
        material = [page.url, page.content(), json.dumps(self.urls), json.dumps(page.context.storage_state())]
        self.assertFalse(any(token in value for value in material for token in self.credentials))
        self.assertEqual(page.evaluate("[localStorage.length,sessionStorage.length,document.cookie]"), [0, 0, ""])
        if folder := os.getenv("STUDIO_WIZARD_EVIDENCE"):
            target = Path(folder)
            target.mkdir(parents=True, exist_ok=True)
            path = target / self._testMethodName
            page.locator("#tasks" if page.is_visible("#tasks") else ".intro").screenshot(
                path=path.with_suffix(".png"))
            data = dict(requests=self.urls, actions=self.engine.calls, events=self.engine.events,
                        admissions=self.engine.admissions, browser=self.browser.version,
                        launches=subprocess.Popen.call_count, candidates=nmrflow.run_candidate.call_count)
            path.with_suffix(".json").write_text(json.dumps(data, indent=2), encoding="utf8")

    def open_window(self, server=None):
        server = server or self.server
        page = self.browser.new_page(viewport={"width": 1280, "height": 960}, service_workers="block")
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("response", lambda r: self.urls.append([r.request.method, r.url.removeprefix(server.url), r.status]))
        page.goto(server.url + "/wizard")
        self.connect(page, server)
        return page

    def connect(self, page, server):
        token = server.control.issue("alice")
        self.credentials.append(token)
        page.evaluate("token => window.openProjectWizard(token)", token)

    def select_project(self, page):
        page.fill("#projectId", self.record["project_id"])
        page.click("#reopen")
        expect(page.locator("#summary")).to_contain_text(self.record["freeze_id"])
        page.click("#openTasks")
        expect(page.locator("#runConfirm")).to_be_enabled()
        expect(page.locator("#submitRun")).to_be_disabled()
        page.check("#runConfirm")
        expect(page.locator("#submitRun")).to_be_enabled()

    def test_two_windows_recover_one_run_from_history(self):
        peer = self.open_window()
        for page in (self.page, peer):
            self.select_project(page)
        self.assertEqual(self.engine.calls, [])
        for page in (self.page, peer):
            page.click("#submitRun")
            expect(page.locator("#runId")).to_have_text(self.engine.run)
        self.assertEqual(self.engine.admissions, 1)
        studio_setup.connect(self.page, self.server, "alice")
        with self.page.expect_response("**/api/sites"):
            self.page.reload()
        expect(self.page.locator("#controls")).to_be_enabled()
        expect(self.page.locator("#submitRun")).to_be_disabled()
        self.page.click("#openTasks")
        self.page.click("#runList button")
        expect(self.page.locator("#runId")).to_have_text(self.engine.run)
        self.assertEqual(self.engine.admissions, 1)

    def test_lost_reply_recovers_by_key_without_second_post(self):
        self.select_project(self.page)
        replies = []

        def lose(route):
            reply = route.fetch()
            replies.append(reply.status)
            route.abort()

        self.page.route("**/api/runs", lose, times=1)
        self.page.click("#submitRun")
        expect(self.page.locator("#runStatus")).to_contain_text("未确认")
        expect(self.page.locator("#submitRun")).to_be_disabled()
        self.assertEqual(replies, [202])
        with self.page.expect_response("**/api/runs/key/*"):
            self.page.click("#refreshRun")
        expect(self.page.locator("#runId")).to_have_text(self.engine.run)
        self.assertEqual(self.engine.admissions, 1)
        self.assertEqual(self.engine.calls.count("admit"), 1)

    def test_first_history_failure_recovers_project_consent_on_reconnect(self):
        page = self.page
        page.fill("#projectId", self.record["project_id"])
        page.click("#reopen")
        expect(page.locator("#summary")).to_contain_text(self.record["freeze_id"])
        page.route("**/api/runs", lambda route: route.abort(), times=1)
        page.click("#openTasks")
        expect(page.locator("#runStatus")).to_contain_text("断开")
        page.click("#openTasks")
        expect(page.locator("#runStatus")).to_contain_text("核对提交范围")
        expect(page.locator("#runConfirm")).to_be_enabled()
        expect(page.locator("#runConfirm")).not_to_be_checked()
        expect(page.locator("#submitRun")).to_be_disabled()
        self.assertEqual(self.engine.calls, [])

    def test_damaged_history_warning_preserves_other_jobs(self):
        self.admit()
        peer = self.open_window()

        def damaged(route):
            real = route.fetch()
            route.fulfill(response=real, json={**real.json(), "damaged": 2})

        peer.route("**/api/runs", damaged, times=1)
        peer.click("#openTasks")
        expect(peer.locator("#runList")).to_contain_text("2 条损坏记录")
        peer.click("#runList button")
        expect(peer.locator("#runId")).to_have_text(self.engine.run)
        peer.click("#langToggle")
        expect(peer.locator("#runList")).to_contain_text("2 damaged")
        peer.click("#refreshRuns")
        expect(peer.locator("#runList")).not_to_contain_text("damaged")
        self.assertEqual(self.engine.admissions, 1)

    def admit(self):
        self.select_project(self.page)
        with self.page.expect_response("**/api/runs") as response:
            self.page.click("#submitRun")
        self.assertEqual(response.value.status, 202)
        expect(self.page.locator("#runId")).to_have_text(self.engine.run)

    def candidate(self, name):
        return self.page.locator(f'#attempts [data-candidate="{name}"]')

    def action(self, name, action):
        self.page.once("dialog", lambda dialog: dialog.accept())
        with self.page.expect_response(f"**/api/runs/{self.engine.run}/{action}") as response:
            self.candidate(name).locator(f'[data-action="{action}"]').click()
        self.assertEqual(response.value.status, 200)

    def test_disconnect_retains_last_confirmation_then_new_service_recovers(self):
        self.admit()
        seen = self.page.inner_text("#runConfirmed")
        self.assertTrue(seen)
        self.page.route("**/api/runs/**", lambda route: route.abort())
        self.page.click("#refreshRun")
        expect(self.page.locator("#runStatus")).to_contain_text("断开")
        expect(self.page.locator("#runConfirmed")).to_have_text(seen)
        expect(self.candidate("A")).to_contain_text("排队")
        expect(self.candidate("A").locator('[data-action="cancel"]')).to_be_disabled()
        self.page.unroute("**/api/runs/**")
        self.page.click("#openTasks")
        expect(self.page.locator("#tasks")).to_be_enabled()
        expect(self.candidate("A").locator('[data-action="cancel"]')).to_be_disabled()
        self.server.shutdown()
        self.server.server_close()
        new = start(self, local_control=True)
        self.configure(new.control)
        new.control.enable_runs("alice", {"desk": lambda record: self.engine}, submit=False)
        self.page = self.open_window(new)
        self.page.click("#openTasks")
        self.page.click("#runList button")
        expect(self.page.locator("#runId")).to_have_text(self.engine.run)
        expect(self.candidate("A").locator('[data-action="cancel"]')).to_be_enabled()
        self.assertEqual(self.engine.admissions, 1)

    def test_cancel_before_and_after_start_then_wait_for_exit(self):
        self.admit()
        self.action("A", "cancel")
        expect(self.candidate("A")).to_contain_text("已取消")
        self.engine.observe("B", "transition", state="consumed", connection="connected", heartbeat=utc())
        self.engine.observe("B", "software", started=3, finished=2, stage="CREST GFN2搜索")
        self.page.click("#refreshRun")
        expect(self.candidate("B")).to_contain_text("CREST")
        expect(self.candidate("B")).to_contain_text("3 / 2")
        self.action("B", "cancel")
        expect(self.candidate("B")).to_contain_text("取消中")
        expect(self.candidate("B").locator('[data-action="cancel"]')).to_be_disabled()
        self.engine.observe("B", "exit", state="exited", outcome="cancelled",
                            connection="closed", cancelling=False)
        self.engine.assessment = "cancelled"
        self.page.click("#refreshRun")
        expect(self.candidate("B")).to_contain_text("已取消")
        self.assertEqual(self.engine.calls.count("cancel"), 2)
        self.assertTrue(any("?after=3" in route for _, route, _ in self.urls))

    def test_only_retry_failed_peer_and_show_both_attempts(self):
        self.admit()
        self.engine.observe("A", "exit", state="exited", connection="closed", outcome="verifying",
                            verified=True, started=8, finished=8,
                            coverage=dict(ensemble_total=8, dft_selected=0,
                                          coverage_within_computed_ensemble=1., stages={}))
        self.engine.observe("B", "exit", state="exited", connection="closed", outcome="failed",
                            reason="nonzero_exit", retryable=True)
        self.engine.assessment = "partial_failure"
        self.page.click("#langToggle")
        self.page.click("#refreshRun")
        expect(self.candidate("A")).to_contain_text("Verified")
        expect(self.candidate("B")).to_contain_text("nonzero_exit")
        expect(self.candidate("A").locator('[data-action="retry"]')).to_be_disabled()
        self.action("B", "retry")
        expect(self.candidate("A")).to_contain_text("8 / 8")
        expect(self.candidate("B")).to_contain_text("c" * 32)
        expect(self.candidate("B")).to_contain_text("Queued")
        expect(self.page.locator("#runEvents")).to_contain_text("b" * 32)
        expect(self.page.locator("#runEvents")).to_contain_text("c" * 32)
        self.assertEqual(self.engine.calls.count("retry"), 1)
        self.assertEqual(self.engine.admissions, 1)

    def test_screen_counts_and_population_coverage_have_distinct_denominators(self):
        self.admit()
        stages = ("energy_window", "selection", "optimization", "dft_dedup", "sp_gate",
                  "positive_frequency", "property_selection")
        counts = [20, 16, 10, 9, 8, 6, 5, 3]
        # Object keys need not arrive in processing order.
        audit = {stages[i]: dict(entering=counts[i], retained=counts[i+1]) for i in reversed(range(len(stages)))}
        self.engine.observe("A", "exit", state="exited", connection="closed", outcome="verifying",
                            verified=True, started=41, finished=41, stage="c0003 / 频率",
                            coverage=dict(ensemble_total=20, dft_selected=10,
                                          coverage_within_computed_ensemble=.975, stages=audit))
        self.page.click("#refreshRun")
        card = self.candidate("A")
        expect(card).to_contain_text("入选 DFT 10")
        card.locator("summary").click()
        rows = card.locator("details p")
        expect(rows.first).to_have_text("能量窗 · 20 → 16")
        expect(rows.nth(5)).to_have_text("频率合格 · 6 → 5")
        expect(rows.nth(6)).to_have_text("性质计算选帧 · 5 → 3")
        expect(rows.last).to_contain_text("按频率合格构象的玻尔兹曼权重计算） · 97.50%")
        self.page.click("#langToggle")
        expect(card).to_contain_text("c0003 / Frequency")
        expect(rows.last).to_be_visible()
        expect(rows.nth(5)).to_have_text("Passed frequency check · 6 → 5")
        expect(rows.last).to_contain_text("Boltzmann weight within frequency-qualified frames · 97.50%")

    def test_other_window_cannot_advance_a_disconnected_history_cursor(self):
        self.admit()
        peer = self.open_window()
        peer.click("#openTasks")
        self.engine.observe("A", "transition", state="consumed", connection="connected", heartbeat=utc())
        for count in range(1, 261):
            self.engine.observe("A", "software", started=count, finished=count)
        peer.click("#runList button")
        expect(peer.locator("#runEvents li")).to_have_count(256)
        peer.click("#refreshRun")
        expect(peer.locator("#runEvents li")).to_have_count(263)
        with patch.object(self.engine, "call", side_effect=ChannelError("timeout")):
            self.page.click("#refreshRun")
            expect(self.page.locator("#runStatus")).to_contain_text("断开")
            expect(self.candidate("A").locator('[data-action="cancel"]')).to_be_disabled()
        with self.page.expect_response("**/api/runs/*?after=2"):
            self.page.click("#refreshRun")
        expect(self.page.locator("#runEvents li")).to_have_count(258)
        self.page.click("#refreshRun")
        expect(self.page.locator("#runEvents li")).to_have_count(263)
        expect(self.candidate("A")).to_contain_text("260 / 260")

    def test_changed_or_expired_session_drops_old_controls(self):
        self.admit()
        self.control.close()
        with self.page.expect_response("**/api/runs/**") as reply:
            self.page.click("#refreshRun")
        self.assertEqual(reply.value.status, 403)
        expect(self.page.locator("#tasks")).to_be_hidden()
        expect(self.page.locator("#openTasks")).to_be_disabled()
        self.assertNotIn(self.engine.run, self.page.content())

    def completed(self, delivery):
        page = self.page
        self.admit()
        expect(page.locator("#publish")).to_be_disabled()
        expect(page.locator("#openReport")).to_be_disabled()
        for name in "AB":
            self.engine.observe(name, "exit", state="exited", connection="closed", outcome="verifying",
                                verified=True, started=8, finished=8,
                                coverage=dict(ensemble_total=8, dft_selected=0,
                                              coverage_within_computed_ensemble=1., stages={}))
        self.engine.assessment = "succeeded"
        with (patch("studio_runs.Runs._delivery_status", return_value=delivery),
              page.expect_response("**/api/runs/*?after=*") as reply):
            page.click("#refreshRun")
        expect(page.locator("#delivery")).to_contain_text(delivery["source"])
        return reply.value.json()

    def test_local_sample_status_tracks_selection_without_relabeling_on_transfer(self):
        page = self.page
        local, source = ("release_" + c * 32 for c in "ab")
        self.completed(dict(enabled=False, source=source, local=local, remote=True, state="transfer_required",
                            samples=["manual", "auto", "missing", "module", "old"],
                            sample_contexts=[
                                dict(sample="manual", version=local, shift_status="paired_experiment"),
                                dict(sample="auto", version=local, shift_status="auto_sorted_unassigned"),
                                dict(sample="missing", version=local, shift_status="assignment_required"),
                                dict(sample="module", version=local, shift_status="theory_only",
                                     module_status={"j": "paired_experiment", "ecd": "unpaired_for_sample"}),
                                dict(sample="old", version=source, prediction=True)]))
        summary = page.locator("#localReportSummary")
        # The next publication option is independent of the verified local sample.
        expect(page.locator("#prediction")).to_be_checked()
        expect(summary).to_contain_text(local)
        expect(summary).not_to_contain_text(source)
        expect(summary).to_contain_text("化学位移 · 按归属表配对")
        page.select_option("#reportSample", "auto")
        expect(summary).to_contain_text("自动排序配对，未归属")
        page.click("#langToggle")
        expect(summary).to_contain_text("Auto-sorted pairing, unassigned")
        page.select_option("#reportSample", "missing")
        expect(summary).to_contain_text("Unpaired, assignment table required")
        page.select_option("#reportSample", "module")
        for label in ("Sample · module", "Chemical shifts · Unpaired", "J · Paired", "ECD · Unpaired"):
            expect(summary).to_contain_text(label)
        page.select_option("#reportSample", "old")
        expect(summary).to_contain_text("Pairing unknown")
        expect(summary).not_to_contain_text("Prediction only")
        page.route("**/api/runs/**", lambda route: route.abort())
        page.click("#refreshRun")
        expect(summary).to_contain_text("Last verified local report")
        expect(page.locator("#openReport")).to_be_disabled()

    def test_viewer_redirect_cannot_receive_the_session_even_on_the_same_origin(self):
        page = self.page
        version = "release_" + "1" * 32
        delivery = dict(enabled=False, source=version, local=version, remote=False,
                        samples=["first", "second"], state="published")
        self.completed(delivery)
        expect(page.locator("#openReport")).to_be_enabled()
        page.select_option("#reportSample", "second")
        page.click("#langToggle")
        expect(page.locator("#publish")).to_be_disabled()
        expect(page.locator("#delivery")).to_contain_text("Publication disabled")
        page.route("**/api/runs/*/open", lambda route: route.fulfill(json={"report_id": "3" * 32}))
        page.context.route("**/viewer", lambda route: route.fulfill(
            status=302, headers={"Location": "/viewer?unexpected"}))
        page.context.add_init_script("if (location.search==='?unexpected') window.openReport=()=>window.called=true")
        with page.expect_popup() as popup, page.expect_request("**/api/runs/*/open") as opened:
            page.click("#openReport")
        self.assertEqual(opened.value.post_data_json, dict(confirm=True, expected_version=version, sample="second"))
        expect(page.locator("#runStatus")).to_contain_text("Viewer unavailable")
        report = popup.value
        expect(report).to_have_url(self.server.url + "/viewer?unexpected")
        self.assertTrue(report.evaluate("opener===null && typeof openReport==='function' && !window.called"))

    def test_submit_only_host_cannot_publish_or_transfer_a_writable_snapshot(self):
        version = "release_" + "1" * 32
        delivery = dict(enabled=True, source=version, local=None, remote=True,
                        transfer_id="2" * 32, samples=[], state="transfer_required")
        view = self.completed(delivery)
        self.assertTrue(view["submit"])
        self.assertFalse(view["delivery"]["enabled"])
        for action in ("publish", "transfer"):
            self.assertFalse(view["actions"][action]["enabled"])
            expect(self.page.locator("#" + action)).to_be_disabled()

    def test_remote_republish_and_transfer_require_separate_versioned_consent(self):
        # A writable delivery fixture also needs a current host grant.
        self.enterContext(patch.object(self.control._runs["alice"], "publish", True))
        page = self.page
        version, identifier = "release_" + "1" * 32, "2" * 32
        delivery = dict(enabled=True, source=version, local=None, remote=True, transfer_id=identifier,
                        samples=[], state="transfer_required")
        view = self.completed(delivery)
        before = list(self.engine.calls)
        self.assertFalse(view["actions"]["open"]["enabled"])
        expect(page.locator("#openReport")).to_be_disabled()
        expect(page.locator("#publish")).to_have_text("重新发布")
        expect(page.locator("#transfer")).to_be_enabled()
        prompts, writes = [], []

        def deliver(route):
            request = route.request
            writes.append((request.url.removeprefix(self.server.url), request.post_data_json))
            if request.url.endswith("/transfer"):
                from studio_task_view import present
                view["delivery"].update(state="verified", local=version, samples=["one"])
                present(view)
            route.fulfill(json=view)

        page.route("**/api/runs/*/publish", deliver)
        page.route("**/api/reports/*/transfer", deliver)
        page.once("dialog", lambda d: d.dismiss())
        page.click("#transfer")
        self.assertEqual(writes, [])

        def confirm(dialog):
            prompts.append(dialog.message)
            dialog.accept()

        page.on("dialog", confirm)
        page.click("#publish")
        expect(page.locator("#tasks")).to_be_enabled()
        self.assertEqual(writes, [("/api/runs/" + self.engine.run + "/publish",
                                   dict(confirm=True, prediction=True, expected_version=version))])
        page.click("#langToggle")
        page.click("#transfer")
        expect(page.locator("#delivery")).to_contain_text("Local mirror verified")
        expect(page.locator("#openReport")).to_be_enabled()
        expect(page.locator("#transfer")).to_be_enabled()
        self.assertEqual(writes[1:], [("/api/reports/" + identifier + "/transfer",
                                       dict(confirm=True, expected_version=version))])
        self.assertEqual(len(prompts), 2)
        for name, text in zip(("重新发布", "Transfer"), prompts):
            for value in (name, version, self.engine.run):
                self.assertIn(value, text)
        page.route("**/api/runs/*?after=*", lambda route: route.abort())
        page.click("#refreshRun")
        expect(page.locator("#runStatus")).to_contain_text("Disconnected")
        for button in ("publish", "transfer", "openReport"):
            expect(page.locator("#" + button)).to_be_disabled()
        self.assertEqual(self.engine.calls, before)
