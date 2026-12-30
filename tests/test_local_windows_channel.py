"""Closed Windows preparation channel. No actual WSL, system paths or user profiles."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import local_windows_channel as ch
from local_windows_native import Blocked

TARGET = dict(distro="Ubuntu", user="alice", uid=1000, home="/home/alice",
              release="22.04", registration="a"*64)
ROW = dict(name="Ubuntu", flavor="ubuntu", registration=TARGET["registration"],
           running=True, version=2)
PIN = "f"*64
POINTER = dict(pin=PIN, version="version-"+"e"*64, mode="xyz-quick",
               external_xtb=False, confirmation="e"*64)
REQUEST = dict(mode="xyz-quick", external_xtb=False, pin=PIN)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_set():
    return {ch.PYTHON: b"interpreter", ch.INSTALLER: b"bootstrap", "compute.json": b"{}"}


def bundle(files, *, link=None):
    source = BytesIO()
    with tarfile.open(fileobj=source, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o700
            if name == link:
                info.type = tarfile.SYMTYPE
                info.linkname = "../../escape"
            archive.addfile(info, BytesIO(data))
    source.seek(0)
    return source


class WindowsChannel(unittest.TestCase):
    def setUp(self):
        self.client = ch.WindowsTarget(TARGET)

    def test_bad_target_no_boot(self):
        cases = dict(user="root", uid=True, home="/mnt/c", release="18.04", registration="unknown",
                     distro="--distribution")
        for key, value in cases.items():
            with self.subTest(key=key), self.assertRaises(Blocked):
                ch.WindowsTarget(dict(TARGET, **{key: value}))
        for change in (dict(running=False), dict(version=1), dict(registration="d"*64)):
            with patch.object(ch.native, "inventory", return_value=[ROW | change]), \
                    patch.object(ch, "probe") as guest, self.assertRaises(Blocked):
                self.client._prefix()
            guest.assert_not_called()

    def test_wrong_guest_user_blocks(self):
        with patch.object(ch.native, "inventory", return_value=[ROW]), \
                patch.object(ch, "probe", return_value=dict(TARGET, uid=2000)), \
                self.assertRaisesRegex(Blocked, "changed"):
            self.client._prefix()

    def test_closed_json_message_and_output(self):
        for raw in (b"[]", b'{"a":1,"a":2}', b'{"x":NaN}', b'{"x":1e999}', b" "*(ch.LIMIT+1)):
            with self.assertRaises(Blocked):
                ch._decode(raw)
        with patch.object(self.client, "_command", return_value=["fixed"]) as cmd, \
                patch.object(ch, "_rpc", return_value={"result": 1}) as rpc:
            for action, body in (("run", REQUEST), ("inspect", {}), ("plan", dict(REQUEST, pin="c"*64)),
                                 ("plan", dict(REQUEST, text="é"*ch.LIMIT))):
                with self.assertRaises(Blocked):
                    self.client.invoke(action, body, pin=PIN)
            cmd.assert_not_called()
            rpc.assert_not_called()
            self.client.invoke("inspect", REQUEST, pin=PIN)
            cmd.assert_called_once_with(PIN, "app/local_target.py")
            self.assertEqual(json.loads(rpc.call_args.args[1]), dict(action="inspect", payload=REQUEST))

    def test_versions_and_journal_bound_before_binary(self):
        entry = "app/local_target.py"
        with patch.object(self.client, "_prefix", return_value=["target"]), \
                patch.object(self.client, "_root", return_value="/home/alice/compute"), \
                patch.object(ch, "_directory"), patch.object(ch, "_verify_files") as verify, \
                patch.object(ch, "_checked_file") as read:
            for broken in (dict(pin="0"*64), dict(version="../escape"), dict(extra=True),
                           dict(mode="model"), dict(external_xtb=1)):
                read.return_value = ch._encode(POINTER | broken)
                with self.assertRaisesRegex(Blocked, "invalid_active"):
                    self.client._command(PIN, entry)
            read.side_effect = [ch._encode(POINTER), b"{}"]
            with self.assertRaisesRegex(Blocked, "invalid_journal"):
                self.client._command(PIN, entry)
            verify.assert_not_called()
            read.side_effect = [ch._encode(POINTER)]*2 + [b"{}"]
            with self.assertRaisesRegex(Blocked, "activation_changed"):
                self.client._command(PIN, entry)
            read.side_effect = [ch._encode(POINTER)]*3
            argv = self.client._command(PIN, entry)
            self.assertEqual(argv[2:-1], ["-I", "-B", "-X", "utf8"])
            self.assertTrue(argv[1].endswith("/"+ch.PYTHON))
            self.assertTrue(argv[-1].endswith("/"+entry))

    def test_refine_separate_binary_stream(self):
        with patch.object(self.client, "_command", return_value=["fixed"]) as cmd, \
                patch.object(ch.native, "launcher", return_value=Path("wsl.exe")), \
                patch.object(subprocess, "Popen") as launch:
            self.client.open_refine(pin=PIN)
            cmd.assert_called_once_with(PIN, "app/local_refine.py")
            self.assertEqual(launch.call_args.args[0][1:], ["fixed", "--receive"])
            self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.PIPE)
            self.assertEqual(launch.call_args.kwargs["stdout"], subprocess.PIPE)
            self.assertEqual(launch.call_args.kwargs["stderr"], subprocess.DEVNULL)
            self.assertFalse(launch.call_args.kwargs["shell"])

    def test_checked_archive(self):
        sample = file_set()
        pin = digest(sample["compute.json"])
        source = bundle(sample)
        size = ch._bundle(source, digest(source.getvalue()), pin)
        self.assertEqual(size, sum(map(len, sample.values())))
        for source, expected in (
            (bundle(sample | {"../outside": b"x"}), pin),
            (bundle(sample, link=ch.PYTHON), pin),
            (bundle({"compute.json": b"{}"}), pin),
            (bundle(sample), "0"*64),
        ):
            with self.assertRaises(Blocked):
                ch._bundle(source, digest(source.getvalue()), expected)

    def test_no_transfer_without_valid_pin_and_approval(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(self.client, "_prefix") as guest:
            path = Path(temp) / "bundle.tar.gz"
            path.write_bytes(bundle(file_set()).getvalue())
            with self.assertRaisesRegex(Blocked, "archive_changed"):
                self.client.bootstrap(path, sha256="a"*64, **REQUEST)
            with self.assertRaisesRegex(Blocked, "confirmation"):
                self.client.bootstrap(path, sha256=digest(path.read_bytes()), action="apply", **REQUEST)
            guest.assert_not_called()

    def test_full_manifest_and_all_file_hashes_before_execution(self):
        specs = {key: dict(sha256=digest(data), executable=True, component="application")
                 for key, data in file_set().items() if key != "compute.json"}
        index = ch._encode(dict(files=specs))
        names = ["", "runtime", "runtime/bin", "app", *specs]
        parts = []
        for name in names:
            parts.extend([name, "f" if name in specs else "d", "1000", "700", "1"])
        listing = ("\0".join(parts)+"\0").encode()
        with patch.object(ch, "_checked_file", return_value=index), patch.object(ch, "_run") as run:
            run.side_effect = [listing, b""]
            ch._verify_files([], "/private", 1000, digest(index), ch.INSTALLER)
            self.assertEqual(run.call_args.args[1], "/usr/bin/sha256sum")
            self.assertIn(b"/private/runtime/bin/python3.12\n", run.call_args.kwargs["data"])
            self.assertIn(b"/private/app/local_compute.py\n", run.call_args.kwargs["data"])
            for wrong in (listing.replace(b"700", b"777"), listing.replace(b"1000", b"2000"),
                          listing.replace(b"\0f\0", b"\0l\0"),
                          listing.replace(b"python3.12", b"startup.py"),
                          listing.replace(b"runtime/bin/python3.12", b"../../escape")):
                run.side_effect = [wrong]
                with self.assertRaises(Blocked):
                    ch._verify_files([], "/private", 1000, digest(index), ch.INSTALLER)

    def test_volume_guard(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ch.native, "inventory", return_value=[ROW]), \
                patch.object(ch, "windows_volumes", return_value={"roles": {}}) as volumes:
            root = Path(temp)
            folder = ch.private_directory(root / "private", create=True)
            storage = dict(work=1, output=2, scratch=3)
            self.client.volumes(folder, storage)
            volumes.assert_called_once_with(TARGET["distro"], folder, storage)
            with self.assertRaises(Blocked):
                self.client.volumes(root / ".." / root.name, storage)


if __name__ == "__main__":
    unittest.main()
