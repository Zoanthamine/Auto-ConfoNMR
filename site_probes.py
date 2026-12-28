"""Bounded, local checks for user-selected programs. No project or job input."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import time


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


class Problem(ValueError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def file_info(path, *, executable=False, timeout=10):
    if not path:
        raise Problem('missing', 'No path selected')
    path = Path(path)
    if not path.is_absolute() or not path.is_file():
        raise Problem('missing', str(path))
    if executable and (not os.access(path, os.X_OK) or
                       (os.name == 'nt' and path.suffix.lower() != '.exe')):
        raise Problem('not_executable', str(path))
    deadline = time.monotonic() + timeout
    digest = hashlib.sha256()
    with path.open('rb') as src:
        for block in iter(lambda: src.read(1024 * 1024), b''):
            if time.monotonic() > deadline:
                raise Problem('timeout', str(path))
            digest.update(block)
    return dict(path=str(path), target=str(path.resolve(strict=True)), mode=path.stat().st_mode,
                sha256=digest.hexdigest())


def output(argv, timeout, env=None):
    result = subprocess.run(argv, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            encoding='utf-8', errors='replace')
    if result.returncode:
        detail = result.stderr.strip().splitlines() or ['exit code %d' % result.returncode]
        raise Problem('failed', detail[-1][:400])
    return result.stdout.strip()


def python_info(path, timeout):
    info = file_info(path, executable=True, timeout=timeout)
    version = output([path, '-I', '-B', '-c', 'import platform; print(platform.python_version())'], timeout)
    if not version.startswith('3.'):
        raise Problem('version_mismatch', 'Expected Python 3, found ' + version[:80])
    return dict(info, version=version)


def package_info(python, name, timeout):
    # Import the bindings actually used by stereo_enum, including native extensions.
    statement = {
        'rdkit': ('from rdkit.Chem import AllChem, rdCIPLabeler, rdDepictor, rdMolDescriptors, '
                  'rdDetermineBonds; from rdkit.Chem.Draw import rdMolDraw2D'),
    }.get(name, '')
    if not name.isidentifier():
        raise ValueError('Invalid package name')
    code = ('import json, ' + name + ' as pkg\n' + statement +
            '\nprint(json.dumps([pkg.__version__, pkg.__file__]))')
    try:
        version, path = json.loads(output([python, '-I', '-B', '-c', code], timeout))
    except (ValueError, TypeError) as exc:
        raise Problem('import_error', f'{name}: {exc}') from exc
    return dict(version=version, path=path)


def model_environment():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
    return {'host': '127.0.0.1'}


def writable(path):
    path = Path(path)
    if not path.is_dir() or not os.access(path, os.W_OK | os.X_OK):
        raise Problem('not_writable', str(path))
    return {'path': str(path.resolve())}
