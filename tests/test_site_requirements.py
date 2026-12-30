"""Task-specific checks against isolated job files, without running software."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import nmrflow
import science_runtime
from workflow_execution import _Candidate
from module_options import options
from protocol_options import apply_choices


REFINEMENT = (
    "03_orca_opt_tem1.inp", "03_orca_opt_tem2.inp", "04_orca_freq_tem.inp",
    "05_tem.inp", "shermo_settings.ini",
)


class WorkflowCheckTests(unittest.TestCase):
    """Exercise the actual CLI branch, including validation of the supplied inputs."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.resources = self.root / "resources"
        self.resources.mkdir()
        self.job = self.root / "job.json"
        self.cfg = json.loads((nmrflow.ROOT / "job.example.json").read_bytes())
        self.cfg.update(
            candidates=[{"id": "A", "input": "A.XYZ"}],
            modules={"base": "conformers", "conformer_weight": "free_energy"},
            methods=[], software={}, input_energy_model="gfn2",
        )
        self.xyz = self.root / "A.XYZ"
        self.xyz.write_text("2\n-1.0\nH 0 0 0\nH 0 0 0.74\n", encoding="ascii")
        self.enterContext(patch.object(nmrflow, "ROOT", self.root))
        self.enterContext(patch.object(sys, "argv", ["nmrflow.py", "check", str(self.job)]))
        self.enterContext(patch.object(nmrflow, "command", side_effect=AssertionError("tool invoked")))

    def check(self):
        self.job.write_text(json.dumps(apply_choices(self.cfg)), encoding="utf-8")
        with redirect_stdout(StringIO()) as output:
            nmrflow.main()
        self.assertIn("no computation submitted", output.getvalue())
        self.assertFalse((self.root / self.cfg["output"]).exists())

    def sample(self):
        self.cfg["candidates"].append({"id": "B", "input": "B.pdb"})
        (self.root / "B.pdb").write_text(
            "HETATM".ljust(76) + " H\n" + "HETATM".ljust(76) + " H\n", encoding="ascii"
        )
        self.cfg["software"].update(crest=sys.executable, obabel=sys.executable)
        self.isostat()

    def isostat(self):
        tool = self.resources / "isostat"
        tool.touch()
        tool.chmod(0o755)

    def refine(self):
        for name in REFINEMENT:
            (self.resources / name).touch()
        self.isostat()
        mpi = self.root / "openmpi"
        (mpi / "bin").mkdir(parents=True)
        self.launcher = mpi / "bin" / ("mpirun.exe" if os.name == "nt" else "mpirun")
        self.launcher.touch()
        self.launcher.chmod(0o755)
        self.cfg["software"].update(orca=sys.executable, shermo=sys.executable, openmpi=str(mpi))

    def test_fixed_refinement_without_sampling_software(self):
        self.refine()
        self.cfg["sampling_engine"] = "crest_gfn2_quick"
        self.check()
        (self.resources / "03_orca_opt_tem2.inp").unlink()
        with self.assertRaisesRegex(ValueError, "03_orca_opt_tem2"):
            self.check()

    def test_fast_xyz_needs_no_tools_or_dft_templates_but_requires_gfn2(self):
        self.cfg["modules"]["conformer_weight"] = "gfn2_energy"
        self.check()
        del self.cfg["input_energy_model"]
        with self.assertRaisesRegex(ValueError, "input_energy_model"):
            self.check()
        self.cfg["input_energy_model"] = "gfn2"
        self.xyz.write_text("2\n-1.0 eV\nH 0 0 0\nH 0 0 0.74\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "Hartree"):
            self.check()

    def test_fast_mixed_inputs_still_need_sampling(self):
        self.cfg["modules"]["conformer_weight"] = "gfn2_energy"
        self.sample()
        self.check()
        for name in ("crest", "obabel"):
            with self.subTest(tool=name), patch.dict(self.cfg["software"], {name: ""}):
                with self.assertRaisesRegex(ValueError, name):
                    self.check()

    def test_fixed_nmr_accepts_a_wrapper_on_path_and_checks_report_packages(self):
        self.refine()
        self.cfg.update(modules={"base": "nmr", "spectra": False}, methods=["NMR_fast"])
        wrapper = self.root / ("site-driver.exe" if os.name == "nt" else "site-driver")
        wrapper.touch()
        wrapper.chmod(0o755)
        self.cfg["software"]["orca"] = wrapper.name
        search_path = str(wrapper.parent) + os.pathsep + os.environ.get("PATH", os.defpath)
        with patch.dict(os.environ, PATH=search_path):
            self.check()
            with patch.dict(sys.modules, {"openpyxl": None}):
                with self.assertRaisesRegex(ValueError, "openpyxl"):
                    self.check()
            # Intercept every driver call before a process can start. The job
            # keeps its original software entry even when a wrapper is used.
            cfg = self.cfg
            cfg["output"] = str(self.root)
            port = _Candidate(self.root, cfg, cfg["candidates"][0], resources=self.resources,
                              event=None, check_tool=None)
            self.enterContext(science_runtime._bind(port))
            self.enterContext(patch.object(port, "command", nmrflow.command))
            self.enterContext(patch.object(nmrflow, "orca_input", return_value=""))
            self.enterContext(patch.object(nmrflow, "orca_opt_freq_input", return_value=""))
            self.enterContext(patch("module_options.ecd_orca_text", return_value=""))
            for stage, run in (
                ("opt", lambda d: nmrflow.orca_opt_freq(None, [], cfg, d, "opt")),
                ("sp", lambda d: nmrflow.orca_sp([], cfg, d)),
                ("ecd", lambda d: nmrflow.orca_ecd(self.xyz, [], cfg, d)),
                ("nmr", lambda d: nmrflow.orca7.run(d, cfg, "NMR_fast", [])),
            ):
                with self.subTest(stage=stage):
                    with self.assertRaisesRegex(AssertionError, "tool invoked"):
                        run(port.run / stage)
                    args, kwargs = nmrflow.command.call_args
                    self.assertEqual(args[0][0], str(wrapper))
                    self.assertIn(str(wrapper.parent), kwargs["env"]["PATH"])
                    self.assertEqual(cfg["software"]["orca"], wrapper.name)

    def test_conformer_project_needs_report_packages_even_for_fast_xyz(self):
        self.cfg["modules"]["conformer_weight"] = "gfn2_energy"
        with patch.dict(sys.modules, {"rdkit": None, "numpy": None, "openpyxl": None}):
            self.check()  # Standalone jobs export only conformer tables.
        (self.root / "project.ini").touch()
        self.check()  # Import native extensions before temporarily masking them.
        for missing in ("numpy", "rdkit", "rdkit.Chem.rdFMCS"):
            with self.subTest(missing=missing), patch.dict(sys.modules, {missing: None}):
                with self.assertRaisesRegex(ValueError, missing):
                    self.check()
        with patch.dict(sys.modules, {"openpyxl": None}):
            self.check()

    def test_direct_xyz_with_authoritative_sdf_needs_rdkit(self):
        self.refine()
        self.cfg["modules"]["conformer_weight"] = "gfn2_energy"
        self.check()
        self.xyz.with_suffix(".sdf").touch()
        with patch.dict(sys.modules, {"rdkit": None}):
            with self.assertRaisesRegex(ValueError, "rdkit"):
                self.check()

    def test_mixed_refinement_requires_usable_mpi_launcher(self):
        self.refine()
        self.sample()
        self.check()
        self.launcher.unlink()
        with self.assertRaisesRegex(ValueError, "mpirun"):
            self.check()

    def test_directory_does_not_count_as_isostat(self):
        self.refine()
        self.sample()
        isostat = self.resources / "isostat"
        isostat.unlink()
        isostat.mkdir()
        with self.assertRaisesRegex(ValueError, "isostat"):
            self.check()

    @unittest.skipIf(os.name == "nt", "executable mode bits are POSIX specific")
    def test_non_executable_isostat(self):
        self.refine()
        self.sample()
        (self.resources / "isostat").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "isostat"):
            self.check()

    def test_ecd_adds_only_selected_templates(self):
        self.refine()
        self.sample()
        self.cfg["modules"].update(ecd=True, ecd_methods=["03"])
        with self.assertRaisesRegex(ValueError, "07_orca_tem03_ecd"):
            self.check()
        (self.resources / "07_orca_tem03_ecd.inp").touch()
        self.check()


class RequirementTests(unittest.TestCase):
    def test_sampling_and_refinement_are_independent(self):
        from task_requirements import requirements

        for sampling in (False, True):
            for quick in (False, True):
                with self.subTest(sampling=sampling, quick=quick):
                    modules = options({"modules": {
                        "base": "conformers",
                        "conformer_weight": "gfn2_energy" if quick else "free_energy",
                    }})
                    req = requirements(modules, sampling=sampling)
                    expected = {"crest", "obabel", "isostat"} if sampling else set()
                    if not quick:
                        expected.update(("orca", "openmpi", "shermo", "isostat"))
                    self.assertCountEqual(req["tools"], expected)
                    self.assertCountEqual(req["templates"], () if quick else REFINEMENT)
                    self.assertEqual(req["packages"], ("numpy",) if sampling or not quick else ())

    def test_module_dependencies_and_sdf(self):
        from task_requirements import requirements

        nmr = requirements(options({}), sampling=False)
        self.assertTrue({"rdkit", "numpy", "openpyxl"} <= set(nmr["packages"]))
        self.assertNotIn("matplotlib", nmr["packages"])
        modules = options({"modules": {"base": "conformers", "coupling": True}})
        j = requirements(modules, sampling=False)
        self.assertIn("openpyxl", j["packages"])
        self.assertIn("rdkit", j["packages"])
        self.assertCountEqual(j["templates"], REFINEMENT)
        modules.update(coupling=False, ecd=True, ecd_methods=["02"])
        ecd = requirements(modules, sampling=False, authoritative=True)
        self.assertIn("rdkit", ecd["packages"])
        self.assertIn("matplotlib", ecd["packages"])
        self.assertCountEqual(ecd["templates"], (*REFINEMENT, "07_orca_tem02_ecd.inp"))
