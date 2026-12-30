"""B46. Compare two v1 archives without loading either into the editor."""

import base64
import hashlib
import io
import json
import unittest
from unittest.mock import patch
import zipfile

from studio_cases import case_zip
from studio_requests import api_portable_review
from test_portable_project import portable_payload
import test_portable_transfer as transfer
from test_studio_control import request, start
import web_studio as studio


def review(raw):
    return api_portable_review({"zip_base64": base64.b64encode(raw).decode()})


def replace_members(raw, edit):
    dest = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(dest, "w") as out:
        for path in src.namelist():
            out.writestr(path, edit(path.split("/")[-1], src.read(path)))
    return dest.getvalue()


def differences(a, b):
    left, right = review(a)["checks"], review(b)["checks"]
    return {k for k in left.keys() | right.keys() if left.get(k) != right.get(k)}


class BundleReview(unittest.TestCase):
    def test_comparison_includes_an_explicit_sp_window_outside_polyol(self):
        def sample(window, shift):
            def edit(name, raw):
                if name != "studio_export.json":
                    return raw
                data = json.loads(raw)
                data["sp_freq_window_kcal"] = window
                data["module_analysis"]["ecd_shift_nm"] = shift
                return json.dumps(data).encode()
            return replace_members(case_zip("merged"), edit)

        original = sample(5.0, 2.0)
        self.assertEqual(review(original)["omitted"], ["sp_freq_window_kcal"])
        self.assertEqual(differences(original, sample(5, 2)), set())
        self.assertEqual(differences(original, sample(4, 2)), {"sp_freq_window_kcal"})

    def test_only_single_zip_requests_allow_base64_overhead(self):
        server = start(self)
        raw = case_zip("merged")
        encoded = base64.b64encode(raw).decode()

        def send(path, **extra):
            data = json.dumps(dict(zip_base64=encoded, **extra)).encode()
            headers = [("Host", server.url[7:]), ("Content-Type", "application/json"),
                       ("Content-Length", str(len(data)))]
            return request(server, "POST", "/api/" + path, headers, data)[0]

        with patch.object(studio, "MAX_BODY", len(raw)):
            for path in ("portable-review", "import-export"):
                self.assertEqual(send(path), 200)
                self.assertEqual(send(path, extra=1), 400)
                with patch("portable_archive.MAX_ZIP_BYTES", len(raw) - 1):
                    self.assertEqual(send(path), 400)
            self.assertEqual(send("inspect"), 400)

    def test_repacking_and_assignment_order_do_not_change_the_review(self):
        def edit(name, content):
            if name == "assignments.csv":
                header, *rows = content.splitlines()
                return b"\n".join([header, *reversed(rows)]) + b"\n"
            return content

        for name, counts in (("zero", [2, 0, 0, 0]), ("pending", [2, 7, 0, 0]),
                             ("merged", [2, 7, 14, 0]), ("split", [2, 8, 16, 2])):
            with self.subTest(case=name):
                raw = case_zip(name)
                repacked = replace_members(raw, edit)
                self.assertEqual(review(raw)["counts"], counts)
                self.assertNotEqual(review(repacked)["sha256"], review(raw)["sha256"])
                self.assertEqual(differences(raw, repacked), set())
                self.assertEqual(differences(raw, transfer.reexport(raw)), set())

    def test_equal_counts_do_not_hide_precision_mapping_lock_or_method_changes(self):
        raw = case_zip("split")
        for before, after, key in ((b"1.400000000000000123", b"1.400000000000000124", "peaks"),
                                   (b"9.5 4.2", b"9.5 4.3", "peaks"),
                                   (b",true", b",", "locks")):
            with self.subTest(field=key):
                changed = replace_members(raw, lambda n, b: b.replace(before, after) if
                                          n in ("assignments.csv", "experiment.csv", "studio_export.json") else b)
                self.assertEqual(differences(raw, changed), {key})
        self.assertEqual(differences(case_zip("merged"), case_zip("reverse")), {"assignments"})
        payload = dict(portable_payload(), task_preset="custom", nmr_methods=["NMR_fast", "NMR_acc"])
        first = studio.api_export_zip(payload)["bytes"]
        payload["nmr_methods"].reverse()
        payload["candidates"].reverse()
        payload["module_analysis"] = dict(top_n=137, anmr_files="private.csv")
        second = studio.api_export_zip(payload)["bytes"]
        with patch("subprocess.Popen") as launch:
            self.assertEqual(differences(first, second),
                             {"candidates", "nmr_methods", "module_analysis.top_n", "module_analysis.anmr_files"})
            self.assertEqual(review(second)["omitted"], ["anmr_files"])
            self.assertNotIn("private.csv", json.dumps(review(second)))
            launch.assert_not_called()

    def test_structure_and_table_consistency_are_checked_before_comparison(self):
        raw = case_zip("merged")
        for ext in (".sdf", ".pdb"):
            modified = replace_members(raw, lambda n, b: b + b"\n" if n == "B" + ext else b)
            self.assertEqual(differences(raw, modified), {"structures"})
        wrong = replace_members(raw, lambda n, b: b.replace(b"1.4", b"1.5") if n == "experiment.csv" else b)
        with self.assertRaises(ValueError):
            review(wrong)
        with self.assertRaises(ValueError):
            api_portable_review({"config_only": True, "json_text": "{}"})
        with self.assertRaises(ValueError):
            review(b"not a zip")

    def test_compare_clear_and_failed_replacement_preserve_the_open_project(self):
        page, load, export = transfer.TransferTests._open_studio(self)
        from playwright.sync_api import expect

        load(case_zip("zero"))
        before = export()
        page.locator("#compareBundles summary").first.click()
        status = page.locator("#comparisonStatus")
        details = page.locator("#comparisonDetails")
        events = []
        page.on("request", lambda req: events.append(req.url.split("/")[-1]) if req.method == "POST" else None)

        def choose(field, data):
            page.locator("#" + field).set_input_files(dict(name="same.zip", mimeType="application/zip", buffer=data))

        raw = case_zip("merged")
        choose("originalZip", raw)
        choose("returnedZip", raw)
        expect(status).to_have_text("两份 ZIP 字节一致。")
        self.assertEqual(page.locator("#comparisonCounts tr").first.locator("td").all_text_contents(),
                         ["2", "7", "14", "0"])
        self.assertEqual(page.locator("#comparisonHashes code").all_text_contents(),
                         [hashlib.sha256(raw).hexdigest()] * 2)
        page.locator("#langToggle").click()
        choose("returnedZip", replace_members(raw, lambda n, b: b))
        expect(status).to_have_text("Checked inputs match. ZIP bytes differ.")
        choose("returnedZip", case_zip("reverse"))
        expect(status).to_have_text("Differences found. Keep both files.")
        expect(page.locator("#comparisonDiff")).to_contain_text("Signal-to-atom mappings")
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 760})
            self.assertTrue(page.locator("#compareBundles").evaluate(
                "node => node.scrollWidth <= node.clientWidth"))
        choose("returnedZip", b"invalid")
        expect(status).to_contain_text("Could not check the re-export")
        expect(details).to_be_hidden()
        page.locator("#clearComparison").click()
        expect(status).to_have_text("Choose the original and the re-exported ZIP.")
        self.assertEqual(events, ["portable-review"] * 8)
        self.assertEqual(export(), before)

    def test_clearing_during_read_cannot_restore_an_old_result(self):
        page, _, _ = transfer.TransferTests._open_studio(self)
        from playwright.sync_api import expect

        page.locator("#compareBundles summary").first.click()
        raw = dict(name="check.zip", mimeType="application/zip", buffer=case_zip("zero"))
        page.locator("#originalZip").set_input_files(raw)
        page.evaluate("""() => {
          const original = File.prototype.arrayBuffer;
          File.prototype.arrayBuffer = function(){
            return new Promise(resolve => window.releaseRead = () => resolve(original.call(this)));
          };
        }""")
        page.locator("#returnedZip").set_input_files(raw)
        expect(page.locator("#comparisonStatus")).to_contain_text("正在核对")
        page.locator("#clearComparison").click()
        page.evaluate("releaseRead()")
        expect(page.locator("#comparisonDetails")).to_be_hidden()
        expect(page.locator("#comparisonStatus")).to_have_text("请选择原包和重导包。")
