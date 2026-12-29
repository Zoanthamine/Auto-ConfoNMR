"""T41. Exercise 2-butanol projects with real HTTP and ledger, simulated chemistry only."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from playwright.sync_api import expect

from local_ledger import Ledger
import nmrflow
import report_store
import test_recovery_flow as flow
import test_studio_projects as projects
from test_studio_control import start
import web_studio
from studio_engine import Engine
from studio_projects import Site


class Delivery(projects.Fixture):
    row = flow.FlowCase.row
    execute = flow.FlowCase.execute

    def setUp(self):
        original = nmrflow.run_candidate
        super().setUp()
        self.original = original
        self.enterContext(patch("ledger_store._directory", return_value=self.root / "private"))
        self.ledger = Ledger.initialize(projects.LIMITS)
        self.launch = self.enterContext(patch("managed_host.launch", return_value=[]))
        self.site_info = Site(lambda: self.site, projects.LIMITS, projects.REQUEST)
        self.control.enable_runs("alice", {"desk": self.adapter}, submit=True, publish=True)
        data = dict(projects.portable_payload(), task_preset="conformers_only", experiment_rows=[],
                    assignment_rows=[], modules=dict(conformer_weight="gfn2_energy"))
        self.bundle = web_studio.api_export_zip(data)["bytes"]
        self.calls = []

    def adapter(self, record):
        return Engine(self.site_info, record["project_id"], record["freeze_id"],
                      output_bytes=100, scratch_bytes=100)

    def admit(self):
        body = projects.sample(self.bundle)
        plan = self.call("projects/plan", body)
        created = self.call("projects/create", projects.approve(plan, body), status=201)
        meta = self.call("runs/project/" + created["project_id"])
        self.assertEqual(meta["peaks"], 0)
        intent = {k: meta[k] for k in ("project_id", "key", "freeze_id", "candidates")}
        view = self.call("runs", dict(intent, confirm=True), status=202)
        self.bind(created, view)

    def bind(self, created, view):
        self.project = self.root / created["project_id"]
        self.output = self.project / "过程文件"
        self.run_id = view["run_id"]
        self.path = "runs/" + self.run_id
        self.assertEqual(self.launch.call_count, 1)

    def complete(self):
        # P08 fixture supplies every external command, parent identity and exit proof.
        with (patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, openconf=None),
              patch.object(nmrflow, "run_candidate", self.original),
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            for cid in ("A", "B"):
                self.execute(cid)
        self.before = self.counts()

    def counts(self):
        return (self.launch.call_count, list(self.calls),
                [self.row(c)["attempt_id"] for c in ("A", "B")])

    def test_incomplete_or_unconfirmed_publication_fails_without_work(self):
        self.admit()
        request = dict(confirm=True, prediction=True, expected_version=None)
        route = self.path + "/publish"
        self.call(route, request, status=409)
        self.call(route, dict(request, path="secret"), status=400)
        self.call(route, request, origin=False, status=403)
        self.complete()
        self.call(self.path)
        for bad in (dict(confirm=False), dict(prediction=False), dict(expected_version="release_" + "1"*32)):
            self.call(route, dict(request, **bad), status=409)
        self.assertFalse((self.project / "results/latest.json").exists())
        self.assertEqual(self.before, self.counts())


class DeliveryBrowser(Delivery):
    @classmethod
    def setUpClass(cls):
        driver = projects.sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def test_sdf_snapshot_separate_consent_reconnect_publish_open_download(self):
        page = self.browser.new_page(service_workers="block", accept_downloads=True)
        self.addCleanup(page.close)
        page.set_default_timeout(10000)
        trace = []
        page.on("response", lambda r: trace.append([r.request.method, r.url.split("/api/")[-1], r.status])
                if "/api/" in r.url else None)
        page.goto(self.server.url + "/wizard")
        page.evaluate("t=>window.openProjectWizard(t)", self.token)
        page.select_option("#site", "desk")
        page.set_input_files("#bundle", dict(name="2-butanol.zip", mimeType="application/zip", buffer=self.bundle))
        page.click("#plan")
        for name in ("acceptChanges", "acceptConcurrency", "confirm"):
            if page.locator("#" + name).is_visible():
                page.check("#" + name)
        with page.expect_response("**/api/projects/create") as response:
            page.click("#create")
        created = response.value.json()
        self.launch.assert_not_called()
        page.click("#openTasks")
        expect(page.locator("#submitRun")).to_be_disabled()
        page.check("#runConfirm")
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/runs")) as response:
            page.click("#submitRun")
        self.assertEqual(response.value.status, 202)
        self.bind(created, response.value.json())
        self.complete()
        page.reload()
        page.evaluate("t=>window.openProjectWizard(t)", self.control.issue("alice"))
        page.click("#openTasks")
        page.click("#runList button")
        expect(page.locator("#runId")).to_have_text(self.run_id)
        expect(page.locator("#prediction")).to_be_checked()
        expect(page.locator("#prediction")).to_be_disabled()
        page.once("dialog", lambda d: d.accept())
        with page.expect_response("**/publish", timeout=45000) as published:
            page.click("#publish")
        self.assertEqual(published.value.status, 200, published.value.text()[:240])
        version = report_store.latest(self.project)["version"]
        expect(page.locator("#delivery")).to_contain_text(version)
        with page.expect_popup() as popup:
            page.click("#openReport")
        report = popup.value
        report.set_default_timeout(10000)
        frame = report.frame_locator("#preview")
        links = frame.locator("a[data-file-key]")
        expect(links.first).to_be_attached()
        frame.locator("details").evaluate_all("nodes=>nodes.forEach(n=>n.open=true)")
        with report.expect_download() as item:
            links.first.click()
        self.assertTrue(item.value.path().stat().st_size)
        self.assertEqual(self.before, self.counts())
        if folder := os.getenv("STUDIO_WIZARD_EVIDENCE"):
            dest = Path(folder)
            dest.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=dest/"published.png", full_page=True)
            (dest/"publication.json").write_text(json.dumps(dict(
                version=version, requests=trace, download=item.value.suggested_filename,
                new_attempts=0, actual_calculations=0), indent=2), encoding="utf8")
