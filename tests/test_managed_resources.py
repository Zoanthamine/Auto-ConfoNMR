"""Real Linux observations plus isolated hierarchy and cross-project checks."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from ledger_capacity import CapacityError, volume_costs
from ledger_fixtures import FREEZE, LIMITS, LedgerCase, verified


class ResourceTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.snap = verified(self.project, site={}, freeze_id=FREEZE)
        self.project.mkdir()
        Path(self.snap["scratch"]).mkdir()

    def group(self, path, cpu, memory, used):
        path.mkdir(exist_ok=True)
        (path / "cgroup.controllers").write_text("cpu memory")
        (path / "cpu.max").write_text(cpu)
        (path / "memory.max").write_text(str(memory))
        (path / "memory.current").write_text(str(used))
        return path

    def test_nested_cpu_and_memory_take_tightest_live_layer(self):
        from managed_resources import _cgroup
        self.group(self.root, "max 100000", "max", 9000)
        parent = self.group(self.root / "batch", "225099 100000", 9000, 8100)
        leaf = self.group(parent / "worker", "300000 100000", 2400, 500)
        expected = dict(quota_millicores=2250, cgroup_remaining_bytes=900)
        self.assertEqual(_cgroup(self.root, "0::/batch/worker\n"), expected)
        # A parent may enforce CPU without delegating the CPU controller.
        (leaf / "cgroup.controllers").write_text("memory")
        (leaf / "cpu.max").unlink()
        self.assertEqual(_cgroup(self.root, "0::/batch/worker"), expected)
        for used in (9000, 9001):
            (parent / "memory.current").write_text(str(used))
            with self.assertRaises(CapacityError):
                _cgroup(self.root, "0::/batch/worker")

    def test_zero_available_memory_is_retryable_but_missing_evidence_is_not(self):
        import managed_resources as resources
        with patch.object(Path, "read_bytes") as read, patch.object(Path, "read_text"), \
                patch.object(resources, "_cgroup", return_value={}), \
                patch.object(os, "sched_getaffinity", create=True, return_value={0}):
            mount = b"1 0 0:1 / /sys/fs/cgroup rw - cgroup2 cgroup rw"
            read.side_effect = [mount, b"MemAvailable:  0 kB\n", mount, b"missing\n"]
            with self.assertRaises(CapacityError):
                resources._limits(self.snap)
            with self.assertRaises(ValueError) as missing:
                resources._limits(self.snap)
            self.assertNotIsInstance(missing.exception, CapacityError)

    def test_missing_or_malformed_limits_never_imply_unbounded(self):
        from managed_resources import _cgroup
        self.group(self.root, "max 100000", "max", 2000)
        leaf = self.group(self.root / "worker", "max 0", 9000, 1500)
        for entry in ("0::/worker", "0::/../", "1:cpu:/other\n0::/", ""):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                _cgroup(self.root, entry)
        (leaf / "cpu.max").write_text("max 100000")
        (leaf / "memory.current").unlink()
        with self.assertRaises((OSError, ValueError)):
            _cgroup(self.root, "0::/worker")

    def test_positive_claims_only_and_no_windows_host_fallback(self):
        from managed_resources import costs
        for amount in (None, 0, True, -1, 1.1):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                costs(self.snap, output_bytes=amount, scratch_bytes=123)
        with patch.object(sys, "platform", "win32"), self.assertRaises(ValueError):
            costs(self.snap, output_bytes=321, scratch_bytes=123)

    def test_all_charged_projects_and_uncertain_attempts_share_free_bytes(self):
        import managed_resources as resources
        self.admit()
        aid = self.ids(self.admit(project=self.other))[0]
        self.db.supervise().reserve(aid, site={}, costs=dict(output=("old", 20), scratch=("s", 5)),
                                    observation=dict(limits=LIMITS, free={"old": 25, "s": 30}))
        self.db.supervise()  # Uncertain remains charged.
        volumes = {"first": ("new", 80), "second": ("old", 25),
                   "first-scratch": ("s", 29), "second-scratch": ("s", 30)}
        with (patch.object(resources, "_linux"), patch.object(resources, "_limits", return_value=LIMITS),
              patch.object(resources, "_volume", side_effect=lambda path: volumes[path.name])):
            result = resources.observe(self.db, self.snap)
            self.assertEqual(result, dict(limits=LIMITS, free={"new": 80, "old": 25, "s": 29}))
            with self.assertRaises(ValueError):
                resources.observe(self.db, dict(self.snap, scratch=self.snap["project"]))
            volumes["second"] = ("moved", 50)
            with self.assertRaises(ValueError):
                resources.observe(self.db, self.snap)

    def test_same_devices_cannot_swap_storage_roles_or_change_reserved_totals(self):
        import managed_resources as resources
        aid = self.ids(self.admit())[0]
        self.db.supervise().reserve(aid, site={}, costs=dict(output=("x", 80), scratch=("y", 10)),
                                    observation=dict(limits=LIMITS, free={"x": 100, "y": 20}))
        observed = {"output": ("x", 100), "scratch": ("y", 20)}
        with (patch.object(resources, "_linux"), patch.object(resources, "_limits", return_value=LIMITS),
              patch.object(resources, "_volumes", return_value=observed)):
            self.assertEqual(resources.observe(self.db, self.snap)["free"], {"x": 100, "y": 20})
            observed.update(output=("y", 20), scratch=("x", 100))
            with self.assertRaises(ValueError):
                resources.observe(self.db, self.snap)
            observed.update(output=("x", 100), scratch=("y", 20))
            with self.db._store.transaction("fixture") as db:
                db.execute("UPDATE attempts SET volumes=? WHERE attempt_id=?", ('{"x":8,"y":10}', aid))
            with self.assertRaises(ValueError):
                resources.observe(self.db, self.snap)

    def test_legacy_totals_only_identify_a_shared_volume(self):
        from managed_resources import _check_bindings
        row = dict(attempt_id="old", roles=None, volumes='{"x":90}')
        _check_bindings(row, dict(output=("x", 100), scratch=("x", 100)))
        row["volumes"] = '{"x":80,"y":10}'
        with self.assertRaises(ValueError):
            _check_bindings(row, dict(output=("x", 100), scratch=("y", 20)))

    @unittest.skipUnless(sys.platform == "linux", "Requires Linux procfs, cgroup v2 and local volumes")
    def test_live_linux_same_device_and_canonical_paths(self):
        from managed_resources import costs, observe
        self.admit()
        charges = volume_costs(costs(self.snap, output_bytes=70, scratch_bytes=30))
        self.assertEqual(list(charges.values()), [100])
        observation = observe(self.db, self.snap)
        self.assertEqual(observation["free"].keys(), charges.keys())
        limits = observation["limits"]
        self.assertGreater(limits["available_bytes"], 0)
        self.assertEqual(limits["affinity_cores"], len(os.sched_getaffinity(0)))
        self.assertEqual(limits["reserve_bytes"], LIMITS["reserve_bytes"])
        (self.project / "过程文件").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            observe(self.db, self.snap)
