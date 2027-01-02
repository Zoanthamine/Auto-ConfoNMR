"""Exercise the ORCA benchmark without Linux, PBS or an ORCA installation."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bench
from test_probe import ORCA


class OrcaBenchmarkTests(unittest.TestCase):
    def run_bench(self, declarations, *, scale=False, cli=False):
        reports = iter(declarations)

        def execute(argv, folder, env, mode, log):
            banner = "".join(f"Program running with {n} parallel MPI-processes\n"
                             for n in next(reports))
            log.write_text(banner + "VIBRATIONAL FREQUENCIES\n" + ORCA, encoding="ascii")
            (folder / "freq.hess").write_bytes(b"hess")
            return 0

        usage = SimpleNamespace(ru_utime=0, ru_stime=0, ru_majflt=0, ru_nivcsw=0)
        resource = SimpleNamespace(RUSAGE_CHILDREN=0, getrusage=lambda _: usage,
                                   RLIMIT_STACK=0, getrlimit=lambda _: (-1, -1))
        info = dict(pbs_hosts=1, pbs_matches_node=True, pbs_slots=8, affinity_cpus=8,
                    physical_cores=8, quota_cores=None, cpu_mhz_avg=None, load1=None,
                    mem_available_bytes=None, memory_current_bytes=None)
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / "bin").mkdir()
            (root / "bin/mpirun").touch()
            args = ["--xyz", str(Path(__file__).with_name("smoke.xyz")), "--cores", "8",
                    "--work", str(root), "--op", "freq", "--orca", sys.executable,
                    "--openmpi", str(root), "--test", "scale" if scale else "repeat"]
            with (patch.dict(sys.modules, resource=resource),
                  patch.dict("os.environ", PBS_JOBID="fixture"),
                  patch.object(bench.nodeinfo, "snapshot", return_value=info),
                  patch.object(bench, "execute", execute),
                  patch.object(sys, "argv", ["bench.py", *args] if cli else ["wrapper.py"]),
                  redirect_stdout(out), redirect_stderr(io.StringIO())):
                code = bench.main() if cli else bench.main(args)
        rows = [json.loads(line) for line in out.getvalue().splitlines()]
        runs = [row for row in rows if row["record"] == "run"]
        self.assertTrue(all(row["threads_ok"] is None for row in runs))
        self.assertEqual(rows[-1]["record"], "run" if code else "summary")
        return code, runs

    def test_scale_declarations_are_optional_and_per_arm(self):
        code, runs = self.run_bench([[], [8, 8], [], [1]], scale=True)
        self.assertEqual(code, 0)
        self.assertEqual([row["requested"] for row in runs], [1, 8, 8, 1])
        self.assertEqual([row["mpi_report_ok"] for row in runs], [None, True, None, True])

    def test_scale_rejects_parallel_report_in_serial_arm(self):
        code, runs = self.run_bench([[8]], scale=True)
        self.assertEqual(code, 1)
        self.assertEqual(runs[0]["requested"], 1)
        self.assertIs(runs[0]["mpi_report_ok"], False)
        self.assertFalse(runs[0]["ok"])

    def test_cli_rejects_wrong_or_conflicting_counts(self):
        for reports in ([4], [4, 8]):
            with self.subTest(reports=reports):
                code, runs = self.run_bench([reports], cli=True)
                self.assertEqual(code, 1)
                self.assertEqual(runs[0]["mpi_reports"], reports)
                self.assertIs(runs[0]["mpi_report_ok"], False)
                self.assertFalse(runs[0]["ok"])


if __name__ == "__main__":
    unittest.main()
