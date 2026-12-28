"""T38. Exercise the export-only Studio with no Windows channel or child process."""
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright

from portable_archive import read_zip
from studio_cases import case_zip
import web_studio


class AutomaticPort(unittest.TestCase):
    def test_browser_blocked_ephemeral_port_is_released_and_retried(self):
        for controlled in (False, True):
            blocked, good = Mock(server_port=6669), Mock(server_port=17001)
            with patch.object(web_studio, "StudioServer", side_effect=[blocked, good]) as bind:
                server = web_studio.create_server(local_control=controlled)
            self.assertIs(server, good)
            self.assertEqual(server.url, "http://127.0.0.1:17001")
            self.assertEqual(bind.call_count, 2)
            blocked.server_close.assert_called_once_with()

    def test_explicit_port_is_never_silently_changed(self):
        with patch.object(web_studio, "StudioServer", return_value=Mock(server_port=6669)):
            self.assertEqual(web_studio.create_server(port=6669).url, "http://127.0.0.1:6669")


class Onboarding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.block = self.enterContext(patch.dict(sys.modules, {"wsl_channel": None, "wsl_control": None}))
        self.launch = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("child")))
        server, thread, url = web_studio.start_server()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        context = self.browser.new_context(viewport={"width": 1360, "height": 900})
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page.set_default_timeout(5000)
        self.errors, self.routes = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("request", lambda req: self.routes.append(req.url.removeprefix(url)))
        self.page.goto(url)
        self.evidence = os.getenv("STUDIO_WIZARD_EVIDENCE")
        if self.evidence:
            self.folder = Path(self.evidence)
            self.folder.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.launch.assert_not_called()
        self.assertFalse(set(self.routes) - {"/", "/api/inspect", "/api/custom-candidate",
                                             "/api/import-export", "/api/export-zip"})

    def upload(self, selector, data):
        field = self.page.locator(selector)
        with self.page.expect_response("**/api/import-export"):
            field.set_input_files(dict(name="sample.zip", mimeType="application/zip", buffer=data))
        expect(field).to_have_value("")
        expect(self.page.locator("#variants .card")).to_have_count(2)

    def export(self, label):
        with self.page.expect_download() as event:
            self.page.click("#exportZipBtn")
        raw = event.value.path().read_bytes()
        files = read_zip(raw)
        manifest = json.loads(files["studio_export.json"])
        self.assertEqual([entry["id"] for entry in manifest["candidates"]], ["A", "B"])
        self.assertIsNone(manifest["experiment"])
        self.assertNotIn("assignments", manifest)
        self.assertFalse({"site", "target", "preferences", "software"} & manifest.keys())
        self.assertEqual(set(files), {"studio_export.json", "inputs/A.sdf", "inputs/A.pdb",
                                      "inputs/B.sdf", "inputs/B.pdb"})
        if self.evidence:
            evidence = dict(browser=self.browser.version, routes=self.routes, manifest=manifest,
                            sha256={k: hashlib.sha256(v.encode()).hexdigest() for k, v in files.items()})
            (self.folder / (label + ".json")).write_text(json.dumps(evidence, indent=2), encoding="utf8")
            self.page.locator("#prepareSummary").screenshot(path=self.folder / (label + ".png"))
        return raw

    def test_two_sdfs_without_wsl_and_zero_peaks(self):
        if sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r"Software\Microsoft\Windows\CurrentVersion\Lxss") as key:
                    count = winreg.QueryInfoKey(key)[0]
            except FileNotFoundError:
                count = 0
            print("P14_WINDOWS " + json.dumps(dict(registered_distributions=count)))
        page = self.page
        self.assertEqual(page.input_value("#studioTarget"), "model")
        page.click("#skipSetup")
        expect(page.locator("#setupChoices")).to_be_hidden()
        self.assertEqual(self.routes, ["/"])
        source = read_zip(case_zip("zero"))
        page.set_input_files("#customFiles", [
            dict(name=c + ".sdf", mimeType="chemical/x-mdl-sdfile", buffer=source[f"inputs/{c}.sdf"].encode())
            for c in "AB"])
        expect(page.locator("#variants .card")).to_have_count(2)
        first = self.export("two-sdf")
        page.reload()
        self.upload("#importExportFile", first)
        second = self.export("reopened")
        self.assertEqual(read_zip(first), read_zip(second))

    def test_target_preference_and_pbs_handoff(self):
        page = self.page
        page.click("#openSetup")
        page.select_option("#studioTarget", "pbs")
        page.click("#rememberTarget")
        page.reload()
        page.click("#openSetup")
        expect(page.locator("#studioTarget")).to_have_value("pbs")
        expect(page.locator("#targetSummary")).to_contain_text("待在集群建项")
        expect(page.locator("#clusterCommands")).to_contain_text("bash 01_submit.sh")
        self.assertNotIn("已提交", page.locator("#pane1").inner_text())
        if self.evidence:
            page.locator("#setup").screenshot(path=self.folder / "pbs.png")
        page.click("#langToggle")
        expect(page.locator("#targetSummary")).to_contain_text("PBS")
        page.select_option("#studioTarget", "local")
        expect(page.locator("#targetSummary")).to_contain_text("ZIP")
        page.click("#clearTarget")
        page.reload()
        self.assertEqual(page.input_value("#studioTarget"), "model")
        self.assertEqual(page.input_value("#mode"), "export")

    def test_practice_never_populates_real_experiments(self):
        page = self.page
        self.upload("#importExportFile", case_zip("split"))
        expect(page.locator("#originalBundle")).to_be_visible()
        page.click("#openSetup")
        self.upload("#practiceZip", case_zip("merged"))
        expect(page.locator("#practiceNotice")).to_contain_text("7")
        expect(page.locator("#originalBundle")).to_be_hidden()
        for mode in ("unassigned", "assigned"):
            page.select_option("#assignmentMode", mode)
            self.export("practice-" + mode)
        page.click("#subtabImport")
        page.click('button[onclick="fillNmrExample()"]')
        self.assertEqual(page.input_value("#nmr"), "")
        page.click("#subtabGrid")
        page.select_option("#assignmentMode", "unassigned")
        self.export("example")

    def test_never_export_a_partial_batch(self):
        page = self.page
        files = read_zip(case_zip("zero"))
        pending = []
        def delay(route):
            if route.request.post_data_json["name"] == "B":
                pending.append(route)
            else:
                route.continue_()
        page.route("**/api/custom-candidate", delay)
        with page.expect_request(lambda req: req.url.endswith("/custom-candidate")
                                 and req.post_data_json["name"] == "B"):
            page.set_input_files("#customFiles", [
                dict(name=c + ".sdf", mimeType="chemical/x-mdl-sdfile", buffer=files[f"inputs/{c}.sdf"].encode())
                for c in "AB"])
        for selector in ("#exportZipBtn", "#prepareBtn"):
            self.assertTrue(page.is_disabled(selector))
        pending[0].continue_()
        expect(page.locator("#variants .card")).to_have_count(2)
        self.export("whole-batch")

    def test_never_apply_a_late_candidate_to_a_replacement_project(self):
        page = self.page
        pending = []
        page.route("**/api/custom-candidate", pending.append)
        page.fill("#customName", "X")
        page.fill("#customStruct", "CCO")
        with page.expect_request("**/api/custom-candidate"):
            page.click('button[onclick="addCustomCandidate()"]')
        page.click("#openSetup")
        self.upload("#practiceZip", case_zip("merged"))
        with page.expect_response("**/api/custom-candidate"):
            pending[0].continue_()
        self.export("late")
        self.assertEqual(page.input_value("#customStruct"), "")
