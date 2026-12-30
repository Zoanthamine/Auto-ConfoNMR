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
import workflow_lock as gates
import workflow_cli
from approved_worker import accept_batch
from test_pbs_submission import site_config
import workflow_execution as execution
import progress_status
import project_console
from protocol_options import apply_choices


class AmbiguousRecords(unittest.TestCase):
    def test_linked_record_blocks_even_when_contents_look_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "owner.json"
            path.write_text('{"pid":1}', encoding="utf8")
            record = Path(tmp) / "SUBMISSION.json"
            record.hardlink_to(path)
            self.assertIsNone(gates._guard_owner(path))
            with self.assertRaises(ValueError):
                project_console.job_record_exists(record)
            if os.name == "posix":
                record.unlink()
                record.symlink_to("absent")
                with self.assertRaises(ValueError):
                    project_console.job_record_exists(record)

    def test_wrong_gate_and_duplicate_keys_never_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "owner.json"
            for raw in ('{"guard_name":"other"}', '{"pid":1,"pid":2}'):
                path.write_text(raw, encoding="utf8")
                self.assertIsNone(gates._guard_owner(path))

    def test_conflicting_identifiers_prevent_sync(self):
        for filename, raw in (("SUBMISSION.json", '{"job_id":"9.test","job_id":"42.test"}'),
                              ("提交记录.json", '[{"job_id":"9.test","job_id":"42.test"}]'),
                              ("SUBMISSION.json", '{"job_id":"9.TEST.example"}')):
            with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "run") as query:
                (Path(tmp) / filename).write_text(raw, encoding="utf8")
                query.return_value = subprocess.CompletedProcess([], 0, "9.test job me 00:00 R workq", "")
                with self.assertRaises(ValueError):
                    project_console.queue_guard(Path(tmp))
                query.assert_called_once()


class AllocationTests(unittest.TestCase):
    """Run the CLI parser, validation, allocation gate and real candidate lock."""

    # MemAvailable is in KiB. The job asks for 12 GiB plus 4 GiB of headroom.
    threshold = (12 + 4) * 1024 * 1024

    def setUp(self):
        # Match the launcher's canonical directory even when TEMP is a Windows alias.
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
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

        self.enterContext(patch.object(execution, "_memory", side_effect=self.meminfo.read_text))
        self.enterContext(patch.object(execution.socket, "gethostname", return_value="node1"))
        self.enterContext(patch.object(execution.getpass, "getuser", return_value="operator"))
        self.enterContext(patch.object(execution, "_effective_user", return_value="operator"))
        self.reply = ("Job Id: 42.lab\n    job_state = R\n    Job_Owner = operator@submit\n"
                      "    queue = pub_cpu\n    exec_host = node1/0*4\n")
        self.query = self.enterContext(patch("subprocess.run", return_value=subprocess.CompletedProcess(
            [], 0, self.reply, "")))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("real process")))
        self.enterContext(patch.dict(os.environ, PBS_JOBID="42.lab",
                                     PBS_NODEFILE=str(self.nodes), NCPUS="8", clear=True))
        workflow = self.root / "workflow"
        (workflow / "config").mkdir(parents=True)
        (workflow / "config/cluster.json").write_text(json.dumps(site_config(self.root)))
        (workflow / "run_nmr.pbs").touch()
        (self.root / "project.ini").touch()
        os.environ.update(JOB_CONFIG=str(job), PBS_O_WORKDIR=str(self.root), NMR_PROJECT_DIR=str(self.root))
        self.enterContext(patch.object(nmrflow, "ROOT", workflow))
        accept_batch(job, cfg, "A")
        self.enterContext(patch.object(sys, "argv", [
            "nmrflow.py", "run", str(job), "--candidate", "A",
        ]))
        self.run_candidate = self.enterContext(patch.object(nmrflow, "run_candidate"))

    def set_memory(self, available):
        self.meminfo.write_text(f"MemAvailable: {available} kB\n", encoding="ascii")

    def assert_rejected(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            workflow_cli.main()
        self.run_candidate.assert_not_called()

    def test_four_slots_on_one_node_and_one_kib_above_reserve(self):
        with contextlib.redirect_stdout(io.StringIO()):
            workflow_cli.main()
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
    conflicting_states = ("Job Id: 42.test\n    Job_Name = demo\n"
                          "\tjob_state = R\n    job_state = F\n")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.job = self.root / "job.json"
        self.job.write_bytes(b'{"preserve": true}\n')
        (self.root / "SUBMISSION.json").write_text(
            json.dumps({"job_id": self.job_id}), encoding="utf-8"
        )
        self.enterContext(patch.object(project_console.getpass, "getuser", return_value="tester"))
        self.enterContext(patch.object(gates.shutil, "which", return_value="qstat"))
        # Both entry points use subprocess.run. No real scheduler is needed.
        self.run = self.enterContext(patch.object(subprocess, "run"))

    def submission_reached_sync(self, *, listing_error="", rc=0, stdout="", stderr="",
                                reason="无法确认旧作业状态，暂不提交"):
        class ReachedSync(Exception):
            """Stop before project synchronization can change any files."""

        listing = ["qstat", "-u", "tester"]
        query = ["qstat", "-f", self.job_id]
        responses = [subprocess.CompletedProcess(listing, int(bool(listing_error)), "", listing_error)]
        if not listing_error:
            responses.append(subprocess.CompletedProcess(query, rc, stdout, stderr))
        self.run.reset_mock()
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
                else:
                    expected = f"{reason}：{self.job_id}"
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
        for state in ("R", "Q"):
            with self.subTest(state=state):
                self.assert_submission_blocked(stdout=f"    job_state = {state}\n",
                                               reason="已有作业活动中，拒绝重复提交")

    def test_confirmed_finished_job_clears_queue_guard(self):
        for rc, out, err in ((0, "job_state = F", ""), (0, "job_state = C", ""),
                             (1, "", "Unknown Job Id 42.test"), (1, "Invalid Job Id 42.test", "")):
            with self.subTest(stdout=out, stderr=err):
                self.assertTrue(self.submission_reached_sync(rc=rc, stdout=out, stderr=err))

    def test_queue_listing_outage_blocks_submit_before_sync(self):
        self.assert_submission_blocked(listing_error="qstat: cannot connect to server")

    def test_job_query_outage_blocks_submit_before_sync(self):
        self.assert_submission_blocked(rc=1, stderr="qstat: cannot connect to server")

    def test_conflicting_replies_stop_before_sync(self):
        self.assert_submission_blocked(stdout=self.conflicting_states)
        missing, outage = self.mixed_error.splitlines()
        for rc, out, err in ((1, f"{outage}\n{missing}", ""), (1, missing, outage),
                             (1, "Unauthorized", missing), (0, "job_state = F", outage),
                             (1, "job_state = C", ""), (0, "", "")):
            with self.subTest(rc=rc, stdout=out, stderr=err):
                self.assert_submission_blocked(rc=rc, stdout=out, stderr=err)

    def test_query_exceptions_stop_before_sync(self):
        listing = ["qstat", "-u", "tester"]
        query = ["qstat", "-f", self.job_id]
        for cmd in (listing, query):
            for failure in (OSError(), subprocess.TimeoutExpired(cmd, 15)):
                with self.subTest(cmd=cmd, error=type(failure).__name__):
                    self.run.reset_mock()
                    before = [] if cmd == listing else [subprocess.CompletedProcess(listing, 0, "", "")]
                    self.run.side_effect = before + [failure]
                    with patch.object(project_console, "sync") as sync:
                        with self.assertRaises(type(failure)) as caught:
                            project_console.submit(self.root)
                        self.assertIs(caught.exception, failure)
                        self.assertTrue(all(c.kwargs["timeout"] == 15 for c in self.run.call_args_list))
                        sync.assert_not_called()
                    self.assertEqual([c.args for c in self.run.call_args_list],
                                     [(p.args,) for p in before] + [(cmd,)])

    def test_listing_blocks_on_diagnostics_or_our_active_job_even_at_exit_zero(self):
        for out, err in (("", self.mixed_error), ("qstat: cannot connect", ""),
                         ("42.test demo user 00:00 R workq", "")):
            with self.subTest(out=out, err=err), patch.object(project_console, "sync") as sync:
                self.run.reset_mock()
                self.run.return_value = subprocess.CompletedProcess([], 0, out, err)
                with self.assertRaisesRegex(ValueError, "调度服务无法核实|已有作业活动中"):
                    project_console.submit(self.root)
                sync.assert_not_called()
                self.run.assert_called_once_with(["qstat", "-u", "tester"], capture_output=True,
                                                 text=True, timeout=15)

    def test_no_unqualified_or_malformed_job_arguments(self):
        for job in ("42", "bad-id", "-x", "", None):
            with self.subTest(job=job), patch.object(project_console, "sync") as sync:
                (self.root / "SUBMISSION.json").write_text(json.dumps({"job_id": job}))
                self.run.reset_mock()
                self.run.return_value = subprocess.CompletedProcess([], 0, "", "")
                with self.assertRaisesRegex(ValueError, "无法确认旧作业状态"):
                    project_console.submit(self.root)
                self.assertIsNone(gates._pbs_job_state(job))
                sync.assert_not_called()
                self.assertEqual([c.args[0] for c in self.run.call_args_list], [["qstat", "-u", "tester"]])

    def test_missing_id_and_unconfirmed_status_cannot_authorize_recovery(self):
        self.assert_submission_blocked(rc=1, stderr="qstat: Invalid Job Id")
        for rc, out, err, expected in (
            (1, "", self.mixed_error, "状态无法核实"),
            (0, self.conflicting_states, "", "状态无法核实"),
            (1, "", "qstat: Invalid Job Id", "状态无法核实"),
            (1, "", "qstat: Unknown Job Id 42.test", "已不在调度器记录中"),
            (0, "    job_state = R", "", "job_state = R"),
        ):
            with self.subTest(out=out, err=err):
                self.run.side_effect = None
                self.run.return_value = subprocess.CompletedProcess([], rc, out, err)
                self.assertIn(expected, progress_status.queue_text(self.root))
                self.run.assert_called_with(["qstat", "-f", self.job_id], capture_output=True,
                                            text=True, timeout=15)

    def test_compare_stops_before_sync_on_mixed_error(self):
        listing = ["qstat", "-u", "tester"]
        query = ["qstat", "-f", self.job_id]
        self.run.side_effect = [subprocess.CompletedProcess(listing, 0, "", ""),
                                subprocess.CompletedProcess(query, 1, "", self.mixed_error)]
        with patch.object(project_console, "sync", side_effect=AssertionError("compare reached sync")) as sync:
            with self.assertRaises(ValueError) as caught:
                project_console.compare(self.root)
            self.assertEqual(str(caught.exception), f"无法确认旧作业状态，暂不提交：{self.job_id}")
            sync.assert_not_called()
        self.assertEqual([c.args for c in self.run.call_args_list], [(listing,), (query,)])

    def test_job_query_outage_leaves_runtime_state_unknown(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "cannot connect")
        self.assertIsNone(gates._pbs_job_state(self.job_id))
        self.assertEqual([call.args for call in self.run.call_args_list], [(["qstat", "-f", self.job_id],)])


class MixedSubmissionTests(_QueueFixture):
    def test_mixed_qstat_error_must_block_resubmission(self):
        self.assertFalse(self.submission_reached_sync(rc=1, stderr=self.mixed_error),
                         "Mixed qstat error allowed submission to reach sync")


class RuntimeQueryTests(_QueueFixture):
    def test_runtime_queries_the_recorded_server_and_preserves_an_override(self):
        query = ["qstat", "-f", self.job_id]
        for rc, out, err, expected in (
            (0, "job_state = R", "", "running"), (0, "job_state = Q", "", "running"),
            (0, "job_state = C", "", "finished"), (0, "job_state = F", "", "finished"),
            (1, "", "qstat: Unknown Job Id 42.test", "finished"),
            (1, "qstat: Invalid Job Id 42.test", "Unauthorized", None),
            (0, "job_state = F", "cannot connect", None), (0, "", "", None),
        ):
            with self.subTest(rc=rc, stdout=out, stderr=err), patch.dict(os.environ):
                os.environ.pop("PBS_SERVER", None)
                if rc:
                    os.environ["PBS_SERVER"] = "override"
                self.run.reset_mock()
                self.run.return_value = subprocess.CompletedProcess(query, rc, out, err)
                self.assertEqual(gates._pbs_job_state(self.job_id), expected)
                self.assertEqual([call.args for call in self.run.call_args_list], [(query,)])
                options = self.run.call_args.kwargs
                self.assertEqual(options["timeout"], 15)
                self.assertEqual(options["env"]["PBS_SERVER"], "override" if rc else "test")

    def test_unavailable_scheduler_cannot_prove_a_job_finished(self):
        self.assertIsNone(gates._pbs_job_state(None))
        with (patch.object(gates.shutil, "which", return_value=None),
              patch.object(Path, "is_file", return_value=False)):
            self.assertIsNone(gates._pbs_job_state(self.job_id))
        self.run.assert_not_called()
        query = ["qstat", "-f", self.job_id]
        for failure in (OSError(), subprocess.TimeoutExpired(query, 15)):
            with self.subTest(error=type(failure).__name__):
                self.run.reset_mock()
                self.run.side_effect = failure
                self.assertIsNone(gates._pbs_job_state(self.job_id))
                self.assertEqual([call.args for call in self.run.call_args_list], [(query,)])


class RemoteGuardTests(_QueueFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(gates.socket, "gethostname", return_value="local.test"))
        self.output = self.root / "运行日志" / "提交互斥"
        self.guard = self.output / ".workflow.guard"
        self.guard.mkdir(parents=True)
        self.owner = dict(pid=87, host="remote.test", pbs_job_id=self.job_id, token="original")
        self.record = self.guard / "owner.json"
        self.original = json.dumps(self.owner).encode("utf-8")
        self.record.write_bytes(self.original)
        self.query = ["qstat", "-f", self.job_id]
        self.run.return_value = subprocess.CompletedProcess(self.query, 1, "", self.mixed_error)

    def assert_guard_preserved(self, queries):
        self.assertEqual([call.args for call in self.run.call_args_list], [(self.query,)] * queries)
        self.assertEqual(self.record.read_bytes(), self.original)
        self.assertEqual(list(self.output.iterdir()), [self.guard])

    def test_unreadable_or_malformed_owner_blocks_automatic_and_ordinary_unlock(self):
        bad = [b"{", b"[]", b"{}", b"\xff", None]
        for changes in (dict(pid=0), dict(pid=True), dict(host=""), dict(token=None),
                        dict(pbs_job_id="-f"), dict(pbs_job_id="42")):
            bad.append(json.dumps(dict(self.owner, **changes)).encode("utf-8"))
        for raw in bad:
            with self.subTest(raw=raw):
                if raw is None:
                    self.record.unlink(missing_ok=True)
                else:
                    self.record.write_bytes(raw)
                self.assertIsNone(gates.reclaim_stale_guard(self.guard))
                with self.assertRaisesRegex(ValueError, "ownership is unclear"):
                    gates.unlock_project(self.output)
                self.assertTrue(self.guard.is_dir())
                self.assertEqual(self.record.read_bytes() if self.record.exists() else None, raw)
                self.run.assert_not_called()

    def test_owner_changed_during_query_is_not_removed(self):
        replacement = json.dumps(dict(self.owner, token="replacement")).encode("utf-8")

        def reply(command, **kwargs):
            self.record.write_bytes(replacement)
            return subprocess.CompletedProcess(command, 0, "job_state = F", "")

        self.run.side_effect = reply
        with self.assertRaisesRegex(ValueError, "ownership is unclear"):
            gates.unlock_project(self.output)
        self.assertEqual(self.record.read_bytes(), replacement)
        self.assertEqual(list(self.output.iterdir()), [self.guard])

    def test_mixed_error_prevents_automatic_reclamation(self):
        self.assertFalse(gates.guard_is_stale(self.owner))
        self.assertIsNone(gates.reclaim_stale_guard(self.guard))
        self.assert_guard_preserved(2)

    def test_conflicting_states_preserve_the_remote_lock(self):
        self.run.return_value = subprocess.CompletedProcess(self.query, 0, self.conflicting_states, "")
        self.assertIsNone(gates._pbs_job_state(self.job_id))
        self.assertIsNone(gates.reclaim_stale_guard(self.guard))
        with self.assertRaisesRegex(ValueError, "Workflow gate is still owned"):
            gates.unlock_project(self.output)
        self.assert_guard_preserved(3)

    def test_mixed_error_prevents_unforced_unlock(self):
        with self.assertRaisesRegex(ValueError, "Workflow gate is still owned"):
            gates.unlock_project(self.output)
        self.assert_guard_preserved(1)

    def test_remote_submission_lock_blocks_before_queue_listing(self):
        with patch.object(project_console, "submit_once") as submit_once:
            with self.assertRaisesRegex(ValueError, "Another workflow/postprocessor"):
                project_console.submit(self.root)
            submit_once.assert_not_called()
        self.assert_guard_preserved(1)

    def test_finished_remote_job_allows_reclamation(self):
        self.run.return_value = subprocess.CompletedProcess(self.query, 0, "job_state = F\n", "")
        self.assertEqual(gates.reclaim_stale_guard(self.guard), self.owner)
        self.assertEqual([call.args for call in self.run.call_args_list], [(self.query,)])
        self.assertEqual(list(self.output.iterdir()), [])

    def test_local_owner_uses_pid_instead_of_qstat(self):
        with patch.object(gates, "_process_alive", return_value=False) as alive:
            self.assertTrue(gates.guard_is_stale(dict(self.owner, host="local.test")))
            alive.assert_called_once_with(self.owner["pid"])
        self.run.assert_not_called()


class MixedRuntimeStateTests(_QueueFixture):
    def test_mixed_qstat_error_must_leave_runtime_state_unknown(self):
        query = ["qstat", "-f", self.job_id]
        self.run.return_value = subprocess.CompletedProcess(query, 1, "", self.mixed_error)
        self.assertIsNone(gates._pbs_job_state(self.job_id))
        self.assertEqual([call.args for call in self.run.call_args_list], [(query,)])


if __name__ == "__main__":
    unittest.main()
