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


class _QueueFixture(unittest.TestCase):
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

    def submission_reached_sync(self, *, listing_error="", state="", error=""):
        class ReachedSync(Exception):
            """Stop before project synchronization can change any files."""

        listing = ["qstat", "-u", "tester"]
        query = ["qstat", "-f", self.job_id]
        responses = [subprocess.CompletedProcess(listing, int(bool(listing_error)), "", listing_error)]
        if not listing_error:
            responses.append(subprocess.CompletedProcess(query, int(bool(error)), state, error))
        self.run.side_effect = responses
        before = self.job.read_bytes(), self.job.stat().st_mtime_ns
        with patch.object(project_console, "sync", side_effect=ReachedSync) as sync:
            try:
                project_console.submit(self.root)
            except ReachedSync:
                sync.assert_called_once_with(self.root, submission_locked=True)
            except ValueError as exc:
                sync.assert_not_called()
                if listing_error:
                    expected = f"调度服务无法核实，暂不提交，防止重复作业：{listing_error.strip()}"
                elif error:
                    expected = f"无法确认旧作业状态，暂不提交：{self.job_id}"
                else:
                    expected = f"已有作业活动中，拒绝重复提交：{self.job_id}"
                self.assertEqual(str(exc), expected)
            else:
                self.fail("Submission returned without rejecting the job or reaching sync")
        self.assertEqual((self.job.read_bytes(), self.job.stat().st_mtime_ns), before)
        # Any additional command, including the submit.sh wrapper, fails this check.
        self.assertEqual([call.args for call in self.run.call_args_list],
                         [(response.args,) for response in responses])
        return sync.called


class QueueGuardTests(_QueueFixture):
    def assert_submission_blocked(self, **kwargs):
        self.assertFalse(self.submission_reached_sync(**kwargs), "Submission reached sync")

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


# expectedFailure also masks unrelated errors in the test body. Keep calls
# and safety checks in setUp. Remove each decorator when its parser is fixed.
class MixedSubmissionTests(_QueueFixture):
    def setUp(self):
        super().setUp()
        self.reached_sync = self.submission_reached_sync(error=self.mixed_error)

    @unittest.expectedFailure
    def test_mixed_qstat_error_must_block_resubmission(self):
        self.assertFalse(self.reached_sync, "Mixed qstat error allowed submission to reach sync")


class MixedRuntimeStateTests(_QueueFixture):
    def setUp(self):
        super().setUp()
        query = ["qstat", "-f", self.job_id]
        self.run.return_value = subprocess.CompletedProcess(query, 1, "", self.mixed_error)
        self.state = nmrflow._pbs_job_state(self.job_id)
        self.assertEqual([call.args for call in self.run.call_args_list], [(query,)])
        if self.state is not None:
            self.assertIs(type(self.state), str)
            self.assertEqual(self.state, "finished", "Unrecognized mixed-error outcome")

    @unittest.expectedFailure
    def test_mixed_qstat_error_must_leave_runtime_state_unknown(self):
        self.assertIsNone(self.state)


if __name__ == "__main__":
    unittest.main()
