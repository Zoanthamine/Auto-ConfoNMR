"""Resume only matching files within one immutable release on a private local volume."""
import base64
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from project_views import atomic_text, publish_directory
import report_store as store
from runtime_files import _checked
from wsl_control import RELEASE, matches
from wsl_delivery import BATCH, MAX_RANGES, digest, pointer, raw_manifest
from wsl_jobs import check_parents, directory, locked, record
from wsl_protocol import ChannelError, require


def _exists(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _valid(path, item):
    check_parents(path)
    if not _exists(path):
        return False
    meta = _checked(path, directory=False)
    require(meta.st_nlink == 1, "mirror_conflict")
    if meta.st_size != item["size"]:
        return False
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require(opened.st_nlink == 1 and os.path.samestat(meta, opened), "mirror_conflict")
        return hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"]


@contextmanager
def _replacement(path, staging, guard):
    # A killed writer can leave a temporary file. Keep it outside the release inventory.
    guard()
    check_parents(path)
    fd, name = tempfile.mkstemp(dir=staging, prefix=".partial-")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        # The network wait above can outlive the directories we inspected earlier.
        check_parents(path)
        if _exists(path):
            require(_checked(path, directory=False).st_nlink == 1, "mirror_conflict")
        guard()
        os.replace(temp, path)
    finally:
        check_parents(temp)
        temp.unlink(missing_ok=True)


def _write(path, data, *, staging, guard):
    with _replacement(path, staging, guard) as stream:
        guard()
        stream.write(data)


def _fetch(client, ref, ranges):
    reply = client._call("read", version=ref["version"], manifest_sha256=ref["manifest_sha256"],
                         ranges=ranges)
    return [base64.b64decode(chunk, validate=True) for chunk in reply["chunks"]]


def _copy(client, ref, stage, pending, guard):
    while pending:
        guard()
        index, name, item = pending[0]
        size = item["size"]
        if size > BATCH:
            checksum = hashlib.sha256()
            with _replacement(stage / name, stage.parent, guard) as stream:
                for offset in range(0, size, BATCH):
                    guard()
                    data, = _fetch(client, ref, [[index, offset, min(BATCH, size-offset)]])
                    guard()
                    checksum.update(data)
                    stream.write(data)
                require(checksum.hexdigest() == item["sha256"], "invalid_report")
            del pending[0]
            continue
        ranges, total = [], 0
        for i, _, row in pending[:MAX_RANGES]:
            if total + row["size"] > BATCH:
                break
            total += row["size"]
            ranges.append([i, 0, row["size"]])
        for (_, member, row), data in zip(pending, _fetch(client, ref, ranges)):
            require(digest(data) == row["sha256"], "invalid_report")
            _write(stage / member, data, staging=stage.parent, guard=guard)
        del pending[:len(ranges)]


def _stage(client, staging, manifest, ref, guard):
    stage = directory(staging / ref["version"])
    files = manifest["files"]
    pending, reused = [], []
    for i, name in enumerate(sorted(files)):
        parent = stage
        for part in name.split("/")[:-1]:
            parent = directory(parent / part)
        if _valid(stage / name, files[name]):
            reused.append(name)
        else:
            pending.append((i, name, files[name]))
    raw = raw_manifest(manifest)
    required = len(raw) + sum(item["size"] for _, _, item in pending)
    require(shutil.disk_usage(stage).free >= required, "windows_space")
    copied = [name for _, name, _ in pending]
    _copy(client, ref, stage, pending, guard)
    path = stage / "manifest.json"
    if not _valid(path, dict(sha256=ref["manifest_sha256"], size=len(raw))):
        _write(path, raw, staging=staging, guard=guard)
    store.verified(staging, ref)
    return copied, reused


def _transfer(client, version, guard, expected):
    root = client.root
    results = directory(root / "results")
    staging = directory(root / "staging")
    require(staging.stat().st_dev == results.stat().st_dev, "mirror_conflict")
    latest = results / "latest.json"
    before = record(latest)
    manifest = client.manifest()
    guard()
    require(manifest["version"] == version and (expected is None or manifest == expected), "stale_release")
    ref = pointer(manifest)
    destination = results / version
    check_parents(destination)
    exists = _exists(destination)
    if exists:
        # Includes a crash after the directory rename but before latest.json.
        store.verified(results, ref)
        copied, reused = [], sorted(manifest["files"])
    else:
        copied, reused = _stage(client, staging, manifest, ref, guard)
    require(pointer(client.manifest()) == ref and record(latest) == before, "stale_release")
    if not exists:
        check_parents(staging / version)
        store.verified(staging, ref)
        require(not _exists(destination), "mirror_conflict")
        guard()
        publish_directory(staging / version, destination)
    store.verified(results, ref)
    if before != ref:
        check_parents(latest)
        guard()
        atomic_text(latest, store.encoded(ref) + "\n")
    return dict(version=version, copied=copied, reused=reused)


def transfer(client, version, *, guard=lambda: None, expected=None):
    require(matches(RELEASE, version))
    guard()
    try:
        # Local interprocess lock only. No Linux transaction spans a transfer.
        with locked(client.root / "delivery.lock"):
            guard()
            return _transfer(client, version, guard, expected)
    except (ChannelError, PermissionError):
        raise
    except (ValueError, KeyError, TypeError, OSError) as exc:
        if getattr(exc, "errno", None) == errno.ENOSPC:
            raise ChannelError("windows_space") from exc
        raise ChannelError("mirror_conflict") from exc
