"""Local Windows API. No HTTP surface, shell, queue or default distribution."""
from copy import deepcopy
import ctypes
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

import portable_archive
from wsl_protocol import (ChannelError, ERRORS, VERSION, Target, check_result, decode, encode, packet,
                          request, require)
from wsl_storage import windows_volumes


def _launcher():
    require(os.name == "nt", "wsl_unavailable")
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    require(0 < n < len(buf), "wsl_unavailable")
    return str(Path(buf.value) / "wsl.exe")


def _run(args, *, data=b"", timeout=15):
    exe = _launcher()
    system = Path(exe).parent
    env = {"SystemRoot": str(system.parent), "PATH": str(system)}
    try:
        return subprocess.run([exe, *args], input=data, cwd=system, env=env, timeout=timeout,
                              shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired as exc:
        raise ChannelError("timeout") from exc
    except OSError as exc:
        raise ChannelError("wsl_unavailable") from exc


def _names(*extra):
    result = _run(["--list", "--quiet", *extra])
    require(not result.returncode, "wsl_unavailable")
    raw = result.stdout
    try:
        text = raw.decode("utf-16-le" if b"\0" in raw else "utf-8")
    except UnicodeError as exc:
        raise ChannelError("wsl_unavailable") from exc
    return text.lstrip("\ufeff").splitlines()


def _mount(prefix, folder):
    # Diagnostic only. Translate a drive root, never pass a user filename to wsl.exe.
    if not re.fullmatch("[a-zA-Z]:", folder.drive):
        return "unavailable"
    try:
        result = _run([*prefix, "/usr/bin/wslpath", "-a", "-u", folder.drive + "\\"])
        root = result.stdout.decode().strip()
        if (not result.returncode and root.startswith("/") and root.isprintable()
                and not _run([*prefix, "/usr/bin/test", "-d", root]).returncode):
            return "visible"
    except (ChannelError, UnicodeError):
        pass
    return "unavailable"


def _reply(message, process, work_root):
    require(not process.returncode, "entry_failed")
    try:
        reply = decode(process.stdout)
    except ChannelError as exc:
        raise ChannelError("invalid_response") from exc
    require(isinstance(reply, dict) and "version" in reply, "invalid_response")
    require(type(reply["version"]) is int and reply["version"] == VERSION, "incompatible")
    require(reply.get("id") == message["id"] and reply.get("action") == message["action"],
            "invalid_response")
    common = {"version", "id", "action"}
    if reply.keys() == common | {"error"} and isinstance(reply["error"], str) and reply["error"] in ERRORS:
        raise ChannelError(reply["error"])
    result = reply.get("result")
    require(reply.keys() == common | {"result"} and isinstance(result, dict), "invalid_response")
    check_result(message, result, work_root)
    return result


def _exchange(prefix, target, message, work_root=None):
    data = encode(message)
    try:
        process = _run([*prefix, target.python, "-I", "-B", "-X", "utf8", target.entry],
                       data=data, timeout=180)
        return _reply(message, process, work_root)
    except ChannelError as exc:
        if (message["action"] in ("admit", "cancel", "reconcile", "publish", "studio_admit",
                                  "studio_cancel", "studio_retry", "studio_reconcile")
                and exc.code not in ERRORS - {"wrong_target", "incompatible"}):
            raise ChannelError("operation_unknown") from exc
        # Even a truncated success may follow a committed P05 rename.
        if message["action"] == "create" and exc.code not in ERRORS - {"incompatible", "wrong_target"}:
            raise ChannelError("creation_unknown") from exc
        raise


def _snapshot(manifest, *, ensemble=None):
    path = Path(manifest)
    require(path.is_absolute() and path.name == portable_archive.MANIFEST
            and ".." not in path.parts, "invalid_input")
    try:
        for folder in path.parents:
            portable_archive._regular(folder, directory=True)
        return packet(portable_archive.read_directory(path, strict_transfer=True), ensemble=ensemble)
    except (ValueError, OSError) as exc:
        raise ChannelError("invalid_input") from exc


class Channel:
    def __init__(self, target, output, storage, *, start=False):
        require(isinstance(target, Target) and type(start) is bool and isinstance(storage, dict))
        self.target = target
        self.output = Path(output)
        self.storage = dict(storage)
        self.start = start

    def _connect(self, storage=None):
        if getattr(self, "check_registration", None):
            try:
                self.check_registration()
            except (OSError, ValueError, RuntimeError) as exc:
                raise ChannelError("unavailable") from exc
        t = self.target
        require(t.distro in _names(), "distribution_missing")
        if not self.start:
            require(t.distro in _names("--running"), "distribution_stopped")
        windows = windows_volumes(t.distro, self.output, storage) if storage is not None else None
        prefix = ["--distribution", t.distro, "--user", t.user, "--cd", "/", "--exec"]
        for flag, expected in (("-u", str(t.uid)), ("-un", t.user)):
            result = _run([*prefix, "/usr/bin/id", flag])
            require(not result.returncode and result.stdout.strip() == expected.encode(), "wrong_user")
        for flag, path, code in (("-f", t.python, "python_missing"), ("-x", t.python, "python_missing"),
                                 ("-f", t.entry, "entry_missing")):
            require(not _run([*prefix, "/usr/bin/test", flag, path]).returncode, code)
        hello = _exchange(prefix, t, request(t, "hello", {}, uuid4().hex))
        return prefix, hello["work_root"], windows

    def _control(self, action, body):
        from site_probes import fingerprint
        t = self.target
        message = request(t, action, dict(deepcopy(body), root_id="0"*64), uuid4().hex)
        if action in ("studio_admit", "studio_retry"):
            # Include the Windows output and actual VM backing volumes in the
            # preflight. Reads and cancellations must still work on a full disk.
            costs = dict(self.storage)
            count = len(body["candidates"]) if action == "studio_admit" else 1
            for role, estimate in (("work", "output_bytes"), ("scratch", "scratch_bytes")):
                costs[role] = max(costs[role], count * body[estimate])
            windows_volumes(t.distro, self.output, costs)
        prefix, root, _ = self._connect()
        message["body"]["root_id"] = fingerprint(root)
        return _exchange(prefix, t, message, root)["payload"]

    def _call(self, action, manifest=None, *, ensemble=None, **options):
        t = self.target
        body = deepcopy(dict(storage=self.storage, **options))
        if manifest is not None:
            body["data"] = _snapshot(manifest, ensemble=deepcopy(ensemble))
        message = request(t, action, body, uuid4().hex)
        prefix, root, windows = self._connect(body["storage"])
        mount = _mount(prefix, Path(manifest).parent) if manifest is not None else None
        result = _exchange(prefix, t, message, root)
        result["windows"] = windows
        if manifest is not None:
            result.update(transfer="stdin", mount=mount)
        return result

    def probe(self):
        return self._call("probe")

    def discover(self, task):
        """A purpose-limited tool check, separate from P10's storage-only probe."""
        return self._call("discover", task=task)

    def preview(self, manifest, *, limits, request, ensemble=None):
        return self._call("preview", manifest, limits=limits, request=request, ensemble=ensemble)

    def create(self, manifest, *, project, plan_id, limits, request, accept_changes=False,
               accept_concurrency=False, ensemble=None):
        return self._call("create", manifest, project=project, plan_id=plan_id, limits=limits,
                          request=request, accept_changes=accept_changes,
                          accept_concurrency=accept_concurrency, ensemble=ensemble)
