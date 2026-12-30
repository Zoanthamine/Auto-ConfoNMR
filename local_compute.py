"""Trusted offline preparation of private Linux runtimes. No scheduling authority.

The desktop supplies a separately pinned archive or a verified installation.
This module intentionally imports only the standard library on the installer path.
"""
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

PYTHON = "runtime/bin/python3.12"
ENTRY = "app/wsl_entry.py"
OWNER = "Auto-ConfoNMR/compute/v1"
SHA = r"[0-9a-f]{64}"
RESERVE = 16 * 1024**2
MODES = ("model", "xyz-quick", "sdf-quick", "xyz-refine", "sdf-refine",
         "xyz-core-refine", "sdf-core-refine")
REFINE = "shermo openmpi openpyxl et-xmlfile scipy".split()
ECD = """matplotlib packaging contourpy cycler
fonttools kiwisolver pyparsing python-dateutil tzdata""".split()
TOOLS = dict(isostat="tools/isostat", crest="tools/crest", obabel="tools/obabel",
             shermo="tools/bin/Shermo", xtb="tools/bin/xtb")


def components(mode, external_xtb=False):
    if mode not in MODES or type(external_xtb) is not bool or (external_xtb and not mode.startswith("sdf-")):
        raise ValueError("Unsupported compute selection")
    if mode == "model":
        return []
    # The frozen workflow always includes resources/isostat.
    selected = ["application", "python", "numpy", "pillow", "rdkit", "isostat"]
    if mode.startswith("sdf-"):
        selected.extend(("crest", "obabel", "openbabel-wheel"))
    if external_xtb:
        selected.append("xtb")
    if mode.endswith("-refine"):
        selected.extend(REFINE)  # ORCA/MPI are checked under separate authorization.
        # Older receipts name the complete profile. Do not reinterpret them
        # as smaller installations or change the set checked on rollback.
        if mode in ("xyz-refine", "sdf-refine"):
            selected.extend(ECD)
    return sorted(selected)


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _stream_sha(stream):
    checksum = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        checksum.update(chunk)
    return checksum.hexdigest()


def _require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _path(name):
    posix = PurePosixPath(name)
    _require(name and name.isprintable() and "\\" not in name and ":" not in name
             and not posix.is_absolute() and ".." not in posix.parts and str(posix) == name
             and (name == "compute.json" or name.startswith(("runtime/", "tools/", "app/"))),
             "Unsafe compute member")


def extract_archive(archive, dest, sha256):
    """Only expand an independently approved local tar.gz, never a project archive."""
    dest = Path(dest)
    _require(dest.is_absolute() and dest.parent.resolve(strict=True) == dest.parent
             and dest.name not in ("", ".."), "Use a canonical destination")
    size = count = 0
    with Path(archive).open("rb") as src:
        info = os.fstat(src.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_size <= 1024**3
                 and _stream_sha(src) == sha256, "Unapproved compute archive")
        src.seek(0)
        dest.mkdir(mode=0o700)
        with tarfile.open(fileobj=src, mode="r|gz") as tar:
            for item in tar:
                _path(item.name)
                count += 1
                size += item.size
                _require(count <= 20000 and item.isreg() and not item.issparse() and not item.linkname
                         and 0 <= item.size <= 256 * 1024**2 and size <= 2 * 1024**3
                         and item.mode in (0o600, 0o700), "Unsupported compute archive member")
                output = dest / item.name
                for parent in reversed(output.relative_to(dest).parents):
                    path = dest / parent
                    path.mkdir(mode=0o700, exist_ok=True)
                    _require(stat.S_ISDIR(path.lstat().st_mode), "Unsafe archive directory")
                with tar.extractfile(item) as data, output.open("xb") as out:
                    shutil.copyfileobj(data, out)
                    _require(out.tell() == item.size, "Truncated compute archive")
                output.chmod(item.mode)
        src.seek(0)
        _require(_stream_sha(src) == sha256
                 and (dest / "compute.json").is_file(), "Changed compute archive")
    return dest


def _private(path, directory=False):
    info = path.lstat()
    _require(info.st_uid == os.getuid() and not info.st_mode & 0o7077
             and (stat.S_ISDIR(info.st_mode) if directory else
                  stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
             "Expected private user-owned compute " + path.name)
    return info


def _read(path, maximum=8192):
    info = _private(path)
    _require(info.st_size <= maximum, "Oversized compute metadata")
    with path.open("rb") as f:
        _require(os.path.samestat(info, os.fstat(f.fileno())), "Changed compute metadata")
        return f.read(maximum + 1)


def _sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic(path, value):
    if os.path.lexists(path):
        _private(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix=".write-") as f:
        f.write(_encode(value))
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    _sync(path.parent)


def _publish(stage, path):
    # No takeover of a target created by another window, even an empty one.
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2") or libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(path), 1):
        raise OSError("Cannot exclusively publish compute directory")
    _sync(path.parent)


@contextmanager
def _lock(root):
    import fcntl
    path = root / "target.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as file:
        _require(os.path.samestat(_private(path), os.fstat(fd)), "Changed compute lock")
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _identity(root):
    _require(sys.platform == "linux" and platform.machine() == "x86_64"
             and platform.freedesktop_os_release().get("ID") == "ubuntu", "Ubuntu x86-64 required")
    _require(0 < os.getuid() == os.geteuid(), "Compute requires an ordinary Linux user")
    _require(root.is_absolute() and root.name and root.resolve() == root
             and str(root).isprintable() and ":" not in str(root), "Use a canonical private compute location")
    for parent in root.parents:
        info = parent.lstat()
        _require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, os.getuid())
                 and (not info.st_mode & 0o022 or info.st_uid == 0 and info.st_mode & stat.S_ISVTX),
                 "Untrusted compute parent")
    info = _private(root.parent, True)
    fd = os.open(root.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mount = next((row.split()[1] for row in Path(f"/proc/self/fdinfo/{fd}").read_bytes().splitlines()
                      if row.startswith(b"mnt_id:")), None)
        fs = next((row.split(b" - ", 1)[1].split()[0] for row in Path("/proc/self/mountinfo").read_bytes()
                   .splitlines() if row.split()[0] == mount), None)
        _require(fs in {b"ext4", b"ext3", b"xfs", b"btrfs", b"zfs", b"overlay"}
                 and not os.fstatvfs(fd).f_flag & (os.ST_NOEXEC | os.ST_RDONLY),
                 "Compute needs local executable storage and procfs")
    finally:
        os.close(fd)
    return dict(owner=OWNER, uid=os.getuid(), path=str(root), device=info.st_dev,
                parent=info.st_ino, filesystem=fs.decode())


def _member(path, spec, dest=None):
    info = _private(path)
    _require(info.st_size == spec["bytes"] and stat.S_IMODE(info.st_mode) ==
             (0o700 if spec["executable"] else 0o600), "Changed size or permissions: " + path.name)
    with path.open("rb") as src:
        _require(os.path.samestat(info, os.fstat(src.fileno())), "Changed compute input")
        if dest:
            with dest.open("xb") as out:
                shutil.copyfileobj(src, out)
                os.fchmod(out.fileno(), stat.S_IMODE(info.st_mode))
                out.flush()
                os.fsync(out.fileno())
            src.seek(0)
        _require(_stream_sha(src) == spec["sha256"],
                 "Changed compute member: " + path.name)


def _profile(base, pin, selected):
    _require(base.resolve(strict=True) == base, "Non-canonical compute source")
    _private(base, True)
    raw = _read(base / "compute.json", 8 * 1024**2)
    _require(_sha(raw) == pin, "Compute index differs from reviewed package")
    profile = json.loads(raw)
    _require(profile["schema"] == 1 and profile["platform"] == "linux-x86_64"
             and profile["production_release"] is False, "Unsupported compute index")
    files = {}
    for name, spec in profile["files"].items():
        _path(name)
        if spec["component"] in selected:
            files[name] = spec
    required = set(selected)
    if "openmpi" not in profile["versions"]:
        required.discard("openmpi")  # May instead reuse the approved existing installation.
    _require({spec["component"] for spec in files.values()} == required
             and {PYTHON, ENTRY, "app/local_compute_checks.py", "app/VERSION"} <= files.keys(),
             "Incomplete compute selection")
    return profile, files


def _verify(base, files):
    found = set()
    parents = {str(p) for name in files for p in Path(name).parents}
    def walk(folder):
        _private(folder, True)
        for p in folder.iterdir():
            name = str(p.relative_to(base))
            if name in files:
                _member(p, files[name])
                found.add(name)
            elif name in parents:
                walk(p)
            elif name != "compute.json":
                raise ValueError("Unexpected compute member: " + name)
    walk(base)
    _require(found == files.keys(), "Missing compute member")


def _probe(base, profile, selected):
    env = dict(PATH="/usr/bin:/bin", HOME="/nonexistent", LC_ALL="C.UTF-8", LANG="C.UTF-8",
               OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", MPLBACKEND="Agg")
    try:
        proc = subprocess.run([base / PYTHON, "-IB", base / "app/local_compute_checks.py"],
                              input=_encode(selected), capture_output=True, timeout=60, cwd="/", env=env)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Timed out checking private compute runtime") from exc
    _require(not proc.returncode, "Compute probe failed: " + proc.stderr.decode("utf8", "replace")[-320:])
    report = json.loads(proc.stdout)
    _require(report["version"] == profile["version"] and report["python"] == str(base / PYTHON)
             and report["uid"] == os.getuid() and report["versions"] ==
             {name: profile["versions"][name] for name in selected if name not in ("application", "isostat", "shermo", "openmpi")},
             "Compute version, interpreter or owner changed")
    return report


def _pointer(path):
    raw = _read(path)
    data = json.loads(raw)
    _require(isinstance(data, dict) and set(data) == {"version", "mode", "external_xtb", "pin", "confirmation"}
             and re.fullmatch(SHA, str(data["pin"])) and re.fullmatch(SHA, str(data["confirmation"]))
             and data["version"] == "version-" + data["confirmation"]
             and components(data["mode"], data["external_xtb"]), "Invalid compute activation")
    # All pointers and journal entries are written by _atomic. A registration
    # must still be a valid receipt after uninstall moves it without rewriting.
    _require(raw == _encode(data), "activation_changed")
    return data


def _idle():
    """Use the ledger for this installation's home. Never guess at a damaged database."""
    from local_provision import pool_state
    pool = pool_state()
    _require(not pool["active"], "active_work")
    return pool


class Compute:
    def __init__(self, root, bundle, pin, *, mode="sdf-quick", external_xtb=False):
        self.root = Path(root)
        self.bundle = Path(bundle) if bundle is not None else None
        self.pin, self.mode, self.external_xtb = pin, mode, external_xtb
        self.selected = components(mode, external_xtb)
        self.active = self.root / "active.json"
        self.journal = self.root / "journal"
        if self.selected:
            _require(re.fullmatch(SHA, str(pin)), "Independent compute pin required")

    def _state(self):
        scope = _identity(self.root)
        if not os.path.lexists(self.root):
            return scope, None
        info = _private(self.root, True)
        _require(info.st_dev == scope["device"] and _read(self.root / "owner.json") ==
                 _encode(dict(scope, directory=info.st_ino)), "Unrecognized compute directory")
        _private(self.journal, True)
        if not os.path.lexists(self.active):
            return scope, None
        active = _pointer(self.active)
        _require(self._record(active["version"]) == active, "Missing or mismatched activation record")
        return scope, active

    def _record(self, version):
        _require(re.fullmatch("version-" + SHA, version), "Invalid compute version")
        row = _pointer(self.journal / (version + ".json"))
        _require(row["version"] == version, "Wrong compute activation record")
        return row

    def _removed(self):
        """Only a byte-for-byte journal copy is a replaceable removal receipt."""
        path = self.root / "removed.json"
        if not os.path.lexists(path):
            return None
        try:
            info = _private(path)
            row = _pointer(path)
            raw = _read(path)
            _require(raw == _encode(row) == _read(self.journal / (row["version"] + ".json"))
                     and os.path.samestat(info, _private(path)), "activation_changed")
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError("activation_changed") from exc
        # Successive removals of the same version have identical contents.
        identity = _sha(_encode([info.st_dev, info.st_ino, info.st_ctime_ns]))
        return dict(record=row, identity=identity)

    def _matches(self, row):
        return (row["pin"], row["mode"], row["external_xtb"]) == (self.pin, self.mode, self.external_xtb)

    def _pending(self, row):
        return self.root / (".previous-" + row["confirmation"] + ".json")

    def _previous(self, scope, active):
        # A crash after activation can leave previous.json one generation behind.
        # Even a valid journal entry must match this version's original plan.
        pending = self._pending(active)
        previous = _pointer(pending if os.path.lexists(pending) else self.root / "previous.json")
        _require(previous != active and self._record(previous["version"]) == previous, "no_previous")
        action = "repair" if self._matches(previous) else "update"
        body, _ = self._plan(scope, previous, action, self.root / active["version"])
        _require(_sha(_encode(body)) == active["confirmation"], "no_previous")
        return previous

    def _finish_previous(self, scope, active):
        # Writers hold the target lock. Keep the old pointer readable by older
        # runtimes until the new active.json is durable.
        pending = self._pending(active)
        if os.path.lexists(pending):
            self._previous(scope, active)
            target = self.root / "previous.json"
            if os.path.lexists(target):
                _private(target)
            os.replace(pending, target)
            _sync(self.root)

    def versions(self):
        _, active = self._state()
        versions = []
        if self.root.exists():
            for p in sorted(self.root.glob("version-*")):
                _private(p, True)
                self._record(p.name)
                versions.append(p.name)
        return dict(active=active["version"] if active else None, versions=versions)

    def _inspect(self, row):
        _require(row and self._matches(row), "Compute version or requested capability differs")
        base = self.root / row["version"]
        profile, files = _profile(base, self.pin, self.selected)
        _verify(base, files)
        checks = _probe(base, profile, self.selected)
        resources = checks.pop("resources")
        result = dict(root=str(base), python=str(base / PYTHON), entry=str(base / ENTRY),
                      software={k: str(base / v) for k, v in TOOLS.items() if k in self.selected},
                      xtb_data=str(base / "tools/share/xtb") if self.external_xtb else None,
                      mode=self.mode, external_xtb=self.external_xtb, pin=self.pin, version=profile["version"],
                      checks=checks, components=sorted({v["component"] for v in files.values()}),
                      compute_authority=False)
        return dict(result, resources=resources, fingerprint=_sha(_encode(result)))

    def inspect(self, *, version=None):
        _, active = self._state()
        result = self._inspect(active if version is None else self._record(version))
        if version is None:
            _require(self._state()[1] == active, "Compute activation changed during inspection")
        return result

    def preview(self):
        if not self.selected:
            return dict(action="skip", components=[], confirmation=None, compute_authority=False,
                        download_bytes=0, expanded_bytes=0, peak_extra_bytes=0, terms=[])
        scope, current = self._state()
        action = "update" if current else "install"
        if current and self._matches(current):
            try:
                self._inspect(current)
                action = "reuse"
            except (ValueError, RuntimeError, OSError):
                action = "repair"
        source = self.root / current["version"] if action == "reuse" else self.bundle
        _require(source is not None, "Missing approved offline compute package")
        body, files = self._plan(scope, current, action, source)
        if action != "reuse":
            # The original plan digest names the immutable copy. A lower cost
            # requires a new confirmation, but never a new version directory.
            original = _sha(_encode(body))
            removed = self._removed()
            if removed:
                body["removed"] = removed
                if not current:
                    body["retained_pool"] = _sha(_encode(_idle()))
                    if self._matches(removed["record"]):
                        original = removed["record"]["confirmation"]
                        body["action"] = "reactivate"
            version = "version-" + original
            if body["action"] == "reactivate" or os.path.lexists(self.root / version):
                _require(os.path.lexists(self.journal / (version + ".json")), "Unknown compute version directory")
                _require(self._matches(self._record(version)), "Different pending compute activation")
                _profile(self.root / version, self.pin, self.selected)
                _verify(self.root / version, files)
                body.update(resume_from=original, peak_extra_bytes=RESERVE)
            elif removed:
                # Removal identity affects consent, never the rollback chain.
                body["create_from"] = original
        return dict(body, confirmation=_sha(_encode(body)))

    def _plan(self, scope, current, action, source):
        """Original installation plan, also used to bind a rollback to its predecessor."""
        profile, files = _profile(source, self.pin, self.selected)
        size = sum(item["bytes"] for item in files.values()) + (source / "compute.json").stat().st_size
        terms = ["app/LICENSE", "app/LICENSE_NOTICE.md", "tools/notices/Molclus_LICENSE.txt"]
        if "shermo" in self.selected:
            terms.append("tools/notices/Shermo_LICENSE.txt")
        if self.external_xtb:
            terms.append("tools/licenses/xtb-6.6.1/COPYING")
        if "crest" in self.selected:
            terms.extend(("CREST 3 local use", "Open Babel local use"))
        present = sorted({v["component"] for v in files.values()})
        if "openmpi" in present:
            terms.append("Open MPI 4.1.8 private local trial")
        body = dict(scope=scope, action=action, previous=current, mode=self.mode,
                    external_xtb=self.external_xtb, pin=self.pin, components=present,
                    versions={name: profile["versions"][name] for name in present},
                    terms=terms, download_bytes=0, expanded_bytes=size,
                    peak_extra_bytes=0 if action == "reuse" else size + 4096 * len(files) + RESERVE,
                    admin_actions=[], reboot=False, production_release=False, compute_authority=False)
        return body, files

    def _copy(self, version):
        profile, files = _profile(self.bundle, self.pin, self.selected)
        stage = Path(tempfile.mkdtemp(dir=self.root, prefix=".prepare-"))
        _atomic(stage / "compute.json", profile)
        _require(_sha(_read(stage / "compute.json", 8 * 1024**2)) == self.pin, "Noncanonical compute index")
        folders = {Path(n).parent for n in files}
        for folder in sorted(folders):
            for part in [*reversed(folder.parents), folder]:
                _private(self.bundle / part, True)
                (stage / part).mkdir(mode=0o700, exist_ok=True)
        for name, spec in files.items():
            _member(self.bundle / name, spec, stage / name)
        _verify(stage, files)
        for folder in reversed(sorted(p for p in stage.rglob("*") if p.is_dir())):
            _sync(folder)
        _sync(stage)
        _publish(stage, self.root / version)

    def apply(self, confirmation, *, confirmed=False, authorize=None):
        if confirmed is not True:
            raise PermissionError("Review the selected components and terms before installing")
        plan = self.preview()
        _require(self.selected and confirmation == plan["confirmation"], "Review the current compute plan")
        if not os.path.lexists(self.root):
            stage = Path(tempfile.mkdtemp(dir=self.root.parent, prefix=".compute-"))
            (stage / "journal").mkdir(mode=0o700)
            _atomic(stage / "owner.json", dict(plan["scope"], directory=stage.stat().st_ino))
            _publish(stage, self.root)
        with _lock(self.root):
            _require(self.preview() == plan, "Compute installation changed during confirmation")
            if plan["action"] == "reuse":
                report = self.inspect()
                if authorize is not None:
                    authorize()
                return report
            # Removing activation preserves the ledger and its outstanding work.
            pool = _idle()
            if "retained_pool" in plan:
                _require(_sha(_encode(pool)) == plan["retained_pool"], "activation_changed")
            _require(shutil.disk_usage(self.root).free >= plan["peak_extra_bytes"],
                     "Insufficient storage for private compute runtime")
            original = plan.get("resume_from", plan.get("create_from", confirmation))
            version = "version-" + original
            row = dict(version=version, pin=self.pin, confirmation=original,
                       mode=self.mode, external_xtb=self.external_xtb)
            log = self.journal / (version + ".json")
            if os.path.lexists(log):
                _require(self._record(version) == row, "Different pending compute activation")
            else:
                _require("resume_from" not in plan and not os.path.lexists(self.root / version),
                         "Unknown compute version directory")
                _atomic(log, row)
            if "resume_from" not in plan:
                self._copy(version)
            report = self._inspect(row)
            _require(self._state() == (plan["scope"], plan["previous"]), "Changed compute target")
            previous = plan["previous"]
            if previous:
                old = Compute(self.root, None, previous["pin"], mode=previous["mode"],
                              external_xtb=previous["external_xtb"])
                old._finish_previous(plan["scope"], previous)
                if os.path.lexists(self.root / "previous.json"):
                    _private(self.root / "previous.json")
                pending = self._pending(row)
                if os.path.lexists(pending):
                    _require(_pointer(pending) == previous, "Different pending predecessor")
                else:
                    _atomic(pending, previous)
            _require(_idle() == pool and self._state() == (plan["scope"], previous)
                     and self._removed() == plan.get("removed"), "activation_changed")
            if authorize is not None:
                authorize()
            _atomic(self.active, row)
            _require(self._state()[1] == row, "Unconfirmed compute activation")
            if previous:
                self._finish_previous(plan["scope"], row)
            return report


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    _require(sys.flags.isolated and sys.flags.dont_write_bytecode and len(sys.argv) == 1,
             "Isolated compute installer required")
    os.umask(0o077)
    request = json.loads(sys.stdin.buffer.read(8193))
    action = request.pop("action")
    _require(action in ("apply", "preview", "inspect") and request.keys() ==
             ({"root", "pin", "mode", "external_xtb"} | ({"confirmation"} if action == "apply" else set())),
             "Invalid compute operation")
    confirmation = request.pop("confirmation", None)
    compute = Compute(bundle=Path(__file__).resolve().parents[1], **request)
    if action == "apply":
        result = compute.apply(confirmation, confirmed=True)
    else:
        result = compute.inspect() if action == "inspect" else compute.preview()
    sys.stdout.buffer.write(_encode(result))


if __name__ == "__main__":
    main()
