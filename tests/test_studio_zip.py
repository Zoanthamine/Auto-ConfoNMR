"""B46. Check a single-sample archive in the ordinary offline workbench."""
from hashlib import sha256
import io
import unittest
import warnings
import zipfile

from desktop_host import route_desktop
from test_studio_control import start
from test_studio_inventory import PAGE, SIDE, TABLE, inventory, sync_playwright

if sync_playwright is not None:
    from playwright.sync_api import expect


ROOT = "report-A-release_" + "2" * 32
FILES = {PAGE: b'<a href="model_assignments.csv">table</a><script>window.ran=true</script>'
               b'<img src="/not-read"><a href="#fragment">local</a>', TABLE: b"sample\n"}


def package(files=FILES, *, sidecar=None, extra=(), compression=zipfile.ZIP_STORED):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in [*sorted(files.items()), *extra,
                              (SIDE, inventory(files) if sidecar is None else sidecar)]:
            member = zipfile.ZipInfo(ROOT + "/" + name)
            member.create_system = 3
            member.external_attr = 0o600 << 16
            archive.writestr(member, content, compress_type=compression)
    return data.getvalue()


@unittest.skipIf(sync_playwright is None, "install Playwright for the offline ZIP check")
class ZipIntake(unittest.TestCase):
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
        for event in ("request", "pageerror", "download"):
            page.on(event, lambda item: activity.append(str(item)))
        self.addCleanup(self.assertFalse, activity)
        self.expected = page.locator("#reportZipExpected")
        self.status = page.locator("#reportZipStatus")
        self.bundled = page.locator("#bundledInventoryStatus")
        self.manual = page.locator("#inventoryStatus")

    def check(self, raw, state="ready"):
        self.page.locator("#reportZip").set_input_files(
            dict(name="样品.zip", mimeType="application/zip", buffer=raw))
        expect(self.page.locator("#reportCheck")).to_have_attribute("data-state", state)
        expect(self.page.locator("#reportFrame")).to_be_hidden()
        expect(self.page.locator("#reportFolderPreview")).to_be_hidden()
        self.assertFalse(self.page.evaluate("Boolean(window.ran)"))

    def test_zip_digest_needs_an_independent_reference_even_if_inventory_matches(self):
        raw = package()
        self.check(raw)
        expect(self.page.locator("#reportZipDigest")).to_have_text(sha256(raw).hexdigest())
        expect(self.bundled).to_have_attribute("data-state", "match")
        expect(self.manual).to_be_empty()
        for ref, state in (("123", "error"), ("x" * 64, "error"), ("", "pending"),
                           ("0" * 64, "different"), (" " + sha256(raw).hexdigest().upper() + " ", "match")):
            self.expected.fill(ref)
            expect(self.status).to_have_attribute("data-state", state)
        self.check(package({**FILES, TABLE: b"edited\n"}))
        expect(self.expected).to_have_value("")
        expect(self.status).to_have_attribute("data-state", "pending")
        self.expected.fill(sha256(raw).hexdigest())
        expect(self.status).to_have_attribute("data-state", "different")
        self.page.locator("#sourceInventory").set_input_files(
            dict(name=SIDE, mimeType="text/plain", buffer=inventory(FILES)))
        expect(self.manual).to_have_attribute("data-state", "different")
        expect(self.bundled).to_have_attribute("data-state", "match")
        self.page.click("#langToggle")
        expect(self.status).to_contain_text("ZIP digest mismatch")
        self.page.set_viewport_size({"width": 320, "height": 700})
        self.assertTrue(self.page.locator("#reportCheck").evaluate("box=>box.scrollWidth<=box.clientWidth+1"))

    def test_missing_changed_and_broken_inventories_do_not_allow_saving(self):
        for raw, status in ((package({PAGE: FILES[PAGE]}, sidecar=inventory(FILES)), "different"),
                            (package({**FILES, TABLE: b"edited\n"}, sidecar=inventory(FILES)), "different"),
                            (package(sidecar=b"invalid"), "error"),
                            (package(sidecar=b"x" * (2 * 1024 * 1024 + 1)), "error")):
            self.check(raw, "partial")
            expect(self.bundled).to_have_attribute("data-state", status)
            expect(self.page.locator("#saveInventory")).to_be_disabled()
        self.check(package({PAGE: b"<p>No links</p>"}))
        expect(self.bundled).to_have_attribute("data-state", "match")
        expect(self.page.locator("#bundledInventoryTally")).to_have_text("1 / 1")

    def test_reject_unlisted_members_conflicts_and_non_studio_layouts(self):
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", "Duplicate name:", UserWarning)
            for name in (TABLE, SIDE, "model_experiment.csv", "a/../" + TABLE, "project.json",
                         "module_exports/conformers/AUX/populations.csv"):
                with self.subTest(name=name):
                    self.check(package(extra=[(name, b"extra")]), "error")
        self.check(package(compression=zipfile.ZIP_DEFLATED), "error")
        self.check(package({**FILES, "dp5_single_A.json": b"{}", "dp5_single_a.json": b"{}"}), "error")
        expect(self.bundled).to_be_empty()
        expect(self.page.locator("#reportInventory")).to_be_hidden()

    def test_broken_header_pairs_offsets_and_checksum_are_not_accepted(self):
        raw = package()
        directory = raw.index(b"PK\x01\x02")
        for offset in (4, 6, 8, 14, 22, 28, 30, raw.index(FILES[TABLE]), directory + 38,
                       directory + 42, directory + 46, len(raw) - 6):
            with self.subTest(offset=offset):
                self.check(raw[:offset] + bytes([raw[offset] ^ 1]) + raw[offset + 1:], "error")
        for broken in (raw[:-1], raw + b"extra", raw[:5], b"not a ZIP"):
            self.check(broken, "error")

    def test_late_zip_and_over_limit_selections_clear_prior_results(self):
        self.page.evaluate("""() => {
            const original = File.prototype.arrayBuffer;
            File.prototype.arrayBuffer = function() {
              File.prototype.arrayBuffer = original;
              return new Promise(resolve=>window.resumeZip=()=>resolve(new ArrayBuffer(1)));
            };
        }""")
        self.check(package(), "checking")
        self.check(package())
        self.page.evaluate("resumeZip()")
        expect(self.bundled).to_have_attribute("data-state", "match")
        self.page.evaluate("""() => checkReportZip({files:[{name:'large.zip',size:32*1024*1024+1,
            arrayBuffer(){window.oversizedRead=true}}]})""")
        expect(self.page.locator("#reportZipReview")).to_be_hidden()
        expect(self.page.locator("#reportCheckStatus")).to_contain_text("32 MiB")
        expect(self.bundled).to_be_empty()
        self.assertFalse(self.page.evaluate("Boolean(window.oversizedRead)"))
