"""Local viewer layout and keyboard downloads at constrained window sizes."""
import hashlib
import unittest
from unittest.mock import Mock

from studio_reports import Download
from test_studio_control import start

try:
    from playwright.sync_api import expect, sync_playwright
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise
    sync_playwright = None


@unittest.skipIf(sync_playwright is None, "install Playwright for viewer checks")
class ViewerViewportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_viewer(self, width, height):
        server = start(self, local_control=True)
        control = server.control
        token = control.issue("owner")
        # Keep the actual control listener, static viewer and opaque frame.
        # Only the pinned report and its single public file are fixtures.
        name = "dp5_single_" + "candidate" * 7 + ".json"
        self.content = b'{"example":true}'
        key = "a" * 32
        item = dict(name=name, type="application/json", size=len(self.content),
                    sha256=hashlib.sha256(self.content).hexdigest())
        self.report = Mock()
        self.report.preview.return_value = dict(files={key: item}, html=(
            '<main><h1>Results</h1><div style="height:600px"></div>'
            f'<a href="#download-{key}" data-file-key="{key}">Download</a></main>'))
        self.report.download.return_value = Download(name, item["type"], self.content)
        rid = control._register("owner", "report", self.report)
        ctx = self.browser.new_context(viewport=dict(width=width, height=height),
                                       accept_downloads=True, service_workers="block")
        self.addCleanup(ctx.close)
        ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(server.url + "/") else r.abort())
        page = ctx.new_page()
        page.set_default_timeout(8000)
        self.assertEqual(page.goto(server.url + "/viewer").status, 200)
        page.evaluate("([id, token]) => window.openReport(id, token)", [rid, token])
        expect(page.locator("#status")).to_contain_text("可下载")
        body = page.frame_locator("#preview").locator("body")
        expect(body).to_be_visible()
        self.assertEqual(body.evaluate("() => self.origin"), "null")
        return page, name, key

    def assert_fits(self, page):
        width, height, right, bottom, remaining = page.locator("#preview").evaluate("""frame => {
            const box = frame.getBoundingClientRect(), root = document.documentElement;
            return [root.scrollWidth - innerWidth, root.scrollHeight - innerHeight,
                    box.right - innerWidth, box.bottom - innerHeight, box.height / innerHeight];
        }""")
        self.assertLessEqual(max(width, height, right, bottom), 1)
        self.assertGreaterEqual(remaining, .5)

    def test_long_verified_name_keeps_preview_inside_viewport(self):
        page, name, key = self.open_viewer(320, 568)
        self.assert_fits(page)
        anchor = page.frame_locator("#preview").locator("a[data-file-key]")
        page.keyboard.press("Tab")
        expect(anchor).to_be_focused()
        with page.expect_download() as request:
            page.keyboard.press("Enter")
        self.assertEqual(request.value.suggested_filename, name)
        self.assertEqual(request.value.path().read_bytes(), self.content)
        self.report.download.assert_called_once_with(key)
        expect(page.locator("#status")).to_have_text("已核验 " + name)
        self.assert_fits(page)
        page.set_viewport_size(dict(width=568, height=230))
        self.assert_fits(page)

    def test_short_window_leaves_preview_visible_after_resize(self):
        page, _, _ = self.open_viewer(1360, 940)
        for width, height in [(1360, 940), (390, 844), (640, 170), (320, 170), (1024, 768)]:
            with self.subTest(width=width, height=height):
                page.set_viewport_size(dict(width=width, height=height))
                self.assert_fits(page)
                # Compare CSS pixels across the sandbox; screenshot pixels may use a different scale.
                inner = page.frame_locator("#preview").locator("body").evaluate("() => [innerWidth, innerHeight]")
                outer = page.locator("#preview").bounding_box()
                self.assertAlmostEqual(inner[0], outer["width"], delta=1)
                self.assertAlmostEqual(inner[1], outer["height"], delta=1)
        self.report.download.assert_not_called()
