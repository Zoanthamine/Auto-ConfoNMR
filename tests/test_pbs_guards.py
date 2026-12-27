"""Offline PBS allocation and submission safeguards (P00 T03)."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import nmrflow
import project_console
from protocol_options import apply_choices


class AllocationTests(unittest.TestCase):
    """Run the CLI parser, validation, allocation gate and real candidate lock."""

    # MemAvailable is in KiB. The job asks for 12 GiB plus 4 GiB of headroom.
    threshold = (12 + 4) * 1024 * 1024

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.nodes = self.root / "nodes"
        self.nodes.write_text("node1\n" * 4, encoding="ascii")
        self.meminfo = self.root / "meminfo"
        self.set_memory(self.threshold + 1)
        job = self.root / "job.json"
        cfg = json.loads((nmrflow.ROOT / "job.example.json").read_bytes())
        cfg.update(cores=4, memory_gb=12, orca_maxcore_mb=2048,
                   candidates=[{"id": "A", "input": "A.sdf"}])
        apply_choices(cfg)  # Materialize the V5 branches just as project creation does.
        job.write_text(json.dumps(cfg), encoding="utf-8")

        # Redirect just the Linux memory probe on both Windows and Linux.
        def local_path(name, *parts):
            return self.meminfo if name == "/proc/meminfo" else Path(name, *parts)

        self.enterContext(patch.object(nmrflow, "Path", local_path))
        self.enterContext(patch.dict(os.environ, PBS_JOBID="42.test",
                                     PBS_NODEFILE=str(self.nodes), NCPUS="8"))
        self.enterContext(patch.object(sys, "argv", [
            "nmrflow.py", "run", str(job), "--candidate", "A",
        ]))
        self.run_candidate = self.enterContext(patch.object(nmrflow, "run_candidate"))

    def set_memory(self, available):
        self.meminfo.write_text(f"MemAvailable: {available} kB\n", encoding="ascii")

    def assert_rejected(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            nmrflow.main()
        self.run_candidate.assert_not_called()

    def test_four_slots_on_one_node_and_one_kib_above_reserve(self):
        with contextlib.redirect_stdout(io.StringIO()):
            nmrflow.main()
        self.run_candidate.assert_called_once()
        self.assertEqual(self.run_candidate.call_args.args[0]["id"], "A")

    def test_missing_nodefile(self):
        self.nodes.unlink()
        self.assert_rejected("PBS_NODEFILE")

    def test_slots_cannot_span_nodes(self):
        self.nodes.write_text("node1\nnode1\nnode2\nnode2\n", encoding="ascii")
        self.assert_rejected("CPU slots on one node")

    def test_ncpus_cannot_inflate_two_actual_slots(self):
        self.nodes.write_text("node1\nnode1\n", encoding="ascii")
        self.assert_rejected("CPU slots on one node")

    def test_memory_equal_to_or_below_reserve_is_insufficient(self):
        for available in (self.threshold, self.threshold - 1):
            with self.subTest(available_kib=available):
                self.set_memory(available)
                self.assert_rejected("available memory")


class QueueGuardTests(unittest.TestCase):
    job_id = "42.test"
    mixed_error = "qstat: Unknown Job Id 42.test\nqstat: cannot connect to server"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.job = self.root / "job.json"
        self.job.write_bytes(b'{"preserve": true}\n')
        (self.root / "SUBMISSION.json").write_text(
            json.dumps({"job_id": self.job_id}), encoding="utf-8"
        )
        self.enterContext(patch.object(project_console.getpass, "getuser", return_value="tester"))
        self.enterContext(patch.object(nmrflow.shutil, "which", return_value="qstat"))
        # Both entry points use subprocess.run. No real scheduler is needed.
        self.run = self.enterContext(patch.object(subprocess, "run"))

    def assert_submission_blocked(self, *, listing_error="", state="", error=""):
        listing = ["qstat", "-u", "tester"]
        query = ["qstat", "-f", self.job_id]
        responses = [subprocess.CompletedProcess(listing, int(bool(listing_error)), "", listing_error)]
        if not listing_error:
            responses.append(subprocess.CompletedProcess(query, int(bool(error)), state, error))
        self.run.side_effect = responses
        before = self.job.read_bytes(), self.job.stat().st_mtime_ns
        with patch.object(project_console, "sync") as sync:
            sync.side_effect = AssertionError("Submission reached project synchronization")
            with self.assertRaises(ValueError):
                project_console.submit(self.root)
        sync.assert_not_called()
        self.assertEqual((self.job.read_bytes(), self.job.stat().st_mtime_ns), before)
        # Any additional command, including the submit.sh wrapper, fails this check.
        self.assertEqual([call.args[0] for call in self.run.call_args_list],
                         [response.args for response in responses])

    def test_active_job_blocks_submit_before_sync(self):
        self.assert_submission_blocked(state="    job_state = R\n")

    def test_confirmed_finished_job_clears_queue_guard(self):
        self.run.side_effect = [
            subprocess.CompletedProcess([], 0, "", ""),
            subprocess.CompletedProcess([], 0, "    job_state = F\n", ""),
        ]
        project_console.queue_guard(self.root)
        self.assertEqual(self.run.call_args.args[0], ["qstat", "-f", self.job_id])

    def test_queue_listing_outage_blocks_submit_before_sync(self):
        self.assert_submission_blocked(listing_error="qstat: cannot connect to server")

    def test_job_query_outage_blocks_submit_before_sync(self):
        self.assert_submission_blocked(error="qstat: cannot connect to server")

    def test_job_query_outage_leaves_runtime_state_unknown(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "cannot connect")
        self.assertIsNone(nmrflow._pbs_job_state(self.job_id))

    # Known V5 issue: a conflicting "Unknown Job" must not override an outage.
    # Remove each decorator when its respective parser handles this ambiguity.
    @unittest.expectedFailure
    def test_mixed_qstat_error_must_block_resubmission(self):
        self.assert_submission_blocked(error=self.mixed_error)

    @unittest.expectedFailure
    def test_mixed_qstat_error_must_leave_runtime_state_unknown(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, "", self.mixed_error)
        self.assertIsNone(nmrflow._pbs_job_state(self.job_id))


if __name__ == "__main__":
    unittest.main()
