"""Private Windows installation and configuration channel. Never accept argv or paths from a page."""
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import threading

import local_windows_native as native
from local_compute import components
from local_windows import _find, probe
from local_windows_native import Blocked, DIGEST, checked, private_directory, require
from wsl_storage import _disk_directory, _volume, windows_volumes

LIMIT = 128 << 10
MANIFEST_LIMIT = 8 << 20
ACTIONS = {"inspect", "plan", "apply", "verify", "water", "history", "maintain"}
MODES = {"xyz-quick", "sdf-quick", "xyz-refine", "sdf-refine", "xyz-core-refine", "sdf-core-refine"}
PYTHON = "runtime/bin/python3.12"
INSTALLER = "app/local_compute.py"


def _unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "duplicate_key")
    return data


def _finite(text):
    value = float(text)
    require(math.isfinite(value), "invalid_json")
    return value


def _decode(data, limit=LIMIT):
    require(len(data) <= limit, "message_size")
    result = json.loads(data.decode("utf8"), object_pairs_hook=_unique, parse_constant=_finite,
                        parse_float=_finite)
    require(isinstance(result, dict), "invalid_json")
    return result


def _encode(body):
    data = json.dumps(body, allow_nan=False, separators=(",", ":")).encode()
    require(len(data) <= LIMIT, "message_size")
    return data


def _rpc(command, data):
    """Cap the pipe while reading. Timeout or a dropped response can follow a committed write."""
    exe = native.launcher()
    with subprocess.Popen([exe, *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, **native.process_options(exe)) as proc:
        timer = threading.Timer(900, proc.kill)
        timer.start()
        try:
            proc.stdin.write(data)
            proc.stdin.close()
            raw = proc.stdout.read(LIMIT + 1)
            require(len(raw) <= LIMIT, "message_size")
            require(proc.wait() == 0, "target_failed")
            return _decode(raw)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def _run(prefix, *argv, data=b"", timeout=60):
    result = native.run(*prefix, *argv, data=data, timeout=timeout)
    require(not result.returncode, "target_check")
    return result.stdout


def _regular_name(name):
    path = PurePosixPath(name)
    require(name and len(name) <= 1024 and name.isprintable() and "\\" not in name and ":" not in name
            and (name == "compute.json" or name.startswith(("app/", "runtime/", "tools/")))
            and not path.is_absolute() and path.parts and ".." not in path.parts
            and path.as_posix() == name, "unsafe_member")


def _bundle(source, digest, pin):
    """Hash the entire input first. Neither pin comes from the archive."""
    checksum = hashlib.sha256()
    for chunk in iter(lambda: source.read(1 << 20), b""):
        checksum.update(chunk)
    require(checksum.hexdigest() == digest, "archive_changed")
    source.seek(0)
    size, seen, files = 0, set(), set()
    with tarfile.open(fileobj=source, mode="r:gz") as archive:
        for member in archive:
            _regular_name(member.name)
            require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and not member.linkname
                    and not member.issparse() and member.mode in (0o600, 0o700)
                    and member.name not in seen and 0 <= member.size <= 256 << 20, "unsafe_member")
            seen.add(member.name)
            size += member.size
            require(size <= 2 << 30 and len(seen) <= 20000, "archive_size")
            if member.isfile():
                files.add(member.name)
                if member.name == "compute.json":
                    require(member.size <= MANIFEST_LIMIT, "manifest_size")
                    require(hashlib.sha256(archive.extractfile(member).read()).hexdigest() == pin,
                            "manifest_changed")
    require({INSTALLER, PYTHON, "compute.json"} <= files, "incomplete_archive")
    source.seek(0)
    return size


def _directory(prefix, path, uid, *, create=False, private=True):
    if create:
        exists = native.run(*prefix, "/usr/bin/test", "-e", path)
        if exists.returncode:
            _run(prefix, "/usr/bin/mkdir", "-m", "700", "--", path)
    require(_run(prefix, "/usr/bin/realpath", "-e", path) == (path + "\n").encode(), "unsafe_path")
    _run(prefix, "/usr/bin/test", "-d", path)
    owner, mode = _run(prefix, "/usr/bin/stat", "-c", "%u:%a", path).split(b":")
    require(int(owner) == uid and not int(mode, 8) & (0o077 if private else 0o022), "unsafe_path")


def _checked_file(prefix, path, uid, limit):
    require(_run(prefix, "/usr/bin/realpath", "-e", path) == (path + "\n").encode(), "unsafe_path")
    _run(prefix, "/usr/bin/test", "-f", path)
    owner, mode, links = _run(prefix, "/usr/bin/stat", "-c", "%u:%a:%h", path).split(b":")
    require(int(owner) == uid and int(mode, 8) == 0o600 and int(links) == 1, "unsafe_path")
    raw = _run(prefix, "/usr/bin/head", "-c", str(limit + 1), path)
    require(len(raw) <= limit, "manifest_size")
    return raw


def _verify_files(prefix, folder, uid, pin, script, selected=None):
    """Before trusting guest Python, verify all installed code and reject extra import paths."""
    raw = _checked_file(prefix, folder + "/compute.json", uid, MANIFEST_LIMIT)
    require(hashlib.sha256(raw).hexdigest() == pin, "manifest_changed")
    specs = _decode(raw, MANIFEST_LIMIT)["files"]
    if selected is not None:
        specs = {k: v for k, v in specs.items() if v["component"] in selected}
    require(isinstance(specs, dict) and {PYTHON, script} <= specs.keys(), "incomplete_install")
    directories = {str(p) for key in specs for p in PurePosixPath(key).parents} | {""}
    listing = _run(prefix, "/usr/bin/find", folder, "-xdev", "-printf", r"%P\0%y\0%U\0%m\0%n\0")
    parts = listing.decode("utf-8").split("\0")
    require(parts.pop() == "" and len(parts) % 5 == 0, "unsafe_tree")
    files = set()
    checks = bytearray()
    for offset in range(0, len(parts), 5):
        name, kind, owner, mode, count = parts[offset:offset + 5]
        require(kind in ("f", "d") and int(owner) == uid and not int(mode, 8) & 0o7077,
                "unsafe_tree")
        if kind == "d":
            require(name in directories and mode == "700", "unsafe_tree")
            continue
        if name == "compute.json":
            continue
        _regular_name(name)
        require(name in specs and count == "1" and name not in files, "unsafe_tree")
        require(mode == ("700" if specs[name]["executable"] else "600"), "unsafe_tree")
        files.add(name)
        digest = specs[name]["sha256"]
        require(DIGEST.fullmatch(digest), "invalid_hash")
        checks.extend(f"{digest}  {folder}/{name}\n".encode())
    require(files == specs.keys(), "incomplete_install")
    _run(prefix, "/usr/bin/sha256sum", "--check", "--status", "--strict", "-",
         data=bytes(checks), timeout=300)


class WindowsTarget:
    """Bound by a trusted host to one verified account + WSL2 registration."""

    def __init__(self, target):
        require(isinstance(target, dict) and target.keys() == {
            "distro", "user", "uid", "home", "release", "registration"}, "invalid_target")
        name, user = target["distro"], target["user"]
        require(isinstance(name, str) and native.NAME.fullmatch(name) and isinstance(user, str)
                and native.USER.fullmatch(user) and user != "root"
                and type(target["uid"]) is int and 1000 <= target["uid"] < 2**32 - 1
                and target["home"] == "/home/" + user
                and target["release"] in ("22.04", "24.04", "26.04")
                and isinstance(target["registration"], str)
                and DIGEST.fullmatch(target["registration"]), "invalid_target")
        self._target = dict(target)

    def _prefix(self):
        t = self._target
        row = _find(native.inventory(), t["distro"], t["registration"])
        require(row["running"], "distribution_stopped")
        require(probe(row, user=t["user"]) == t, "changed")
        prefix = ["--distribution", t["distro"], "--user", t["user"], "--cd", "/", "--exec"]
        require(_run(prefix, "/usr/bin/printenv", "WSL_DISTRO_NAME").strip() == t["distro"].encode(),
                "changed")
        return [*prefix, "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
                "HOME=" + t["home"], "USER=" + t["user"], "WSL_DISTRO_NAME=" + t["distro"]]

    def volumes(self, output, storage):
        t = self._target
        _find(native.inventory(), t["distro"], t["registration"])
        folder = private_directory(output)
        return windows_volumes(t["distro"], folder, storage)

    def _root(self, prefix, *, create=False):
        parent = self._target["home"]
        for segment in (".local", "share", "Auto-ConfoNMR"):
            parent += "/" + segment
            _directory(prefix, parent, self._target["uid"], create=create,
                       private=segment == "Auto-ConfoNMR")
        return parent + "/compute"

    def _activation(self, pin):
        require(isinstance(pin, str) and DIGEST.fullmatch(pin), "missing_pin")
        prefix = self._prefix()
        root = self._root(prefix)
        uid = self._target["uid"]
        _directory(prefix, root, uid)
        active = _decode(_checked_file(prefix, root + "/active.json", uid, 4096))
        require(active.keys() == {"version", "pin", "mode", "external_xtb", "confirmation"}
                and active["pin"] == pin and active["mode"] in MODES
                and type(active["external_xtb"]) is bool
                and DIGEST.fullmatch(active["confirmation"])
                and active["version"] == "version-" + active["confirmation"], "invalid_active")
        folder = root + "/" + active["version"]
        _directory(prefix, root + "/journal", uid)
        record = root + "/journal/" + active["version"] + ".json"
        require(_decode(_checked_file(prefix, record, uid, 4096)) == active, "invalid_journal")
        _directory(prefix, folder, uid)
        return prefix, root, active

    def active_python(self, pin):
        _, root, active = self._activation(pin)
        return root + "/" + active["version"] + "/" + PYTHON

    def _command(self, pin, script):
        prefix, root, active = self._activation(pin)
        uid = self._target["uid"]
        folder = root + "/" + active["version"]
        _verify_files(prefix, folder, uid, pin, script, components(active["mode"], active["external_xtb"]))
        require(_decode(_checked_file(prefix, root + "/active.json", uid, 4096)) == active,
                "activation_changed")
        return [*prefix, folder + "/" + PYTHON, "-I", "-B", "-X", "utf8", folder + "/" + script]

    def invoke(self, action, payload, *, pin):
        require(action in ACTIONS and type(payload) is dict and payload.get("pin") == pin
                and payload.get("mode") in MODES and type(payload.get("external_xtb")) is bool,
                "invalid_request")
        data = _encode(dict(action=action, payload=payload))
        return _rpc(self._command(pin, "app/local_target.py"), data)

    def open_refine(self, *, pin):
        command = self._command(pin, "app/local_refine.py")
        exe = native.launcher()
        return subprocess.Popen([exe, *command, "--receive"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                **native.process_options(exe))

    def bootstrap(self, archive, *, sha256, pin, mode, action="preview",
                  external_xtb=False, confirmation=None):
        """Only after approval to stage an independently pinned local bundle. Never fetch a URL."""
        require(action in ("preview", "inspect", "apply") and mode in MODES
                and type(external_xtb) is bool and DIGEST.fullmatch(sha256)
                and DIGEST.fullmatch(pin), "invalid_request")
        request = dict(action=action, pin=pin, mode=mode, external_xtb=external_xtb)
        if action == "apply":
            require(isinstance(confirmation, str) and DIGEST.fullmatch(confirmation), "confirmation")
            request["confirmation"] = confirmation
        path = Path(archive)
        require(path.is_absolute() and ".." not in path.parts and not path.drive.startswith("\\"),
                "unsafe_path")
        for parent in reversed(path.parents):
            checked(parent, folder=True)
        meta = checked(path)
        require(0 < meta.st_size <= 1 << 30, "archive_size")
        with path.open("rb") as source:
            require(os.path.samestat(meta, os.fstat(source.fileno())), "unsafe_path")
            expanded = _bundle(source, sha256, pin)
            prefix = self._prefix()
            home = self._target["home"]
            required = expanded + meta.st_size
            free = _volume(_disk_directory(self._target["distro"]))[1]
            require(free >= required, "windows_space")
            blocks, block = _run(prefix, "/usr/bin/stat", "-f", "-c", "%a %S", home).split()
            require(int(blocks)*int(block) >= required, "linux_space")
            request["root"] = self._root(prefix, create=True)
            stage = _run(prefix, "/usr/bin/mktemp", "-d", home + "/.confonmr-XXXXXXXXXXXX")
            folder = stage.decode().rstrip("\n")
            require(re.fullmatch(re.escape(home) + r"/\.confonmr-[0-9A-Za-z]{12}", folder),
                    "unsafe_path")
            _directory(prefix, folder, self._target["uid"])
            try:
                bundle = folder + "/bundle"
                _run(prefix, "/usr/bin/mkdir", "-m", "700", bundle)
                packed = folder + "/input.tar.gz"
                exe = native.launcher()
                result = subprocess.run([exe, *prefix, "/usr/bin/dd", "of=" + packed,
                                         "conv=excl", "bs=1M", "status=none"], stdin=source,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        timeout=1200, **native.process_options(exe))
                require(result.returncode == 0, "transfer_failed")
                _run(prefix, "/usr/bin/sha256sum", "--check", "--status", "--strict", "-",
                     data=f"{sha256}  {packed}\n".encode(), timeout=300)
                _run(prefix, "/usr/bin/tar", "--no-same-owner", "--no-same-permissions",
                     "--keep-old-files", "-xzf", packed, "-C", bundle, timeout=1200)
                _run(prefix, "/usr/bin/find", bundle, "-xdev", "-type", "d", "-exec",
                     "/usr/bin/chmod", "700", "{}", "+")
                _verify_files(prefix, bundle, self._target["uid"], pin, INSTALLER)
                return _rpc([*prefix, bundle + "/" + PYTHON, "-ISB", bundle + "/" + INSTALLER],
                            _encode(request))
            finally:
                _directory(prefix, folder, self._target["uid"])
                _run(prefix, "/usr/bin/find", folder, "-xdev", "-depth", "-delete", timeout=300)
