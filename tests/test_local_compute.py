"""B08/B09 fault injection without launching any scientific executable."""
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import local_compute as app
import local_compute_checks as checks
import local_maintenance as maintenance


class SelectionTests(unittest.TestCase):
    def test_no_implicit_tools(self):
        self.assertEqual(app.Compute("absent", None, None, mode="model").preview()["action"], "skip")
        xyz = set(app.components("xyz-quick"))
        quick = set(app.components("sdf-quick"))
        self.assertEqual(quick - xyz, {"crest", "obabel", "openbabel-wheel"})
        self.assertFalse(quick & {"xtb", "orca", "shermo", "openmpi", "playwright", "chromium"})
        self.assertTrue({"shermo", "openmpi"} <= set(app.components("xyz-refine")))
        self.assertIn("xtb", app.components("sdf-quick", True))
        for mode, flag in (("model", True), ("xyz-quick", True), ("xyz-refine", 1), ("auto", False)):
            with self.assertRaises(ValueError):
                app.components(mode, flag)

    def test_bad_conversion_and_library(self):
        with patch.object(checks, "_run", return_value="sdf -- MDL\nxyz -- XYZ"), self.assertRaises(ValueError):
            checks._convert("unexecuted")
        outputs = ["sdf -- MDL\nmol2 -- TRIPOS\nxyz -- XYZ", "@<TRIPOS>MOLECULE\n@<TRIPOS>BOND",
                   "2\ntitle\nC 0 0 0\nN 1.21 0 0\n"]
        with patch.object(checks, "_run", side_effect=outputs), self.assertRaises(ValueError):
            checks._convert("unexecuted")
        with patch.object(checks, "_run", return_value="libbroken.so => not found"), self.assertRaises(ValueError):
            checks._libraries([Path("unexecuted")])
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("probe", 60)):
            with self.assertRaisesRegex(RuntimeError, "Timed out"):
                app._probe(Path("/private"), {}, [])

    def test_archive_verification_precedes_extraction(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            packed = base / "fixture.tar.gz"
            for n, (name, kind) in enumerate((("../outside", tarfile.REGTYPE),
                                              ("runtime/link", tarfile.SYMTYPE),
                                              ("app/link", tarfile.LNKTYPE),
                                              ("tools/device", tarfile.CHRTYPE))):
                with tarfile.open(packed, "w:gz") as tar:
                    item = tarfile.TarInfo(name)
                    item.type = kind
                    item.mode = 0o600
                    tar.addfile(item)
                with self.assertRaises(ValueError):
                    app.extract_archive(packed, base / "never", "f" * 64)
                self.assertFalse((base / "never").exists())
                pin = hashlib.sha256(packed.read_bytes()).hexdigest()
                with self.assertRaises(ValueError):
                    app.extract_archive(packed, base / str(n), pin)
                self.assertFalse((base / "outside").exists())
            with tarfile.open(packed, "w:gz") as tar:
                item = tarfile.TarInfo("compute.json")
                item.mode, item.size = 0o600, 2
                tar.addfile(item, io.BytesIO(b"{}"))
            dest = app.extract_archive(packed, base / "ok", app._sha(packed.read_bytes()))
            self.assertEqual((dest / "compute.json").read_bytes(), b"{}")


@unittest.skipUnless(sys.platform == "linux" and os.getuid() != 0, "ordinary Linux user only")
class InstallationTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root, self.bundle = base / "计算 6", base / "bundle"
        self.bundle.mkdir(mode=0o700)
        self.enterContext(patch("ledger_store._directory", return_value=base/"private-ledger"))
        self.enterContext(patch("platform.freedesktop_os_release", return_value={"ID": "ubuntu"}))
        self.probe = self.enterContext(patch.object(app, "_probe",
            side_effect=lambda *args: {"resources": {"available_bytes": 100}, "libraries": {}}))
        profile = dict(schema=1, version="unit", platform="linux-x86_64", production_release=False,
                       versions={}, files={})
        names = {app.PYTHON: "python", app.ENTRY: "application", "app/VERSION": "application",
                 "app/local_compute_checks.py": "application"}
        for component in app.components("sdf-refine", True):
            profile["versions"][component] = "fixture"
            if component not in names.values():
                names[app.TOOLS.get(component, "tools/" + component)] = component
        for name, component in names.items():
            member = self.bundle / name
            for parent in reversed(Path(name).parents):
                (self.bundle / parent).mkdir(mode=0o700, exist_ok=True)
            raw = name.encode()
            member.write_bytes(raw)
            executable = name == app.PYTHON or name in app.TOOLS.values()
            member.chmod(0o700 if executable else 0o600)
            profile["files"][name] = dict(component=component, executable=executable, bytes=len(raw),
                                           sha256=app._sha(raw))
        app._atomic(self.bundle / "compute.json", profile)
        self.pin = app._sha(app._encode(profile))
        self.install = app.Compute(self.root, self.bundle, self.pin)

    def apply(self, install=None):
        use = install or self.install
        return use.apply(use.preview()["confirmation"], confirmed=True)

    def test_missing_ecd_dependency_does_not_disable_core_refinement(self):
        (self.bundle / "tools/matplotlib").unlink()
        core = app.Compute(self.root, self.bundle, self.pin, mode="xyz-core-refine")
        result = self.apply(core)
        self.assertFalse(set(result["components"]) & set(app.ECD))
        self.assertIn("openmpi", result["components"])
        self.assertNotIn("crest", result["components"])
        full = app.Compute(self.root, self.bundle, self.pin, mode="xyz-refine")
        with self.assertRaises((ValueError, OSError)):
            self.apply(full)
        self.assertEqual(core.preview()["action"], "reuse")

    def test_explicit_selection_and_offline_reuse(self):
        view = self.install.preview()
        self.assertFalse(self.root.exists())
        with self.assertRaises(PermissionError):
            self.install.apply(view["confirmation"])
        with self.assertRaises(ValueError):
            self.install.apply("0" * 64, confirmed=True)
        self.assertFalse(self.root.exists())
        report = self.apply()
        self.assertFalse(report["compute_authority"])
        self.assertEqual(set(report["software"]), {"obabel", "crest", "isostat"})
        self.assertFalse((Path(report["root"]) / "tools/bin/Shermo").exists())
        cached = app.Compute(self.root, None, self.pin)
        self.assertEqual(cached.preview()["action"], "reuse")
        self.assertEqual(cached.inspect(), report)
        self.assertEqual(self.apply(cached), report)
        self.assertEqual(len(cached.versions()["versions"]), 1)
        with app._lock(self.root), self.assertRaises(BlockingIOError):
            self.apply(cached)

    def test_mpi_is_an_optional_reviewed_component(self):
        refine = app.Compute(self.root, self.bundle, self.pin, mode="sdf-refine")
        self.assertIn("openmpi", refine.preview()["components"])
        profile = json.loads((self.bundle / "compute.json").read_bytes())
        del profile["versions"]["openmpi"]
        del profile["files"]["tools/openmpi"]
        app._atomic(self.bundle / "compute.json", profile)
        no_mpi = app.Compute(self.root, self.bundle, app._sha(app._encode(profile)), mode="sdf-refine")
        self.assertNotIn("openmpi", no_mpi.preview()["components"])
        self.assertNotIn("openmpi", self.apply(no_mpi)["components"])

    def test_bad_cache_refuses_before_execution(self):
        source = self.bundle / app.PYTHON
        source.write_bytes(b"x" * source.stat().st_size)
        with self.assertRaisesRegex(ValueError, "Changed compute member"):
            self.apply()
        self.probe.assert_not_called()
        self.assertFalse(self.install.active.exists())
        with self.assertRaises(ValueError):
            app.Compute(self.root, self.bundle, "a" * 64).preview()

    def test_retained_versions_and_new_copy_for_repair(self):
        first = self.apply()
        old = self.install.versions()["active"]
        exe = Path(first["python"])
        exe.chmod(0o600)
        self.assertEqual(self.install.preview()["action"], "repair")
        with self.assertRaises(ValueError):
            self.install.inspect()
        new = self.apply()
        self.assertNotEqual(first["fingerprint"], new["fingerprint"])
        self.assertEqual(stat.S_IMODE(exe.stat().st_mode), 0o600)
        self.assertEqual(app._pointer(self.root / "previous.json")["version"], old)
        self.assertEqual(len(self.install.versions()["versions"]), 2)
        (Path(new["root"]) / "runtime/foreign.pth").touch()
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            self.install.inspect()

    def test_failed_update_and_interrupt(self):
        first = self.apply()
        other = app.Compute(self.root, self.bundle, self.pin, mode="xyz-quick")
        view = other.preview()
        self.assertEqual(view["action"], "update")
        with patch("shutil.disk_usage") as disk, self.assertRaisesRegex(ValueError, "storage"):
            disk.return_value.free = 0
            self.apply(other)
        self.assertEqual(self.install.inspect(), first)
        with patch.object(app, "_probe", side_effect=RuntimeError("probe")), self.assertRaises(RuntimeError):
            self.apply(other)
        self.assertEqual(self.install.inspect(), first)
        second = self.apply(other)
        self.assertEqual(set(second["software"]), {"isostat"})
        old = app._pointer(self.root / "previous.json")
        self.assertEqual(self.install.inspect(version=old["version"]), first)
        with self.assertRaises(ValueError):
            self.install.inspect()

    def test_resume_verified_copy_after_activation_interruption_with_low_space(self):
        import local_port
        home = self.bundle.parent
        kit = dict(pin=self.pin, archive=home / "offline.tar.gz")
        with patch("local_provision.linux_home", return_value=home):
            target = local_port.Target(kit, None, home / "state", "sdf-quick", False)
            target.base.mkdir(mode=0o700, parents=True)
            self.bundle.rename(target.base / ("cache-" + self.pin))
            root = target.base / "compute"
            original = target.stage()
            write = app._atomic

            def interrupt(path, value):
                if path == root / "active.json":
                    raise OSError("power")
                write(path, value)

            with patch.object(app, "_atomic", side_effect=interrupt), self.assertRaisesRegex(OSError, "power"):
                target.install(original)
            self.assertFalse((root / "active.json").exists())
            version = "version-" + original["confirmation"]
            receipt = (root / "journal" / (version + ".json")).read_bytes()
            reopened = local_port.Target(kit, None, home / "state", "sdf-quick", False)
            with patch("shutil.disk_usage") as disk, patch.object(app.Compute, "_copy") as copy:
                disk.return_value.free = original["peak_extra_bytes"] - 1
                resumed = reopened.stage()
                self.assertLessEqual(resumed["peak_extra_bytes"], disk.return_value.free)
                self.assertGreater(resumed["peak_extra_bytes"], 0)
                self.assertEqual(resumed["confirmation"], app._sha(app._encode(
                    {k:v for k,v in resumed.items() if k != "confirmation"})))
                with self.assertRaises(ValueError):
                    reopened.install(original)
                disk.return_value.free = 0
                with self.assertRaisesRegex(ValueError, "storage"):
                    reopened.install(resumed)
                disk.return_value.free = resumed["peak_extra_bytes"]
                report = reopened.install(resumed)
                copy.assert_not_called()
            self.assertEqual(report["root"], str(root / version))
            self.assertEqual((root / "active.json").read_bytes(), receipt)
            self.assertEqual(reopened.stage()["action"], "reuse")

    def test_resume_requires_matching_journal_and_unchanged_tree(self):
        self.apply()
        upgrade = app.Compute(self.root, self.bundle, self.pin, mode="sdf-refine")
        view = upgrade.preview()
        with patch.object(app, "_probe", side_effect=RuntimeError("interrupted")), self.assertRaises(RuntimeError):
            self.apply(upgrade)
        resumed = upgrade.preview()
        self.assertLess(resumed["peak_extra_bytes"], view["peak_extra_bytes"])
        version = "version-" + view["confirmation"]
        log = upgrade.journal / (version + ".json")
        row = app._pointer(log)
        app._atomic(log, dict(row, mode="sdf-quick"))
        with self.assertRaises(ValueError):
            upgrade.apply(resumed["confirmation"], confirmed=True)
        app._atomic(log, row)
        (self.root / version / app.PYTHON).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            upgrade.apply(resumed["confirmation"], confirmed=True)
        self.assertEqual(self.install.inspect()["mode"], "sdf-quick")

    def _crash_on_replace(self, install, destination):
        """Die with the target lock held. The child inherits only fixture probes and ledger."""
        replace = os.replace

        def interrupt(src, dst):
            if dst == destination:
                os._exit(78)
            return replace(src, dst)

        pid = os.fork()
        if not pid:
            try:
                with patch.object(os, "replace", interrupt):
                    self.apply(install)
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 78)

    def test_third_activation_crash_keeps_old_and_new_rollback_paths(self):
        first = self.apply()
        second = app.Compute(self.root, self.bundle, self.pin, mode="xyz-quick")
        third = app.Compute(self.root, self.bundle, self.pin, mode="sdf-refine")
        report = self.apply(second)
        old = self.root / "previous.json"
        original = old.read_bytes()
        before = maintenance.plan(second, "rollback")
        self.assertEqual(before["previous"]["version"], Path(first["root"]).name)
        stale = third.preview()
        self._crash_on_replace(third, third.active)
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual(maintenance.plan(second, "rollback"), before)
        self.assertEqual(second.inspect(), report)
        with self.assertRaises(ValueError):
            third.apply(stale["confirmation"], confirmed=True)
        self._crash_on_replace(third, old)
        self.assertEqual(old.read_bytes(), original)
        current = third.inspect()
        previous = maintenance.plan(third, "rollback")
        self.assertEqual(previous["previous"], before["active"])
        with self.assertRaises(ValueError):
            maintenance.apply(second, "rollback", before["confirmation"], confirmed=True)
        with self.assertRaises(PermissionError):
            maintenance.apply(third, "rollback", previous["confirmation"], confirmed=False)
        self.assertEqual(old.read_bytes(), original)
        maintenance.apply(third, "rollback", previous["confirmation"], confirmed=True)
        self.assertEqual(second.inspect(), report)
        self.assertEqual(app._pointer(old), before["active"])
        with self.assertRaisesRegex(ValueError, "no_previous"):
            maintenance.plan(second, "rollback")
        # Reinstall the same immutable third version without reusing a stale transition.
        self._crash_on_replace(third, third.active)
        with patch.object(third, "_copy", side_effect=AssertionError):
            self.assertEqual(self.apply(third), current)
        self.assertEqual(maintenance.plan(third, "rollback"), previous)
        self.assertFalse(list(self.root.glob(".previous-*.json")))
        self.assertEqual(len(third.versions()["versions"]), 3)

    def test_new_release_requires_the_prior_pin_and_an_idle_ledger(self):
        before = self.apply()
        profile = self.bundle / "compute.json"
        app._atomic(profile, dict(json.loads(profile.read_bytes()), version="next"))
        newer = app.Compute(self.root, self.bundle, app._sha(profile.read_bytes()))
        self.assertNotEqual(newer.pin, self.pin)
        # A new attempt appears while the previous activation is staged.
        def check():
            if list(self.root.glob(".previous-*.json")):
                raise ValueError("active_work")
        with patch.object(app, "_idle", side_effect=check), self.assertRaisesRegex(ValueError, "active_work"):
            self.apply(newer)
        self.assertEqual(self.install.inspect(), before)
        self._crash_on_replace(newer, self.root / "previous.json")
        active = newer.inspect()
        for other in (None, "0"*64):
            with self.assertRaisesRegex(ValueError, "no_previous"):
                maintenance.plan(newer, "rollback", previous_pin=other)
        plan = maintenance.plan(newer, "rollback", previous_pin=self.pin)
        with self.assertRaisesRegex(ValueError, "no_previous"):
            maintenance.apply(newer, "rollback", plan["confirmation"], confirmed=True)
        self.assertEqual(newer.inspect(), active)
        maintenance.apply(newer, "rollback", plan["confirmation"], confirmed=True, previous_pin=self.pin)
        self.assertEqual(self.install.inspect(), before)

    def test_reactivate_upgraded_version_preserves_rollback_and_expires_old_consent(self):
        first = self.apply()
        index = self.bundle / "compute.json"
        app._atomic(index, dict(json.loads(index.read_bytes()), version="next"))
        newer = app.Compute(self.root, self.bundle, app._sha(index.read_bytes()))
        upgraded = self.apply(newer)
        version = Path(upgraded["root"]).name
        previous = self.root / "previous.json"
        old = previous.read_bytes()
        journal = newer.journal / (version + ".json")
        raw = journal.read_bytes()
        marker = self.root / "removed.json"
        stale_rollback = maintenance.plan(newer, "rollback", previous_pin=self.pin)
        stale_removal = stale_install = None
        for cycle in range(2):
            view = maintenance.plan(newer, "uninstall")
            if cycle:
                with self.assertRaisesRegex(ValueError, "activation_changed"):
                    maintenance.apply(newer, "uninstall", stale_removal, confirmed=True)
            maintenance.apply(newer, "uninstall", view["confirmation"], confirmed=True)
            stale_removal = view["confirmation"]
            self.assertEqual(marker.read_bytes(), raw)
            # An old receipt alone grants neither automatic installation nor inspection.
            with self.assertRaisesRegex(ValueError, "offline"):
                app.Compute(self.root, None, newer.pin).preview()
            with self.assertRaises(ValueError):
                newer.inspect()
            plan = newer.preview()
            self.assertEqual(plan["action"], "reactivate")
            self.assertEqual(plan["removed"]["record"], view["active"])
            self.assertEqual(plan["resume_from"], view["active"]["confirmation"])
            self.assertEqual(plan["peak_extra_bytes"], app.RESERVE)
            self.assertIsNone(plan["previous"])
            with self.assertRaises(PermissionError):
                newer.apply(plan["confirmation"])
            for stale in (stale_install, plan["resume_from"]):
                with self.assertRaises(ValueError):
                    newer.apply(stale, confirmed=True)
            stale_install = plan["confirmation"]
            self._crash_on_replace(newer, newer.active)
            self.assertFalse(newer.active.exists())
            self.assertEqual(newer.preview(), plan)
            with patch.object(newer, "_copy", side_effect=AssertionError), patch("shutil.disk_usage") as disk:
                disk.return_value.free = app.RESERVE
                self.assertEqual(newer.apply(plan["confirmation"], confirmed=True), upgraded)
            self.assertEqual(previous.read_bytes(), old)
            self.assertEqual(newer.active.read_bytes(), raw)
            self.assertEqual(marker.read_bytes(), raw)
            self.assertEqual(journal.read_bytes(), raw)
            self.assertEqual(len(newer.versions()["versions"]), 2)
            with self.assertRaisesRegex(ValueError, "activation_changed"):
                maintenance.apply(newer, "rollback", stale_rollback["confirmation"],
                                  confirmed=True, previous_pin=self.pin)
        with self.assertRaisesRegex(ValueError, "no_previous"):
            maintenance.plan(newer, "rollback")
        rollback = maintenance.plan(newer, "rollback", previous_pin=self.pin)
        maintenance.apply(newer, "rollback", rollback["confirmation"], confirmed=True, previous_pin=self.pin)
        self.assertEqual(self.install.inspect(), first)

    def test_reactivation_rechecks_journal_and_selected_files_before_probe(self):
        report = self.apply()
        view = maintenance.plan(self.install, "uninstall")
        maintenance.apply(self.install, "uninstall", view["confirmation"], confirmed=True)
        marker = self.root / "removed.json"
        raw = marker.read_bytes()
        plan = self.install.preview()
        journal = self.install.journal / (view["active"]["version"] + ".json")
        self.probe.reset_mock()
        app._atomic(journal, dict(view["active"], external_xtb=True))
        with self.assertRaisesRegex(ValueError, "activation_changed"):
            self.install.apply(plan["confirmation"], confirmed=True)
        journal.write_bytes(raw)
        exe = Path(report["python"])
        exe.write_bytes(b"x" * exe.stat().st_size)
        with self.assertRaisesRegex(ValueError, "Changed compute member"):
            self.install.apply(plan["confirmation"], confirmed=True)
        self.probe.assert_not_called()
        self.assertEqual(marker.read_bytes(), raw)
        self.assertFalse(self.install.active.exists())

    def test_pending_rollback_never_falls_back_to_unrelated_verified_version(self):
        self.apply()
        second = app.Compute(self.root, self.bundle, self.pin, mode="xyz-quick")
        third = app.Compute(self.root, self.bundle, self.pin, mode="sdf-refine")
        self.apply(second)
        old = self.root / "previous.json"
        self._crash_on_replace(third, old)
        active = app._pointer(third.active)
        pending = third._pending(active)
        expected = pending.read_bytes()
        calls = self.probe.call_count
        # A is intact and journaled but only B was the predecessor of C.
        for raw in (b"{}", old.read_bytes(), None):
            with self.subTest(raw=raw):
                if raw is None:
                    pending.unlink()
                else:
                    pending.write_bytes(raw)
                with self.assertRaises(ValueError):
                    maintenance.plan(third, "rollback")
                self.assertEqual(self.probe.call_count, calls)
                self.assertEqual(app._pointer(third.active), active)
        app._atomic(pending, json.loads(expected))
        self.assertEqual(maintenance.plan(third, "rollback")["previous"], json.loads(expected))
        uninstall = maintenance.plan(third, "uninstall")
        maintenance.apply(third, "uninstall", uninstall["confirmation"], confirmed=True)
        self.assertEqual(self.apply(second)["mode"], "xyz-quick")
        with self.assertRaisesRegex(ValueError, "no_previous"):
            maintenance.plan(second, "rollback")

    def test_second_interrupted_upgrade_never_resurrects_earlier_pending_rollback(self):
        self.apply()
        second = app.Compute(self.root, self.bundle, self.pin, mode="xyz-quick")
        third = app.Compute(self.root, self.bundle, self.pin, mode="sdf-refine")
        self._crash_on_replace(second, self.root / "previous.json")
        report = second.inspect()
        self._crash_on_replace(third, third.active)
        self.assertEqual(maintenance.plan(second, "rollback")["previous"]["mode"], "sdf-quick")
        self.apply(third)
        plan = maintenance.plan(third, "rollback")
        maintenance.apply(third, "rollback", plan["confirmation"], confirmed=True)
        self.assertEqual(second.inspect(), report)
        with self.assertRaisesRegex(ValueError, "no_previous"):
            maintenance.plan(second, "rollback")

    def test_uninstalled_runtime_rechecks_retained_ledger(self):
        import ledger_store
        import local_maintenance
        first = self.apply()
        removal = local_maintenance.plan(self.install, "uninstall")
        local_maintenance.apply(self.install, "uninstall", removal["confirmation"], confirmed=True)
        old = (self.root / "removed.json").read_bytes()
        stale = self.install.preview()
        store = ledger_store.Store(initialize=dict(affinity_cores=4, available_bytes=8 << 30, reserve_bytes=1 << 30))
        with store.transaction("fixture") as db:
            db.execute("INSERT INTO projects VALUES('p','root','snapshot')")
            db.execute("INSERT INTO runs VALUES('r','p','key','compute','[]')")
            db.execute("INSERT INTO attempts(attempt_id,run_id,project,candidate,state) "
                       "VALUES('a','r','p','A','queued')")
        for state, uncertain in (("queued", 0), ("exited", 1)):
            with store.transaction("fixture") as db:
                db.execute("UPDATE attempts SET state=?, uncertain=?", (state, uncertain))
            before = store.path.read_bytes()
            with self.assertRaisesRegex(ValueError, "active_work"):
                self.apply()
            self.assertFalse(self.install.active.exists())
            self.assertEqual((self.root / "removed.json").read_bytes(), old)
            self.assertEqual(store.path.read_bytes(), before)
        with store.transaction("fixture") as db:
            db.execute("UPDATE attempts SET uncertain=0")
        with self.assertRaises(ValueError):
            self.install.apply(stale["confirmation"], confirmed=True)
        original_probe = self.probe.side_effect
        def change_pool(*args):
            with store.transaction("fixture") as db:
                db.execute("INSERT INTO projects VALUES('other','second','snapshot')")
            return original_probe(*args)
        with patch.object(app, "_probe", side_effect=change_pool), self.assertRaisesRegex(
                ValueError, "activation_changed"):
            self.apply()
        self.assertFalse(self.install.active.exists())
        self.assertEqual((self.root / "removed.json").read_bytes(), old)
        self.assertEqual(self.apply(), first)

    def test_first_activation_rechecks_ledger_after_probe(self):
        with patch.object(app, "_idle", side_effect=[None, ValueError("active_work")]), \
                self.assertRaisesRegex(ValueError, "active_work"):
            self.apply()
        self.assertFalse(self.install.active.exists())
        self.assertEqual(self.apply()["mode"], "sdf-quick")

    def test_foreign_targets_links_and_wrong_owner(self):
        with patch("os.getuid", return_value=0), self.assertRaises(ValueError):
            self.install.preview()
        self.root.mkdir(mode=0o700)
        with self.assertRaises(OSError):
            self.install.preview()
        self.root.rmdir()
        self.root.symlink_to(self.bundle)
        with self.assertRaises(ValueError):
            self.install.preview()
        self.assertFalse((self.bundle/"owner.json").exists())


if __name__ == "__main__":
    unittest.main()
