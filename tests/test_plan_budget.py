"""Static candidate budgets. No host inspection or reservation."""
import unittest

from resource_budget import plan_budget


GIB = 2**30
LIMITS = dict(affinity_cores=8, available_bytes=31 * GIB, reserve_bytes=4 * GIB)
REQUEST = dict(cores=4, memory_bytes=12 * GIB, orca_maxcore_mb=2048)


class BudgetTests(unittest.TestCase):
    def test_candidate_is_the_unit_of_concurrency(self):
        result = plan_budget(LIMITS, REQUEST)
        self.assertEqual(result["allocatable_bytes"], 27 * GIB)
        self.assertEqual(result["effective_cores"], 8)
        self.assertEqual(result["max_concurrent"], 2)
        self.assertEqual(result["concurrent"], 1)
        self.assertEqual(result["v5"], dict(cores=4, memory_gb=12, orca_maxcore_mb=2048))
        self.assertEqual(result["group_maxcore_mb"], 8192)
        pair = plan_budget(LIMITS, dict(REQUEST, concurrent=2))
        self.assertEqual(pair["total_cores"], 8)
        self.assertEqual(pair["total_bytes"], 24 * GIB)

    def test_each_constraint_can_bind(self):
        for key, value in (("affinity_cores", 6), ("quota_millicores", 7999), ("site_cores", 7),
                           ("available_bytes", 20 * GIB), ("cgroup_remaining_bytes", 20 * GIB),
                           ("site_memory_bytes", 20 * GIB), ("host_available_bytes", 28 * GIB - 1)):
            with self.subTest(key=key):
                limits = dict(LIMITS, **{key: value})
                self.assertEqual(plan_budget(limits, REQUEST)["max_concurrent"], 1)
                with self.assertRaisesRegex(ValueError, "concurrent"):
                    plan_budget(limits, dict(REQUEST, concurrent=2))

    def test_exact_boundary_and_fractional_quota(self):
        limits = dict(LIMITS, available_bytes=28 * GIB, quota_millicores=8500)
        self.assertEqual(plan_budget(limits, REQUEST)["max_concurrent"], 2)
        for change in (dict(available_bytes=16 * GIB - 1), dict(quota_millicores=3999),
                       dict(reserve_bytes=31 * GIB), dict(cgroup_remaining_bytes=0)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_budget(dict(LIMITS, **change), REQUEST)

    def test_decimal_and_binary_oversize_are_both_rejected(self):
        for amount in (60 * 10**9, 60 * GIB):
            with self.assertRaisesRegex(ValueError, "memory"):
                plan_budget(LIMITS, dict(REQUEST, memory_bytes=amount))
        with self.assertRaisesRegex(ValueError, "GiB"):
            plan_budget(LIMITS, dict(REQUEST, memory_bytes=12 * 10**9))

    def test_v5_strict_margin(self):
        # 5 GiB * 1024 * 0.85 / 4 = 1088 MB per rank, strictly excluded.
        request = dict(REQUEST, memory_bytes=5 * GIB, orca_maxcore_mb=1087)
        self.assertEqual(plan_budget(LIMITS, request)["max_concurrent"], 2)
        with self.assertRaisesRegex(ValueError, "MaxCore"):
            plan_budget(LIMITS, dict(request, orca_maxcore_mb=1088))

    def test_invalid_inputs_never_turn_into_defaults(self):
        for change in (dict(cores=True), dict(cores=0), dict(memory_bytes=2.5),
                       dict(concurrent=0), dict(concurrent=3), dict(orca_maxcore_mb=-1),
                       dict(concurrent=True), dict(memory_gb=1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_budget(LIMITS, dict(REQUEST, **change))
        for change in (dict(reserve_bytes=-1), dict(site_cores=False),
                       dict(available_bytes=float("inf")), dict(affinity_cores="8")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_budget(dict(LIMITS, **change), REQUEST)
