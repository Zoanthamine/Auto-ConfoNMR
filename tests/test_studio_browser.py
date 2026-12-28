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
        self.assertEqual([r["ppm"] for r in expected["experiment.csv"] if r["signal"] == "H2"], ["1.4"])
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

    def test_shorter_table_clears_old_rows_and_locks(self):
        self.upload(case_zip("split"))
        self.page.locator('[data-site="H2a"] input[type="checkbox"]').check()
        self.upload(case_zip("split"))
        self.assertEqual(self.csv_tables(), tables(portable_archive.read_zip(case_zip("split"))))
        self.upload(case_zip("merged"))
        four = case_zip("four")
        self.upload(four)
        self.assertEqual(self.csv_tables(), tables(portable_archive.read_zip(four)))
        self.upload(case_zip("pending"))
        expect(self.page.locator("#assignmentMode")).to_have_value("unassigned")
        self.assertEqual(tables(portable_archive.read_zip(self.download("#exportZipBtn"))),
                         tables(portable_archive.read_zip(case_zip("pending"))))
        self.upload(case_zip("zero"))
        self.assertEqual(tables(portable_archive.read_zip(self.download("#exportZipBtn"))), {})
        self.upload(case_zip("merged"))
        self.page.locator("#subtabImport").click()
        csv_data = portable_archive.read_zip(four)["experiment.csv"].encode()
        self.page.locator("#nmrCsv").set_input_files(dict(name="four.csv", mimeType="text/csv", buffer=csv_data))
        expect(self.page.locator("#csvFeedback")).to_contain_text("4")
        self.page.locator('button[onclick="backfillNmr(false)"]').click()
        self.assertEqual(self.csv_tables(), tables(portable_archive.read_zip(four)))

    def expect_blocked(self, detail):
        for button in ('button[onclick*="downloadCurrentCsv"]', "#prepareBtn", "#exportZipBtn"):
            for control in self.page.locator(button).all():
                self.assertTrue(control.is_disabled(), control.get_attribute("onclick"))
        expect(self.page.locator("#assignmentStatus")).to_contain_text(detail)

    def test_unmatched_group_requires_explicit_structure_only(self):
        data = case_zip("unmatched")
        self.upload(data)
        self.expect_blocked("H2")
        self.assertEqual(self.download("#originalBundle"), data)
        self.page.locator("#assignmentMode").select_option("unassigned")
        self.expect_blocked("H2")
        self.page.locator("#assignmentMode").select_option("structure")
        self.assertEqual(tables(portable_archive.read_zip(self.download("#exportZipBtn"))), {})
        self.assertEqual(self.project_tables("prepare"), {})
        self.page.locator("#assignmentMode").select_option("assigned")
        self.expect_blocked("H2")
        self.upload(case_zip("merged"))
        self.assertEqual(len(self.csv_tables()["assignments.csv"]), 14)

    def test_fix_alignment_conflict_and_missing_peak(self):
        self.upload(case_zip("renumbered"))
        mapping = self.page.locator('#alignRows input[data-site="H2"]')
        for invalid in ("", "15;9", "14;14"):
            mapping.fill(invalid)
            self.expect_blocked("B")
        mapping.fill("14;15")
        field = self.page.locator('#assignmentTables [data-site="H2"] input[type="number"]')
        field.fill("")
        self.expect_blocked("H2")
        field.fill("1.500")
        tables_out = self.csv_tables()
        self.assertEqual([r["atoms"] for r in tables_out["assignments.csv"] if r["signal"] == "H2"],
                         ["9;10", "14;15"])
        self.assertEqual(tables_out["experiment.csv"][5]["ppm"], "1.500")

    def test_independent_assignment_order_and_candidate_only_lock(self):
        payload = portable_payload()
        payload["experiment_rows"] = [r for r in payload["experiment_rows"] if r["signal"] != "H2"]
        rows = [r for r in payload["assignment_rows"] if r["signal"] != "H2"]
        # H3 is a CH in A. The corresponding B observation is a locked CH2 hydrogen.
        rows[-1].update(atoms="9", ch2_lock=True)
        payload["assignment_rows"] = rows
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                if reverse:
                    rows.reverse()
                data = studio.api_export_zip(payload)["bytes"]
                self.upload(data)
                expected = tables(portable_archive.read_zip(data))
                self.assertEqual(self.csv_tables(), expected)
                self.assertEqual(tables(portable_archive.read_zip(self.download("#exportZipBtn"))), expected)
        self.page.locator('#alignRows input[data-site="H3"]').fill("11")
        self.expect_blocked("B")

    def test_clearing_pasted_text_keeps_observations_and_annotations(self):
        payload = portable_payload()
        payload["experiment_rows"][5].update(annotation="m, 2H", integration=2)
        data = studio.api_export_zip(payload)["bytes"]
        self.upload(data)
        self.page.locator("#subtabImport").click()
        self.page.locator("#nmr").fill("draft")
        self.page.locator("#nmr").fill("")
        self.page.locator("#subtabGrid").click()
        self.page.locator("#assignmentMode").select_option("unassigned")
        files = portable_archive.read_zip(self.download("#exportZipBtn"))
        self.assertNotIn("assignments.csv", files)
        self.assertEqual(tables(files).get("experiment.csv"), tables(portable_archive.read_zip(data))["experiment.csv"])
        h2 = json.loads(files["studio_export.json"])["experiment"]["rows"][5]
        self.assertEqual((h2["annotation"], h2["integration"]), ("m, 2H", 2))

    def test_cleared_draft_restores_pending_peaks(self):
        data = case_zip("pending")
        self.upload(data)
        self.page.locator("#subtabImport").click()
        self.page.locator("#nmr").fill("draft")
        self.page.locator("#nmr").fill("")
        expected = tables(portable_archive.read_zip(data))
        self.assertEqual(tables(portable_archive.read_zip(self.download("#exportZipBtn"))), expected)
        self.assertEqual(self.project_tables("prepare"), expected)
        expect(self.page.locator("#csvPreview tbody tr")).to_have_count(7)

    def test_failed_import_and_config_only_preserve_edits(self):
        data = case_zip("merged")
        self.upload(data)
        self.page.locator('#assignmentTables [data-site="H2"] input[type="number"]').fill("1.480")
        expected = self.csv_tables()
        field = self.page.locator("#importExportFile")
        self.page.once("dialog", lambda dialog: dialog.accept())
        config = portable_archive.read_zip(case_zip("four"))["studio_export.json"].encode()
        field.set_input_files(dict(name="cfg.json", mimeType="application/json", buffer=config))
        expect(field).to_have_value("")
        self.assertEqual(self.csv_tables(), expected)
        self.page.route("**/api/inspect", lambda route: route.fulfill(json={"ok": False, "error": "fixture"}))
        field.set_input_files(dict(name="different.zip", mimeType="application/zip", buffer=case_zip("four")))
        expect(self.page.locator("#toastRegion .error").last).to_contain_text("fixture")
        self.assertEqual(self.csv_tables(), expected)
        self.assertEqual(self.download("#originalBundle"), data)

    def test_blocking_message_survives_language_switch(self):
        self.upload(case_zip("unmatched"))
        self.page.locator("#langToggle").click()
        self.expect_blocked("H2")
        expect(self.page.locator("#assignmentStatus")).to_contain_text("structure")
        expect(self.page.locator("#originalBundle")).to_have_text("Download original ZIP")
        self.page.locator("#langToggle").click()
        self.expect_blocked("H2")

    def test_repeated_csv_fill_uses_requested_order_and_exact_signal_ids(self):
        self.upload(case_zip("four"))
        field = self.page.locator("#nmrCsv")
        self.page.locator("#subtabImport").click()

        def load(rows):
            field.set_input_files(dict(name="peaks.csv", mimeType="text/csv",
                                       buffer=("signal,nucleus,ppm\n" + rows).encode()))
            expect(field).to_have_value("")

        load("X,C,12\nX,H,1.4\n")
        with self.subTest(case="duplicate"):
            self.assertIn("重复", self.page.locator("#csvFeedback").inner_text())
        load("X,C,12\nx,C,40\n")
        self.page.locator('button[onclick="backfillNmr(false)"]').click()
        ppm = self.page.locator('#assignmentTables [data-site="C1"] input[type="number"]')
        self.assertEqual(ppm.input_value(), "12")
        self.page.locator("#subtabImport").click()
        self.page.locator('button[onclick="backfillNmr(true)"]').click()
        self.assertEqual(ppm.input_value(), "40")
