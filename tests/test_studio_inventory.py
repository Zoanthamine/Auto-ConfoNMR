"""B46. Keep automatic folder checks separate from a trusted sender inventory."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from test_studio_control import start

try:
    from playwright.sync_api import expect, sync_playwright
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise
    sync_playwright = None


PAGE = "诊断报告.html"
TABLE = "model_assignments.csv"
SIDE = "report.sha256"


def inventory(files):
    return "".join(f"{sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files)).encode()


@unittest.skipIf(sync_playwright is None, "install Playwright to check offline folders")
class FolderInventory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        server = start(self)
        context = self.browser.new_context(service_workers="block", accept_downloads=True)
        self.addCleanup(context.close)
        context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(server.url + "/") else r.abort())
        self.page = page = context.new_page()
        page.set_default_timeout(8000)
        page.goto(server.url)
        page.click("#tab2")
        activity = []
        page.on("request", lambda r: activity.append(r.url))
        page.on("pageerror", lambda err: activity.append(str(err)))
        self.addCleanup(self.assertFalse, activity)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "样品 A"
        self.folder.mkdir()
        self.files = {PAGE: b'<script>parent.autoRun=true</script><a href="model_assignments.csv">table</a>',
                      TABLE: b"table\n"}
        self.original = inventory(self.files)
        self.write(dict(self.files, **{SIDE: self.original}))
        self.bundled = page.locator("#bundledInventoryStatus")
        self.manual = page.locator("#inventoryStatus")
        self.save = page.locator("#saveInventory")

    def write(self, files):
        for name, raw in files.items():
            target = self.folder / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(raw)

    def check(self, state):
        self.page.locator("#reportFolder").set_input_files(self.folder)
        expect(self.bundled).to_have_attribute("data-state", state)
        expect(self.page.locator("#reportFrame")).to_be_hidden()
        self.assertTrue(self.page.evaluate("typeof window.autoRun==='undefined'"))

    def compare(self, raw, state):
        self.page.locator("#sourceInventory").set_input_files(
            dict(name=SIDE, mimeType="text/plain", buffer=raw))
        expect(self.manual).to_have_attribute("data-state", state)

    def test_adjacent_and_independent_inventories_do_not_replace_each_other(self):
        self.check("match")
        expect(self.manual).to_be_empty()
        expect(self.page.locator("#bundledInventoryTally")).to_have_text("2 / 2")
        with self.page.expect_download() as result:
            self.save.click()
        self.assertEqual(result.value.path().read_bytes(), self.original)
        other = inventory({**self.files, TABLE: b"other\n"})
        self.compare(other, "different")
        expect(self.bundled).to_have_attribute("data-state", "match")
        self.write({TABLE: b"other\n"})
        self.check("different")
        expect(self.manual).to_be_empty()
        self.compare(other, "match")
        expect(self.save).to_be_disabled()
        expect(self.bundled).to_have_attribute("data-state", "different")
        expect(self.page.locator("#bundledInventoryDiff .digest")).to_have_text(sha256(self.files[TABLE]).hexdigest())
        self.page.click("#langToggle")
        self.page.set_viewport_size({"width": 320, "height": 650})
        expect(self.bundled).to_contain_text("Bundled inventory mismatch")
        expect(self.page.locator("#bundledInventory")).to_contain_text("internal consistency only")
        expect(self.manual).to_have_text("Report and attachments match the inventory")
        self.assertTrue(self.page.locator("#reportCheck").evaluate("box=>box.scrollWidth<=box.clientWidth+1"))

    def test_missing_and_unlinked_files_never_expand_the_read_set(self):
        self.page.evaluate("""() => {
            window.readFiles = [];
            const read = File.prototype.arrayBuffer;
            File.prototype.arrayBuffer = function() {
              readFiles.push(this.webkitRelativePath.split('/').slice(1).join('/'));
              return read.call(this);
            };
        }""")
        (self.folder / TABLE).unlink()
        other = "model_experiment.csv"
        self.write({other: b"unlinked", "sub/" + SIDE: b"ignored", "private.csv": b"ignored",
                    SIDE: inventory({**self.files, other: b"unlinked"})})
        self.check("different")
        self.assertEqual(self.page.evaluate("readFiles"), [PAGE, SIDE])
        issues = self.page.locator("#bundledInventoryDiff li").evaluate_all(
            "rows=>rows.map(r=>[r.dataset.path,r.dataset.state])")
        self.assertCountEqual(issues, [[TABLE, "missing"], [other, "unlinked"]])
        expect(self.save).to_be_disabled()
        (self.folder / SIDE).unlink()
        self.write({TABLE: self.files[TABLE]})
        self.page.locator("#reportFolder").set_input_files(self.folder)
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "ready")
        expect(self.page.locator("#bundledInventory")).to_be_hidden()
        expect(self.save).to_be_enabled()
        self.assertEqual(self.page.evaluate("readFiles"), [PAGE, SIDE, PAGE, TABLE])

    def test_corrupt_or_ambiguous_sidecar_does_not_suppress_manual_checks(self):
        self.check("match")
        for raw in (b"", b"x" * (2 * 1024 * 1024 + 1), b"\xff" + self.original,
                    self.original + self.original, self.original.replace(b"model_", b"../model_"),
                    self.original + b"0" * 64 + b"  report.sha256\n"):
            self.write({SIDE: raw})
            self.check("error")
            expect(self.page.locator("#bundledInventoryTally")).to_be_empty()
            expect(self.save).to_be_disabled()
            self.compare(self.original, "match")
        (self.folder / SIDE).unlink()
        self.write({"REPORT.SHA256": self.original})
        self.check("error")
        expect(self.bundled).to_contain_text("路径冲突")
        self.compare(self.original, "match")
        expect(self.save).to_be_disabled()

    def test_late_bundled_read_cannot_replace_another_folder(self):
        self.page.evaluate("""() => {
            const read = File.prototype.arrayBuffer;
            File.prototype.arrayBuffer = function() {
              if(this.name !== 'report.sha256') return read.call(this);
              File.prototype.arrayBuffer = read;
              return new Promise(resolve=>window.finishRead=()=>resolve(new ArrayBuffer(1)));
            };
        }""")
        self.check("checking")
        self.check("match")
        self.page.evaluate("finishRead()")
        expect(self.bundled).to_have_attribute("data-state", "match")
        expect(self.save).to_be_enabled()
        self.page.locator("#reportFile").set_input_files(
            dict(name="invalid.txt", mimeType="text/plain", buffer=b"not a report"))
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", "error")
        expect(self.bundled).to_be_empty()
        self.check("match")
        self.page.locator("#reportFile").set_input_files(
            dict(name="single.html", mimeType="text/html", buffer=b"<p>New</p>"))
        self.page.locator("#reportFolderPreview").click()
        expect(self.page.frame_locator("#reportFrame").locator("p")).to_have_text("New")
        expect(self.page.locator("#bundledInventory")).to_be_hidden()
        expect(self.bundled).to_be_empty()
