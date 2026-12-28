"""Account for the WSL2 virtual disk and Windows output on their actual volumes."""
import ctypes
from pathlib import Path, PureWindowsPath
import stat

from wsl_protocol import ChannelError, check_body


def _disk_directory(distro):
    import winreg

    matches = []
    key = r"Software\Microsoft\Windows\CurrentVersion\Lxss"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as root:
        for index in range(winreg.QueryInfoKey(root)[0]):
            with winreg.OpenKey(root, winreg.EnumKey(root, index)) as item:
                if winreg.QueryValueEx(item, "DistributionName")[0] != distro:
                    continue
                if winreg.QueryValueEx(item, "Version")[0] != 2:
                    raise ValueError("Expected WSL2")
                base = Path(winreg.QueryValueEx(item, "BasePath")[0])
                try:
                    name = winreg.QueryValueEx(item, "VhdFileName")[0]
                except FileNotFoundError:
                    name = "ext4.vhdx"
                if (not base.is_absolute() or not isinstance(name, str)
                        or PureWindowsPath(name).name != name or ":" in name
                        or not name.casefold().endswith(".vhdx")):
                    raise ValueError("Invalid WSL2 disk location")
                matches.append(base / name)
    disk, = matches  # An absent or ambiguous registration cannot prove capacity.
    # A running VM can hold the VHDX open exclusively. Inspect metadata only.
    meta = disk.lstat()
    if (not stat.S_ISREG(meta.st_mode)
            or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Expected a regular VHDX file")
    return disk.parent


def _kernel32():
    kernel = ctypes.WinDLL("kernel32")
    text, buffer = ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_wchar)
    number = ctypes.POINTER(ctypes.c_ulonglong)
    kernel.GetVolumePathNameW.argtypes = [text, buffer, ctypes.c_uint32]
    kernel.GetVolumeNameForVolumeMountPointW.argtypes = [text, buffer, ctypes.c_uint32]
    kernel.GetDiskFreeSpaceExW.argtypes = [text, number, number, number]
    return kernel


def _volume(directory):
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError("Expected an absolute existing directory")
    path = str(directory.resolve(strict=True))
    root = ctypes.create_unicode_buffer(32768)
    name = ctypes.create_unicode_buffer(128)
    available = ctypes.c_ulonglong()
    kernel = _kernel32()
    if (not kernel.GetVolumePathNameW(path, root, len(root)) or not root.value
            or not kernel.GetVolumeNameForVolumeMountPointW(root.value, name, len(name)) or not name.value
            or not kernel.GetDiskFreeSpaceExW(root.value, ctypes.byref(available), None, None)):
        raise OSError("Cannot measure volume")
    return name.value.casefold(), available.value


def windows_volumes(distro, output, storage):
    """Measure caller-visible free bytes. This is a preflight, not a reservation."""
    roles, volumes = {}, {}
    try:
        check_body("probe", {"storage": storage})
        # In the worst case every new Linux byte also grows the backing file.
        for role, folder, cost in (
            ("vhdx", _disk_directory(distro), storage["work"] + storage["scratch"]),
            ("output", Path(output), storage["output"]),
        ):
            volume, available = _volume(folder)
            roles[role] = volume
            row = volumes.setdefault(volume, dict(required_bytes=0, free_bytes=available))
            row["required_bytes"] += cost
            row["free_bytes"] = min(row["free_bytes"], available)
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        raise ChannelError("windows_storage_unknown") from exc
    if any(row["required_bytes"] > row["free_bytes"] for row in volumes.values()):
        raise ChannelError("windows_space")
    return dict(roles=roles, volumes=volumes)
