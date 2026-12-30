"""T36. Click every declared link in a real, privately registered A/B publication."""
from contextlib import redirect_stdout
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote

import report_publication
import report_store
from test_gaussian_disabled import make_project
from test_studio_control import start

try:
    from playwright.sync_api import expect, sync_playwright
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise
    sync_playwright = None


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag == "a" and href and not href.startswith("#"):
            self.names.append(unquote(href))


@unittest.skipIf(sync_playwright is None, "install Playwright for report downloads")
class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)
        cls.records = []

    @classmethod
    def tearDownClass(cls):
        if cls.records:
            print("T36_DOWNLOADS " + json.dumps(cls.records, separators=(",", ":")))

    def open_page(self, url, path="/"):
        context = self.browser.new_context(accept_downloads=True)
        self.addCleanup(context.close)
        self.urls = []

        def local_only(route):
            self.urls.append(route.request.url)
            if route.request.url.startswith(url + "/"):
                route.continue_()
            else:
                route.abort()

        context.route("**/*", local_only)
        page = context.new_page()
        page.set_default_timeout(10000)
        self.assertEqual(page.goto(url + path).status, 200)
        return page

    def test_every_published_link_matches_the_committed_bytes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with redirect_stdout(io.StringIO()), patch("nmrflow.command", side_effect=AssertionError("live tool")):
            project, cfg, *_ = make_project(root, full=True)
            report_publication.publish_pbs(project, cfg)
        manifest = report_store.latest(project)
        sample, = manifest["samples"]
        folder = sample["folder"]
        release = project / "results" / manifest["version"]
        links = Links()
        links.feed((release / sample["report"]).read_text(encoding="utf8"))
        links.close()
        public = {name.removeprefix(folder + "/") for name in manifest["attachments"].values()}
        self.assertEqual(set(links.names), public)
        required = {"module_exports/spectra/spectrum_peaks.csv", "comparison_evidence.json",
                    "reproducibility_manifest.json", "module_exports/conformers/summary.json"}
        for candidate in ("A", "B"):
            for name in ("populations.csv", "top_conformers.xyz"):
                required.add(f"module_exports/conformers/{candidate}/{name}")
        self.assertFalse(required - public, required - public)
        self.assertTrue(any(name.endswith(".svg") for name in public))
        self.assertFalse(any("weighted_shielding" in name for name in public))
        sample_dir = release / folder
        private = json.loads((sample_dir / "module_exports/coupling/comparison_status.json").read_bytes())
        fingerprint = json.loads((sample_dir / "reproducibility_manifest.json").read_bytes())
        self.assertTrue(private["provenance"] and all("path" in row for row in private["provenance"]))
        public_fields = ("candidate", "conformer", "stage", "sha256")
        expected = [{k: row[k] for k in public_fields} for row in private["provenance"]]
        self.assertTrue(fingerprint["coupling_provenance"] == expected, "Private coupling log field")

        server = start(self, local_control=True)
        token = server.control.issue("owner")
        rid = server.control.register_report("owner", project, folder)
        page = self.open_page(server.url, "/viewer")
        with page.expect_response(server.url + "/api/reports/" + rid) as response:
            page.evaluate("([id, token]) => window.openReport(id, token)", [rid, token])
        self.assertEqual(response.value.status, 200)
        preview = response.value.json()
        self.assertFalse(root.name in preview["html"] or token in response.value.text())
        frame = page.frame_locator("#preview")
        anchors = frame.locator("a[data-file-key]")
        expect(anchors).to_have_count(len(links.names))
        self.assertEqual(frame.locator("body").evaluate("() => self.origin"), "null")
        frame.locator("details").evaluate_all("items => items.forEach(item => item.open = true)")
        keys = {}
        for index, name in enumerate(links.names):
            with self.subTest(name=name):
                anchor = anchors.nth(index)
                key = anchor.get_attribute("data-file-key")
                self.assertEqual(keys.setdefault(name, key), key)
                metadata = manifest["files"][folder + "/" + name]
                media = {".csv": "text/csv", ".xyz": "chemical/x-xyz", ".svg": "image/svg+xml",
                         ".json": "application/json"}[Path(name).suffix]
                self.assertEqual(preview["files"][key], dict(metadata, name=Path(name).name, type=media))
                url = f"{server.url}/api/reports/{rid}/files/{key}"
                with page.expect_download() as download, page.expect_response(url) as event:
                    anchor.click()
                reply = event.value
                self.assertEqual(reply.status, 200)
                self.assertEqual(reply.headers["content-type"], media)
                self.assertEqual(reply.headers["content-disposition"], f'attachment; filename="{Path(name).name}"')
                self.assertEqual(reply.headers["cache-control"], "no-store")
                self.assertEqual(reply.headers["x-content-type-options"], "nosniff")
                self.assertEqual(int(reply.headers["content-length"]), metadata["size"])
                self.assertEqual(download.value.suggested_filename, Path(name).name)
                body = download.value.path().read_bytes()
                self.assertFalse(root.name.encode() in body, name)
                self.assertEqual(len(body), metadata["size"])
                self.assertEqual(hashlib.sha256(body).hexdigest(), metadata["sha256"])
                self.records.append(dict(name=name, status=reply.status, type=media, **metadata))
        self.assertEqual(len(keys), len(set(keys.values())))
        self.assertEqual(set(keys.values()), set(preview["files"]))
        self.assertFalse(any(token in url for url in self.urls))
        self.assertFalse(token in page.content() or token in json.dumps(page.context.storage_state()))
        self.assertEqual(report_store.latest(project), manifest)

    def test_dropped_html_explains_missing_attachments_but_keeps_local_controls(self):
        page = self.open_page(start(self).url)
        page.locator("#tab2").click()
        page.locator("#reportDropzone").evaluate("""zone => {
            const dataTransfer = new DataTransfer();
            const html = '<a href="model_assignments.csv">CSV</a><a href="#ok">Jump</a>' +
                '<button id="ok" onclick="this.textContent=42">Test</button>';
            dataTransfer.items.add(new File([html], 'report.html', {type:'text/html'}));
            zone.dispatchEvent(new DragEvent('drop', {dataTransfer, bubbles:true, cancelable:true}));
        }""")
        expect(page.locator("#reportFrame")).to_be_hidden()
        page.locator("#reportFolderPreview").click()
        frame = page.frame_locator("#reportFrame")
        frame.locator("#ok").click()
        expect(frame.locator("#ok")).to_have_text("42")
        expect(page.locator("#reportNotice")).to_contain_text("附件不可用")
        expect(frame.locator('a[href="#ok"]')).to_have_count(1)
        expect(frame.locator('a[href="model_assignments.csv"]')).to_have_count(0)
        self.assertFalse(any("/api/reports/" in url for url in self.urls))
