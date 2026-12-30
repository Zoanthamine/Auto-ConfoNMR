"""A11. Rebuild a synthetic V5 refinement with only domain modules available."""
import csv
import importlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from layer_guard import cycles, inspect_sources


ROOT = Path(__file__).resolve().parents[1]


def layers():
    with (ROOT / "tests/architecture/modules.csv").open(encoding="utf-8", newline="") as stream:
        return {r["module"]: r["layer"] for r in csv.DictReader(stream)}


class ScienceBoundaryTests(unittest.TestCase):
    def test_domain_graph_has_no_cycles_or_external_product_dependencies(self):
        info = inspect_sources(ROOT)
        graph = info.graph(info.imports)
        domain = {name for name, layer in layers().items() if layer == "domain"}
        self.assertTrue({"science_config", "science_formats", "sampling_chemistry", "evidence_files",
                         "shift_statistics", "candidate_identity", "candidate_refinement"} <= domain)
        self.assertEqual([(source, target) for source in domain
                          for target in graph[source] if target not in domain], [])
        self.assertEqual(cycles({source: graph[source] for source in domain}), [])

    def test_replay_without_runner_sampling_or_host(self):
        # Use V5 to produce genuine receipts. Only external process replies are simulated.
        from test_recovery_evidence import RefinedTests, snapshot
        fixture = RefinedTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.calculate()
        before = snapshot(fixture.project)
        with patch.dict(sys.modules):
            for module, layer in layers().items():
                if layer == "domain":
                    sys.modules.pop(module, None)
                else:
                    sys.modules[module] = None
            for module, layer in layers().items():
                if layer == "domain":
                    importlib.import_module(module)
            import candidate_identity as identity
            from candidate_refinement import refinement
            from project_options import project_config, project_settings, validate_config
            from science_formats import xyz_read

            template = json.loads((ROOT / "job.example.json").read_bytes())
            settings = project_settings(task_preset="full_evidence")
            job = project_config(template, settings)
            self.assertEqual(job["methods"], ["NMR_fast", "NMR_acc"])
            with self.assertRaisesRegex(ValueError, "openconf.max_out"):
                validate_config(dict(job, openconf={"max_out": True}))

            cfg, source, resources, key = identity.candidate_context(fixture.project, "A")
            state = identity.read_json(fixture.folder / "state.json")
            identity.check_json(key, state["identity"], "candidate identity")

            def read():
                return refinement(fixture.folder, resources, cfg, xyz_read(source), None, [],
                                  set(identity.regular_files(fixture.folder)))

            results, accounting = read()
            manifest = identity.read_json(fixture.folder / "conformers.json")
            identity.check_json(dict(candidate="A", config=cfg, ensemble_total=1, **results),
                                manifest, "manifest")
            self.assertEqual(results["nmr_ids"], ["c0001"])
            self.assertEqual(accounting["stages"]["positive_frequency"]["retained"], 1)
            self.assertEqual(before, snapshot(fixture.project))
            receipt = fixture.work / "freq" / "receipt.json"
            receipt.write_text("{}", encoding="utf-8")
            with self.assertRaises((ValueError, KeyError)):
                read()
            self.assertEqual(receipt.read_bytes(), b"{}")

    def test_legacy_gaussian_properties_stay_readable(self):
        import tempfile
        from science_formats import gaussian_read

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.log"
            text = ("SCF Done: E = -1.0\nStandard orientation:\n------\nHeader\n------\n"
                    "1 1 0 0 0 0\n2 1 0 0 0 .74\n------\n"
                    "Fermi Contact (FC) contribution to J (Hz):\n1 2\n1 0.0\n2 -3.5D0 0.0\n"
                    "Excited State 1: Singlet 5.0 eV 247.97 nm f=0.2\n"
                    "state R(length)\n1 0 0 0 +2\n\nstate R(velocity)\n1 0 0 0 -2\n\n"
                    "Normal termination of Gaussian\n")
            path.write_text(text, encoding="ascii")
            self.assertEqual(gaussian_read(path, "coupling")["fc_hz"]["1,2"], -3.5)
            self.assertEqual(gaussian_read(path, "ecd")["transitions"], [
                dict(state=1, energy_ev=5.0, wavelength_nm=247.97, oscillator_strength=0.2,
                     r_length=2.0, r_velocity=-2.0)])
            path.write_text(text.replace("1 0 0 0 -2", "1 0 0 0 nan"), encoding="ascii")
            with self.assertRaisesRegex(ValueError, "Nonfinite ECD"):
                gaussian_read(path, "ecd")

    def test_legacy_names_keep_the_shared_implementations(self):
        import coupling
        import ecd
        import nmrflow
        import postprocess
        import sampling
        import sampling_chemistry
        import science_config
        import science_formats
        import shift_statistics
        for facade, core, names in (
            (nmrflow, science_config, "calculation_config resolve_ch2_pairing is_additive_config_extension"),
            (nmrflow, science_formats, "gaussian_read orca_read orca_ecd_read select_ensemble rms xyz_text"),
            (sampling, sampling_chemistry, "filter_rdkit_chemistry filter_stereochemistry sdf_reference"),
            (ecd, science_formats, "parse_orca_transitions parse_transitions"),
            (coupling, science_formats, "parse_fc"),
            (postprocess, shift_statistics, "dp4 dp4plus sts linear_fit log_student_tail"),
        ):
            for name in names.split():
                with self.subTest(name=name):
                    self.assertIs(getattr(facade, name), getattr(core, name))
        cfg = json.loads((ROOT / "job.example.json").read_bytes())
        self.assertEqual(nmrflow.orca_input(cfg), science_formats.orca_input(
            cfg, None, ROOT / "resources/05_tem.inp"))
