"""T19. A user-wide reservation decision consumes only injected measurements."""
from copy import deepcopy
import unittest

from resource_budget import GIB, plan_budget


LIMITS = dict(affinity_cores=8, available_bytes=31 * GIB, reserve_bytes=4 * GIB)
REQUEST = dict(cores=4, memory_bytes=12 * GIB, orca_maxcore_mb=2048)


def attempt(name, project="/a", *, limits=LIMITS, concurrent=1, **fields):
    budget = plan_budget(limits, dict(REQUEST, concurrent=concurrent))
    return dict(dict(attempt_id=name, project=project, budget=budget, state="reserved",
                     uncertain=False, volumes={}), **fields)


class PlanningBoundaryTests(unittest.TestCase):
    def test_independent_previews_allow_four_groups_on_a_two_group_machine(self):
        plans = [attempt(str(i), project, concurrent=2)["budget"]
                 for i, project in enumerate(("/scratch1/a", "/scratch2/b"))]
        self.assertEqual([plan["max_concurrent"] for plan in plans], [2, 2])
        self.assertEqual(sum(plan["total_cores"] for plan in plans), 16)
        self.assertEqual(sum(plan["total_bytes"] for plan in plans), 48 * GIB)


class CapacityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ledger_capacity
        cls.capacity = ledger_capacity

    def check(self, rows, *, fixed=LIMITS, current=LIMITS, **extra):
        args = fixed, rows, dict(limits=current, **extra)
        before = deepcopy(args)
        try:
            self.assertIsNone(self.capacity.check_capacity(*args))
        finally:
            self.assertEqual(args, before)

    def test_charge_one_group_and_enforce_project_width_across_runs(self):
        pair = [attempt("a1", concurrent=2), attempt("a2", concurrent=2)]
        other = attempt("b1", "/b", concurrent=2)
        self.check(pair)
        self.check([pair[0], other])
        with self.assertRaises(self.capacity.CapacityError):
            self.check(pair + [other])
        with self.assertRaises(self.capacity.CapacityError):
            self.check([attempt("a1"), attempt("a2")])

    def test_fixed_and_live_limits_and_strictest_project_caps(self):
        rows = [attempt("a"), attempt("b", "/b")]
        for bound in (dict(affinity_cores=6), dict(site_cores=7), dict(quota_millicores=7999),
                      dict(site_memory_bytes=20 * GIB), dict(reserve_bytes=8 * GIB)):
            limits = dict(LIMITS, **bound)
            with self.subTest(bound=bound):
                for layer in ("fixed", "current"):
                    with self.assertRaises(self.capacity.CapacityError):
                        self.check(rows, **{layer: limits})
                limited = attempt("a", limits=limits)
                for order in ([limited, rows[1]], [rows[1], limited]):
                    with self.assertRaises(self.capacity.CapacityError):
                        self.check(order)

    def test_static_memory_does_not_grow_with_live_credit(self):
        rows = [attempt("a", state="consumed"), attempt("b", "/b")]
        with self.assertRaises(self.capacity.CapacityError):
            self.check(rows, fixed=dict(LIMITS, available_bytes=28 * GIB - 1),
                       used={"available_bytes": {"a": 12 * GIB}})

    def test_optional_site_ceiling_never_relaxes_the_user_pool(self):
        broader = dict(LIMITS, site_memory_bytes=64 * GIB)
        rows = [attempt("a", limits=broader), attempt("b", "/b", limits=broader)]
        with self.assertRaises(self.capacity.CapacityError):
            self.check(rows, fixed=dict(broader, available_bytes=20 * GIB), current=broader)

    def test_project_limit_is_independent_of_row_order(self):
        narrow, wide = attempt("a"), attempt("b", concurrent=2)
        for order in ([narrow, wide], [wide, narrow]):
            with self.assertRaises(ValueError):
                self.check(order)

    def test_missing_or_incomplete_live_measurements_fail_closed(self):
        fixed = dict(LIMITS, quota_millicores=8000)
        row = attempt("a")
        for metrics in (None, {}, dict(limits=None), dict(limits=LIMITS),
                        dict(limits=dict(fixed, available_bytes=0)),
                        dict(limits=fixed, used={"available_bytes": {"old": 12 * GIB}})):
            with self.subTest(metrics=metrics), self.assertRaises(ValueError):
                self.capacity.check_capacity(fixed, [row], metrics)
        self.check([row], fixed=fixed, current=fixed)

    def test_frozen_free_memory_is_not_the_users_static_limit(self):
        rows = [attempt("a", state="consumed"),
                attempt("b", "/b", limits=dict(LIMITS, available_bytes=19 * GIB))]
        for used, required in ((0, 28), (6, 22), (12, 16), (15, 16)):
            with self.subTest(used=used):
                usage = {"available_bytes": {"a": used * GIB}}
                self.check(rows, current=dict(LIMITS, available_bytes=required * GIB), used=usage)
                with self.assertRaises(self.capacity.CapacityError):
                    self.check(rows, current=dict(LIMITS, available_bytes=required * GIB - 1), used=usage)

    def test_missing_or_unconfirmed_consumption_cannot_reduce_a_reservation(self):
        current = dict(LIMITS, available_bytes=19 * GIB)
        for state, uncertain in (("reserved", False), ("registered", False),
                                 ("permitted", False), ("consumed", True)):
            rows = [attempt("a", state=state, uncertain=uncertain), attempt("b", "/b")]
            with self.subTest(state=state), self.assertRaises(self.capacity.CapacityError):
                self.check(rows, current=current, used={"available_bytes": {"a": 12 * GIB}})
        with self.assertRaises(self.capacity.CapacityError):
            self.check([attempt("a", state="consumed"), attempt("b", "/b")], current=current)

    def test_live_memory_layers_need_separate_evidence(self):
        for name in ("host_available_bytes", "cgroup_remaining_bytes"):
            limits = dict(LIMITS, **{name: 19 * GIB})
            rows = [attempt("a", state="consumed"), attempt("b", "/b", limits=limits)]
            usage = {"available_bytes": {"a": 12 * GIB}}
            with self.subTest(layer=name):
                with self.assertRaises(ValueError):
                    self.check(rows)
                with self.assertRaises(ValueError):
                    self.check([attempt("a")], fixed=limits)
                with self.assertRaises(self.capacity.CapacityError):
                    self.check(rows, current=limits, used=usage)
                self.check(rows, current=limits, used={**usage, name: {"a": 12 * GIB}})

    def test_scratch_backing_and_output_share_physical_capacity(self):
        costs = {"scratch": ("linux", 5), "vhdx": ("host", 7), "output": ("host", 9)}
        before = deepcopy(costs)
        charges = self.capacity.volume_costs(costs)
        self.assertEqual(costs, before)
        self.assertEqual(charges, {"linux": 5, "host": 16})
        self.assertEqual(self.capacity.volume_costs({}), {})
        rows = [attempt("a", volumes=charges), attempt("b", "/b", volumes={"host": 3})]
        self.check(rows, free={"linux": 5, "host": 19})
        for free in ({"linux": 5, "host": 18}, {"linux": 4, "host": 19}, {"linux": 5}, {}):
            with self.subTest(free=free), self.assertRaises(ValueError):
                self.check(rows, free=free)

    def test_reject_invalid_volume_claims(self):
        for costs in (None, [], {"": ("s", 3)}, {"a": ("", 3)}, {"a": (1, 3)},
                      {"a": ("s", True)}, {"a": ("s", -1)}, {"a": ("s", 1.2)},
                      {"a": ("s",)}, {"a": "12"}):
            with self.subTest(costs=costs), self.assertRaises(ValueError):
                self.capacity.volume_costs(costs)

    def test_validate_fixed_limits_without_a_synthetic_job(self):
        self.capacity.validate_limits(dict(affinity_cores=1, available_bytes=1, reserve_bytes=0))
        for invalid in (None, {}, dict(LIMITS, affinity_cores=True), dict(LIMITS, quota_millicores=999),
                        dict(LIMITS, reserve_bytes=-1), dict(LIMITS, available_bytes=0),
                        dict(LIMITS, site_memory_bytes=4 * GIB), dict(LIMITS, host_available_bytes=1.5),
                        dict(LIMITS, unknown=1)):
            with self.subTest(limits=invalid), self.assertRaises(ValueError):
                self.capacity.validate_limits(invalid)

    def test_reject_malformed_active_rows_or_metrics(self):
        row = attempt("a", state="consumed")
        for change in (dict(state="queued"), dict(uncertain=1), dict(project=""),
                       dict(volumes={"tmp": -1}), dict(attempt_id=""), dict(budget={}),
                       dict(budget=dict(row["budget"], concurrent=True))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check([dict(row, **change)])
        for extra in (dict(used=None), dict(used={"available_bytes": {"a": False}}),
                      dict(used={"available_bytes": {"a": -1}}), dict(used={"site_memory_bytes": {}}),
                      dict(used={"unknown": {}}), dict(free={"tmp": -1}), dict(free={"tmp": 0.5}),
                      dict(free=None), dict(typo={})):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.check([row], **extra)
