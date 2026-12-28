"""T25. Only V5 writes receipts. Tool fixtures supply its raw input or output."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import nmrflow as v5
import sampling
from managed_host_case import fixed_tool
from test_freeze_local import LocalCase, snapshot


def inspect(project):
    from candidate_evidence import inspect_candidate
    with patch("subprocess.Popen", side_effect=AssertionError("tool call")), \
         patch("nmrflow.save", side_effect=AssertionError("rewritten evidence")):
        return inspect_candidate(project, "A")


class SamplingTests(LocalCase):
    def setUp(self):
        runner = v5.run_candidate
        super().setUp()
        quick = dict(task_preset="conformers_only", modules=dict(conformer_weight="gfn2_energy"))
        _, receipt = self.create(edits=quick)
        self.folder = self.project / "过程文件/A"
        job = self.project / "job.json"
        with (patch.object(v5, "run_candidate", runner), patch.dict(os.environ, {}, clear=True),
              patch.object(sys, "argv", ["test", "run", str(job), "--candidate", "A"]),
              patch.object(sampling, "openconf_candidates", return_value=([], {"enabled": False})),
              patch("subprocess.run", side_effect=fixed_tool)):
            v5._managed_main(job, "A", lambda *a, **k: None, freeze_id=receipt["freeze_id"])

    def test_quick_read_only(self):
        before = snapshot(self.project)
        result = inspect(self.project)
        self.assertEqual(snapshot(self.project), before)
        self.assertEqual(result["weight_model"], "gfn2_electronic_energy")
        self.assertEqual(result["conformers_sha256"], v5.digest(self.folder / "conformers.json"))
        self.assertEqual(result["nmr_ids"], [])
        self.assertEqual(result["records"], 1)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    def test_sampling_stage_receipts_required_even_with_complete_state(self):
        stage = self.folder / "sampling"
        receipts = list(stage.rglob("receipt.json"))
        self.assertGreaterEqual(len(receipts), 2)
        for path in receipts + [stage / name for name in ("gfn2.xyz", "sampling.json", "atom_map.json")]:
            with self.subTest(path=path):
                data = path.read_bytes()
                path.unlink()
                self.assertTrue(v5.candidate_complete(self.folder))
                with self.assertRaises(ValueError):
                    inspect(self.project)
                self.assertFalse(path.exists())
                path.write_bytes(data)

    def test_quick_weight_must_come_from_the_final_ensemble(self):
        path = self.folder / "conformers.json"
        manifest = json.loads(path.read_bytes())
        manifest["records"][0]["electronic_energy_hartree"] += 1
        corrupt_manifest(self.folder, manifest)
        with self.assertRaises(ValueError):
            inspect(self.project)

    def test_legacy_pbs_read_does_not_establish_local_evidence(self):
        path = self.folder / "state.json"
        state = json.loads(path.read_bytes())
        del state["conformers_sha256"]
        v5.save(path, state)
        self.assertTrue(v5.candidate_complete(self.folder, state["identity"]))
        before = snapshot(self.project)
        with self.assertRaises(ValueError):
            inspect(self.project)
        self.assertEqual(snapshot(self.project), before)


def corrupt_manifest(folder, manifest):
    """Change both public files together to exercise checks beyond the digest."""
    path = folder / "conformers.json"
    v5.save(path, manifest)
    state = folder / "state.json"
    v5.save(state, dict(json.loads(state.read_bytes()), conformers_sha256=v5.digest(path)))


ATOMS = "O 0 0 0\nH 1 0 0\nH 0 1 0\n"
XYZ = "3\n-1.0\n" + ATOMS


class RefinedTests(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("external call")))
        self.source = self.project / "inputs/A.xyz"
        self.source.parent.mkdir()
        self.source.write_text(XYZ)
        self.resources = shutil.copytree(v5.ROOT / "resources", self.project / "workflow/resources")
        self.job = self.project / "job.json"
        self.cfg = json.loads((v5.ROOT / "job.example.json").read_bytes())
        self.cfg.update(candidates=[dict(id="A", input="inputs/A.xyz")], output="work",
                        input_energy_model="gfn2", methods=["NMR_fast"],
                        modules=dict(coupling=True, ecd=True, ecd_methods=["01"], ecd_states=1))
        self.folder = self.project / "work/A"
        self.work = self.folder / "conformers/c0001"
        self.calls = []

    @staticmethod
    def command(argv, cwd, log):
        if Path(argv[0]).name == "isostat":
            shutil.copyfile(argv[1], cwd / "cluster.xyz")
        else:
            log.write_text("Sum of electronic energy and thermal correction to G: -1.0\n")

    def orca(self, cfg, inp, directory, log):
        stage = directory.name
        self.calls.append(stage)
        text = ("Program Version 7.0.0\nFINAL SINGLE POINT ENERGY -1.1\n"
                "CARTESIAN COORDINATES (ANGSTROEM)\n----\n" + ATOMS + "\n")
        if stage.startswith("opt"):
            text += "THE OPTIMIZATION HAS CONVERGED\n"
            inp.with_suffix(".xyz").write_text(XYZ)
        if stage == "freq":
            text += "VIBRATIONAL FREQUENCIES\n"
            text += "".join(f"{i}: {v} cm**-1\n" for i, v in enumerate([0]*6 + [1, 2, 3]))
        if stage.startswith("nmr"):
            text += "Solvent: ... CHLOROFORM\nCHEMICAL SHIELDING SUMMARY (ppm)\n1 H 22\n2 H 23\n"
        if stage == "coupling":
            text += "J[1,2] (FC) iso = 2\n"
        if stage.startswith("ecd"):
            for kind in ("CD VIA VELOCITY", "CD VIA ELECTRIC", "ABSORPTION VIA ELECTRIC"):
                title, gauge = kind.split(" VIA ")
                text += f"{title} SPECTRUM VIA TRANSITION {gauge} DIPOLE MOMENTS\n"
                text += "0 -> 1-1 A 4 32000 310 0.1 0 0 0\n\n"
        log.write_text(text + "ORCA TERMINATED NORMALLY\n")

    def calculate(self):
        v5.save(self.job, self.cfg)
        cfg = v5.resolve_calculation_paths(self.cfg, self.project)
        self.calls.clear()
        with (patch("nmrflow._resources", return_value=self.resources),
              patch("nmrflow.command", self.command), patch("nmrflow.run_orca", self.orca)):
            v5.run_candidate(cfg["candidates"][0], cfg, self.folder, self.project)

    def test_direct_xyz_has_no_sampling_receipt_and_all_properties(self):
        self.calculate()
        self.assertFalse((self.folder / "sampling/receipt.json").exists())
        before = snapshot(self.project)
        result = inspect(self.project)
        self.assertEqual(result["nmr_ids"], ["c0001"])
        self.assertEqual(result["weight_model"], "orca_shermo_free_energy")
        self.assertEqual(snapshot(self.project), before)

    def test_sp_after_frequency_and_direct_layout(self):
        self.cfg.update(sp_before_freq=False, output_layout="direct_v1", output="过程文件")
        self.folder = self.project / "过程文件/A"
        self.calculate()
        self.assertLess(self.calls.index("freq"), self.calls.index("sp"))
        self.assertEqual(inspect(self.project)["records"], 1)

    def test_missing_each_refinement_receipt_never_repaired_from_logs(self):
        self.calculate()
        receipts = list(self.folder.rglob("*receipt.json"))
        self.assertEqual(len(receipts), 8)
        for path in receipts:
            with self.subTest(stage=path.relative_to(self.folder)):
                raw = path.read_bytes()
                path.unlink()
                self.assertTrue(v5.candidate_complete(self.folder))
                with self.assertRaises(ValueError):
                    inspect(self.project)
                self.assertFalse(path.exists())
                path.write_bytes(raw)

    def test_missing_or_modified_artifacts(self):
        self.calculate()
        for path in self.folder.rglob("*"):
            if path.suffix in (".log", ".ini", ".xyz", ".inp"):
                with self.subTest(path=path.relative_to(self.folder)):
                    raw = path.read_bytes()
                    path.write_bytes(raw + b"changed")
                    with self.assertRaises(ValueError):
                        inspect(self.project)
                    path.write_bytes(raw)

    def test_native_addition_does_not_certify_unfinished_property(self):
        self.calculate()
        old = self.cfg
        new = dict(old, methods=["NMR_fast", "NMR_acc"])
        self.assertTrue(v5.is_additive_config_extension(old, new))
        self.assertFalse(v5.is_additive_config_extension(new, old))
        self.cfg = new
        v5.save(self.job, new)
        with self.assertRaises(ValueError):
            inspect(self.project)
        self.calculate()
        self.assertEqual(self.calls, ["nmrNMR_acc"])
        self.assertEqual(inspect(self.project)["records"], 1)
        for bad in (old, dict(new, cores=4), dict(new, solvent="acetone")):
            self.cfg = bad
            with self.subTest(config=bad["methods"]), self.assertRaisesRegex(ValueError, "configuration"):
                self.calculate()
            with self.assertRaises(ValueError):
                inspect(self.project)

    def test_rehashed_manifest_cannot_change_values_geometry_or_paths(self):
        self.calculate()
        raw = (self.folder / "conformers.json").read_bytes()
        for key, value in (("weight", True), ("weight", float("nan")), ("gibbs_hartree", 0),
                           ("sp_energy", 0), ("geometry", []), ("nmr", {}), ("frequency", "../outside")):
            with self.subTest(field=key):
                manifest = json.loads(raw)
                manifest["records"][0][key] = value
                corrupt_manifest(self.folder, manifest)
                with self.assertRaises(ValueError):
                    inspect(self.project)

    def test_deck_and_receipt_must_match_approved_method(self):
        self.calculate()
        for directory in ("opt1", "freq", "sp", "nmrNMR_fast", "coupling", "ecd01"):
            with self.subTest(directory=directory):
                path = self.work / directory
                deck = next(path.glob("*.inp"))
                receipt = path / "receipt.json"
                original, saved = deck.read_bytes(), receipt.read_bytes()
                deck.write_bytes(b"other deck")
                v5.save(receipt, dict(json.loads(saved), input_sha256=v5.digest(deck)))
                with self.assertRaises(ValueError):
                    inspect(self.project)
                deck.write_bytes(original)
                receipt.write_bytes(saved)

    def test_sibling_sdf_resource_and_source_changes_invalidate_identity(self):
        self.calculate()
        for path in (self.source.with_suffix(".sdf"), self.resources / "05_tem.inp", self.source):
            with self.subTest(name=path.name):
                original = path.read_bytes() if path.exists() else b""
                path.write_bytes(original + b" ")
                with self.assertRaises(ValueError):
                    inspect(self.project)
                if original:
                    path.write_bytes(original)
                else:
                    path.unlink()

    @unittest.skipUnless(sys.platform == "linux", "Linux link checks")
    def test_link_to_valid_log_is_still_not_a_regular_output(self):
        self.calculate()
        path = self.work / "coupling/nmr.log"
        path.rename(self.project / "outside")
        path.symlink_to(self.project / "outside")
        with self.assertRaises(ValueError):
            inspect(self.project)
