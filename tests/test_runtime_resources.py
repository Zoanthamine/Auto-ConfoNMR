"""Effective resources under host, scheduler and Linux cgroup constraints."""

import pytest

import runtime_resources as limits
import scheduler_backend as scheduler


def write(root, name, text):
    path = root/name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(text), encoding='ascii')


def test_nested_v2_uses_smallest_remaining_budget(tmp_path):
    proc = tmp_path/'proc'
    cgroup = tmp_path/'cgroup'
    write(proc, 'meminfo', 'MemAvailable:\t 67108864 kB\n')
    write(proc, 'self/cgroup', '0::/slurm/job/batch\n')
    write(cgroup, 'memory.max', 'max')
    write(cgroup, 'slurm/memory.max', 64*limits.GIB)
    write(cgroup, 'slurm/memory.current', 56*limits.GIB)
    write(cgroup, 'slurm/job/memory.max', 15*limits.GIB)
    write(cgroup, 'slurm/job/memory.current', 3*limits.GIB)
    write(cgroup, 'slurm/job/batch/memory.max', 'max')
    assert limits.available_memory_bytes(proc=proc, cgroup=cgroup, env={}) == 8*limits.GIB
    assert limits.available_memory_bytes(proc=proc, cgroup=cgroup, env={'SLURM_MEM_PER_NODE': '4096'}) == 4*limits.GIB
    write(cgroup, 'slurm/memory.current', 'unreadable')
    assert limits.available_memory_bytes(proc=proc, cgroup=cgroup, env={}) == 0


def test_v1_ignores_unlimited_sentinel_but_counts_exhaustion(tmp_path):
    proc = tmp_path/'proc'
    cgroup = tmp_path/'cgroup'
    write(proc, 'meminfo', 'MemAvailable: 33554432 kB\n')
    write(proc, 'self/cgroup', '7:memory:/container\n')
    write(cgroup, 'memory/memory.limit_in_bytes', 9223372036854771712)
    write(cgroup, 'memory/memory.usage_in_bytes', 0)
    assert limits.available_memory_bytes(proc=proc, cgroup=cgroup, env={}) == 32*limits.GIB
    write(cgroup, 'memory/container/memory.limit_in_bytes', 6*limits.GIB)
    write(cgroup, 'memory/container/memory.usage_in_bytes', 2*limits.GIB)
    assert limits.available_memory_bytes(proc=proc, cgroup=cgroup, env={}) == 4*limits.GIB
    write(cgroup, 'memory/container/memory.usage_in_bytes', 6*limits.GIB)
    assert limits.available_memory_bytes(proc=proc, cgroup=cgroup, env={}) == 0


def test_effective_cpu_respects_nested_quota(tmp_path, monkeypatch):
    proc = tmp_path/'proc'; cgroup = tmp_path/'cgroup'
    write(proc, 'self/cgroup', '0::/bounded/task\n')
    write(cgroup, 'cpu.max', 'max 100000')
    write(cgroup, 'bounded/cpu.max', '230000 100000')
    monkeypatch.setattr(limits.os, 'cpu_count', lambda: 16)
    monkeypatch.setattr(limits.os, 'sched_getaffinity', lambda _: set(range(6)), raising=False)
    assert limits.available_cpu_count(proc=proc, cgroup=cgroup) == 2


def test_pbs_single_row_allocation_still_requires_one_node_and_memory(tmp_path, monkeypatch):
    proc = tmp_path/'proc'; cgroup = tmp_path/'cgroup'
    write(proc, 'meminfo', 'MemAvailable: 10485760 kB\n')
    nodefile = tmp_path/'nodefile'
    nodefile.write_text('single-node\n', encoding='ascii')
    monkeypatch.setattr(limits, 'PROC', proc)
    monkeypatch.setattr(limits, 'CGROUP', cgroup)
    monkeypatch.setenv('PBS_NODEFILE', str(nodefile))
    monkeypatch.setenv('NCPUS', '8')
    monkeypatch.setenv('PBS_NCPUS', 'bad')
    monkeypatch.delenv('SLURM_MEM_PER_NODE', raising=False)
    monkeypatch.delenv('CONFONMR_DEFAULT_MEM_MARGIN_GB', raising=False)
    backend = scheduler.PBSBackend()
    cfg = {'cores': 8, 'memory_gb': 8}
    with pytest.raises(ValueError, match='safety margin'):
        backend.check_allocation(cfg)
    backend.check_allocation(cfg, {'defaults': {'mem_safety_margin_gb': 2}})
    nodefile.write_text('first\nsecond\n', encoding='ascii')
    with pytest.raises(ValueError, match='CPU slots'):
        backend.check_allocation(cfg)
