"""B46. Move a published sample, without transferring the project or authority."""

import hashlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from playwright.sync_api import expect, sync_playwright

from desktop_host import save_export
import report_store
import studio_reports as reports
from test_studio_control import request, start
import test_studio_delivery as delivery


def digest(body):
    return hashlib.sha256(body).hexdigest()


class PackageLimits(unittest.TestCase):
    def test_failed_desktop_copy_leaves_no_partial_download(self):
        def interrupted(src, dst):
            dst.write(src.read(1))
            raise OSError("out of space")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            source = path / "download"
            source.write_bytes(b"contents")
            item = SimpleNamespace(path=lambda: source, suggested_filename="report.zip")
            with patch("desktop_host.shutil.copyfileobj", interrupted), self.assertRaises(OSError):
                save_export(item, path / "exports")
            self.assertEqual(list((path / "exports").iterdir()), [])
            self.assertEqual(source.read_bytes(), b"contents")
            item.suggested_filename = "report.sha256"
            self.assertEqual(save_export(item, path / "exports").suffix, ".sha256")

    def test_limits_include_inventory_names_and_archive_overhead(self):
        item = SimpleNamespace(size=20, sha256="f" * 64)
        files = {"诊断报告.html": item}
        text, size = reports._package_layout("report-a", files)
        self.assertEqual(text, ("f" * 64 + "  诊断报告.html\n").encode())
        for name, n in (("MAX_REPORT", size), ("MAX_INVENTORY", len(text))):
            with patch.object(reports, name, n):
                self.assertIsNotNone(reports._package_layout("report-a", files))
            with patch.object(reports, name, n - 1):
                self.assertIsNone(reports._package_layout("report-a", files))

    def test_conflicting_directory_reserved_device_or_long_path_prevents_packaging(self):
        portable = reports._portable_names
        self.assertTrue(portable("report-Con", ["A/table.csv", "A/test.json"]))
        for paths in (["A/table.csv", "a/test.json"], ["NuL/table.csv"], ["COM7.xyz"],
                      ["x" * 232], ["A.csv", "A.csv/test.json"]):
            self.assertFalse(portable("report-a", paths), paths)


class SamplePackage(delivery.DeliveryFixture):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def publish_local(self):
        self.admit()
        self.complete()
        self.call(self.path)
        info = self.call(self.path + "/publish",
                         dict(confirm=True, prediction=True, expected_version=None))["delivery"]
        self.manifest = report_store.latest(self.project)
        self.release = self.project / "results" / info["local"]
        self.sample, = info["samples"]
        self.open_request = dict(confirm=True, sample=self.sample, expected_version=info["local"])
        self.identifier = self.call(self.path + "/open", self.open_request)["report_id"]
        self.preview = self.call("reports/" + self.identifier)
        self.package = self.preview["package"]
        self.key = self.package["key"]
        self.url = "/api/reports/" + self.identifier + "/files/" + self.key

    def get(self, *, url=None, token=None):
        headers = [("Host", self.server.url[7:]), ("Authorization", "Bearer " + (token or self.token))]
        return request(self.server, "GET", url or self.url, headers)

    def check_zip(self, raw):
        self.assertEqual(len(raw), self.package["size"])
        folder = self.package["name"].removesuffix(".zip")
        self.assertEqual(folder, f"report-{self.sample}-{self.manifest['version']}")
        expected = {"诊断报告.html": self.manifest["samples"][0]["report"]}
        expected.update({p.split("/", 1)[1]: p for p in self.manifest["attachments"].values()
                         if p.startswith(self.sample + "/")})
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertIsNone(z.testzip())
            self.assertCountEqual(z.namelist(), [folder + "/" + name for name in [*expected, "report.sha256"]])
            self.assertIn("module_exports/conformers/A/populations.csv", expected)
            self.assertIn("module_exports/conformers/B/populations.csv", expected)
            lines = []
            for name, original in sorted(expected.items()):
                content = z.read(folder + "/" + name)
                self.assertEqual(content, (self.release / original).read_bytes())
                self.assertEqual(digest(content), self.manifest["files"][original]["sha256"])
                lines.append(digest(content) + "  " + name + "\n")
            self.assertEqual(z.read(folder + "/report.sha256"), "".join(lines).encode())
        for private in (self.token, self.key, self.identifier, str(self.root), "local-freeze.json"):
            self.assertNotIn(private.encode(), raw)

    def test_pin_stays_with_one_registration_and_missing_file_never_returns_partial_zip(self):
        self.publish_local()
        self.assertNotIn(self.key, self.preview["files"])
        self.assertNotIn(self.key, self.preview["html"])
        self.assertEqual(self.get(token=self.control.issue("bob"))[0], 404)
        second = self.call(self.path + "/open", self.open_request)["report_id"]
        self.assertEqual(self.get(url=self.url.replace(self.identifier, second))[0], 404)
        code, raw = self.get()
        self.assertEqual(code, 200)
        self.check_zip(raw)
        # An open viewer stays pinned, even when the latest pointer disappears.
        (self.release.parent / "latest.json").rename(self.release.parent / "old.json")
        self.assertEqual(self.get(), (200, raw))
        target = self.release / self.sample / "module_exports/conformers/B/populations.csv"
        target.write_bytes(b"x" * target.stat().st_size)
        code, body = self.get()
        self.assertEqual(code, 404)
        self.assertFalse(zipfile.is_zipfile(io.BytesIO(body)))
        self.assertEqual(self.before, self.counts())

    def test_loss_of_session_during_package_read_refuses_delivery(self):
        self.publish_local()
        original = reports.RegisteredReport.download

        def expire(report, key):
            archive = original(report, key)
            self.control.revoke(self.token)
            return archive

        with patch.object(reports.RegisteredReport, "download", expire):
            code, body = self.get()
        self.assertEqual(code, 403)
        self.assertFalse(zipfile.is_zipfile(io.BytesIO(body)))

    def test_viewer_confirm_download_reopen_in_offline_workbench(self):
        self.publish_local()
        workbench = start(self)
        ctx = self.browser.new_context(accept_downloads=True, service_workers="block")
        self.addCleanup(ctx.close)
        allowed = (self.server.url + "/", workbench.url + "/")
        ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(allowed) else r.abort())
        page = ctx.new_page()
        page.set_default_timeout(10000)
        page.set_viewport_size(dict(width=360, height=740))
        sent, downloads = [], []
        page.on("request", lambda r: sent.append(r.url) if r.url.endswith(self.url) else None)
        page.on("download", downloads.append)
        page.goto(self.server.url + "/viewer")
        launch = "([id, token, english]) => window.openReport(id, token, english)"
        page.evaluate(launch, [self.identifier, self.token, False])
        button = page.locator("#reportPackage")
        expect(button).to_be_enabled()
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        prompt = page.locator("#packagePrompt")
        accept = page.locator("#packageAccept")
        button.click()
        expect(page.locator("#packageCancel")).to_be_focused()
        page.keyboard.press("Escape")
        expect(prompt).to_be_hidden()
        button.click()
        page.locator("#packageCancel").click()
        expect(prompt).to_be_hidden()
        button.click()
        expect(accept).to_have_text("确认下载")
        self.assertEqual((sent, downloads), ([], []))
        page.evaluate(launch, [self.identifier, self.token, True])
        expect(prompt).to_be_hidden()
        expect(button).to_have_text("Download sample ZIP")
        button.click()
        expect(prompt).to_contain_text(self.manifest["version"])
        expect(accept).to_have_text("Download ZIP")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        with page.expect_download() as event:
            accept.click()
        item = event.value
        self.assertEqual(item.suggested_filename, self.package["name"])
        self.assertEqual(len(sent), 1)
        saved = save_export(item, self.root / "downloads")
        raw = saved.read_bytes()
        self.check_zip(raw)
        expect(page.locator("#status")).to_contain_text(digest(raw))
        page.evaluate(launch, [self.identifier, self.control.issue("bob"), False])
        expect(button).to_be_hidden()
        expect(page.locator("#status")).to_contain_text("无法打开报告")
        # Only extract the fixture after verifying every member name and byte.
        with zipfile.ZipFile(saved) as z:
            z.extractall(self.root / "copy")
        folder, = (self.root / "copy").iterdir()
        page.goto(workbench.url)
        page.locator("#tab2").click()
        page.locator("#reportZip").set_input_files(saved)
        expect(page.locator("#reportZipDigest")).to_have_text(digest(raw))
        expect(page.locator("#bundledInventoryStatus")).to_have_attribute("data-state", "match")
        page.locator("#reportZipExpected").fill(digest(raw))
        expect(page.locator("#reportZipStatus")).to_have_attribute("data-state", "match")
        expect(page.locator("#reportFolderPreview")).to_be_hidden()
        page.locator("#reportFolder").set_input_files(folder)
        expect(page.locator("#reportZipReview")).to_be_hidden()
        expect(page.locator("#reportZipExpected")).to_have_value("")
        expect(page.locator("#bundledInventoryStatus")).to_have_attribute("data-state", "match")
        self.assertTrue(page.locator("#reportFrame").is_hidden())
        self.assertEqual(len(downloads), 1)
        self.assertEqual(self.before, self.counts())
