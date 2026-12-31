"""B17/A06. No external commands. Replay the actual gate, intent and recovery code."""
import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import cluster_config
import nmrflow
import pbs_receipts as receipts
import pbs_scheduler as adapter
import progress_status
import project_console as console
import test_pbs_submission as legacy


def files(project):
    return {p.relative_to(project): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in project.rglob("*")}


class SchedulerContract(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.job = self.project / "job.json"
        self.tsv = self.project / receipts.TSV
        self.config = self.project / "workflow/config/cluster.json"
        self.config.parent.mkdir(parents=True)
        self.site = legacy.site_config(self.project)
        self.config.write_text(json.dumps(self.site), encoding="utf8")
        self.cfg = json.loads((legacy.ROOT / "job.example.json").read_bytes())
        self.cfg.update(output="results", candidates=[dict(id=c, input=c + ".xyz") for c in "ABCDE"])
        self.job.write_text(json.dumps(self.cfg), encoding="utf8")
        self.enterContext(patch.object(console.getpass, "getuser", return_value="operator"))
        self.enterContext(patch.object(console, "sync", return_value=(self.job, self.cfg, None)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.run = self.enterContext(patch.object(subprocess, "run", side_effect=self.command))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("process")))
        self.jobs = []
        self.canceled = []
        self.loss = None
        self.retry_race = False
        self.user = "operator"

    def test_expired_torque_job_respects_the_live_roster_and_never_dispatches(self):
        self.site["scheduler"]["torque_execution_queues"] = ["execution"]
        self.config.write_text(json.dumps(self.site), encoding="utf8")
        self.append("42.test")
        before = files(self.project)
        gone = subprocess.CompletedProcess([], 153, "", "qstat: Unknown Job Id Error 42.test\n")
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "", ""), gone]
        adapter.guard(self.project)
        self.assertEqual([c.args[0] for c in self.run.call_args_list],
                         [["qstat", "-u", "operator"], ["qstat", "-f", "-1", "42.test"]])
        self.run.reset_mock()
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "42.test n operator 00:00 R q\n", "")]
        with self.assertRaisesRegex(ValueError, "已有作业活动中"):
            adapter.guard(self.project)
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.run.call_args.args[0], ["qstat", "-u", "operator"])
        self.assertEqual(files(self.project), before)

    def test_torque_server_rejected_before_intent(self):
        self.site["scheduler"]["torque_execution_queues"] = ["execution"]
        self.config.write_text(json.dumps(self.site), encoding="utf8")
        with patch.dict("os.environ", PBS_SERVER="server,other=1"):
            with self.assertRaisesRegex(ValueError, "Invalid Torque server"):
                adapter.plan(self.project, self.cfg, ["A"], 1, {})
        self.assertFalse((self.project / receipts.JOURNAL).exists())
        self.run.assert_not_called()

    def append(self, job):
        with self.tsv.open("a", encoding="utf8") as stream:
            stream.write(f"timestamp\t{job}\t{self.job}\n")

    def command(self, cmd, **kwargs):
        def reply(out="", rc=0, err=""):
            return subprocess.CompletedProcess(cmd, rc, out, err)

        if cmd == ["qstat", "-u", "operator"]:
            return reply()
        if cmd[:2] == ["qstat", "-f"]:
            self.assertEqual(kwargs, dict(capture_output=True, text=True, timeout=15))
            if self.cancelling:
                return reply(f"Job Id: {cmd[2]}\n    Job_Owner = {self.user}@host\n"
                             "    queue = pub_cpu\n    job_state = R\n")
            return reply("job_state = F\n")
        if cmd[0] == "qdel":
            self.canceled.append(cmd)
            return reply()
        self.assertEqual(cmd[:3], ["bash", str(console.ROOT / "submit.sh"), str(self.job)])
        self.assertEqual(kwargs["cwd"], str(self.project))
        ((request, i),) = receipts.load(self.project).pending()
        self.assertEqual(cmd[3], ":".join(request["groups"][i]))
        self.assertEqual(len(kwargs["input"].strip()), 64)
        if self.retry_race:
            self.retry_race = False
            with self.assertRaisesRegex(ValueError, "Another workflow"):
                console.submit(self.project, 2, confirmation=request)
        if self.loss == "reject" and not self.jobs:
            return reply("", 78, "PBS: confirmed rejection\n")
        self.jobs.append(cmd[3])
        job = f"{len(self.jobs)}.test"
        if i == 1 and self.loss == "timeout":
            raise subprocess.TimeoutExpired(cmd, 30)
        if i == 1 and self.loss == "before-tsv":
            return reply("", 1, "broken pipe")
        self.append(job)
        if i == 1 and self.loss == "after-tsv":
            raise ConnectionError("reply lost")
        return reply(f"Submitted {job}. Monitor with qstat -f {job}\n")

    cancelling = False

    def review(self, request, number, finding, *, job=None, change=None):
        proof = dict(request=request["request"], batch=number, owner=request["owner"],
                     candidates=request["groups"][number-1], finding=finding, job_id=job,
                     reference="ticket-137", administrator="site-admin")
        proof.update(change or {})
        console.reconcile(self.project, request["request"], number, finding, "ticket-137",
                          job=job, authority=lambda *_: proof)

    def test_three_sources_and_tsv_only_query_once_without_writes(self):
        self.assertIn("尚无", progress_status.queue_text(self.project))
        self.run.assert_not_called()
        self.append("99.test")
        for name in (None, receipts.LEGACY, receipts.HISTORY):
            if name:
                row = {"job_id": "99.test"}
                (self.project / name).write_text(json.dumps(row if name == receipts.LEGACY else [row]))
            self.run.reset_mock()
            before = files(self.project)
            text = progress_status.queue_text(str(self.project))
            self.assertIn("99.test", text)
            self.assertIn(receipts.TSV, text)
            self.assertEqual(files(self.project), before)
            self.run.assert_called_once_with(["qstat", "-f", "99.test"], capture_output=True, text=True, timeout=15)
        self.run.reset_mock()
        console.queue_guard(self.project)
        self.assertEqual([call.args[0] for call in self.run.call_args_list],
                         [["qstat", "-u", "operator"], ["qstat", "-f", "99.test"]])
        self.assertEqual(files(self.project), before)

    def test_missing_failed_and_conflicting_status_never_imply_completion(self):
        path = self.project / receipts.LEGACY
        path.write_text('{"job_id":"4.old"}')
        self.run.side_effect = OSError("no scheduler")
        self.assertIn("暂不可用", adapter.observe(self.project))
        self.run.side_effect = lambda *_a, **_k: subprocess.CompletedProcess([], 1, "", "Unknown Job Id 4.old")
        self.assertIn("已不在调度器记录", adapter.observe(self.project))
        self.assertIn(receipts.LEGACY, adapter.observe(self.project, offline=True))
        self.run.side_effect = self.command
        (self.project / receipts.HISTORY).write_text('[{"job_id":"4.old","candidates":["B"]}]')
        path.write_text('{"job_id":"4.old","candidates":["A"]}')
        self.assertIn("冲突", adapter.observe(self.project))
        with self.assertRaisesRegex(ValueError, "冲突"):
            console.submit(self.project)
        self.assertFalse(self.jobs)

    def test_same_plan_race_and_duplicate_across_both_entries(self):
        # A pre-migration single-job receipt remains a separate historical
        # record when this adapter appends its first versioned request.
        (self.project / receipts.LEGACY).write_text('{"job_id":"41.old"}')
        before = files(self.project)
        plan = console.preview_submission(self.project, 2)
        self.assertEqual(plan, adapter.plan(self.project, self.cfg, list("ABCDE"), 2,
                                            nmrflow.calculation_config(self.cfg)))
        self.assertEqual(files(self.project), before)
        self.assertEqual(plan["groups"], [["A", "B"], ["C", "D"], ["E"]])
        self.assertEqual(plan["scheduler"], cluster_config.scheduler_arguments(self.site, self.cfg))
        self.run.assert_not_called()
        self.retry_race = True
        console.submit(self.project, 2, confirmation=plan)
        for confirmation in (None, plan):
            with self.assertRaisesRegex(ValueError, "已受理"):
                console.submit(self.project, 2, confirmation=confirmation)
        self.assertEqual(self.jobs, ["A:B", "C:D", "E"])
        self.assertEqual(len(receipts.load(self.project).requests), 1)
        self.assertIn("41.old", adapter.observe(self.project, offline=True))

    def test_unknown_blocks_and_operator_resolves_acceptance_before_reconfirm(self):
        self.loss = "timeout"
        plan = console.preview_submission(self.project, 2)
        with self.assertRaises(subprocess.TimeoutExpired):
            console.submit(self.project, 2, confirmation=plan)
        self.assertEqual(self.jobs, ["A:B", "C:D"])
        text = adapter.observe(self.project, offline=True)
        for label in ("A/B 已受理", "C/D 待核实", "E 未发送"):
            self.assertIn(label, text)
        before = self.tsv.read_bytes()
        console.reconcile(self.project, plan["request"], 2, "unknown", "awaiting site")
        with self.assertRaisesRegex(ValueError, "受信"):
            console.reconcile(self.project, plan["request"], 2, "rejected", "unverified note")
        for change in (dict(owner={}), dict(batch=1), dict(candidates=["A"]), dict(administrator="")):
            with self.assertRaisesRegex(ValueError, "依据不匹配"):
                self.review(plan, 2, "rejected", change=change)
        with self.assertRaisesRegex(ValueError, "待核实"):
            console.submit(self.project, 2)
        self.review(plan, 2, "accepted", job="2.test")
        self.assertEqual(self.tsv.read_bytes(), before)
        self.assertEqual(len(self.jobs), 2)
        recovered = receipts.load(self.project).requests[0]["batches"][1]["events"][-1]
        self.assertEqual((recovered["administrator"], recovered["operator"], recovered["note"]),
                         ("site-admin", "operator", "ticket-137"))
        self.assertTrue(recovered["time"])
        with self.assertRaisesRegex(ValueError, "重新确认"):
            console.submit(self.project, 2, confirmation=plan)
        new = console.preview_submission(self.project, 2)
        self.assertEqual(new["groups"], [["E"]])
        console.submit(self.project, 2, confirmation=new)
        self.assertEqual(self.jobs, ["A:B", "C:D", "E"])

    def test_only_tsv_written_does_not_allow_a_false_negative(self):
        self.loss = "after-tsv"
        plan = console.preview_submission(self.project, 2)
        with self.assertRaises(ConnectionError):
            console.submit(self.project, 2)
        original = self.tsv.read_bytes()
        self.assertFalse((self.project / receipts.HISTORY).exists())
        self.assertIn("2.test", progress_status.queue_text(self.project))
        with self.assertRaisesRegex(ValueError, "待核实"):
            console.submit(self.project, 2)
        with self.assertRaisesRegex(ValueError, "TSV"):
            self.review(plan, 2, "rejected")
        self.review(plan, 2, "accepted", job="2.test")
        self.assertEqual(self.tsv.read_bytes(), original)
        self.assertEqual(len(self.jobs), 2)
        self.tsv.write_bytes(original.replace(b"2.test", b"9.test"))
        with self.assertRaisesRegex(ValueError, "冲突"):
            console.submit(self.project, 2)
        self.assertEqual(len(self.jobs), 2)

    def test_pre_tsv_exit_and_damaged_or_missing_intent_block_resubmission(self):
        self.loss = "before-tsv"
        with self.assertRaisesRegex(ValueError, "检查或提交"):
            console.submit(self.project, 2)
        journal = self.project / receipts.JOURNAL
        original = journal.read_bytes()
        previous = receipts.load(self.project).requests
        previous[0]["batches"][1] = dict(events=[])
        marker = self.project / "运行日志" / receipts.claim_name(previous[0], 1)
        marker.write_bytes(b"claimed\n")
        receipts.persist(self.project, previous)
        with self.assertRaisesRegex(ValueError, "冲突"):
            console.submit(self.project, 2)
        journal.write_bytes(original)
        for data in (journal.read_bytes(), b"{}", b"bad", None):
            if data is None:
                journal.unlink()
            else:
                journal.write_bytes(data)
            with self.assertRaises(ValueError):
                console.submit(self.project, 2)
        self.assertEqual(self.jobs, ["A:B", "C:D"])

    def test_negative_finding_requires_a_new_confirmation_and_no_auto_retry(self):
        self.loss = "reject"
        plan = console.preview_submission(self.project, 2)
        with self.assertRaisesRegex(ValueError, "检查或提交"):
            console.submit(self.project, 2)
        self.assertIn("明确拒绝", adapter.observe(self.project, offline=True))
        self.assertEqual(self.jobs, [])
        with self.assertRaisesRegex(ValueError, "重新确认"):
            console.submit(self.project, 2, confirmation=plan)
        self.loss = None
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "", ""), OSError("channel closed")]
        with self.assertRaises(OSError):
            console.submit(self.project, 2)
        self.run.side_effect = self.command
        lost = receipts.load(self.project).requests[-1]
        self.review(lost, 1, "rejected")
        self.assertEqual(self.jobs, [])
        console.submit(self.project, 2, confirmation=console.preview_submission(self.project, 2))
        self.assertEqual(self.jobs, ["A:B", "C:D", "E"])

    def test_real_gate_on_foreign_owner_is_never_reclaimed_even_if_finished(self):
        gate = self.project / "运行日志/提交互斥/.workflow.guard"
        gate.mkdir(parents=True)
        (gate / "owner.json").write_text(json.dumps(dict(host="other", pid=9, token="original", pbs_job_id="4.test")))
        before = files(self.project)
        with self.assertRaisesRegex(ValueError, "Another workflow"):
            console.submit(self.project)
        self.assertEqual(files(self.project), before)
        self.assertEqual(self.jobs, [])

    def test_routed_cancel_requires_unique_origin_after_dispatch(self):
        import pbs_qstat
        plan = console.preview_submission(self.project, 2)
        console.submit(self.project, 2)
        args = (self.project, plan["request"], 1, "1.test", ["A", "B"])
        base = "Job Id: 1.test\n    Job_Owner = operator@host\n    queue = pub_cpu\n    job_state = R\n"
        dest = base.replace("pub_cpu", "workers") + "    Variable_List = PBS_O_QUEUE=pub_cpu"
        with patch("pbs_scheduler.torque_queues", return_value=("workers",)), patch("pbs_scheduler.query_job") as query:
            for record in (base, dest + ",\n        PBS_O_QUEUE=other", dest + ",PBS_O_QUEUE=pub_cpu"):
                query.return_value = pbs_qstat.JobState.ACTIVE, subprocess.CompletedProcess([], 0, record, "")
                with self.assertRaises(ValueError):
                    console.cancel_batch(*args)
            self.assertFalse(self.canceled)
            query.return_value = pbs_qstat.JobState.ACTIVE, subprocess.CompletedProcess([], 0, base.replace("= R", "= Q"), "")
            console.cancel_batch(*args)
            self.assertEqual(self.canceled, [["qdel", "1.test"]])

    def test_cancel_only_accepted_entire_batch_for_current_owner(self):
        plan = console.preview_submission(self.project, 2)
        console.submit(self.project, 2)
        self.cancelling = True
        args = (self.project, plan["request"], 1, "1.test")
        with self.assertRaisesRegex(ValueError, "整批候选"):
            console.cancel_batch(*args, ["A"])
        self.user = "other"
        with self.assertRaisesRegex(ValueError, "无法核实"):
            console.cancel_batch(*args, ["A", "B"])
        self.assertEqual(self.canceled, [])
        self.user = "operator"
        console.cancel_batch(*args, ["A", "B"])
        with self.assertRaisesRegex(ValueError, "重复申请"):
            console.cancel_batch(*args, ["A", "B"])
        self.assertEqual(self.canceled, [["qdel", "1.test"]])

    def test_template_restrictions_and_target_revalidation(self):
        other = deepcopy(self.site)
        other["scheduler"].update(queue="sim-cpu", node_resource="select=1:ncpus={cores}", extra_qsub_args=[])
        render = cluster_config.scheduler_arguments
        simulation = {"pbs-sim-v1": ("sim-cpu", ("select=1:ncpus={cores}",))}
        with self.assertRaisesRegex(ValueError, "Unregistered"):
            render(other, self.cfg, profile="pbs-sim-v1")
        with patch.dict(cluster_config._PROFILES, simulation):
            self.assertEqual(render(other, self.cfg, profile="pbs-sim-v1")[1], "sim-cpu")
        with self.assertRaisesRegex(ValueError, "Unregistered"):
            render(other, self.cfg, profile="unknown")
        with self.assertRaisesRegex(ValueError, "registered profile"):
            render(other, self.cfg)
        for overrides in (["-V"], ["-A", "-q"], ["-W", "depend=after:1"], ["-l", "nodes=2"]):
            bad = deepcopy(self.site)
            bad["scheduler"]["extra_qsub_args"] = overrides
            with self.assertRaisesRegex(ValueError, "Unregistered"):
                render(bad, self.cfg)
        plan = console.preview_submission(self.project, 2)
        self.site["scheduler"]["walltime"] = "02:00:00"
        self.config.write_text(json.dumps(self.site))
        with self.assertRaisesRegex(ValueError, "重新确认"):
            console.submit(self.project, 2, confirmation=plan)
        self.config.unlink()
        with self.assertRaisesRegex(ValueError, "缺少集群配置"):
            console.submit(self.project, 2)
        self.assertEqual(self.jobs, [])
