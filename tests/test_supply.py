"""Offline release inventory and signed downloads. No package, browser or job is launched."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from layer_guard import inspect_sources, runtime_closure
from runtime_files import runtime_paths
from site_doctor import task_needs


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "distribution"


def read(name):
    return json.loads((DIST / name).read_bytes())


class InventoryTests(unittest.TestCase):
    def test_inventory_reproduces_from_inputs(self):
        self.assertTrue((DIST / "sbom.cdx.json").is_file(), "missing offline SBOM")
        import test_supply_lock as supply
        supply.build(check=True)

    def test_three_separate_allowlists_and_import_closure(self):
        info = inspect_sources(ROOT)
        self.assertTrue((DIST / "manifests/desktop.json").exists(), "no desktop allowlist")
        desktop, remote, snapshot = [read(f"manifests/{k}.json") for k in ("desktop", "remote", "snapshot")]
        for doc in (desktop, remote, snapshot):
            self.assertEqual(doc["files"], sorted(set(doc["files"])))
            runtime_closure(info, set(doc["files"]))
            self.assertIn("pbs_qstat.py", doc["files"])
            self.assertFalse(any(x.startswith(("tests/", "test_", "prototypes/", "confonmr-resources/",
                                               "config/", "distribution/")) for x in doc["files"]))
        self.assertEqual(set(snapshot["files"]), runtime_paths(pbs=False))
        self.assertEqual(set(snapshot["files"] + snapshot["pbs_extra"]), runtime_paths(pbs=True))
        self.assertIn("resources/isostat", snapshot["site_only"])
        self.assertNotIn("resources/isostat", snapshot["files"])
        self.assertIn("wsl_entry.py", remote["files"])
        self.assertEqual(set(info.paths.values()) - set(desktop["files"]) - set(remote["files"]),
                         {"installer.py", "packaging/maintain.py", "packaging/pbs/build.py", "packaging/ubuntu/build.py",
                          "packaging/ubuntu/smoke.py", "packaging/windows/build.py", "packaging/windows/probe.py",
                          "check_population.py", "check_sc03.py", "replay_population.py",
                          "replay_rc2.py", "sts_sensitivity.py", "site_card.py"})
        for name in ("studio_setup.py", "web_studio.py", "task_host.py", "release_summary.py",
                     "download_sources.py", "settings_transfer.py", "studio_assets/settings.js",
                     "studio_assets/source-panel.js"):
            self.assertIn(name, desktop["files"])
            self.assertNotIn(name, remote["files"])
            self.assertNotIn(name, snapshot["files"])

    def test_isolated_imports_from_the_three_manifests(self):
        for role, modules in [("desktop", "studio_setup task_host release_summary desktop_host local_desktop"),
                              ("remote", "local_project wsl_entry managed_service"),
                              ("snapshot", "nmrflow project_console pbs_qstat")]:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as dst:
                doc = read(f"manifests/{role}.json")
                for name in doc["files"]:
                    dest = Path(dst) / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / name, dest)
                script = """
import importlib, sys
from pathlib import Path
def guard(event, args):
    if event in ('subprocess.Popen', 'os.system', 'socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError(event)
sys.addaudithook(guard)
sys.path.insert(0, str(Path.cwd()))
for name in sys.argv[1:]:
    assert Path(importlib.import_module(name).__file__).parent == Path.cwd()
"""
                subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", script, *modules.split()],
                               cwd=dst, check=True, timeout=30)

    def test_capabilities_match_effective_requirements(self):
        self.assertTrue((DIST / "capabilities.json").exists(), "missing task dependency matrix")
        cases = read("capabilities.json")
        for name, case in cases.items():
            if "query" not in case:
                continue
            expected = task_needs(**case["query"])
            with self.subTest(name=name):
                self.assertEqual(case["requirements"], json.loads(json.dumps(expected)))
                for template in expected["templates"]:
                    self.assertIn("resources/" + template, runtime_paths(pbs=False))
        self.assertEqual(cases["model"]["requirements"]["tools"], [])
        self.assertEqual(set(cases["sdf-quick"]["requirements"]["tools"]), {"crest", "obabel", "isostat"})
        self.assertEqual(set(cases["xyz-refine"]["requirements"]["tools"]),
                         {"orca", "openmpi", "shermo", "isostat"})
        self.assertFalse(cases["xyz-refine"]["conditional"])
        self.assertIn("xtb", cases["sdf-refine"]["conditional"])
        self.assertIn("scipy", cases["population"]["requires"])
        self.assertIn("chromium-headless-shell", cases["tests"]["requires"])
        for filename in ("ubuntu-compute", "wsl-compute"):
            groups = read(f"locks/{filename}.json")["capabilities"]
            self.assertFalse(set(groups["xyz-refine"]) & {"crest", "obabel", "openbabel-wheel", "xtb"})
            self.assertFalse(set(groups["sdf-quick"]) & {"orca", "openmpi", "shermo", "openpyxl"})
            self.assertIn("matplotlib", groups["xyz-ecd"])

    def test_population_stereocheck_imports(self):
        code = "import sys; sys.modules['rdkit'] = None; import population_sensitivity"
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True,
                                text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rdkit", result.stderr)
        self.assertIn("stereocheck.py", result.stderr)
        for target in ("windows-desktop", "ubuntu-desktop", "ubuntu-compute", "wsl-compute"):
            group = read(f"locks/{target}.json")["capabilities"]["population"]
            self.assertLessEqual({"numpy", "scipy", "rdkit", "pillow"}, set(group))

    def test_blocked_artifacts_and_dependency_edges(self):
        self.assertTrue((DIST / "locks/wsl-compute.json").exists(), "missing platform lock")
        import test_supply_lock as supply
        bom = read("sbom.cdx.json")
        self.assertEqual(bom["bomFormat"], "CycloneDX")
        refs = {c["bom-ref"] for c in bom["components"]}
        self.assertEqual(len(refs), len(bom["components"]))
        self.assertEqual({d["ref"] for d in bom["dependencies"]}, refs)
        for dep in bom["dependencies"]:
            self.assertLessEqual(set(dep["dependsOn"]), refs)
        for target in supply.TARGETS:
            lock = read(f"locks/{target}.json")
            rows = lock["components"]
            self.assertFalse(lock["download_enabled"])
            for key, row in rows.items():
                self.assertIn(target + "/" + key, refs)
                self.assertLessEqual(set(row["dependencies"]), rows.keys())
                self.assertTrue(row["blockers"])
                self.assertIn("rollback", row)
                review = row["review"]
                self.assertEqual(review["platform"], target)
                self.assertEqual(review["acquisition"], "disabled")
                self.assertTrue(review["license_basis"] and review["fallback"])
                self.assertEqual(review["affected"], sorted(
                    k for k, names in lock["capabilities"].items() if key in names
                    or (key in ("xtb", "openconf") and k in ("sdf-quick", "sdf-refine"))))
                measured = row["artifact"] or row["observed"] or {}
                self.assertEqual(set(review["pending"]), {field for field in ("version", "source", "bytes", "sha256")
                                                          if {**row, **measured}.get(field) is None})
                for field in ("bytes", "sha256"):
                    self.assertEqual(review[field], measured.get(field))
                if key == "orca":
                    self.assertEqual(review["route"], "user-import")
                self.assertNotIn("latest", str(row).lower())
                self.assertNotIn("chromium-headless-shell", rows)
            if target.endswith("compute"):
                self.assertFalse({"playwright", "chromium", "greenlet"} & rows.keys())
                self.assertEqual(rows["orca"]["distribution"], "user-import")
                self.assertIsNone(rows["orca"]["artifact"])
                self.assertEqual(rows["isostat"]["distribution"], "local-only")
                self.assertIn("share/xtb/param_gfn2-xtb.txt", rows["xtb"]["notices_and_data"])
            else:
                self.assertFalse({"orca", "openmpi", "crest", "obabel", "shermo", "xtb"} & rows.keys())
                self.assertIsNone(rows["chromium"]["artifact"])
                self.assertEqual(rows["chromium"]["version"], "161.0.8219.4")


class SignatureTests(unittest.TestCase):
    """An ephemeral key and separate namespace must never authorize production."""
    def setUp(self):
        self.assertTrue((ROOT / "tests/test_supply_verify.py").exists(), "no signature verifier")
        import test_supply_verify as verifier
        self.verify = verifier
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.stage = self.root / "download"
        self.stage.mkdir()
        self.payload = self.stage / "payload.bin"
        self.payload.write_bytes(b"fixture")
        self.document = {
            "schema": 1, "purpose": "fixture", "target": "windows-desktop", "version": "1.0",
            "files": [{"name": self.payload.name, "component": "python", "bytes": 7,
                       "sha256": hashlib.sha256(b"fixture").hexdigest()}],
        }

    def keys(self):
        ssh = shutil.which("ssh-keygen")
        self.assertTrue(ssh, "OpenSSH is needed for the isolated signing test")
        key = self.root / "ephemeral"
        subprocess.run([ssh, "-q", "-t", "ed25519", "-N", "", "-C", "fixture", "-f", str(key)],
                       check=True, timeout=15)
        self.public = " ".join(key.with_suffix(".pub").read_text().split()[:2])
        self.raw = self.verify.encode(self.document)
        proc = subprocess.run([ssh, "-Y", "sign", "-n", self.verify.TEST_NS, "-f", str(key)],
                              input=self.raw, capture_output=True, check=True, timeout=15)
        self.sig = proc.stdout

    def check(self, **overrides):
        args = dict(raw=self.raw, signature=self.sig, public=self.public,
                    pinned=self.document, directory=self.stage)
        return self.verify.verify_fixture(**(args | overrides))

    def test_valid_fixture_never_authorizes_production(self):
        self.keys()
        self.check()
        with self.assertRaisesRegex(ValueError, "trust"):
            self.verify.verify_release(self.raw, self.sig, self.stage, "windows-desktop")

    def test_tamper_manifest_or_signature_and_replay(self):
        self.keys()
        other = self.root / "second"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "fixture", "-f", str(other)],
                       check=True, timeout=15)
        wrong = " ".join(other.with_suffix(".pub").read_text().split()[:2])
        for changed in (dict(raw=self.raw + b"\n"), dict(signature=self.sig[:-27]),
                        dict(signature=b""), dict(public=wrong),
                        dict(pinned=self.document | {"target": "wsl-compute"}),
                        dict(pinned=self.document | {"version": "0.9"})):
            with self.subTest(fields=list(changed)), self.assertRaises(ValueError):
                self.check(**changed)

    def test_missing_extra_wrong_size_and_digest(self):
        self.keys()
        for content in (b"forgery", b"bad", b"fixture!"):
            self.payload.write_bytes(content)
            with self.assertRaises(ValueError):
                self.check()
        self.payload.write_bytes(b"fixture")
        (self.stage / "extra").touch()
        with self.assertRaises(ValueError):
            self.check()
        (self.stage / "extra").unlink()
        self.payload.unlink()
        with self.assertRaises(ValueError):
            self.check()
        other = self.root / "external"
        other.write_bytes(b"fixture")
        os.link(other, self.payload)
        with self.assertRaises(ValueError):
            self.check()
        if os.name != "nt":
            self.payload.unlink()
            self.payload.symlink_to(other)
            with self.assertRaises(ValueError):
                self.check()

    def test_invalid_pin_refused_even_when_signed(self):
        for change in (dict(name="../payload.bin"), dict(name="C:thing"), dict(name="a\\b"),
                       dict(name="con.txt"), dict(name="a."), dict(name="bad:stream"),
                       dict(component="orca"), dict(bytes=True), dict(sha256="x"*64)):
            with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                pinned = deepcopy(self.document)
                pinned["files"][0].update(change)
                self.verify.validate(pinned, purpose="fixture")
        self.document["files"].append(self.document["files"][0] | {"name": "PAYLOAD.BIN"})
        with self.assertRaises(ValueError):
            self.verify.validate(self.document, purpose="fixture")
