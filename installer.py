"""B04. Standalone, non-elevated installation of the trusted local application.

Run with python -IB installer.py TARGET [--apply]. The installed application
does not include this bootstrapper. Network releases remain disabled.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
import tempfile


# Generated from the reviewed desktop allowlist, independently of the payload.
DESKTOP_PIN = "7a4b47458391f4c8a414839bea13436921b03df5f39e46552b7cf143b0880c23"
OWNED = "Auto-ConfoNMR/private-install/v1"


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _check(path, *, directory=False):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) if directory else
                    stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise ValueError("Unsafe installation member: " + path.name)
    return info


def _read(path, limit):
    info = _check(path)
    if info.st_size > limit:
        raise ValueError("Input exceeds approved size")
    with path.open("rb") as f:
        if not os.path.samestat(os.fstat(f.fileno()), info):
            raise ValueError("Input changed while opening")
        return f.read(limit + 1)


def _directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    _check(path, directory=True)


def _flush(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _atomic(path, data):
    if os.path.lexists(path):
        _check(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pending-", delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    _flush(path.parent)


def _publish_new(stage, target):
    """Never adopt an existing directory, even an empty one created mid-copy."""
    if os.name == "nt":
        stage.rename(target)
    elif sys.platform == "linux":
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if not hasattr(libc, "renameat2"):
            raise OSError("Exclusive directory rename unavailable")
        if libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(target), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(target))
    else:
        raise OSError("Unsupported installation host")
    _flush(target.parent)


@contextmanager
def _lock(root):
    """One kernel lock per target, across versions. Death releases the lock."""
    path = root / "target.lock"
    if os.path.lexists(path):
        _check(path)
    with path.open("a+b") as f:
        if not os.path.samestat(_check(path), os.fstat(f.fileno())):
            raise ValueError("Lock replaced")
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another installation owns this target") from exc
        yield


def _identity(root):
    if not root.is_absolute() or ".." in root.parts or not root.name or root.name.endswith((" ", ".")):
        raise ValueError("Choose an absolute private installation directory")
    if (root.drive.startswith("\\\\") or ":" in root.name or PureWindowsPath(root.name).is_reserved()
            or any(ord(c) < 32 for c in str(root))):
        raise ValueError("Unsupported target")
    for parent in reversed(root.parents):
        _check(parent, directory=True)
    parent = root.parent.stat()
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes as w
        name, size = ctypes.create_unicode_buffer(257), w.DWORD(257)
        if not ctypes.windll.advapi32.GetUserNameW(name, ctypes.byref(size)):
            raise OSError("Cannot identify user")
        user = name.value
    else:
        user = str(os.getuid())
    return dict(owner=OWNED, user=user, target=str(root), volume=parent.st_dev, parent=parent.st_ino)


def _inventory():
    here = Path(__file__).resolve().parent
    docs = here / "distribution"
    names = json.loads(_read(docs / "manifests/desktop.json", 256000))["files"]
    index = json.loads(_read(docs / "file-index.json", 1024000))
    files = {name: index[name] for name in names}
    if len(files) != len(names) or not files or _digest(_encode(files)) != DESKTOP_PIN:
        raise ValueError("Desktop inventory differs from the trusted installer")
    return here, files


def _matches(path, spec):
    if not os.path.lexists(path):
        return False
    if _check(path).st_size != spec["bytes"]:
        return False
    return _digest(_read(path, spec["bytes"])) == spec["sha256"]


def _verify_tree(folder, files):
    found = set()
    def inspect(directory):
        _check(directory, directory=True)
        for member in directory.iterdir():
            name = member.relative_to(folder).as_posix()
            if name in files:
                if not _matches(member, files[name]):
                    raise ValueError("Installed file changed: " + name)
                found.add(name)
            elif any(key.startswith(name + "/") for key in files):
                inspect(member)
            else:
                raise ValueError("Unexpected installation member: " + name)
    inspect(folder)
    if found != files.keys():
        raise ValueError("Incomplete installation")


class Installer:
    def __init__(self, root):
        self.root = Path(root)
        self.source, self.files = _inventory()
        self.key = _digest(_encode(self.files))
        self.active = self.root / "active.json"
        self.final = self.root / ("version-" + self.key)
        self.cache = self.root / ("cache-" + self.key)
        self.owner = self.root / "owner.json"

    def _state(self):
        identity = _identity(self.root)
        if not os.path.lexists(self.root):
            return identity, None, None
        info = _check(self.root, directory=True)
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("Target is not private")
        if _read(self.owner, 8192) != _encode(dict(identity, directory=info.st_ino)):
            raise ValueError("Installation identity changed")
        if not os.path.lexists(self.active):
            return identity, None, None
        raw = _read(self.active, 8192)
        pointer = json.loads(raw)
        key = pointer["manifest"]
        activation = pointer["confirmation"]
        if (not re.fullmatch("[a-f0-9]{64}", key)
                or not re.fullmatch("[a-f0-9]{64}", activation)
                or raw != _encode(dict(manifest=key, owner=identity, confirmation=activation))):
            raise ValueError("Unrecognized active version")
        _check(self.root / ("version-" + key), directory=True)
        if key == self.key:
            _verify_tree(self.final, self.files)
        return identity, key, activation

    def preview(self):
        identity, current, activation = self._state()
        total = sum(v["bytes"] for v in self.files.values())
        action = "reuse" if current == self.key else "update" if current else "install"
        body = dict(schema=1, scope=identity, action=action, previous=current, manifest=self.key,
                    previous_confirmation=activation, files=len(self.files),
                    source="pinned local desktop", download_bytes=0,
                    expanded_bytes=total, peak_extra_bytes=0 if action == "reuse" else 2 * total + 1048576,
                    admin_actions=[], reboot=False, terms=["LICENSE", "LICENSE_NOTICE.md"],
                    steps=[] if action == "reuse" else ["stage", "verify", "activate"],
                    rollback="preserve previous version; private cache only",
                    compute_authority=False, production_release=False)
        return dict(body, confirmation=_digest(_encode(body)))

    def _record(self, plan, step):
        log = self.root / "journal"
        _directory(log)
        event = dict(plan=plan, step=step, utc=datetime.now(timezone.utc).isoformat(),
                     artifact=self.final.name, success="manifest matches active version and verified tree")
        _atomic(log / (plan["confirmation"] + "-" + step + ".json"), _encode(event))

    def _transfer(self, name, size):
        # No URLs, system commands or user-provided environment are consumed.
        path = self.source / name
        for parent in path.relative_to(self.source).parents:
            _check(self.source / parent, directory=True)
        return _read(path, size)

    def _stage(self):
        _directory(self.cache)
        for name, spec in self.files.items():
            cached = self.cache / spec["sha256"]
            if not _matches(cached, spec):
                data = self._transfer(name, spec["bytes"])
                if len(data) != spec["bytes"] or _digest(data) != spec["sha256"]:
                    raise ValueError("Source integrity failure: " + name)
                _atomic(cached, data)

    def _assemble(self):
        if not os.path.lexists(self.final):
            folder = Path(tempfile.mkdtemp(dir=self.root, prefix=".stage-"))
            for name, spec in self.files.items():
                data = _read(self.cache / spec["sha256"], spec["bytes"])
                if len(data) != spec["bytes"] or _digest(data) != spec["sha256"]:
                    raise ValueError("Cache integrity failure")
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
            _verify_tree(folder, self.files)
            _publish_new(folder, self.final)
        _verify_tree(self.final, self.files)

    def apply(self, confirmation):
        plan = self.preview()
        if confirmation != plan["confirmation"]:
            raise ValueError("Review the current installation plan")
        if not os.path.lexists(self.root):
            # Do not expose an unowned target during the first install. A
            # crash can leave a private sibling, never a half-owned root.
            stage = Path(tempfile.mkdtemp(dir=self.root.parent, prefix=".install-"))
            info = _check(stage, directory=True)
            _atomic(stage / "owner.json", _encode(dict(plan["scope"], directory=info.st_ino)))
            _publish_new(stage, self.root)
        with _lock(self.root):
            if self.preview() != plan:
                raise ValueError("Target changed; review the new plan")
            if plan["action"] == "reuse":
                self._finish(plan)
                return self.final
            self._record(plan, "confirmed")
            if shutil.disk_usage(self.root).free < plan["peak_extra_bytes"]:
                raise OSError("Insufficient space on the target volume")
            if not os.path.lexists(self.final):
                self._stage()
                self._record(plan, "staged")
            self._assemble()
            self._record(plan, "verified")
            if self.preview() != plan:
                raise ValueError("Target changed before activation")
            _verify_tree(self.final, self.files)
            _atomic(self.active, _encode(dict(manifest=self.key, owner=plan["scope"],
                                              confirmation=plan["confirmation"])))
            self._finish(plan)
            return self.final

    def _finish(self, plan):
        identity, current, activation = self._state()
        if current != self.key or identity != plan["scope"]:
            raise ValueError("Unconfirmed activation")
        journal = self.root / "journal"
        _check(journal, directory=True)
        evidence = json.loads(_read(journal / (activation + "-verified.json"), 32768))
        original = evidence["plan"]
        body = {k: v for k, v in original.items() if k != "confirmation"}
        if (evidence["step"] != "verified" or original["scope"] != plan["scope"]
                or original["manifest"] != self.key or original["confirmation"] != activation
                or activation != _digest(_encode(body))
                or evidence["artifact"] != self.final.name):
            raise ValueError("Original installation receipt does not match")
        receipt = journal / (activation + "-active.json")
        if os.path.lexists(receipt):
            prior = json.loads(_read(receipt, 32768))
            if prior["step"] == "active" and prior["plan"] == original:
                return
            raise ValueError("Activation receipt changed")
        self._record(original, "active")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("target", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    installer = Installer(args.target)
    plan = installer.preview()
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    if args.apply:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("Local interactive confirmation required")
        print("Review LICENSE and LICENSE_NOTICE.md. No elevation, network, system changes or jobs.")
        if input("Accept terms and type INSTALL to proceed: ") != "INSTALL":
            parser.error("Cancelled")
        print(installer.apply(plan["confirmation"]))


if __name__ == "__main__":
    main()
