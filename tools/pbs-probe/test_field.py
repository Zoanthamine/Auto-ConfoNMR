"""Validate the second-round contract offline. No PBS or scientific programs needed."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import field


HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / "round2.json").read_bytes())
NODE = dict(pbs_hosts=1, pbs_matches_node=True, pbs_slots=8,
            affinity_cpus=8, quota_cores=None, physical_cores=8)


class FieldTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.out = self.root / "new private output"
        for p in [patch.dict(os.environ, {"PBS_JOBID": "42.mock", "NMR_PROJECT_DIR": str(self.root/"project")}),
                  patch.object(field.sys, "platform", "linux"),
                  patch.object(field.nodeinfo, "snapshot", return_value=NODE)]:
            p.start()
            self.addCleanup(p.stop)

    def command(self, profile):
        inputs = dict(out=str(self.out), flow_pid="424242", cores="8",
                      work=str(self.root), xyz=str(self.root/"sample file.xyz"),
                      xtb="/bin/xtb", orca="/bin/orca", openmpi="/mpi", maxcore="500",
                      solvent="chcl3", op="sph", other_work=str(self.root/"other"))
        argv = [value.format(**inputs) for value in profile["argv"]]
        self.assertEqual(argv[:4], ["python3", "-I", "-B", "field.py"])
        return argv[4:]

    def invoke(self, args, success=True):
        stdout = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = field.main(args)
        if not success:
            self.assertNotEqual(code, 0)
            self.assertEqual(stdout.getvalue(), "")
            return
        self.assertEqual(code, 0)
        info = json.loads(stdout.getvalue())
        self.assertEqual(info, json.loads((self.out/"field.json").read_bytes()))
        self.assertEqual(info["schema"], PLAN["stdout_schema"])
        self.assertEqual(info[PLAN["review_field"]], ["field.json", info["mode"]+".jsonl"])
        self.assertEqual(set(p.name for p in self.out.iterdir()), set(info["review_for_return"]))
        data = (self.out/(info["mode"]+".jsonl")).read_bytes()
        self.assertEqual(info["data_sha256"], hashlib.sha256(data).hexdigest())
        self.assertNotIn(str(self.root), stdout.getvalue())
        return info

    def test_published_inputs(self):
        self.assertFalse(PLAN["submit_pbs"] or PLAN["upload"])
        self.assertEqual(set(PLAN["files_sha256"]), {"field.py", "observe.py", "nodeinfo.py",
                                                     "probe.py", "poolcheck.py", "bench.py",
                                                     "handoff.py", "driver_log.py", "orca_progress.py",
                                                     "numa_topology.py", "align.py"})
        for name, digest in PLAN["files_sha256"].items():
            self.assertEqual(hashlib.sha256((HERE/name).read_bytes()).hexdigest(), digest, name)
        for mode, profile in [("live", PLAN), *PLAN["optional_profiles"].items()]:
            options = field.arguments(self.command(profile))
            self.assertEqual(options.mode, mode)
            self.assertEqual(profile["return_files"], ["field.json", mode+".jsonl"])
            if mode != "live":
                self.assertIs(profile["auto_run"], False)
            if mode in ("xtb", "freq"):
                self.assertEqual(options.test, "repeat")

    def test_local_boundary_command_from_manifest(self):
        import align
        config = PLAN["optional_boundary_alignment"]
        self.assertFalse(config["auto_run"] or config["return_files"])
        self.assertTrue(config["offline_only"])
        self.assertEqual(set(config["operations"]) |
                         {k + end for k in config["event_names"] for end in config["event_suffixes"]},
                         align.EVENTS)
        self.assertEqual(set(PLAN["numa"]["roles"]), set(field.observe._NUMA_ROLES))
        events = self.root / "local boundaries.jsonl"
        aligned = self.root / "outside live.jsonl"
        values = dict(out=self.out, boundary_jsonl=events, aligned_jsonl=aligned)
        events.write_bytes(b'{"event":"torch_import_before","time_unix_s":101}\n')

        def synthetic(*args, **kwargs):
            for i in (1, 2):
                print(json.dumps(dict(sample=i, processes=[dict(stage="other")], by_role={},
                                      interval_s=2 if i > 1 else None, scan_s=.01, time_unix_s=98 + 2*i)))
        with patch.object(field.observe, "observe", synthetic):
            info = self.invoke(self.command(PLAN))
        argv = [value.format(**values) for value in config["absolute_argv"]]
        self.assertEqual(argv[:4], ["python3", "-I", "-B", "align.py"])
        result = subprocess.run([sys.executable, *argv[1:]], cwd=HERE, capture_output=True, check=True)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["schema"], config["stdout_schema"])
        self.assertEqual(summary["between"], 1)
        self.assertEqual(json.loads(aligned.read_bytes())["right_sample"], 2)
        events.write_bytes(b'{"t_rel_ms":35,"operation":"torch_threads","candidate":"A"}\n')
        for anchored in (False, True):
            values.update(aligned_jsonl=self.root / f"relative-{anchored}.jsonl", origin_unix_ms=101000)
            argv = list(config["argv"])
            if anchored:
                argv.extend(config["append_only_with_verified_subsecond_origin"])
            result = subprocess.run([sys.executable, *(v.format(**values) for v in argv[1:])],
                                    cwd=HERE, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout)["between" if anchored else "order_only"], 1)
        self.assertEqual(set(info["review_for_return"]), {f.name for f in self.out.iterdir()})
        self.assertEqual(info, json.loads((self.out/"field.json").read_bytes()))

    def test_isolated_launcher_without_allocation(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PBS_")}
        result = subprocess.run([sys.executable, "-I", "-B", str(HERE/"field.py"), *self.command(PLAN)],
                                cwd=self.root, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"No return list", result.stderr)
        self.assertFalse(result.stdout or self.out.exists())

    def test_live_only_and_early_exit(self):
        def live(pid, interval, samples, *, detail):
            self.assertTrue(detail)
            self.assertEqual((pid, interval, samples), (424242, 2, 1800))
            for i in (1, 2):
                print(json.dumps(dict(sample=i, processes=[{"stage": "other"}, {"stage": "orca_freq"}],
                                      by_role={"orca_mpi": {}} if i == 2 else {})))
        args = self.command(PLAN) + ["--label", "slow", "--position", "only"]
        with patch.object(field.observe, "observe", live), patch.object(field.bench, "main") as bench, \
                patch.object(field.subprocess, "run") as pool:
            result = self.invoke(args)
            self.assertTrue(result["ended_before_limit"])
            self.assertEqual(result["samples_with_mpi"], 1)
            self.assertEqual(result["stages_seen"], ["orca_freq"])
            self.assertEqual(result["position"], "only")
            self.assertNotIn("424242", json.dumps(result))
            self.invoke(args, False)  # Output directory cannot be reused.
            bench.assert_not_called()
            pool.assert_not_called()

    def test_no_allocation_or_invalid_destination(self):
        args = self.command(PLAN)
        with patch.object(field, "capture") as capture:
            with patch.object(field.nodeinfo, "snapshot", return_value=dict(NODE, pbs_hosts=2)):
                self.invoke(args, False)
            with patch.object(field.nodeinfo, "snapshot", return_value=dict(NODE, pbs_matches_node=False)):
                self.invoke(args, False)
            with patch.dict(os.environ, {"PBS_JOBID": ""}):
                self.invoke(args, False)
            (self.root/"job_compute.json").write_text("{}")
            self.invoke(args, False)
            capture.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_detail_summary_has_bounds_and_no_raw_events(self):
        def live(*args, detail):
            self.assertTrue(detail)
            for i, status in enumerate(("baseline", "append", "gap", "unavailable"), 1):
                print(json.dumps(dict(sample=i, scan_s=i * .125, processes=[
                    dict(stage="orca_freq", orca_progress=dict(status=status, skipped_bytes=int(i == 1)))],
                    by_role={"orca_mpi": {"rank_coverage": "complete" if i == 2 else "partial"}},
                    handoff=dict(extra_checks=7 if i > 1 else 0, events=[
                        dict(torch_mapping="not_seen" if i < 3 else "seen", child={"stage": "xtb_opt"})]))))
        with patch.object(field.observe, "observe", live), \
                patch.object(field.time, "perf_counter", side_effect=(8., 14.)), \
                patch.object(field.time, "process_time", side_effect=(1., 1.006)):
            info = self.invoke(self.command(PLAN))
        self.assertEqual(info["detail"], dict(extra_checks=21, handoff_stages=["xtb_opt"], first_torch_mapping_sample=3,
                                              orca_log_samples=3, orca_log_gaps=3))
        self.assertEqual(info["samples_with_full_rank_set"], 1)
        self.assertEqual(info["max_scan_s"], .5)
        self.assertEqual(info["observer_cpu_s"], .006)
        self.assertEqual(info["capture_s"], 6.)
        self.assertEqual(info["observer_one_core_pct"], .1)
        self.assertNotIn("events", info["detail"])
        simple = self.command(PLAN)
        simple.remove("--detail")
        self.assertFalse(field.arguments(simple).detail)

    def test_interrupted_or_empty_stream_has_no_return_list(self):
        def interrupted(*unused, **kwargs):
            print('{"sample":1,"processes":[{"stage":"other"}],"by_role":{}}')
            raise PermissionError
        for i, reader in enumerate((interrupted, lambda *unused, **kwargs: None)):
            self.out = self.root/str(i)
            with patch.object(field.observe, "observe", reader):
                self.invoke(self.command(PLAN), False)
            self.assertTrue((self.out/"live.jsonl.partial").exists())
            self.assertFalse((self.out/"field.json").exists())

    def test_pool_uses_site_python_without_mutating_parent(self):
        args = self.command(PLAN["optional_profiles"]["pool"])
        def simulate(cmd, env, stdout, **kw):
            self.assertEqual(cmd[0], "site python")
            self.assertEqual(env["OMP_NUM_THREADS"], "8")
            self.assertNotIn("--local", cmd)
            print(json.dumps(dict(schema="acn-pool-1", local=False, cores=8)), file=stdout)
            for phase in ("entry", "numpy", "torch_import", "pass1_set_threads", "pass1_forward",
                          "pass1_released", "pass2_entry", "pass2_set_threads", "pass2_forward", "pass2_released"):
                print(json.dumps({"phase": phase}), file=stdout)
        with patch.dict(os.environ, dict(ACN_PYTHON="", CONFONMR_PYTHON="site python", OMP_NUM_THREADS="3")), \
                patch.object(field.subprocess, "run", simulate):
            self.assertEqual(self.invoke(args)["records"], 11)
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "3")
            self.out = self.root/"missing"
            with patch.object(field.subprocess, "run", return_value=None):
                self.invoke(self.command(PLAN["optional_profiles"]["pool"]), False)

    def test_controls_are_separate_and_bounded(self):
        for mode in ("xtb", "freq"):
            def run(options):
                self.assertEqual(options[options.index("--test")+1], "repeat")
                self.assertEqual(options[options.index("--cycles")+1], "1")
                self.assertNotIn("--local", options)
                self.assertIn("--"+("xtb" if mode == "xtb" else "orca"), options)
                print(json.dumps(dict(record="header", schema="acn-bench-1", local=False, cores=8)))
                print('{"record":"start"}')
                print('{"record":"run","index":1,"ok":true}')
                print('{"record":"summary"}')
                return 0
            self.out = self.root/mode
            with patch.object(field.bench, "main", run):
                self.assertEqual(self.invoke(self.command(PLAN["optional_profiles"][mode]))["runs"], 1)
            self.out = self.root/(mode+"fail")
            with patch.object(field.bench, "main", return_value=1):
                self.invoke(self.command(PLAN["optional_profiles"][mode]), False)
                self.assertFalse((self.out/"field.json").exists())

    def test_invalid_parameters_do_not_launch(self):
        with redirect_stderr(io.StringIO()), patch.object(field, "collect") as collect:
            for invalid in (["--local"], ["--pid","0"], ["--interval","nan"], ["--samples","-1"]):
                with self.assertRaises(SystemExit):
                    field.main(self.command(PLAN)+invalid)
            with self.assertRaises(SystemExit):
                field.main(self.command(PLAN["optional_profiles"]["xtb"])+["--test", "storage"])
            collect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
