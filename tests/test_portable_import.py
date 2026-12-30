"""Portable v1 invariants at the ZIP and local manifest entry points."""

import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import project_console as console
import web_studio as studio
from test_portable_project import portable_payload


def export_files(payload):
    data = studio.api_export_zip(dict(payload, package_name="trial"))["bytes"]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {p.removeprefix("trial/"): z.read(p).decode() for p in z.namelist()}


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in files.items():
            z.writestr("trial/" + name, content)
    return {"zip_base64": base64.b64encode(data.getvalue()).decode()}


class PortableImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        payload = portable_payload()
        payload["experiment_rows"][5]["j_hz"] = "9.5 4.2"
        cls.original = export_files(payload)

    def altered(self, update):
        files = self.original.copy()
        manifest = json.loads(files["studio_export.json"])
        update(manifest, files)
        files["studio_export.json"] = json.dumps(manifest)
        return files

    def assert_rejected(self, files, detail):
        with self.subTest(entry="zip"):
            with self.assertRaisesRegex(ValueError, detail):
                studio.api_import_export(zipped(files))
        with self.subTest(entry="directory"), tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "source"
            for name, text in files.items():
                p = folder / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(text.encode())
            project = Path(tmp) / "existing"
            project.mkdir()
            (project / "keep").write_bytes(b"unchanged")

            def snapshot():
                return {p.relative_to(tmp): p.read_bytes() for p in Path(tmp).rglob("*") if p.is_file()}

            before = snapshot()
            with patch.object(console, "prepare") as prepare:
                with self.assertRaisesRegex(ValueError, detail):
                    console.prepare_from_export(project, folder / "studio_export.json")
                prepare.assert_not_called()
            self.assertEqual(snapshot(), before)

    def test_all_declared_files_are_required(self):
        for missing in ("inputs/B.pdb", "inputs/B.sdf", "experiment.csv", "assignments.csv"):
            with self.subTest(missing=missing):
                files = self.original.copy()
                del files[missing]
                self.assert_rejected(files, missing)
        files = self.original.copy()
        del files["inputs/B.sdf"], files["inputs/B.pdb"]
        self.assert_rejected(files, "B")

    def test_declarations_and_members_must_agree(self):
        for detail, update in (
            ("[Aa]", lambda m, f: m["candidates"].append(dict(m["candidates"][0], id="a"))),
            ("B", lambda m, f: m["candidates"][1].update(input="../B.pdb")),
            ("B", lambda m, f: m["candidates"][1].update(sdf="inputs/A.sdf")),
            ("B", lambda m, f: m["candidates"].pop()),
            ("B", lambda m, f: f.update({"inputs/B.sdf": ""})),
            ("assignments", lambda m, f: m.pop("assignments")),
            ("assignments", lambda m, f: m.update(assignments="../assignments.csv")),
            ("experiment", lambda m, f: m.pop("experiment")),
            ("experiment", lambda m, f: m["experiment"].update(input="../experiment.csv")),
        ):
            with self.subTest(detail=detail):
                self.assert_rejected(self.altered(update), detail)

    def test_signal_table_is_checked_by_id_with_optional_j(self):
        for key, value in (("ppm", "1.5"), ("ppm_text", "0.4"), ("ppm", "NaN"),
                           ("nucleus", "C"), ("j_hz", "9.5 4.3"), ("signal", "H1")):
            with self.subTest(key=key, value=value):
                self.assert_rejected(self.altered(
                    lambda m, f: m["experiment"]["rows"][5].update({key: value})), "H[12]")
        for old, new in (("H2,H,1.4", "H2,H,1.5"), ("H2,H,1.4", "H2,H,1_.4"),
                         ("9.5 4.2", "7.0 3.2")):
            files = self.original.copy()
            files["experiment.csv"] = files["experiment.csv"].replace(old, new)
            self.assert_rejected(files, "H2")

    def test_reordered_peaks_and_equivalent_decimals_are_accepted(self):
        files = self.original.copy()
        rows = files["experiment.csv"].replace("H2,H,1.4,9.5", "H2,H,1.40,9.50").splitlines()
        files["experiment.csv"] = "\r\n".join([rows[0], *reversed(rows[1:])])
        result = studio.api_import_export(zipped(files))
        self.assertTrue(result["has_structures"])
        self.assertEqual([c["id"] for c in result["candidates"]], ["A", "B"])
        self.assertEqual([(r["candidate"], r["atoms"]) for r in result["assignment_rows"]
                          if r["signal"] == "H2"], [("A", "9;10"), ("B", "9;10")])

    def test_peak_text_keeps_precision_beyond_the_float_representation(self):
        payload = portable_payload()
        exact = "1.123456789123456789"
        payload["experiment_rows"][5].update(ppm=float(exact), ppm_text=exact)
        files = export_files(payload)
        studio.api_import_export(zipped(files))
        self.assertIn(exact, files["experiment.csv"])
        files["experiment.csv"] = files["experiment.csv"].replace(exact, exact[:-1] + "8")
        self.assert_rejected(files, "H2")

    def test_assignments_cover_candidates_and_reference_real_atoms(self):
        original = self.original["assignments.csv"]
        for broken in (original.replace("B,H2,9;10", "B,H2,1"), original.rstrip().rsplit("\n", 1)[0],
                       original.replace("B,H2,9;10", "A,H2,9;10"), original.splitlines()[0],
                       original.replace("B,H2,9;10", "B,H2,999")):
            with self.subTest(size=len(broken)):
                self.assertNotEqual(original, broken)
                self.assert_rejected(dict(self.original, **{"assignments.csv": broken}), "H2|H3|归属|assignments")

    def test_config_only_must_be_explicit_and_cannot_hide_a_bad_zip(self):
        payload = {"json_text": self.original["studio_export.json"]}
        with self.assertRaisesRegex(ValueError, "配置"):
            studio.api_import_export(payload)
        result = studio.api_import_export(dict(payload, config_only=True))
        self.assertFalse(result["has_structures"])
        self.assertTrue(result["config_only"])
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["assignment_rows"], [])
        for key in ("experiment", "assignments", "candidates"):
            self.assertNotIn(key, result["manifest"])
        with self.assertRaises(ValueError):
            studio.api_import_export(dict(zipped(self.original), **payload, config_only=True))

    def test_csvs_must_be_usable_by_the_comparison_reader(self):
        rows = self.original["assignments.csv"].splitlines()
        for field in ("hybridization", "carbon_type"):
            cells = rows[1].split(",")
            cells[rows[0].split(",").index(field)] = ""
            table = "\n".join([rows[0], ",".join(cells), *rows[2:]])
            self.assert_rejected(dict(self.original, **{"assignments.csv": table}), field)
        for count in (6, 3):
            table = "\n".join(",".join(row.split(",")[:count]) for row in rows)
            files = dict(self.original, **{"assignments.csv": table})
            if count == 6:  # v1 before optional ch2_lock
                self.assertEqual(len(studio.api_import_export(zipped(files))["assignment_rows"]), 14)
            else:
                self.assert_rejected(files, "assignments.csv")
        table = self.original["experiment.csv"].replace("H2,H,1.4", "H2,H, 1.4")
        self.assert_rejected(dict(self.original, **{"experiment.csv": table}), "experiment.csv")

    def test_bad_settings_are_caught_before_restoration(self):
        for options in (dict(nmr_methods="NMR_fast"), dict(modules={"ecd_methods": "bad"}),
                        dict(openconf_enabled="false"), dict(cap=-1), dict(nmr_profile="bad"),
                        dict(nmr_profile=None), dict(clustering_profile=""), dict(openconf_enabled=None),
                        dict(opt_engine=[]), dict(cap=""), dict(gfn2_energy_window_kcal=""),
                        dict(solvent=None), dict(budget_profile=None),
                        dict(hbond_reserve_slots=-1), dict(sp_freq_window_kcal=-1),
                        dict(modules={"spectra": False}, module_analysis={"spectrum_method": 123}),
                        dict(module_analysis={"spectrum_field_mhz": True}),
                        dict(module_analysis={"ecd_normalize": 0}),
                        dict(module_analysis={"j_experiment": "../other.csv"}),
                        dict(module_analysis={"anmr_files": "one.csv,C:/other.csv"})):
            with self.subTest(options=options):
                files = self.altered(lambda m, f: m.update(options))
                with self.assertRaises(ValueError):
                    studio.api_import_export(dict(json_text=files["studio_export.json"], config_only=True))
                self.assert_rejected(files, ".")

    def test_legacy_settings_resolve_methods_independently_of_previous_form_state(self):
        for preset, base, methods in ((None, "conformers", []), ("standard_nmr", "conformers", []),
                                      (None, "nmr", ["NMR_fast", "NMR_acc"]),
                                      ("economy_nmr", "nmr", ["NMR_fast"])):
            payload = dict(portable_payload(), modules={"base": base})
            if preset is None:
                del payload["task_preset"]
            else:
                payload["task_preset"] = preset
            files = export_files(payload)
            for request in (zipped(files), dict(json_text=files["studio_export.json"], config_only=True)):
                with self.subTest(preset=preset, base=base, config_only="json_text" in request):
                    result = studio.api_import_export(request)
                    self.assertEqual(result["effective_methods"], methods)
                    self.assertNotIn("nmr_methods", result["manifest"])

    def test_legacy_partial_settings_restore_defaults_and_solvent_aliases(self):
        files = self.altered(lambda m, f: m.update(
            task_preset="full_evidence", solvent="DMSO-d6", modules={"ecd_solvent": "MeCN"}))
        for request in (zipped(files), dict(json_text=files["studio_export.json"], config_only=True)):
            result = studio.api_import_export(request)
            self.assertEqual(result["effective_solvent"], "dmso")
            modules = result["effective_modules"]
            self.assertTrue(modules["coupling"] and modules["ecd"])
            self.assertEqual(modules["ecd_solvent"], "acetonitrile")
            self.assertEqual(modules["ecd_methods"], ["01", "02"])
            self.assertEqual(modules["ecd_states"], 50)
            self.assertEqual(result["manifest"]["modules"], {"ecd_solvent": "MeCN"})

    def test_only_portable_postprocessing_overrides_reach_the_form(self):
        restored = dict(top_n=17, noe_top_pairs=7, spectrum_method="NMR_acc,NMR_fast",
                        spectrum_field_mhz=800, spectrum_linewidth_hz=0.6, spectrum_j_cutoff_hz=0,
                        anmr_peak_threshold=0.3, anmr_peak_separation_ppm=0.4, ecd_gauge="length",
                        ecd_normalize=False, ecd_fwhm_ev=0.4, ecd_energy_scale=0.8, ecd_shift_nm=-9,
                        ecd_min_nm=200, ecd_max_nm=300, ecd_step_nm=0.25)
        omitted = dict(coupling_allow_exploratory=True, anmr_files="sender.csv", annpra_method="03",
                       annpra_network="weights.json", annpra_requires_network=True,
                       j_experiment="j.csv", j_assignments="ja.csv", ecd_experiment="ecd.csv",
                       noe_experiment="noe.csv", noe_assignments="na.csv")
        files = self.altered(lambda m, f: m.update(module_analysis=restored | omitted))
        for request in (zipped(files), dict(json_text=files["studio_export.json"], config_only=True)):
            result = studio.api_import_export(request)
            self.assertEqual(result["restored_analysis"], restored)
            self.assertEqual(result["omitted_analysis"], sorted(omitted))

    def test_inactive_spectrum_text_and_unsafe_numbers_are_never_reused(self):
        for method in ("anmr.csv", "NMR_acc\n", "NMR_ctrl", "NMR_fast,NMR_fast"):
            changes = dict(spectrum_method=method, top_n=2**53+1, ecd_min_nm=210,
                           ecd_max_nm=2**54, ecd_step_nm=2**45)
            files = self.altered(lambda m, f: m.update(modules={"spectra": False},
                                                       module_analysis=dict(changes, noe_top_pairs=8)))
            result = studio.api_import_export(zipped(files))
            self.assertEqual(result["restored_analysis"], {"noe_top_pairs": 8})
            self.assertEqual(result["omitted_analysis"], sorted(changes))

    def test_studio_cannot_create_a_nonportable_candidate_or_archive_name(self):
        payload = portable_payload()
        payload.pop("assignment_rows")
        archive = studio.api_export_zip(dict(payload, package_name="CON"))
        self.assertNotEqual(archive["filename"], "CON.zip")
        studio.api_import_export({"zip_base64": base64.b64encode(archive["bytes"]).decode()})
        for cid in ("LPT1", "A" * 252):
            payload["candidates"][0]["id"] = cid
            with self.assertRaises(ValueError):
                studio.api_export_zip(payload)

    def test_missing_experiment_is_distinct_from_zero_or_unassigned_peaks(self):
        def empty_table(manifest, files):
            del manifest["assignments"], files["assignments.csv"]
            manifest["experiment"]["rows"] = []
            files["experiment.csv"] = "signal,nucleus,ppm\n"
        self.assert_rejected(self.altered(empty_table), "experiment")
        for with_peaks in (False, True):
            payload = portable_payload()
            payload.pop("assignment_rows")
            if not with_peaks:
                payload.pop("experiment_rows")
            result = studio.api_import_export(zipped(export_files(payload)))
            self.assertEqual(result["assignment_rows"], [])
            self.assertEqual(result["assignment_status"], "pending" if with_peaks else "no_peaks")
            self.assertTrue(result["has_structures"])

    def test_native_payload_rejects_conflicting_precision_before_writing(self):
        payload = portable_payload()
        payload["experiment_rows"][5]["ppm_text"] = "1.5"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "new"
            with self.assertRaisesRegex(ValueError, "H2"):
                studio.api_prepare(dict(payload, mode="export", directory=str(target)))
            self.assertFalse(target.exists())
