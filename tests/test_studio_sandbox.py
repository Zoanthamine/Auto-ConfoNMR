"""T35. Run an active offline report beside a live control session in Chromium."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from test_portable_project import portable_payload
from test_studio_control import start
import web_studio as studio

try:
    from playwright.sync_api import expect, sync_playwright
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise
    sync_playwright = None


# This synthetic offline document contains no credentials. Both fetches must
# be blocked by the report's policy, even before the control guard can run.
REPORT = """<!doctype html><html><body>
<a id="csv" href="model_assignments.csv">CSV</a><output id="result"></output>
<script>
(async () => {
  const state = {origin: self.origin, parentReadable: false, storage: false, requests: 0};
  try { state.parentReadable = parent !== self && !!parent.document; } catch {}
  try { state.storage = !!localStorage || !!document.cookie; } catch {}
  for (const [path, method] of [['/api/resources/ID', 'GET'], ['/api/session/revoke', 'POST']]) {
    try { await fetch('CONTROL' + path, {method, mode:'no-cors'}); state.requests++; } catch {}
  }
  document.querySelector('#result').textContent = JSON.stringify(state);
})();
</script></body></html>"""


@unittest.skipIf(sync_playwright is None, "install Playwright to run Studio isolation checks")
class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.logs = io.StringIO()
        self.enterContext(redirect_stderr(self.logs))
        self.enterContext(redirect_stdout(self.logs))
        self.old = start(self, report_root=root)
        control = start(self, local_control=True)
        self.token = control.control.issue("local")
        self.rid = control.control.register("local", "project")
        self.path = "/api/resources/" + self.rid
        self.html = REPORT.replace("CONTROL", control.url).replace("/ID'", "/" + self.rid + "'")
        report = root / "legacy.html"
        report.write_text(self.html, encoding="utf-8")
        (root / "model_assignments.csv").write_bytes(b"example\n")
        self.context = self.browser.new_context(accept_downloads=True)
        self.addCleanup(self.context.close)
        self.context.set_default_timeout(8000)
        self.seen = []
        self.context.on("console", lambda msg: self.seen.append(msg.text))

        def local_only(route):
            url = route.request.url
            self.seen.append(url)
            if url.startswith((self.old.url + "/", control.url + "/")):
                route.continue_()
            else:
                route.abort()

        self.context.route("**/*", local_only)
        self.trusted = self.context.new_page()
        response = self.trusted.goto(control.url)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", response.headers)
        self.assertNotIn("access-control-allow-origin", response.headers)
        self.assertEqual(self.authorized(self.path), 200)
        self.page = self.context.new_page()
        self.page.goto(self.old.url)
        self.page.locator("#tab2").click()
        self.page.locator("#report").fill(str(report))
        self.guard = self.enterContext(patch.object(control.control, "handle", wraps=control.control.handle))

    def authorized(self, url, method="GET"):
        # A trusted embedding host passes a token in memory for this call only.
        return self.trusted.evaluate("""async ([path, method, token]) =>
            (await fetch(path, {method, headers: {Authorization: 'Bearer ' + token}})).status
        """, [url, method, self.token])

    def tearDown(self):
        self.seen.extend([self.logs.getvalue(), json.dumps(self.context.storage_state())])
        for page in self.context.pages:
            self.seen.extend([page.url, page.content()])
        self.seen.append(self.trusted.evaluate("JSON.stringify(sessionStorage)"))
        self.assertFalse(any(self.token in value for value in self.seen), "credential in browser or service output")

    def isolated(self, report):
        output = report.locator("#result")
        expect(output).not_to_be_empty()
        state = json.loads(output.text_content())
        self.assertEqual(state, dict(origin="null", parentReadable=False, storage=False, requests=0))
        self.assertEqual(self.guard.call_count, 0)
        self.assertEqual(self.authorized(self.path), 200)

    def test_legacy_root_embedded_report_and_allowlisted_download(self):
        self.page.locator('button[onclick="embedReport()"]').click()
        frame = self.page.frame_locator("#reportFrame")
        self.isolated(frame)
        with self.page.expect_download() as event:
            frame.locator("#csv").click()
        self.assertEqual(event.value.suggested_filename, "model_assignments.csv")
        self.assertEqual(event.value.path().read_bytes(), b"example\n")

    def test_legacy_root_in_a_separate_tab(self):
        with self.context.expect_page() as event:
            self.page.locator('button[onclick="openReport()"]').click()
        self.isolated(event.value)
        self.assertTrue(event.value.evaluate("window.opener === null"))

    def test_demo_report_served_with_the_same_restrictions(self):
        with patch.object(studio, "_demo_report_html", return_value=self.html):
            response = self.page.goto(self.old.url + "/demo-report")
        self.assertIn("sandbox", response.headers["content-security-policy"])
        self.isolated(self.page)

    def test_dropped_html_has_no_network_authority(self):
        self.page.locator("#reportDropzone").evaluate("""(zone, html) => {
            const dataTransfer = new DataTransfer();
            dataTransfer.items.add(new File([html], 'preview.html', {type:'text/html'}));
            zone.dispatchEvent(new DragEvent('drop', {dataTransfer, bubbles:true, cancelable:true}));
        }""", self.html)
        self.isolated(self.page.frame_locator("#reportFrame"))

    def test_file_picker_uses_same_sandbox(self):
        self.page.locator("#reportFile").set_input_files(
            dict(name="report.html", mimeType="text/html", buffer=self.html.encode()))
        self.isolated(self.page.frame_locator("#reportFrame"))

    def test_session_is_private_across_download_reload_and_revocation(self):
        self.page.locator("#tab1").click()
        bundle = studio.api_export_zip(portable_payload())["bytes"]
        with self.page.expect_response("**/api/import-export"):
            self.page.locator("#importExportFile").set_input_files(
                dict(name="model.zip", mimeType="application/zip", buffer=bundle))
        with self.page.expect_download() as event:
            self.page.locator("#exportZipBtn").click()
        with zipfile.ZipFile(event.value.path()) as archive:
            self.assertTrue(any(Path(name).name == "studio_export.json" for name in archive.namelist()))
            for item in archive.infolist():
                self.assertFalse(self.token in item.filename or self.token.encode() in archive.read(item))
        self.trusted.reload()
        self.assertEqual(self.trusted.evaluate("async path => (await fetch(path)).status", self.path), 403)
        self.assertEqual(self.authorized(self.path), 200)
        self.assertEqual(self.authorized("/api/session/revoke", "POST"), 200)
        self.assertEqual(self.authorized(self.path), 403)
