"""Synthetic Linux /proc and /sys records. No PBS installation is required."""
import json
import os
from pathlib import PurePosixPath
import unittest
from unittest.mock import patch

import nodeinfo


class PathFixture(PurePosixPath):
    def is_file(self):
        return self.name == "nodefile"

    def is_dir(self):
        return True


def sample(files, history=None):
    with patch.object(nodeinfo, "Path", PathFixture), \
            patch.object(nodeinfo, "_read", lambda p: files.get(str(p), "")), \
            patch.object(nodeinfo.socket, "gethostname", return_value="PrivateHost.site"), \
            patch.object(os, "sched_getaffinity", return_value={1, 2, 4}, create=True), \
            patch.dict(os.environ, {"PBS_NODEFILE": "/privatejob/nodefile"}):
        return nodeinfo.snapshot(history)


class NodeTests(unittest.TestCase):
    def test_same_width_cpuset_move_and_missing_baseline(self):
        path = "/cg/job/cpuset.cpus.effective"
        data = {"/proc/self/cgroup": "0::/job",
                "/proc/self/mountinfo": "41 40 0:25 / /cg rw - cgroup2 cgroup rw"}
        history = []
        for mask, changed in [("500-503", None), ("500-503", False), ("600-603", True),
                              ("", None), ("500-503", None)]:
            data[path] = mask
            node = sample(data, history)
            self.assertIs(node["cpuset_changed"], changed)
            self.assertNotRegex(json.dumps(node), "500-503|600-603")

    def test_hierarchical_v2(self):
        files = {
            "/privatejob/nodefile": "PrivateHost\nPrivateHost\nPrivateHost",
            "/proc/self/cgroup": "0::/pool/privatejob/child",
            "/proc/self/mountinfo": "41 40 0:25 /pool /cg rw - cgroup2 cgroup rw",
            "/proc/cpuinfo": "\n\n".join(
                f"processor : {cpu}\nphysical id : 0\ncore id : {core}\ncpu MHz : {mhz}"
                for cpu, core, mhz in [(0, 0, 2100), (1, 1, 2300), (2, 1, 2500), (4, 2, 2400)]),
            "/proc/loadavg": "1.2 3.4 5.6 7/8 100",
            "/proc/meminfo": "MemAvailable: 4096 kB\nMemTotal: 5120 kB",
            "/cg/privatejob/child/cpu.max": "600000 100000",
            "/cg/privatejob/cpu.max": "150000 100000",
            "/cg/cpu.max": "max 100000",
            "/cg/privatejob/child/memory.max": "max",
            "/cg/privatejob/memory.max": "10000",
            "/cg/memory.max": "20000",
            "/cg/privatejob/child/memory.current": "300",
            "/cg/privatejob/memory.current": "700",
            "/cg/privatejob/cpu.stat": "nr_throttled 9\nthrottled_usec 500",
            "/cg/privatejob/child/cpu.stat": "usage_usec 120\nnr_periods 3\nnr_throttled 1\nthrottled_usec 14",
            "/cg/privatejob/child/cpuset.cpus.effective": "1-4,6,8-11",
            "/proc/pressure/io": "some avg10=1.2 total=600\nfull avg10=1.0 total=400",
            "/cg/privatejob/child/cpu.pressure": "some avg10=0 total=56",
        }
        data = sample(files)
        for key, value in dict(pbs_slots=3, pbs_hosts=1, pbs_matches_node=True,
                               affinity_cpus=3, physical_cores=2, cpu_mhz_avg=2400, cpuset_cpus=9,
                               quota_cores=1.5, quota_is_parent=True, memory_limit_bytes=10000,
                               memory_current_bytes=300, memory_at_limit_bytes=700,
                               mem_available_bytes=4096*1024, load5=3.4).items():
            self.assertEqual(data[key], value, key)
        self.assertNotRegex(json.dumps(data).lower(), r"privatehost|privatejob|/cg|/proc|site")
        files.update({"/cg/privatejob/cpu.stat": "nr_throttled 12\nthrottled_usec 900",
                      "/cg/privatejob/child/cpu.stat": "usage_usec 590\nnr_throttled 2\nthrottled_usec 11",
                      "/proc/pressure/io": "some avg10=0 total=900"})
        diff = nodeinfo.delta(data, sample(files))
        self.assertEqual(diff["nr_throttled"], 1)
        self.assertEqual(diff["cg_cpu_usage_usec"], 470)
        self.assertEqual(diff["limit_throttled_usec"], 400)
        self.assertEqual(diff["host_io_some_usec"], 300)
        self.assertEqual(diff["cg_cpu_some_usec"], 0)
        self.assertIsNone(diff["throttled_usec"])
        self.assertIsNone(diff["host_io_full_usec"])

    def test_split_v1(self):
        data = sample({
            "/privatejob/nodefile": "PrivateHost\nOtherHost",
            "/proc/self/cgroup": "2:cpu,cpuacct:/job\n5:memory:/job\n8:cpuset:/job\n0::/else",
            "/proc/self/mountinfo": (
                "10 1 0:21 / /cpu rw - cgroup cpu rw,cpu,cpuacct\n"
                "12 1 0:22 / /mem rw - cgroup memory rw,memory\n"
                "14 1 0:23 / /sets rw - cgroup cpuset rw,cpuset"),
            "/cpu/job/cpu.cfs_quota_us": "-1", "/cpu/job/cpu.cfs_period_us": "100000",
            "/cpu/cpu.cfs_quota_us": "200000", "/cpu/cpu.cfs_period_us": "100000",
            "/cpu/job/cpu.stat": "nr_throttled 1\nthrottled_time 19123",
            "/cpu/job/cpuacct.usage": "320000",
            "/sets/job/cpuset.cpus": "0-3,5",
            "/mem/job/memory.limit_in_bytes": "9223372036854771712",
            "/mem/job/memory.usage_in_bytes": "509",
        })
        self.assertEqual(data["quota_cores"], 2)
        self.assertEqual(data["cpuset_cpus"], 5)
        self.assertEqual(data["counters"]["cg_cpu_usage_usec"], 320)
        self.assertEqual(data["counters"]["throttled_usec"], 19)
        self.assertEqual(data["memory_current_bytes"], 509)
        self.assertEqual(data["memory_limit_status"], "no_visible_cap")
        self.assertIsNone(data["memory_limit_bytes"])
        self.assertFalse(data["pbs_matches_node"])

    def test_incomplete_data(self):
        data = sample({"/proc/self/cgroup": "0::/../../job", "/proc/loadavg": "?"})
        for key in ("pbs_matches_node", "load1", "cpu_mhz_avg", "physical_cores", "cpuset_cpus",
                    "quota_cores", "memory_limit_bytes", "cpu_cgroup_version"):
            self.assertIsNone(data[key], key)
        self.assertEqual(data["cpu_limit_status"], "unknown")
        self.assertTrue(all(v is None for v in nodeinfo.delta(data, data).values()))

    def test_cgroup_access_denied(self):
        with patch.object(PathFixture, "is_dir", side_effect=PermissionError):
            data = sample({"/proc/self/cgroup": "0::/pool/privatejob",
                           "/proc/self/mountinfo": "41 40 0:25 /pool /cg rw - cgroup2 cgroup rw"})
        self.assertIsNone(data["cpu_cgroup_version"])
        self.assertIsNone(data["memory_limit_bytes"])
        self.assertEqual(data["affinity_cpus"], 3)

    def test_platform_smoke(self):
        data = nodeinfo.snapshot()
        json.dumps(data, allow_nan=False)
        self.assertIn("nr_periods", nodeinfo.delta(data, data))


if __name__ == "__main__":
    unittest.main()
