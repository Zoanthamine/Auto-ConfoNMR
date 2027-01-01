"""B07. No test contacts a real launcher, administrator or user's home."""
import json
import ctypes
from copy import deepcopy
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

import local_windows as setup
import local_windows_native as native


def instance(name="Ubuntu", **options):
    return dict(name=name, version=2, registration="b"*64, flavor="ubuntu", running=False) | options


class Preparation(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.home = Path(sandbox.name)
        self.root = self.home / "state"
        self.desktop = setup.WindowsSetup(self.root)
        self.facts = dict(wsl=True, custom=True, account="a"*64, boot="1", vmp=1,
                          free_bytes=12 << 30, options=[])
        self.patch(Path, "home", return_value=self.home)
        self.host = self.patch(native, "host", return_value=self.facts)
        self.patch(native, "inventory", side_effect=lambda: self.facts["options"])
        self.system = self.patch(native, "install_system", return_value=3010)
        self.register = self.patch(native, "register", side_effect=self.register_instance)
        self.guest = self.patch(native, "run", side_effect=AssertionError("Unplanned guest access"))

    def patch(self, owner, name, **kwargs):
        change = patch.object(owner, name, **kwargs)
        self.addCleanup(change.stop)
        return change.start()

    def register_instance(self, name):
        self.assertEqual(self.cloud(name).read_bytes(), setup.CLOUD)
        self.facts["options"].append(instance(name))
        return 0

    def cloud(self, name):
        return self.home / ".cloud-init" / (name + ".user-data")

    def prepare(self, name="new"):
        return self.desktop.prepare(name, confirmed=True)

    def test_read_only_inventory_and_defer(self):
        self.assertEqual(self.desktop.inspect()["code"], "empty")
        self.facts["wsl"] = False
        self.assertEqual(self.desktop.resume()["code"], "system")
        for decision in (1, False, "yes", {}):
            self.assertEqual(self.desktop.prepare("new", confirmed=decision)["code"], "cancelled")
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertFalse(self.system.called or self.register.called or self.guest.called)

    def test_policy_firmware_permissions_space(self):
        for exc, code in [(native.Blocked("policy"), "policy"),
                          (native.Blocked("virtualization"), "virtualization"),
                          (PermissionError(), "access_denied")]:
            self.host.side_effect = exc
            result = self.prepare()
            self.assertEqual(result["code"], code)
            self.assertTrue(result["can_model"])
        self.host.side_effect = None
        self.facts["free_bytes"] = 1024
        self.assertEqual(self.prepare()["code"], "windows_space")
        self.facts.update(free_bytes=20 << 30, custom=False)
        self.assertEqual(self.prepare()["code"], "unsupported_launcher")
        self.facts.update(vmp=2, custom=True)
        self.assertEqual(self.prepare()["code"], "vmp_unavailable")
        self.assertFalse(self.root.exists())
        self.assertFalse(self.system.called or self.register.called)

    def test_uac_declined_retry_then_reboot_same_account(self):
        self.facts.update(wsl=False, vmp=2)
        self.system.side_effect = native.Blocked("elevation_declined")
        self.assertEqual(self.prepare()["code"], "elevation_declined")
        self.system.side_effect = None
        self.assertEqual(self.prepare()["state"], "restart")
        self.desktop = setup.WindowsSetup(self.root)
        self.assertEqual(self.desktop.resume()["state"], "restart")
        self.assertEqual(self.prepare()["state"], "restart")
        self.assertEqual(self.system.call_count, 2)
        self.facts.update(account="c"*64, boot="2", wsl=True, vmp=1)
        self.assertEqual(self.desktop.resume()["code"], "changed")
        self.assertEqual(self.prepare()["code"], "changed")
        self.facts["account"] = "a"*64
        self.assertEqual(self.desktop.resume()["pending"], "register")
        self.assertFalse(self.register.called)
        self.assertEqual(self.prepare()["pending"], "initialize")
        row = self.facts["options"][0]
        self.assertTrue(native.NEW.fullmatch(row["name"]))
        self.assertNotIn(b"sudo", setup.CLOUD)
        self.assertNotIn(b"password", setup.CLOUD)
        self.assertIn(b"lock_passwd: true", setup.CLOUD)
        self.assertEqual(self.desktop.resume()["pending"], "initialize")
        with patch.object(setup, "probe", return_value={"uid": 1000}) as probe:
            self.assertEqual(self.prepare()["state"], "ready")
            probe.assert_called_once_with(row, first=True)
            self.assertNotIn("cloud_id", json.loads(self.desktop.record.read_bytes()))
            self.assertEqual(self.prepare()["state"], "ready")
            probe.assert_called_with(row, first=False)
        self.assertEqual(self.register.call_count, 1)
        row["registration"] = "e"*64
        self.assertEqual(self.prepare()["code"], "changed")

    def test_status_unknown_not_replayed(self):
        self.facts.update(wsl=False, vmp=2)
        self.system.side_effect = native.Blocked("system_unknown")
        self.assertEqual(self.prepare()["code"], "system_unknown")
        self.assertEqual(self.prepare()["code"], "system_unknown")
        self.assertEqual(self.system.call_count, 1)
        self.assertFalse(self.register.called)

    def test_restart_without_a_registration_reports_the_new_host_limit(self):
        self.facts.update(wsl=False, vmp=2)
        self.assertEqual(self.prepare()["state"], "restart")
        original = self.desktop.record.read_bytes()
        self.facts.update(wsl=True, vmp=1, boot="2")
        for custom, free, code in ((False, 12 << 30, "unsupported_launcher"),
                                   (True, 1024, "windows_space")):
            self.facts.update(custom=custom, free_bytes=free)
            for rows in ([], [instance("old", version=1)]):
                self.facts["options"] = rows
                view = self.desktop.resume()
                self.assertEqual((view["state"], view["code"]), ("blocked", code))
                self.assertFalse(view["can_install"])
                self.assertEqual(self.prepare()["code"], code)
            self.facts["options"] = [instance()]
            self.assertEqual(self.desktop.resume()["state"], "select")
            with patch.object(setup, "probe", return_value={"uid": 1000}):
                self.assertEqual(self.prepare("Ubuntu")["state"], "ready")
        self.assertEqual(self.desktop.record.read_bytes(), original)
        self.system.assert_called_once_with()
        self.register.assert_not_called()
        self.facts.update(free_bytes=12 << 30, options=[])
        self.assertEqual(self.desktop.resume()["pending"], "register")

    def test_confirmation_is_scoped_to_current_host_and_registration(self):
        self.facts["options"] = [instance()]
        reviewed = deepcopy(self.desktop.inspect())
        self.facts["options"][0]["registration"] = "c"*64
        self.assertEqual(self.desktop.prepare("Ubuntu", confirmed=True, expected=reviewed)["code"],
                         "changed")
        self.facts.update(wsl=False, options=[])
        self.assertEqual(self.desktop.prepare("new", confirmed=True, expected=reviewed)["code"],
                         "changed")
        self.assertFalse(self.root.exists())
        self.assertFalse(self.guest.called or self.system.called or self.register.called)

    def test_no_restart_when_component_ready(self):
        self.facts.update(wsl=False, vmp=2)
        updated = dict(self.facts, wsl=True, vmp=1, hypervisor=True)
        self.host.side_effect = [self.facts, updated]
        self.system.return_value = 0
        self.assertEqual(self.prepare()["code"], "register")
        self.assertFalse(self.register.called)

    def interrupt_registration(self, *, committed=False):
        save = self.desktop._save

        def interrupt(item, phase, **changes):
            if phase != "registering" or committed:
                save(item, phase, **changes)
            if phase == "registering":
                raise InterruptedError("simulated shutdown")

        with patch.object(self.desktop, "_save", side_effect=interrupt):
            self.assertEqual(self.prepare()["state"], "blocked")
        self.register.assert_not_called()
        name = json.loads(self.desktop.record.read_bytes())["name"]
        path = self.cloud(name)
        self.assertEqual(path.read_bytes(), setup.CLOUD)
        self.desktop = setup.WindowsSetup(self.root)
        return path

    def test_reconfirm_after_cloud_written_before_registration_intent(self):
        old_review = self.desktop.inspect()
        path = self.interrupt_registration()
        before = path.stat()
        review = self.desktop.resume()
        self.assertEqual(review["pending"], "register")
        self.assertEqual(self.desktop.prepare("new")["code"], "cancelled")
        self.assertEqual(self.desktop.prepare("new", confirmed=True, expected=old_review)["code"],
                         "changed")
        self.register.assert_not_called()
        result = self.desktop.prepare("new", confirmed=True, expected=review)
        self.assertEqual(result["code"], "initialize")
        self.register.assert_called_once_with(path.stem)
        self.assertEqual(path.stat().st_ino, before.st_ino)
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.desktop.resume()["pending"], "initialize")
        self.assertFalse(self.system.called or self.guest.called)

    def test_invalid_or_missing_staged_cloud_is_not_recreated(self):
        path = self.interrupt_registration()
        moved = path.rename(self.home / "preserved")
        self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.assertFalse(path.exists())
        moved.rename(path)
        item = json.loads(self.desktop.record.read_bytes())
        item["cloud_id"] = "invalid"
        self.desktop.record.write_text(json.dumps(item, sort_keys=True), encoding="utf-8")
        self.assertEqual(self.prepare()["code"], "invalid_journal")
        self.assertEqual(path.read_bytes(), setup.CLOUD)
        self.assertFalse(self.register.called or self.system.called or self.guest.called)

    def test_first_boot_accepts_legacy_record_and_keeps_completed_v1_format(self):
        self.assertEqual(self.prepare()["code"], "initialize")
        item = json.loads(self.desktop.record.read_bytes())
        item.pop("cloud_id", None)
        self.desktop.record.write_text(json.dumps(item, sort_keys=True), encoding="utf-8")
        self.desktop = setup.WindowsSetup(self.root)
        with patch.object(setup, "probe", return_value={"uid": 1000}):
            self.assertEqual(self.prepare()["code"], "ready")
        self.assertEqual(json.loads(self.desktop.record.read_bytes()), dict(item, phase="complete"))
        self.register.assert_called_once_with(item["name"])

    def test_no_resend_after_registration_intent_even_before_call(self):
        self.interrupt_registration(committed=True)
        self.assertEqual(self.desktop.resume()["code"], "register_unknown")
        self.assertEqual(self.prepare()["code"], "register_unknown")
        self.assertFalse(self.register.called or self.system.called or self.guest.called)

    def test_unowned_identical_cloud_is_not_adopted_on_retry(self):
        name = "ConfoNMR-26.04-" + "f"*16
        path = self.cloud(name)
        path.parent.mkdir()
        path.write_bytes(setup.CLOUD)
        with patch.object(setup.secrets, "token_hex", return_value="f"*16):
            self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.desktop = setup.WindowsSetup(self.root)
        self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.assertEqual(path.read_bytes(), setup.CLOUD)
        self.assertFalse(self.register.called or self.system.called or self.guest.called)

    def test_recovery_rejects_altered_or_replaced_cloud(self):
        path = self.interrupt_registration()
        path.write_bytes(b"altered")
        self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.assertEqual(path.read_bytes(), b"altered")
        replacement = self.home / "replacement"
        replacement.write_bytes(setup.CLOUD)
        replacement.replace(path)
        self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.assertEqual(path.read_bytes(), setup.CLOUD)
        self.assertFalse(self.register.called or self.system.called or self.guest.called)

    def test_lost_registration_response_no_resend(self):
        self.register.side_effect = native.Blocked("timeout")
        self.assertEqual(self.prepare()["code"], "timeout")
        self.assertEqual(self.desktop.resume()["code"], "register_unknown")
        self.assertEqual(self.prepare()["code"], "register_unknown")
        name = json.loads(self.desktop.record.read_bytes())["name"]
        self.facts["options"].append(instance(name))
        self.assertEqual(self.desktop.resume()["state"], "select")
        self.assertEqual(self.prepare()["code"], "register_unknown")
        self.cloud(name).write_bytes(b"altered")
        view = self.desktop.resume()
        self.assertEqual(self.desktop.prepare(name, confirmed=True, expected=view)["code"],
                         "cloud_conflict")
        self.assertEqual(self.register.call_count, 1)
        self.assertFalse(self.guest.called)

    def test_verified_instance_rechecks_cloud_before_first_launch(self):
        self.assertEqual(self.prepare()["code"], "initialize")
        name = json.loads(self.desktop.record.read_bytes())["name"]
        self.facts["vmp"] = 2
        self.assertEqual(self.prepare(name)["code"], "vmp_unavailable")
        self.facts["vmp"] = 1
        self.cloud(name).write_bytes(b"altered")
        self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.assertEqual(self.prepare(name)["code"], "cloud_conflict")
        self.guest.assert_not_called()

    def test_unrelated_registration_before_intent_cannot_start_with_our_cloud_file(self):
        path = self.interrupt_registration()
        before = self.desktop.record.read_bytes()
        with patch.object(setup, "probe") as probe:
            for name in (path.stem, path.stem.upper()):
                self.facts["options"] = [instance(name)]
                view = self.desktop.inspect()
                for selected in (name, "new"):
                    result = self.desktop.prepare(selected, confirmed=True, expected=view)
                    self.assertEqual(result["code"], "cloud_conflict")
            probe.assert_not_called()
        self.assertEqual(self.desktop.record.read_bytes(), before)
        self.assertEqual(path.read_bytes(), setup.CLOUD)
        self.register.assert_not_called()

    def test_lost_reply_requires_review_and_first_boot_before_binding_registration(self):
        path = self.interrupt_registration(committed=True)
        row = instance(path.stem)
        self.facts["options"] = [row]
        before = self.desktop.record.read_bytes()
        view = self.desktop.inspect()
        with patch.object(setup, "probe", side_effect=native.Blocked("cloud_failed")) as probe:
            self.assertEqual(self.prepare(path.stem)["code"], "register_unknown")
            probe.assert_not_called()
            result = self.desktop.prepare(path.stem, confirmed=True, expected=view)
            self.assertEqual(result["code"], "cloud_failed")
            probe.assert_called_once_with(row, first=True)
            self.assertEqual(self.desktop.record.read_bytes(), before)
            self.assertEqual(self.desktop.resume()["code"], "register_unknown")
            row["registration"] = "e"*64
            result = self.desktop.prepare(path.stem, confirmed=True, expected=view)
            self.assertEqual(result["code"], "changed")
            self.assertEqual(probe.call_count, 1)
        with patch.object(setup, "probe", return_value={"uid": 1000}) as probe:
            result = self.desktop.prepare(path.stem, confirmed=True, expected=self.desktop.inspect())
            self.assertEqual(result["state"], "ready")
            probe.assert_called_once_with(row, first=True)
        saved = json.loads(self.desktop.record.read_bytes())
        self.assertEqual((saved["phase"], saved["registration"]), ("complete", row["registration"]))
        self.assertFalse(self.system.called or self.register.called or self.guest.called)

    def test_competing_windows_cannot_replay_a_registration(self):
        second = setup.WindowsSetup(self.root)
        reviewed = second.inspect()
        results = []

        def overlapping(name):
            # One window has recorded its intent but not yet received a reply.
            results.append(second.prepare("new", confirmed=True, expected=reviewed))
            results.append(second.prepare("new", confirmed=True, expected=second.inspect()))
            return self.register_instance(name)

        self.register.side_effect = overlapping
        self.assertEqual(self.desktop.prepare("new", confirmed=True, expected=reviewed)["code"],
                         "initialize")
        self.assertEqual([result["code"] for result in results], ["changed", "register_unknown"])
        self.assertEqual(second.prepare("new", confirmed=True, expected=reviewed)["code"], "changed")
        self.assertEqual(self.register.call_count, 1)
        self.assertEqual(second.resume()["pending"], "initialize")
        self.guest.assert_not_called()

    def test_registration_changes_after_review_before_guest_wakes(self):
        path = self.interrupt_registration(committed=True)
        self.facts["options"] = [instance(path.stem)]
        before = self.desktop.record.read_bytes()
        reviewed = self.desktop.inspect()
        with patch.object(native, "inventory", return_value=[instance(path.stem, registration="e"*64)]):
            result = self.desktop.prepare(path.stem, confirmed=True, expected=reviewed)
        self.assertEqual(result["code"], "changed")
        self.assertEqual(self.desktop.record.read_bytes(), before)
        self.assertFalse(self.guest.called or self.system.called or self.register.called)

    def test_reserved_choice_cannot_trigger_installer_instead_of_existing_instance(self):
        self.facts["options"].append(instance("new"))
        self.assertEqual(self.prepare("new")["code"], "invalid_selection")
        self.assertFalse(self.register.called or self.system.called)

    def test_preexisting_cloud_or_distribution_never_replaced(self):
        name = "ConfoNMR-26.04-" + "0"*16
        self.cloud(name).parent.mkdir()
        self.cloud(name).write_bytes(b"original")
        with patch.object(setup.secrets, "token_hex", return_value="0"*16):
            self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.assertEqual(self.cloud(name).read_bytes(), b"original")
        self.facts["options"] = [instance(name)]
        self.assertEqual(self.prepare()["code"], "cloud_conflict")
        self.assertFalse(self.system.called or self.register.called or self.guest.called)

    def test_corrupt_or_concurrent_record(self):
        setup.private_directory(self.root, create=True)
        with setup._exclusive(self.root):
            self.assertEqual(self.prepare()["code"], "busy")
        self.desktop.record.write_bytes(b'{"phase":"register"}')
        self.assertEqual(self.prepare()["code"], "invalid_journal")
        self.assertFalse(self.system.called or self.register.called or self.guest.called)

    def test_existing_stopped_wsl1_multiple_and_wrong_linux(self):
        rows = self.facts["options"] = [instance("old", version=1), instance(),
                                       instance("Debian", flavor="debian")]
        self.assertEqual(self.desktop.inspect()["options"], rows)
        self.assertFalse(self.guest.called)
        for name in ("old", "Debian", "bad & name", "--shutdown", "other"):
            self.assertEqual(self.prepare(name)["state"], "blocked")
        with patch.object(setup, "probe", return_value={"uid": 1000}) as probe:
            self.assertEqual(self.prepare("Ubuntu")["state"], "ready")
            probe.assert_called_once_with(rows[1])
        self.assertFalse(self.home.joinpath(".cloud-init").exists())
        self.assertFalse(self.root.exists() or self.register.called or self.system.called)

    def test_fixed_installer_and_locale_independent_list(self):
        self.guest.side_effect = None
        self.guest.return_value = CompletedProcess([], 0, "Ubuntu\r\n".encode("utf-16"))
        self.assertEqual(native._names("--running"), {"Ubuntu"})
        name = "ConfoNMR-26.04-" + "c"*16
        with patch.object(native, "register", self.original):
            self.assertEqual(native.register(name), 0)
            self.guest.assert_called_with("--install", "Ubuntu-26.04", "--name", name, "--version",
                                          "2", "--no-launch", timeout=1200)
            with self.assertRaises(native.Blocked):
                native.register("Ubuntu")

    def test_clean_machine_does_not_launch_installer_stub(self):
        facts = dict(x64=True, desktop=True, hypervisor=False, firmware=True, boot="1", vmp=2)
        with patch.object(native, "host", self.native_host), \
                patch.object(native, "_os_features", return_value=facts), \
                patch.object(native, "_service_present", return_value=False), \
                patch.object(native, "_allowed", return_value=True), \
                patch.object(native, "registrations", return_value={}), \
                patch.object(native, "_sid", return_value="fixture"), \
                patch.object(native, "launcher", return_value=Path(__file__)), \
                patch.object(native.sys, "getwindowsversion", create=True) as windows, \
                patch.object(native.os, "name", "nt"):
            windows.return_value.build = 22000
            self.assertFalse(native.host()["wsl"])
            self.guest.assert_not_called()

    original = staticmethod(native.register)
    native_host = staticmethod(native.host)

    def test_windows_memory_affinity_and_unavailable_readings(self):
        class Kernel:
            available, cpus = (8 << 30), 0b1011

            def GlobalMemoryStatusEx(self, memory):
                self.size = ctypes.sizeof(memory._obj)
                memory._obj.total, memory._obj.available = 16 << 30, self.available
                return 1

            def GetProcessAffinityMask(self, handle, process, system):
                process._obj.value, system._obj.value = self.cpus, 0b1111
                return 1

        kernel = Kernel()
        self.assertEqual(native._limits(kernel), dict(host_available_bytes=8 << 30, site_cores=3))
        self.assertEqual(kernel.size, 64)
        for kernel.available, kernel.cpus in ((0, 2), (17 << 30, 3), (1, 0), (1, 16)):
            with self.assertRaises(native.Blocked):
                native._limits(kernel)

    def test_new_user_and_home_on_verified_guest(self):
        row = instance()
        self.facts["options"].append(row)
        answers = ["status: done", "confonmr", "1000", "confonmr",
                   "6.1-microsoft-standard-WSL2 x86_64", 'ID=ubuntu\nVERSION_ID="26.04"',
                   "/home/confonmr", "/home/confonmr", "2096:0:755\n2096:1000:750", "ext2/ext3", ""]
        with patch.object(setup, "_read_guest", side_effect=answers):
            self.assertEqual(setup.probe(row, first=True)["release"], "26.04")
        for i, value in ((0, "status: running"), (1, "root"), (2, "0"), (3, "sudo"),
                         (4, "wsl1 x86_64"), (5, 'ID=debian\nVERSION_ID="26.04"'),
                         (6, "/mnt/c/User"), (7, "/srv"), (8, "1:0:755\n2:1000:700"),
                         (8, "1:0:755\n1:1000:777"), (9, "9p")):
            with self.subTest(i=i), patch.object(setup, "_read_guest",
                    side_effect=answers[:i] + [value] + answers[i+1:]), self.assertRaises(native.Blocked):
                setup.probe(row, first=True)


if __name__ == "__main__":
    unittest.main()
