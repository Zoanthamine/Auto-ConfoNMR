"""Streaming, resumable ingestion of the single reviewed user-owned Linux archive."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import lzma
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import tempfile

import local_refine_mpi as policy
from local_refine_mpi import RefineError, owned, require

CHUNK = 4 << 20
ARCHIVE_LIMIT = 8 << 30
UNPACK_LIMIT = 6 << 30
MEMBER_LIMIT = 1 << 30
PARTS_LIMIT = 5000
MAGIC = b'\xfd7zXZ\0'


def _identity(meta):
    # Windows 3.12 can expose creation vs change time under the same st_ctime
    # field for lstat and fstat. Compare file ID, size, mtime and pinned bytes.
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns


def _source(path):
    require(path.is_absolute() and '..' not in path.parts
            and not str(path).startswith(('//', '\\\\')), 'archive')
    if os.name == 'nt':
        import ctypes
        require(ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3), 'archive')
    for entry in (*reversed(path.parents), path):
        require(not entry.is_symlink() and not entry.is_junction(), 'archive')
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and 0 < meta.st_size <= ARCHIVE_LIMIT, 'archive')
    return _identity(meta)


@dataclass(frozen=True)
class Source:
    path: Path = field(repr=False)
    identity: tuple = field(repr=False)
    parts: tuple[str, ...] = field(repr=False)

    @property
    def size(self):
        return self.identity[2]

    def blocks(self, first, progress):
        require(_source(self.path) == self.identity, 'source_changed')
        with self.path.open('rb') as src:
            require(_identity(os.fstat(src.fileno())) == self.identity, 'source_changed')
            src.seek(first * CHUNK)
            for index in range(first, len(self.parts)):
                block = src.read(CHUNK)
                require(hashlib.sha256(block).hexdigest() == self.parts[index], 'source_changed')
                yield block
                if progress is not None:
                    progress(min((index + 1) * CHUNK, self.size), self.size)
            require(_source(self.path) == self.identity, 'source_changed')


def review(path):
    """No decompression, execution, or temporary storage until identity is approved."""
    path = Path(path)
    identity = _source(path)
    sha = hashlib.sha256()
    parts = []
    with path.open('rb') as src:
        require(_identity(os.fstat(src.fileno())) == identity and src.read(6) == MAGIC, 'archive')
        src.seek(0)
        for block in iter(lambda: src.read(CHUNK), b''):
            sha.update(block)
            parts.append(hashlib.sha256(block).hexdigest())
            require(len(parts) <= ARCHIVE_LIMIT // CHUNK, 'archive')
        require(_source(path) == identity, 'source_changed')
    require(sha.hexdigest() == policy.PACKAGE, 'archive')
    return Source(path, identity, tuple(parts))


def verify_offer(size, parts):
    require(type(size) is int and 0 <= size <= ARCHIVE_LIMIT and isinstance(parts, (list, tuple))
            and len(parts) == (size + CHUNK - 1) // CHUNK and
            all(isinstance(d, str) and re.fullmatch('[0-9a-f]{64}', d) for d in parts), 'stream')


def _resume(stage, parts, size):
    """Recheck each stored part. Discard only the incomplete or corrupt suffix."""
    stage.seek(0, os.SEEK_END)
    require(stage.tell() <= size, 'stream')
    stage.seek(0)
    first = 0
    for expected in parts:
        block = stage.read(CHUNK)
        if hashlib.sha256(block).hexdigest() != expected:
            stage.seek(first * CHUNK)
            stage.truncate()
            break
        first += 1
    return first


def transfer(root, size, parts, blocks):
    verify_offer(size, parts)
    require(size, 'missing_orca')
    path = root / ('archive-' + policy.PACKAGE + '.part')
    journal = path.with_suffix('.resume')
    prior = os.path.lexists(path)
    if prior:
        meta = owned(journal)
        require(not owned(path).st_mode & 0o077 and meta.st_size == 64 and not meta.st_mode & 0o077, 'store')
    elif os.path.lexists(journal):
        raise RefineError('store')
    flags = os.O_RDWR | os.O_NOFOLLOW | (0 if prior else os.O_CREAT | os.O_EXCL)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, 'r+b') as stage:
        meta = os.fstat(fd)
        require(os.path.samestat(meta, owned(path)), 'store')
        token = policy.digest([policy.PACKAGE, size, parts, meta.st_dev, meta.st_ino]).encode()
        if prior:
            require(journal.read_bytes() == token, 'store')
        else:
            with os.fdopen(os.open(journal, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), 'wb') as info:
                info.write(token)
                info.flush()
                os.fsync(info.fileno())
        first = _resume(stage, parts, size)
        require(shutil.disk_usage(root).free >= UNPACK_LIMIT + size - stage.tell(), 'space')
        for number, block in enumerate(blocks(first), first):
            require(number < len(parts) and len(block) == min(CHUNK, size - number * CHUNK)
                    and hashlib.sha256(block).hexdigest() == parts[number], 'stream')
            stage.write(block)
            stage.flush()
            os.fsync(fd)
        require(stage.tell() == size, 'stream')
        stage.seek(0)
        require(hashlib.file_digest(stage, 'sha256').hexdigest() == policy.PACKAGE, 'stream')
        stage.seek(0)
        deployed = deploy(stage, root)
        require(os.path.samestat(meta, owned(path)), 'store')
        path.unlink()
        journal.unlink()
        return deployed, first


def _name(name):
    if name.startswith('./'):
        name = name[2:]
    require(0 < len(name) < 512 and re.fullmatch('[A-Za-z0-9.()+_/-]+', name) and
            len(name.split('/')) < 24 and all(p not in ('', '.', '..') for p in name.split('/')), 'archive')
    return PurePosixPath(name)


def _unpack(stage, scratch):
    seen, links = set(), {}
    total = 0
    # No extractall, no TAR ownership/modes, never follow a member as a link.
    with lzma.LZMAFile(stage) as decoded, tarfile.open(fileobj=decoded, mode='r|') as bundle:
        for number, item in enumerate(bundle):
            require(number < PARTS_LIMIT and 0 <= item.size <= MEMBER_LIMIT and
                    not item.issparse() and not item.mode & 0o7000, 'archive')
            if item.isdir() and item.name == '.':
                continue
            rel = _name(item.name)
            require(rel not in seen, 'archive')
            seen.add(rel)
            total += item.size
            require(total <= UNPACK_LIMIT, 'archive')
            out = scratch / rel
            if item.isdir():
                out.mkdir(parents=True, exist_ok=True, mode=0o700)
            elif item.issym():
                require(item.size == 0, 'archive')
                links[rel.as_posix()] = item.linkname
            else:
                require(item.type in (tarfile.REGTYPE, tarfile.AREGTYPE), 'archive')
                out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with bundle.extractfile(item) as inp, out.open('xb') as dst:
                    shutil.copyfileobj(inp, dst, 1 << 20)
                    require(dst.tell() == item.size, 'archive')
                out.chmod(0o700 if item.mode & 0o111 else 0o600)
    prefix = policy.ARCHIVE.removesuffix('.tar.xz')
    inner = scratch / prefix
    if inner.is_dir():
        require(list(scratch.iterdir()) == [inner], 'archive')
        base = inner
        prefix += '/'
    else:
        base, prefix = scratch, ''
    require(links == {prefix + name: dest for name, dest in policy.ORCA_LINKS.items()}, 'archive')
    for name, dest in policy.ORCA_LINKS.items():
        target = base / name
        require((target.parent / dest).is_file(), 'archive')
        target.symlink_to(dest)
    return base


def version(root):
    return root / ('orca-' + policy.ORCA + '-' + policy.PACKAGE)


def deploy(stage, root):
    destination = version(root)
    require(not os.path.lexists(destination), 'store')
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix='.unpack-') as directory:
            scratch = Path(directory)
            base = _unpack(stage, scratch)
            policy.verify_tree(base, mpi=False)
            require(not os.path.lexists(destination), 'store')
            base.rename(destination)
    except (tarfile.TarError, lzma.LZMAError, EOFError, FileExistsError, NotADirectoryError):
        raise RefineError('archive') from None
    return destination
