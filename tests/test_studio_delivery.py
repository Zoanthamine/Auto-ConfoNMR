"""T41. Exercise 2-butanol projects with real HTTP and ledger, simulated chemistry only."""
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from playwright.sync_api import expect

from local_ledger import Ledger
from portable_archive import read_zip
import nmrflow
import report_store
import test_recovery_flow as flow
import test_studio_projects as projects
import web_studio
from studio_engine import Engine
from studio_projects import Site
from test_studio_control import start


class DeliveryFixture(projects.Fixture):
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
        self.plan_freeze = created["freeze_id"]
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


class Delivery(DeliveryFixture):
    def test_republish_and_repeat_transfer_do_not_start_another_attempt(self):
        import wsl_channel
        import wsl_entry
        from test_wsl_channel import TARGET, COST
        from wsl_jobs import WslProject
        self.admit()
        self.complete()
        channel = wsl_channel.Channel(replace(TARGET, site=self.site["id"]), self.root, COST)
        self.site_info = Site(None, projects.LIMITS, projects.REQUEST, channel=channel)

        def receiver(args, *, data, timeout):
            return subprocess.CompletedProcess(args, 0, wsl_entry.respond(data), b"")

        self.enterContext(patch("wsl_entry._identity"))
        self.enterContext(patch("wsl_entry._on_distro_disk", return_value=True))
        self.enterContext(patch("personal_site.load_site", return_value=self.site))
        self.enterContext(patch.object(channel, "_connect", return_value=([], str(self.root), None)))
        self.enterContext(patch("wsl_channel._run", side_effect=receiver))
        self.assertEqual(self.call(self.path)["assessment"], "succeeded")
        publish = dict(prediction=True, confirm=True, expected_version=None)
        first = self.call(self.path + "/publish", publish)["delivery"]
        self.assertEqual(first["state"], "transfer_required")
        version = first["source"]
        self.assertIsNone(first["local"])
        again = self.call(self.path + "/publish", dict(publish, expected_version=version))["delivery"]
        self.assertEqual(again["source"], version)
        route = "reports/" + again["transfer_id"] + "/transfer"
        self.call(route, dict(confirm=True, expected_version="release_" + "e"*32), status=409)
        copy = dict(confirm=True, expected_version=version)
        self.call(route, copy, token=self.control.issue("bob"), status=404)
        self.call(route, dict(copy, output="elsewhere"), status=400)
        for _ in range(2):
            mirror = self.call(route, copy)["delivery"]
            self.assertEqual(mirror["state"], "verified")
            self.assertEqual(mirror["local"], version)
        root = WslProject(channel, self.project.name, self.plan_freeze).root
        self.assertEqual(report_store.latest(root), report_store.latest(self.project))
        request = dict(confirm=True, expected_version=version, sample=mirror["samples"][0])
        with patch.object(channel, "_control", side_effect=OSError("offline")) as remote:
            self.assertFalse(self.call(self.path)["online"])
            remote.reset_mock()
            self.call(self.path + "/open", dict(request, sample="unlisted"), status=409)
            self.call(self.path + "/open", request)
            remote.assert_not_called()
        self.assertEqual(self.before, self.counts())

    def test_closed_host_can_reopen_snapshot_without_authorizing_any_job(self):
        self.admit()
        self.complete()
        self.call(self.path)
        other = start(self, local_control=True)
        self.configure(other.control)
        other.control.enable_runs("alice", {"desk": self.adapter})
        session = dict(server=other, token=other.control.issue("alice"))
        self.assertEqual(self.call("projects/" + self.project.name, **session)["freeze_id"], self.plan_freeze)
        self.assertFalse(self.call(self.path, **session)["delivery"]["enabled"])
        self.call(self.path + "/publish", dict(prediction=True, confirm=True, expected_version=None),
                  status=409, **session)
        self.assertEqual(self.before, self.counts())

    def test_verified_report_only_opens_by_frozen_project_version_and_sample(self):
        self.admit()
        self.complete()
        self.assertEqual(self.call(self.path)["assessment"], "succeeded")
        view = self.call(self.path + "/publish", dict(confirm=True, prediction=True, expected_version=None))
        item = view["delivery"]
        self.assertEqual(item["state"], "published")
        request = dict(confirm=True, sample=item["samples"][0], expected_version=item["local"])
        self.call(self.path + "/open", dict(request, expected_version="release_" + "d"*32), status=409)
        report = self.call(self.path + "/open", request)
        self.assertEqual(len(report["report_id"]), 32)
        self.call("reports/" + report["report_id"], token=self.control.issue("bob"), status=404)
        self.assertEqual(self.before, self.counts())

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

    def test_zero_peaks_are_prediction_only_even_outside_http_and_cannot_be_replayed(self):
        import managed_reports
        self.admit()
        self.complete()
        evidence = self.root / "synthetic"
        evidence.mkdir()
        (evidence / "experiment.csv").write_text("signal,nucleus,ppm\nC1,C,12\n")
        with self.assertRaisesRegex(ValueError, "local"):
            managed_reports.replay(self.project, data_dir=evidence)
        for options in ({}, {"data_dir": evidence}, {"prediction": True, "data_dir": evidence}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "prediction-only"):
                managed_reports.publish_local(self.ledger, self.run_id, site=self.site, **options)
        self.assertFalse((self.project / "results/latest.json").exists())
        self.assertEqual(self.before, self.counts())

    def test_lost_managed_receipt_and_foreign_script_do_not_become_pbs(self):
        import managed_reports
        import report_publication
        import project_console
        self.admit()
        self.complete()
        (self.project / "local-freeze.json").unlink()
        workflow = self.project / "workflow"
        (workflow / "run_nmr.pbs").write_bytes(b"# fixture")
        project_console.manifest(self.project, workflow)
        for entry in (managed_reports.replay, lambda root: report_publication.publish_pbs(root, {})):
            with self.assertRaisesRegex(ValueError, "local"):
                entry(self.project)
        self.assertFalse((self.project / "results/latest.json").exists())
        self.assertEqual(self.before, self.counts())


class DeliveryBrowser(DeliveryFixture):
    @classmethod
    def setUpClass(cls):
        driver = projects.sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def test_sdf_snapshot_separate_consent_reconnect_publish_open_download(self):
        model = self.browser.new_page(accept_downloads=True)
        self.addCleanup(model.close)
        server, thread, url = web_studio.start_server()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        model.goto(url)
        model.click("#skipSetup")
        original = read_zip(self.bundle)
        model.set_input_files("#customFiles", [
            dict(name=c+".sdf", mimeType="chemical/x-mdl-sdfile", buffer=original[f"inputs/{c}.sdf"].encode())
            for c in "AB"])
        expect(model.locator("#variants .card")).to_have_count(2)
        model.click(".task-panel details > summary")
        model.select_option("#conformer_weight", "gfn2_energy")
        with model.expect_download() as export:
            model.click("#exportZipBtn")
        self.bundle = export.value.path().read_bytes()
        self.assertIsNone(json.loads(read_zip(self.bundle)["studio_export.json"])["experiment"])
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
        expect(page.locator("#confirm")).to_be_visible()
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
        body = item.value.path().read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        manifest = report_store.latest(self.project)
        self.assertIn(digest, {manifest["files"][p]["sha256"] for p in manifest["attachments"].values()
                               if Path(p).name == item.value.suggested_filename})
        page.once("dialog", lambda d: d.accept())
        with page.expect_response("**/publish", timeout=45000) as repeated:
            page.click("#publish", timeout=4000)
        self.assertEqual(repeated.value.status, 200)
        self.assertEqual(repeated.value.json()["delivery"]["source"], version)
        self.assertEqual(self.before, self.counts())
        if folder := os.getenv("STUDIO_WIZARD_EVIDENCE"):
            dest = Path(folder)
            dest.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=dest/"published.png", full_page=True)
            (dest/"publication.json").write_text(json.dumps(dict(
                version=version, requests=trace, download=item.value.suggested_filename, sha256=digest,
                new_attempts=0, actual_calculations=0), indent=2), encoding="utf8")
