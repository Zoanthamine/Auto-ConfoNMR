import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import bench
import probe

XTB = """ * xtb version 6.6.1 (rev)
    omp threads : 8
estimated CPU  time   0.03 min
estimated wall time   0.09 min
 total:
 * wall-time: 0 d,  0 h,  1 min,  1.125 sec
 *  cpu-time: 0 d,  0 h,  1 min,  2.000 sec
 * ratio c/w: 1.014 speedup
 SCF:
 * wall-time: 0 d,  0 h,  0 min,  0.042 sec
 *  cpu-time: 0 d,  0 h,  0 min,  0.014 sec
 * ratio c/w: 0.340 speedup
 analytical hessian:
 * wall-time: 0 d,  0 h,  0 min,  0.500 sec
normal termination of xtb
"""
ORCA = """Program Version 7.0.0
****ORCA TERMINATED NORMALLY****
TOTAL RUN TIME: 1 days 1 hours 2 minutes 3 seconds 284 msec
"""
CREST = """Version 3.0.2
 -T 4 (CPUs/Threads selected)
 * wall-time: 0 d, 0 h, 0 min, 0.001 sec
Wall Time Summary
 * wall-time: 0 d, 0 h, 0 min, 12.788 sec
 *  cpu-time: 0 d, 0 h, 0 min, 42.669 sec
 * ratio c/w: 3.337 speedup
 * Total number of energy+grad calls: 12996
 CREST terminated normally.
"""


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(content, str):
        content = json.dumps(content)
    path.write_text(content, encoding="utf8")


class CollectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.slow, self.normal = self.root/"slow project", self.root/"normal project"
        self.out = self.root/"reports"
        for project in (self.slow, self.normal):
            write(project/"job.json", dict(output="data", cores=8, protocol=probe.V62,
                  candidates=[dict(id="hidden", input="input.sdf")]))
            write(project/"data/hidden/sampling/c0001/sph/run.log", XTB)
        shutil.copyfile(Path(probe.__file__), self.root/"probe.py")

    def call(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", "probe.py", "collect", "--slow",
                               str(self.slow), "--out", str(self.out), *args],
                              cwd=self.root, capture_output=True, text=True)

    def test_single_file_cli_and_no_overwrite(self):
        result = self.call()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(schema="acn-collect-1",
                         files=["slow.json"], review_for_return=["slow.json"], no_stage_logs=[]))
        self.assertEqual([p.name for p in self.out.iterdir()], ["slow.json"])
        report = self.out/"slow.json"
        self.assertNotIn("hidden", report.read_text())
        write(report, "keep")
        self.assertNotEqual(self.call().returncode, 0)
        self.assertEqual(report.read_text(), "keep")

    def test_direction_and_read_only(self):
        path = self.slow/"data/hidden/sampling/c0001/sph/run.log"
        write(path, XTB.replace("1 min,  1.125", "10 min,  11.250"))
        def contents():
            return {p: p.read_bytes() for d in (self.slow,self.normal) for p in d.rglob("*") if p.is_file()}
        before = contents()
        result = self.call("--normal", str(self.normal))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(contents(), before)
        summary = json.loads(result.stdout)
        self.assertEqual(set(summary["files"]), {"normal.json", "slow.json", "compare.json"})
        self.assertEqual(set(summary["review_for_return"]), {"slow.json", "normal.json"})
        diff = json.loads((self.out/"compare.json").read_bytes())
        self.assertEqual(diff["groups"]["xtb_sph"]["median_ratio"], 10)

    def test_reject_invalid_destinations_or_repeated_sources(self):
        for out in (self.slow/"new", self.normal/"new"):
            with self.assertRaises(ValueError):
                probe.collect(self.slow, self.normal, out)
            self.assertFalse(out.exists())
        with self.assertRaises(ValueError):
            probe.collect(self.slow, self.slow, self.out)
        with self.assertRaises(FileNotFoundError):
            probe.collect(self.slow, self.root/"missing", self.out)
        self.assertFalse(self.out.exists())


class ScanTests(unittest.TestCase):
    def test_partial_or_abnormal(self):
        log = XTB.replace("normal termination", "abnormal termination")
        self.assertFalse(probe.parse_log(log, "xtb")["normal"])
        self.assertNotIn("engine_wall_s", probe.parse_log(CREST.split("Wall Time")[0], "crest"))
        for reason in ("8.5", "-8", "\n8"):
            row = probe.parse_log("omp threads : " + reason, "xtb")
            self.assertTrue(row["invalid_thread_report"])
            self.assertNotIn("thread_reports", row)
        self.assertTrue(probe.parse_log("normal termination of CREST", "crest")["normal"])

    def test_timers(self):
        xtb = probe.parse_log(XTB, "xtb")
        self.assertEqual(xtb["engine_wall_s"], 61.125)
        self.assertEqual(xtb["engine_cpu_s"], 62)
        self.assertEqual(xtb["reported_cpu_wall"], 1.014)
        self.assertEqual(xtb["hessian_wall_s"], 0.5)
        self.assertEqual(xtb["estimated_wall_min"], 0.09)
        self.assertNotIn("engine_wall_s", probe.parse_log(XTB.split("SCF:")[1], "xtb"))
        self.assertEqual(probe.parse_log(ORCA, "orca")["engine_wall_s"], 90123.284)
        crest = probe.parse_log(CREST, "crest")
        self.assertEqual(crest["energy_grad_calls"], 12996)
        self.assertEqual(crest["engine_wall_s"], 12.788)
        self.assertEqual(crest["thread_reports"], [4])

    def test_inventory_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            write(root/"inputs/private.sdf", "private coordinates")
            cfg = dict(output="过程文件", protocol=probe.V62, cores=8,
                       candidates=[dict(id="private", input="inputs/private.sdf")],
                       software=dict(xtb="/private", token="secret"))
            write(root/"job.json", cfg)
            write(root/"workflow/workflow_cli.py", "if enabled(cfg): f(refresh=False)")
            run = root/"过程文件/private"
            write(run/"v62_audit.json", dict(counts=dict(gfn2_opt=9, omol=7, sph=4, sp=3),
                  stages=dict(Freq=dict(wall_s=8, allocated_core_h=0.01, debug="private"))))
            def sha(path):
                return hashlib.sha256(path.read_bytes()).hexdigest()

            def xtb_receipt(folder):
                write(folder/"receipt.json", dict(argv=["/private", "s.xyz", "-P", "8"], wall_s=62.5,
                      input_sha256=sha(folder/"s.xyz"), outputs={"run.log": sha(folder/"run.log")}))

            for name in ("sampling/c0001/sph", "conformers/c0002/sph"):
                folder = run/name
                write(folder/"run.log", XTB)
                write(folder/"s.xyz", "private molecule")
                xtb_receipt(folder)
            for name in ("freq", "rescue_freq"):
                folder = run/"conformers/c0002"/name
                write(folder/"Orca_freq_private.log", ORCA)
                write(folder/"Orca_freq_private.inp", "%pal nprocs 8 end\nprivate\n" + name)
                write(folder/"receipt.json", dict(input_sha256=sha(folder/"Orca_freq_private.inp"),
                      output_sha256=sha(folder/"Orca_freq_private.log")))
            before = probe.scan(root)
            self.assertEqual(before["workflow"]["refresh_hint"], "deferred_if_v62")
            self.assertEqual(before["candidates"][0]["audit"]["expected_xtb_fresh"], 30)
            self.assertEqual(len(before["calls"]), 4)
            self.assertEqual(before["inventory"]["xtb_sph"]["receipt_s"]["total"], 62.5)
            self.assertFalse(before["events_all_history"]["present"])
            for sensitive in ("secret", "private", str(root)):
                self.assertNotIn(sensitive, json.dumps(before))
            write(run/"sampling/c0001/sph/run.log", XTB.replace("1 min,  1.125", "10 min,  11.250"))
            xtb_receipt(run/"sampling/c0001/sph")
            write(run/"conformers/c0002/freq/Orca_freq_private.inp", "%pal nprocs 8 end\nchanged")
            write(run/"conformers/c0002/rescue_freq/Orca_freq_private.log", ORCA.split("****")[0])
            after = probe.scan(root)
            diff = probe.compare(before, after)
            self.assertEqual(diff["groups"]["xtb_sph"]["median_matched_ratio"], 10)
            self.assertEqual(diff["groups"]["xtb_endpoint_sph"]["matched_cases"], 1)
            self.assertEqual(diff["groups"]["orca_freq"]["matched_cases"], 0)
            self.assertEqual(diff["groups"]["orca_rescue_freq"]["normal_timed_counts"], [1,0])
            write(run/"sampling/c0001/sph/run.log", XTB.replace("omp threads : 8", ""))
            xtb_receipt(run/"sampling/c0001/sph")
            self.assertEqual(probe.compare(before, probe.scan(root))["groups"]["xtb_sph"]["matched_cases"], 0)
            after["config"]["cores"] = 16
            self.assertEqual(probe.compare(before, after)["groups"]["xtb_sph"]["matched_cases"], 0)

    def test_history(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            def row(cwd, event, sec, code=0):
                return json.dumps(dict(cwd=cwd, log="out", event=event, returncode=code,
                                  time="2027-01-01 00:00:%02d" % sec, argv=["/private/orca"]))
            write(root/"运行日志/software_events.jsonl", "\n".join([
                row("a/freq","started",0), row("b/freq","started",2), row("a/freq","finished",5),
                row("b/freq","finished",6,1), row("c/freq","started",6), "{"]))
            hist = probe.events(root)
            self.assertEqual(hist["unfinished"], 1)
            self.assertEqual(hist["malformed"], 1)
            self.assertEqual(hist["by_kind"]["orca_freq"]["failed"], 1)
            self.assertEqual(hist["by_kind"]["orca_freq"]["ok_elapsed_whole_s"]["total"], 5)

    def test_escape(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            write(root/"job.json", dict(output="../", candidates=[dict(id="a")]))
            with self.assertRaises(ValueError):
                probe.scan(root)


class BenchTests(unittest.TestCase):
    def test_artifacts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root/"run.log", ORCA + "\nVIBRATIONAL FREQUENCIES")
            self.assertFalse(bench.completed(root, "freq"))
            write(root/"freq.hess", "hessian")
            self.assertTrue(bench.completed(root, "freq"))
            self.assertFalse(bench.completed(root, "sph"))

    def test_abba(self):
        self.assertEqual([n for _, (n, _, _) in bench.plan("scale", 4, 1)], [1,4,4,1])
        self.assertEqual([i for _, (_, _, i) in bench.plan("storage", 8, 1)], [0,1,1,0])
        self.assertEqual(len(bench.plan("repeat", 8, 3)), 3)
        rows = [dict(ok=True, arm=x, wall_s=t) for x,t in zip("ABBA",[7,1,3,9])]
        self.assertEqual(bench.summary(rows, "scale", 8)["parallel_efficiency"], .5)
        rows[1]["ok"] = False
        self.assertNotIn("parallel_efficiency", bench.summary(rows, "scale", 8))

    def test_pbs(self):
        info = dict(pbs_hosts=1, pbs_matches_node=True, pbs_slots=8, affinity_cpus=8,
                    quota_cores=2, physical_cores=4)
        with patch.dict("os.environ", {}, clear=True), self.assertRaises(ValueError):
            bench.limits(info,8,False)
        with patch.dict("os.environ", {"PBS_JOBID":"sample"}):
            self.assertEqual(bench.limits(info,8,False), ["physical_cores","quota_cores"])
            for alternate in (dict(pbs_hosts=2), dict(pbs_matches_node=False), dict(pbs_slots=4)):
                with self.assertRaises(ValueError):
                    bench.limits({**info, **alternate},8,False)

    def test_xyz(self):
        self.assertEqual(bench.geometry(Path(__file__).with_name("smoke.xyz"))[0], 9)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"s.xyz"
            for body in ("1\nn\nO nan 0 1\n", "1\nn\nC 0 1 1\nextra\n"):
                write(p, body)
                with self.assertRaises(ValueError):
                    bench.geometry(p)


if __name__ == "__main__":
    unittest.main()
