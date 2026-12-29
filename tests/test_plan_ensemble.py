"""T43. Verify an entire sampled ensemble before a site can be probed."""
import json
import io
from contextlib import redirect_stdout
from unittest.mock import patch

import ledger_project
import local_project as local
from portable_archive import read_zip
from site_probes import fingerprint
from ensemble_cases import bundle, digest, seal
from test_freeze_local import LocalCase, snapshot


class EnsembleTests(LocalCase):
    def setUp(self):
        super().setUp()
        raw, self.ensemble = bundle()
        self.files = read_zip(raw)
        self.data = json.loads(self.ensemble["text"])
        self.a, self.b = self.data["candidates"]

    def plan(self, **kwargs):
        return local.preview(self.files, ensemble=self.ensemble, **self.facts, **kwargs)

    def reject(self, reason):
        self.b["xyz_sha256"] = digest(self.b["xyz"])
        with self.assertRaisesRegex(ValueError, reason):
            local.preview(self.files, ensemble=seal(self.data), **self.facts)
        self.probe.assert_not_called()
        self.assertFalse(self.project.exists())

    def test_complete_8_plus_8_requires_independent_consent(self):
        fresh = local.preview(self.files, **self.facts)
        plan = self.plan()
        self.assertNotEqual(fresh["science_id"], plan["science_id"])
        self.assertEqual(plan["source"]["kind"], "verified_ensemble")
        self.assertEqual(plan["source"]["sha256"], self.ensemble["sha256"])
        self.assertEqual(plan["sampling"], {})
        self.assertEqual(plan["config"]["input_energy_model"], "gfn2")
        self.assertEqual(self.probe.call_args.args[1], "refine-xyz")
        self.assertTrue(self.probe.call_args.kwargs["with_sdf"])
        for cid, row in zip("AB", plan["source"]["candidates"], strict=True):
            self.assertEqual(row["input"], f"inputs/{cid}.xyz")
            self.assertEqual(row["frames"], 8)
            self.assertEqual(len(row["records"]), 8)
            self.assertNotIn("xyz", row)
        with self.assertRaisesRegex(ValueError, "scientific"):
            local.create(self.project, self.files, plan_id=plan["plan_id"], ensemble=self.ensemble,
                         **self.facts)
        self.assertFalse(self.project.exists())

    def test_claims_and_unit_are_mandatory(self):
        for key, invalid in (("kind", "top_n"), ("energy_model", "gfn1"), ("energy_unit", "eV"),
                             ("charge", False), ("multiplicity", 3), ("version", True)):
            with self.subTest(key=key), patch.dict(self.data, {key: invalid}):
                self.reject(key)
        del self.data["energy_unit"]
        self.reject("field|unit")

    def test_frame_needs_explicit_finite_energy_and_unit(self):
        for token in ("", "-16.9999", "Energy = -16.9999", "Energy = 1e999 Eh",
                      "Energy = -16.9999 eV", "Energy = -16.99 Eh"):
            with self.subTest(token=token), patch.dict(self.b):
                self.b["xyz"] = self.b["xyz"].replace("Energy = -16.99990000 a.u.", token)
                self.reject("energy|Hartree|Nonfinite")

    def test_top_n_or_truncated_data_even_if_same_size_is_rejected(self):
        with patch.dict(self.b):
            self.b["xyz"] = self.b["xyz"].replace("Energy =", "c0001; population=")
            self.reject("energy")
        self.b["xyz"] = "\n".join(self.b["xyz"].splitlines()[:34])
        self.reject("count|complete")

    def test_failed_crest_placeholder_is_rejected_even_outside_the_window(self):
        self.b["xyz"] = self.b["xyz"].replace("-16.99920000 a.u.", "1.00000000 a.u.")
        self.b["records"][-1]["electronic_energy_hartree"] = 1.0
        self.reject("failed-optimization")

    def test_candidate_and_frame_identity(self):
        with patch.dict(self.data, candidates=[self.b, self.a]):
            self.reject("candidate")
        with patch.dict(self.data, candidates=[self.a]):
            self.reject("candidate")
        with patch.dict(self.b, records=list(reversed(self.b["records"]))):
            self.reject("order")
        with patch.dict(self.b):
            self.b["xyz"] = self.b["xyz"].replace("#Cluster: 2", "#Cluster: 1")
            self.reject("order")
        self.b["atom_map"][0]["calculation_atom"] = 2
        self.reject("map")

    def test_same_element_swap_and_graph_change(self):
        lines = self.b["xyz"].splitlines()
        lines[2], lines[3] = lines[3], lines[2]
        self.b["xyz"] = "\n".join(lines) + "\n"
        self.reject("geometry")
        # Even a fresh geometry digest cannot excuse the wrong connectivity.
        geom = [[s, *map(float, xyz)] for s, *xyz in (l.split() for l in lines[2:17])]
        self.b["records"][0]["geometry_sha256"] = fingerprint(geom)
        self.reject("connectivity")

    def test_sdf_bytes_and_original_xyz_hash_are_bound(self):
        with patch.dict(self.files):
            self.files["inputs/B.sdf"] += "\n"
            self.reject("SDF")
        self.a["xyz"] += "\n"
        self.reject("XYZ")

    def test_reject_resealed_duplicates_extra_fields_and_old_state(self):
        with patch.dict(self.b, state={"status": "complete"}):
            self.reject("field")
        text = self.ensemble["text"].replace('{"version":', '{"version": 1, "version":')
        for source in (dict(text=text, sha256=digest(text)), dict(self.ensemble, sha256="0"*64)):
            with self.assertRaises(ValueError):
                local.preview(self.files, ensemble=source, **self.facts)
        self.probe.assert_not_called()

    def test_stale_source_cannot_publish(self):
        plan = self.plan()
        self.a["xyz"] += "\n"
        self.a["xyz_sha256"] = digest(self.a["xyz"])
        with self.assertRaisesRegex(ValueError, "stale"):
            local.create(self.project, self.files, ensemble=seal(self.data), **self.facts,
                         plan_id=plan["plan_id"], accept_changes=True)
        self.assertFalse(self.project.exists())

    def test_cli_requires_independent_pin_and_preserves_sdf_bytes(self):
        folder = self.root / "export"
        (folder / "inputs").mkdir(parents=True)
        for name, text in self.files.items():
            (folder / name).write_bytes(text.encode())
        source = self.root / "ensemble.json"
        source.write_bytes(self.ensemble["text"].encode())
        options = self.root / "options.json"
        options.write_text(json.dumps({k: self.facts[k] for k in ("limits", "request")}))
        args = ["--site", "offline", "--export", str(folder / "studio_export.json"),
                "--options", str(options), "--ensemble", str(source)]
        with patch("personal_site.load_site", return_value=self.site), redirect_stdout(io.StringIO()) as out:
            with self.assertRaisesRegex(ValueError, "ensemble-sha256"):
                local.main(["preview", *args])
            args.extend(["--ensemble-sha256", self.ensemble["sha256"]])
            local.main(["preview", *args])
            plan = json.loads(out.getvalue())
            self.assertEqual(plan["source"]["kind"], "verified_ensemble")
            sdf = folder / "inputs/B.sdf"
            sdf.write_bytes(b"\xef\xbb\xbf" + sdf.read_bytes())
            with self.assertRaises(ValueError):
                local.main(["create", *args, "--accept-changes", "--plan-id", plan["plan_id"], str(self.project)])
        self.assertFalse(self.project.exists())

    def test_refinement_only_and_no_sampling_in_science_identity(self):
        with self.assertRaisesRegex(ValueError, "refinement"):
            self.plan(edits=dict(task_preset="conformers_only", modules=dict(conformer_weight="gfn2_energy")))
        baseline = self.plan()
        edited = self.plan(edits=dict(sampling_crest_quick=False, sampling_ewin=11))
        self.assertEqual(baseline["science_id"], edited["science_id"])
        self.assertNotEqual(baseline["plan_id"], edited["plan_id"])
        reformatted = self.ensemble["text"] + "\n"
        self.ensemble = dict(text=reformatted, sha256=digest(reformatted))
        self.assertEqual(self.plan()["science_id"], baseline["science_id"])
        self.assertNotEqual(self.plan()["plan_id"], baseline["plan_id"])

    def test_freeze_and_ledger_recheck_all_inputs_without_sampling_tools(self):
        for name in ("crest", "obabel"):
            del self.site["software"][name]
        self.site["software"]["xtb"] = self.site["software"]["orca"]
        plan, receipt = self.create(ensemble=self.ensemble)
        files = snapshot(self.project)
        self.assertNotIn("xtb", receipt["tools"])
        self.assertNotIn("allow_local_compute", json.loads(files["job.json"]))
        self.assertFalse(any(name.endswith("state.json") for name in files))
        self.assertIn("GFN2", files["计算方案.md"].decode())
        self.assertNotIn("crest_gff", files["计算方案.md"].decode())
        self.assertEqual(files["inputs/ensemble.json"], self.ensemble["text"].encode())
        self.assertEqual(files["inputs/A.xyz"], self.a["xyz"].encode())
        def verify():
            return ledger_project.verified_project(self.project, site=self.site, freeze_id=receipt["freeze_id"])
        self.assertEqual(verify()["candidates"], ["A", "B"])
        for name in ("inputs/B.xyz", "inputs/A.sdf", "inputs/ensemble.json"):
            with self.subTest(name=name):
                (self.project / name).write_bytes(files[name] + b"\n")
                with self.assertRaises(ValueError):
                    verify()
                (self.project / name).write_bytes(files[name])
        self.assertEqual(snapshot(self.project), files)
