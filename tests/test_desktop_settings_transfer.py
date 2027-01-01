"""Synthetics for M01-M04. No station, user settings, network, or installed tools."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from resource_budget import GIB, plan_budget
import settings_transfer as transfer
from studio_export import build_options, STUDIO_EXPORT_FORMAT


def preferences(language="en"):
    return dict(interface=dict(language=language, target="portable"),
                project=dict(solvent="water", task_preset="full_nmr",
                             nmr_methods=["NMR_acc", "NMR_fast"],
                             modules={"coupling": True}, module_analysis={"top_n": 15}),
                resources=dict(cores=8, memory_bytes=16 * GIB, concurrent=2, orca_maxcore_mb=1500),
                source=dict(channel="offline"))


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "settings"
        self.file = self.path / "preferences.json"
        self.port = transfer.SettingsTransfer(self.path)
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("unexpected process")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("unexpected network")))

    def ok(self, op, **args):
        result = self.port.handle(dict(op=op, **args))
        self.assertTrue(result["ok"], (op, result))
        return result

    def preview(self, language="en", **fields):
        raw = self.ok("export", settings=fields or preferences(language),
                      groups=list(fields or transfer.GROUPS))["text"]
        return self.ok("preview", text=raw)

    def commit(self, plan, groups=None, **kwargs):
        return self.ok("apply", token=plan["token"], groups=groups or plan["groups"], **kwargs)

    def test_settings_are_independent_of_legacy_site_paths(self):
        var = "APPDATA" if os.name == "nt" else "XDG_CONFIG_HOME"
        with patch.dict(os.environ, {var: "relative"}):
            self.assertEqual(transfer.SettingsTransfer().handle({"op": "load"}), dict(ok=False, code="storage"))
        with patch.dict(os.environ, {var: str(self.path.parent)}), patch(
                "personal_site._site_path", side_effect=AssertionError):
            self.assertEqual(transfer.SettingsTransfer().handle({"op": "load"})["settings"], {})
        self.assertFalse((self.path.parent / "Auto-ConfoNMR").exists())

    def test_empty_export_works_without_profiles_or_structures(self):
        self.assertEqual(self.ok("load")["settings"], {})
        output = self.ok("export", settings={"interface": preferences()["interface"]},
                         groups=["interface"])
        data = json.loads(output["text"])
        self.assertEqual(data["format"], "confonmr_settings")
        self.assertEqual(data["app_version"], transfer.VERSION)
        self.assertEqual(data["settings"], dict(interface=preferences()["interface"]))
        self.assertFalse(self.path.exists())

    def test_export_whitelist_even_with_legacy_nested_data(self):
        group = preferences()
        group["project"].update(charge=-2, multiplicity=3, candidates=[{"id": "PRIVATE"}],
                                experiment={"rows": ["PRIVATE"]}, assignments="PRIVATE", command="PRIVATE")
        group["project"]["module_analysis"].update(
            anmr_files="PRIVATE", ecd_experiment="PRIVATE", noe_assignments="PRIVATE",
            spectrum_method="PRIVATE", coupling_allow_exploratory=True, annpra_network="PRIVATE")
        group["project"]["modules"].update(spectra=False, path="PRIVATE")
        raw = self.ok("export", settings=group, groups=["project"])["text"]
        self.assertNotIn("PRIVATE", raw)
        self.assertNotIn("charge", raw)
        self.assertNotIn("multiplicity", raw)
        project = json.loads(raw)["settings"]["project"]
        self.assertEqual(project["module_analysis"], {"top_n": 15})
        saved = self.commit(self.ok("preview", text=raw))
        self.assertEqual(saved["form"]["effective_methods"], ["NMR_acc", "NMR_fast"])
        self.assertEqual(saved["form"]["manifest"], project)
        self.assertEqual(saved["form"]["restored_analysis"], {"top_n": 15})

    def test_project_round_trip_preserves_choices_and_default_overrides(self):
        for variant in (dict(task_preset="conformers_only"),
                        dict(task_preset="economy_nmr", modules={"ecd": True, "ecd_solvent": "dmso"}),
                        dict(task_preset="custom", nmr_methods=["NMR_ctrl"]),
                        dict(hbond_profile="polyol", cap="12", hbond_reserve_slots="2")):
            with self.subTest(variant=variant):
                plan = self.preview(project=variant)
                self.assertEqual(self.preview(project=plan["incoming"]["project"])["incoming"],
                                 plan["incoming"])
        self.assertFalse(self.path.exists())

    def test_legacy_manifest_is_extracted_without_sample_records(self):
        old = dict(format=STUDIO_EXPORT_FORMAT, version=1, **build_options(preferences()["project"]))
        old.update(candidates=[{"id": "PRIVATE"}], assignments="PRIVATE", experiment={"rows": ["PRIVATE"]})
        old["module_analysis"]["noe_experiment"] = "PRIVATE.csv"
        plan = self.ok("preview", text="\ufeff" + json.dumps(old))
        self.assertEqual(plan["kind"], "legacy")
        self.assertIn("module_analysis.noe_experiment", plan["omitted"])
        self.assertNotIn("PRIVATE", json.dumps(plan))
        saved = self.commit(plan)
        self.assertEqual(saved["form"]["effective_solvent"], "water")
        self.assertNotIn("PRIVATE", self.file.read_text())

    def test_old_station_and_site_preference_do_not_save_paths_or_identity(self):
        request = preferences()["resources"]
        for old in (dict(site="PRIVATE", request=request),
                    dict(kind="local", id="private", python="/PRIVATE/python", software={"orca": "/PRIVATE"},
                         schema_version=1, preferences=dict(cores_per_candidate=8, memory_gb=16,
                                                         max_parallel_candidates=2, orca_maxcore_mb=1500))):
            plan = self.ok("preview", text=json.dumps(old))
            self.assertEqual(plan["kind"], "preferences")
            self.assertEqual(plan["incoming"], {"resources": request})
            self.assertEqual(plan["budget"]["state"], "pending")
            self.assertNotIn("PRIVATE", json.dumps(plan))
            self.commit(plan)
        self.assertNotIn("PRIVATE", self.file.read_text())

    def test_missing_site_preferences_are_itemized_without_guessing_or_merging(self):
        self.commit(self.preview(), ["resources"])
        before = self.file.read_bytes()
        site = dict(schema_version=1, kind="local", id="example", python=r"C:\PRIVATE\python.exe",
                    software={"orca": r"C:\PRIVATE\orca.exe"})
        all_fields = ["cores", "memory_bytes", "concurrent", "orca_maxcore_mb"]
        request = preferences()["resources"]
        del request["concurrent"]
        for old, missing, known in (
            (site, all_fields, {}),
            (dict(site, preferences={}), all_fields, {}),
            (dict(site, preferences=dict(memory_gb=4)), ["cores", "concurrent", "orca_maxcore_mb"],
             {"memory_bytes": 4 * GIB}),
            (dict(site, preferences=dict(cores_per_candidate=8, memory_gb=16, orca_maxcore_mb=1500)),
             ["concurrent"], request),
            (dict(site="PRIVATE", request=request), ["concurrent"], request),
        ):
            with self.subTest(missing=missing):
                plan = self.ok("preview", text=json.dumps(old))
                self.assertEqual(plan["missing"], missing)
                self.assertEqual(plan["groups"], [])
                self.assertEqual(plan["incoming"], {})
                self.assertIsNone(plan["budget"])
                self.assertEqual({r["key"]: r["after"] for r in plan["rows"]}, known)
                self.assertNotIn("PRIVATE", json.dumps(plan))
                result = self.port.handle(dict(op="apply", token=plan["token"], groups=["resources"]))
                self.assertFalse(result["ok"])
                self.assertEqual(self.file.read_bytes(), before)

    def test_malformed_site_is_not_a_missing_preferences_preview(self):
        site = dict(schema_version=1, kind="local", id="example", python="/PRIVATE/python", software={})
        for change in (dict(schema_version=True), dict(kind="remote"), dict(unknown="PRIVATE"),
                       dict(software=[]), dict(python="PRIVATE"), dict(software={"orca": 123}),
                       dict(id=[]), dict(preferences=None), dict(preferences={"memory_gb": -1}),
                       dict(preferences={"max_parallel_candidates": True}),
                       dict(preferences={"memory_gb": 1 << 30}), dict(preferences={"unknown": 1})):
            with self.subTest(change=change):
                resp = self.port.handle(dict(op="preview", text=json.dumps(site | change)))
                self.assertEqual(resp, dict(ok=False, code="invalid"))
        self.assertFalse(self.path.exists())

    def test_invalid_inputs_never_write_or_echo_private_data(self):
        doc = json.loads(transfer.export_settings(preferences(), ["project"]))
        nested = json.loads(json.dumps(doc))
        nested["settings"]["project"]["module_analysis"]["ecd_experiment"] = "PRIVATE"
        method = json.loads(json.dumps(doc))
        method["settings"]["project"]["nmr_methods"] = ["PRIVATE"]
        for bad in ["", "PK\x03\x04", '["PRIVATE"]', '{"v":2,"v":1}', "x" * (transfer.MAX_BYTES + 1),
                    '{"request":{"cores":1,"cores":2},"site":"a"}',
                    json.dumps(dict(doc, version=2)), json.dumps(dict(doc, version=True)),
                    json.dumps(dict(doc, settings={"interface": {"language": "PRIVATE"}})),
                    json.dumps(dict(doc, settings={"resources": dict(preferences()["resources"], cores=True)})),
                    json.dumps(dict(doc, settings={"source": {"channel": "offline", "url": "PRIVATE"}})),
                    json.dumps(dict(doc, settings={"project": {"solvent": "water"}})),
                    json.dumps(nested), json.dumps(method), json.dumps(dict(doc, secret="PRIVATE")),
                    json.dumps(dict(schema_version=1, wsl={"distro": "web"}))]:
            result = self.port.handle(dict(op="preview", text=bad))
            self.assertFalse(result["ok"])
            self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertFalse(self.path.exists())

    def test_diff_group_selection_unknown_channel_and_cancel(self):
        doc = json.loads(transfer.export_settings(preferences(), ["interface", "source"]))
        doc["settings"]["source"]["channel"] = "PRIVATE"
        plan = self.ok("preview", text=json.dumps(doc))
        self.assertEqual(plan["omitted"], ["source.channel"])
        self.assertEqual(plan["groups"], ["interface"])
        self.assertNotIn("PRIVATE", json.dumps(plan))
        self.ok("cancel")
        self.assertFalse(self.path.exists())
        self.rejected(plan)
        self.commit(self.preview(), ["interface"])
        initial = self.file.read_bytes()
        plan = self.preview("zh")
        row = next(i for i in plan["rows"] if i["key"] == "language")
        self.assertEqual((row["state"], row["before"], row["after"]), ("conflict", "en", "zh"))
        self.assertEqual(self.file.read_bytes(), initial)
        saved = self.commit(plan, ["project"])["settings"]
        self.assertEqual(saved["interface"]["language"], "en")
        self.assertEqual(set(saved), {"interface", "project"})

    def test_resource_review_is_advisory_until_explicit_selection(self):
        limits = dict(affinity_cores=16, site_cores=4, available_bytes=16*GIB, reserve_bytes=GIB,
                      host_available_bytes=7*GIB, cgroup_remaining_bytes=5*GIB, quota_millicores=3500)
        self.port = transfer.SettingsTransfer(self.path, limits=lambda: limits)
        plan = self.preview()
        self.assertEqual(plan["budget"]["state"], "over")
        offer = plan["budget"]["suggestion"]
        plan_budget(limits, offer)
        self.assertEqual(offer["cores"], 3)
        self.assertEqual(offer["concurrent"], 1)
        self.assertEqual(offer["memory_bytes"], 4*GIB)
        self.assertFalse(self.port.handle(dict(op="apply", token=plan["token"], groups=["resources"]))["ok"])
        self.assertFalse(self.path.exists())
        offered = self.preview()
        saved = self.commit(offered, ["resources"], use_suggestion=True)
        self.assertEqual(saved["settings"]["resources"], offer)
        self.assertEqual(saved["budget"]["state"], "fits")
        stale = self.preview()
        limits["site_cores"] = 1
        self.rejected(stale, use_suggestion=True)
        limits["available_bytes"] = GIB
        self.assertIsNone(self.preview()["budget"]["suggestion"])

    def rejected(self, plan, **fields):
        result = self.port.handle(dict(op="apply", token=plan["token"], groups=plan["groups"], **fields))
        self.assertEqual(result, dict(ok=False, code="expired"))

    def test_equal_budget_on_another_target_or_changed_observation_expires_review(self):
        limits = dict(affinity_cores=16, available_bytes=40 * GIB, reserve_bytes=GIB)
        observation = ("first-PRIVATE", limits)
        self.port = transfer.SettingsTransfer(self.path, limits=lambda: observation)
        plan = self.preview()
        self.assertEqual(plan["budget"], dict(state="fits", suggestion=None))
        self.assertNotIn("PRIVATE", json.dumps(plan))
        observation = ("second-PRIVATE", limits)
        self.rejected(plan)
        plan = self.preview()
        limits["available_bytes"] -= GIB
        self.rejected(plan)
        plan = self.preview()
        observation = None
        self.rejected(plan)
        self.assertFalse(self.path.exists())
        plan = self.preview()
        self.assertEqual(plan["budget"]["state"], "pending")
        observation = ("third-PRIVATE", limits)
        self.assertEqual(self.commit(plan, ["interface"])["settings"], {"interface": preferences()["interface"]})

    def test_recheck_diagnosis_immediately_before_replace(self):
        limits = dict(affinity_cores=16, available_bytes=40 * GIB, reserve_bytes=GIB)
        observation = ("first", limits)
        self.port = transfer.SettingsTransfer(self.path, limits=lambda: observation)
        plan = self.preview()
        def switch_target(_):
            nonlocal observation
            observation = ("last", limits)
        with patch("settings_transfer.os.fsync", side_effect=switch_target):
            self.rejected(plan)
        self.assertFalse(self.file.exists())
        self.assertFalse(list(self.path.glob(".preferences-*")))

    def test_unknown_method_fails_by_field_not_identifier_or_default(self):
        data = json.loads(transfer.export_settings(preferences(), ["project"]))
        data["settings"]["project"]["nmr_methods"] = ["PRIVATE"]
        response = self.port.handle(dict(op="preview", text=json.dumps(data)))
        self.assertEqual(response, dict(ok=False, code="method"))
        self.assertFalse(self.path.exists())

    def test_js_round_tripped_window_and_disallowed_external_fields(self):
        data = json.loads(transfer.export_settings(
            {"project": {"gfn2_energy_window_kcal": 3.0}}, ["project"]))
        project = data["settings"]["project"]
        project["gfn2_energy_window_kcal"] = 3
        self.ok("preview", text=json.dumps(data))
        project["modules"]["noe"] = 1
        self.assertFalse(self.port.handle(dict(op="preview", text=json.dumps(data)))["ok"])
        self.assertFalse(self.path.exists())

    def test_wrong_shape_extra_arguments_or_invalid_group_cannot_write(self):
        for extra in (dict(path="PRIVATE"), dict(groups=["project", "source"]),
                      dict(groups=["project", "project"]), dict(groups=[])):
            plan = self.preview(project={"solvent":"methanol"})
            payload = dict(op="apply", token=plan["token"], groups=["project"])
            payload.update(extra)
            self.assertFalse(self.port.handle(payload)["ok"])
            self.rejected(plan)
        self.assertFalse(self.path.exists())

    def test_restore_must_be_complete(self):
        self.assertEqual(self.port.handle(dict(op="restore")), dict(ok=False, code="no_backup"))
        self.commit(self.preview())
        before = self.file.read_bytes()
        plan = self.ok("restore")
        self.assertFalse(self.port.handle(dict(op="apply", groups=["project"], token=plan["token"]))["ok"])
        self.assertEqual(self.file.read_bytes(), before)

    def test_expiry_wrong_window_and_one_shot_confirmation(self):
        plan = self.preview()
        other = transfer.SettingsTransfer(self.path)
        self.assertFalse(other.handle(dict(op="apply", token=plan["token"], groups=plan["groups"]))["ok"])
        with patch("settings_transfer.time.monotonic", return_value=float("inf")):
            self.rejected(plan)
        self.assertFalse(self.path.exists())
        current = self.preview()
        current["incoming"]["interface"]["target"] = "pbs"
        self.assertEqual(self.commit(current)["settings"]["interface"]["target"], "portable")
        self.rejected(current)

    def test_reopening_duplicate_and_full_restore_including_empty(self):
        original = self.commit(self.preview())["settings"]
        first = self.file.read_bytes()
        self.commit(self.preview())
        self.assertEqual(self.file.read_bytes(), first)
        self.port = transfer.SettingsTransfer(self.path)
        self.assertEqual(self.ok("load")["settings"], original)
        self.assertEqual(self.commit(self.ok("restore"))["settings"], {})
        self.assertEqual(self.commit(self.ok("restore"))["settings"], original)
        self.commit(self.preview("zh"), ["interface"])
        self.assertEqual(self.commit(self.ok("restore"))["settings"], original)

    def test_concurrent_changes_including_reverting_same_value_require_new_preview(self):
        self.commit(self.preview(), ["interface"])
        current = self.preview()
        other = self.port
        self.port = transfer.SettingsTransfer(self.path)
        self.commit(self.preview("zh"), ["interface"])
        self.commit(self.ok("restore"))
        self.port = other
        self.rejected(current)
        self.assertEqual(self.ok("load")["settings"]["interface"]["language"], "en")

    def test_disk_full_interrupted_save_and_lost_guard_preserve_old_state(self):
        self.commit(self.preview())
        original = self.file.read_bytes()
        for failing in ["os.replace", "os.fsync", "tempfile.mkstemp"]:
            plan = self.preview("zh")
            with patch("settings_transfer." + failing, side_effect=OSError("PRIVATE")):
                result = self.port.handle(dict(op="apply", token=plan["token"], groups=plan["groups"]))
            self.assertEqual(result, dict(ok=False, code="storage"))
            self.assertEqual(self.file.read_bytes(), original)
            self.assertFalse(list(self.path.glob(".preferences-*")))
        plan = self.preview("zh")
        self.port.guard = lambda: False
        self.assertFalse(self.port.handle(dict(op="apply", token=plan["token"], groups=plan["groups"]))["ok"])
        self.assertEqual(self.file.read_bytes(), original)

    def test_linked_profile_not_accepted(self):
        self.commit(self.preview())
        os.link(self.file, self.path.parent / "alias")
        self.assertFalse(self.port.handle({"op": "load"})["ok"])

    def test_committed_but_unreadable_receipt_is_not_rolled_back_or_retried(self):
        initial = self.commit(self.preview(), ["interface"])["settings"]
        change = self.preview("zh")
        original = transfer._read
        def unavailable_once(root):
            if replace.called:
                raise OSError("PRIVATE")
            return original(root)
        with patch("settings_transfer.os.replace", wraps=os.replace) as replace, \
                patch("settings_transfer._read", side_effect=unavailable_once):
            reply = self.port.handle(dict(op="apply", token=change["token"], groups=["interface"]))
            self.assertEqual(reply, dict(ok=False, code="unconfirmed"))
            replace.assert_called_once()
        self.rejected(change)
        self.port = transfer.SettingsTransfer(self.path)
        self.assertEqual(self.ok("load")["settings"]["interface"]["language"], "zh")
        self.assertEqual(self.commit(self.ok("restore"))["settings"], initial)
