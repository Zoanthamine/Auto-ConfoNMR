"""Real browser round trips against a disposable, loopback-only Studio."""
import csv
import io
import json
import os
from pathlib import Path
import unittest

import portable_archive
import web_studio as studio
from studio_cases import case_zip
from test_portable_project import StudioProjectCase, portable_payload

try:
    from playwright.sync_api import expect, sync_playwright
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise
    sync_playwright = None


TABLES = ("experiment.csv", "assignments.csv")


def tables(files):
    return {name: list(csv.DictReader(io.StringIO(files[name]))) for name in TABLES if name in files}


@unittest.skipIf(sync_playwright is None, "install Playwright to run the Studio browser suite")
class StudioBrowserTests(StudioProjectCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        server, thread, url = studio.start_server()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        context = self.browser.new_context(accept_downloads=True)
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/")
                      else route.abort())
        self.evidence = None
        if os.environ.get("STUDIO_TEST_EVIDENCE"):
            self.evidence = Path(os.environ["STUDIO_TEST_EVIDENCE"]) / self._testMethodName
            self.evidence.mkdir(parents=True, exist_ok=True)
            context.tracing.start(screenshots=True, snapshots=True)
            self.addCleanup(context.tracing.stop, path=self.evidence / "trace.zip")
        self.page = context.new_page()
        self.page.set_default_timeout(10000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(url)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def upload(self, data):
        field = self.page.locator("#importExportFile")
        with self.page.expect_response("**/api/import-export") as response:
            field.set_input_files(dict(name="example.zip", mimeType="application/zip", buffer=data))
        self.assertTrue(response.value.json()["ok"])
        expect(field).to_have_value("")
        expect(self.page.locator("#variants .card")).to_have_count(2)

    def download(self, selector):
        with self.page.expect_download() as event:
            self.page.locator(selector).click()
        return event.value.path().read_bytes()

    def csv_tables(self):
        return tables({name: self.download(f'button[onclick*="downloadCurrentCsv(\'{name[:-4]}\')"]')
                       .decode("utf-8-sig") for name in TABLES})

    def project_tables(self, mode):
        folder = self.project if mode == "prepare" else self.export
        self.page.locator("#mode").select_option(mode)
        self.page.locator("#dir").fill(str(folder))
        with self.page.expect_response("**/api/prepare") as response:
            self.page.locator("#prepareBtn").click()
        result = response.value.json()
        self.assertTrue(result.get("ok"), result.get("error"))
        return tables({name: (folder / name).read_text(encoding="utf-8-sig")
                       for name in TABLES if (folder / name).exists()})

    def test_round_trip(self):
        sample = os.environ.get("STUDIO_TEST_BUNDLE")
        data = Path(sample).read_bytes() if sample else studio.api_export_zip(portable_payload())["bytes"]
        expected = tables(portable_archive.read_zip(data))
        self.assertEqual([len(expected[name]) for name in TABLES], [7, 14])
        self.assertEqual([(r["candidate"], r["atoms"]) for r in expected["assignments.csv"]
                          if r["signal"] == "H2"], [("A", "9;10"), ("B", "9;10")])
        self.upload(data)
        outputs = {"csv": self.csv_tables(), "directory": self.project_tables("export")}
        bundle = self.download("#exportZipBtn")
        outputs["zip"] = tables(portable_archive.read_zip(bundle))
        outputs["project"] = self.project_tables("prepare")
        self.upload(bundle)
        outputs["second_import"] = self.csv_tables()
        if self.evidence:
            report = dict(browser=self.browser.version, original=expected, **outputs)
            (self.evidence / "results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        for route, result in outputs.items():
            with self.subTest(route=route):
                self.assertEqual(result, expected)

    def test_group_order_and_candidate_numbering(self):
        for case in ("reverse", "renumbered"):
            with self.subTest(case=case):
                data = case_zip(case)
                self.upload(data)
                expect(self.page.locator("#alignCandidateSvg svg")).to_have_count(1)
                expected = tables(portable_archive.read_zip(data))
                self.assertEqual(self.csv_tables(), expected)
                self.assertEqual(tables(portable_archive.read_zip(self.download("#exportZipBtn"))), expected)

    def test_split_locks_precision_and_edits(self):
        data = case_zip("split")
        self.upload(data)
        expected = tables(portable_archive.read_zip(data))
        with self.subTest(route="csv"):
            self.assertEqual(self.csv_tables(), expected)
        with self.subTest(route="project"):
            self.assertEqual(self.project_tables("prepare"), expected)
        self.page.locator('[data-site="H2a"] input[type="number"]').fill("1.4560")
        self.page.locator('#assignmentTables [data-site="H2a"] input[type="text"]').first.fill("edited")
        for row in expected["experiment.csv"]:
            if row["signal"] == "Ha":
                row.update(signal="edited", ppm="1.4560")
        for row in expected["assignments.csv"]:
            if row["signal"] == "Ha":
                row.update(signal="edited")
        edited = self.download("#exportZipBtn")
        self.assertEqual(tables(portable_archive.read_zip(edited)), expected)
        self.upload(edited)
        self.assertEqual(self.csv_tables(), expected)
        pair = self.page.locator('[data-site="H2a"] input[type="checkbox"]')
        pair.check()
        for row in expected["assignments.csv"]:
            if row["signal"] in ("edited", "Hb"):
                row["ch2_lock"] = "true"
        self.assertEqual(self.csv_tables(), expected)
