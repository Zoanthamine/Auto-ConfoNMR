"""Build a conservative first-run site for an existing Linux installation."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from runtime_resources import available_cpu_count, available_memory_bytes, GIB


def local_site(root):
    bundle = Path(root).resolve()/'confonmr-resources'
    commands = {'g16': 'g16', 'formchk': 'formchk', 'orca': 'orca', 'crest': 'crest',
                'shermo': 'Shermo', 'obabel': 'obabel', 'xtb': 'xtb'}
    software = {'openmpi': 'auto'}
    missing = []
    for key, command in commands.items():
        executable = shutil.which(command)
        if not executable and key in ('shermo', 'xtb'):
            candidate = bundle/'bin'/command
            if candidate.is_file() and os.access(candidate, os.X_OK):
                executable = candidate
        software[key] = str(Path(executable).resolve()) if executable else command
        if not executable:
            missing.append(command)
    for command in ('mpirun', 'flock'):
        if not shutil.which(command):
            missing.append(command)
    for name in ('isostat', 'upstream/DP4plus.xlsx', 'upstream/STS.xlsx'):
        if not (bundle/name).is_file():
            missing.append(name)
    profile = ''
    if Path(software['g16']).is_absolute():
        candidate = Path(software['g16']).parent/'bsd/g16.profile'
        if candidate.is_file():
            profile = str(candidate)
    count = available_cpu_count()
    mem = available_memory_bytes()
    if mem is None:
        missing.append('available memory')
    available_gib = mem/GIB if mem is not None else 4
    margin = 2 if available_gib >= 4 else max(0, available_gib-1.5)
    # A snapshot taken during initialization is not a reserved budget. Leave
    # one additional GiB on normal hosts for drift before the job starts.
    memory_gb = max(1, int(available_gib-margin-1))
    # Use at most 80% of the application budget for per-core ORCA allocation.
    cores = max(1, min(count, int(count*0.75) or 1, memory_gb*2))
    per_core = max(1, (memory_gb*1024*8)//(10*cores))
    # CPython discovers a venv via the path used to invoke its interpreter.
    site = {'python': os.path.abspath(sys.executable),
            'projects_root': str(Path.home()/'confonmr-projects'),
            'scratch_root': str(Path.home()/'.cache'/'confonmr'/'scratch'),
            'resource_bundle': str(bundle), 'software': software, 'modules': [],
            'gaussian_profile': profile, 'path_prepend': [str(bundle/'bin')],
            'ld_library_path_prepend': [],
            'defaults': {'cores': cores, 'memory_gb': memory_gb, 'orca_maxcore_mb': per_core,
                         'mem_safety_margin_gb': margin},
            'scheduler': {'type': 'local', 'max_concurrent_batches': 1, 'max_cores': 0,
                          'max_memory_gb': 0, 'lock_dir': ''}}
    return site, missing


def write_local_site(root, output, *, force=False):
    if not sys.platform.startswith('linux'):
        raise ValueError('init-local 仅在目标 Linux（含 WSL2/容器）探测，不使用 Windows 主机资源冒充 Linux 配额')
    path = Path(output).expanduser().absolute()
    if path.is_symlink():
        raise ValueError('拒绝覆盖符号链接配置')
    site, missing = local_site(root)
    text = json.dumps(site, ensure_ascii=False, indent=2)+'\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    if not force:
        try:
            with path.open('x', encoding='utf-8', newline='\n') as out:
                out.write(text)
        except FileExistsError as exc:
            raise ValueError('目标配置已存在；使用 --output 另存，或审阅后再用 --force') from exc
    else:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            try:
                out.write(text)
            except BaseException:
                out.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return path, missing
