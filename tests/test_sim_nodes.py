"""S04 oracles for controlled synthetic executions. No scientific sign-off."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import nmrflow
import workflow_execution as execution
from simlab import nodes, node_environment, node_reports, node_runner, node_task


class NodeReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = nodes.replay()

    def test_complete_and_personal_are_reused(self):
        for name, origin in (("complete", "module"), ("personal", "personal")):
            case = self.data["SIM-03"][name]
            self.assertEqual(case["login"], case["compute"])
            self.assertEqual(case["after"], case["compute"])
            self.assertEqual(case["compute"]["crest"]["origin"], origin)
            self.assertEqual(case["compute"]["orca"]["requires"], ["mpi"])
            self.assertEqual(case["modes"], ["view", "quick", "refine"])
            self.assertEqual((case["installed"], case["retry_installed"], case["orca_uploads"]),
                             ([], [], 0))

    def test_only_missing_allowed_dependency_is_installed_once(self):
        repairs = self.data["SIM-04"]
        for name, case in repairs.items():
            with self.subTest(name=name):
                self.assertEqual(case["installed"], ["crest"] if name == "missing-dependency" else [])
                self.assertEqual(case["retry_installed"], [])
                self.assertEqual(case["orca_uploads"], 0)
                if not case["installed"]:
                    self.assertEqual(case["compute"], case["after"])
        self.assertEqual(repairs["missing-dependency"]["issues"], {"crest": "missing"})
        self.assertEqual(repairs["missing-dependency"]["remaining"], {})
        self.assertEqual(repairs["missing-dependency"]["after"]["crest"]["origin"], "personal")
        self.assertEqual(repairs["missing-orca"]["modes"], ["view", "quick"])
        self.assertEqual(repairs["no-install"]["modes"], ["view"])
        self.assertEqual(repairs["prerequisite"]["issues"],
                         {"compiler": "missing", "mpi": "prerequisite", "orca": "prerequisite"})
        self.assertEqual(repairs["conflict"]["issues"], {"crest": "version"})
        self.assertEqual(repairs["license"]["issues"], {"orca": "license"})

    def test_allocation_matrix_stops_before_worker(self):
        matrix = self.data["SIM-05"]
        rejected = {"nodefile", "slots", "split", "memory", "shared", "noexec", "mpi",
                    "login-only", "version", "license"}
        self.assertEqual(set(matrix), rejected | {"ok"})
        for name in rejected:
            with self.subTest(name=name):
                case = matrix[name]
                self.assertEqual((case["reason"], case["exit_code"]), (name, 2))
                self.assertEqual((case["ran"], case["results"]), ([], {}))
                self.assertEqual(case["accepted"], 1)
                self.assertEqual([t["event"] for t in case["trace"]], ["check", "finish"])
        self.assertEqual(matrix["slots"]["inputs"]["nodes"], ["node1", "node1"])
        self.assertEqual(matrix["memory"]["inputs"]["memory_kib"], 16 * 1024**2)
        mismatch = matrix["mpi"]["inputs"]
        self.assertNotEqual(mismatch["login"]["mpi"], mismatch["compute"]["mpi"])

    def test_only_assigned_pair_runs_on_queue(self):
        case = self.data["SIM-05"]["ok"]
        expected = "bash" if sys.platform.startswith("linux") else "protocol"
        self.assertEqual(case["layer"], expected)
        self.assertEqual(case["exit_code"], 0)
        self.assertEqual(case["ran"], ["A", "B"])
        self.assertEqual(set(case["results"]), {"A", "B"})
        self.assertEqual([e["result"] for e in case["events"]],
                         ["accepted", "advanced", "R", "advanced", "finished"])
        self.assertEqual(case["events"][0]["affected"], case["ran"])
        self.assertTrue(case["queue_ended"])
        for item in case["results"].values():
            self.assertEqual(item["job"], case["job_id"])
            self.assertEqual(item["source"], "synthetic")

    def test_queue_exit_verification_publication_and_readability_differ(self):
        cases = self.data["SIM-13"]
        self.assertEqual(set(cases), {"ok", "partial", "missing", "missing-result", "stale",
                                      "damaged", "wrong-sample", "untagged"})
        for name, item in cases.items():
            with self.subTest(name=name):
                self.assertTrue(item["queue_ended"])
                self.assertEqual(item["verified"], name not in ("partial", "missing-result"))
                self.assertEqual(item["version"], "v2" if name == "ok" else "v1")
                self.assertEqual(item["reason"], {"ok": None, "partial": "failed"}.get(name, name))
                self.assertFalse(item["readable"])
                self.assertEqual(item["source"], "synthetic")
                self.assertFalse(item["scientific"])
                self.assertTrue(item["previous_intact"])
                self.assertEqual((item["accepted"], item["new_acceptances"],
                                  item["recalculations"]), (1, 0, 0))
        self.assertEqual(cases["partial"]["trace"][-2],
                         {"event": "worker", "candidate": "B", "failed": True, "source": "synthetic"})
        self.assertIsNone(cases["untagged"]["manifest_source"])
        self.assertEqual(cases["stale"]["manifest_version"], "v1")
        self.assertTrue(self.data["SIM-15"]["full"]["readable"])

    def test_interruption_resume_and_same_size_corruption(self):
        for name, expected in (("resume", ["raw.bin"]), ("same-size", ["table.csv", "raw.bin"])):
            case = self.data["SIM-14"][name]
            self.assertEqual(case["retry"], expected)
            events = case["events"]
            stop, = (e for e in events if e["event"] == "interrupt")
            self.assertEqual(stop["version"], "v1")
            self.assertLess(stop["files"]["raw.bin.part"]["size"], case["files"]["raw.bin"]["size"])
            self.assertEqual([e["pin"] for e in events if e["event"] == "check"], [case["pin"]] * 2)
            if name == "same-size":
                changed, = (e["file"] for e in events if e["event"] == "damage")
                good = case["files"]["table.csv"]
                self.assertEqual(changed["size"], good["size"])
                self.assertNotEqual(changed["sha256"], good["sha256"])
            self.assertEqual(case["files"], self.data["SIM-15"]["full"]["files"])
            self.assertTrue(case["readable"])
        changed = self.data["SIM-14"]["changed"]
        self.assertEqual((changed["reason"], changed["version"], changed["retry"]),
                         ("manifest-changed", "v1", []))

    def test_policy_uses_actual_files_and_precommit_recheck(self):
        cases = self.data["SIM-15"]
        full = ["report.html", "table.csv", "raw.bin"]
        expected = {"full": full, "derived": full[:2], "none": [],
                    "revoked": full[:1], "before-register": full}
        self.assertEqual(set(cases), set(expected))
        for name, files in expected.items():
            with self.subTest(name=name):
                case = cases[name]
                self.assertEqual(case["allowed"], files)
                self.assertEqual(case["received"], files)
                self.assertEqual(set(case["files"]), set(files))
                completed = name in ("full", "derived")
                self.assertEqual(case["version"], "v2" if completed else "v1")
                self.assertEqual(case["readable"], completed)
                if name in ("revoked", "before-register"):
                    self.assertEqual(case["events"][-1]["event"], "revoke")
                    self.assertEqual(case["reason"], "revoked")
        self.assertEqual(cases["none"]["reason"], "on-site")

    def test_download_never_resubmits_or_recalculates(self):
        for group in ("SIM-14", "SIM-15"):
            for case in self.data[group].values():
                self.assertEqual((case["new_acceptances"], case["recalculations"]), (0, 0))
                self.assertEqual(case["pin"], self.data["SIM-13"]["ok"]["pin"])
                self.assertTrue(case["previous_intact"])
                self.assertEqual(case["source"], "synthetic")
                self.assertFalse(case["scientific"])

    def test_clean_replay_is_exactly_reproducible(self):
        self.assertEqual(json.loads(json.dumps(self.data)), nodes.replay())

    def test_publication_refuses_relabelled_execution(self):
        original = self.data["SIM-05"]["ok"]
        with TemporaryDirectory(prefix=node_environment.PREFIX) as tmp:
            for edits in (dict(source=None), dict(source="external"), dict(trace=[]),
                          dict(ran=["B"]), dict(job_id="999.mismatch")):
                with self.subTest(edits=edits), self.assertRaisesRegex(ValueError, "evidence"):
                    node_reports.publish(Path(tmp), dict(original, **edits), original["results"], "ok")
                self.assertEqual(list(Path(tmp).iterdir()), [])


class GuardTests(unittest.TestCase):
    def test_simulated_identity_cannot_grant_production_permission(self):
        with TemporaryDirectory(prefix=node_environment.PREFIX) as folder:
            root = Path(folder)
            cfg = {"source": "synthetic", "id": "1.pbs.test"}
            with (patch.dict(os.environ, {"SIMULATION_ID": cfg["id"]}, clear=True),
                  patch.object(nmrflow, "run_candidate") as worker,
                  self.assertRaisesRegex(ValueError, "PBS allocation")):
                nmrflow.execute("run", cfg, root / "results", root)
            worker.assert_not_called()
            self.assertEqual(list(root.iterdir()), [])
            simulated = root / "compute"
            simulated.mkdir()
            nodefile = simulated / "nodes"
            nodefile.write_text("node1\n" * 4, encoding="ascii")
            cfg.update(cores=4, memory_gb=12, candidates=[dict(id="A")])
            for job, source, reason in (("1.pbs.test", "synthetic", "PBS allocation"),
                                        ("1.pbs.test", None, "PBS allocation"),
                                        ("42.test", "synthetic", "PBS allocation"),
                                        ("42.test", None, "模拟测试目录")):
                env = dict(PBS_JOBID=job, PBS_NODEFILE=str(nodefile))
                with (self.subTest(job=job, source=source), patch.dict(os.environ, env, clear=True),
                      patch.object(nmrflow, "run_candidate") as worker,
                      self.assertRaisesRegex(ValueError, reason)):
                    execution.run_pbs(root / "job.json", dict(cfg, source=source, output=str(root / "results")),
                                      None, ["A"], event=None, automatic=False)
                worker.assert_not_called()
                self.assertFalse((root / "results").exists())

    def test_frozen_inputs_rechecked_before_execution(self):
        for name in ("run_nmr.pbs", "cluster_runtime.sh", "node_task.py"):
            with (self.subTest(name=name), TemporaryDirectory(prefix=node_environment.PREFIX) as tmp,
                  patch.object(subprocess, "run") as run):
                root = Path(tmp)
                frozen = node_runner.freeze(root)
                (root / "job/workflow" / name).write_bytes(b"unexpected")
                with self.assertRaisesRegex(ValueError, "Changed frozen"):
                    node_runner.invoke(root, frozen, {})
                frozen[name] = b"unexpected"
                with self.assertRaisesRegex(ValueError, "Changed frozen"):
                    node_runner.invoke(root, frozen, {})
                run.assert_not_called()

    def test_bad_version_on_both_nodes_is_not_reusable(self):
        with TemporaryDirectory(prefix=node_environment.PREFIX) as tmp:
            root = Path(tmp)
            node_runner.allocation(root, "conflict")
            self.assertEqual(node_task.rejection(root, dict(cores=4, memory_gb=12)), "version")

    def test_linked_personal_directory_cannot_redirect_repair(self):
        with TemporaryDirectory(prefix=node_environment.PREFIX) as tmp:
            root = Path(tmp)
            node_environment.create(root, "missing-dependency")
            personal = root / "personal"
            outside = root / "untouched"
            outside.mkdir()
            personal.rmdir()
            card = node_environment.CARDS["missing-dependency"]
            try:
                personal.symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 1314:
                    raise
                personal.mkdir()
                original = Path.lstat

                def lstat(path):
                    if path != personal:
                        return original(path)
                    return Mock(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)

                with patch.object(Path, "lstat", lstat), self.assertRaisesRegex(ValueError, "Unsafe"):
                    node_environment.repair(root, card)
            else:
                with self.assertRaisesRegex(ValueError, "Unsafe"):
                    node_environment.repair(root, card)
            self.assertEqual(list(outside.iterdir()), [])

    def test_unknown_worker_arguments_never_evaluated(self):
        with TemporaryDirectory(prefix=node_environment.PREFIX) as tmp:
            root = Path(tmp)
            (root / "job").mkdir()
            cfg = dict(source="synthetic", candidates=["A", "B", "C"], assigned=["A", "B"],
                       id="1.pbs.test", cores=4, memory_gb=12, partial=False)
            (root / "job/job.json").write_text(json.dumps(cfg), encoding="utf8")
            for args in (["-c", "raise AssertionError"], ["qsub"], ["orca"], ["run", "--candidates", "C"]):
                with self.subTest(args=args), self.assertRaisesRegex(ValueError, "Unapproved"):
                    node_task.dispatch(root, args)
            config = root / "job/job.json"
            config.write_bytes(json.dumps(dict(cfg, id="999.mismatch")).encode("utf8"))
            with self.assertRaisesRegex(ValueError, "allocation"):
                node_task.dispatch(root, [str(root / "job/workflow/nmrflow.py"), "run",
                                          str(config), "--candidates", "A:B"])
            self.assertFalse((root / "trace.jsonl").exists())
