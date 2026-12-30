"""Bounded, local checks for user-selected programs. No project or job input."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


class Problem(ValueError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise Problem('timeout', 'Probe timed out')
    return left


def file_info(path, *, executable=False, timeout=10):
    deadline = time.monotonic() + timeout
    if not path:
        raise Problem('missing', 'No path selected')
    path = Path(path)
    if not path.is_absolute() or not path.is_file():
        raise Problem('missing', str(path))
    if executable and (not os.access(path, os.X_OK) or
                       (os.name == 'nt' and path.suffix.lower() != '.exe')):
        raise Problem('not_executable', str(path))
    digest = hashlib.sha256()
    with path.open('rb') as src:
        for block in iter(lambda: src.read(1024 * 1024), b''):
            remaining(deadline)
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
    deadline = time.monotonic() + timeout
    info = file_info(path, executable=True, timeout=timeout)
    version = output([path, '-I', '-B', '-c', 'import platform; print(platform.python_version())'],
                     remaining(deadline))
    match = re.fullmatch(r'3\.(\d+)\.\d+', version)
    if not match or int(match[1]) < 9:
        raise Problem('version_mismatch', 'Expected Python 3.9+, found ' + version[:80])
    return dict(info, version=version)


def registry_info(path, timeout):
    # Importing orca7 eagerly reads this file, including at Studio startup.
    info = file_info(path, timeout=timeout)
    if path.stat().st_size > 5_000_000:
        raise Problem('invalid', 'Unexpected registry size')
    try:
        registry = json.loads(path.read_bytes())
        if not registry['shielding_methods'] or not registry['coupling_methods']['JHH_fast']['fc_global_origin_slope']:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise Problem('invalid', 'Invalid V5 method registry') from exc
    return info


def package_info(python, name, timeout, *, studio=False, alignment=False):
    # Import the bindings actually used by stereo_enum, including native extensions.
    statement = ''
    if name == 'rdkit':
        statement = 'from rdkit import Chem'
        if studio:
            statement += ('; from rdkit.Chem import AllChem, rdCIPLabeler, rdDepictor, rdMolDescriptors, '
                          'rdDetermineBonds; from rdkit.Chem.Draw import rdMolDraw2D')
        if alignment:
            statement += '; from rdkit.Chem import rdFMCS'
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


def orca_paths(software):
    """Mirror the Linux driver search order, including the shared ORCA 7 bundle."""
    mpi = Path(software['openmpi'])
    base = Path(software['orca']).parent
    if any(sep in str(p) for p in (mpi, base) for sep in (':', ';')):
        raise ValueError('Library search paths cannot contain separators')
    return dict(PATH=f'{mpi}/bin:{base}:/usr/bin:/bin',
                LD_LIBRARY_PATH=f'{mpi}/lib:{base}:{base}/lib')


def orca_environment(software):
    inherited = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "TMPDIR")
                 if key in os.environ}
    return dict(inherited, LC_ALL='C', **orca_paths(software),
                OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1',
                OPAL_PREFIX=str(Path(software['openmpi'])), OMPI_MCA_btl='self,vader,tcp')


def mpi_info(launcher, expected, env, timeout):
    if not expected:
        raise Problem('missing', 'Select the Open MPI version paired with your ORCA distribution')
    value = output([launcher, '--version'], timeout, env=env)
    versions = re.findall(r'^mpirun \(Open MPI\) (.+)$', value, re.M)
    if versions != [expected]:
        raise Problem('version_mismatch', f'Expected Open MPI {expected}, found {value[:100]}')
    return {'version': expected}


def libraries(listing, mpi, timeout, *, parallel):
    """Parse ldd in the same environment that will be used for the water test."""
    libs = {}
    deadline = time.monotonic() + timeout
    for line in listing.splitlines():
        if 'not found' in line:
            raise Problem('missing_library', line.strip())
        match = re.fullmatch(r'\s*(\S+) => (.+) \(0x[0-9a-fA-F]+\)\s*', line)
        if match:
            name, path = match.groups()
        elif line.lstrip().startswith('/'):
            path = line.strip().rsplit(' (0x', 1)[0]
            name = Path(path).name
        else:
            continue
        if name in libs:
            raise Problem('library_mismatch', f'Duplicate library: {name}')
        info = file_info(path, timeout=remaining(deadline))
        if name.startswith(('libmpi.', 'libopen-rte.', 'libopen-pal.')):
            if not Path(info['target']).is_relative_to(Path(mpi).resolve()):
                raise Problem('library_mismatch', f'{name} resolves outside selected MPI: {path}')
        libs[name] = info
    if not libs or (parallel and not any(key.startswith('libmpi.so') for key in libs)):
        raise Problem('missing_library', 'Cannot verify shared libraries for this distribution')
    return libs


def linked_info(binary, mpi, env, timeout, parallel):
    deadline = time.monotonic() + timeout
    listing = output(['/usr/bin/ldd', binary], timeout, env=env)
    return {'libraries': libraries(listing, mpi, remaining(deadline), parallel=parallel)}


def processor(flag):
    if not flag:
        raise Problem('missing', 'Select the instruction set of this ORCA build')
    flags = [line.split(':', 1)[1].split() for line in Path('/proc/cpuinfo').read_text().splitlines()
             if line.startswith('flags') and ':' in line]
    if not flags or not all(flag in values for values in flags):
        raise Problem('unsupported_cpu', flag)
    return {'flag': flag}
