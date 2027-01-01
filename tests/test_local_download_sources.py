"""S01-S04. Synthetic archives and launcher substitutes only, never an installed WSL."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import component_cache
import download_sources as sources
import local_port
import local_windows
import local_windows_native as native
import supply_verify


class SourceCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"APPDATA": str(self.home),
                                                  "XDG_CONFIG_HOME": str(self.home)}))
        self.store = sources.Sources()
        self.path = self.home / "Auto-ConfoNMR" / "sources.json"
        self.assertEqual(self.path, self.store.path)
        self.enterContext(patch.object(component_cache, "_download",
                                       side_effect=AssertionError("network")))
        self.enterContext(patch.object(native, "run", side_effect=AssertionError("launcher")))
        self.admin = self.enterContext(patch.object(native, "install_system", return_value=3010))

    def commit(self, action, **kw):
        details, apply = self.store.plan(action, **kw)
        self.assertEqual(details["before"], self.store.inspect())
        self.assertEqual(details["after"], apply())
        self.assertEqual(details["after"], self.store.inspect())
        return self.store.load()


class PreferenceTests(SourceCase):
    def test_default_and_explicit_offline_are_read_only_until_confirmed(self):
        snap = self.store.load()
        self.assertFalse(snap.exists)
        self.assertEqual((snap.system, snap.distro, snap.components, snap.media),
                         ("default", "default", "bundled", None))
        self.assertFalse(component_cache.ORIGINS or supply_verify.RELEASES)
        self.assertEqual(self.store.inspect(), snap.summary())
        self.store.plan("create")
        self.assertFalse(self.path.parent.exists())
        after = self.commit("create")
        self.assertTrue(after.exists)
        self.assertEqual(after.encode(), self.path.read_bytes())
        with self.assertRaisesRegex(native.Blocked, "sources_exists"):
            self.store.plan("create")
        self.commit("system_offline")
        offline = self.commit("offline")
        self.assertEqual((offline.system, offline.distro), ("offline", "offline"))
        self.assertEqual(self.commit("reset"), after)
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), offline.encode())
        self.assertFalse(self.admin.called)

    def test_unknown_fields_embedded_channels_wrong_versions_and_duplicates_rejected(self):
        self.commit("create")
        valid = json.loads(self.path.read_bytes())
        for edit, code in (
            ({"schema_version": True}, "sources_version"), ({"schema_version": 0}, "sources_version"),
            ({"schema_version": 2}, "sources_version"),
            ({"wsl": {"system": "offline", "distro": "web", "args": "x"}}, "sources_unknown"),
            ({"wsl": {"system": "web", "distro": "default"}}, "sources_value"),
            ({"wsl": {"system": "default", "distro": ["web"]}}, "sources_value"),
            ({"url": "https://test.invalid"}, "sources_unknown"),
            ({"sha256": "0"*64}, "sources_unknown"), ({"components": "online"}, "sources_value"),
            ({"media": {"compute": "https://test.invalid/file.tar.gz"},
              "components": "local"}, "sources_value"),
            ({"components": "local", "media": {"compute": "../file.tar.gz"}}, "sources_value"),
            ({"components": "local", "media": {"compute": r"\\test.invalid\share\file.tar.gz"}},
             "sources_value"),
            ({"media": {"compute": "undesired.tar.gz"}}, "sources_value"),
            ({"components": "local"}, "sources_value"),
        ):
            with self.subTest(edit=edit):
                self.path.write_text(json.dumps(valid | edit), encoding="utf-8")
                self.assertEqual(self.store.inspect()["code"], code)
                with self.assertRaisesRegex(native.Blocked, code):
                    self.store.load()
        for raw, code in ((b'{"wsl":{"system":1,"system":2}}', "sources_duplicate"),
                          (b'{"secret":1,"secret":2}', "sources_duplicate"),
                          (b"\xff", "sources_format"), (b"[]", "sources_format"),
                          (b"{"*2000, "sources_format"), (b'x'*(sources.LIMIT+1), "sources_format")):
            self.path.write_bytes(raw)
            view = self.store.inspect()
            self.assertFalse(view["valid"])
            self.assertEqual(view["code"], code)
            self.assertNotIn("secret", view["field"])
            self.assertEqual(self.path.read_bytes(), raw)

    def test_invalid_edit_can_be_reset_without_losing_last_valid_backup(self):
        original = self.commit("create")
        self.commit("web")
        self.path.write_bytes(b'{"x": ')
        view = self.store.inspect()
        self.assertEqual(view["field"], "1:7")
        with self.assertRaises(native.Blocked):
            original.check()
        self.assertEqual(self.commit("reset"), original)
        self.assertEqual(self.path.with_suffix(".json.invalid.bak").read_bytes(), b'{"x": ')
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), original.encode())

    def test_competing_change_or_failed_backup_preserves_user_file(self):
        self.commit("create")
        _, stale = self.store.plan("web")
        self.commit("offline")
        with self.assertRaisesRegex(native.Blocked, "sources_changed"):
            stale()
        before = self.path.read_bytes()
        _, restore = self.store.plan("reset")
        with patch.object(sources.personal_site, "_replace", side_effect=PermissionError):
            with self.assertRaisesRegex(native.Blocked, "sources_access"):
                restore()
        self.assertEqual(self.path.read_bytes(), before)
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertEqual(self.store.inspect()["code"], "sources_access")
        self.assertEqual(self.path.read_bytes(), before)

    def test_folder_open_only_for_checked_local_folder(self):
        with patch.object(os, "startfile", create=True) as win, patch.object(
                sources.subprocess, "Popen") as linux:
            with self.assertRaisesRegex(native.Blocked, "sources_missing"):
                self.store.open_folder()
            self.assertFalse(win.called or linux.called)
            self.commit("create")
            self.store.open_folder()
            if os.name == "nt":
                win.assert_called_once_with(str(self.path.parent), "explore")
            else:
                self.assertEqual(linux.call_args.args[0], ["/usr/bin/xdg-open", str(self.path.parent)])
        self.path.rename(self.home / "save")
        self.path.mkdir()
        self.assertEqual(self.store.inspect()["code"], "sources_access")

    def test_two_concurrent_decisions_only_one_wins(self):
        self.commit("create")
        decisions = [self.store.plan(a)[1] for a in ("web", "offline")]

        def confirm(callback):
            try:
                return callback()["distro"]
            except native.Blocked as err:
                return str(err)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(confirm, decisions))
        self.assertCountEqual(results, [self.store.load().distro, "sources_changed"])

    def test_invalid_and_oversized_files_can_be_located_without_reading_or_overwriting(self):
        self.commit("create")
        with patch.object(os, "startfile", create=True) as win, patch.object(
                sources.subprocess, "Popen") as linux:
            for data in (b'{"unterminated"', b"!" * (sources.LIMIT + 1)):
                self.path.write_bytes(data)
                view = self.store.inspect()
                self.assertTrue(view["exists"])
                self.assertFalse(view["valid"])
                self.assertEqual(view["code"], "sources_format")
                with patch.object(Path, "open", side_effect=AssertionError("read")):
                    self.store.open_folder()
                self.assertEqual(self.path.read_bytes(), data)
            self.assertEqual(view["revision"], "")
            for action in ("reset", "create", "web"):
                with self.assertRaisesRegex(native.Blocked, "sources_format"):
                    self.store.plan(action)
            self.assertEqual(self.path.read_bytes(), data)
            os.link(self.path, self.home / "linked")
            with self.assertRaisesRegex(native.Blocked, "sources_access"):
                self.store.open_folder()
            self.assertEqual(win.call_count + linux.call_count, 2)

    @unittest.skipUnless(os.name == "posix", "unprivileged symbolic links")
    def test_folder_open_rejects_both_file_and_parent_symlinks(self):
        self.commit("create")
        with patch.object(sources.subprocess, "Popen") as open_folder:
            original = self.path.rename(self.home / "original")
            self.path.symlink_to(original)
            with self.assertRaisesRegex(native.Blocked, "sources_access"):
                self.store.open_folder()
            alias = self.home / "alias"
            alias.symlink_to(self.path.parent, target_is_directory=True)
            with self.assertRaisesRegex(native.Blocked, "sources_access"):
                sources.Sources(alias / self.path.name).open_folder()
            open_folder.assert_not_called()


class WindowsTests(SourceCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.facts = dict(wsl=True, custom=True, web_download=True, account="a"*64, boot="1",
                          hypervisor=True, vmp=1, free_bytes=15 << 30, options=[])
        self.enterContext(patch.object(native, "host", return_value=self.facts))
        self.enterContext(patch.object(native, "inventory", side_effect=lambda: self.facts["options"]))
        self.setup = local_windows.WindowsSetup(self.home/"state", sources=self.store)

    def prepare(self, name="new", expected=None):
        return self.setup.prepare(name, confirmed=True, expected=expected or self.setup.inspect())

    def test_help_requires_install_specific_web_support(self):
        self.assertTrue(native._web_install("  --install [Options]\n    --web-download\n  --list"))
        self.assertFalse(native._web_install("  --install\n    --name\n  --update\n    --web-download"))
        self.assertFalse(native._web_install("  --install\n    --web-download-extra"))
        self.assertFalse(native._web_install("--web-download"))
        self.assertFalse(native._web_install(""))

    def test_change_after_review_blocks_both_system_and_registration_steps(self):
        self.facts.update(wsl=False, vmp=2)
        before = self.setup.inspect()
        self.commit("system_offline")
        self.assertEqual(self.prepare(expected=before)["code"], "changed")
        self.assertEqual(self.prepare()["code"], "system_offline")
        self.admin.assert_not_called()
        self.facts.update(wsl=True, vmp=1)
        before = self.setup.inspect()
        self.commit("web")
        self.assertEqual(self.prepare(expected=before)["code"], "changed")
        self.facts["web_download"] = False
        self.assertEqual(self.prepare()["code"], "web_unavailable")
        self.commit("offline")
        self.assertEqual(self.prepare()["code"], "distro_offline")
        self.assertFalse(self.setup.record.exists())
        self.assertFalse((self.home/".cloud-init").exists())

    def test_offline_guidance_still_allows_existing_instance(self):
        self.commit("offline")
        row = dict(name="Existing", flavor="ubuntu", registration="a"*64, version=2)
        self.facts["options"] = [row]
        self.assertEqual(self.prepare()["code"], "distro_offline")
        self.assertFalse(self.setup.inspect()["can_install"])
        with patch.object(local_windows, "probe", return_value=dict(uid=1000)) as probe:
            self.assertEqual(self.prepare("Existing")["state"], "ready")
            probe.assert_called_once_with(row)
        self.assertFalse(self.setup.record.exists())

    def test_web_channel_survives_reboot_and_timeout_never_replays(self):
        self.commit("web")
        self.facts.update(wsl=False, vmp=2)
        self.assertEqual(self.prepare()["state"], "restart")
        self.assertEqual(self.prepare()["state"], "restart")
        self.admin.assert_called_once_with()
        self.facts.update(wsl=True, vmp=1, boot="2")
        with patch.object(native, "run", side_effect=native.Blocked("timeout")) as run:
            self.assertEqual(self.prepare()["code"], "timeout")
            name = json.loads(self.setup.record.read_bytes())["name"]
            run.assert_called_once_with("--install", "Ubuntu-26.04", "--name", name, "--version",
                                        "2", "--no-launch", "--web-download", timeout=1200)
            self.commit("default")
            self.assertEqual(self.prepare()["code"], "register_unknown")
            self.assertEqual(run.call_count, 1)

    def test_certificate_error_keeps_system_receipt_unresolved(self):
        self.facts.update(wsl=False, vmp=2)
        self.admin.return_value = 0x80072F8F
        self.assertEqual(self.prepare()["code"], "certificate")
        self.assertEqual(self.setup.resume()["code"], "system_unknown")
        self.assertEqual(self.prepare()["code"], "system_unknown")
        self.admin.assert_called_once_with()

    def test_network_error_keeps_registration_unresolved(self):
        with patch.object(native, "register", return_value=12029) as register:
            self.assertEqual(self.prepare()["code"], "network")
            self.commit("web")
            self.assertEqual(self.prepare()["code"], "register_unknown")
            register.assert_called_once()

    def test_no_guessing_from_unrelated_or_ambiguous_status_codes(self):
        for code in (1, -1, 12030, 0x80102F8F, 0x80072F8F + 2**32, None):
            self.assertEqual(local_windows._install_issue(code, "register_unknown"), "register_unknown")
        self.assertEqual(local_windows._install_issue(0x80072EE7 - 2**32, "unknown"), "network")
        self.assertEqual(local_windows._install_issue(12002, "unknown"), "timeout")


class MediaTests(SourceCase):
    def setUp(self):
        super().setUp()
        self.data = b"fixture only, no executable"
        self.media = self.home / "verified copy.tar.gz"
        self.media.write_bytes(self.data)
        self.kit = dict(archive=self.home / "absent original.tar.gz", pin="f"*64, version="1.2",
                        bytes=len(self.data), expanded=1024, sha256=sha256(self.data).hexdigest())
        self.state = self.home / "state"
        self.peer = self.enterContext(patch.object(local_port, "WindowsTarget")).return_value
        self.enterContext(patch.object(local_port.local_provision, "linux_home", return_value=self.home))
        self.peer.bootstrap.return_value = dict(peak_extra_bytes=1, confirmation="b"*64)

    def target(self):
        target = local_port.Target(self.kit, "selected" if os.name == "nt" else None,
                                   self.state, "sdf-quick", False)
        target.peer = self.peer
        target.use_sources(self.store.load())
        return target

    def select(self):
        return self.commit("local", media=self.media, kit=self.kit)

    def test_same_filename_in_different_directories_has_a_distinct_private_label(self):
        self.assertEqual(self.store.inspect()["media_id"], "")
        old = self.select().summary()
        directory = self.home / "PRIVATE"
        directory.mkdir()
        self.media = self.media.rename(directory / self.media.name)
        new = self.select().summary()
        self.assertEqual(old["media"], new["media"])
        self.assertRegex(new["media_id"], r"^[0-9a-f]{12}$")
        self.assertNotEqual(old["media_id"], new["media_id"])
        self.assertNotIn("PRIVATE", json.dumps(new))
        self.assertEqual(self.commit("offline").summary()["media_id"], new["media_id"])

    def test_wrong_or_replaced_media_cannot_create_a_preference(self):
        with self.assertRaisesRegex(native.Blocked, "missing_kit"):
            self.store.plan("local", media=self.media, kit=None)
        _, apply = self.store.plan("local", media=self.media, kit=self.kit)
        for payload in (self.data[:4], b"x" * len(self.data)):
            self.media.write_bytes(payload)
            with self.assertRaisesRegex(native.Blocked, "media_mismatch"):
                apply()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.peer.bootstrap.called)

    def test_moved_external_media_or_edited_config_invalidates_install(self):
        self.select()
        target = self.target()
        plan = target.stage()
        self.assertEqual(self.peer.bootstrap.call_count, 1)
        self.commit("bundled")
        with self.assertRaisesRegex(native.Blocked, "sources_changed"):
            target.install(plan)
        self.select()
        target = self.target()
        plan = target.stage()
        self.media.rename(self.home / "moved")
        with self.assertRaisesRegex(native.Blocked, "media_unavailable"):
            target.install(plan)
        self.assertTrue(all("action" not in call.kwargs for call in self.peer.bootstrap.call_args_list))

    def test_external_file_uses_same_verified_cache_and_repairs_only_corruption(self):
        self.select()
        target = self.target()
        with patch.object(component_cache, "_copy", wraps=component_cache._copy) as copy:
            plan = target.stage()
            cached = self.peer.bootstrap.call_args.args[0]
            self.assertNotEqual(cached, self.media)
            self.assertEqual(cached.read_bytes(), self.data)
            target.install(plan)
            self.assertEqual(self.peer.bootstrap.call_args.kwargs["action"], "apply")
            self.assertEqual(copy.call_count, 1)
            self.commit("bundled")
            self.target().stage()  # No original media, same verified archive still available.
            self.assertEqual(copy.call_count, 1)
            cached.write_bytes(b"!" * len(self.data))
            self.select()
            self.target().stage()
            self.assertEqual(cached.read_bytes(), self.data)
            self.assertEqual(copy.call_count, 2)
        self.assertFalse(self.kit["archive"].exists())

    def test_multibyte_path_low_space_and_interrupted_staging(self):
        self.media = self.media.rename(self.home / "计算 1.tar.gz")
        self.select()
        target = self.target()
        with patch.object(component_cache.shutil, "disk_usage", return_value=Mock(free=1)):
            with self.assertRaisesRegex(native.Blocked, "low_space"):
                target.stage()
        with patch.object(component_cache.os, "fsync", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                target.stage()
        self.assertFalse(list(self.state.rglob("compute.tar.gz")))
        self.assertFalse(self.peer.bootstrap.called)
        plan = target.stage()
        target.install(plan)
        self.assertEqual([x.kwargs.get("action") for x in self.peer.bootstrap.call_args_list],
                         [None, "apply"])

    @unittest.skipUnless(sys.platform == "linux" and os.getuid() != 0, "ordinary Linux user only")
    def test_native_local_archive_reuses_and_repairs_verified_tree_and_activation(self):
        import test_local_compute

        fixture = test_local_compute.InstallationTests("test_explicit_selection_and_offline_reuse")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        with tarfile.open(self.media, "w:gz") as archive:
            for member in sorted(fixture.bundle.rglob("*")):
                if member.is_file():
                    archive.add(member, arcname=member.relative_to(fixture.bundle).as_posix())
        data = self.media.read_bytes()
        self.kit.update(pin=fixture.pin, bytes=len(data), sha256=sha256(data).hexdigest())
        self.select()

        def reopen():
            target = local_port.Target(self.kit, None, self.state, "sdf-quick", False)
            target.use_sources(self.store.load())
            return target

        with patch.object(component_cache, "_copy", wraps=component_cache._copy) as copy:
            first = reopen()
            active = first.install(first.stage())
            other = reopen()
            self.assertEqual(other.stage()["action"], "reuse")
            self.assertEqual(first.cache, other.cache)
            # An invalid extracted member and installation are repaired in new directories.
            damaged = first.cache / local_port.local_compute.PYTHON
            damaged.write_bytes(b"damaged")
            Path(active["python"]).chmod(0o600)
            repairing = reopen()
            plan = repairing.stage()
            self.assertEqual(plan["action"], "repair")
            self.assertNotEqual(repairing.cache, first.cache)
            self.assertNotEqual(repairing.install(plan)["root"], active["root"])
            self.assertEqual(damaged.read_bytes(), b"damaged")
            self.assertEqual(reopen().stage()["action"], "reuse")
            self.assertEqual(copy.call_count, 1)
        self.peer.bootstrap.assert_not_called()


if __name__ == "__main__":
    unittest.main()
