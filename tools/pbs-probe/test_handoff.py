"""Synthetic two-second handoffs, using no real allocations or runtime libraries."""
from contextlib import contextmanager, redirect_stdout
import io
import json
import unittest
from unittest.mock import patch

import handoff
import observe
from test_observe import GROUP, JOB, STATUS, USER, process, stat


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = process(10001, "python3", 1, b"10002")
        self.child = process(10002, "xtb", 10001)
        self.child["cwd"] = "/private/A/sampling/c0001/opt"
        self.table = {10001: self.root, 10002: self.child}
        self.identity = USER, GROUP, JOB
        self.clock = 0.

        @contextmanager
        def pinned(pid):
            if pid not in self.table:
                raise FileNotFoundError
            def read(key):
                if key not in self.table[pid]:
                    raise FileNotFoundError
                return self.table[pid][key]
            read.directory = 55
            yield read, lambda: [pid]

        for p in (patch.object(observe, "_process", pinned),
                  patch.object(observe, "_job", return_value=self.identity),
                  patch.object(observe.nodeinfo, "snapshot", return_value=dict(pbs_hosts=1, pbs_matches_node=True)),
                  patch.object(observe.os, "getpid", return_value=999),
                  patch.object(observe.os, "sysconf", return_value=100, create=True),
                  patch.object(observe.time, "monotonic", lambda: self.clock),
                  patch.object(observe.time, "time", lambda: 700 + self.clock)):
            p.start()
            self.addCleanup(p.stop)

    def capture(self, change, *, detail=True):
        def sleep(delta):
            self.clock += delta
            change()
        stream = io.StringIO()
        with patch.object(observe.time, "sleep", sleep), redirect_stdout(stream):
            observe.observe(10001, 2., 2, detail=detail)
        self.assertEqual(self.clock, 2)
        self.assertNotRegex(stream.getvalue(), r"1000[1-4]|private|44444|77777|/opt|0-3,9")
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    def test_between_frames_parent_change_short_child_and_next_candidate(self):
        def change():
            if self.clock == .25:
                self.root["task/10001/children"] = b""
                self.root["status"] = STATUS.replace(b"0-3,9", b"8")
            if self.clock == .75:
                p = self.table[10003] = process(10003, "xtb", 10001)
                p.update(status=self.root["status"], cwd="/private/A/sampling/c0001/alpb")
                self.root["task/10001/children"] = b"10003"
            if self.clock == 1.:
                self.root["task/10001/children"] = b""
            if self.clock == 1.5:
                p = self.table[10004] = process(10004, "xtb", 10001)
                p.update(status=STATUS, cwd="/private/B/sampling/c0001/opt")
                self.root["task/10001/children"] = b"10004"
                fields = stat("python3", 1).split()
                fields[15:17] = b"27", b"5"
                self.root["stat"] = b" ".join(fields)
        with patch.object(handoff, "_mapping", side_effect=["not_seen", "seen"]) as scan:
            first, second = self.capture(change)
        a, b = first["handoff"], second["handoff"]
        self.assertEqual(a["extra_checks"], 0)
        self.assertEqual(b["extra_checks"], 7)
        self.assertEqual(a["events"][0]["torch_mapping"], "not_seen")
        self.assertEqual(b["events"][0]["previous_parent_cpus"], 5)
        self.assertTrue(b["events"][0]["parent_mask_changed"])
        self.assertEqual(b["events"][0]["parent_cpus"], 1)
        mid, last = [e["child"] for e in b["events"] if "child" in e]
        self.assertEqual(mid["stage"], "xtb_alpb")
        self.assertEqual(mid["first_seen_candidate"], 1)
        self.assertTrue(mid["parent_main_affinity_same"] and mid["previous_parent_same"])
        self.assertEqual(b["events"][1]["torch_mapping"], "seen")
        self.assertEqual(scan.call_count, 2)
        self.assertEqual(last["first_seen_candidate"], 2)
        self.assertFalse(last["parent_main_affinity_same"])
        self.assertEqual(last["process_seq"], second["processes"][1]["process_seq"])
        self.assertIsNone(a["reaped_children_cpu_s"])
        self.assertEqual(b["reaped_children_cpu_s"], .32)

    def test_detail_memory_only_difference_with_same_clock_and_cpu_masks(self):
        files = {"cpu/online": b"0-3,9", "node/online": b"0-1", "node/has_memory": b"0-1",
                 "node/node0/cpulist": b"0-3,9", "node/node1/cpulist": b"\n"}
        def select(node):
            raw = STATUS + b"Mems_allowed_list:\t" + node + b"\n"
            self.child["status"] = self.child["task/10002/status"] = raw
        with patch.object(observe.numa_topology, "_read", side_effect=files.__getitem__) as read, \
                patch.object(handoff, "_mapping", return_value="not_seen"):
            select(b"0")
            base = self.capture(lambda: None)
            self.clock = 0.
            changed = self.capture(lambda: select(b"1"))
        self.assertEqual(read.call_count, 4 * 8)  # Full scans only, no topology I/O in pulses.
        self.assertEqual(base[0], changed[0])
        old = base[1]["by_role"]["xtb"].pop("numa")
        new = changed[1]["by_role"]["xtb"].pop("numa")
        self.assertEqual((old["disjoint_threads"], old["changed"]), (0, False))
        self.assertEqual((new["disjoint_threads"], new["changed"]), (1, True))
        self.assertEqual(base, changed)

    def test_mismatched_child_never_observed_in_pulse(self):
        def change():
            self.root["task/10001/children"] = b"10003"
            p = self.table[10003] = process(10003, "xtb", 10001)
            p["environ"] = b"PBS_JOBID=1234.other"
        with patch.object(handoff, "_mapping", return_value="unavailable"), self.assertRaises(PermissionError):
            self.capture(change)

    def test_log_only_for_validated_driver_and_basic_never_reads_detail(self):
        self.child["stat"] = stat("orca", 10001)
        self.child["cwd"] = "/private/A/conformers/c0001/freq"
        self.child["task/10002/children"] = b"10003"
        p = self.table[10003] = process(10003, "orca_scf_mpi", 10002)
        p["environ"] += b"\0OMPI_COMM_WORLD_RANK=0\0OMPI_COMM_WORLD_SIZE=1"
        p["cwd"] = self.child["cwd"]
        with patch.object(handoff.DriverLog, "sample", return_value={"status": "baseline"}) as log, \
                patch.object(handoff, "_mapping", return_value="seen") as scan:
            first, second = self.capture(lambda: None)
            self.assertEqual(log.call_count, 2)
            log.assert_called_with(55, self.child["cwd"], 2, USER)
            self.assertEqual(second["processes"][1]["orca_progress"]["status"], "baseline")
            self.assertNotIn("orca_progress", first["processes"][2])
            self.clock = 0.
            log.reset_mock()
            scan.reset_mock()
            first, second = self.capture(lambda: None, detail=False)
            self.assertNotIn("handoff", first)
            log.assert_not_called()
            scan.assert_not_called()

    def test_mapping_limits_and_partial_reads(self):
        for raw, expected in [(b"/secret/libtorch_cpu.so.txt\n", "not_seen"),
                              (b"x" * 65530 + b"/libtorch_python.so\n", "seen"),
                              (b"x" * handoff.MAP_LIMIT + b"/libtorch_cpu.so\n", "limited")]:
            with patch("os.open", return_value=55), patch("os.fdopen", return_value=io.BytesIO(raw)):
                self.assertEqual(handoff._mapping(55), expected)
        with patch("os.open", side_effect=PermissionError):
            self.assertEqual(handoff._mapping(55), "unavailable")

    def test_mapping_budget_survives_long_idle_phases(self):
        t = handoff.Handoff(10001, self.identity, {}, {})
        with patch.object(handoff, "_mapping", return_value="not_seen") as scan:
            t._check_mapping(scan, 0., "xtb_opt", False)
            for i in range(1, 1000):
                t._check_mapping(scan, i, "other", True)
            self.assertEqual(scan.call_count, 10)
            t._check_mapping(scan, 1001, "xtb_alpb", False)
            t._check_mapping(scan, 1002, "xtb_sph", False)
            self.assertEqual(scan.call_count, 11)


if __name__ == "__main__":
    unittest.main()
