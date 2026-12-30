"""B41. Workbench replacements, draft edits and delayed responses on loopback."""

import json
import unittest

import desktop_host
from portable_archive import read_zip
from studio_cases import case_zip
from test_studio_control import start


class WorkbenchSelection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ModuleNotFoundError as exc:
            if exc.name != "playwright":
                raise
            raise unittest.SkipTest("install Playwright for the workbench selection tests")
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        server = start(self)
        context = self.browser.new_context(service_workers="block")
        self.addCleanup(context.close)
        errors = []
        self.addCleanup(self.assertFalse, errors)
        context.route("**/*", lambda route: desktop_host.route_desktop(route, server, errors.append))
        page = self.page = context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.requests, self.downloads = [], []
        page.on("request", lambda request: self.requests.append(request.url.removeprefix(server.url)))
        page.on("download", self.downloads.append)
        page.goto(server.url)
        # Wait for a particular action to settle even when its result is discarded.
        page.evaluate("""() => {
            window.actions = [];
            window.gates = {};
            const fetch = window.fetch;
            window.fetch = async (path, options) => {
                const gate = gates[path];
                if (!gate) return fetch(path, options);
                delete gates[path];
                gate.started();
                const response = await gate.result;
                if (response) return Response.json(response);
                return fetch(path, options);
            };
            for (const key of ['importStudioBundle', 'exportPortableZip', 'prepare', 'backfillNmr',
                               'inspect', 'addReferenceCandidate', 'enumerate']) {
                const run = window[key];
                window[key] = (...args) => { const action = run(...args); actions.push(action); return action };
            }
        }""")

    def select(self, case, practice=False, name="sample.zip"):
        self.page.set_input_files("#practiceZip" if practice else "#importExportFile",
                                  dict(name=name, mimeType="application/zip", buffer=case_zip(case)))

    def settle(self, index=-1):
        self.page.evaluate("index => actions.at(index)", index)

    def hold(self, path, action):
        gate = self.page.evaluate_handle("""path => {
            const gate = gates['/api/' + path] = {};
            gate.started = () => document.body.dataset.paused = path;
            gate.result = new Promise(resolve => gate.finish = resolve);
            return gate;
        }""", path)
        action()
        self.page.locator(f'body[data-paused="{path}"]').wait_for()
        return lambda response=None: gate.evaluate("(gate, response) => gate.finish(response)", response)

    def exported(self):
        with self.page.expect_download() as download:
            self.page.click("#exportZipBtn")
        return read_zip(download.value.path().read_bytes(), strict_transfer=True)

    def test_invalid_practice_selection_supersedes_pending_normal_zip(self):
        self.select("merged", practice=True)
        self.settle()
        old = self.hold("import-export", lambda: self.select("split"))
        self.select("zero", practice=True, name="invalid.json")
        old()
        self.settle(1)
        self.assertIn("7", self.page.inner_text("#practiceNotice"))
        self.assertFalse(self.page.is_visible("#originalBundle"))
        self.assertNotIn("experiment.csv", self.exported())

    def test_late_inspection_cannot_replace_settings_or_an_existing_experiment(self):
        self.select("merged")
        self.settle()
        old = self.hold("inspect", lambda: self.select("zero", practice=True))
        self.assertFalse(self.page.is_visible("#originalBundle"))
        self.page.click("details:has(#cap) summary")
        self.page.fill("#cap", "18")
        old()
        self.settle()
        files = self.exported()
        self.assertEqual(json.loads(files["studio_export.json"])["cap"], 18)
        self.assertEqual(len(files["experiment.csv"].splitlines()), 8)
        self.assertEqual(len(files["assignments.csv"].splitlines()), 15)

    def test_superseded_filename_reverts_to_the_open_zip(self):
        self.select("merged", name="first.zip")
        self.settle()
        old = self.hold("inspect", lambda: self.select("zero", name="second.zip"))
        self.page.click('[data-target="portable"]')
        old()
        self.settle()
        label = ".file-pick-wrap:has(#importExportFile) .file-pick-name"
        self.assertEqual(self.page.text_content(label), "first.zip")
        with self.page.expect_download() as download:
            self.page.click("#originalBundle")
        self.assertEqual(download.value.suggested_filename, "first.zip")

    def test_replacing_project_clears_previous_structure_and_csv_labels(self):
        from playwright.sync_api import expect

        page = self.page
        for practice in (True, False):
            page.set_input_files("#molfile", dict(name="old.smi", mimeType="text/plain", buffer=b"CCCCO"))
            expect(page.locator("#smiles")).to_have_value("CCCCO")
            self.settle()
            page.locator("#subtabImport").click()
            page.set_input_files("#nmrCsv", dict(name="old.csv", mimeType="text/csv",
                                                buffer=b"signal,nucleus,ppm\nOLD,C,112.4\n"))
            expect(page.locator("#nmrout")).to_contain_text("OLD")
            labels = page.locator(":is(#molfile,#nmrCsv) ~ .file-pick-name")
            self.assertEqual(labels.all_text_contents(), ["old.smi", "old.csv"])
            self.select("merged", practice=practice)
            self.settle()
            self.assertEqual(labels.all_text_contents(), ["未选择任何文件"] * 2)
            self.assertEqual(page.evaluate("[el('molfile'),el('nmrCsv')].map(f=>f.files.length)"), [0, 0])
            self.assertEqual("experiment.csv" in self.exported(), not practice)

    def test_late_import_failure_cannot_reset_another_selection(self):
        old = self.hold("import-export", lambda: self.select("merged", practice=True))
        current = self.hold("inspect", lambda: self.select("split"))
        old({"ok": False, "error": "OLD_FAILURE"})
        self.settle(0)
        self.assertTrue(self.page.is_disabled("#exportZipBtn"))
        self.assertNotIn("OLD_FAILURE", self.page.inner_text("#toastRegion"))
        current()
        self.settle()
        self.assertEqual(len(self.exported()["assignments.csv"].splitlines()), 17)

    def draft(self):
        self.select("zero")
        self.settle()
        self.page.select_option("#assignmentMode", "unassigned")
        self.page.click("#subtabImport")
        self.page.fill("#nmr", "13C NMR (150 MHz, CDCl3) δ 142.1, 125.6")

    def test_candidate_change_during_parse_never_posts_mixed_zip(self):
        self.draft()
        old = self.hold("parse-nmr", lambda: self.page.click("#exportZipBtn"))
        self.page.locator("#variants input").last.uncheck()
        old()
        self.settle()
        self.assertNotIn("/api/export-zip", self.requests)
        self.assertFalse(self.downloads)
        self.assertIn("输入已变更", self.page.inner_text("#prepareout"))
        files = self.exported()
        self.assertNotIn("inputs/B.sdf", files)
        self.assertEqual(len(files["experiment.csv"].splitlines()), 3)

    def test_pending_structure_reference_and_enumeration_disable_export(self):
        self.select("zero")
        self.settle()
        self.page.fill("#smiles", "C[C@H](O)CC")
        for path, action in (("inspect", "inspect"), ("custom-candidate", "addReferenceCandidate"),
                             ("enumerate", "enumerate")):
            if action == "enumerate":
                self.page.locator("#centers input").first.check()
            release = self.hold(path, lambda: self.page.click(f'button[onclick="{action}()"]'))
            self.assertTrue(self.page.is_disabled("#exportZipBtn"))
            self.assertTrue(self.page.is_disabled("#prepareBtn"))
            release()
            self.settle()
            self.assertTrue(self.page.is_enabled("#exportZipBtn"))
        self.assertNotIn("/api/export-zip", self.requests)

    def test_superseded_backfill_error_cannot_replace_practice_preview(self):
        self.draft()
        old = self.hold("parse-nmr", lambda: self.page.click('button[onclick="backfillNmr(false)"]'))
        self.select("merged", practice=True)
        self.settle()
        old({"ok": False, "error": "OLD_FAILURE"})
        self.settle(1)
        self.assertEqual(self.page.text_content("#assignmentFeedback"), "")
        self.assertNotIn("experiment.csv", self.exported())

    def test_changed_target_discards_pending_download_but_keeps_directory_receipt(self):
        self.select("zero")
        self.settle()
        old = self.hold("export-zip", lambda: self.page.click("#exportZipBtn"))
        self.page.click('[data-target="portable"]')
        old()
        self.settle()
        self.assertFalse(self.downloads)
        self.assertIn("输入已变更", self.page.inner_text("#prepareout"))
        # Intercept the directory request. No files are created on the host.
        write = self.hold("prepare", lambda: self.page.click("#prepareBtn"))
        self.page.click('[data-target="model"]')
        write({"ok": True, "directory": "ORIGINAL_DIR", "command": ""})
        self.settle()
        receipt = self.page.inner_text("#prepareout")
        self.assertIn("更改前", receipt)
        self.assertIn("ORIGINAL_DIR", receipt)
        self.assertNotIn("/api/prepare", self.requests)
