"""Only a disposable signer and a local HTTP server know about the test source."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import http.client
import http.server
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import component_cache as cache
import local_port
from local_windows_native import private_directory
import supply_verify
import test_supply_verify as fixture


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = private_directory(self.base / "state", create=True)
        self.archive = self.base / "kit.tar.gz"
        self.name = "compute.tar.gz"
        self.data = {self.name: b"test component"}
        self.requests = []
        self.fault = None
        case = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path[1:]
                data = case.data[name]
                self.send_response(302 if case.fault == "redirect" else 200)
                if case.fault == "redirect":
                    self.send_header("Location", "/do-not-follow")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if case.fault == name:
                    data = data[:3]
                case.requests.append((name, len(data)))
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.origin = "127.0.0.1:" + str(server.server_port)
        self.key = self.base / "temporary"
        self.ssh = shutil.which("ssh-keygen")
        self.assertIsNotNone(self.ssh)
        subprocess.run([self.ssh, "-q", "-t", "ed25519", "-N", "", "-C", "test",
                        "-f", self.key], check=True, timeout=10)
        self.public = " ".join(self.key.with_suffix(".pub").read_text().split()[:2])
        self.issue()

    def issue(self, target="ubuntu-compute", version="1.0"):
        self.target = target
        self.archive.write_bytes(self.data[self.name])
        files = [dict(name=k, sha256=digest(v), bytes=len(v), component=target)
                 for k, v in self.data.items()]
        self.kit = dict(version=version, archive=self.archive, bytes=files[0]["bytes"],
                        expanded=65536, sha256=files[0]["sha256"], pin="a" * 64)
        self.doc = dict(schema=1, purpose="fixture", target=target, version=version, files=files)
        self.raw = fixture.encode(self.doc)
        self.sig = subprocess.run([self.ssh, "-Y", "sign", "-n", fixture.TEST_NS, "-f", self.key],
                                  input=self.raw, capture_output=True, check=True, timeout=10).stdout
        origin = self.origin
        self.source = cache._Source(origin, int(time.time()) + 300, self.authenticate,
            lambda item: cache._download(origin, item, http.client.HTTPConnection))

    def authenticate(self):
        supply_verify.check_signature(self.raw, self.sig, self.public, self.doc,
                                      "fixture", self.ssh, fixture.TEST_NS)
        return self.doc

    def fetch(self):
        return cache.compute_archive(self.state, self.target, self.kit,
                                     source=self.source, origin=self.origin)

    def test_signed_loopback_and_offline_bytes_match_no_download_on_cache_hit(self):
        path = self.fetch()
        self.assertEqual(path.read_bytes(), self.archive.read_bytes())
        self.assertEqual(self.fetch(), path)
        offline = cache.compute_archive(self.state, self.target, self.kit)
        self.archive.unlink()
        self.assertEqual(cache.compute_archive(self.state, self.target, self.kit), offline)
        self.assertEqual(offline.read_bytes(), path.read_bytes())
        self.assertEqual(self.requests, [(self.name, 14)])
        self.assertFalse(any(self.state.rglob("active.json")))

    def test_reject_source_target_version_expiry_signature_and_production_override(self):
        original = self.source
        for source in (replace(original, origin="wrong"), replace(original, expires=1)):
            self.source = source
            with self.assertRaises(ValueError):
                self.fetch()
        self.source = original
        self.target = "wsl-compute"
        with self.assertRaisesRegex(ValueError, "target"):
            self.fetch()
        self.target = "ubuntu-compute"
        self.kit["version"] = "2.0"
        with self.assertRaisesRegex(ValueError, "wrong_version"):
            self.fetch()
        self.kit["version"] = "1.0"
        self.sig = self.sig[:-42]
        with self.assertRaises(ValueError):
            self.fetch()
        self.assertFalse(cache.ORIGINS or supply_verify.RELEASES)
        with self.assertRaisesRegex(ValueError, "approved"):
            cache.release_source(self.target, self.raw, self.sig)
        self.assertEqual(self.requests, [])
        self.assertEqual(list(self.state.iterdir()), [])

    def test_truncated_wrong_digest_and_redirect_never_publish(self):
        original = self.data[self.name]
        for fault in (self.name, "digest", "redirect"):
            self.fault = fault
            self.data[self.name] = b"X" * len(original) if fault == "digest" else original
            with self.assertRaises(ValueError):
                self.fetch()
            self.assertFalse(list(self.state.rglob(self.name)))
        self.fault = None
        self.assertEqual(self.fetch().read_bytes(), original)
        self.assertEqual([n for _, n in self.requests], [3, 14, 14, 14])

    def test_interrupted_batch_retries_only_invalid_member_and_rechecks_completed_files(self):
        self.data["extra.bin"] = b"auxiliary"
        self.issue()
        self.fault = "extra.bin"
        with self.assertRaises(ValueError):
            cache.acquire(self.state, self.target, self.origin, self.source)
        self.fault = None
        folder = cache.acquire(self.state, self.target, self.origin, self.source)
        self.assertEqual(self.requests, [(self.name, 14), ("extra.bin", 3), ("extra.bin", 9)])
        (folder / self.name).write_bytes(b"x" * 14)
        cache.acquire(self.state, self.target, self.origin, self.source)
        self.assertEqual((folder / self.name).read_bytes(), self.archive.read_bytes())
        self.assertEqual(self.requests[3:], [(self.name, 14)])

    def test_low_space_and_lost_connection_then_concurrent_open(self):
        with patch("component_cache.shutil.disk_usage", return_value=Mock(free=0)):
            with self.assertRaisesRegex(ValueError, "low_space"):
                self.fetch()
        original = self.source
        self.source = replace(original, open=Mock(side_effect=ConnectionResetError))
        with self.assertRaises(ConnectionResetError):
            self.fetch()
        self.source = original
        with ThreadPoolExecutor(2) as pool:
            a, b = list(pool.map(lambda _: self.fetch(), range(2)))
        self.assertEqual(a, b)
        self.assertEqual(self.requests, [(self.name, 14)])
        with self.assertRaises(ValueError):
            cache.acquire(self.state, self.target, "other", self.source)
        self.sig = b"invalid"
        with self.assertRaises(ValueError):
            self.fetch()
        self.assertEqual(self.requests, [(self.name, 14)])

    def test_offline_missing_or_modified_source_and_orca_exclusion(self):
        self.archive.unlink()
        with self.assertRaisesRegex(ValueError, "missing_kit"):
            cache.compute_archive(self.state, self.target, self.kit)
        self.archive.write_bytes(b"X" * 14)
        with self.assertRaises(ValueError):
            cache.compute_archive(self.state, self.target, self.kit)
        self.data["licensed-ORCA.tar.xz"] = b"never a commercial payload"
        self.issue()
        with self.assertRaises(ValueError):
            cache.acquire(self.state, self.target, self.origin, self.source)
        self.assertFalse(list(self.state.rglob(self.name)))
        self.assertEqual(self.requests, [])

    def test_expired_during_transfer_must_renew_trust_even_for_completed_bytes(self):
        deadline = self.source.expires
        with patch("component_cache.time.time", side_effect=lambda: deadline if self.requests else deadline - 1):
            with self.assertRaisesRegex(ValueError, "expired"):
                self.fetch()
        self.assertFalse(any(self.state.rglob("active.json")))
        self.assertEqual(self.fetch().read_bytes(), self.archive.read_bytes())
        self.assertEqual(self.requests, [(self.name, 14)])

    def test_hardlinked_cache_member_never_overwrites_an_external_file(self):
        path = self.fetch()
        other = self.base / "other"
        other.write_bytes(b"x" * 14)
        path.unlink()
        os.link(other, path)
        with self.assertRaises(ValueError):
            self.fetch()
        self.assertEqual(other.read_bytes(), b"x" * 14)
        self.assertEqual(self.requests, [(self.name, 14)])

    def test_windows_channel_consumes_the_same_checked_cache_on_confirm(self):
        self.issue(target="wsl-compute")
        with patch("local_port.WindowsTarget") as peer, patch("local_port.local_provision.linux_home",
                                                              return_value=self.base):
            target = local_port.Target(self.kit, "selected" if os.name == "nt" else None,
                                       self.state, "sdf-quick", False)
            target.peer = peer.return_value
            target.peer.bootstrap.return_value = dict(peak_extra_bytes=1, confirmation="b" * 64)
            plan = target.stage()
            path = target.peer.bootstrap.call_args.args[0]
            self.assertNotEqual(path, self.archive)
            self.archive.unlink()
            target.install(plan)
            self.assertEqual(target.peer.bootstrap.call_args.args[0], path)
            path.write_bytes(b"x" * 14)
            with self.assertRaises(ValueError):
                target.install(plan)
            self.assertEqual(target.peer.bootstrap.call_count, 2)

    def test_windows_channel_checks_source_again_before_bootstrap(self):
        self.issue(target="wsl-compute")
        with patch("local_port.WindowsTarget") as peer, patch("local_port.local_provision.linux_home",
                                                              return_value=self.base):
            target = local_port.Target(self.kit, "selected" if os.name == "nt" else None,
                                       self.state, "sdf-quick", False)
            target.peer = peer.return_value
            target.peer.bootstrap.return_value = dict(peak_extra_bytes=1, confirmation="b" * 64)
            target._source = lambda: (self.origin, self.source)
            plan = target.stage()
            self.source = replace(self.source, expires=1)
            with self.assertRaisesRegex(ValueError, "expired"):
                target.install(plan)
            self.assertEqual(target.peer.bootstrap.call_count, 1)
            self.assertEqual(self.requests, [(self.name, 14)])

    def runtime(self):
        import test_local_compute
        fixture_case = test_local_compute.InstallationTests("test_explicit_selection_and_offline_reuse")
        self.addCleanup(fixture_case.doCleanups)
        fixture_case.setUp()
        with tarfile.open(self.archive, "w:gz") as archive:
            for path in sorted(fixture_case.bundle.rglob("*")):
                if path.is_file():
                    archive.add(path, arcname=path.relative_to(fixture_case.bundle).as_posix())
        self.data[self.name] = self.archive.read_bytes()
        self.issue()
        self.kit["pin"] = fixture_case.pin

    def port(self, loopback=True):
        port = local_port.Target(self.kit, None, self.state, "sdf-quick", False)
        if loopback:
            port._source = lambda: (self.origin, self.source)
        return port

    @unittest.skipUnless(sys.platform == "linux" and os.getuid() != 0, "ordinary Linux user only")
    def test_extracted_cache_and_install_recheck_after_stage_without_refetch(self):
        self.runtime()
        self.enterContext(patch("local_provision.linux_home", return_value=self.base))
        port = self.port()
        plan = port.stage()
        active = port.base / "compute/active.json"
        self.archive.unlink()
        for path in self.state.rglob(self.name):
            path.unlink()
        good, signature = self.source, self.sig
        for label, source, sig in (
                ("expired", replace(good, expires=1), signature),
                ("wrong_source", replace(good, origin="other"), signature),
                ("signature", good, b"invalid")):
            self.source, self.sig = source, sig
            with self.subTest(problem=label):
                with self.assertRaisesRegex(ValueError, label):
                    self.port().stage()
                with self.assertRaisesRegex(ValueError, label):
                    port.install(plan)
                self.assertFalse(active.exists())
        self.source, self.sig = good, signature
        with patch.object(port, "_source", return_value=("bundled", None)), self.assertRaises(ValueError):
            port.install(plan)
        self.assertFalse(active.exists())
        reopened = self.port()
        self.assertEqual(reopened.stage(), plan)
        reopened.install(plan)
        self.assertTrue(active.exists())
        self.assertEqual(self.requests, [(self.name, len(self.data[self.name]))])

    @unittest.skipUnless(sys.platform == "linux" and os.getuid() != 0, "ordinary Linux user only")
    def test_expiry_during_copy_cannot_activate_and_can_resume_after_review(self):
        self.runtime()
        self.enterContext(patch("local_provision.linux_home", return_value=self.base))
        port = self.port()
        plan = port.stage()
        good = self.source
        copy = local_port.local_compute.Compute._copy

        def expire_after_copy(compute, version):
            copy(compute, version)
            self.source = replace(good, expires=1)

        with patch.object(local_port.local_compute.Compute, "_copy", expire_after_copy):
            with self.assertRaisesRegex(ValueError, "expired"):
                port.install(plan)
        active = port.base / "compute/active.json"
        self.assertFalse(active.exists())
        self.source = good
        reopened = self.port()
        renewed = reopened.stage()
        self.assertEqual(renewed["resume_from"], plan["confirmation"])
        reopened.install(renewed)
        self.assertTrue(active.exists())
        self.assertEqual(self.requests, [(self.name, len(self.data[self.name]))])

    @unittest.skipUnless(sys.platform == "linux" and os.getuid() != 0, "ordinary Linux user only")
    def test_real_activation_from_both_sources_and_resume_before_switch(self):
        self.runtime()
        trees = []
        for mode in ("bundled", "loopback"):
            home = self.base / mode
            home.mkdir(mode=0o700)
            with patch("local_provision.linux_home", return_value=home):
                def target():
                    return self.port(mode == "loopback")
                port = target()
                plan = port.stage()
                self.assertFalse((port.base / "compute/active.json").exists())
                resumed = target()
                self.assertEqual(resumed.stage(), plan)
                result = resumed.install(plan)
                version = Path(result["root"])
                trees.append({p.relative_to(version): digest(p.read_bytes())
                              for p in version.rglob("*") if p.is_file()})
                pointer = port.base / "compute/active.json"
                before = pointer.read_bytes()
                self.assertEqual(target().stage()["action"], "reuse")
                with self.assertRaises(ValueError):
                    resumed.install(plan)
                self.assertEqual(pointer.read_bytes(), before)
                self.assertFalse(result["compute_authority"])
                self.assertEqual(len(list((port.base / "compute").glob("version-*"))), 1)
        self.assertEqual(trees[0], trees[1])
        self.assertEqual(self.requests, [(self.name, len(self.data[self.name]))])
