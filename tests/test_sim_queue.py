"""S03. Fixed oracles use raw command output, client files and scheduler admissions."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from simlab import queue


TESTS = Path(__file__).resolve().parent
ONE, TWO, OTHER = "1.pbs.test", "2.pbs.test", "1.other.test"

# Predefined event orders. The oracle does not ask the scheduler to predict a reply.
TRACES = {
    "SIM-10": [
        (0, "qsub", ONE, "accepted", "AB"),
        (0, "qstat", ONE, "mixed", ""),
        (0, "qstat", ONE, "wrong-id", ""),
        (5, "clock", "5", "advanced", ""),
        (5, "qstat", ONE, "missing", ""),
    ],
    "SIM-11": [
        (0, "qsub", ONE, "accepted", "CD"),
        (0, "qsub", OTHER, "accepted", "X"),
        (1, "clock", "1", "advanced", ""),
        (1, "qstat", ONE, "R", ""),
        (1, "qdel", OTHER, "foreign", ""),
        (1, "qdel", "1", "invalid", ""),
        (3, "clock", "3", "advanced", ""),
        (3, "qdel", ONE, "finished", ""),
        (3, "qstat", ONE, "finished", ""),
        (3, "qsub", TWO, "accepted", "CD"),
        (4, "clock", "4", "advanced", ""),
        (4, "qstat", TWO, "R", ""),
        (4, "revoke", TWO, "revoked", ""),
        (4, "qdel", TWO, "denied", ""),
        (4, "qstat", TWO, "R", ""),
    ],
    "SIM-12": [
        (0, "qsub", ONE, "accepted", "CD"),
        (0, "qsub", TWO, "accepted", "E"),
        (1, "clock", "1", "advanced", ""),
        (1, "qstat", ONE, "R", ""),
        (1, "qdel", ONE, "cancelling", "CD"),
        (1, "qstat", ONE, "E", ""),
        (2, "clock", "2", "advanced", ""),
        (2, "qstat", ONE, "cancelled", ""),
        (2, "qstat", TWO, "R", ""),
    ],
}


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.q = self.enterContext(queue.open_queue())

    def test_deterministic_commands_and_admissions(self):
        first = queue.replay()
        self.assertEqual(first, queue.replay())
        self.assertEqual(set(first), set(TRACES))
        for key, expected in TRACES.items():
            observed = first[key]
            self.assertEqual([(e["tick"], e["command"], e["target"], e["result"], e["affected"])
                              for e in observed["events"]], [(*row, list(ids)) for *row, ids in expected])
            self.assertEqual(observed["accepted"], [
                dict(job_id=job, tick=tick, site="lab.invalid", candidates=list(ids),
                     user="other-user" if job == OTHER else "pbs-user", name="run_nmr", queue="pub_cpu")
                for tick, command, job, result, ids in expected if command == "qsub"])

    def test_lifecycle_and_exit_evidence(self):
        q = self.q
        self.assertEqual(q.qsub(["A", "B"], queue="sim-cpu").stdout, ONE + "\n")
        self.assertEqual(q.listing().stdout, "1.pbs.test run_nmr pbs-user 00:00:00 Q sim-cpu\n")
        self.assertEqual(q.qstat(ONE).stdout, "Job Id: 1.pbs.test\n    Job_Name = run_nmr\n"
                         "    Job_Owner = pbs-user@lab.invalid\n    queue = sim-cpu\n    job_state = Q\n")
        q.advance(1)
        self.assertIn("job_state = R", q.qstat(ONE).stdout)
        self.assertEqual(q.qdel(ONE).returncode, 0)
        self.assertNotEqual(q.qdel(ONE).returncode, 0)
        self.assertTrue(q.qstat(ONE).stdout.endswith("job_state = E\n"))
        self.assertIn(" E ", q.listing().stdout)
        q.advance(1)
        self.assertTrue(q.qstat(ONE).stdout.endswith("job_state = F\n    exit_status = 271\n"))
        self.assertEqual(q.listing().stdout, "")
        q.advance(2)
        self.assertEqual(q.qstat(ONE).stderr, "qstat: Unknown Job Id 1.pbs.test\n")
        self.assertEqual(q.accepted()[0]["candidates"], ["A", "B"])

    def test_wrong_user_site_or_short_id_cannot_bind(self):
        q = self.q
        q.qsub(["A"])
        self.assertEqual(q.qsub(["B"], site="backup.invalid").stdout, "1.backup.test\n")
        self.assertEqual(q.qsub(["C"], user="other-user").stdout, OTHER + "\n")
        self.assertEqual(q.listing().stdout, "1.pbs.test run_nmr pbs-user 00:00:00 Q pub_cpu\n")
        for target, context in ((ONE, dict(user="other-user")), (OTHER, {}),
                                (ONE, dict(site="backup.invalid")), ("1.backup.test", {}),
                                ("1", {}), ("1.pbs", {}), ("run_nmr", {})):
            with self.subTest(target=target, context=context):
                self.assertNotEqual(q.qstat(target, **context).returncode, 0)
                self.assertNotEqual(q.qdel(target, **context).returncode, 0)
        q.advance(3)
        self.assertTrue(q.qstat(OTHER, user="other-user").stdout.endswith("exit_status = 0\n"))
        self.assertTrue(q.qstat(ONE).stdout.endswith("exit_status = 0\n"))
        self.assertFalse(any(e["affected"] for e in q.events() if e["command"] == "qdel"))

    def test_receipt_faults_are_independent_of_truth(self):
        q = self.q
        q.inject(1, "reject")
        q.inject(2, "lost")
        q.inject(3, "bad-receipt")
        q.inject(1, "wrong-id")
        q.inject(2, "mixed")
        rejected = q.qsub(["A"])
        self.assertEqual((rejected.returncode, rejected.stdout, rejected.stderr),
                         (1, "", "fixture: qsub rejected batch\n"))
        self.assertEqual(q.accepted(), [])
        lost = q.qsub(["B"])
        self.assertEqual((lost.returncode, lost.stdout, lost.stderr), (75, "", ""))
        self.assertEqual(q.qsub(["C"]).stdout, "999.wrong.test\n")
        self.assertEqual([(e["job_id"], e["candidates"]) for e in q.accepted()],
                         [(ONE, ["B"]), (TWO, ["C"])])
        q.listing()
        self.assertEqual(q.qstat(TWO).stdout.splitlines()[0], "Job Id: 999.wrong.test")
        mixed = q.qstat(TWO)
        self.assertEqual((mixed.returncode, mixed.stdout, mixed.stderr),
                         (1, "qstat: Unknown Job Id 2.pbs.test\n", "qstat: Unauthorized\n"))
        self.assertEqual(q.qstat(TWO).stdout.splitlines()[0], "Job Id: 2.pbs.test")
        with self.assertRaises(ValueError):
            q.inject(1, "reject")

    def test_reject_invalid_inputs_and_damaged_store(self):
        q = self.q
        for invalid in (0, -1, True, 2.5):
            with self.assertRaises(ValueError):
                q.advance(invalid)
        with self.assertRaises(ValueError):
            q.inject(2, "shell")
        for ids in (["A", "A"], ["../fake"], [], "AB"):
            with self.assertRaises(ValueError):
                q.qsub(ids)
        with self.assertRaises(ValueError):
            q.qsub(["A"], site="unregistered.invalid")
        self.assertEqual(q.events(), [])
        (q.root / "scheduler.db").rename(q.root / "detached.db")
        try:
            with self.assertRaises(OSError):
                q.qsub(["A"])
            self.assertFalse((q.root / "scheduler.db").exists())
        finally:
            (q.root / "detached.db").rename(q.root / "scheduler.db")
        with self.assertRaisesRegex(ValueError, "refusing cleanup"):
            with queue.open_queue() as guarded:
                extra = guarded.root / "unexpected"
                extra.write_bytes(b"not a queue file")
        self.assertEqual(extra.read_bytes(), b"not a queue file")
        extra.unlink()
        (guarded.root / "scheduler.db").unlink()
        guarded.root.rmdir()
        if sys.platform == "linux":
            with self.assertRaisesRegex(ValueError, "refusing cleanup"):
                with queue.open_queue() as guarded:
                    path = guarded.root / "scheduler.db"
                    path.unlink()
                    path.write_bytes(b"replacement")
            self.assertEqual(path.read_bytes(), b"replacement")
            path.unlink()
            guarded.root.rmdir()

    def test_concurrent_processes_and_cold_reader(self):
        q = self.q
        # Both workers see a closed stdin gate until both processes exist. No queue deduplication.
        launch = ("import sys,json; from pathlib import Path; "
                  f"sys.path.insert(0,{str(TESTS)!r}); from simlab.queue import Queue; "
                  f"q=Queue(Path({str(q.root)!r}),{q.root_id!r},{q.db_id!r}); ")
        env = {"HOME": str(q.root), "PATH": ""}
        if sys.platform == "win32":
            env["SystemRoot"] = os.environ["SystemRoot"]
        args = [sys.executable, "-ISB", "-X", "utf8", "-c"]
        with ExitStack() as stack:
            processes = [stack.enter_context(subprocess.Popen(
                [*args, launch + "sys.stdin.read(1); print(q.qsub(['A','B']).stdout.strip())"],
                env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf8")) for _ in range(2)]
            for child in processes:
                child.stdin.write("1")
                child.stdin.flush()
            replies = [child.communicate(timeout=30) for child in processes]
            for child, (_, err) in zip(processes, replies):
                self.assertEqual(child.returncode, 0, err)
            self.assertEqual(sorted(out.strip() for out, _ in replies), [ONE, TWO])
        q.advance(1)
        check = subprocess.run([*args, launch + "print(json.dumps(q.accepted())); print(q.qstat('2.pbs.test').stdout)"],
                               env=env, text=True, encoding="utf8", capture_output=True, timeout=30)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(json.loads(check.stdout.splitlines()[0]), q.accepted())
        self.assertEqual([j["candidates"] for j in q.accepted()], [["A", "B"], ["A", "B"]])
        self.assertIn("job_state = R", check.stdout)


# Only the test client exits. The real helper and scheduler have both returned;
# use byte-for-byte frozen product code to produce the client files.
_CLIENT = """
import os, sys, subprocess
from pathlib import Path
project, fault = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(project / 'workflow'))
import project_console as console

run = subprocess.run
write = console.atomic_text

def after_tsv(argv, **kwargs):
    result = run(argv, **kwargs)
    if argv[0] == 'bash' and not result.returncode and (project/'workflow/submissions.tsv').exists():
        os._exit(73)
    return result

def after_history(path, *args, **kwargs):
    result = write(path, *args, **kwargs)
    if path == project/'提交记录.json':
        os._exit(74)
    return result

if fault == 'after-tsv':
    subprocess.run = after_tsv
elif fault == 'after-history':
    console.atomic_text = after_history
else:
    raise ValueError('unsupported interruption')
console.submit(project)
"""

_CANCEL = """
import json, sys
from pathlib import Path
project = Path(sys.argv[1])
sys.path.insert(0, str(project / 'workflow'))
import project_console as console
request = json.loads((project/'pbs-requests.json').read_bytes())['requests'][0]['request']
try:
    console.cancel_batch(project, request, 1, sys.argv[2], sys.argv[3:])
except ValueError as exc:
    sys.exit(str(exc))
"""


@unittest.skipUnless(sys.platform == "linux", "requires Linux Bash")
class ScriptQueueTests(unittest.TestCase):
    def setUp(self):
        from test_pbs_submission import SubmissionTest
        self.q = self.enterContext(queue.open_queue())
        self.f = SubmissionTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.project = self.f.project
        self.q.install(self.f)

    def observe(self):
        def files():
            return {p.relative_to(self.project): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in self.project.rglob("*")}
        before = files()
        text = self.f.invoke(sys.executable, "-BS", self.f.workflow / "project_console.py",
                             "observe", self.project).stdout
        self.assertEqual(files(), before)
        return text

    def test_before_acceptance_and_response_loss(self):
        # The same first command succeeds, the second never returns a usable ID.
        self.q.inject(2, "lost")
        self.f.invoke("bash", self.project / "01_submit.sh", "--batch-size", "2", expected_exit=1)
        text = self.observe()
        self.assertIn("A_1/B-2 已受理", text)
        self.assertIn("C 待核实", text)
        self.assertEqual([j["job_id"] for j in self.q.accepted()], [ONE, TWO])
        self.assertEqual(len((self.f.workflow / "submissions.tsv").read_bytes().splitlines()), 1)
        self.assertEqual([e["result"] for e in self.q.events()], ["listing", "accepted", "lost", "Q"])

    def test_explicit_rejection(self):
        self.q.inject(2, "reject")
        self.f.invoke("bash", self.project / "01_submit.sh", "--batch-size", "2", expected_exit=1)
        self.assertIn("C 明确拒绝", self.observe())
        self.assertEqual([j["job_id"] for j in self.q.accepted()], [ONE])
        self.assertEqual([e["result"] for e in self.q.events()], ["listing", "accepted", "rejected", "Q"])

    def test_interrupt_after_tsv(self):
        self.f.invoke(sys.executable, "-ISB", "-c", _CLIENT, self.project, "after-tsv", expected_exit=73)
        self.assertEqual((self.f.workflow / "submissions.tsv").read_text().split("\t")[1], ONE)
        self.assertFalse((self.project / "提交记录.json").exists())
        self.assertIn("A_1/B-2/C 待核实", self.observe())
        self.assertEqual([j["job_id"] for j in self.q.accepted()], [ONE])

    def test_interrupt_after_project_history(self):
        self.f.invoke(sys.executable, "-ISB", "-c", _CLIENT, self.project, "after-history", expected_exit=74)
        history = json.loads((self.project / "提交记录.json").read_bytes())
        self.assertEqual([row["job_id"] for row in history], [ONE])
        self.assertIn("A_1/B-2/C 已受理", self.observe())
        self.assertEqual([j["job_id"] for j in self.q.accepted()], [ONE])

    def test_conflicting_sources_stay_read_only(self):
        self.f.invoke("bash", self.project / "01_submit.sh")
        (self.project / "SUBMISSION.json").write_text('{"job_id":"1.pbs.test","candidates":["X"]}')
        (self.f.workflow / "submissions.tsv").write_text("t\t1.pbs.test\twrong/job.json\n")
        self.q.inject(1, "mixed")
        text = self.observe()
        self.assertIn("冲突，待核实", text)
        self.assertIn("状态无法核实", text)
        for source in ("提交记录.json", "SUBMISSION.json", "workflow/submissions.tsv"):
            self.assertIn(source, text)
        self.q.advance(5)
        text = self.observe()
        self.assertIn("冲突，待核实", text)
        self.assertIn("已不在调度器记录", text)
        self.assertEqual([e["result"] for e in self.q.events()],
                         ["listing", "accepted", "mixed", "advanced", "missing"])
        self.assertEqual(len(self.q.accepted()), 1)

    def test_real_cancel_requires_full_batch_and_exact_job(self):
        self.f.invoke("bash", self.project / "01_submit.sh", "--batch-size", "2")
        self.q.qsub(["X"], user="other-user")
        self.q.advance(1)
        args = [sys.executable, "-ISB", "-c", _CANCEL, self.project]
        for job, group in ((ONE, ["A_1"]), (OTHER, ["A_1", "B-2"])):
            refusal = self.f.invoke(*args, job, *group, expected_exit=1)
            self.assertIn("整批候选", refusal.stderr)
        self.assertFalse(any(e["command"] == "qdel" for e in self.q.events()))
        self.f.invoke(*args, ONE, "A_1", "B-2")
        self.assertIn("已发出，等待核实退出", self.observe())
        self.q.advance(1)
        self.assertIn("exit_status = 271", self.observe())
        self.assertEqual([(e["target"], e["affected"]) for e in self.q.events()
                          if e["command"] == "qdel"], [(ONE, ["A_1", "B-2"])])
        self.assertTrue(self.q.qstat(TWO).stdout.endswith("job_state = R\n"))
        self.assertTrue(self.q.qstat(OTHER, user="other-user").stdout.endswith("job_state = R\n"))

    def test_removed_stub_has_no_fallback(self):
        for bad in (dict(LOGNAME="other-user"), dict(SSH_AUTH_SOCK="agent"), dict(HTTP_PROXY="proxy")):
            result = self.f.invoke(self.f.root / "bin/qstat", "-u", "pbs-user", expected_exit=1, **bad)
            self.assertIn("Unsafe simulation environment", result.stderr)
        cores = json.loads(self.f.job.read_bytes())["cores"]
        args = [str(self.f.root / "bin/qsub"), "-q", "pub_cpu", "-l", f"nodes=1:ppn={cores}",
                "-l", "walltime=13:42:01", "-A", "nmr", "-W", "group_list=research", "-v",
                f"JOB_CONFIG={self.f.job}", str(self.f.workflow / "run_nmr.pbs")]
        for index, value in ((8, "other"), (-2, args[-2] + ",CANDIDATE_SUBSET=C,BATCH_TAG=b_bad")):
            attempt = args.copy()
            attempt[index] = value
            blocked = subprocess.run(attempt, cwd=self.project, env=self.f.env, timeout=15, capture_output=True)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn(b"Invalid simulated", blocked.stderr)
        self.assertEqual(self.q.events(), [])
        (self.f.root / "bin/qsub").unlink()
        self.f.invoke("bash", self.project / "01_submit.sh", expected_exit=1)
        self.assertEqual(self.q.accepted(), [])
        self.assertEqual(self.q.events(), [])
