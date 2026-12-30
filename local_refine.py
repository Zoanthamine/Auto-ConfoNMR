"""Trusted local installer adapter. No HTTP upload, login, download or chemistry."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from weakref import WeakSet

if __name__ == '__main__' and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import local_refine_archive as archive_io
import local_refine_mpi as policy
import local_compute
from local_refine_mpi import RefineError, owned, require

_FRAME = 256 * 1024
_PROTOCOL = 'confonmr.local-refine/1'
_issued = WeakSet()
_plan_lock = threading.Lock()


@dataclass(frozen=True, eq=False)
class RefinePlan:
    source: archive_io.Source | None = field(repr=False)
    destination: str = field(repr=False)
    expires: float

    def summary(self):
        return dict(operation='reuse-or-import' if self.source else 'reuse',
                    target='wsl' if self.destination else 'native',
                    bytes=self.source.size if self.source else 0,
                    sha256=policy.PACKAGE if self.source else None,
                    orca=policy.ORCA, mpi=policy.MPI, cpu='avx2', ranks=4,
                    accepted=policy.ARCHIVE, chemistry=False)


@contextmanager
def _errors(code):
    try:
        yield
    except RefineError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, subprocess.SubprocessError):
        raise RefineError(code) from None


def plan_refine(archive=None, *, target=None):
    """Desktop only. A plan stays in memory and may not be submitted by a page."""
    with _errors('target'):
        if target is not None:
            require(isinstance(target, dict) and all(target.get(k) for k in
                    ('distro', 'uid', 'user', 'home', 'release', 'registration')), 'target')
        else:
            policy.check_target()
        dest = json.dumps(target, sort_keys=True, allow_nan=False) if target else ''
    with _errors('archive'):
        source = archive_io.review(archive) if archive is not None else None
    plan = RefinePlan(source, dest, time.monotonic() + 1800)
    if source and not dest:
        require(not source.path.is_relative_to(_root()), 'archive')
    with _plan_lock:
        _issued.add(plan)
    return plan


def _home():
    return Path.home()


def _root():
    return _home() / '.local/share/Auto-ConfoNMR/refine'


def _directory(root, create=False):
    directory = _home()
    owned(directory, directory=True)
    for name in root.relative_to(directory).parts:
        directory /= name
        if create:
            directory.mkdir(exist_ok=True, mode=0o700)
        owned(directory, directory=True)
    require(not root.stat().st_mode & 0o077, 'store')


@contextmanager
def _lease(root):
    import fcntl
    _directory(root, create=True)
    descriptor = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RefineError('busy') from None
        yield
    finally:
        os.close(descriptor)


def _check(path, *, mpi):
    parent = path.parent
    while parent != _home():
        require(parent.is_relative_to(_home()), 'store')
        owned(parent, directory=True)
        parent = parent.parent
    with _errors('wrong_mpi' if mpi else 'wrong_orca'):
        identity = policy.verify_tree(path, mpi=mpi)
        if mpi and path.is_relative_to(_root()):
            require(identity == policy.MPI_PORTABLE_TREE, 'wrong_mpi')
    return path


def _component(root, destination):
    """Restore the packaged MPI files only. No executable is read from a local pointer."""
    compute = root.parent / 'compute'
    active = compute / 'active.json'
    require(os.path.lexists(active), 'missing_mpi')
    local_compute._private(compute, True)
    row = local_compute._pointer(active)
    require(row['mode'].endswith('-refine'), 'missing_mpi')
    local_compute._private(compute / 'journal', True)
    record = compute / 'journal' / (row['version'] + '.json')
    require(local_compute._pointer(record) == row, 'wrong_mpi')
    base = compute / row['version']
    tools = base / 'tools'
    image = tools / 'openmpi-image'
    for folder in (base, tools):
        local_compute._private(folder, True)
    require(os.path.lexists(image), 'missing_mpi')
    links = json.loads(local_compute._read(tools / 'openmpi-links.json', 64 << 10))
    require(isinstance(links, dict) and len(links) <= 256, 'wrong_mpi')
    # Never act on a path from JSON. Walk only ordinary private files and create
    # reviewed relative links after the last regular file has been written.
    pending = {}
    todo = [image]
    count, remaining = 0, 64 << 20
    while todo:
        folder = todo.pop()
        local_compute._private(folder, True)
        target = destination / folder.relative_to(image)
        target.mkdir(mode=0o700)
        for item in folder.iterdir():
            count += 1
            require(count <= 4096, 'wrong_mpi')
            if not item.is_symlink() and item.is_dir():
                todo.append(item)
                continue
            meta = local_compute._private(item)
            remaining -= meta.st_size
            require(remaining >= 0, 'wrong_mpi')
            name = item.relative_to(image).as_posix()
            out = target / item.name
            if name in links:
                link = links[name]
                require(isinstance(link, str) and link and not Path(link).is_absolute()
                        and '..' not in Path(link).parts and
                        local_compute._read(item) == link.encode(), 'wrong_mpi')
                pending[out] = link
            else:
                with item.open('rb') as src, out.open('xb') as dst:
                    require(os.path.samestat(meta, os.fstat(src.fileno())), 'wrong_mpi')
                    shutil.copyfileobj(src, dst)
                out.chmod(0o700 if meta.st_mode & 0o111 else 0o600)
    require(len(pending) == len(links) and local_compute._pointer(active) == row, 'wrong_mpi')
    for out, link in pending.items():
        out.symlink_to(link)
    # The locally stored profile never grants trust. Match the independent
    # reviewed, relocatable tree digest before publishing anything.
    _check(destination, mpi=True)


def _select(root, *, mpi, install=False, recover=False):
    name = 'openmpi-' + policy.MPI if mpi else 'orca-' + policy.ORCA
    private = root / name if mpi else archive_io.version(root)
    existing = _home() / 'opt' / name
    if os.path.lexists(private):
        try:
            return _check(private, mpi=mpi)
        except (RefineError, OSError):
            # A damaged private tree remains untouched. Recovery is a fresh
            # confirmed pairing, never a silent redirect of the active site.
            if (install or recover) and os.path.lexists(existing):
                try:
                    return _check(existing, mpi=mpi)
                except (RefineError, OSError):
                    pass
            raise RefineError('private_mpi' if mpi else 'private_orca') from None
    if os.path.lexists(existing):
        try:
            return _check(existing, mpi=mpi)
        except RefineError:
            if not install:
                raise
    if mpi:
        # Only an independently supplied, pre-reviewed local component can
        # fill this gap. No package manager, compiler, or system PATH fallback.
        if install:
            if os.path.lexists(existing) and not os.path.lexists(root.parent / 'compute/active.json'):
                raise RefineError('wrong_mpi')
            with _errors('wrong_mpi'), tempfile.TemporaryDirectory(dir=root) as tmp:
                copy = Path(tmp) / name
                _component(root, copy)
                require(not os.path.lexists(private), 'store')
                copy.rename(private)
            return _check(private, mpi=True)
        raise RefineError('wrong_mpi' if os.path.lexists(existing) else 'missing_mpi')
    return None


def _marker(result):
    return dict(schema=_PROTOCOL, fingerprint=result['fingerprint'],
                software=result['software'], receipt=policy.RECEIPT)


def _activate(root, result):
    marker = root / 'active.json'
    if os.path.lexists(marker):
        owned(marker)
    fd, name = tempfile.mkstemp(prefix='.activation-', dir=root)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(_marker(result), stream, sort_keys=True)
            stream.flush()
            os.fsync(fd)
        os.replace(name, marker)
        directory = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def inspect_refine():
    """Read-only recheck, including the frozen paths. No MPI communication."""
    with _errors('store'):
        policy.check_target()
        root = _root()
        marker = root / 'active.json'
        require(os.path.lexists(marker), 'missing_orca')
        _directory(root)
        meta = owned(marker)
        require(meta.st_size <= 8192 and not meta.st_mode & 0o077, 'store')
        active = json.loads(marker.read_bytes())
        # Discovery order must not supersede a previously activated pair.
        software = active['software']
        orca = Path(software['orca']).parent
        mpi = Path(software['openmpi'])
        require(orca in (archive_io.version(root), _home() / 'opt' / ('orca-' + policy.ORCA))
                and mpi in (root / ('openmpi-' + policy.MPI), _home() / 'opt' / ('openmpi-' + policy.MPI)),
                'store')
        result = policy.bindings(_check(orca, mpi=False), _check(mpi, mpi=True))
        require(active == _marker(result), 'store')
        return result


def _install(size, parts, blocks, recheck):
    with _errors('store'):
        archive_io.verify_offer(size, parts)
        policy.check_target()
        recheck()
        root = _root()
        with _lease(root):
            mpi = _select(root, mpi=True, install=True)
            orca = _select(root, mpi=False, install=bool(size), recover=True)
            reused = orca is not None
            first = 0
            if not reused:
                orca, first = archive_io.transfer(root, size, parts, blocks)
            result = policy.bindings(orca, mpi)
            require(policy.communicate(result['software']) == policy.RECEIPT, 'communication')
            # Do not switch if files or an identity changed while the probe ran.
            recheck()
            _check(orca, mpi=False)
            _check(mpi, mpi=True)
            require(result == policy.bindings(orca, mpi), 'library')
            _activate(root, result)
            return dict(result, reused=reused, resumed_parts=first, communication=policy.RECEIPT)


def _send(stream, value):
    data = json.dumps(value, separators=(',', ':'), allow_nan=False).encode()
    require(len(data) < _FRAME, 'stream')
    stream.write(data + b'\n')
    stream.flush()


def _read(stream):
    raw = stream.readline(_FRAME + 1)
    require(raw.endswith(b'\n') and len(raw) <= _FRAME, 'stream')
    data = json.loads(raw)
    require(isinstance(data, dict), 'stream')
    if data.get('error') in policy.REASONS:
        raise RefineError(data['error'])
    return data


def _receive(inp, out):
    """WSL stdio protocol. Destination, versions and command are fixed locally."""
    import pwd
    with _errors('stream'):
        offer = _read(inp)
        require(set(offer) == {'schema', 'target', 'size', 'parts', 'package', 'confirmed', 'licensed'}
                and offer['schema'] == _PROTOCOL and offer['package'] == policy.PACKAGE
                and offer['confirmed'] is True and offer['licensed'] is True, 'permission')
        target = offer['target']

        def recheck():
            user = pwd.getpwuid(os.getuid())
            require(isinstance(target, dict) and target.get('user') == user.pw_name
                    and target.get('uid') == user.pw_uid and target.get('home') == user.pw_dir
                    and target.get('distro') and target['distro'] == os.environ.get('WSL_DISTRO_NAME'),
                    'target')

        def blocks(first):
            _send(out, {'next': first})
            for i in range(first, len(offer['parts'])):
                length = min(archive_io.CHUNK, offer['size'] - i * archive_io.CHUNK)
                block = inp.read(length)
                require(len(block) == length, 'stream')
                yield block
            require(_read(inp) == {'end': policy.PACKAGE}, 'stream')

        result = _install(offer['size'], offer['parts'], blocks, recheck)
        _send(out, {'result': result})


def _remote(plan, open_receiver, progress):
    source = plan.source
    dest = json.loads(plan.destination)
    with _errors('stream'), open_receiver() as child:
        # A stalled guest cannot trap the desktop indefinitely.
        timer = threading.Timer(1800, child.kill)
        timer.daemon = True
        timer.start()
        try:
            _send(child.stdin, dict(schema=_PROTOCOL, target=dest, package=policy.PACKAGE,
                                    size=source.size if source else 0, parts=source.parts if source else (),
                                    confirmed=True, licensed=True))
            answer = _read(child.stdout)
            if set(answer) == {'next'}:
                first = answer['next']
                require(source and type(first) is int and 0 <= first <= len(source.parts), 'stream')
                for block in source.blocks(first, progress):
                    child.stdin.write(block)
                _send(child.stdin, {'end': policy.PACKAGE})
                answer = _read(child.stdout)
            require(set(answer) == {'result'} and child.wait(timeout=30) == 0, 'stream')
            result = answer['result']
            require(isinstance(result, dict) and result['state'] == 'configured'
                    and result['communication'] == policy.RECEIPT and result['mpi_version'] == policy.MPI
                    and result['orca_version'] == policy.ORCA and result['cpu_flag'] == 'avx2', 'stream')
            base = dest['home'] + '/.local/share/Auto-ConfoNMR/refine/'
            opt = dest['home'] + '/opt/'
            sw = result['software']
            require(set(sw) == {'orca', 'openmpi'} and sw['orca'] in
                    (opt + 'orca-' + policy.ORCA + '/orca',
                     base + 'orca-' + policy.ORCA + '-' + policy.PACKAGE + '/orca')
                    and sw['openmpi'] in (opt + 'openmpi-' + policy.MPI, base + 'openmpi-' + policy.MPI),
                    'target')
            return result
        finally:
            timer.cancel()
            if child.poll() is None:
                child.kill()


def apply_refine(plan, *, confirmed, licensed, open_receiver=None, progress=None):
    """One confirmation per invocation. Re-plan after cancellation or interruption."""
    with _plan_lock:
        require(type(plan) is RefinePlan and plan in _issued, 'permission')
        _issued.remove(plan)
    require(confirmed is True and licensed is True and time.monotonic() < plan.expires, 'permission')
    require(bool(plan.destination) == (open_receiver is not None), 'target')
    source = plan.source
    if source:
        with _errors('source_changed'):
            require(archive_io.review(source.path) == source, 'source_changed')
    if plan.destination:
        return _remote(plan, open_receiver, progress)
    return _install(source.size if source else 0, source.parts if source else (),
                    lambda first: source.blocks(first, progress), lambda: None)


if __name__ == '__main__' and sys.argv[1:] == ['--receive']:
    try:
        require(sys.flags.isolated and sys.flags.dont_write_bytecode, 'permission')
        os.umask(0o077)
        _receive(sys.stdin.buffer, sys.stdout.buffer)
    except RefineError as exc:
        _send(sys.stdout.buffer, {'error': exc.code})
        sys.exit(2)
