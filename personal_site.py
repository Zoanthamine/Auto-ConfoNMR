"""Versioned user preferences, independent of project files and PBS configuration."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import tempfile

from managed_contract import require
from runtime_files import _checked


_REQUIRED = {'schema_version', 'id', 'kind', 'python', 'software'}
_ROOTS = {'work_root', 'scratch_root', 'xtb_data'}
_OPTIONAL = _ROOTS | {'mpi_version', 'cpu_flag', 'preferences'}
_TOOLS = {'orca', 'openmpi', 'crest', 'obabel', 'xtb', 'isostat', 'shermo'}
_PREFERENCES = {'cores_per_candidate', 'memory_gb', 'orca_maxcore_mb', 'max_parallel_candidates'}


def _check_id(name):
    # Use one spelling across case-sensitive and case-insensitive filesystems.
    if (not isinstance(name, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', name)
            or re.fullmatch(r'con|prn|aux|nul|(?:com|lpt)[0-9]', name)):
        raise ValueError('Invalid personal site ID')


def _check_path(key, path):
    if not isinstance(path, str) or re.search(r'[\x00-\x1f]', path) or not Path(path).is_absolute():
        raise ValueError(f'Expected an absolute local path for {key}')


def validate_site(site):
    """Check shape and user selections only. The doctor checks actual availability."""
    if not isinstance(site, dict) or not _REQUIRED <= site.keys() <= _REQUIRED | _OPTIONAL:
        raise ValueError('Missing or unknown personal site fields')
    if type(site['schema_version']) is not int or site['schema_version'] != 1 or site['kind'] != 'local':
        raise ValueError('Expected a version 1 local site')
    _check_id(site['id'])
    for key in {'python'} | (_ROOTS & site.keys()):
        _check_path(key, site[key])
    tools = site['software']
    if not isinstance(tools, dict) or not tools.keys() <= _TOOLS:
        raise ValueError('Invalid personal software selection')
    for key, path in tools.items():
        _check_path(key, path)
    if 'mpi_version' in site:
        version = site['mpi_version']
        if not isinstance(version, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
            raise ValueError('Expected mpi_version in X.Y.Z form')
    if 'cpu_flag' in site and site['cpu_flag'] not in ('avx', 'avx2', 'avx512f'):
        raise ValueError('Unsupported cpu_flag')
    prefs = site.get('preferences', {})
    if (not isinstance(prefs, dict) or not prefs.keys() <= _PREFERENCES
            or any(type(n) is not int or n <= 0 for n in prefs.values())):
        raise ValueError('Expected positive integer resource preferences')
    return site


def _site_path(name):
    _check_id(name)
    if os.name == 'nt':
        root = os.getenv('APPDATA') or Path.home() / 'AppData/Roaming'
    else:
        root = os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config'
    root = Path(root)
    if not root.is_absolute():
        raise ValueError('Expected an absolute user configuration directory')
    path = root / 'Auto-ConfoNMR' / 'sites' / (name + '.json')
    for entry in (path.parent.parent, path.parent, path, path.with_suffix('.json.bak')):
        if entry.is_symlink() or (hasattr(entry, 'is_junction') and entry.is_junction()):
            raise ValueError('Personal site paths cannot use links')
    return path


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('Duplicate field in personal site')
    return obj


def _invalid(value):
    raise ValueError("Unexpected value")


def write_record(path, data):
    """Atomic private Studio state, never a grant to execute a job."""
    _replace(path, json.dumps(data, allow_nan=False).encode("utf8"))


def load_site(site_id):
    """Read an explicitly selected profile. Never auto-select another site on error."""
    try:
        path = _site_path(site_id)
        text = path.read_text(encoding='utf-8-sig')
        site = validate_site(json.loads(text, object_pairs_hook=_unique_fields))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f'Cannot read personal site: {exc}') from exc
    if site['id'] != site_id:
        raise ValueError('Personal site ID does not match filename')
    return site


def _replace(path, data):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def save_site(site, *, confirmed=False):
    """Keep the previous version beside the profile and publish by atomic rename."""
    if confirmed is not True:
        raise ValueError('Confirm personal site preferences before saving')
    validate_site(site)
    data = (json.dumps(site, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    try:
        path = _site_path(site['id'])
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists():
            _replace(path.with_suffix('.json.bak'), path.read_bytes())
        _replace(path, data)
    except OSError as exc:
        raise ValueError(f'Cannot save personal site: {exc}') from exc
    return path


def check_parents(path):
    for parent in reversed(path.parents):
        _checked(parent, directory=True)


@contextmanager
def locked(path):
    """An OS lock survives neither process death nor a closed handle. Never unlink it."""
    check_parents(path)
    try:
        with path.open("xb"):
            pass
    except FileExistsError:
        pass
    meta = _checked(path, directory=False)
    require(meta.st_nlink == 1, "mirror_conflict")
    with path.open("r+b") as handle:
        fd = handle.fileno()
        require(os.path.samestat(meta, os.fstat(fd)), "mirror_conflict")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
