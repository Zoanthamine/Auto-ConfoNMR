"""Exercise the frozen PBS submission scripts without a cluster or chemistry tools."""

import configparser
import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cluster_config
import nmrflow
import project_console


ROOT = Path(__file__).resolve().parents[1]


def site_config(root):
    return {
        "python": str(root / "bin/site-python"),
        "projects_root": str(root),
        "scratch_root": str(root / "scratch"),
        "resource_bundle": str(root / "bundle"),
        "software": {name: str(root / "absent" / name) for name in cluster_config.SOFTWARE},
        "modules": [],
        "path_prepend": [],
        "ld_library_path_prepend": [],
        "scheduler": {
            "type": "pbs",
            "queue": "pub_cpu",
            "walltime": "13:42:01",
            "node_resource": "nodes=1:ppn={cores}",
            "extra_qsub_args": ["-A", "nmr", "-W", "group_list=research"],
        },
    }


class SiteValidationTest(unittest.TestCase):
    def test_reject_queue_and_memory_overrides(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "cluster.json"
            config.write_text(json.dumps(site_config(root)), encoding="utf-8")
            self.assertEqual(cluster_config.load_site(config)["scheduler"]["queue"], "pub_cpu")
            for override in (
                {"queue": "other"},
                {"extra_qsub_args": ["-q", "other"]},
                {"extra_qsub_args": ["-qother"]},
                {"extra_qsub_args": ["-l", "mem=10gb"]},
                {"node_resource": "nodes=1:ppn={cores}:mem={memory_gb}gb"},
            ):
                with self.subTest(override=override):
                    site = site_config(root)
                    site["scheduler"].update(override)
                    config.write_text(json.dumps(site), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "^Use pub_cpu without PBS memory or queue overrides$"):
                        cluster_config.load_site(config)


def mark_complete(job, *ids):
    """Build minimal completion receipts for the real pending-candidate filter."""
    cfg = nmrflow.resolve_calculation_paths(json.loads(job.read_bytes()), job.parent)
    output = Path(cfg["output"])
    for cid in ids:
        run = output / cid
        nmrflow.save(run / "conformers.json", {})
        nmrflow.complete_candidate(run, {"config": cfg})
    return output


def ledger_jobs(ledger):
    return [row.split("\t")[1:] for row in ledger.read_text(encoding="utf-8").splitlines()]


def submission_snapshot(project):
    names = ("job.json", "project.ini", "提交记录.json", "SUBMISSION.json", "workflow/submissions.tsv")
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) if p.exists() else None
            for p in (project / name for name in names)}


class LedgerRecoveryTests(unittest.TestCase):
    """Exercise submit() and its real queue guard on both Windows and Linux."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.job = self.root / "job.json"
        self.record = self.root / "提交记录.json"
        self.ledger = self.root / "workflow" / "submissions.tsv"
        self.ledger.parent.mkdir()
        config = self.ledger.parent / "config/cluster.json"
        config.parent.mkdir()
        config.write_text(json.dumps(site_config(self.root)), encoding="utf-8")
        cfg = json.loads((ROOT / "job.example.json").read_bytes())
        cfg.update(output="results", candidates=[{"id": cid, "input": f"{cid}.xyz"} for cid in "ABC"])
        self.job.write_text(json.dumps(cfg), encoding="utf-8")
        self.listing = ["qstat", "-u", "tester"]
        self.wrapper = ["bash", str(ROOT / "submit.sh"), str(self.job)]
        self.enterContext(patch.object(project_console.getpass, "getuser", return_value="tester"))
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.sync = self.enterContext(patch.object(
            project_console, "sync", return_value=(self.job, cfg, None)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def append_job(self, job_id):
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(f"2026-01-01T00:00:00Z\t{job_id}\t{self.job}\n")

    def assert_retry_blocked(self, reason, *queries):
        before = submission_snapshot(self.root)
        self.sync.reset_mock()
        self.sync.side_effect = AssertionError("Retry reached sync before clearing the queue guard")
        self.run.reset_mock()
        answers = [subprocess.CompletedProcess(self.listing, 0, "", "")]
        for job_id, state in queries:
            cmd = ["qstat", "-f", job_id]
            if state is None:
                answers.append(subprocess.CompletedProcess(cmd, 1, "", "cannot connect to server"))
            elif state == "mixed":
                answers.append(subprocess.CompletedProcess(
                    cmd, 1, "qstat: Unauthorized\n", f"qstat: Unknown Job Id {job_id}\n"))
            else:
                answers.append(subprocess.CompletedProcess(cmd, 0, f"job_state = {state}\n", ""))
        self.run.side_effect = answers
        with self.assertRaises(ValueError) as caught:
            project_console.submit(self.root)
        # The last query must identify the blocking job, not just a similar ID.
        detail = queries[-1][0] if queries else str(self.ledger)
        self.assertEqual(str(caught.exception), f"{reason}：{detail}")
        self.sync.assert_not_called()
        self.assertEqual([call.args for call in self.run.call_args_list],
                         [(p.args,) for p in answers])
        self.assertEqual(submission_snapshot(self.root), before)

    def test_second_batch_failure_stops_later_batches_and_protects_first(self):
        # Model only the submit.sh boundary. The Linux test exercises its real TSV writer.
        def submit_batch(cmd, **kwargs):
            if cmd == self.listing:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd == self.wrapper + ["A"]:
                self.append_job("1.test")
                return subprocess.CompletedProcess(cmd, 0, "Submitted 1.test.\n", "")
            self.assertEqual(cmd, self.wrapper + ["B"])
            return subprocess.CompletedProcess(cmd, 1, "", "")

        self.run.side_effect = submit_batch
        with self.assertRaisesRegex(ValueError, "检查或提交未成功"):
            project_console.submit(self.root, batch_size=1)
        self.sync.assert_called_once_with(self.root, submission_locked=True)
        self.assertEqual([c.args[0] for c in self.run.call_args_list],
                         [self.listing, self.wrapper + ["A"], self.wrapper + ["B"]])
        self.assertFalse(self.record.exists())
        self.assertFalse((self.root / "SUBMISSION.json").exists())
        self.assertEqual(ledger_jobs(self.ledger), [["1.test", str(self.job)]])
        self.assert_retry_blocked("已有作业活动中，拒绝重复提交", ("1.test", "R"))
        self.assert_retry_blocked("无法确认旧作业状态，暂不提交", ("1.test", None))

    def test_retry_excludes_only_candidates_with_valid_completion_receipts(self):
        self.append_job("1.test")
        output = mark_complete(self.job, "A", "B")
        # B still says complete, but its manifest no longer matches the receipt.
        (output / "B" / "conformers.json").write_bytes(b'{"changed":true}')
        query = ["qstat", "-f", "1.test"]
        def submit_batch(cmd, **kwargs):
            if cmd == self.listing:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd == query:
                return subprocess.CompletedProcess(cmd, 0, "job_state = F\n", "")
            self.assertEqual(cmd, self.wrapper + ["B:C"])
            self.append_job("3.test")
            return subprocess.CompletedProcess(cmd, 0, "Submitted 3.test.\n", "")

        self.run.side_effect = submit_batch
        submitted = project_console.submit(self.root, batch_size=4)
        self.assertEqual([c.args[0] for c in self.run.call_args_list],
                         [self.listing, query, self.wrapper + ["B:C"]])
        self.assertEqual(submitted, [{"job_id": "3.test", "candidates": ["B", "C"]}])

    def test_project_record_alone_protects_queued_job(self):
        self.record.write_text('[{"job_id":"1.test"}]', encoding="utf-8")
        self.assert_retry_blocked("已有作业活动中，拒绝重复提交", ("1.test", "Q"))

    def test_overlapping_ledgers_query_each_job_once_and_check_later_jobs(self):
        self.record.write_text('[{"job_id":"1.test"},{"job_id":"2.test"}]', encoding="utf-8")
        self.append_job("1.test")
        self.append_job("3.test")
        self.assert_retry_blocked("已有作业活动中，拒绝重复提交",
                                  ("1.test", "F"), ("2.test", "C"), ("3.test", "R"))

    def test_mixed_error_stops_at_first_unverified_job_across_ledgers(self):
        self.record.write_text('[{"job_id":"1.test"}]', encoding="utf-8")
        (self.root / "SUBMISSION.json").write_text('{"job_id":"2.test"}', encoding="utf-8")
        self.append_job("1.test")
        self.append_job("3.test")
        self.assert_retry_blocked("无法确认旧作业状态，暂不提交",
                                  ("1.test", "F"), ("2.test", "mixed"))

    def test_truncated_ledger_blocks_before_sync(self):
        self.ledger.write_text("timestamp\t1.test\n", encoding="utf-8")
        self.assert_retry_blocked("底层提交台账格式异常，请先核对")


# Keep the actual console, site loader, Bash scripts and job.json reader. Stop
# both check and run before nmrflow can inspect or launch external software.
STUB = """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
if name == "site-python" and Path(args[0]).name != "nmrflow.py":
    os.execv(sys.executable, [sys.executable, "-BS", *args])

log = Path.home() / (name + ".jsonl")
with log.open("a", encoding="utf-8") as stream:
    print(json.dumps([args, os.getcwd(), os.getenv("OMP_NUM_THREADS")]), file=stream)
if name == "site-python" and args[1] == "check" and os.getenv("FAIL_CHECK"):
    sys.exit("fixture: invalid calculation settings")
if name == "qsub":
    number = len(log.read_text(encoding="utf-8").splitlines())
    if str(number) == os.getenv("FAIL_QSUB_AT"):
        sys.exit("fixture: qsub rejected batch")
    print(f"{number}.pbs.test")
elif name == "qstat" and args[:1] == ["-f"]:
    if os.getenv("MIXED_QSTAT"):
        print("qstat: Unknown Job Id " + args[1])
        sys.exit("qstat: cannot connect to server")
    if "FIXTURE_QSTAT_REPLY" in os.environ:
        print(os.environ["FIXTURE_QSTAT_REPLY"])
        sys.exit(0)
    print("job_state = " + os.environ["FIXTURE_JOB_STATE"])
"""


@unittest.skipUnless(sys.platform == "linux", "requires Linux Bash, flock and GNU coreutils")
class SubmissionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "NMR_trial"
        self.workflow = self.project / "workflow"
        self.job = self.project / "job.json"

        # Never inherit a real PBS allocation, site configuration or scheduler PATH.
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for command in "bash dirname readlink date sha256sum cut mkdir tee hostname flock".split():
            (bin_dir / command).symlink_to(shutil.which(command, path="/usr/bin:/bin"))
        (bin_dir / "python3").symlink_to(sys.executable)
        for name in ("qsub", "qstat", "site-python"):
            stub = bin_dir / name
            stub.write_text(STUB, encoding="utf-8")
            stub.chmod(0o755)
        self.env = {
            "HOME": str(self.root), "PATH": str(bin_dir), "LOGNAME": "pbs-user",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
        }

        # prepare() snapshots its source directory. Only stage public code and
        # templates so a developer's cluster.json and installed tools stay out.
        source = self.root / "source"
        (source / "config").mkdir(parents=True)
        for pattern in ("*.py", "VERSION", "job.example.json", "submit.sh", "run_nmr.pbs",
                        "LICENSE", "LICENSE_NOTICE.md", "spectrum_scaling.json", "stereocheck_v03_model.json",
                        "resources/*.inp", "resources/shermo_settings.ini", "profiles/v5_orca7/*.json"):
            for path in ROOT.glob(pattern):
                target = source / path.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        (source / "config/cluster.json").write_text(json.dumps(site_config(self.root)), encoding="utf-8")
        (self.root / "bundle").mkdir()
        (self.root / "bundle/isostat").touch()
        inputs = [self.root / f"{cid}.xyz" for cid in ("A_1", "B-2", "C")]
        for path in inputs:
            path.write_text("1\nfixture\nHe 0 0 0\n", encoding="utf-8")
        self.invoke(sys.executable, "-BS", source / "project_console.py",
                    "prepare", self.project, "--inputs", *inputs)

    def invoke(self, *command, expected_exit=0, **env):
        result = subprocess.run(command, cwd=self.root, env={**self.env, **env},
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, expected_exit, result.stdout + result.stderr)
        return result

    def calls(self, name):
        log = self.root / f"{name}.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def test_split_batches(self):
        self.check_submission(2, [["A_1", "B-2"], ["C"]], cores=4)

    def test_single_batch_omits_subset(self):
        self.check_submission(3, [["A_1", "B-2", "C"]], cores=6)

    def test_foreign_job_never_reaches_site_python_or_queue(self):
        local = self.root / "local"
        local.mkdir()
        (local / "local-freeze.json").write_text("{}")
        job = local / "job.json"
        shutil.copyfile(self.job, job)
        self.invoke("bash", self.workflow / "submit.sh", job, expected_exit=2)
        self.invoke("bash", self.workflow / "run_nmr.pbs", JOB_CONFIG=str(job),
                    PBS_JOBID="fixture", expected_exit=2)
        self.assertFalse((local / "运行日志").exists())
        self.assertEqual(list(self.root.glob("*.jsonl")), [])

    def test_recover_from_second_qsub_rejection_using_workflow_ledger(self):
        command = ["bash", self.project / "01_submit.sh", "--batch-size", "2"]
        ledger = self.workflow / "submissions.tsv"
        record = self.project / "提交记录.json"
        receipts = [sys.executable, "-BS", self.workflow / "project_console.py", "receipts", self.project]
        # A failed local check must not claim to have heard from the scheduler.
        stopped = self.invoke(*command, expected_exit=1, FAIL_CHECK="1")
        self.assertIn("fixture: invalid calculation settings", stopped.stderr)
        self.assertFalse((self.root / "qsub.jsonl").exists())
        self.assertFalse(ledger.exists())
        before_send = self.invoke(*receipts).stdout
        self.assertIn("本地预检未通过，未调用 qsub", before_send)
        self.assertNotIn("站点明确拒绝", before_send)

        failed = self.invoke(*command, expected_exit=1, FAIL_QSUB_AT="2")
        self.assertIn("站点明确拒绝", self.invoke(*receipts).stdout)
        self.assertIn("fixture: qsub rejected batch", failed.stderr)
        self.assertIn("检查或提交未成功", failed.stderr)
        first = ledger.read_bytes()
        self.assertEqual(ledger_jobs(ledger), [["1.pbs.test", str(self.job)]])
        self.assertFalse(record.exists())
        self.assertFalse((self.project / "SUBMISSION.json").exists())
        attempts = self.calls("qsub")
        self.assertEqual(len(attempts), 2)
        self.assertIn(",CANDIDATE_SUBSET=A_1:B-2,", attempts[0][0][-2])
        self.assertIn(",CANDIDATE_SUBSET=C,", attempts[1][0][-2])

        before = submission_snapshot(self.project)
        checks = self.calls("site-python")
        listing, query = ["-u", "pbs-user"], ["-f", "1.pbs.test"]
        expected_queries = [listing, listing]
        for env, reason in (
            ({"FIXTURE_JOB_STATE": "R"}, "已有作业活动中，拒绝重复提交"),
            ({"MIXED_QSTAT": "1"}, "无法确认旧作业状态，暂不提交"),
            ({"FIXTURE_QSTAT_REPLY": "Job Id: 1.pbs.test\n    Job_Name = demo\n"
                                     "\tjob_state = R\n    job_state = F"},
             "无法确认旧作业状态，暂不提交"),
            ({"FIXTURE_QSTAT_REPLY": "    job_state = F\nJob Id: 1.pbs.test\n    Job_Name = demo"},
             "无法确认旧作业状态，暂不提交"),
            ({"FIXTURE_QSTAT_REPLY": "Job Id: 1.pbs.test\n    Variable_List = X=1,\n        job_state=F"},
             "无法确认旧作业状态，暂不提交"),
            ({"FIXTURE_QSTAT_REPLY": "Job Id: 1.pbs.test\n    Job_Name = demo\n        EACCES\n    job_state = F"},
             "无法确认旧作业状态，暂不提交"),
        ):
            blocked = self.invoke(*command, expected_exit=1, **env)
            self.assertIn(f"停止：{reason}：1.pbs.test", blocked.stderr.splitlines())
            expected_queries.extend([listing, query])
            self.assertEqual([row[0] for row in self.calls("qstat")], expected_queries)
            self.assertEqual(self.calls("site-python"), checks)
            self.assertEqual(self.calls("qsub"), attempts)
            self.assertEqual(submission_snapshot(self.project), before)

        # The first batch now has matching completion receipts. Only C remains.
        mark_complete(self.job, "A_1", "B-2")
        finished = ("Job Id: 1.pbs.test\n    job_state = F\n"
                    "    Variable_List = PADDING=" + "x" * 40 + ",\n\tUNAUTHORIZED_USER=0")
        self.invoke(*command, FIXTURE_QSTAT_REPLY=finished)
        self.assertEqual([row[0] for row in self.calls("qstat")],
                         expected_queries + [listing, query])
        calls = self.calls("qsub")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[2], attempts[1])
        self.assertTrue(ledger.read_bytes().startswith(first))
        self.assertEqual(ledger_jobs(ledger),
                         [["1.pbs.test", str(self.job)], ["3.pbs.test", str(self.job)]])
        rows = json.loads(record.read_bytes())
        self.assertEqual([(r["job_id"], r["candidates"]) for r in rows], [("3.pbs.test", ["C"])])
        self.assertEqual(rows[0]["config_sha256"], hashlib.sha256(self.job.read_bytes()).hexdigest())

    def check_submission(self, size, batches, cores):
        # Vary the request to catch a hard-coded slot count in either script.
        ini = self.project / "project.ini"
        settings = configparser.ConfigParser(interpolation=None)
        settings.read(ini, encoding="utf-8")
        settings["计算"]["cores"] = str(cores)
        with ini.open("w", encoding="utf-8") as stream:
            settings.write(stream)
        self.invoke("bash", self.project / "01_submit.sh", "--batch-size", str(size))
        self.assertEqual(json.loads(self.job.read_bytes())["cores"], cores)
        self.assertEqual([row[0] for row in self.calls("qstat")], [["-u", "pbs-user"]])
        submissions = self.calls("qsub")
        self.assertEqual(len(submissions), len(batches))
        records = json.loads((self.project / "提交记录.json").read_text(encoding="utf-8"))
        ledger = (self.workflow / "submissions.tsv").read_text(encoding="utf-8").splitlines()
        digest = hashlib.sha256(self.job.read_bytes()).hexdigest()
        check = [str(self.workflow / "nmrflow.py"), "check", str(self.job)]
        self.assertEqual([row[0] for row in self.calls("site-python")], [check] * len(batches))
        spool = self.root / "spool"
        spool.mkdir()
        for i, (group, call, record, line) in enumerate(
                zip(batches, submissions, records, ledger, strict=True), start=1):
            job_id = f"{i}.pbs.test"
            self.assertEqual(line.split("\t")[1:], [job_id, str(self.job)])
            self.assertEqual(record["job_id"], job_id)
            self.assertEqual(record["candidates"], group)
            self.assertEqual(record["config_sha256"], digest)
            variables = f"JOB_CONFIG={self.job}"
            run = [str(self.workflow / "nmrflow.py"), "run", str(self.job)]
            if len(batches) > 1:
                subset = ":".join(group)
                tag = hashlib.sha256(subset.encode()).hexdigest()[:8]
                variables += f",CANDIDATE_SUBSET={subset},BATCH_TAG=b_{tag}"
                run += ["--candidates", subset]
            args, workdir, _ = call
            self.assertEqual(workdir, str(self.project))
            self.assertEqual(args, [
                "-q", "pub_cpu", "-l", f"nodes=1:ppn={cores}", "-l", "walltime=13:42:01",
                "-A", "nmr", "-W", "group_list=research", "-v", variables,
                str(self.workflow / "run_nmr.pbs"),
            ])

            # Reconstruct the job environment from qsub, then execute a spool
            # copy with neither the project nor the workflow as the initial cwd.
            script = spool / f"{job_id}.SC"
            shutil.copyfile(args[-1], script)
            exported = dict(item.split("=", 1) for item in args[-2].split(","))
            self.invoke("bash", script, PBS_JOBID=job_id, PBS_O_WORKDIR=workdir, **exported)
            job_calls = self.calls("site-python")
            self.assertEqual(len(job_calls), len(batches) + 2 * i)
            self.assertEqual(job_calls[-2:], [
                [check, workdir, str(cores)], [run, workdir, str(cores)],
            ])
