"""B46. Single HTML checks must stay separate from a sample inventory."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from desktop_host import route_desktop
from test_studio_control import start
from test_studio_inventory import PAGE, SIDE, TABLE, inventory, sync_playwright

if sync_playwright is not None:
    from playwright.sync_api import expect


HTML = (b'\xef\xbb\xbf<h1>Local</h1>\r\n<a href="model_assignments.csv">table</a>'
        b'<script>parent.postMessage("previewed","*")</script>')


@unittest.skipIf(sync_playwright is None, "install Playwright for the single HTML check")
class SinglePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        server = start(self)
        ctx = self.browser.new_context(service_workers="block")
        self.addCleanup(ctx.close)
        ctx.route("**/*", lambda route: route_desktop(route, server))
        self.page = page = ctx.new_page()
        page.set_default_timeout(8000)
        page.goto(server.url)
        page.click("#tab2")
        activity = []
        for event in ("request", "pageerror", "download", "popup"):
            page.on(event, lambda item: activity.append(str(item)))
        self.addCleanup(self.assertFalse, activity)
        page.evaluate("""() => {
          window.previews=0;
          addEventListener('message',e=>{
            if(e.data==='previewed')document.body.dataset.previews=++previews;
          });
        }""")
        self.box = page.locator("#reportCheck")
        self.preview = page.locator("#reportFolderPreview")
        self.status = page.locator("#inventoryStatus")
        self.frame = page.locator("#reportFrame")
        self.sha = page.locator("#reportPageDigest")

    def select(self, body=HTML, state="page"):
        self.page.locator("#reportFile").set_input_files(
            dict(name="改名.HTML", mimeType="text/html", buffer=body))
        expect(self.box).to_have_attribute("data-state", state)
        expect(self.frame).to_be_hidden()

    def compare(self, body, state):
        self.page.locator("#sourceInventory").set_input_files(
            dict(name=SIDE, mimeType="text/plain", buffer=body))
        expect(self.status).to_have_attribute("data-state", state)
        expect(self.page.locator("#inventoryTally")).to_be_empty()

    def test_renamed_html_is_inert_and_matches_only_the_raw_page(self):
        self.select()
        expect(self.sha).to_have_text(sha256(HTML).hexdigest())
        expect(self.page.locator("#reportFolderName")).to_have_text("改名.HTML")
        expect(self.page.locator("#saveInventory")).to_be_hidden()
        expect(self.page.locator("#saveInventory")).to_be_disabled()
        expect(self.page.locator("#reportTally")).to_be_empty()
        expect(self.page.locator("#bundledInventory")).to_be_hidden()
        self.compare(inventory({PAGE: HTML, TABLE: b"unavailable"}), "page-match")
        expect(self.status).to_contain_text("附件未核对")
        self.page.click("#langToggle")
        expect(self.status).to_contain_text("Attachments were not checked")
        self.page.set_viewport_size(dict(width=320, height=568))
        self.assertTrue(self.box.evaluate("box=>box.scrollWidth<=box.clientWidth+1"))
        self.assertEqual(self.page.evaluate("previews"), 0)
        self.preview.click()
        expect(self.page.locator("body")).to_have_attribute("data-previews", "1")
        expect(self.page.locator("#reportNotice")).to_contain_text("unavailable")
        expect(self.page.frame_locator("#reportFrame").locator("a[href]")).to_have_count(0)

    def test_mismatch_or_invalid_inventory_closes_preview_and_requires_recheck(self):
        self.select()
        self.preview.click()
        expect(self.page.locator("body")).to_have_attribute("data-previews", "1")
        other = HTML.replace(b"\r\n", b"\n")
        self.compare(inventory({PAGE: other}), "different")
        expect(self.frame).to_be_hidden()
        expect(self.preview).to_be_disabled()
        expect(self.page.locator("#inventoryDiff .digest")).to_have_text(sha256(other).hexdigest())
        for raw in (inventory({TABLE: HTML}), inventory({PAGE: HTML}) * 2, b"\xff"):
            self.compare(raw, "error")
            expect(self.preview).to_be_disabled()
            expect(self.page.locator("#inventoryDiff li")).to_have_count(0)
        self.compare(inventory({PAGE: HTML}), "page-match")
        expect(self.preview).to_be_enabled()
        self.assertEqual(self.page.evaluate("previews"), 1)

    def test_reselection_clears_old_results_for_broken_files_and_multiple_drops(self):
        for body in (b"", b"\xff"):
            self.select()
            self.compare(inventory({PAGE: HTML}), "page-match")
            self.select(body, "error")
            expect(self.sha).to_be_empty()
            expect(self.status).to_be_empty()
            expect(self.preview).to_be_hidden()
        self.select()
        self.page.locator("#reportDropzone").evaluate("""zone=>{
          const dataTransfer=new DataTransfer();
          for(const file of ['a.html','b.html'])dataTransfer.items.add(new File(['a'],file));
          zone.dispatchEvent(new DragEvent('drop',{dataTransfer}));
        }""")
        expect(self.box).to_have_attribute("data-state", "error")
        expect(self.preview).to_be_hidden()
        self.assertEqual(self.page.evaluate("previews"), 0)

    def test_delayed_page_and_inventory_cannot_replace_a_folder(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (folder / PAGE).write_bytes(b"<h1>Folder</h1>")
        for delay in ("改名.HTML", SIDE):
            self.page.evaluate("""name=>{
              const read=File.prototype.arrayBuffer;
              File.prototype.arrayBuffer=function(){
                if(this.name!==name)return read.call(this);
                File.prototype.arrayBuffer=read;
                return new Promise(resolve=>window.finish=()=>resolve(read.call(this)));
              };
            }""", delay)
            if delay == SIDE:
                self.select()
                self.compare(inventory({PAGE: HTML}), "checking")
                expect(self.preview).to_be_disabled()
            else:
                self.select(state="checking")
            self.page.locator("#reportFolder").set_input_files(folder)
            expect(self.box).to_have_attribute("data-state", "ready")
            self.page.evaluate("finish()")
            self.page.evaluate("()=>crypto.subtle.digest('SHA-256',new ArrayBuffer(1))")
            expect(self.sha).to_have_text(sha256((folder / PAGE).read_bytes()).hexdigest())
            expect(self.status).to_be_empty()
            expect(self.page.locator("#saveInventory")).to_be_enabled()
            self.preview.click()
            expect(self.page.frame_locator("#reportFrame").locator("h1")).to_have_text("Folder")
