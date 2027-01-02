"""No live processes are inspected. The mock tree contains an unrelated job."""
from contextlib import contextmanager, redirect_stdout
import io
import json
import unittest
from unittest.mock import Mock, patch

import observe


JOB = b"44444.private-server"
GROUP = b"0::/pbs/private-job"
USER = 77777
STATUS = (b"Uid:\t77777 77777 77777 77777\nCpus_allowed_list:\t0-3,9\n"
          b"voluntary_ctxt_switches: 4\nnonvoluntary_ctxt_switches: 13\n")


def stat(name, parent, born=11111, ticks=22, threads=1, blocked=None):
    raw = f"123 ({name}) S {parent} " + "0 " * 9 + f"{ticks} 0 0 0 0 0 {threads} 0 {born} 0"
    if blocked is not None:
        raw += " 0" * 18 + f" {blocked} 0"
    return raw.encode()


def process(pid, name, ppid, children=b""):
    return {"stat": stat(name, ppid), "status": STATUS, "environ": b"PBS_JOBID=" + JOB,
            "cgroup": GROUP, "cwd": "/private/work/first/sampling/c0008/sph",
            f"task/{pid}/stat": stat(name, ppid), f"task/{pid}/status": STATUS,
            f"task/{pid}/schedstat": b"1000 1234 1", f"task/{pid}/children": children}


class ObserveTests(unittest.TestCase):
    def setUp(self):
        self.identity = (USER, GROUP, JOB)
        self.table = {12341: process(12341, "private)name", 2, b"12342"),
                      12342: process(12342, "xtb", 12341),
                      12343: process(12343, "other", 2)}
        self.seen, self.opens, self.candidates = {}, [], {}

        @contextmanager
        def fake(pid):
            self.opens.append(pid)
            if pid not in self.table:
                raise FileNotFoundError
            def read(key):
                if key not in self.table[pid]:
                    raise FileNotFoundError
                value = self.table[pid][key]
                return value() if callable(value) else value
            yield read, lambda: [int(key.split("/")[1]) for key in self.table[pid]
                                 if key.startswith("task/") and key.endswith("/stat")]
        self.enter_patch(patch.object(observe, "_process", fake))
        self.enter_patch(patch.object(observe.os, "getpid", return_value=54321))

    def enter_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def tree(self, prev=None, topology=None):
        rows, current, self.roles = observe._tree(12341, self.identity, self.seen, prev or {},
                                                  100, self.candidates, topology=topology)
        return rows, current

    def test_process_and_thread_deltas(self):
        with patch.object(observe.time, "monotonic", side_effect=[1., 1., 3., 3.]):
            rows, prev = self.tree()
            self.assertIsNone(rows[1]["cpu_pct"])
            self.table[12342].update({"stat": stat("xtb", 12341, ticks=422),
                                     "task/12342/stat": stat("xtb", 12341, ticks=422),
                                     "task/12342/schedstat": b"9 300001234 3",
                                     "task/12342/status": STATUS.replace(b": 13", b": 16")})
            rows, _ = self.tree(prev)
        self.assertEqual(self.opens, [12341, 12342] * 2)
        self.assertEqual(rows[1]["affinity_cpus"], 5)
        self.assertEqual(rows[1]["cpu_pct"], 200)
        self.assertEqual(rows[1]["involuntary_switches"], 3)
        self.assertEqual(rows[1]["runqueue_wait_s"], 0.3)
        self.assertEqual(rows[1]["threads_with_cpu_ticks"], 1)
        self.assertEqual(rows[1]["parent_seq"], rows[0]["process_seq"])
        self.assertEqual(self.roles["xtb"]["cpu_pct"], 200)

    def test_fail_closed(self):
        for key, value in (("status", STATUS.replace(b"77777", b"44444")),
                           ("cgroup", b"0::/other"), ("environ", b"PBS_JOBID=44445.private-server"),
                           ("environ", b""), ("stat", stat("xtb", 12343))):
            with self.subTest(key=key), patch.dict(self.table[12342], {key: value}):
                with self.assertRaises(PermissionError):
                    self.tree()
        with patch.object(observe, "_process", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.tree()

    def test_pid_reuse(self):
        self.tree()
        self.table[12341]["stat"] = stat("private)name", 2, born=11112)
        with self.assertRaises(PermissionError):
            self.tree()

    def test_missing_child(self):
        del self.table[12342]
        del self.table[12341]["task/12341/schedstat"]
        rows, _ = self.tree()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["runqueue_wait_s"])

    def test_unavailable_children_interface(self):
        del self.table[12341]["task/12341/children"]
        with self.assertRaises(PermissionError):
            self.tree()

    def test_pinned_threads(self):
        self.table[12342].update({"task/12344/stat": stat("xtb", 12341),
                                  "task/12344/status": STATUS.replace(b"0-3,9", b"2,7"),
                                  "task/12344/children": b""})
        rows, _ = self.tree()
        self.assertEqual(rows[1]["thread_affinity_union"], 6)
        self.assertEqual(rows[1]["thread_affinity_min"], 2)

    def test_equal_width_affinity_change_and_inheritance(self):
        rows, previous = self.tree()
        self.assertTrue(rows[1]["parent_main_affinity_same"])
        self.assertIsNone(rows[0]["main_affinity_changed"])
        self.assertIsNone(rows[0]["parent_main_affinity_same"])
        # Different processors, same count. Process and thread masks need not be equal.
        self.table[12341]["status"] = STATUS.replace(b"0-3,9", b"5-8,10")
        changed, _ = self.tree(previous)
        self.assertEqual(changed[0]["affinity_cpus"], rows[0]["affinity_cpus"])
        self.assertTrue(changed[0]["main_affinity_changed"])
        self.assertFalse(changed[1]["parent_main_affinity_same"])
        self.assertFalse(changed[1]["main_affinity_changed"])

    def test_thread_environment_and_candidate_transitions(self):
        self.table[12341]["stat"] = stat("python3.12", 2)
        self.table[12342]["environ"] += (b"\0OMP_NUM_THREADS=8, 1\0MKL_NUM_THREADS=1"
                                       b"\0OMP_PROC_BIND=SPREAD, close\0OMP_PLACES=private"
                                       b"\0KMP_AFFINITY=private"
                                       b"\0OPENBLAS_NUM_THREADS=private\0HOME=/private\0OTHER=98765")
        rows, last = self.tree()
        self.assertEqual(rows[1]["initial_threads"], dict(OMP_NUM_THREADS=[8, 1], MKL_NUM_THREADS=1,
                         OMP_PROC_BIND=["spread", "close"], OMP_PLACES_set=True,
                         KMP_AFFINITY_set=True, GOMP_CPU_AFFINITY_set=False))
        for v in (b"private", b"spread,true", b"primary,private", b"close," * 10):
            self.assertNotIn("OMP_PROC_BIND", observe._initial(b"OMP_PROC_BIND=" + v)[1])
        self.assertEqual(rows[1]["stage"], "xtb_sph")
        self.assertEqual(rows[1]["conformer"], 8)
        self.assertNotIn("conformer", rows[0])
        self.assertEqual(rows[1]["first_seen_candidate"], 1)
        self.assertEqual(rows[0]["role"], "python")
        self.assertNotRegex(json.dumps(rows), r"98765|private|first/|44444")
        self.table[12342]["cwd"] = "/private/work/first/conformers/c0001/sph"
        changed, last = self.tree(last)
        self.assertEqual(changed[1]["stage"], "xtb_endpoint_sph")
        self.assertEqual(changed[1]["conformer"], 1)
        self.assertEqual(changed[1]["first_seen_candidate"], 1)
        self.assertIsNone(changed[1]["cpu_pct"])
        self.table[12341]["task/12341/children"] = b"12345"
        self.table[12345] = process(12345, "xtb", 12341)
        self.table[12345]["cwd"] = "/private/work/second/sampling/c0001/alpb"
        new, _ = self.tree(last)
        self.assertEqual(new[0]["process_seq"], rows[0]["process_seq"])
        self.assertNotEqual(new[1]["process_seq"], rows[1]["process_seq"])
        self.assertEqual(new[1]["first_seen_candidate"], 2)
        self.assertIsNone(new[1]["cpu_pct"])

    def test_only_exact_conformer_parent_and_known_tool_stage(self):
        child = self.table[12342]
        child["io"] = b"read_bytes: 150\n"
        _, previous = self.tree()
        child["cwd"] = "/private/work/first/sampling/c000000017/sph"
        changed, _ = self.tree(previous)
        self.assertEqual(changed[1]["conformer"], 17)
        self.assertEqual(changed[1]["first_seen_candidate"], 1)
        self.assertIsNone(changed[1]["io_read_bytes"])
        for suffix in ("c5/tmp/sph", "c5/unknown", "c5/freq", "c5a/sph",
                       "c0000000001/sph", "c５/sph", "C1/sph"):
            child["cwd"] = "/private/work/first/sampling/" + suffix
            rows, _ = self.tree()
            self.assertNotIn("conformer", rows[1])
            self.assertNotIn("private", json.dumps(rows))

    def test_orca_mpi_union_excludes_driver_and_avoids_double_count(self):
        self.table[12342] = process(12342, "orca", 12341, b"12345 12346")
        for pid in (12345, 12346):
            p = self.table[pid] = process(pid, "orca_scf_mpi", 12342)
            p["environ"] += b"\0OMPI_COMM_WORLD_RANK=1"
            p[f"task/{pid}/status"] = STATUS.replace(b"0-3,9", b"0-1")
        for pid in (12342, 12345, 12346):
            self.table[pid]["cwd"] = "/work/name/conformers/c0002/freq"
        with patch.object(observe.time, "monotonic", return_value=0.0):
            rows, previous = self.tree()
        self.assertEqual(rows[1]["stage"], "orca_freq")
        self.assertEqual([r["conformer"] for r in rows[1:]], [2, 2, 2])
        self.assertEqual(self.roles["orca"]["thread_affinity_union"], 5)
        self.assertEqual(self.roles["orca_mpi"], dict(processes=2, measured_processes=0,
                         thread_affinity_union=2, cpu_pct=None, members_changed=None,
                         rank_coverage="ambiguous", ranks_seen=1, world_size=None,
                         main_shared_cpus=None, main_masks_changed=None,
                         numa=dict(assessed_threads=0, disjoint_threads=0, unknown_threads=2, changed=None),
                         thread_affinity_union_changed=None))
        self.table[12346]["task/12346/status"] = STATUS.replace(b"0-3,9", b"2-3")
        with patch.object(observe.time, "monotonic", return_value=1.0):
            self.tree(previous)
        self.assertEqual(self.roles["orca_mpi"]["thread_affinity_union"], 4)
        self.assertTrue(self.roles["orca_mpi"]["thread_affinity_union_changed"])
        self.assertFalse(self.roles["orca_mpi"]["members_changed"])
        self.assertEqual(self.roles["orca_mpi"]["measured_processes"], 2)

    def test_equal_width_mpi_rebinding_and_rank_replacement(self):
        self.table[12342] = process(12342, "orca", 12341, b"12345 12346")
        for pid in (12345, 12346, 12347):
            p = self.table[pid] = process(pid, "orca_scf_mpi", 12342)
            p["environ"] += b"\0OMPI_COMM_WORLD_RANK=1"
            p[f"task/{pid}/status"] = STATUS.replace(b"0-3,9", b"1-2")
        _, first = self.tree()
        for pid in (12345, 12346, 12347):
            self.table[pid][f"task/{pid}/status"] = STATUS.replace(b"0-3,9", b"8-9")
        rows, second = self.tree(first)
        self.assertFalse(self.roles["orca_mpi"]["members_changed"])
        self.assertEqual(self.roles["orca_mpi"]["thread_affinity_union"], 2)
        self.assertTrue(self.roles["orca_mpi"]["thread_affinity_union_changed"])
        self.assertTrue(all(r["thread_affinity_union_changed"] for r in rows if r["role"] == "orca_mpi"))
        self.assertNotRegex(json.dumps([rows, self.roles]), r"8-9|1-2|1234[1-7]")
        self.table[12342]["task/12342/children"] = b"12345 12347"
        self.tree(second)
        self.assertTrue(self.roles["orca_mpi"]["members_changed"])
        self.assertFalse(self.roles["orca_mpi"]["thread_affinity_union_changed"])

    def mpi_pair(self):
        self.table[12342] = process(12342, "orca", 12341, b"12345 12346")
        for rank, pid in enumerate((12345, 12346)):
            p = self.table[pid] = process(pid, "orca_scf_mpi", 12342)
            p["cwd"] = "/work/private/conformers/c0001/freq"
            p["environ"] += b"\0OMPI_COMM_WORLD_RANK=%d\0OMPI_COMM_WORLD_SIZE=2" % rank
            p["status"] = p[f"task/{pid}/status"] = STATUS.replace(
                b"0-3,9", (b"8930-8931", b"8932-8933")[rank])

    def test_mpi_coverage_and_leader_swap_without_union_change(self):
        self.mpi_pair()
        rows, first = self.tree()
        role = self.roles["orca_mpi"]
        self.assertEqual(role["rank_coverage"], "complete")
        self.assertEqual(role["ranks_seen"], role["world_size"])
        self.assertEqual(role["main_shared_cpus"], 0)
        self.assertIsNone(role["main_masks_changed"])
        self.assertEqual(sorted((r["mpi_rank"], r["mpi_size"]) for r in rows[2:]), [(0, 2), (1, 2)])
        self.assertNotRegex(json.dumps([role, rows]), r"893[0-3]|1234[1-6]|private|OMPI_COMM")
        a, b = self.table[12345], self.table[12346]
        a["status"], b["status"] = b["status"], a["status"]
        a["task/12345/status"], b["task/12346/status"] = a["status"], b["status"]
        _, second = self.tree(first)
        role = self.roles["orca_mpi"]
        self.assertFalse(role["thread_affinity_union_changed"])
        self.assertEqual(role["main_masks_changed"], 2)
        a["status"] = b["status"]
        _, third = self.tree(second)
        self.assertEqual(self.roles["orca_mpi"]["main_shared_cpus"], 2)
        self.assertEqual(self.roles["orca_mpi"]["main_masks_changed"], 1)
        a["environ"], b["environ"] = b["environ"], a["environ"]
        rows, _ = self.tree(third)
        self.assertIsNone(self.roles["orca_mpi"]["main_masks_changed"])
        self.assertIsNone(rows[-1]["cpu_pct"])

    def test_mpi_subset_and_missing_masks(self):
        self.mpi_pair()
        _, first = self.tree()
        self.table[12342]["task/12342/children"] = b"12346"
        _, second = self.tree(first)
        role = self.roles["orca_mpi"]
        self.assertEqual(role["rank_coverage"], "partial")
        self.assertEqual((role["ranks_seen"], role["world_size"]), (1, 2))
        self.assertIsNone(role["main_masks_changed"])
        self.table[12346]["status"] = STATUS.splitlines(keepends=True)[0]
        self.tree(second)
        self.assertIsNone(self.roles["orca_mpi"]["main_shared_cpus"])
        self.assertIsNone(self.roles["orca_mpi"]["main_masks_changed"])

    def test_mpi_conflicting_or_missing_environment(self):
        self.mpi_pair()
        p = self.table[12346]
        rank = b"\0OMPI_COMM_WORLD_RANK="
        size = b"\0OMPI_COMM_WORLD_SIZE="
        for suffix, expected in (
                (rank+b"1", "unknown"), (rank+b"1"+size+b"0", "unknown"),
                (rank+b"1"+size+b"2"+size+b"2", "unknown"), (rank+b"1"+size+b"private", "unknown"),
                (rank+b"1"+size+b"3", "ambiguous"), (rank+b"0"+size+b"2", "ambiguous"),
                (rank+b"2"+size+b"2", "ambiguous"), (rank+b"1"+rank+b"0"+size+b"2", "ambiguous")):
            with self.subTest(suffix=suffix):
                p["environ"] = b"PBS_JOBID=" + JOB + suffix
                rows, _ = self.tree()
                role = self.roles["orca_mpi"]
                self.assertEqual(role["rank_coverage"], expected)
                self.assertIsNone(role["main_shared_cpus"])
                self.assertNotIn("private", json.dumps(rows))
        for bad in (b"1x", b"1\n", b" 1", b"-1", b"12345678"):
            self.assertIs(observe._initial(rank + bad)[2], False)

    def test_mpi_different_launchers_cannot_make_one_complete_world(self):
        self.mpi_pair()
        self.table[12342]["task/12342/children"] = b"12347 12348"
        for launcher, pid in ((12347, 12345), (12348, 12346)):
            self.table[launcher] = process(launcher, "mpirun", 12342, str(pid).encode())
            self.table[pid]["stat"] = stat("orca_scf_mpi", launcher)
        self.tree()
        self.assertEqual(self.roles["orca_mpi"]["rank_coverage"], "ambiguous")
        self.assertIsNone(self.roles["orca_mpi"]["main_shared_cpus"])

    def topology(self, reverse=False):
        files = {"cpu/online": b"0-3", "node/online": b"713-714", "node/has_memory": b"713-714",
                 "node/node713/cpulist": b"2-3" if reverse else b"0-1",
                 "node/node714/cpulist": b"0-1" if reverse else b"2-3"}
        with patch.object(observe.numa_topology, "_read", side_effect=files.__getitem__):
            snapshot = observe.numa_topology.Topology().snapshot()
        self.assertIsNotNone(snapshot)
        return snapshot

    def masks(self, pid, cpus, mems, tid=None):
        status = STATUS.replace(b"0-3,9", cpus) + b"Mems_allowed_list:\t" + mems + b"\n"
        if tid is None:
            self.table[pid]["status"] = status
        self.table[pid][f"task/{tid or pid}/status"] = status

    def expect_numa(self, role, assessed, disjoint, unknown, changed):
        self.assertEqual(self.roles[role]["numa"], dict(assessed_threads=assessed, disjoint_threads=disjoint,
                                                        unknown_threads=unknown, changed=changed))

    def test_numa_only_memory_mask_changes_and_no_raw_export(self):
        topo = self.topology()
        last = None
        for mems, disjoint, changed in [(b"713", 0, None), (b"714", 1, True), (b"714", 1, False),
                                        (b"713-714", 0, True), (b"713", 0, True)]:
            self.masks(12342, b"0-1", mems)
            rows, last = self.tree(last, topo)
            self.expect_numa("xtb", 1, disjoint, 0, changed)
            self.assertNotIn("numa", rows[1])
            self.assertNotRegex(json.dumps([rows, self.roles]), r"713|714|0-1|Mems|private|12342")
            if changed is not None:
                self.assertFalse(rows[1]["main_affinity_changed"])
                self.assertFalse(self.roles["xtb"]["thread_affinity_union_changed"])
        _, last = self.tree(last, self.topology(reverse=True))
        self.expect_numa("xtb", 1, 1, 0, None)
        _, last = self.tree(last, None)
        self.expect_numa("xtb", 0, 0, 1, None)
        self.tree(last, topo)
        self.expect_numa("xtb", 1, 0, 0, None)

    def test_numa_per_thread_not_union_and_equal_count_swaps(self):
        topo = self.topology()
        p = self.table[12342]
        p.update({"stat": stat("xtb", 12341, threads=2), "task/12344/stat": stat("xtb", 12341),
                  "task/12344/children": b""})
        self.masks(12342, b"0-1", b"714")
        self.masks(12342, b"2-3", b"713", 12344)
        _, prev = self.tree(topology=topo)
        self.expect_numa("xtb", 2, 2, 0, None)
        self.masks(12342, b"2-3", b"713")
        self.masks(12342, b"0-1", b"714", 12344)
        _, prev = self.tree(prev, topo)
        self.expect_numa("xtb", 2, 2, 0, True)
        p["task/12344/stat"] = stat("xtb", 12341, born=22222)
        _, prev = self.tree(prev, topo)
        self.expect_numa("xtb", 2, 2, 0, None)
        p["cwd"] = "/private/B/sampling/c0008/sph"
        _, prev = self.tree(prev, topo)
        self.expect_numa("xtb", 2, 2, 0, None)
        for failure in (PermissionError, FileNotFoundError):
            p["task/12344/status"] = Mock(side_effect=failure)
            _, prev = self.tree(prev, topo)
            self.expect_numa("xtb", 1, 1, 1, None)
        p["status"] = Mock(side_effect=PermissionError)
        with self.assertRaises(PermissionError):
            self.tree(prev, topo)

    def test_numa_ambiguous_leader_and_missing_threads(self):
        topo = self.topology()
        self.masks(12342, b"0", b"713")
        _, prev = self.tree(topology=topo)
        self.masks(12342, b"0", b"714", 12342)  # Leader changed within a scan.
        _, prev = self.tree(prev, topo)
        self.expect_numa("xtb", 0, 0, 1, None)
        self.masks(12342, b"0", b"714")
        self.table[12342]["stat"] = stat("xtb", 12341, threads=3)
        self.tree(prev, topo)
        self.expect_numa("xtb", 1, 1, 2, None)

    def test_numa_mpi_coverage_and_driver_are_separate(self):
        self.mpi_pair()
        topo = self.topology()
        self.masks(12342, b"0,3", b"713")
        self.masks(12345, b"0", b"713")
        self.masks(12346, b"1", b"714")
        _, prev = self.tree(topology=topo)
        self.expect_numa("orca", 1, 0, 0, None)
        self.expect_numa("orca_mpi", 2, 1, 0, None)
        self.masks(12345, b"0", b"714")
        _, prev = self.tree(prev, topo)
        self.expect_numa("orca", 1, 0, 0, False)
        self.expect_numa("orca_mpi", 2, 2, 0, True)
        self.table[12342]["task/12342/children"] = b"12345"
        _, prev = self.tree(prev, topo)
        self.expect_numa("orca_mpi", 1, 1, 0, None)
        self.masks(12345, b"0", b"713")
        self.tree(prev, topo)
        self.expect_numa("orca_mpi", 1, 0, 0, None)

    def test_numa_live_reads_existing_status_once_and_one_topology(self):
        topo = self.topology()
        self.masks(12342, b"2", b"713")
        p = self.table[12342]
        value = p["task/12342/status"]
        p["task/12342/status"] = Mock(return_value=value)
        stream = io.StringIO()
        node = dict(pbs_hosts=1, pbs_matches_node=True)
        with patch.object(observe, "_job", return_value=self.identity), \
                patch.object(observe.numa_topology.Topology, "snapshot", return_value=topo) as snapshot, \
                patch.object(observe.nodeinfo, "snapshot", return_value=node), \
                patch.object(observe.os, "sysconf", return_value=100, create=True), redirect_stdout(stream):
            observe.observe(12341, 2., 1)
        snapshot.assert_called_once_with()
        p["task/12342/status"].assert_called_once_with()
        self.roles = json.loads(stream.getvalue())["by_role"]
        self.expect_numa("xtb", 1, 1, 0, None)
        self.assertNotIn("numa", self.roles["other"])

    def test_worker_thread_moves_without_leader_change(self):
        p = self.table[12342]
        p.update({"stat": stat("xtb", 12341, threads=2),
                  "task/12344/stat": stat("xtb", 12341),
                  "task/12344/status": STATUS.replace(b"0-3,9", b"7"), "task/12344/children": b""})
        _, first = self.tree()
        p["task/12344/status"] = STATUS.replace(b"0-3,9", b"8")
        rows, second = self.tree(first)
        self.assertFalse(rows[1]["main_affinity_changed"])
        self.assertEqual(rows[1]["thread_affinity_union"], 6)
        self.assertTrue(rows[1]["thread_affinity_union_changed"])
        p["task/12344/status"] = b""
        rows, _ = self.tree(second)
        self.assertIsNone(rows[1]["thread_affinity_union_changed"])
        self.assertIsNone(self.roles["xtb"]["thread_affinity_union_changed"])

    def test_io_wait_deltas_and_counter_reset(self):
        p = self.table[12342]
        p["io"] = b"read_bytes: 80\nwrite_bytes: 3\nrchar: 450\nwchar: 123\n"
        p["task/12342/stat"] = stat("xtb", 12341, blocked=5)
        rows, first = self.tree()
        self.assertIsNone(rows[1]["io_read_bytes"])
        self.assertIsNone(rows[1]["blkio_delay_s"])
        p["io"] = b"read_bytes: 108\nwrite_bytes: 3\nrchar: 455\nwchar: 7\n"
        p["task/12342/stat"] = stat("xtb", 12341, blocked=17)
        rows, second = self.tree(first)
        self.assertEqual(rows[1]["io_read_bytes"], 28)
        self.assertEqual(rows[1]["io_write_bytes"], 0)
        self.assertEqual(rows[1]["io_rchar"], 5)
        self.assertIsNone(rows[1]["io_wchar"])
        self.assertEqual(rows[1]["blkio_delay_s"], .12)
        p["task/12342/stat"] = stat("xtb", 12341, blocked=1)
        rows, _ = self.tree(second)
        self.assertIsNone(rows[1]["blkio_delay_s"])

    def test_optional_counter_denial_is_not_an_identity_failure(self):
        child = self.table[12342]
        child["io"] = Mock(side_effect=PermissionError)
        child["task/12342/schedstat"] = Mock(side_effect=PermissionError)
        _, first = self.tree()
        rows, _ = self.tree(first)
        for field in ("io_read_bytes", "io_write_bytes", "io_rchar", "io_wchar",
                      "blkio_delay_s", "runqueue_wait_s"):
            self.assertIsNone(rows[1][field])
        child["cgroup"] = b"0::/other"
        with self.assertRaises(PermissionError):
            self.tree(first)

    def test_short_lived_child(self):
        child = self.table[12342]
        def exiting():
            child["stat"] = stat("xtb", 12341).replace(b") S ", b") Z ")
            return b""
        child["environ"] = exiting
        rows, _ = self.tree()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("xtb", self.roles)

    @patch.object(observe.time, "sleep")
    def test_transient_identity_is_rechecked_on_same_handle(self, sleep):
        child = self.table[12342]
        good = child["environ"]
        for transient in (b"", PermissionError()):
            with self.subTest(transient=transient):
                self.opens.clear()
                sleep.reset_mock()
                child["environ"] = Mock(side_effect=[transient, good])
                rows, _ = self.tree()
                self.assertEqual(self.opens, [12341, 12342])
                sleep.assert_called_once_with(.01)
                self.assertEqual(rows[1]["role"], "xtb")
        child["environ"] = Mock(side_effect=[PermissionError(), FileNotFoundError()])
        rows, _ = self.tree()
        self.assertEqual(len(rows), 1)

    @patch.object(observe.time, "sleep")
    def test_retry_cannot_bypass_membership(self, sleep):
        child = self.table[12342]
        for value, attempts in ((b"PBS_JOBID=1.other", 1), (b"", 2), (PermissionError(), 2)):
            with self.subTest(value=value):
                changed = Mock(side_effect=[value, value])
                with patch.dict(child, environ=changed), self.assertRaises(PermissionError):
                    self.tree()
                self.assertEqual(changed.call_count, attempts)
        for key, value in (("stat", stat("xtb", 12341, born=11112)),
                           ("stat", stat("xtb", 12343)), ("cgroup", b"0::/other"),
                           ("status", STATUS.replace(b"77777", b"44444"))):
            with self.subTest(key=key):
                changed = Mock(side_effect=[child[key], value])
                env = Mock(side_effect=[b"", child["environ"]])
                with patch.dict(child, {key: changed, "environ": env}), self.assertRaises(PermissionError):
                    self.tree()
                self.assertEqual(env.call_count, 1)

    def test_anonymous_json(self):
        node = dict(pbs_hosts=1, pbs_matches_node=True)
        out = io.StringIO()
        with patch.object(observe, "_job", return_value=self.identity), \
                patch.object(observe.time, "time", return_value=1000.), \
                patch.object(observe.nodeinfo, "snapshot", return_value=node), \
                patch.object(observe.os, "sysconf", return_value=100, create=True), redirect_stdout(out):
            observe.observe(12341, 10., 1)
            node["pbs_matches_node"] = False
            with self.assertRaises(PermissionError):
                observe.observe(12341, 10., 1)
        data = json.loads(out.getvalue())
        self.assertEqual([r["kind"] for r in data["processes"]], ["other", "xtb"])
        self.assertNotRegex(out.getvalue(), r"private|pid|77777|1234[12]|/pbs|44444")


if __name__ == "__main__":
    unittest.main()
