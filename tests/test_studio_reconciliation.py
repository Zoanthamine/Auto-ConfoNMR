"""B45-03. Reconcile saved Studio requests, including a missing admission receipt."""
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from managed_contract import ChannelError
import studio_setup
from test_local_stop import confirmation
from test_studio_control import start
import test_studio_projects as projects
from test_studio_tasks import Engine, utc


class LostAdmission(Engine):
    def call(self, action, **kwargs):
        result = super().call(action, **kwargs)
        if action == "admit":
            raise ChannelError("operation_unknown")
        return result


class Reconciliation(projects.Fixture):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        self.engines, self.requests, self.errors = {}, [], []
        self.sites = {"desk": lambda record: self.engines[record["project_id"]]}
        self.control.enable_runs("alice", self.sites, submit=True)

    def tearDown(self):
        super().tearDown()
        self.assertEqual(self.errors, [])

    def prepare_project(self, engine):
        body = projects.sample()
        review = self.call("projects/plan", body)
        record = self.call("projects/create", projects.approve(review, body), status=201)
        engine.run = f"{len(self.engines)+1:032x}"
        self.engines[record["project_id"]] = engine
        return self.call("runs/project/" + record["project_id"])

    def window(self, server, token=None, project=None):
        page = self.browser.new_page(service_workers="block")
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(server.url + "/") else r.abort())
        page.on("request", lambda r: self.requests.append((r.method, r.url.removeprefix(server.url))))
        if token is None:
            env = dict(platform="windows", target="local", rows=[])
            with patch("studio_environment.discover", return_value=env):
                studio_setup.connect(page, server, "alice")
        else:
            page.goto(server.url + "/wizard")
            page.evaluate("token => window.openProjectWizard(token)", token)
        if project:
            page.fill("#projectId", project["project_id"])
            page.click("#reopen")
            expect(page.locator("#summary")).to_contain_text(project["freeze_id"])
        page.click("#openTasks")
        expect(page.locator("#refreshRuns")).to_be_enabled()
        if project:
            expect(page.locator("#runProject")).to_contain_text(project["key"])
        return page

    def test_missing_receipt_second_window_and_stopped_host_only_look_up_original(self):
        engine = LostAdmission()
        plan = self.prepare_project(engine)
        page = self.window(self.server, self.token, plan)
        page.check("#runConfirm")
        page.click("#submitRun")
        expect(page.locator("#runStatus")).to_contain_text("勿重发")
        expect(page.locator("#runRequestKey")).to_have_text(plan["key"])
        expect(page.locator("#submitRun")).to_be_disabled()
        peer = self.window(self.server, self.control.issue("alice"), plan)
        expect(peer.locator("#runList")).to_contain_text("受理未确认")
        peer.fill("#runSearch", "no records")
        expect(peer.locator("#runList button")).to_have_count(0)
        expect(peer.locator("#runConfirm")).to_be_disabled()
        self.assertEqual(engine.calls, ["admit"])
        page.close()
        peer.close()

        other = start(self, local_control=True)
        self.configure(other.control)
        token = other.control.issue("alice")
        other.control.mount_local("alice", token, other.control._projects["alice"], self.sites,
                                  submit=True, publish=True, verify=lambda *_: True)
        other.control.local_grants("alice", token, stop=True)
        page = self.window(other, token, plan)
        expect(page.locator("#runConfirm")).to_be_disabled()
        before = len(self.requests)
        page.check("#runPendingOnly")
        page.fill("#runSearch", plan["key"].upper())
        page.click("#runList button")
        expect(page.locator("#runState")).to_contain_text("在途")
        expect(page.locator("#runId")).to_have_text(engine.run)
        self.assertEqual(self.requests[before:], [("GET", "/api/runs/key/" + plan["key"])])
        self.assertEqual(engine.calls, ["admit", "query"])
        self.assertEqual(engine.admissions, 1)
        expect(page.locator('[data-candidate="A"] [data-action="cancel"]')).to_be_enabled()
        expect(page.locator('[data-candidate="A"] [data-action="retry"]')).to_be_disabled()
        self.assertNotIn(engine.instance, page.content())

    def mixed_history(self):
        pending = self.prepare_project(LostAdmission())
        self.call("runs", confirmation(pending), status=503)
        active = self.prepare_project(Engine())
        self.call("runs", confirmation(active), status=202)
        closed = Engine()
        done = self.prepare_project(closed)
        self.call("runs", confirmation(done), status=202)
        for name in "AB":
            closed.observe(name, "exit", state="exited", connection="closed", outcome="cancelled")
        closed.assessment = "cancelled"
        self.call("runs/key/" + done["key"])
        return pending, active, done

    def test_priority_filters_and_bilingual_narrow_layout_are_local(self):
        pending, active, done = self.mixed_history()
        page = self.window(self.server, self.token, done)
        rows = page.locator("#runList button")
        expect(rows).to_have_count(3)
        expect(rows.first).to_contain_text(pending["key"])
        expect(rows.nth(1)).to_contain_text("在途")
        expect(rows.last).to_contain_text("全部尝试已退出")
        before = len(self.requests)
        page.check("#runPendingOnly")
        expect(rows).to_have_count(2)
        expect(page.locator("#runConfirm")).to_be_disabled()
        page.fill("#runSearch", active["project_id"])
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text(active["key"])
        page.fill("#runSearch", self.engines[active["project_id"]].run)
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text(active["project_id"])
        page.fill("#runSearch", pending["key"][:28])
        expect(rows).to_have_count(1)
        page.set_viewport_size({"width": 320, "height": 700})
        page.click("#langToggle")
        expect(rows).to_contain_text("Admission unconfirmed")
        expect(page.locator("#runFilters")).to_contain_text("Do not resubmit")
        self.assertEqual(len(self.requests), before)
        rows.click()
        expect(page.locator("#runState")).to_contain_text("Last record")
        expect(page.locator("#runRequestKey")).to_have_text(pending["key"])
        for language in ("In flight", "在途"):
            expect(rows).to_contain_text(language)
            for element in ("#tasks", "#runList"):
                self.assertTrue(page.locator(element).evaluate("el => el.scrollWidth <= el.clientWidth"))
            page.click("#langToggle")
        page.fill("#runSearch", active["key"])
        expect(page.locator("#runRequest")).to_be_hidden()
        expect(page.locator("#refreshRun")).to_be_disabled()
        expect(page.locator("#attempts button")).to_have_count(0)
        self.assertEqual(page.evaluate("[localStorage.length,sessionStorage.length]"), [0, 0])

    def test_status_requires_an_observation_and_never_exposes_the_ledger(self):
        engine = Engine()
        plan = self.prepare_project(engine)
        detail = "runs/key/" + plan["key"]
        self.assertEqual(self.call("runs", confirmation(plan), status=202)["reconciliation"], "active")
        engine.observe("A", "transition", state="consumed", connection="connected", heartbeat=utc())
        engine.observe("A", "cancel", cancelling=True)
        self.assertEqual(self.call("runs")["runs"][0]["reconciliation"], "active")
        self.assertEqual(self.call(detail)["reconciliation"], "cancelling")
        engine.observe("A", "transition", connection="stale")
        self.assertEqual(self.call(detail)["reconciliation"], "unknown")
        engine.observe("A", "transition", uncertain=True, connection="unknown")
        self.assertEqual(self.call(detail)["reconciliation"], "unknown")
        row, = self.call("runs")["runs"]
        self.assertEqual(row["reconciliation"], "unknown")
        self.assertEqual(set(row), {"key", "project_id", "run_id", "site", "confirmed_utc",
                                    "transfer_id", "reconciliation"})
        with patch.object(engine, "call", side_effect=ChannelError("timeout")):
            page = self.window(self.server, self.token)
            expect(page.locator("#runList")).to_contain_text("状态待核实")
            page.click("#runList button")
            expect(page.locator("#runState")).to_contain_text("离线")
            self.assertEqual(self.call("runs")["runs"][0]["reconciliation"], "offline")
            expect(page.locator('[data-candidate="B"] [data-action="cancel"]')).to_be_disabled()
        page.click("#refreshRuns")
        expect(page.locator("#refreshRuns")).to_be_enabled()
        expect(page.locator('[data-candidate="B"] [data-action="cancel"]')).to_be_disabled()
        page.click("#refreshRun")
        expect(page.locator("#runState")).to_contain_text("状态待核实")
        expect(page.locator('[data-candidate="A"] [data-action="cancel"]')).to_be_disabled()
        expect(page.locator('[data-candidate="B"] [data-action="cancel"]')).to_be_enabled()
        self.assertEqual(engine.admissions, 1)

    def test_desktop_confirmation_defaults_to_back_and_expires_on_selection_change(self):
        engine = Engine()
        plan = self.prepare_project(engine)
        self.call("runs", confirmation(plan), status=202)
        engine.observe("B", "exit", state="exited", connection="closed", outcome="failed",
                       reason="nonzero_exit", retryable=True)
        other = Engine()
        peer = self.prepare_project(other)
        self.call("runs", confirmation(peer), status=202)
        page = self.window(self.server)
        page.click("#langToggle")
        page.locator("#runList button", has_text=plan["key"]).click()
        cancel = page.locator('[data-candidate="A"] [data-action="cancel"]')
        cancel.click()
        expect(page.locator("#runActionScope")).to_contain_text("Cancel attempt · A")
        expect(page.locator("#runBack")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#runAction")).to_be_hidden()
        cancel.click()
        page.keyboard.press("Escape")
        expect(page.locator("#runAction")).to_be_hidden()
        retry = page.locator('[data-candidate="B"] [data-action="retry"]')
        retry.click()
        expect(page.locator("#runActionScope")).to_contain_text(plan["key"])
        # Simulate selection changing underneath the modal. A late click cannot act on either job.
        page.locator("#runList button", has_text=peer["key"]).dispatch_event("click")
        expect(page.locator("#runRequestKey")).to_have_text(peer["key"])
        expect(page.locator("#runAction")).to_be_hidden()
        page.dispatch_event("#runProceed", "click")
        # Selection renders the key immediately. The job ID arrives with the lookup response.
        expect(page.locator("#runId")).to_have_text(other.run)
        self.assertEqual(engine.calls, ["admit", "query"])
        self.assertEqual(other.calls, ["admit", "query"])
        self.assertFalse(any(method == "POST" for method, _ in self.requests))
        page.locator("#runList button", has_text=plan["key"]).click()
        retry.click()
        expect(page.locator("#runActionScope")).to_contain_text("Retry this candidate · B")
        with page.expect_response("**/retry") as response:
            page.click("#runProceed")
        self.assertEqual(response.value.status, 200)
        self.assertEqual(engine.calls.count("retry"), 1)
        self.assertNotIn("cancel", engine.calls)

    def test_desktop_delivery_needs_separate_explicit_versioned_choices(self):
        engine = Engine()
        plan = self.prepare_project(engine)
        self.call("runs", confirmation(plan), status=202)
        for name in "AB":
            engine.observe(name, "exit", state="exited", connection="closed", outcome="verifying",
                           verified=True, started=2, finished=2)
        engine.assessment = "succeeded"
        version, transfer = "release_" + "a"*32, "3"*32
        delivery = dict(enabled=True, source=version, local=None, remote=True, transfer_id=transfer,
                        samples=[], state="transfer_required")
        self.enterContext(patch.object(self.control._runs["alice"], "publish", True))
        self.enterContext(patch("studio_runs.Runs._delivery_status", return_value=delivery))
        page = self.window(self.server)
        with page.expect_response("**/api/runs/key/*") as response:
            page.click("#runList button")
        view = response.value.json()
        writes = []

        def deliver(route):
            writes.append((route.request.url.removeprefix(self.server.url), route.request.post_data_json))
            route.fulfill(json=view)

        page.route("**/api/runs/*/publish", deliver)
        page.route("**/api/reports/*/transfer", deliver)
        for selector, label, path in (("#publish", "重新发布", "/api/runs/" + engine.run + "/publish"),
                                      ("#transfer", "传输镜像", "/api/reports/" + transfer + "/transfer")):
            page.click(selector)
            for text in (plan["key"], engine.run, version, label):
                expect(page.locator("#runActionScope")).to_contain_text(text)
            page.click("#runBack")
            self.assertEqual(writes, [])
            page.click(selector)
            with page.expect_response("**" + path):
                page.click("#runProceed")
            body = dict(confirm=True, expected_version=version)
            if selector == "#publish":
                body["prediction"] = True
            self.assertEqual(writes, [(path, body)])
            writes.clear()
        self.assertEqual(engine.calls, ["admit", "query"])
