"""Exercise the frozen PBS submission scripts without a cluster or chemistry tools."""

import configparser
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import cluster_config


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
                    with self.assertRaises(ValueError):
                        cluster_config.load_site(config)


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
if name == "qsub":
    number = len(log.read_text(encoding="utf-8").splitlines())
    print(f"{number}.pbs.test")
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
                        "resources/*.inp", "profiles/v5_orca7/*.json"):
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

    def invoke(self, *command, **env):
        result = subprocess.run(command, cwd=self.root, env={**self.env, **env},
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def calls(self, name):
        log = self.root / f"{name}.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def test_split_batches(self):
        self.check_submission(2, [["A_1", "B-2"], ["C"]], cores=4)

    def test_single_batch_omits_subset(self):
        self.check_submission(3, [["A_1", "B-2", "C"]], cores=6)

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
