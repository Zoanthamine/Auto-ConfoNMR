"""B46. A portable data import must not carry the sender's local state."""

import base64
import csv
import hashlib
import io
import json
from unittest.mock import patch
import unittest
import zipfile

from portable_archive import read_zip
from studio_cases import case_zip
from studio_export import STUDIO_EXPORT_OPTIONS
from test_portable_project import portable_payload
import web_studio as studio


def receive(raw):
    return studio.api_import_export({"zip_base64": base64.b64encode(raw).decode("ascii")})


def data_view(raw):
    """Compare the restored meaning, including lossless table text and the authoritative SDF."""
    files = read_zip(raw, strict_transfer=True)
    imported = receive(raw)
    manifest = imported["manifest"]

    def rows(name):
        return list(csv.DictReader(io.StringIO(files[name]))) if name in files else []

    return {
        "ids": [item["id"] for item in imported["candidates"]],
        "methods": imported["effective_methods"],
        "solvent": manifest["solvent"],
        "charge": manifest["charge"],
        "multiplicity": manifest["multiplicity"],
        "status": imported["assignment_status"],
        "peaks": rows("experiment.csv"),
        "assignments": rows("assignments.csv"),
        "sdf": {name: hashlib.sha256(body.encode()).hexdigest()
                for name, body in files.items() if name.endswith(".sdf")},
    }


def reexport(raw):
    imported = receive(raw)
    manifest = imported["manifest"]
    options = {name: manifest[name] for name in STUDIO_EXPORT_OPTIONS if name in manifest}
    options["nmr_methods"] = imported["effective_methods"]
    candidates = [{key: item["variant"][key] for key in ("id", "pdb_text", "sdf_text")}
                  for item in imported["candidates"]]
    return studio.api_export_zip(dict(options, candidates=candidates,
                                      experiment_rows=(manifest["experiment"] or {}).get("rows", []),
                                      assignment_rows=imported["assignment_rows"]))["bytes"]


class TransferTests(unittest.TestCase):
    def test_zip_makes_the_same_portable_root_for_both_path_styles(self):
        payload = portable_payload()
        expected = studio.api_export_zip(dict(payload, package_name="exchange"))
        self.assertEqual(expected["filename"], "exchange.zip")
        for key in ("directory", "package_name"):
            for path in (r"C:\sender\exchange", "/sender/exchange/"):
                with self.subTest(key=key, path=path):
                    self.assertEqual(studio.api_export_zip(dict(payload, **{key: path})), expected)
        with zipfile.ZipFile(io.BytesIO(expected["bytes"])) as archive:
            for member in archive.infolist():
                self.assertEqual(member.create_system, 3)
                self.assertEqual(member.external_attr >> 16, 0o755 if member.filename.endswith(".sh") else 0o644)

    def test_pdb_only_source_keeps_its_original_format_and_text(self):
        payload = portable_payload()
        first = payload["candidates"][0]
        first.pop("sdf_text")
        first["pdb_text"] = "REMARK   1 ORIGINAL A\n" + first["pdb_text"]
        original = studio.api_export_zip(payload)["bytes"]
        restored = read_zip(reexport(original))
        self.assertNotIn("inputs/A.sdf", restored)
        self.assertEqual(restored["inputs/A.pdb"], first["pdb_text"])
        self.assertEqual(restored["assignments.csv"], read_zip(original)["assignments.csv"])

    def _open_studio(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ModuleNotFoundError as exc:
            if exc.name != "playwright":
                raise
            self.skipTest("install Playwright for the portable Studio browser test")

        server, thread, url = studio.start_server()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch(headless=True)
        self.addCleanup(browser.close)
        context = browser.new_context(accept_downloads=True, service_workers="block")
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/")
                      else route.abort())
        page = context.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertFalse, errors)
        page.goto(url)

        def load(data, practice=False, settings=False):
            field = page.locator("#practiceZip" if practice else "#importExportFile")
            if settings:
                page.once("dialog", lambda dialog: dialog.accept())
                file = dict(name="studio_export.json", mimeType="application/json",
                            buffer=read_zip(data)["studio_export.json"].encode())
            else:
                file = dict(name="sample.zip", mimeType="application/zip", buffer=data)
            with page.expect_response("**/api/import-export") as response:
                field.set_input_files(file)
            self.assertTrue(response.value.json()["ok"])
            expect(field).to_have_value("")

        def download_zip():
            with page.expect_download() as download:
                page.locator("#exportZipBtn").click()
            return download.value.path().read_bytes()

        return page, load, download_zip

    def test_browser_reopens_custom_order_and_then_clears_it_for_next_package(self):
        page, load, download_zip = self._open_studio()

        def transfer(data):
            load(data)
            return download_zip()

        payload = dict(portable_payload(), task_preset="custom", nmr_methods=["NMR_acc", "NMR_fast"],
                       clustering_profile="fine", modules=dict(ecd=True, ecd_methods=["02", "01"],
                                                               ecd_solvent="MeCN", ecd_states=31))
        for candidate in payload["candidates"]:
            title = "Imported " + candidate["id"]
            candidate["sdf_text"] = title + "\n" + candidate["sdf_text"].split("\n", 1)[1]
        source = studio.api_export_zip(payload)["bytes"]
        restored = transfer(source)
        self.assertEqual(data_view(restored), data_view(source))
        config = receive(restored)["manifest"]
        self.assertEqual(config["clustering_profile"], "fine")
        self.assertEqual(config["modules"]["ecd_methods"], ["02", "01"])
        self.assertEqual(config["modules"]["ecd_solvent"], "acetonitrile")
        self.assertEqual(config["modules"]["ecd_states"], 31)
        self.assertEqual(transfer(restored), restored)
        advanced = studio.api_export_zip(dict(payload, module_analysis={"top_n": 137, "anmr_files": "trace.dat"}))["bytes"]
        exported = transfer(advanced)
        self.assertTrue(page.locator("#analysisWarning").is_visible())
        self.assertEqual(page.locator("#omittedAnalysis").text_content(), "anmr_files")
        self.assertEqual(page.locator("#restoredAnalysis").text_content(), "top_n = 137")
        self.assertEqual(receive(exported)["manifest"]["module_analysis"],
                         dict(config["module_analysis"], top_n=137))
        ordinary = transfer(case_zip("merged"))
        self.assertTrue(page.locator("#analysisWarning").is_hidden())
        self.assertEqual(page.locator("#omittedAnalysis").text_content(), "")
        self.assertTrue(page.locator("#analysisNotice").is_hidden())
        self.assertEqual(receive(ordinary)["manifest"]["module_analysis"], config["module_analysis"])
        config = receive(ordinary)["manifest"]
        self.assertEqual(config["clustering_profile"], "coarse")
        self.assertEqual(config["nmr_methods"], ["NMR_fast", "NMR_acc"])
        self.assertEqual(config["modules"]["ecd_methods"], ["01", "02"])
        self.assertEqual(config["modules"]["ecd_states"], 50)
        self.assertEqual(page.locator("#ecd_tier option[data-imported]").count(), 0)

    def test_browser_uses_reviewable_analysis_values_and_resets_on_task_or_practice(self):
        page, load, download_zip = self._open_studio()
        payload = portable_payload()
        kept = dict(top_n=15, ecd_gauge="length", ecd_normalize=False,
                    spectrum_method="NMR_acc", ecd_shift_nm=-2.25)
        settings = dict(kept, coupling_allow_exploratory=True, ecd_experiment="sender.csv")
        advanced = studio.api_export_zip(dict(payload, module_analysis=settings))["bytes"]
        defaults = receive(studio.api_export_zip(payload)["bytes"])["manifest"]["module_analysis"]

        load(advanced)
        self.assertEqual(page.locator("#omittedAnalysis").text_content(),
                         "coupling_allow_exploratory, ecd_experiment")
        self.assertNotIn("sender.csv", page.locator(".portable-bar").inner_text())
        page.locator("#langToggle").click()
        self.assertIn("Restored analysis settings", page.locator("#analysisNotice").inner_text())
        self.assertIn("ecd_normalize = false", page.locator("#restoredAnalysis").inner_text())
        exported = download_zip()
        self.assertEqual(receive(exported)["manifest"]["module_analysis"], defaults | kept)
        load(exported)
        self.assertEqual(download_zip(), exported)
        page.locator("details:has(#nmr_NMR_acc) summary").click()
        page.locator("#nmr_NMR_acc").uncheck()
        self.assertEqual(page.locator("#omittedAnalysis").inner_text(), "spectrum_method")
        self.assertEqual(receive(download_zip())["manifest"]["module_analysis"],
                         dict(defaults | kept, spectrum_method="all"))
        page.locator("#analysisNotice button").click()
        self.assertEqual(receive(download_zip())["manifest"]["module_analysis"], defaults)
        load(advanced, settings=True)
        self.assertEqual(receive(download_zip())["manifest"]["module_analysis"], defaults | kept)
        page.locator("#task_preset").select_option("economy_nmr")
        self.assertEqual(receive(download_zip())["manifest"]["module_analysis"], defaults)
        load(advanced, practice=True)
        practice = receive(download_zip())["manifest"]
        self.assertIsNone(practice["experiment"])
        self.assertEqual(practice["module_analysis"], defaults)

    def test_clean_reexport_keeps_full_signal_text_and_candidate_specific_locks(self):
        for case, expected in (("zero", (0, 0)), ("merged", (7, 14)), ("split", (8, 16))):
            with self.subTest(case=case):
                original = case_zip(case)
                view = data_view(original)
                self.assertEqual(view["ids"], ["A", "B"])
                self.assertEqual(view["methods"], ["NMR_fast", "NMR_acc"])
                self.assertEqual((len(view["peaks"]), len(view["assignments"])), expected)
                if case == "merged":
                    self.assertEqual([(row["candidate"], row["atoms"]) for row in view["assignments"]
                                      if row["signal"] == "H2"], [("A", "9;10"), ("B", "9;10")])
                if case == "split":
                    self.assertEqual([(r["candidate"], r["signal"], r["atoms"], r["ch2_lock"])
                                      for r in view["assignments"] if r["signal"] in ("Ha", "Hb")],
                                     [("A", "Ha", "9", "true"), ("A", "Hb", "10", "true"),
                                      ("B", "Ha", "15", ""), ("B", "Hb", "14", "")])
                    self.assertEqual(next(r["ppm"] for r in view["peaks"] if r["signal"] == "Ha"),
                                     "1.400000000000000123")
                exported = reexport(original)
                self.assertEqual(data_view(exported), view)
                self.assertEqual(data_view(reexport(exported)), view)

    def test_only_portable_data_members_are_opened_or_forwarded(self):
        original = case_zip("merged")
        data = read_zip(original)
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            prefix = archive.namelist()[0].split("/")[0] + "/"
        # Unrelated local state is synthetic. Nothing here is a usable site or ledger.
        extras = ("state/station.json", "private/policy.json", "ledger.sqlite", "notes.sh")
        expanded = io.BytesIO(original)
        with zipfile.ZipFile(expanded, "a") as archive:
            for name in extras:
                archive.writestr(prefix + name, b"sender-only")
        opened = []
        real_open = zipfile.ZipFile.open

        def open_data(archive, member, mode="r", *args, **kwargs):
            if mode == "r":
                opened.append(member.filename if isinstance(member, zipfile.ZipInfo) else member)
            return real_open(archive, member, mode, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "open", open_data), patch("subprocess.Popen") as launch:
            restored = receive(expanded.getvalue())
            launch.assert_not_called()
        self.assertCountEqual(opened, [prefix + name for name in data])
        self.assertNotIn("sender-only", json.dumps(restored))
        result = reexport(expanded.getvalue())
        self.assertEqual(data_view(result), data_view(original))
        with zipfile.ZipFile(io.BytesIO(result)) as archive:
            self.assertFalse(set(extras) & {name.split("/", 1)[1] for name in archive.namelist()})
            self.assertTrue(all(b"sender-only" not in archive.read(name) for name in archive.namelist()))
