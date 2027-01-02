"""History and module timings are distinct from the exact input-and-receipt comparison."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import probe
from test_probe import ORCA, XTB, write


class Stages(unittest.TestCase):
    def test_clustering_shares_crest_directory(self):
        event = dict(cwd="a/sampling/crest_gff", argv=["isostat", "-nt", "8"],
                     log=r"old\sampling\crest_gff\isostat.log")
        self.assertEqual(probe.event_class(event), "isostat")

    def test_event_inventory_parity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            ids = ("hidden_a", "hidden_b")
            write(root/"job.json", dict(output="out", cores=8,
                  candidates=[dict(id=i, input="x.sdf") for i in ids]))
            steps = [("sampling/c0001/sph", "xtb_sph"),
                     ("conformers/c0001/sph", "xtb_endpoint_sph"),
                     ("conformers/c0001/nmrNMR_fast", "orca_nmrNMR_fast"),
                     ("conformers/c0001/nmrNMR_acc", "orca_nmrNMR_acc"),
                     ("sampling/crest_v4", "crest_v4")]
            lines = []
            # Interleave candidates. First seen is not necessarily the first configured candidate.
            for path, kind in steps:
                for i, cid in reversed(list(enumerate(ids, 1))):
                    orca = kind.startswith("orca")
                    filename = "nmr.log" if orca else "run.log"
                    write(root/"out"/cid/path/filename, ORCA if orca else XTB)
                    cwd = f"/old/hidden/out/{cid}/{path}"
                    if i == 2:
                        cwd = cwd.replace("/", "\\")
                    argv = ["orca", "nmr.inp"] if orca else ["xtb", "s.xyz", "--gfn", "2"]
                    if kind == "crest_v4":
                        argv = ["crest", "--v4"]
                    for event, t in (("started", 0), ("finished", i)):
                        lines.append(json.dumps(dict(cwd=cwd, log=filename, argv=argv, event=event,
                                     returncode=0, time=f"2027-01-01 00:00:0{t}")))
            lines.append(json.dumps(dict(cwd="/old/unknown/sampling/c0001/sph", log="unknown",
                         event="started", time="2027-01-01 00:00:00", argv=["xtb", "s.xyz", "--gfn"])))
            write(root/"运行日志/software_events.jsonl", "\n".join(lines))
            doc = probe.scan(root)
            history = doc["events_all_history"]
            self.assertEqual(history["first_seen_order"], [2, 1])
            self.assertEqual(history["unassigned"]["xtb_sph"]["started"], 1)
            self.assertNotIn("hidden", json.dumps(doc))
            self.assertEqual(set(history["by_kind"]), {k for _, k in steps})
            for item in doc["candidates"]:
                events = history["by_candidate"][str(item["index"])]
                self.assertEqual(set(item["inventory"]), set(events))
                for _, kind in steps:
                    self.assertEqual(events[kind]["ok_elapsed_whole_s"]["total"], item["index"])
                    self.assertEqual(item["inventory"][kind]["logs"], 1)

    def test_orca_modules_are_not_added_to_total(self):
        table = """Timings for individual modules:
SCF iterations ... 2.000 sec (= 0.033 min)
SCF Response ... 3.000 sec
Startup calculation ... 0.000 sec
Private label ... 2.0 sec
"""
        body = "Program running with 8 parallel MPI-processes\n" + ORCA.replace("****ORCA", table + "****ORCA")
        raw = probe.parse_log(body, "orca")
        self.assertEqual(raw["engine_wall_s"], 90123.284)
        self.assertEqual(raw["orca_modules_s"], {"scf_iterations": 2., "scf_response": 3., "startup": 0.})
        self.assertEqual(raw["mpi_reports"], [8])
        self.assertNotIn("orca_modules_s", probe.parse_log("SCF iterations ... 5 sec\n" + ORCA, "orca"))
        self.assertNotIn("scf_response", probe.orca_modules(table + "SCF Response ... 6 sec\n"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            write(root/"job.json", dict(output="out", cores=8, candidates=[dict(id="c",input="a.sdf")]))
            folder = root/"out/c/conformers/c0001/freq"
            deck = folder/"job.inp"
            log = folder/"job.log"
            write(deck, "%pal nprocs 8 end")
            def scan(text):
                write(log, text)
                write(folder/"receipt.json", dict(input_sha256=hashlib.sha256(deck.read_bytes()).hexdigest(),
                                                  output_sha256=hashlib.sha256(log.read_bytes()).hexdigest()))
                return probe.scan(root)
            old = scan(body)
            new = scan(body.replace("2.000 sec", "8.000 sec"))
            group = probe.compare(old,new)["groups"]["orca_freq"]
            self.assertEqual(group["median_matched_ratio"], 1.)
            self.assertEqual(group["orca_modules"]["scf_iterations"]["median_matched_ratio"], 4.)
            self.assertNotIn("startup", group["orca_modules"])
            other = scan(body.replace("8 parallel", "2 parallel"))
            self.assertEqual(probe.compare(old, other)["groups"]["orca_freq"]["matched_cases"], 0)


class InterpreterTests(unittest.TestCase):
    def test_bench_entry(self):
        path = Path(__file__).resolve().with_name("bench.pbs")
        self.assertIn('"${ACN_PYTHON:-${CONFONMR_PYTHON:-python3}}"', path.read_text(encoding="utf8"))
        if os.name != "posix":
            return  # Windows checks the shell expression. Linux executes all three arms.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("chosen", "from runtime", "python3"):
                stub = root/name
                write(stub, '#!/bin/sh\nprintf "%s" "$(basename "$0")"\n')
                stub.chmod(0o700)
            runtime = root/"runtime.sh"
            write(runtime, 'export CONFONMR_PYTHON="$PBS_O_WORKDIR/from runtime"\n')
            env = dict(PATH=f"{root}:/usr/bin:/bin", PBS_O_WORKDIR=directory, PBS_JOBID="1.mock",
                       ACN_XTB="not-used", ACN_RUNTIME=str(runtime), ACN_PYTHON=str(root/"chosen"))
            for expected in ("chosen", "from runtime", "python3"):
                out = subprocess.check_output(["bash", str(path)], env=env, text=True)
                target = root/out.strip().split(": ", 1)[1]
                self.assertEqual(target.read_text(), expected)
                env.pop("ACN_PYTHON" if expected == "chosen" else "ACN_RUNTIME", None)


if __name__ == "__main__":
    unittest.main()
