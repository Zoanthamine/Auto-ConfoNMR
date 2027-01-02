"""The optional runtime control must remain offline-testable without NumPy or Torch."""
from contextlib import redirect_stderr
import io
import os
import sys
import unittest
from unittest.mock import MagicMock, call, patch

import poolcheck


class PoolControl(unittest.TestCase):
    def test_first_use_and_second_entry_are_distinct(self):
        torch = MagicMock()
        torch.get_num_threads.return_value = 8
        torch.get_num_interop_threads.return_value = 2
        with patch.dict(sys.modules, {"numpy": MagicMock(), "torch": torch}), \
                patch.object(poolcheck.Path, "is_dir", return_value=False):
            rows = list(poolcheck.control(8))
        self.assertEqual([r["phase"] for r in rows], [
            "entry", "numpy", "torch_import", "pass1_set_threads", "pass1_forward",
            "pass1_released", "pass2_entry", "pass2_set_threads", "pass2_forward", "pass2_released"])
        self.assertNotIn("intra", rows[2])
        self.assertEqual(rows[6], dict(phase="pass2_entry", intra=8, inter=2))
        self.assertEqual(torch.set_num_threads.call_args_list, [call(8), call(8)])
        self.assertEqual(torch.nn.Linear.call_count, 2)

    def test_main_and_union_are_not_interchangeable(self):
        task = MagicMock()
        task.name = "1"
        with patch.object(poolcheck.Path, "is_dir", return_value=True), \
                patch.object(poolcheck.Path, "iterdir", return_value=[task]), \
                patch.object(os, "sched_getaffinity", side_effect=[{3}, {3, 4}], create=True), \
                patch.object(poolcheck.subprocess, "check_output", return_value=b"[3]"):
            row = poolcheck.snapshot("test")
        self.assertEqual(row, dict(phase="test", main_cpus=1, threads=1, union_cpus=2,
                                   exec_cpus=1, exec_matches_main=True))

    def test_pbs_cannot_use_local_bypass(self):
        with patch.dict(os.environ, {"PBS_JOBID": "42.mock", "OMP_NUM_THREADS": "2"}), \
                patch.object(sys, "argv", ["poolcheck.py", "--local", "--cores", "2"]), \
                patch.object(poolcheck.nodeinfo, "snapshot", return_value={}), \
                patch.object(poolcheck, "control") as run, redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "Remove --local"):
                poolcheck.main()
            run.assert_not_called()
