"""Desktop-only source review, using temporary user data and inert platform ports."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright

import download_sources
import local_desktop
import settings_transfer
import studio_setup
from test_studio_control import start


class SourcePanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.server = start(self, local_control=True)
        self.assist = local_desktop.Assistant(self.server.control, "alice", lambda: "alice")
        self.assist.setup = None
        self.assist.state = self.home / "state"
        self.path = self.home / "config" / "sources.json"
        self.assist.sources = download_sources.Sources(self.path)
        self.assist.settings_root = self.home / "settings"
        self.media = self.home / "compute.tar.gz"
        self.media.write_bytes(b"offline")
        self.assist.kit = dict(bytes=7, expanded=42, sha256=hashlib.sha256(b"offline").hexdigest(),
                               version="test", pin="e"*64, archive=self.home / "original")
        self.launch = self.enterContext(patch("local_windows_native.run", side_effect=AssertionError))
        self.admin = self.enterContext(patch("local_windows_native.install_system", side_effect=AssertionError))
        self.fetch = self.enterContext(patch("component_cache._download", side_effect=AssertionError))
        self.requests, self.errors = [], []

    def open(self, *, windows=False):
        page = self.browser.new_page(viewport={"width": 1160, "height": 960})
        self.page = page
        self.addCleanup(page.close)
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.set_default_timeout(6000)

        def offline(route):
            if route.request.url.startswith(self.server.url + "/"):
                return route.continue_()
            self.requests.append(route.request.resource_type)
            route.abort()
        page.route("**/*", offline)
        with patch("local_desktop.Assistant", return_value=self.assist):
            local_desktop.bind(page, self.server, "alice", lambda: "alice",
                               settings_root=self.assist.settings_root)
        env = dict(platform="windows" if windows else "ubuntu", target="local", rows=[])
        self.enterContext(patch("studio_environment.discover", return_value=env))
        studio_setup.connect(page, self.server, "alice")
        page.locator("#localAssist > summary").click()
        return page

    def tearDown(self):
        self.assertEqual(self.requests, [])
        self.assertEqual(self.errors, [])
        for mock in (self.launch, self.admin, self.fetch):
            mock.assert_not_called()

    def click(self, name, *, source=False):
        attr = "choice" if source else "local"
        self.page.locator(f'[data-{attr}="{name}"]').click()
        expect(self.page.locator('[data-local="inspect"]')).to_be_enabled()

    def approve(self):
        expect(self.page.locator('[data-local="confirm"]')).to_be_disabled()
        self.page.check("#localConsent")
        self.click("confirm")

    def capture(self, name):
        if out := os.getenv("SOURCE_PANEL_EVIDENCE"):
            path = Path(out)
            path.mkdir(parents=True, exist_ok=True)
            self.page.locator("#localSources").screenshot(path=path/(name+".png"),
                                                           mask=[self.page.locator("#sourcePath")],
                                                           mask_color="#dbe9e7")

    def test_linux_new_file_external_edit_and_backup_without_host_or_network(self):
        page = self.open()
        self.click("status", source=True)
        expect(page.locator("#sourceLinux")).to_contain_text("APT")
        expect(page.locator("#sourcePath")).to_have_text(str(self.path))
        self.click("create", source=True)
        self.click("cancel")
        self.assertFalse(self.path.exists())
        self.click("create", source=True)
        self.approve()
        original = self.path.read_bytes()
        with patch.object(self.assist.sources, "open_folder") as show:
            self.click("folder", source=True)
            show.assert_called_once_with()
        with patch("local_port.choose_archive", return_value=self.media) as picker:
            self.click("local", source=True)
            picker.assert_called_once_with(compute=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.approve()
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), original)
        self.assertEqual(self.assist.sources.load().media, self.media)
        self.capture("linux-local")
        self.path.write_bytes(original)
        self.click("reload", source=True)
        expect(page.locator("#localSummary")).to_contain_text("本地介质")
        self.path.write_bytes(original+b" ")
        self.approve()
        expect(page.locator("#localStatus")).to_contain_text("sources_changed")
        self.click("reload", source=True)
        self.approve()
        expect(page.locator("#localStatus")).to_contain_text("来源已更新")
        self.path.write_text('{"schema_version": 9}', encoding="utf8")
        self.click("reload", source=True)
        expect(page.locator("#sourceCurrent")).to_contain_text("schema_version")
        self.capture("linux-invalid")
        self.click("reset", source=True)
        self.approve()
        self.assertEqual(json.loads(self.path.with_suffix(".json.invalid.bak").read_bytes()),
                         {"schema_version": 9})
        self.assertEqual(self.path.read_bytes(), original)
        self.click("later", source=True)
        expect(page.locator("#localSources")).to_be_hidden()
        page.close()
        page = self.open()
        self.click("status", source=True)
        expect(page.locator("#sourceCurrent")).to_contain_text("随包")
        expect(page.locator('[data-choice="create"]')).to_be_hidden()
        self.assertFalse(self.assist.state.exists())

    def test_invalid_first_open_requires_review_after_manual_repair(self):
        self.assist.sources.plan("create")[1]()
        original = json.loads(self.path.read_bytes())
        self.path.write_bytes(b" " * 16385)
        page = self.open()
        self.click("status", source=True)
        expect(page.locator('[data-choice="folder"]')).to_be_visible()
        expect(page.locator('[data-choice="reset"]')).to_be_hidden()
        original.update(components="local", media=dict(compute=str(self.media)))
        self.path.write_text(json.dumps(original), encoding="utf-8")
        self.media.write_bytes(b"unmatch")
        self.click("reload", source=True)
        expect(page.locator("#localStatus")).to_contain_text("media_mismatch")
        self.media.write_bytes(b"offline")
        self.click("reload", source=True)
        expect(page.locator("#localSummary")).to_contain_text("16 KiB")
        self.media.write_bytes(b"unmatch")
        self.approve()
        expect(page.locator("#localStatus")).to_contain_text("media_mismatch")
        self.media.write_bytes(b"offline")
        self.click("reload", source=True)
        self.approve()
        expect(page.locator("#sourceCurrent")).to_contain_text(self.assist.source_view["media_id"])

    def test_windows_channel_review_english_and_failures_never_replay(self):
        setup = self.assist.setup = Mock()
        ready = dict(host=dict(web_download=True), state="confirm", revision="before",
                     options=[], reason="Ubuntu", can_install=True, code="empty")
        setup.inspect.return_value = setup.resume.return_value = ready
        page = self.open(windows=True)
        self.click("status", source=True)
        expect(page.locator('[data-choice="web"]')).to_be_disabled()
        self.click("inspect")
        page.click("#langToggle")
        self.click("web", source=True)
        expect(page.locator("#localSummary")).to_contain_text("Official web")
        self.approve()
        self.assertEqual(self.assist.sources.load().distro, "web")
        expect(page.locator("#localHost")).to_be_hidden()
        setup.prepare.assert_not_called()
        self.capture("windows-web-en")
        for code, text in [("certificate", "Certificate"), ("network", "network"), ("timeout", "Timed out"),
                           ("access_denied", "Access denied"), ("windows_space", "Free space"),
                           ("unsupported_launcher", "separate instance"), ("policy", "restricted"),
                           ("elevation_declined", "Elevation cancelled"),
                           ("register_unknown", "original instance"), ("system_unknown", "Windows")]:
            setup.resume.return_value = dict(state="blocked", reason="opaque", code=code)
            self.click("inspect")
            expect(page.locator("#localStatus")).to_contain_text(text)
            expect(page.locator("#localHost")).to_be_hidden()
        self.click("later", source=True)
        setup.prepare.assert_not_called()
        self.assertFalse(self.assist.state.exists())

    def test_progress_unknown_and_confirm_cannot_be_replayed(self):
        setup = self.assist.setup = Mock()
        ready = dict(host=dict(web_download=True), state="confirm", revision="old",
                     options=[], reason="Ubuntu", can_install=True, code="empty")
        setup.inspect.return_value = setup.resume.return_value = ready
        page = self.open(windows=True)
        self.click("inspect")
        expect(page.locator("#localSources")).to_be_hidden()
        self.click("prepare")
        # Hold the single inert confirmation, advance browser time, then let it finish.
        page.clock.install()
        page.evaluate("""() => {
          const bridge = window.localSetup;
          window.localSetup = (...args) => new Promise(resolve => {
            window.releaseStep = () => resolve(bridge(...args));
          });
        }""")
        setup.prepare.return_value = dict(state="blocked", code="register_unknown")
        page.check("#localConsent")
        page.click('[data-local="confirm"]')
        page.clock.fast_forward(16000)
        expect(page.locator("#localStatus")).to_contain_text("进度未知")
        expect(page.locator('[data-local="confirm"]')).to_be_disabled()
        setup.prepare.assert_not_called()
        page.evaluate("() => window.releaseStep()")
        expect(page.locator("#localStatus")).to_contain_text("不要重复注册")
        expect(page.locator("#localSources")).to_be_visible()
        expect(page.locator("#localHost")).to_be_hidden()
        setup.prepare.assert_called_once()

    def test_changed_selection_blocks_stage_and_install(self):
        assistant = self.assist
        token = self.server.control.issue("alice")
        request = dict(action="stage", mode="sdf-quick", xtb=False)
        def accept(review):
            return assistant.handle(token, dict(action="confirm", key=review["key"], confirmed=True))
        with patch("local_port.Target") as target:
            port = target.return_value
            port.stage.return_value = {"action": "install"}
            review = assistant.handle(token, request)
            assistant.sources.plan("create")[1]()
            with self.assertRaisesRegex(ValueError, "sources_changed"):
                accept(review)
            port.stage.assert_not_called()
            self.assertEqual(assistant.handle(token, dict(action="stage", mode="model", xtb=False))
                             ["download_bytes"], 0)
            accept(assistant.handle(token, dict(action="sources", choice="reload")))
            installing = accept(assistant.handle(token, request))
            assistant.sources.plan("offline")[1]()
            with self.assertRaisesRegex(ValueError, "sources_changed"):
                accept(installing)
            port.install.assert_not_called()

    def test_model_only_ignores_broken_sources_without_windows_or_download(self):
        token = self.server.control.issue("alice")
        self.assist.setup = Mock()
        self.assist.kit = None
        self.assist.sources.plan("create")[1]()
        self.path.write_bytes(b"broken")
        model = self.assist.handle(token, dict(action="stage", mode="model", xtb=False))
        self.assertEqual((model["state"], model["download_bytes"]), ("model", 0))
        self.assertEqual(self.assist.setup.mock_calls, [])
        self.assertEqual(self.path.read_bytes(), b"broken")
        self.assertFalse(self.assist.state.exists())

    def test_budget_and_channel_are_suggestions_only(self):
        assistant = self.assist
        pref = settings_transfer.SettingsTransfer(assistant.settings_root)
        budget = dict(cores=8, concurrent=2, memory_bytes=16 << 30, orca_maxcore_mb=1500)
        text = settings_transfer.export_settings(dict(resources=budget, source={"channel":"offline"}),
                                                 ["resources", "source"])
        preview = pref.handle(dict(op="preview", text=text))
        self.assertTrue(pref.handle(dict(op="apply", token=preview["token"], groups=preview["groups"]))["ok"])
        token = self.server.control.issue("alice")
        status = assistant.handle(token, dict(action="sources", choice="status"))
        self.assertEqual(status["suggested_channel"], "offline")
        self.assertFalse(self.path.exists())
        assistant.target = Mock(peer=None)
        assistant.target.volumes.return_value = {}
        limits = dict(affinity_cores=4, available_bytes=8<<30, reserve_bytes=1<<30)
        assistant.target.invoke.return_value = dict(site={"work_root":"/example"}, storage={}, limits=limits,
                                                     request={"cores":2}, probe={"status":"unverified"})
        review = assistant.handle(token, dict(action="plan"))["details"]
        self.assertEqual(review["preferred_budget"]["state"], "over")
        self.assertEqual(review["preferred_budget"]["suggestion"],
                         dict(cores=4, memory_bytes=7<<30, concurrent=1, orca_maxcore_mb=1500))
        self.assertEqual(review["request"], {"cores":2})
        self.assertEqual(assistant.target.invoke.call_count, 1)
        self.assertFalse(self.path.exists())
