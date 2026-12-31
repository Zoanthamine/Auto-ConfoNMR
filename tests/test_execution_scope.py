"""A07/A08. Production CLI, guards and receipts with synthetic process replies only."""
import ast
from contextlib import redirect_stdout
from contextvars import copy_context
from hashlib import sha256
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import nmrflow
import orca7
from approved_worker import accept_batch
import sampling
import science_runtime
from protocol_options import apply_choices
from test_pbs_submission import site_config
import workflow_cli
import workflow_execution as execution


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = json.loads((nmrflow.ROOT / "job.example.json").read_bytes())
        self.geom = [["O", 0, 0, 0], ["H", 0, 1, 0], ["H", 1, 0, 0]]
        self.orca = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("process")))

    def test_orca_reads_runs_and_reuses_without_main_or_console(self):
        source = Path(orca7.__file__).read_bytes()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                self.assertNotIn("nmrflow", [name.name for name in node.names])
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "nmrflow")

        def driver(cfg, inp, directory, log):
            self.assertEqual(inp.read_bytes(), engine.deck(cfg, "NMR_fast", self.geom).encode())
            log.write_text("Program Version 7.0.0\nFINAL SINGLE POINT ENERGY -1.1\n"
                           "Solvent: ... CHLOROFORM\nCHEMICAL SHIELDING SUMMARY (ppm)\n"
                           "1 H 22.123456\n2 H 23.123457\nORCA TERMINATED NORMALLY\n")

        with patch.dict(sys.modules, nmrflow=None, project_console=None, project_views=None):
            del sys.modules["orca7"]
            del sys.modules["science_runtime"]
            engine = importlib.import_module("orca7")
            runtime = importlib.import_module("science_runtime")
            port = SimpleNamespace(check=Mock(), run_orca=Mock(side_effect=driver))
            with runtime._bind(port):
                saved = copy_context()
                log = engine.run(self.root, self.cfg, "NMR_fast", self.geom)
            with self.assertRaisesRegex(ValueError, "allocation"):
                saved.run(runtime.current)
            self.assertEqual(engine.read(log, self.cfg, "NMR_fast", self.geom)["shielding"],
                             {2: ("H", 22.123456), 3: ("H", 23.123457)})
            before = {p: p.read_bytes() for p in self.root.iterdir()}
            self.assertEqual(log, engine.run(self.root, self.cfg, "NMR_fast", self.geom))
            self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)
            port.run_orca.assert_called_once()
            receipt = self.root / "receipt.json"
            for key, value in (("output_sha256", "f" * 64), ("input_sha256", "e" * 64),
                               ("stage", "NMR_acc"), ("status", "failed"), ("engine", {})):
                with self.subTest(key=key):
                    receipt.write_text(json.dumps({**json.loads(before[receipt]), key: value}))
                    with self.assertRaisesRegex(ValueError, "receipt"):
                        engine.run(self.root, self.cfg, "NMR_fast", self.geom)
            self.orca.assert_not_called()

    def test_no_process_or_new_input_from_job_data_or_fake_pbs(self):
        work = self.root / "unapproved"
        self.cfg.update(allow_local_compute=True, managed=True, candidate="A", permit="approved")
        with patch.dict(os.environ, PBS_JOBID="42.test", PBS_NODEFILE="fake"):
            for start in (
                lambda: orca7.run(work, self.cfg, "NMR_fast", self.geom),
                lambda: nmrflow.command(["forbidden"], work, work / "log"),
                lambda: nmrflow.run_orca(self.cfg, work / "x.inp", work, work / "log"),
                lambda: sampling._run_openconf(work, []),
            ):
                with self.assertRaisesRegex(ValueError, "allocation"):
                    start()
                self.assertFalse(work.exists())
            source = self.root / "input.sdf"
            source.touch()
            with self.assertRaisesRegex(ValueError, "allocation"):
                sampling.sample(source, self.cfg, work)
        self.assertFalse(work.exists())
        self.orca.assert_not_called()

    def test_manufactured_candidate_port_cannot_start_a_process(self):
        self.cfg.update(output=str(self.root))
        candidate = dict(id="A", input=str(self.root / "source.sdf"))
        port = execution._Candidate(self.root, self.cfg, candidate, resources=self.root,
                                    check_tool=Mock(), event=Mock())
        with science_runtime._bind(port):
            with self.assertRaisesRegex(ValueError, "driver allocation"):
                port.command(["false"], port.run, port.run / "log")
            with self.assertRaisesRegex(ValueError, "driver allocation"):
                port.openconf(port.run / "sampling", [])
        self.assertFalse(port.run.exists())
        self.orca.assert_not_called()

    def test_scientific_projection_never_weakens_resume_identity(self):
        cfg = nmrflow.resolve_calculation_paths(self.cfg, self.root)
        native = nmrflow.calculation_config(cfg)
        with patch.dict(os.environ, SSH_CONNECTION="not-a-session", PBS_JOBID="42.lab",
                        RUN_REQUEST="untrusted", UI_STATE="ready"):
            self.assertEqual(native, nmrflow.calculation_config(cfg))
        for delta in (dict(software={**cfg["software"], "orca": "other-driver"}),
                      dict(output=str(self.root / "new")), dict(solvent="dmso"),
                      dict(candidates=list(reversed(cfg["candidates"])))):
            altered = dict(cfg, **delta)
            with self.subTest(delta=delta):
                self.assertFalse(nmrflow.manifest_matches_config({"config": cfg}, altered))
                self.assertFalse(nmrflow.is_additive_config_extension(cfg, altered))
        self.assertTrue(nmrflow.manifest_matches_config({"config": cfg}, dict(cfg, experiment="other.csv")))


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workflow = self.root / "workflow"
        (self.workflow / "config").mkdir(parents=True)
        (self.workflow / "config/cluster.json").write_text(json.dumps(site_config(self.root)))
        (self.root / "project.ini").touch()
        (self.workflow / "run_nmr.pbs").touch()
        self.job = self.root / "job.json"
        self.output = self.root / "results"
        self.cfg = json.loads((nmrflow.ROOT / "job.example.json").read_bytes())
        self.cfg.update(output="results", cores=4, memory_gb=16, orca_maxcore_mb=2048,
                        candidates=[dict(id=cid, input=cid + ".sdf") for cid in "ABC"])
        apply_choices(self.cfg)
        self.job.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.original = self.job.read_bytes()
        self.nodes = self.root / "nodes"
        self.nodes.write_text("worker01\n" * 4, encoding="ascii")
        self.enterContext(patch.dict(os.environ, dict(PBS_JOBID="42.lab", PBS_NODEFILE=str(self.nodes),
                          JOB_CONFIG=str(self.job), PBS_O_WORKDIR=str(self.root), NMR_PROJECT_DIR=str(self.root)),
                          clear=True))
        self.enterContext(patch.object(nmrflow, "ROOT", self.workflow))
        self.enterContext(patch.object(execution, "_memory", return_value="MemAvailable: 80000000 kB\n"))
        self.enterContext(patch.object(execution.socket, "gethostname", return_value="worker01"))
        self.enterContext(patch.object(execution.getpass, "getuser", return_value="operator"))
        self.enterContext(patch.object(execution, "_effective_user", return_value="operator"))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("actual process")))
        self.reply = ("Job Id: 42.lab\n    Job_Owner = operator@submit\n    queue = pub_cpu\n"
                      "    job_state = R\n    exec_host = worker01/0*4\n")
        self.query = self.enterContext(patch("subprocess.run", side_effect=self.qstat))
        self.post = self.enterContext(patch("project_console.automatic_post", side_effect=self.publish))
        self.worker = self.enterContext(patch("nmrflow.run_candidate", side_effect=self.result))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.observed = []
        self.contexts = []

    def qstat(self, args, **kwargs):
        self.assertEqual(args, ["qstat", "-f", "42.lab"])
        return subprocess.CompletedProcess(args, 0, self.reply, "")

    def approve(self, members="ABC"):
        accept_batch(self.job, self.cfg, members)
        if len(members) < 3:
            self.subset(members)

    def subset(self, members):
        subset = ":".join(members)
        os.environ.update(CANDIDATE_SUBSET=subset, BATCH_TAG="b_" + sha256(subset.encode()).hexdigest()[:8])

    def enter(self, *args):
        with patch.object(sys, "argv", ["nmrflow.py", "run", str(self.job), *args]):
            return workflow_cli.main()

    def result(self, candidate, cfg, run, directory):
        current = science_runtime.current()
        current.begin(candidate, cfg, run, directory)
        self.assertEqual(current.target, candidate)
        self.assertTrue((self.output / (".workflow.guard_cand_" + run.name) / "owner.json").is_file())
        self.assertNotIn("PBS_JOBID", cfg)
        self.assertEqual(nmrflow.calculation_config(cfg),
                         nmrflow.calculation_config(nmrflow.resolve_calculation_paths(self.cfg, self.root)))
        self.observed.append(run.name)
        self.contexts.append(copy_context())
        return nmrflow.CandidateResult(run.name, run / "state.json", "f" * 64)

    def publish(self, project, cfg, output):
        self.assertEqual(project, self.root)
        self.assertFalse(any(p.is_dir() for p in output.glob(".workflow.guard*")))
        with self.assertRaises(ValueError):
            science_runtime.current()

    def test_redundant_nodefile_separator_is_stable(self):
        self.approve()
        os.environ["PBS_NODEFILE"] = str(self.nodes.parent) + "//" + self.nodes.name
        self.enter()
        self.assertEqual(self.observed, list("ABC"))

    def test_nodefile_spelling_change_after_admission_is_rejected(self):
        self.approve()
        def changed(*args, **kwargs):
            os.environ["PBS_NODEFILE"] = str(self.nodes.parent) + "//" + self.nodes.name
            return self.qstat(*args, **kwargs)
        self.query.side_effect = changed
        with self.assertRaisesRegex(ValueError, "Stale PBS"):
            self.enter()
        self.worker.assert_not_called()

    def test_whole_batch_returns_evidence_and_callbacks_only_after_unlock(self):
        self.approve()
        results = self.enter()
        self.assertEqual([row.candidate for row in results], list("ABC"))
        self.assertEqual(self.observed, list("ABC"))
        for saved in self.contexts:
            with self.assertRaisesRegex(ValueError, "allocation"):
                saved.run(science_runtime.current)
        self.post.assert_called_once()
        self.assertEqual(self.job.read_bytes(), self.original)
        self.query.assert_called_once()

    def test_partial_failure_does_not_post_or_retry_and_releases_every_lock(self):
        def fail(candidate, *args):
            if candidate["id"] == "B":
                raise ValueError("fixture failure")
            return self.result(candidate, *args)
        self.approve()
        self.worker.side_effect = fail
        with self.assertRaisesRegex(ValueError, "fixture failure"):
            self.enter()
        self.assertEqual(self.observed, ["A"])
        self.assertEqual(self.worker.call_count, 2)
        self.post.assert_not_called()
        self.assertFalse(any(p.is_dir() for p in self.output.glob(".workflow.guard*")))

    def test_expired_changed_or_repeated_candidate_never_launches(self):
        self.approve("A")

        def stage(candidate, cfg, run, project):
            current = science_runtime.current()
            current.begin(candidate, cfg, run, project)
            for forbidden in (
                lambda: current.begin(candidate, cfg, run, project),
                lambda: current.check(cfg, run.parent / "B"),
                lambda: current.check(dict(cfg), run),
                lambda: current.check_sampling(self.root / "B.sdf", cfg, run / "sampling"),
            ):
                with self.assertRaises(ValueError):
                    forbidden()
            cfg["cores"] += 1
            with self.assertRaises(ValueError):
                current.command(["other"], run, run / "changed")
            cfg["cores"] -= 1
            self.nodes.write_text("other\n" * 4)
            current.command(["other"], run, run / "stale")

        self.worker.side_effect = stage
        with self.assertRaisesRegex(ValueError, "Stale PBS"):
            self.enter("--candidate", "A")
        self.query.assert_called_once()
        self.assertFalse(execution._drivers)
        self.post.assert_not_called()

    def test_single_candidate_never_callbacks(self):
        self.approve("A")
        self.enter("--candidate", "A")
        self.assertEqual(self.observed, ["A"])
        self.post.assert_not_called()

    def test_correct_subset_cannot_expand_into_another_batch(self):
        self.approve("AC")
        for args in ([], ["--candidates", "A:B"], ["--candidate", "A"], ["--candidates", "A:A"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.enter(*args)
        self.subset("AB")
        with self.assertRaisesRegex(ValueError, "batch"):
            self.enter("--candidates", "A:B")
        self.worker.assert_not_called()
        self.query.assert_not_called()
        self.subset("AC")
        self.enter("--candidates", "A:C")
        self.assertEqual(self.observed, ["A", "C"])
        self.post.assert_called_once()

    def test_orphaned_job_file_cannot_borrow_a_different_live_allocation(self):
        orphan = self.root / "standalone"
        orphan.mkdir()
        job = orphan / "job.json"
        job.write_bytes(self.original)
        self.job = job
        for name in ("JOB_CONFIG", "NMR_PROJECT_DIR", "PBS_O_WORKDIR"):
            del os.environ[name]
        with self.assertRaisesRegex(ValueError, "PBS project"):
            self.enter()
        self.query.assert_not_called()
        self.worker.assert_not_called()
        self.assertFalse((orphan / "results").exists())

    def test_no_admission_or_rewritten_job_stops_before_scheduler(self):
        with self.assertRaisesRegex(ValueError, "accepted"):
            self.enter()
        self.approve()
        self.job.write_bytes(self.original + b" ")
        with self.assertRaises(ValueError):
            self.enter()
        self.worker.assert_not_called()
        self.query.assert_not_called()

    def test_torque_routing_checks_original_queue_and_frozen_destinations(self):
        path = self.workflow / "config/cluster.json"
        site = site_config(self.root)
        site["scheduler"]["torque_execution_queues"] = ["workers"]
        path.write_text(json.dumps(site), encoding="utf-8")
        self.approve()
        self.query.side_effect = None
        base = self.reply.replace("queue = pub_cpu", "queue = workers")
        original = "    Variable_List = PBS_O_QUEUE=pub_cpu,PBS_O_HOME=/home/operator\n"
        for record in (self.reply, self.reply + original):
            self.query.return_value = subprocess.CompletedProcess([], 0, record, "")
            with self.assertRaises(ValueError):
                self.enter()
        for extra in ("", original.replace("pub_cpu", "other"), original * 2,
                      original.replace("PBS_O_HOME=/home/operator", "        PBS_O_QUEUE=other").replace(", ", ",\n "),
                      original.replace("PBS_O_HOME=/home/operator", "\n\tPBS_O_QUEUE=pub_cpu"),
                      original.replace("PBS_O_HOME", "PBS_O_QUEUE"),
                      original.replace("PBS_O_QUEUE", "LABEL=PBS_O_QUEUE")):
            self.query.return_value = subprocess.CompletedProcess([], 0, base + extra, "")
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.enter()
        self.query.return_value = subprocess.CompletedProcess([], 0, self.reply.replace("pub_cpu", "other") + original, "")
        with self.assertRaises(ValueError):
            self.enter()
        self.worker.assert_not_called()
        self.query.return_value = subprocess.CompletedProcess([], 0, base + original, "")
        self.enter()
        self.assertEqual(self.worker.call_count, 3)
        self.assertEqual(self.query.call_args.args[0], ["qstat", "-f", "-1", "42.lab"])

    def test_no_compute_on_a_login_node_or_mismatched_job_owner_queue_or_slots(self):
        self.approve()
        with patch.object(execution.socket, "gethostname", return_value="login01"):
            with self.assertRaisesRegex(ValueError, "different node"):
                self.enter()
        with patch.object(execution, "_effective_user", return_value="another-user"):
            with self.assertRaisesRegex(ValueError, "login identity"):
                self.enter()
        self.query.assert_not_called()
        original = self.reply
        for old, new in (("42.lab", "43.lab"), ("operator@", "other@"), ("pub_cpu", "elsewhere"),
                         ("= R", "= Q"), ("worker01", "worker02"), ("0*4", "0*2"),
                         ("0*4", "0*3+worker01/0"), ("0*4", "0*3+worker02/1")):
            self.reply = original.replace(old, new)
            with self.subTest(new=new), self.assertRaises(ValueError):
                self.enter()
        self.worker.assert_not_called()
        self.post.assert_not_called()
        self.assertFalse(self.output.exists())
