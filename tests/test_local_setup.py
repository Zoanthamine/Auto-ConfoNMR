"""B12–15. Only synthetic programs and owner-private temporary files."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import ledger_store
import local_compute
import local_maintenance as maintenance
import local_provision as setup
import orca_smoke
import test_local_compute
from test_plan_budget import GIB, LIMITS


class Budget(unittest.TestCase):
    def test_host_and_guest_and_existing_limits_all_count(self):
        live = dict(LIMITS, quota_millicores=3500, cgroup_remaining_bytes=14*GIB, host_available_bytes=9*GIB)
        limits, request = setup.capacity(live, dict(LIMITS, site_cores=2))
        self.assertEqual((request["cores"], request["concurrent"], request["memory_bytes"]), (2,1,5*GIB))
        with self.assertRaises(ValueError):
            setup.capacity(dict(live, host_available_bytes=3*GIB), {})
        with self.assertRaises(ValueError):
            setup.check_resources(dict(limits, quota_millicores=1999), request)

    def test_sources_on_same_volume_are_additive(self):
        rows = dict(work=("shared",8,4), scratch=("shared",9,4), output=("external",4,4))
        self.assertEqual(setup.volume_table(rows)["shared"]["required_bytes"], 8)
        with self.assertRaisesRegex(ValueError, "low_space"):
            setup.volume_table(dict(rows, output=("shared",11,1)))

    def test_water_is_optional_and_cannot_exceed_measured_limit(self):
        self.assertIn("%maxcore "+str(setup.WATER["orca_maxcore_mb"]), orca_smoke.WATER)
        site = dict(software=dict(orca="/fixture/orca", openmpi="/fixture/mpi"), scratch_root="/fixture")
        plan = dict(mode="sdf-refine", pool=dict(active=0), site=site, limits=LIMITS, identity="test")
        with patch("orca_smoke.run_water") as run, patch("site_doctor.diagnose", return_value=dict(status="unverified")):
            with self.assertRaises(PermissionError):
                setup.water(plan, confirmed=False)
            for bad in [dict(pool={"active":1}), dict(limits=dict(LIMITS, affinity_cores=3)),
                        dict(limits=dict(LIMITS, available_bytes=7*GIB))]:
                with self.assertRaises(ValueError):
                    setup.water(dict(plan, **bad), confirmed=True)
            run.assert_not_called()
            run.return_value = dict(results=[{"exit_code":0}]*3, energy_span_Eh="0.00000001")
            self.assertEqual(setup.water(plan, confirmed=True)["state"], "verified_water_only")
            self.assertTrue(run.call_args.kwargs["confirmed"])
            self.assertEqual(run.call_count, 1)


@unittest.skipUnless(sys.platform=="linux" and os.getuid(), "Linux v3 and private directories")
class Site(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ledger = self.home/".local/state/Auto-ConfoNMR/ledger-v1"
        self.enterContext(patch("local_provision.linux_home", return_value=self.home))
        self.enterContext(patch("ledger_store._directory", return_value=self.ledger))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home/".config")))
        self.enterContext(patch("local_provision.measure", return_value=LIMITS))
        self.enterContext(patch("managed_resources._volume", return_value=("dev",25*GIB)))
        self.probe = self.enterContext(patch("site_doctor.diagnose",
            return_value=dict(status="unverified", fingerprint="template", items={"isostat":{"status":"ok"}})))
        self.runtime = dict(mode="sdf-quick", compute_authority=False, python=sys.executable,
            entry="/fixture/app/wsl_entry.py", fingerprint="tool", software={"isostat":"/fixture/isostat"})

    def create(self):
        return setup.apply_plan(self.runtime, None, setup.proposed(self.runtime), confirmed=True)

    def test_preview_never_creates_or_admits_and_v3_reopens(self):
        plan = setup.proposed(self.runtime)
        self.assertEqual(plan["pool"]["state"], "new")
        self.assertNotIn("orca", plan["site"]["software"])
        with self.assertRaises(PermissionError):
            setup.apply_plan(self.runtime, None, plan, confirmed=False)
        self.assertEqual(list(self.home.iterdir()), [])
        first = self.create()
        actual = setup.verify(self.runtime, None, first)
        self.assertEqual(actual["pool"]["projects"], 0)
        self.assertEqual(actual["pool"]["active"], 0)
        self.assertEqual(first["ledger"], self.create()["ledger"])
        for k in ("work_root","scratch_root"):
            self.assertEqual(Path(plan["site"][k]).stat().st_mode & 0o777, 0o700)
        self.assertEqual(setup.pool_state()["state"], "v3")

    def test_changed_interpreter_template_or_record_never_reauthorizes(self):
        record = self.create()
        for k in ("entry","python","site","mode","identity","ledger"):
            with self.assertRaises(ValueError):
                setup.verify(self.runtime, None, dict(record, **{k:"other"}))
        with self.assertRaises(ValueError):
            setup.verify(self.runtime, None, dict(record, request=dict(record["request"], concurrent=2)))
        self.probe.return_value["fingerprint"] = "edited-template"
        with self.assertRaisesRegex(ValueError, "site_changed"):
            setup.verify(self.runtime, None, record)
        # Query existing attempts without permission to re-admit.
        with patch("local_provision.measure", side_effect=ValueError("low_memory")):
            self.assertEqual(setup.history(self.runtime, record)["state"], "history")
        self.assertEqual(setup.pool_state()["active"], 0)

    def test_partial_and_old_ledgers_are_never_replaced(self):
        self.ledger.mkdir(parents=True, mode=0o700)
        with self.assertRaisesRegex(ValueError, "ledger_recovery"):
            setup.proposed(self.runtime)
        self.assertEqual(list(self.ledger.iterdir()), [])
        self.ledger.rmdir()
        self.create()
        original = setup.pool_state()["instance"]
        for schema in (1,2,4):
            with patch.object(ledger_store, "version", return_value=schema):
                with self.assertRaises(ValueError):
                    setup.pool_state()
        self.assertEqual(setup.pool_state()["instance"], original)

    def test_symlink_stale_probe_and_blocked_probe(self):
        path = self.home/".local"
        path.symlink_to(self.home)
        with self.assertRaises(PermissionError):
            setup.proposed(self.runtime)
        path.unlink()
        plan = setup.proposed(self.runtime)
        for change in [dict(fingerprint="different"), dict(status="blocked")]:
            self.probe.return_value.update(change)
            with self.assertRaisesRegex(ValueError, "plan_changed"):
                setup.apply_plan(self.runtime, None, plan, confirmed=True)
        self.assertFalse(self.ledger.exists())


@unittest.skipUnless(sys.platform=="linux" and os.getuid(), "Linux activation lock")
class Maintenance(unittest.TestCase):
    def setUp(self):
        self.pool = self.enterContext(patch("local_maintenance.pool_state", return_value=dict(active=0,projects=1)))
        test_local_compute.InstallationTests.setUp(self)
        self.first = self.install.apply(self.install.preview()["confirmation"], confirmed=True)
        self.new = local_compute.Compute(self.root, self.bundle, self.pin, mode="xyz-quick")
        self.second = self.new.apply(self.new.preview()["confirmation"], confirmed=True)

    def test_crash_atomic_rollback_and_uninstall_keeps_both_versions(self):
        plan = maintenance.plan(self.new, "rollback")
        with patch("local_compute._atomic", side_effect=OSError("power")), self.assertRaises(OSError):
            maintenance.apply(self.new, "rollback", plan["confirmation"], confirmed=True)
        self.assertEqual(self.new.inspect(), self.second)
        maintenance.apply(self.new, "rollback", plan["confirmation"], confirmed=True)
        self.assertEqual(self.install.inspect(), self.first)
        view = maintenance.plan(self.install, "uninstall")
        with self.assertRaises(PermissionError):
            maintenance.apply(self.install, "uninstall", view["confirmation"], confirmed=False)
        maintenance.apply(self.install, "uninstall", view["confirmation"], confirmed=True)
        self.assertIsNone(self.install.versions()["active"])
        self.assertEqual(len(self.install.versions()["versions"]), 2)
        self.assertEqual(self.install.apply(self.install.preview()["confirmation"], confirmed=True), self.first)

    def test_rollback_rechecks_the_ledger_at_the_switch(self):
        plan = maintenance.plan(self.new, "rollback")
        for latest, problem in ((dict(active=1, projects=1), "active_work"),
                                (dict(active=0, projects=2), "activation_changed")):
            with self.subTest(latest=latest):
                self.pool.side_effect = [plan["pool"], latest]
                with self.assertRaisesRegex(ValueError, problem):
                    maintenance.apply(self.new, "rollback", plan["confirmation"], confirmed=True)
                self.assertEqual(self.new.inspect(), self.second)

    def test_active_or_unknown_previous_never_switches(self):
        with patch("local_compute._idle", side_effect=ValueError("active_work")):
            with self.assertRaisesRegex(ValueError, "active_work"):
                self.install.apply(self.install.preview()["confirmation"], confirmed=True)
        self.assertEqual(self.new.inspect(), self.second)
        plan = maintenance.plan(self.new, "rollback")
        self.pool.return_value["active"] = 1
        for op in ("rollback","uninstall"):
            with self.assertRaisesRegex(ValueError, "active_work"):
                maintenance.apply(self.new, op, plan["confirmation"], confirmed=True)
        self.pool.return_value["active"] = 0
        old = plan["previous"]
        local_compute._atomic(self.root/"previous.json", dict(old, pin="a"*64))
        before = self.probe.call_count
        with self.assertRaisesRegex(ValueError, "no_previous"):
            maintenance.plan(self.new, "rollback")
        self.assertEqual(before, self.probe.call_count)
        self.assertEqual(self.new.inspect(), self.second)
