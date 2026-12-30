"""T35. Run an active offline report beside a live control session in Chromium."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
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
        expect(self.page.locator("#reportFrame")).to_be_hidden()
        self.page.locator("#reportFolderPreview").click()
        self.isolated(self.page.frame_locator("#reportFrame"))

    def test_file_picker_uses_same_sandbox(self):
        self.page.locator("#reportFile").set_input_files(
            dict(name="report.html", mimeType="text/html", buffer=self.html.encode()))
        expect(self.page.locator("#reportFrame")).to_be_hidden()
        self.page.locator("#reportFolderPreview").click()
        self.isolated(self.page.frame_locator("#reportFrame"))

    def sample_folder(self, links, files):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "样品 A"
        folder.mkdir()
        anchors = "".join(f'<a href="{path}">item</a>' for path in links)
        (folder / "诊断报告.html").write_text(self.html + anchors, encoding="utf8")
        for name, content in files.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return folder

    def test_folder_digests_are_per_relative_path_and_preview_is_explicit(self):
        a, b = [f"module_exports/conformers/{cid}/populations.csv" for cid in ("A", "B")]
        expected = {a: b"A\n", b: b"B\n", "model_assignments.csv": b"signals\n"}
        folder = self.sample_folder([a, a, b.replace("/", "%2F"), "#csv"], expected)
        requests = []
        self.page.on("request", lambda request: requests.append(request.url))
        self.page.locator("#reportFolder").set_input_files(folder)
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "ready")
        expect(self.page.locator("#reportTally")).to_have_text("3 / 3")
        expect(self.page.locator("#reportFrame")).to_be_hidden()
        self.assertEqual(requests, [])
        self.assertEqual(self.guard.call_count, 0)
        rows = self.page.locator("#reportCheckList li")
        actual = rows.evaluate_all("""rows => Object.fromEntries(rows.map(row =>
            [row.dataset.path, row.querySelector('.digest').textContent]))""")
        self.assertEqual(actual, {k: hashlib.sha256(v).hexdigest() for k, v in expected.items()})
        expect(self.page.locator("#reportPageDigest")).to_have_text(
            hashlib.sha256((folder / "诊断报告.html").read_bytes()).hexdigest())
        self.page.locator("#langToggle").click()
        expect(self.page.locator("#reportCheckStatus")).to_have_text("All linked attachments read")
        self.page.locator("#reportCheckDetails summary").click()
        self.page.set_viewport_size(dict(width=320, height=568))
        self.assertTrue(self.page.locator("#reportCheck").evaluate("box => box.scrollWidth <= box.clientWidth + 1"))
        self.page.locator("#reportFolderPreview").click()
        expect(self.page.locator("#reportNotice")).to_contain_text("unavailable")
        frame = self.page.frame_locator("#reportFrame")
        self.isolated(frame)
        expect(frame.locator("a[href]")).to_have_count(1)
        expect(frame.locator('a[href="#csv"]')).to_have_count(1)

    def inventory(self, folder):
        self.page.locator("#reportFolder").set_input_files(folder)
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "ready")
        with self.page.expect_download() as download:
            self.page.locator("#saveInventory").click()
        self.assertEqual(download.value.suggested_filename, "report.sha256")
        return download.value.path().read_bytes()

    def compare(self, raw, state):
        self.page.locator("#sourceInventory").set_input_files(
            dict(name="report.sha256", mimeType="text/plain", buffer=raw))
        expect(self.page.locator("#inventoryStatus")).to_have_attribute("data-state", state)
        return self.page.locator("#inventoryDiff li").evaluate_all(
            "rows => rows.map(row => [row.dataset.path, row.dataset.state])")

    def test_inventory_matches_exact_bytes_and_distinguishes_same_named_attachments(self):
        a, b = [f"module_exports/conformers/{cid}/populations.csv" for cid in "AB"]
        files = {a: b"A\r\n", b: b"B\n", "model_assignments.csv": b"table"}
        folder = self.sample_folder([a, b, a], dict(files, private=b"excluded"))
        requests = []
        self.page.on("request", lambda req: requests.append(req.url))
        raw = self.inventory(folder)
        files["诊断报告.html"] = (folder / "诊断报告.html").read_bytes()
        self.assertEqual(raw, "".join(f"{hashlib.sha256(files[n]).hexdigest()}  {n}\n"
                                      for n in sorted(files)).encode())
        self.assertEqual(self.compare(raw.replace(b"\n", b"\r\n"), "match"), [])
        expect(self.page.locator("#inventoryTally")).to_have_text("4 / 4")
        self.page.locator("#langToggle").click()
        expect(self.page.locator("#inventoryStatus")).to_have_text("Report and attachments match the inventory")
        (folder / a).write_bytes(b"B\r\n")
        (folder / b).unlink()
        self.page.locator("#reportFolder").set_input_files(folder)
        expect(self.page.locator("#saveInventory")).to_be_disabled()
        self.assertEqual(self.compare(raw, "different"), [[a, "changed"], [b, "missing"]])
        expect(self.page.locator("#inventoryTally")).to_have_text("2 / 4")
        expect(self.page.locator("#inventoryDiff .digest")).to_have_text(hashlib.sha256(files[a]).hexdigest())
        self.page.set_viewport_size(dict(width=320, height=568))
        self.assertTrue(self.page.locator("#reportCheck").evaluate("box => box.scrollWidth <= box.clientWidth + 1"))
        self.assertEqual(requests, [])
        self.assertEqual(self.guard.call_count, 0)

    def test_inventory_detects_changed_html_link_set_and_rejects_partial_export(self):
        name = "model_experiment.csv"
        folder = self.sample_folder([name], {"model_assignments.csv": b"table", name: b"peaks"})
        raw = self.inventory(folder)
        (folder / "诊断报告.html").write_text(self.html + '<a href="dp5_single.json">more</a>', encoding="utf8")
        (folder / "dp5_single.json").write_bytes(b"{}")
        self.page.locator("#reportFolder").set_input_files(folder)
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "ready")
        self.assertCountEqual(self.compare(raw, "different"),
                              [["诊断报告.html", "changed"], [name, "unlinked"], ["dp5_single.json", "extra"]])
        (folder / "诊断报告.html").write_text('<a href="private.csv">file</a>', encoding="utf8")
        self.page.locator("#reportFolder").set_input_files(folder)
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "partial")
        expect(self.page.locator("#saveInventory")).to_be_disabled()
        self.assertIn([None, "skipped"], self.compare(raw, "different"))
        self.assertNotIn("private.csv", self.page.locator("#reportCheck").text_content())

    def test_inventory_invalid_input_clears_a_previous_match(self):
        folder = self.sample_folder([], {"model_assignments.csv": b"table"})
        raw = self.inventory(folder)
        self.compare(raw, "match")
        candidate = b"0" * 64 + b"  module_exports/conformers/A/populations.csv\n"
        for invalid in (b"", b"x" * (2 * 1024 * 1024 + 1), b"\xff" + raw, raw + raw,
                        raw.splitlines()[0], raw[1:], raw.replace(b"model_", b"../model_"),
                        raw + candidate + candidate.replace(b"/A/", b"/a/"),
                        raw + candidate.replace(b"/A/", b"/CON/")):
            self.assertEqual(self.compare(invalid, "error"), [])
            expect(self.page.locator("#inventoryTally")).to_be_empty()
        self.compare(raw, "match")

    def test_inventory_stale_read_cannot_replace_a_newer_comparison_or_preview(self):
        folder = self.sample_folder([], {"model_assignments.csv": b"table"})
        raw = self.inventory(folder)
        self.page.evaluate("""() => {
            const read = File.prototype.arrayBuffer;
            File.prototype.arrayBuffer = function() {
                if(this.name!=='slow.sha256')return read.call(this);
                return new Promise(resolve=>window.finish = () => resolve(new ArrayBuffer(1)));
            };
        }""")
        for change in ("retry", "preview"):
            self.page.locator("#sourceInventory").set_input_files(
                dict(name="slow.sha256", mimeType="text/plain", buffer=b"slow"))
            expect(self.page.locator("#inventoryStatus")).to_have_attribute("data-state", "checking")
            if change == "retry":
                self.compare(raw, "match")
            else:
                self.page.locator("#reportFile").set_input_files(
                    dict(name="new.html", mimeType="text/html", buffer=b"<p>New</p>"))
                expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "page")
            self.page.evaluate("finish()")
            expect(self.page.locator("#inventoryStatus")).to_have_attribute(
                "data-state", "match" if change == "retry" else "")
        expect(self.page.locator("#reportInventory")).to_be_visible()
        expect(self.page.locator("#saveInventory")).to_be_hidden()

    def test_folder_incomplete_links_and_retry_do_not_read_unrelated_files(self):
        links = ["model_experiment.csv", "dp5_single.json", "weighted_shielding.csv",
                 "model_shift_results.csv", "../model_experiment.csv"]
        folder = self.sample_folder(links, {"model_assignments.csv": b"table", "DP5_single.json": b"{}",
            "model_shift_results.csv": b"", "weighted_shielding.csv": b"private"})
        self.page.evaluate("""() => {
            const read = Blob.prototype.arrayBuffer;
            window.readFiles = [];
            File.prototype.arrayBuffer = function(){readFiles.push(this.name); return read.call(this)};
        }""")
        picker = self.page.locator("#reportFolder")
        picker.set_input_files(folder)
        box = self.page.locator("#reportCheck")
        expect(box).to_have_attribute("data-state", "partial")
        states = box.locator("li").evaluate_all("rows => rows.map(r => r.dataset.state)")
        self.assertEqual(states, ["ok", "missing", "conflict", "skipped", "unavailable", "skipped"])
        self.assertEqual(self.page.evaluate("readFiles"), ["诊断报告.html", "model_assignments.csv"])
        self.assertNotIn("weighted_shielding", box.text_content())
        (folder / "诊断报告.html").write_text(self.html, encoding="utf8")
        picker.set_input_files(folder)
        expect(box).to_have_attribute("data-state", "ready")
        expect(box.locator("li")).to_have_count(1)
        (folder / "诊断报告.html").unlink()
        picker.set_input_files(folder)
        expect(box).to_have_attribute("data-state", "error")
        expect(box.locator("li")).to_have_count(0)
        expect(box.locator("#reportFolderPreview")).to_be_hidden()

    def test_folder_aliases_are_not_resolved_by_directory_order(self):
        # A Windows test tree may not be able to represent these Linux names.
        paths = ["model_experiment.csv", "MODEL_EXPERIMENT.CSV", "report_plots/nmr-1.svg",
                 "report_plots.", "module_exports/conformers/A/populations.csv",
                 "module_exports/conformers/a/top_conformers.xyz",
                 "module_exports/conformers/CON/populations.csv"]
        for order in (paths, paths[::-1]):
            states = self.page.evaluate("""([names, order]) => {
                const index=reportFolderIndex(order.map(name=>({webkitRelativePath:'Sample/'+name,size:3})));
                return names.map(name=>index.find(name).state);
            }""", [paths, order])
            self.assertEqual(states, ["conflict"] * len(paths))

    def test_folder_new_selection_supersedes_inflight_check(self):
        folder = self.sample_folder([], {"model_assignments.csv": b"first"})
        self.page.evaluate("""() => {
            const read = Blob.prototype.arrayBuffer;
            File.prototype.arrayBuffer = function(){
                if(this.name.endsWith('.html'))return read.call(this);
                return new Promise(resolve => {
                    window.finishRead = () => resolve(new ArrayBuffer(1));
                    document.body.dataset.readPending = 'yes';
                });
            };
        }""")
        self.page.locator("#reportFolder").set_input_files(folder)
        expect(self.page.locator("body")).to_have_attribute("data-read-pending", "yes")
        self.assertTrue(self.page.evaluate("typeof window.finishRead === 'function'"))
        self.page.locator("#reportFile").set_input_files(
            dict(name="new.html", mimeType="text/html", buffer=b"<h1>New report</h1>"))
        self.page.locator("#reportFolderPreview").click()
        expect(self.page.frame_locator("#reportFrame").locator("h1")).to_have_text("New report")
        self.page.evaluate("finishRead()")
        self.page.evaluate("() => crypto.subtle.digest('SHA-256',new ArrayBuffer(1))")
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "page")
        expect(self.page.locator("#reportCheckList li")).to_have_count(0)
        expect(self.page.frame_locator("#reportFrame").locator("h1")).to_have_text("New report")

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
