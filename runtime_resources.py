"""Read effective CPU and memory budgets without assuming Linux host totals apply."""
import math
import os
from pathlib import Path, PurePosixPath
import re


GIB = 1024 ** 3
MIB = 1024 ** 2
PROC = Path('/proc')
CGROUP = Path('/sys/fs/cgroup')


def positive_int(value):
    """A scheduler integer must be present, positive, and not a boolean."""
    if isinstance(value, bool) or not re.fullmatch(r'[0-9]+', str(value or '')):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number > 0 else None


def _read(path):
    try:
        return path.read_text(encoding='ascii').strip()
    except (OSError, UnicodeError):
        return ''


def _memberships(proc, controller):
    for line in _read(proc/'self/cgroup').splitlines():
        fields = line.split(':', 2)
        if len(fields) != 3:
            continue
        controllers = fields[1].split(',')
        if controller not in controllers:
            continue
        relative = PurePosixPath(fields[2].lstrip('/'))
        if '..' not in relative.parts:
            yield relative


def _cgroup_paths(proc, root, controller):
    base = root/controller if controller else root
    paths = [base]
    for relative in _memberships(proc, controller):
        child = base.joinpath(*relative.parts)
        while child != base:
            paths.append(child)
            child = child.parent
    return dict.fromkeys(paths)


def _remaining(limit_file, usage_file, *, v1=False):
    raw_limit = _read(limit_file)
    if raw_limit == '0':
        return 0
    limit = positive_int(raw_limit)
    if limit is None or v1 and limit >= 2 ** 60:
        return None  # "max", missing, or v1's essentially unlimited sentinel
    usage = _read(usage_file)
    if usage == '0':
        return limit
    count = positive_int(usage)
    # A known ceiling with unreadable usage cannot safely be treated as unused.
    return max(0, limit-count) if count is not None else 0


def available_memory_bytes(*, proc=None, cgroup=None, env=None):
    """Smallest observed budget: host MemAvailable, cgroups, or Slurm node cap."""
    proc = PROC if proc is None else Path(proc)
    cgroup = CGROUP if cgroup is None else Path(cgroup)
    env = os.environ if env is None else env
    limits = []
    host = re.search(r'^MemAvailable:[ \t]+(\d+)[ \t]+kB$', _read(proc/'meminfo'), re.M)
    if host:
        limits.append(int(host[1]) * 1024)
    for directory in _cgroup_paths(proc, cgroup, ''):
        value = _remaining(directory/'memory.max', directory/'memory.current')
        if value is not None:
            limits.append(value)
    for directory in _cgroup_paths(proc, cgroup, 'memory'):
        value = _remaining(directory/'memory.limit_in_bytes', directory/'memory.usage_in_bytes', v1=True)
        if value is not None:
            limits.append(value)
    allocation_mb = positive_int(env.get('SLURM_MEM_PER_NODE'))
    if allocation_mb is not None:
        limits.append(allocation_mb * MIB)
    return min(limits) if limits else None


def available_cpu_count(*, proc=None, cgroup=None):
    """Respect process affinity and common cgroup CPU quotas when observable."""
    proc = PROC if proc is None else Path(proc)
    cgroup = CGROUP if cgroup is None else Path(cgroup)
    counts = [os.cpu_count() or 1]
    if hasattr(os, 'sched_getaffinity'):
        try:
            counts.append(len(os.sched_getaffinity(0)) or 1)
        except OSError:
            pass
    for directory in _cgroup_paths(proc, cgroup, ''):
        fields = _read(directory/'cpu.max').split()
        if len(fields) == 2:
            quota, period = map(positive_int, fields)
            if quota and period:
                counts.append(max(1, quota//period))
    for directory in _cgroup_paths(proc, cgroup, 'cpu'):
        quota = positive_int(_read(directory/'cpu.cfs_quota_us'))
        period = positive_int(_read(directory/'cpu.cfs_period_us'))
        if quota and period:
            counts.append(max(1, quota//period))
    return min(counts)


def memory_safety_margin(site=None, env=None):
    env = os.environ if env is None else env
    raw = (site or {}).get('defaults', {}).get('mem_safety_margin_gb',
                                             env.get('CONFONMR_DEFAULT_MEM_MARGIN_GB', 4))
    try:
        margin = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('Memory safety margin must be a finite nonnegative number') from exc
    if not math.isfinite(margin) or margin < 0:
        raise ValueError('Memory safety margin must be a finite nonnegative number')
    return margin


def require_memory(cfg, site=None, *, env=None):
    available = available_memory_bytes(env=env)
    if available is None:
        if (PROC/'meminfo').exists():
            raise ValueError('Node available memory could not be verified')
        return  # Legacy Windows tests and non-Linux PBS hosts lack procfs.
    if available < (cfg['memory_gb'] + memory_safety_margin(site, env))*GIB:
        raise ValueError('Node available memory is below application memory plus safety margin')
