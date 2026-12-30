"""User-level files only. No external connection, installer or user profile."""
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import installer as app


def _compete(root, source, index, confirmation):
    with patch.object(app, "_inventory", return_value=(source, index)):
        try:
            app.Installer(root).apply(confirmation)
        except RuntimeError as exc:
            if "Another installation owns this target" in str(exc):
                return
            raise
    raise AssertionError("Competing installer activated a second copy")


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "Desktop 试装"
        self.source = self.base / "distribution"
        self.source.mkdir()
        self.index = {}
        self.add("one", b"first")
        self.add("nested/two", b"second")

    def add(self, name, data):
        path = self.source / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        self.index[name] = dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())

    def client(self):
        with patch.object(app, "_inventory", return_value=(self.source, self.index.copy())):
            return app.Installer(self.root)

    def apply(self, client):
        return client.apply(client.preview()["confirmation"])

    def test_preview_cannot_install_or_append_actions(self):
        client = self.client()
        plan = client.preview()
        self.assertFalse(self.root.exists())
        self.assertEqual(plan["steps"], ["stage", "verify", "activate"])
        self.assertFalse(plan["compute_authority"] or plan["reboot"] or plan["admin_actions"])
        self.assertEqual(plan["download_bytes"], 0)
        self.assertGreater(plan["peak_extra_bytes"], plan["expanded_bytes"])
        plan["steps"].append("execute")
        for fake in [plan, app._digest(app._encode(plan)), None, True]:
            with self.assertRaises(ValueError):
                client.apply(fake)
        self.assertFalse(self.root.exists())

    def test_real_local_inventory_and_noninteractive_refusal(self):
        for options in [[], ["--apply"], ["--url", "invalid"], ["--admin"], ["--config", "input.json"]]:
            result = subprocess.run([sys.executable, "-IB", "-X", "utf8", app.__file__,
                                     str(self.root), *options], capture_output=True, text=True,
                                    encoding="utf8", input="INSTALL\n", timeout=20)
            self.assertEqual(result.returncode, 2 if options else 0, result.stderr)
            self.assertFalse(self.root.exists())
        client = app.Installer(self.root)
        path = self.apply(client)
        self.assertTrue((path / "studio_setup.py").is_file())
        self.assertFalse((path / "installer.py").exists())
        self.assertEqual(client.preview()["action"], "reuse")
        with patch.object(app, "DESKTOP_PIN", "0"*64), self.assertRaises(ValueError):
            app.Installer(self.root)

    def test_first_owner_crash_and_competing_empty_target_do_not_prevent_safe_retry(self):
        client = self.client()
        with patch.object(app, "_atomic", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.apply(client)
        self.assertFalse(self.root.exists())
        self.apply(self.client())
        competitor = self.base / "empty"
        competitor.mkdir()
        identity = competitor.stat().st_ino
        other = self.base / "unpublished"
        other.mkdir()
        with self.assertRaises(OSError):
            app._publish_new(other, competitor)
        self.assertTrue(other.exists())
        self.assertEqual(competitor.stat().st_ino, identity)

    def test_reopen_each_commit_boundary_and_no_repeat_activation(self):
        for stage in ("confirmed", "staged", "verified", "active"):
            self.root = self.base / stage
            client = self.client()
            confirmed = client.preview()
            original = client._record
            def stop(plan, step):
                if step == stage:
                    raise InterruptedError
                return original(plan, step)
            with self.subTest(stage=stage), patch.object(client, "_record", stop):
                with self.assertRaises(InterruptedError):
                    self.apply(client)
            self.assertEqual(client.active.exists(), stage == "active")
            other = self.client()
            original_time = other.active.stat().st_mtime_ns if other.active.exists() else None
            self.apply(other)
            stamp = other.active.stat().st_mtime_ns
            if original_time:
                self.assertEqual(original_time, stamp)
            with patch.object(other, "_transfer", side_effect=AssertionError), \
                 patch.object(app, "_atomic", side_effect=AssertionError):
                self.apply(other)
            self.assertEqual(other.active.stat().st_mtime_ns, stamp)
            self.assertEqual(len(list((self.root / "journal").glob("*.json"))), 4)
            receipt = self.root / "journal" / (confirmed["confirmation"] + "-active.json")
            self.assertEqual(json.loads(receipt.read_bytes())["plan"], confirmed)

    def test_return_to_prior_version_keeps_both_receipts_across_interruption(self):
        first = self.client()
        self.apply(first)
        self.add("one", b"updated")
        self.apply(self.client())
        first_plan = first.preview()
        record = first._record
        def crash(plan, step):
            if step == "active":
                raise InterruptedError
            record(plan, step)
        with patch.object(first, "_record", crash), self.assertRaises(InterruptedError):
            self.apply(first)
        self.apply(first)
        records = list((self.root / "journal").glob("*-active.json"))
        self.assertEqual(len(records), 3)
        self.assertIn(first_plan, [json.loads(path.read_bytes())["plan"] for path in records])

    def test_partial_transfer_rechecks_cache_and_preserves_old_version(self):
        old = self.client()
        before = self.apply(old)
        pointer = old.active.read_bytes()
        self.add("one", b"changed")
        for failure in (ConnectionError("proxy unavailable"), ConnectionResetError("offline"),
                        ssl.SSLCertVerificationError(), TimeoutError(), InterruptedError()):
            new = self.client()
            fetch = new._transfer
            def fail(name, size):
                if name != "one":
                    raise failure
                return fetch(name, size)
            with patch.object(new, "_transfer", fail), self.assertRaises(type(failure)):
                self.apply(new)
            self.assertEqual(pointer, old.active.read_bytes())
            self.assertEqual((before / "one").read_bytes(), b"first")
            self.assertFalse(new.final.exists())
        cache = new.cache / self.index["one"]["sha256"]
        self.assertEqual(cache.read_bytes(), b"changed")
        cache.write_bytes(b"corrupt")
        with patch.object(new, "_transfer", return_value=b"corrupt"), self.assertRaises(ValueError):
            self.apply(new)
        self.assertEqual(pointer, old.active.read_bytes())
        with patch.object(new, "_transfer", wraps=fetch) as calls:
            self.apply(new)
        self.assertEqual(calls.call_count, 2)
        self.assertEqual((new.final / "one").read_bytes(), b"changed")
        self.assertEqual((before / "one").read_bytes(), b"first")

    def test_no_cache_trust_after_staging(self):
        client = self.client()
        stage = client._stage
        def corrupt():
            stage()
            (client.cache / self.index["one"]["sha256"]).write_bytes(b"other")
        with patch.object(client, "_stage", corrupt), self.assertRaises(ValueError):
            self.apply(client)
        self.assertFalse(client.active.exists())
        with patch.object(client, "_transfer", wraps=client._transfer) as fetch:
            self.apply(client)
        fetch.assert_called_once_with("one", 5)

    def test_cross_version_lock_stale_plan_and_disk_full(self):
        client = self.client()
        stale = client.preview()["confirmation"]
        self.apply(client)
        self.add("one", b"new")
        other = self.client()
        with app._lock(self.root), self.assertRaisesRegex(RuntimeError, "owns"):
            self.apply(other)
        with patch.object(shutil, "disk_usage", return_value=shutil.disk_usage(self.base)._replace(free=0)):
            with self.assertRaisesRegex(OSError, "space"):
                self.apply(other)
        self.assertEqual(client.preview()["action"], "reuse")
        with self.assertRaises(ValueError):
            other.apply(stale)
        self.apply(other)
        with self.assertRaises(ValueError):
            client.apply(stale)

    def test_competing_process_cannot_activate_or_replay_same_confirmation(self):
        first = self.client()
        original = self.apply(first)
        previous = first.active.read_bytes()
        self.add("one", b"upgraded")
        upgrade = self.client()
        confirmation = upgrade.preview()["confirmation"]
        assemble = upgrade._assemble

        def compete():
            assemble()
            other = multiprocessing.get_context("spawn").Process(
                target=_compete, args=(self.root, self.source, self.index, confirmation))
            other.start()
            try:
                other.join(30)
                self.assertEqual(other.exitcode, 0)
            finally:
                if other.is_alive():
                    other.terminate()
                    other.join()
                other.close()
            self.assertEqual(first.active.read_bytes(), previous)

        with patch.object(upgrade, "_assemble", side_effect=compete):
            installed = upgrade.apply(confirmation)
        self.assertEqual((original / "one").read_bytes(), b"first")
        self.assertEqual((installed / "one").read_bytes(), b"upgraded")
        with self.assertRaises(ValueError):
            self.client().apply(confirmation)
        self.assertEqual(len(list((self.root / "journal").glob("*-active.json"))), 2)

    def test_does_not_take_over_unknown_directories_or_linked_cache(self):
        self.root.mkdir(mode=0o700)
        existing = self.root / "private"
        existing.write_bytes(b"user")
        with self.assertRaises((OSError, ValueError)):
            self.apply(self.client())
        self.assertEqual(list(self.root.iterdir()), [existing])
        self.root = self.base / "clean"
        client = self.client()
        with patch.object(client, "_stage", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.apply(client)
        client.cache.mkdir()
        (client.cache / self.index["one"]["sha256"]).hardlink_to(existing)
        with self.assertRaises(ValueError):
            self.apply(client)
        self.assertEqual(existing.read_bytes(), b"user")
        self.assertFalse(client.active.exists())
