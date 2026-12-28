"""Synthetic ORCA logs only. No chemistry executables are needed or started."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import orca_smoke


THREADS = dict(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")


def output(n, energy="-76.012345678900"):
    marker = f" * Program running with {n} parallel MPI-processes *\n" if n > 1 else ""
    return (" Program Version 7.0.0  -  RELEASE   -\n" + marker * 4
            + f"FINAL SINGLE POINT ENERGY       {energy}\n"
            + "   ****ORCA TERMINATED NORMALLY****\n")


class WaterSmokeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = self.root / "new smoke"
        self.driver = Path(sys.executable)
        self.spawn = self.enterContext(patch("orca_smoke.subprocess.Popen"))
        self.enterContext(patch("orca_smoke.sys.platform", "linux"))

    def run_water(self, **changes):
        args = dict(orca=self.driver, directory=self.directory, env=THREADS, confirmed=True)
        return orca_smoke.run_water(**{**args, **changes})

    def simulate(self, energies, status=0):
        def start(argv, *, cwd, stdout, **kwargs):
            n = int(Path(cwd).name.removeprefix("pal"))
            stdout.write(output(n, energies[n]).encode())
            child = self.spawn.return_value
            child.wait.return_value = status
            return child
        self.spawn.side_effect = start

    def test_no_launch_or_files_until_explicit_confirmation_and_valid_settings(self):
        with self.assertRaises(ValueError):
            orca_smoke.run_water(self.driver, self.directory, env=THREADS)
        for changes in (dict(confirmed="yes"), dict(orca="orca"), dict(orca=self.root / "missing"),
                        dict(orca=None), dict(directory=None), dict(directory="relative"),
                        dict(timeout=True), dict(env=None),
                        dict(timeout=0), dict(timeout=float("nan")), dict(env={}),
                        dict(env={**THREADS, "OMP_NUM_THREADS": "4"})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.run_water(**changes)
        self.assertFalse(self.directory.exists())
        with self.assertRaises(ValueError):
            self.run_water(directory=self.root)
        self.spawn.assert_not_called()

    def test_direct_driver_three_fresh_inputs_and_preserved_outputs(self):
        energies = {1: "-76.000000000001", 2: "-76.000000000002", 4: "-76.000000000000"}
        self.simulate(energies)
        result = self.run_water()
        json.dumps(result, allow_nan=False)
        self.assertEqual(float(result["energy_span_Eh"]), 2e-12)
        self.assertEqual(result["threads"], THREADS)
        self.assertEqual([row["processes"] for row in result["results"]], [1, 2, 4])
        self.assertEqual(self.spawn.call_count, 3)
        for call, row in zip(self.spawn.call_args_list, result["results"]):
            n = row["processes"]
            self.assertEqual(call.args[0], [str(self.driver), "water.inp"])
            self.assertEqual(call.kwargs["env"], THREADS)
            self.assertTrue(call.kwargs["start_new_session"])
            self.assertFalse(call.kwargs.get("shell", False))
            self.assertEqual(row["mpi_markers"], [] if n == 1 else [n] * 4)
            self.assertEqual(row["energy_Eh"], energies[n])
            raw = (self.directory / row["input"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), row["input_sha256"])
            self.assertEqual(raw.replace(f"%pal nprocs {n} end\n".encode(), b""),
                             (self.directory / "pal1/water.inp").read_bytes())
            self.assertEqual(b"%pal" in raw, n > 1)
            log = (self.directory / row["log"]).read_bytes()
            self.assertEqual(output(n, energies[n]).encode(), log)
            self.assertEqual(hashlib.sha256(log).hexdigest(), row["log_sha256"])

    def test_invalid_or_conflicting_output_is_rejected(self):
        valid = output(2)
        for n, text in (
            (1, valid), (2, output(1)), (4, valid),
            (2, valid.replace("with 2", "with 4", 1)),
            (2, valid.replace("with 2", "with x", 1)),
            (2, valid.replace("7.0.0", "7.0.01")),
            (2, valid + "Program Version 7.0.0\n"),
            (2, valid.replace("NORMALLY", "ABNORMALLY")),
            (2, valid.replace("****ORCA", "No ORCA")),
            (2, valid.replace("****ORCA TERMINATED NORMALLY****\n", "")
             .replace("FINAL", "ORCA TERMINATED NORMALLY\nFINAL")),
            (2, valid + "SCF NOT CONVERGED\n"),
            (2, valid + "FINAL SINGLE POINT ENERGY -76\n"),
            (2, output(2, "NaN")), (2, output(2, "inf")), (2, output(2, "-76junk")),
            (2, output(2, "")), (2, output(2, "1E-9999999999999999999")),
        ):
            with self.subTest(n=n, text=text), self.assertRaises(ValueError):
                orca_smoke.parse_water(text, n)

    def test_strict_decimal_boundary(self):
        self.simulate({1: "-76.0000000", 2: "-76.0000000", 4: "-76.0000001"})
        with self.assertRaisesRegex(ValueError, "energy"):
            self.run_water()

    def test_nonzero_exit_stops_after_first_run_even_with_good_output(self):
        self.simulate({1: "-76"}, status=1)
        with self.assertRaises(ValueError):
            self.run_water()
        self.assertEqual(self.spawn.call_count, 1)
        self.assertTrue((self.directory / "pal1/water.log").is_file())

    def test_timeout_stops_process_group_and_reaps_driver(self):
        child = self.spawn.return_value
        child.pid = 456
        child.wait.side_effect = [subprocess.TimeoutExpired("driver", 1), -9]
        with patch("orca_smoke.os.killpg", create=True) as kill, \
                patch("orca_smoke.signal.SIGKILL", 9, create=True), \
                self.assertRaisesRegex(ValueError, "timed out"):
            self.run_water(timeout=1)
        kill.assert_called_once_with(456, 9)
        self.assertEqual(child.wait.call_count, 2)
        self.assertEqual(self.spawn.call_count, 1)
