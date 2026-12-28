"""T31. Simulate Lxss and Win32, including aliases for one full volume."""
from contextlib import nullcontext
import ctypes
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import wsl_storage as storage
from wsl_protocol import ChannelError


COST = dict(work=200, scratch=300, output=400)


class Registry:
    HKEY_CURRENT_USER = object()

    def __init__(self, base):
        self.keys = {"other": dict(DistributionName="Ubuntu-24.04"),
                     "selected": dict(DistributionName="Ubuntu", BasePath=str(base), Version=2)}

    def OpenKey(self, root, name, *args):
        if root is self.HKEY_CURRENT_USER and name == r"Software\Microsoft\Windows\CurrentVersion\Lxss":
            return nullcontext(self.keys)
        return nullcontext(root[name])

    def QueryInfoKey(self, handle):
        return len(handle), 0, 0

    def EnumKey(self, handle, i):
        return list(handle)[i]

    def QueryValueEx(self, handle, field):
        if field not in handle:
            raise FileNotFoundError(field)
        return handle[field], 1


class Win32:
    def __init__(self):
        self.paths = []
        self.volumes = {"X:\\": "vhd", "Y:\\": "out"}
        self.available = {"X:\\": 500, "Y:\\": 400}

    def GetVolumePathNameW(self, path, root, size):
        self.paths.append(Path(path))
        root.value = "X:\\" if Path(path).name == "private" else "Y:\\"
        return 1

    def GetVolumeNameForVolumeMountPointW(self, root, name, size):
        name.value = self.volumes[root]
        return 1

    def GetDiskFreeSpaceExW(self, root, available, total, free):
        ctypes.cast(available, ctypes.POINTER(ctypes.c_ulonglong))[0] = self.available[root]
        return 1


class WindowsStorageTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.base = root / "private"
        self.output = root / "中文 & 结果"
        self.base.mkdir()
        self.output.mkdir()
        self.disk = self.base / "ext4.vhdx"
        self.disk.touch()
        self.registry = Registry(self.base)
        self.windows = Win32()
        self.enterContext(patch.dict("sys.modules", winreg=self.registry))
        self.enterContext(patch.object(storage, "_kernel32", return_value=self.windows))

    def refused(self, code="windows_storage_unknown", cost=COST):
        with self.assertRaises(ChannelError) as error:
            storage.windows_volumes("Ubuntu", self.output, cost)
        self.assertEqual(error.exception.code, code)

    def test_exact_distro_and_custom_disk(self):
        self.registry.keys["selected"]["VhdFileName"] = "另一份.vhdx"
        self.refused()  # No fallback to a stale ext4.vhdx next to the configured disk.
        self.disk.rename(self.base / "另一份.vhdx")
        actual = storage.windows_volumes("Ubuntu", self.output, COST)
        self.assertCountEqual(self.windows.paths, [self.base, self.output])
        self.assertEqual(json.loads(json.dumps(actual)), dict(
            roles=dict(vhdx="vhd", output="out"),
            volumes=dict(vhd=dict(required_bytes=500, free_bytes=500),
                         out=dict(required_bytes=400, free_bytes=400))))

    def test_same_volume_uses_combined_budget_and_lower_free_space(self):
        self.windows.volumes["Y:\\"] = "vhd"
        self.windows.available = {"X:\\": 1000, "Y:\\": 899}
        self.refused("windows_space")
        self.windows.available["Y:\\"] = 900
        actual = storage.windows_volumes("Ubuntu", self.output, COST)
        self.assertEqual(actual["volumes"], {"vhd": dict(required_bytes=900, free_bytes=900)})

    def test_each_role_can_block(self):
        for role in COST:
            with self.subTest(role=role):
                self.refused("windows_space", {**COST, role: COST[role] + 1})

    def test_ambiguous_or_missing_registration(self):
        self.registry.keys["extra"] = self.registry.keys["selected"]
        self.refused()
        self.registry.keys.clear()
        self.refused()

    def test_unsafe_registration_and_missing_paths(self):
        selected = self.registry.keys["selected"]
        for name in ("", "../ext4.vhdx", r"D:\ext4.vhdx", r"..\ext4.vhdx", "ext4.vhdx:stream"):
            with self.subTest(name=name):
                selected["VhdFileName"] = name
                self.refused()
        del selected["VhdFileName"]
        selected["Version"] = 1
        self.refused()
        selected["Version"] = 2
        self.output = self.disk
        self.refused()
        self.output = self.base / "missing"
        self.refused()

    def test_win32_failure_never_means_zero_cost(self):
        for api in ("GetVolumePathNameW", "GetVolumeNameForVolumeMountPointW", "GetDiskFreeSpaceExW"):
            with self.subTest(api=api), patch.object(self.windows, api, return_value=0):
                self.refused()

    def test_budgets_must_be_complete_positive_integer_bytes(self):
        for cost in ({}, dict(COST, output=False), dict(COST, work=-1), dict(COST, scratch=0),
                     dict(COST, hidden=1)):
            with self.subTest(cost=cost):
                self.refused(cost=cost)
