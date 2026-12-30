"""Private attempt evidence. No directory discovery from requests or manifests."""
from contextlib import contextmanager, nullcontext
import hashlib
import os
from pathlib import Path
import stat

from ledger_store import encode
from managed_contract import Conflict
from runtime_files import _checked


def _file(path):
    meta = _checked(path, directory=False)
    if meta.st_nlink != 1:
        raise Conflict("Linked candidate artifact")
    return meta


def _hash(path, handle=None):
    meta = _file(path)
    # Windows byte-range locks exclude even a second handle in the same process.
    with (path.open("rb") if handle is None else nullcontext(handle)) as stream:
        if not os.path.samestat(meta, os.fstat(stream.fileno())):
            raise Conflict("Candidate artifact replaced")
        stream.seek(0)
        result = hashlib.file_digest(stream, "sha256").hexdigest()
        if _identity(os.fstat(stream.fileno())) != _identity(meta) or not os.path.samestat(meta, _file(path)):
            raise Conflict("Candidate artifact changed")
        return result


def paths(root, cid):
    output = Path(root) / "过程文件"
    guard = output / (".workflow.guard_cand_" + cid)
    return output / cid, guard, output / (guard.name + ".lock")


def require_fresh(root, cid):
    run, guard, lock = paths(root, cid)
    if os.path.lexists(run.parent):
        _checked(run.parent, directory=True)
    if any(os.path.lexists(path) for path in (run, guard, lock)):
        raise Conflict("Existing candidate work or guard")


def _identity(meta):
    return [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns]


def inventory(root, cid, *, guarded=False, lock_handle=None):
    run, guard, lock = paths(root, cid)
    _checked(run.parent, directory=True)
    if not guarded and os.path.lexists(guard):
        raise Conflict("Candidate guard still present")
    return _inventory(run, lock, lock_handle)


def _inventory(run, lock, lock_handle=None):
    directory = _checked(run, directory=True)
    inode = _file(lock)
    files = {}
    pending = [run]
    while pending:
        parent = pending.pop()
        _checked(parent, directory=True)
        for item in parent.iterdir():
            if stat.S_ISDIR(item.lstat().st_mode):
                pending.append(item)
            else:
                files[item.relative_to(run).as_posix()] = _hash(item)
    if "state.json" not in files:
        raise Conflict("Missing candidate identity")
    return dict(files=files, directory_id=_identity(directory), lock_id=_identity(inode),
                lock_sha256=_hash(lock, lock_handle))


def digest(inventory):
    return hashlib.sha256(encode(inventory).encode("ascii")).hexdigest()


@contextmanager
def _gate(guard, lock):
    # Do not use the ordinary PBS stale-lock recovery path. Only remove our
    # own new gate. Never unlink a retained V5 kernel lock.
    guard.mkdir(mode=0o700)
    gate = _checked(guard, directory=True)
    try:
        if os.name == "posix":
            import fcntl
            meta = _file(lock)
            fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not os.path.samestat(meta, os.fstat(fd)):
                    raise Conflict("Lock inode changed")
                yield
            finally:
                os.close(fd)
        else:
            # Only the isolated test ledger runs on Windows. Open Windows
            # handles would prevent the subsequent rename.
            yield
    finally:
        if not os.path.samestat(gate, _checked(guard, directory=True)):
            raise Conflict("Candidate guard changed")
        guard.rmdir()


def isolate(root, cid, aid, expected):
    """Same-volume moves only. An interrupted quarantine stays read-only."""
    run, guard, lock = paths(root, cid)
    _checked(run.parent, directory=True)
    archive = run.parent / (".failed-" + aid)
    with _gate(guard, lock):
        record = inventory(root, cid, guarded=True)
        if digest(record) != expected:
            raise Conflict("Failed attempt changed before quarantine")
        archive.mkdir(mode=0o700)
        manifest = dict(previous=aid, candidate=cid, directory=archive.name, digest=expected,
                        **record)
        content = (encode(manifest) + "\n").encode("ascii")
        with (archive / "inventory.json").open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if (_identity(_file(lock)) != record["lock_id"]
                or _identity(_checked(run, directory=True)) != record["directory_id"]):
            raise Conflict("Failed candidate or lock replaced")
        run.rename(archive / cid)
        lock.rename(archive / lock.name)
        _checked(archive, directory=True)
        inventory_sha = hashlib.sha256(content).hexdigest()
        if (digest(_inventory(archive / cid, archive / lock.name)) != expected
                or _hash(archive / "inventory.json") != inventory_sha):
            raise Conflict("Archived evidence differs from the failed attempt")
    return dict(directory=archive.name, digest=expected, inventory_sha256=inventory_sha)
