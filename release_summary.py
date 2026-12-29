"""B24: project a trusted selection of small diagnostics into a new local copy.

Never render arbitrary log text or unpack untrusted attachments. Only public/
can be considered for review. This module has no send or upload operation.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


ENVIRONMENTS = {"simulation", "windows", "ubuntu", "wsl", "offline"}
STAGES = {"install", "probe", "query", "transfer", "schedule", "report", "support"}
ERRORS = {"none", "invalid_input", "timeout", "connection", "unsupported", "denied",
          "insufficient_space", "integrity", "unknown"}
COUNTERS = {"calls", "accepted", "cancelled", "processes", "bytes", "connections",
            "qsub", "orca", "files", "attempts", "rejected"}
MAX_RECORD = 65536
MAX_ROWS = 64


def _require(test):
    if not test:
        raise ValueError("Invalid diagnostic or output boundary")


def encode(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("ascii")


def _unique(pairs):
    result = dict(pairs)
    _require(len(pairs) == len(result))
    return result


def _decode(raw):
    try:
        return json.loads(raw.decode("utf8"), object_pairs_hook=_unique,
                          parse_constant=lambda _: _require(False))
    except (RecursionError, UnicodeError, ValueError) as exc:
        raise ValueError("Invalid diagnostic JSON") from exc


def project(data, *, approved=()):
    """An approval is a digest supplied by a trusted caller, never by the input."""
    _require(type(data) is dict)
    _require(type(approved) in (tuple, list, set, frozenset))
    _require(all(type(h) is str and re.fullmatch("[a-f0-9]{64}", h) for h in approved))
    for key, allowed in (("environment", ENVIRONMENTS), ("stage", STAGES),
                         ("error_class", ERRORS)):
        _require(type(data.get(key)) is str and data[key] in allowed)
    version = data.get("version")
    _require(type(version) is str and re.fullmatch(r"5\.\d{1,3}\.\d{1,3}(?:-rc\d{1,3})?",
                                                    version, flags=re.ASCII))
    rc = data.get("exit_code")
    _require(type(rc) is int and 0 <= rc <= 255 and (rc == 0) == (data["error_class"] == "none"))
    counts = data.get("counts")
    _require(type(counts) is dict and counts.keys() <= COUNTERS)
    _require(all(type(n) is int and 0 <= n <= 2**53 - 1 for n in counts.values()))
    value = {key: data[key] for key in ("version", "environment", "stage", "exit_code", "error_class")}
    value["counts"] = counts.copy()
    digest = data.get("evidence_sha256")
    if type(digest) is str and digest in approved:
        value["evidence_sha256"] = digest
    return value


def _check(path, directory=False):
    meta = path.lstat()
    _require(not getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    if directory:
        _require(stat.S_ISDIR(meta.st_mode))
    else:
        _require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1)


def _inventory(root):
    _check(root, True)
    inputs = {}
    for p in sorted(root.iterdir()):
        _check(p)
        with p.open("rb") as f:
            inputs[p.name] = hashlib.file_digest(f, "sha256").hexdigest()
    return inputs


def _read(path, limit):
    _check(path)
    with path.open("rb") as f:
        raw = f.read(limit + 1)
    _require(len(raw) <= limit)
    return raw


def _check_streams(path):
    """Reject named NTFS streams, including on the directory itself."""
    if os.name != "nt":
        return
    import ctypes as c
    from ctypes import wintypes as w

    class Stream(c.Structure):
        _fields_ = [("size", c.c_int64), ("name", w.WCHAR * (w.MAX_PATH + 36))]

    api = c.WinDLL("kernel32", use_last_error=True)
    first, more, close = api.FindFirstStreamW, api.FindNextStreamW, api.FindClose
    first.argtypes = (w.LPCWSTR, c.c_int, c.POINTER(Stream), w.DWORD)
    first.restype = w.HANDLE
    more.argtypes = (w.HANDLE, c.POINTER(Stream))
    more.restype = close.restype = w.BOOL
    close.argtypes = (w.HANDLE,)
    data = Stream()
    handle = first(str(path), 0, c.byref(data), 0)
    if handle != w.HANDLE(-1).value:
        try:
            _require(data.name == "::$DATA")
            _require(not more(handle, c.byref(data)))
            error = c.get_last_error()
        finally:
            close(handle)
    else:
        error = c.get_last_error()
    _require(error == 38)  # ERROR_HANDLE_EOF. Unsupported enumeration is unsafe.


def verify(public, *, approved=()):
    """Reject even correctly rehashed content if extra fields or bytes were added."""
    public = Path(public)
    _check(public, True)
    _require({p.name for p in public.iterdir()} == {"summary.json", "manifest.json"})
    for path in (public, public / "summary.json", public / "manifest.json"):
        _check(path, directory=path == public)
        _check_streams(path)
    raw = _read(public / "summary.json", MAX_RECORD * MAX_ROWS)
    expected = {"summary.json": hashlib.sha256(raw).hexdigest()}
    _require(_read(public / "manifest.json", 256) == encode(expected))
    records = _decode(raw)
    _require(type(records) is list and 1 <= len(records) <= MAX_ROWS)
    _require(encode([project(r, approved=approved) for r in records]) == raw)
    return records


def export(source, destination, names, *, approved=()):
    """Read a flat, owner-controlled staging directory. Do not modify originals."""
    source, destination = Path(source).absolute(), Path(destination).absolute()
    _check(source, True)
    _check(destination.parent, True)
    _require(not destination.exists() and not destination.is_symlink()
             and not destination.resolve().is_relative_to(source.resolve()))
    _require(type(names) in (tuple, list) and 1 <= len(names) <= MAX_ROWS)
    _require(all(type(n) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}\.json", n)
                 for n in names))
    _require(len(set(names)) == len(names))
    before = _inventory(source)
    _require(set(names) <= before.keys())
    rows = []
    for name in names:
        raw = _read(source / name, MAX_RECORD)
        _require(hashlib.sha256(raw).hexdigest() == before[name])
        rows.append(project(_decode(raw), approved=approved))
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        staging = Path(tmp) / "review"
        public = staging / "public"
        public.mkdir(parents=True)
        content = encode(rows)
        (public / "summary.json").write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        (public / "manifest.json").write_bytes(encode({"summary.json": digest}))
        (staging / "internal.json").write_bytes(encode(
            dict(inputs=before, rows=names, summary_sha256=digest)))
        verify(public, approved=approved)
        _require(before == _inventory(source) and not destination.exists())
        staging.rename(destination)
    return destination / "public"
