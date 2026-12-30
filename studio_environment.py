"""Read-only hints for a host-authorized desktop session. No executable discovery via PATH."""

from itertools import islice
import json
import os
from pathlib import Path
import re
import sys

from personal_site import _check_id, _unique_fields, validate_site
from runtime_files import _checked


def _entry(path, *, directory=False):
    """Only inspect fixed local roots, refusing links, junctions and special files."""
    if not path.is_absolute() or path.drive.startswith("\\\\") or ".." in path.parts:
        raise ValueError("Invalid root")
    for parent in reversed(path.parents):
        _checked(parent, directory=True)
    return _checked(path, directory=directory)


def _read(path):
    info = _entry(path)
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Changed record")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized record")
    value = json.loads(raw, object_pairs_hook=_unique_fields)
    if type(value) is not dict:
        raise ValueError("Invalid record")
    return value


def _row(kind, state, name="", *, location=""):
    return dict(kind=kind, state=state, name=name, location=location)


def _windows_distributions():
    """HKCU contains registration metadata even for stopped distributions."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss") as root:
            for index in range(min(128, winreg.QueryInfoKey(root)[0])):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as entry:
                        name = winreg.QueryValueEx(entry, "DistributionName")[0]
                        version = winreg.QueryValueEx(entry, "Version")[0]
                    if isinstance(name, str) and re.fullmatch(r"[\w .+-]{1,80}", name):
                        yield name, version
                except OSError:
                    continue
    except FileNotFoundError:
        return


_INVALID = (OSError, ValueError, TypeError, KeyError, RecursionError)


def _desktop(root, platform):
    try:
        record = _read(root / "desktop.json")
        version = record["version"]
        if (type(record["schema"]) is not int or record["schema"] != 1 or record["platform"] != platform
                or not re.fullmatch(r"[\w.+-]{1,48}", version)
                or not re.fullmatch(r"3\.12\.\d+", record["python"])):
            raise ValueError("Unsupported desktop")
        return _row("desktop", "available", version)
    except FileNotFoundError:
        return _row("desktop", "missing")
    except _INVALID:
        return _row("desktop", "incompatible")


def _installed(folder):
    try:
        record = _read(folder / "active.json")
        key = record["manifest"]
        if (record["owner"]["target"] != str(folder) or not re.fullmatch("[a-f0-9]{64}", key)
                or not re.fullmatch("[a-f0-9]{64}", record["confirmation"])):
            raise ValueError("Unrecognized activation")
        _entry(folder / ("version-" + key), directory=True)
        return _row("installation", "review", key[:12])
    except FileNotFoundError:
        return None
    except _INVALID:
        return _row("installation", "incompatible")


def _profiles(folder):
    try:
        _entry(folder, directory=True)
        for item in islice(folder.iterdir(), 128):
            if item.suffix != ".json":
                continue
            try:
                _check_id(item.stem)
                profile = validate_site(_read(item))
                if profile["id"] != item.stem:
                    raise ValueError("Changed profile")
                yield _row("profile", "review", item.stem)
            except _INVALID:
                yield _row("profile", "incompatible")
    except FileNotFoundError:
        return
    except _INVALID:
        yield _row("profile", "incompatible")


def _tools(home):
    """A filename can only ever be a hint. Do not parse or start any binary."""
    for alias, folder in (("local_bin", home / ".local/bin"), ("bin", home / "bin"),
                          ("opt", home / "opt/orca"), ("orca", home / "orca")):
        for name in ("orca", "xtb", "crest", "obabel"):
            try:
                _entry(folder / name)
                yield _row("tool", "review", name, location=alias)
            except FileNotFoundError:
                continue
            except _INVALID:
                yield _row("tool", "incompatible", name, location=alias)


def discover(*, home=None, application=None, platform=None, distributions=None, target="local"):
    """Host-only inputs. Never follow a directory or program named by a loaded record."""
    home = Path.home() if home is None else Path(home)
    root = Path(__file__).resolve().parent.parent if application is None else Path(application)
    platform = platform or {"win32": "windows", "linux": "ubuntu"}.get(sys.platform, "other")
    windows = platform == "windows"
    rows = [_row("model", "available"), _desktop(root, platform)]
    config = home / ("AppData/Roaming" if windows else ".config")
    data = home / ("AppData/Local" if windows else ".local/share")
    for folder in dict.fromkeys((root, home / "Auto-ConfoNMR", data / "Auto-ConfoNMR")):
        if installation := _installed(folder):
            rows.append(installation)
    rows.extend(_profiles(config / "Auto-ConfoNMR/sites"))
    if target != "pbs":
        if windows:
            try:
                for name, version in (distributions or _windows_distributions)():
                    rows.append(_row("wsl", "review" if version == 2 else "incompatible", name))
            except OSError:
                rows.append(_row("wsl", "review"))
            if not any(row["kind"] == "wsl" for row in rows):
                rows.append(_row("wsl", "missing"))
        elif platform == "ubuntu":
            tools = list(_tools(home))
            rows.extend(tools or [_row("tool", "missing")])
    return dict(platform=platform, rows=rows, target=target)
