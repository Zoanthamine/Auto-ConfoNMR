"""CPU/node eligibility tests from synthetic sysfs and task status bytes."""
import unittest
from unittest.mock import patch

import numa_topology as numa


SYS = {"cpu/online": b"0-2,32\n", "node/online": b"0-1\n", "node/has_memory": b"0-1\n",
       "node/node0/cpulist": b"0-1\n", "node/node1/cpulist": b"2,32\n"}


def snapshot(changes=None):
    files = dict(SYS)
    files.update(changes or {})
    with patch.object(numa, "_read", files.__getitem__):
        return numa.Topology().snapshot()


def status(cpus=b"0-1", mems=b"1"):
    return b"Name:\tprivate\nCpus_allowed_list:\t" + cpus + b"\nMems_allowed_list:\t" + mems + b"\n"


class TopologyTests(unittest.TestCase):
    def test_list_limits_and_order(self):
        self.assertEqual(numa.cpulist(b"0-2,4,6-7\n"), {0, 1, 2, 4, 6, 7})
        for raw in (None, b"", b"1,,2", b"1-2,2", b"-1", b"0-2-5", b"1x", b"1,0", b"3-2",
                    b"0-65536", b"2" * 90000, b"4\n6", b"1, 2", b"1,"):
            with self.subTest(raw=str(raw)[:30]):
                self.assertEqual(numa.cpulist(raw), set())

    def test_global_snapshot_is_stable_and_read_only(self):
        a = snapshot()
        self.assertEqual(a, snapshot())
        self.assertEqual(a.cpu_nodes[32], 1)
        with self.assertRaises(TypeError):
            a.cpu_nodes[2] = 0
        self.assertNotEqual(a, snapshot({"node/node1/cpulist": b"1,32", "node/node0/cpulist": b"0,2"}))
        for field, bad in (("cpu/online", b"0-3,3"), ("node/online", b"0"),
                           ("node/online", b"0-10000"),
                           ("node/has_memory", b"0-2"), ("node/has_memory", b"")):
            with self.subTest(field=field):
                self.assertIsNone(snapshot({field: bad}))
        for error in (PermissionError, FileNotFoundError):
            with patch.object(numa, "_read", side_effect=error):
                self.assertIsNone(numa.Topology().snapshot())

    def test_partial_topology_keeps_independently_known_threads(self):
        # One disjoint thread remains assessable even if another CPU is unmapped.
        topo = snapshot({"cpu/online": b"0-3,32"})
        self.assertTrue(numa.placement(status(b"0"), {0}, topo)[2])
        self.assertIsNone(numa.placement(status(b"3"), {3}, topo))
        # A known overlap or disjoint subset must not decide a mixed mask.
        self.assertIsNone(numa.placement(status(b"0,3"), {0, 3}, topo))
        self.assertIsNone(numa.placement(status(b"2-3"), {2, 3}, topo))
        self.assertNotEqual(topo, snapshot())

    def test_conflict_is_per_cpu_and_cannot_be_overwritten(self):
        topo = snapshot({"node/online": b"0-2", "node/node1/cpulist": b"1-2,32",
                         "node/node2/cpulist": b"1"})
        self.assertIsNone(numa.placement(status(b"1"), {1}, topo))
        self.assertTrue(numa.placement(status(b"0"), {0}, topo)[2])
        self.assertFalse(numa.placement(status(b"2"), {2}, topo)[2])
        self.assertIsNone(snapshot({"node/node0/cpulist": b"0-2,32",
                                    "node/node1/cpulist": b"0-2,32"}))

    def test_missing_node_or_malformed_list_cannot_fill_unknown_cpus(self):
        def denied(path):
            if path == "node/node1/cpulist":
                raise PermissionError
            return SYS[path]
        with patch.object(numa, "_read", denied):
            partial = numa.Topology().snapshot()
        for topo in (partial, snapshot({"node/node1/cpulist": b""}),
                     snapshot({"node/node1/cpulist": b"2,error"})):
            self.assertTrue(numa.placement(status(b"0"), {0}, topo)[2])
            self.assertIsNone(numa.placement(status(b"2"), {2}, topo))
        topo = snapshot({"node/node1/cpulist": b"2,32,33"})
        self.assertIsNone(numa.placement(status(b"33"), {33}, topo))

    def test_hotplug_torn_read_is_unknown(self):
        topology = numa.Topology()
        for key in ("node/online", "cpu/online", "node/has_memory"):
            files = dict(SYS)
            def changing(path):
                value = files[path]
                files[key] = b"0" if path == key else files[key]
                return value
            with patch.object(numa, "_read", changing):
                self.assertIsNone(topology.snapshot())

    def test_memory_change_and_spanning_mask_reuse_one_snapshot(self):
        with patch.object(numa, "_read", side_effect=SYS.__getitem__) as read:
            topo = numa.Topology().snapshot()
            count = read.call_count
            self.assertEqual(count, 8)
            for mems, isolated in ((b"1", True), (b"0", False), (b"0-1", False)):
                result = numa.placement(status(mems=mems), {0, 1}, topo)
                self.assertEqual(result, (frozenset({0, 1}), frozenset(numa.cpulist(mems)), isolated))
            self.assertFalse(numa.placement(status(b"0,32"), {0, 32}, topo)[2])
            self.assertEqual(read.call_count, count)

    def test_optional_bitmap_and_task_mask_checks(self):
        topology = snapshot()
        data = status(b"0,32") + b"Cpus_allowed:\t1,00000001\nMems_allowed:\t00000000,00000002\n"
        self.assertFalse(numa.placement(data, {0, 32}, topology)[2])
        self.assertIsNone(numa.placement(data, {0, 32}, None))
        self.assertIsNone(numa.placement(data, {0, 1}, topology))
        for row in (data.replace(b"1,00000001", b"1,00000002"),
                    data.replace(b"00000002", b"00000001"),
                    data.replace(b"00000002", b"2"), data.replace(b"1,00000001", b""),
                    data.replace(b"00000002", b"nothex"), data + b"Mems_allowed_list: 1\n",
                    data + b"Cpus_allowed_list: 0,32\n", data + b"Mems_allowed: 2\n",
                    data + b"Cpus_allowed: 1,00000001\n", data + b"x" * 65536,
                    status(b"0,32", b"3"), status(b"0,32", b"1,1"),
                    b"Mems_allowed_list: 1\n", b"Cpus_allowed_list: 0,32\n"):
            self.assertIsNone(numa.placement(row, {0, 32}, topology))
        self.assertIsNone(numa.placement(status(b"0,31"), {0, 31}, topology))

    def test_cpu_only_and_memory_only_nodes(self):
        topology = snapshot({"node/has_memory": b"1"})
        self.assertIsNone(numa.placement(status(), {0, 1}, topology))
        self.assertFalse(numa.placement(status(b"2"), {2}, topology)[2])
        topology = snapshot({"node/online": b"0-2", "node/has_memory": b"0-2",
                             "node/node2/cpulist": b"\n"})
        self.assertTrue(numa.placement(status(mems=b"2"), {0, 1}, topology)[2])


if __name__ == "__main__":
    unittest.main()
