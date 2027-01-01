"""S01/M01–M05. Real desktop settings in disposable, loopback-only sessions."""
import csv
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import desktop_host
import download_sources
import local_desktop
from portable_archive import read_zip
from resource_budget import GIB
import settings_transfer
from studio_cases import case_zip
import web_studio

try:
    from playwright.sync_api import expect, sync_playwright
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright required for the desktop workbench")
class SettingsBrowser(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.prefs = root / "prefs"
        self.export = root / "export"
        self.errors, self.blocked = [], []
        self.page, self.wizards, self.browser = self.enterContext(desktop_host.session(
            root / "export", headless=True, settings_root=self.prefs, on_blocked=self.blocked.append))
        self.page.set_default_timeout(8000)
        self.page.set_viewport_size(dict(width=1280, height=800))
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        expect(self.page.locator("#openSettings")).to_be_visible()

    def tearDown(self):
        self.assertEqual((self.errors, self.blocked, self.wizards), ([], [], []))

    def snapshot(self, name):
        if folder := os.environ.get("STUDIO_TEST_EVIDENCE"):
            path = Path(folder) / self._testMethodName
            path.mkdir(parents=True, exist_ok=True)
            self.page.locator("#settingsDialog").screenshot(path=path / (name + ".png"))

    def opened(self):
        self.page.click("#openSettings")
        expect(self.page.locator("#settingsStart")).to_be_visible()

    def preview(self, data):
        self.page.set_input_files("#settingsFile", dict(name="settings.json", mimeType="application/json",
                                                          buffer=data))

    def apply(self):
        self.page.click("#settingsApply")
        expect(self.page.locator("#settingsDialog")).to_be_hidden()

    def download(self, selector="#settingsDownload"):
        with self.page.expect_download() as event:
            self.page.click(selector)
        return event.value.path().read_bytes()

    def read(self):
        return self.page.evaluate("async()=> (await desktopSettings({op:'load'})).settings")

    def test_empty_workbench_group_selection_cancel_reopen_and_undo(self):
        p = self.page
        self.opened()
        self.snapshot("empty-zh")
        p.set_viewport_size(dict(width=320, height=568))
        self.assertTrue(p.locator("#settingsDialog").evaluate("e=>e.scrollWidth<=e.clientWidth+1"))
        p.set_viewport_size(dict(width=1280, height=800))
        doc = json.loads(self.download())
        expect(p.locator("#saved-file")).to_contain_text("Auto-ConfoNMR-settings-")
        only, = self.export.glob("Auto-ConfoNMR-settings-*.json")
        self.assertEqual(json.loads(only.read_bytes()), doc)
        groups = doc["settings"]
        self.assertEqual(set(groups), {"interface", "project"})
        self.assertNotIn("charge", groups["project"])
        self.assertNotIn("multiplicity", groups["project"])
        self.assertFalse(self.prefs.exists())
        groups.update(interface=dict(language="en", target="pbs"), source=dict(channel="offline"))
        groups["project"]["solvent"] = "water"
        raw = json.dumps(doc).encode()
        self.opened()
        self.preview(raw)
        expect(p.locator('#settingsGroups input[value="source"]')).not_to_be_checked()
        p.click("#settingsCancel")
        expect(p.locator("#settingsStart")).to_be_visible()
        self.assertFalse(self.prefs.exists())
        self.preview(raw)
        p.uncheck('#settingsGroups input[value="project"]')
        self.apply()
        self.assertEqual(self.read(), {"interface": groups["interface"]})
        expect(p.locator("#studioTarget")).to_have_value("pbs")
        expect(p.locator("#solvent")).to_have_value("chloroform")
        p.reload()
        expect(p.locator("#openSettings")).to_have_text("Transfer settings")
        self.opened()
        self.preview(raw)
        expect(p.locator("#settingsApply")).to_have_text("Confirm import")
        self.snapshot("preview-en")
        self.apply()
        expect(p.locator("#solvent")).to_have_value("water")
        p.reload()
        expect(p.locator("#solvent")).to_have_value("water")
        self.opened()
        p.click("#settingsRestore")
        expect(p.locator("#settingsApply")).to_have_text("Confirm restore")
        self.apply()
        expect(p.locator("#solvent")).to_have_value("chloroform")
        self.assertEqual(self.read(), {"interface": groups["interface"]})

    def test_v62_plan_and_v5_preferences_stay_separate(self):
        from test_v62_plan import structure

        p = self.page
        p.click('[data-target="pbs"]')
        p.select_option("#pbsProtocol", "v62_polyol")
        p.set_input_files("#customFiles", dict(name="Diol.sdf", mimeType="chemical/x-mdl-sdfile",
                                                buffer=structure().encode()))
        p.fill("#pbsCID", "Diol")
        p.select_option("#pbsSolvent", "dmso")
        p.fill("#pbsDft", "12")
        expect(p.locator("#pbsPreview")).to_contain_text("DFT ≤ 12")
        project = p.locator('#settingsExport input[value="project"]')
        scope = p.locator("#settingsPbsScope")
        self.opened()
        self.assertFalse(project.is_checked())
        expect(scope).to_contain_text("导出 V6.2 方案")
        self.assertEqual(json.loads(self.download())["settings"], {"interface": {"target": "pbs", "language": "zh"}})

        p.click("#langToggle")
        self.opened()
        expect(scope).to_contain_text("Export V6.2 plan")
        expect(p.locator("#settingsExport")).to_contain_text("V5 project options")
        project.check()
        doc = json.loads(self.download())
        self.assertEqual(doc["settings"]["project"]["solvent"], "chloroform")
        doc["settings"]["project"]["solvent"] = "water"
        self.opened()
        self.preview(json.dumps(doc).encode())
        expect(p.locator("#settingsGroups")).to_contain_text("V5 project options")
        expect(scope).to_be_visible()
        group = p.locator('#settingsGroups input[value="project"]')
        expect(group).not_to_be_checked()
        group.check()
        expect(p.locator("#settingsDraft")).to_contain_text("V5")
        p.check("#settingsApplyHere")
        self.apply()
        expect(p.locator("#solvent")).to_have_value("water")
        plan = json.loads(self.download("#pbsPlanSave"))
        self.assertEqual((plan["candidate"], plan["mode"], plan["solvent"], plan["n_dft"]),
                         ("Diol", "v62_polyol", "dmso", 12))
        p.select_option("#pbsProtocol", "v62")
        self.opened()
        expect(project).not_to_be_checked()
        p.click("#settingsClose")
        p.select_option("#pbsProtocol", "v5")
        self.opened()
        expect(project).to_be_checked()
        expect(scope).to_be_hidden()

    def test_budget_requires_explicit_review_and_channels_are_opt_in(self):
        p = self.page
        self.opened()
        p.uncheck('#settingsExport input[value="interface"]')
        p.uncheck('#settingsExport input[value="project"]')
        expect(p.locator("#settingsDownload")).to_be_disabled()
        p.check('#settingsExport input[value="resources"]')
        p.check('#settingsExport input[value="source"]')
        for name, value in (("Cores", "12"), ("Memory", "20"), ("Concurrent", "2"), ("MaxCore", "768")):
            p.fill("#settings" + name, value)
        p.select_option("#settingsChannel", "official")
        data = self.download()
        groups = json.loads(data)["settings"]
        self.assertEqual(set(groups), {"resources", "source"})
        self.assertEqual(groups["resources"]["memory_bytes"], 20 * GIB)
        limits = dict(affinity_cores=4, available_bytes=8 * GIB, reserve_bytes=GIB)
        # Drive the real two-window bridge. Only the platform and site are simulated.
        assistants = []
        original = local_desktop.Assistant

        def isolated(*args):
            assistant = original(*args)
            assistant.state = self.prefs.parent / "station"
            assistant.sources = download_sources.Sources(self.prefs.parent / "sources.json")
            assistant.setup = None
            assistants.append(assistant)
            return assistant

        env = dict(platform="ubuntu", target="local", rows=[])
        with patch("local_desktop.Assistant", side_effect=isolated), patch("studio_environment.discover", return_value=env):
            self.assertTrue(p.evaluate("() => requestEnvironment('local')"))
            wizard = self.wizards[0]
            self.addCleanup(self.wizards.clear)
            wizard.locator("#localAssist > summary").click()
            wizard.locator('[data-local="inspect"]').click()
            expect(wizard.locator('[data-local="inspect"]')).to_be_enabled()
            target = assistants[0].target = Mock(peer=None)
            target.volumes.return_value = {}
            target.invoke.return_value = dict(site={"work_root":"/example"}, storage={}, limits=limits,
                                              request=groups["resources"],
                                              probe=dict(status="unverified", checked="cpu", items={}, task="quick"))
            wizard.locator('[data-local="plan"]').dispatch_event("click")
            expect(wizard.locator("#localReview")).to_be_visible()
            self.opened()
            self.preview(data)
            expect(p.locator("#settingsSuggestedValue")).to_contain_text("7 GiB")
            expect(p.locator("#settingsApply")).to_be_disabled()
            self.snapshot("budget-zh")
            p.check("#settingsSuggested")
            self.apply()
            target.invoke.assert_called_once_with("plan")
            wizard.close()
            self.wizards.clear()
            self.opened()
            self.preview(data)
            expect(p.locator("#settingsBudgetState")).to_contain_text("需在目标机复核")
            p.click("#settingsClose")
        self.assertEqual(self.read(), {"resources": dict(cores=4, memory_bytes=7*GIB,
                                                         concurrent=1, orca_maxcore_mb=768)})
        self.assertFalse((self.prefs.parent / "sources.json").exists())

    def test_old_site_missing_preferences_cannot_be_applied(self):
        self.opened()
        self.preview(json.dumps(dict(kind="local", id="old", python="/PRIVATE/python", software={},
                                      schema_version=1, preferences={"cores_per_candidate": 2})).encode())
        expect(self.page.locator("#settingsStatus")).to_contain_text("每组内存")
        expect(self.page.locator("#settingsApply")).to_be_disabled()
        expect(self.page.locator("#settingsPreview")).not_to_contain_text("PRIVATE")
        self.assertFalse(self.prefs.exists())

    def test_old_project_only_transfers_options_and_keeps_current_assignments(self):
        p = self.page
        package = case_zip("merged")
        files = read_zip(package)
        original = json.loads(files["studio_export.json"])
        original.update(solvent="water", charge=1, candidates=[{"id": "PRIVATE_MARKER"}])
        p.set_input_files("#importExportFile", dict(name="current.zip", mimeType="application/zip", buffer=package))
        expect(p.locator("#variants .card")).to_have_count(2)
        self.opened()
        self.preview(json.dumps(original).encode())
        expect(p.locator("#settingsOmitted")).to_contain_text("experiment")
        expect(p.locator("#settingsPreview")).not_to_contain_text("PRIVATE_MARKER")
        expect(p.locator("#settingsApplyHere")).not_to_be_checked()
        self.apply()
        expect(p.locator("#solvent")).to_have_value("chloroform")
        self.opened()
        self.preview(json.dumps(original).encode())
        p.check("#settingsApplyHere")
        self.apply()
        expect(p.locator("#solvent")).to_have_value("water")
        expect(p.locator("#charge")).to_have_value("0")
        self.opened()
        pure = self.download()
        for marker in (b"PRIVATE_MARKER", b"candidates", b"experiment", b"assignments", b"sdf_text", b"pdb_text"):
            self.assertNotIn(marker, pure)
        saved = read_zip(self.download("#exportZipBtn"))
        for name, count in (("experiment.csv", 7), ("assignments.csv", 14)):
            rows = list(csv.DictReader(io.StringIO(saved[name])))
            self.assertEqual(len(rows), count)
            self.assertEqual(rows, list(csv.DictReader(io.StringIO(files[name]))))
        self.assertEqual([r["atoms"] for r in rows if r["signal"] == "H2"], ["9;10", "9;10"])
        for element, data in (("practiceZip", package), ("importExportFile", case_zip("zero"))):
            p.set_input_files("#" + element, dict(name="other.zip", mimeType="application/zip", buffer=data))
            expect(p.locator("#" + element)).to_have_value("")
            saved = read_zip(self.download("#exportZipBtn"))
            self.assertNotIn("experiment.csv", saved)
            self.assertNotIn("assignments.csv", saved)

    def test_plain_pages_bad_files_expired_confirmation_and_owner_change_never_write(self):
        p = self.page
        context = self.browser.new_context(offline=True)
        try:
            plain = context.new_page()
            plain.set_content(web_studio.PAGE)
            self.assertTrue(plain.evaluate("typeof window.desktopSettings==='undefined'"))
            expect(plain.locator("#openSettings")).to_be_hidden()
        finally:
            context.close()
        self.opened()
        self.preview(b'{"format":"confonmr_settings","version":2}')
        expect(p.locator("#settingsStatus")).to_contain_text("版本")
        self.preview(b'{"site":"private","site":"duplicate"}')
        expect(p.locator("#settingsStatus")).to_contain_text("无效")
        self.preview(b'!' * ((1 << 20)+1))
        expect(p.locator("#settingsStatus")).to_contain_text("1 MiB")
        raw = settings_transfer.export_settings({"interface": {"language": "en", "target": "local"}},
                                                ["interface"]).encode()
        for expired in (True, False):
            with self.subTest(expired=expired):
                self.preview(raw)
                expect(p.locator("#settingsApply")).to_be_visible()
                expect(p.locator("#settingsApply")).to_be_enabled()
                if expired:
                    p.evaluate("async()=>desktopSettings({op:'cancel'})")
                    p.click("#settingsApply")
                else:
                    with patch.object(desktop_host, "identity", return_value="changed"):
                        p.click("#settingsApply")
                        expect(p.locator("#settingsStatus")).to_contain_text("过期")
                expect(p.locator("#settingsStatus")).to_contain_text("过期")
                self.assertFalse(self.prefs.exists())
