"""A10 / B06. Inert task ports, private sample records and isolated loopback pages."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from runtime_files import runtime_paths
import studio_environment
import studio_setup
from studio_task_view import present
from task_host import bind_memory
from task_query_cases import NOW, multi_batch
from test_studio_control import request, start
import web_studio


class Discovery(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "application"
        self.root.mkdir()
        self.launch = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("executed")))
        self.enterContext(patch("os.system", side_effect=AssertionError("executed")))

    def collect(self, platform="ubuntu", **kwargs):
        return studio_environment.discover(home=self.home, application=self.root, platform=platform, **kwargs)["rows"]

    def test_active_installation_profiles_and_duplicate_tools_are_advisory_only(self):
        key = "a" * 64
        (self.root / "active.json").write_text(json.dumps(dict(owner={"target": str(self.root)}, manifest=key,
                                                              confirmation="b"*64)))
        (self.root / ("version-" + key)).mkdir()
        profiles = self.home / ".config/Auto-ConfoNMR/sites"
        profiles.mkdir(parents=True)
        profile = dict(schema_version=1, id="desk", kind="local", python=str(self.home / "private"), software={})
        (profiles / "desk.json").write_text(json.dumps(profile))
        (profiles / "invalid.json").write_text("{}")
        (self.root / "desktop.json").write_text(json.dumps(dict(schema=1, platform="ubuntu", version="5.0.0-rc2",
                                                               python="3.12.16")))
        for label in ("bin", ".local/bin", "other-user/bin"):
            folder = self.home / label
            folder.mkdir(parents=True)
            (folder / "orca").write_text("must not execute")
        rows = self.collect()
        self.assertEqual([row["state"] for row in rows if row["kind"] == "desktop"], ["available"])
        self.assertEqual([row["state"] for row in rows if row["kind"] == "installation"], ["review"])
        self.assertCountEqual([row["state"] for row in rows if row["kind"] == "profile"], ["review", "incompatible"])
        self.assertCountEqual([(row["state"], row["location"]) for row in rows if row["name"] == "orca"],
                              [("review", "bin"), ("review", "local_bin")])
        self.assertNotIn(str(self.home), str(rows))
        self.assertNotIn("private", str(rows))
        self.launch.assert_not_called()

    def test_missing_or_incompatible_wsl_is_not_started_and_remote_skips_it(self):
        inventory = Mock(return_value=[("Ubuntu", 2), ("Older", 1)])
        rows = self.collect("windows", distributions=inventory)
        self.assertEqual([row["state"] for row in rows if row["kind"] == "wsl"], ["review", "incompatible"])
        remote = self.collect("windows", distributions=inventory, target="pbs")
        self.assertFalse(any(r["kind"] == "wsl" for r in remote))
        inventory.assert_called_once_with()
        self.assertIn("missing", [r["state"] for r in self.collect("windows", distributions=list)
                                  if r["kind"] == "wsl"])
        self.launch.assert_not_called()

    def test_offline_assets_belong_to_the_desktop_only(self):
        root = Path(web_studio.__file__).parent
        assets = {file.relative_to(root).as_posix() for file in (root / "studio_assets").iterdir()}
        self.assertTrue(assets)
        self.assertFalse(runtime_paths(pbs=True) & assets)
        self.assertNotIn("{{", web_studio.PAGE)
        self.assertNotIn("window.openProjectWizard", web_studio.PAGE)
        self.assertNotIn("Authorization:", web_studio.PAGE)
        self.assertNotIn("<html", (root / "web_studio.py").read_text(encoding="utf8"))
        from studio_wizard import WIZARD
        self.assertNotIn("{{", WIZARD)
        for document in (web_studio.PAGE, WIZARD):
            self.assertNotIn("<script src=", document)
            self.assertNotIn("qstat", document)
            self.assertNotIn("sqlite", document.lower())

    def test_missing_permissions_and_expired_responses_never_read_discovery(self):
        app, ordinary = start(self, local_control=True), start(self)
        read = Mock(return_value={"rows": []})
        token = app.control.issue("local", environment=read)
        def check(server, session, path="/api/environment"):
            return request(server, "GET", path,
                           [("Host", server.url[7:]), ("Authorization", "Bearer " + session)])[0]
        self.assertEqual(check(ordinary, token), 404)
        self.assertEqual(check(app, token, "/api/environment?owner=local"), 404)
        self.assertEqual(check(app, app.control.issue("guest")), 404)
        self.assertEqual(check(app, app.control.issue("local")), 404)
        read.assert_not_called()
        def withdraw():
            app.control.revoke(token)
            return {"rows": ["old"]}
        read.side_effect = withdraw
        self.assertEqual(check(app, token), 403)
        self.assertEqual(check(app, token), 403)
        read.assert_called_once_with()

    def test_unknown_observations_do_not_grant_actions_or_success(self):
        row = dict(attempt_id="a"*32, candidate="A", uncertain=True, connection="unknown", cancelling=False,
                   state="consumed", retryable=True, verified=True)
        view = present(dict(run_id="b"*32, attempts=[row], online=True, submit=True, assessment="succeeded",
                            delivery=dict(state="published", enabled=True)))
        self.assertEqual(view["assessment"], "blocked")
        self.assertFalse(view["actions"]["publish"]["enabled"])
        self.assertFalse(view["actions"]["open"]["enabled"])
        for action in view["actions"]["attempts"][row["attempt_id"]].values():
            self.assertFalse(action["enabled"])
            self.assertTrue(action["reason"])


class DesktopBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.app = start(self, local_control=True)
        self.ordinary = start(self)
        self.context = self.browser.new_context(viewport={"width": 1320, "height": 900}, service_workers="block")
        self.addCleanup(self.context.close)
        self.context.set_default_timeout(5000)
        self.page = self.context.new_page()
        self.errors, self.requests = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        def offline(route):
            req = route.request
            if not req.url.startswith((self.app.url + "/", self.ordinary.url + "/")):
                self.errors.append("outside origin")
                return route.abort()
            self.requests.append([req.method, urlsplit(req.url).path])
            route.continue_()
        self.context.route("**/*", offline)
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("external program")))
        self.folder = os.getenv("STUDIO_DESKTOP_EVIDENCE")
        if self.folder:
            self.folder = Path(self.folder)
            self.folder.mkdir(exist_ok=True, parents=True)
        self.inventory = self.enterContext(patch("studio_environment.discover", return_value=dict(
            platform="windows", target="local", rows=[
                dict(kind="model", state="available"), dict(kind="desktop", name="5.0.0-rc2", state="available"),
                dict(kind="wsl", name="Ubuntu", state="review"), dict(kind="wsl", name="Archive", state="incompatible"),
                dict(kind="profile", state="missing")])))

    def tearDown(self):
        self.assertEqual(self.errors, [])
        if self.folder:
            data = dict(browser=self.browser.version, requests=self.requests, reviews=self.inventory.call_count)
            (self.folder / (self._testMethodName + ".json")).write_text(json.dumps(data, indent=2), encoding="utf8")

    def capture(self, name):
        if self.folder:
            self.page.screenshot(path=self.folder / (name + ".png"), full_page=name.startswith("batch-"))

    def test_switch_skip_and_resume_never_changes_scientific_inputs_or_starts_discovery(self):
        page = self.page
        page.goto(self.ordinary.url)
        expect(page.locator("#studioTarget")).to_have_value("model")
        self.capture("workbench-zh")
        def science():
            return page.evaluate("""() => Array.from(document.querySelectorAll('#pane1 input,#pane1 select,#pane1 textarea'))
              .filter(node => node.id !== 'studioTarget').map(node=>[node.id,node.value,node.checked])""")
        previous = science()
        for target in ("local", "pbs", "portable"):
            page.click('[data-target="' + target + '"]')
            expect(page.locator("#studioTarget")).to_have_value(target)
            self.assertEqual(science(), previous)
        page.click("#skipSetup")
        expect(page.locator("#studioTarget")).to_have_value("model")
        page.click("#openEnvironment")
        expect(page.locator("#environmentHint")).to_contain_text("ZIP")
        page.click("#openSetup")
        page.click("#langToggle")
        page.click('[data-target="pbs"]')
        expect(page.locator("#setupHint")).to_contain_text("Skip local setup")
        self.capture("workbench-en")
        page.click('[data-target="local"]')
        launch = []
        page.expose_function("requestEnvironment", lambda target: launch.append(target) or True)
        page.click("#openEnvironment")
        expect(page.locator("#environmentHint")).to_contain_text("separate window")
        self.assertEqual(launch, ["local"])
        self.assertEqual(science(), previous)
        self.assertEqual(self.requests, [["GET", "/"]])
        self.inventory.assert_not_called()

    def test_no_registered_site_allows_read_only_review_and_rechecks_owner_on_reload(self):
        owner = Mock(return_value="local")
        page = self.page
        studio_setup.connect(page, self.app, "local", identify=owner)
        expect(page.locator("#status")).to_contain_text("没有已登记")
        expect(page.locator("#controls")).to_be_hidden()
        self.capture("wizard-zh")
        page.click("#refreshEnvironment")
        expect(page.locator("#refreshEnvironment")).to_be_enabled()
        page.click("#langToggle")
        expect(page.locator("#inventory")).to_contain_text("Incompatible")
        self.capture("wizard-en")
        self.assertEqual(self.inventory.call_count, 2)
        owner.return_value = "changed"
        page.reload()
        expect(page.locator("#environment")).to_be_hidden()
        expect(page.locator("#probe")).to_be_disabled()
        self.assertEqual(self.inventory.call_count, 2)
        self.assertFalse(self.app.control._sessions)
        self.assertTrue(all(method == "GET" for method, _ in self.requests))

    def test_read_only_batch_receipt_shows_exact_scope_and_no_writes_even_on_reopen(self):
        capability, query, memory = multi_batch()
        port = bind_memory(capability, memory, clock=lambda: NOW)
        controller = self.app.control
        with self.assertRaises(ValueError):
            controller.enable_receipts("other", port.query, query)
        controller.enable_receipts(query.subject, port.query, query, groups={"group-1": ["A", "B"], "group-2": ["C"]})
        page = self.page
        studio_setup.connect(page, self.app, query.subject)
        for suffix in ("zh", "en"):
            if suffix == "en":
                page.reload()
                page.click("#langToggle")
            page.click("#openTasks")
            page.click("#runList button")
            expect(page.locator("#batches")).to_contain_text("A / B")
            expect(page.locator("#runSummary")).to_contain_text("待核实" if suffix == "zh" else "Unknown")
            expect(page.locator("#runConfirmed")).to_contain_text("11:59:30")
            expect(page.locator("#runSubmission")).to_be_hidden()
            expect(page.locator("#attempts button")).to_have_count(0)
            expect(page.locator("#batches")).to_contain_text("整批取消" if suffix == "zh" else "Batch cancellation")
            self.capture("batch-" + suffix)
        self.assertTrue(all(method == "GET" for method, _ in self.requests))
        token = controller.issue(query.subject)
        fields = [("Host", self.app.url[7:]), ("Origin", self.app.url), ("Authorization", "Bearer " + token),
                  ("Content-Type", "application/json"), ("Content-Length", "2")]
        for path in ("/api/runs", "/api/runs/" + "0"*32 + "/cancel", "/api/install"):
            self.assertIn(request(self.app, "POST", path, fields, b"{}")[0], (403, 404))

    def test_older_receipt_cannot_replace_a_newer_confirmation(self):
        capability, query, memory = multi_batch()
        host = bind_memory(capability, memory, clock=lambda: NOW)
        self.app.control.enable_receipts(query.subject, host.query, query)
        page = self.page
        studio_setup.connect(page, self.app, query.subject)
        page.click("#openTasks")
        page.click("#runList button")
        expect(page.locator("#runConfirmed")).to_contain_text("11:59:30")
        memory.reply["confirmed_at"] = "2026-12-29T11:40:00+00:00"
        page.click("#refreshRun")
        expect(page.locator("#runStatus")).to_contain_text("冲突")
        expect(page.locator("#runConfirmed")).to_contain_text("11:59:30")
        memory.reply.clear()
        page.click("#refreshRun")
        expect(page.locator("#runConfirmed")).to_contain_text("历史，本次待核实")
        expect(page.locator("#runConfirmed")).to_contain_text("11:59:30")
        expect(page.locator("#batches")).to_be_empty()
        expect(page.locator("#attempts button")).to_have_count(0)
        self.assertTrue(all(method == "GET" for method, _ in self.requests))

    def test_late_response_from_previous_user_cannot_restore_their_inventory(self):
        control = self.app.control
        old = control.issue("before", environment=lambda: {"rows": []})
        new = control.issue("after", environment=lambda: {"rows": []})
        page = self.page
        page.goto(self.app.url + "/wizard")
        pending = []
        page.route("**/api/environment", pending.append, times=1)
        with page.expect_request("**/api/environment"):
            page.evaluate("token => {window.openProjectWizard(token,true)}", old)
        page.evaluate("token => window.openProjectWizard(token,true)", new)
        with page.expect_response("**/api/environment"):
            pending[0].fulfill(json={"rows": [dict(kind="site", name="old-site", state="review")],
                                     "projects": True, "tasks": True})
        expect(page.locator("#controls")).to_be_hidden()
        expect(page.locator("#openTasks")).to_be_hidden()
        self.assertNotIn("old-site", page.content())
        self.assertNotIn(old, page.content())
        self.assertNotIn(new, page.content())
