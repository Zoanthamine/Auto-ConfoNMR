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
