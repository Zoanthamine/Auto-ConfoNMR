"""Runtime portability with synthetic allocations and no scientific executables."""
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

import nmrflow as nf
import project_console as pc
import runtime_environment as env_runtime
import runtime_resources as resources
import scheduler_backend as sb


@pytest.fixture
def no_allocation(monkeypatch):
    for key in ('CONFONMR_SCHEDULER', 'CONFONMR_JOB_ID', 'PBS_JOBID', 'NCPUS',
                'PBS_NCPUS', 'SLURM_JOB_ID', 'SLURM_MEM_PER_NODE', 'CONFONMR_DEFAULT_MEM_MARGIN_GB'):
        monkeypatch.delenv(key, raising=False)


def test_run_validates_real_pbs_allocation_even_with_manual_opt_in(monkeypatch, tmp_path, no_allocation):
    nodes = tmp_path/'nodefile'
    nodes.write_text('node1\n', encoding='utf-8')
    monkeypatch.setenv('PBS_JOBID', 'mock-allocation')
    monkeypatch.setenv('PBS_NODEFILE', str(nodes))
    monkeypatch.setenv('NCPUS', '8')
    monkeypatch.setenv('CONFONMR_DEFAULT_MEM_MARGIN_GB', '2')
    proc, cgroup = tmp_path/'proc', tmp_path/'cgroup'
    proc.mkdir()
    (proc/'meminfo').write_text('MemAvailable: 67108864 kB\n', encoding='ascii')
    cgroup.mkdir()
    (cgroup/'memory.max').write_text(str(10*resources.GIB), encoding='ascii')
    (cgroup/'memory.current').write_text(str(resources.GIB), encoding='ascii')
    monkeypatch.setattr(resources, 'PROC', proc)
    monkeypatch.setattr(resources, 'CGROUP', cgroup)
    run = Mock()
    monkeypatch.setattr(nf, 'run_candidate', run)
    cfg = {'cores': 8, 'memory_gb': 8, 'allow_local_compute': True, 'candidates': [{'id': 'A'}]}
    with pytest.raises(ValueError, match='memory.*safety margin'):
        nf.execute('run', cfg, tmp_path/'out', tmp_path, candidate_id='A')
    run.assert_not_called()
    cfg['memory_gb'] = 7
    nf.execute('run', cfg, tmp_path/'out', tmp_path, candidate_id='A')
    run.assert_called_once()


def test_manual_opt_in_and_actual_allocation_have_different_auto_post(monkeypatch, tmp_path, no_allocation):
    cfg = {'allow_local_compute': True, 'output': 'output', 'candidates': [{'id': 'A', 'input': 'A.xyz'}]}
    config = tmp_path/'job.json'
    config.write_text(json.dumps(cfg), encoding='utf-8')
    (tmp_path/'project.ini').touch()
    monkeypatch.setattr(nf.sys, 'argv', ['nmrflow.py', 'run', str(config)])
    monkeypatch.setattr(nf, 'validate_config', Mock())
    execute, auto_post = Mock(), Mock()
    monkeypatch.setattr(nf, 'execute', execute)
    monkeypatch.setattr(pc, 'automatic_post', auto_post)
    nf.main()
    assert execute.call_args.kwargs['project_post'] is False
    auto_post.assert_not_called()

    class MockScheduler(sb.SchedulerBackend):
        name = 'mock'

    monkeypatch.setitem(sb.BACKEND_REGISTRY, 'mock', MockScheduler)
    monkeypatch.setenv('CONFONMR_SCHEDULER', 'mock')
    monkeypatch.setenv('CONFONMR_JOB_ID', 'mock-id')
    nf.main()
    assert execute.call_args.kwargs['project_post'] is True
    auto_post.assert_called_once()


def test_process_stat_handles_spaces_and_right_parentheses_and_pid_reuse(monkeypatch):
    pid = 123
    stat = f'{pid} (helper ) with spaces (and brackets)) S ' + '0 '*18 + '456 0 0\n'
    with monkeypatch.context() as m:
        m.setattr(nf.sys, 'platform', 'linux')
        m.setattr(Path, 'read_text', Mock(return_value=stat))
        assert nf._linux_start_ticks(pid) == 456
    owner = {'pid': pid, 'host': nf.socket.gethostname(), 'start_ticks': 456}
    with monkeypatch.context() as m:
        m.setattr(nf.os, 'name', 'posix')
        m.setattr(nf.os, 'kill', Mock())
        probe = Mock(side_effect=[456, 789, None])
        m.setattr(nf, '_linux_start_ticks', probe)
        assert nf.guard_is_stale(owner) is False
        assert nf.guard_is_stale(owner) is True
        assert nf.guard_is_stale(owner) is False


def test_same_host_unreadable_pid_needs_ticks_or_scheduler_evidence(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(nf.os, 'name', 'posix')
        m.setattr(nf.os, 'kill', Mock(side_effect=PermissionError()))
        m.setattr(nf, '_linux_start_ticks', Mock(side_effect=[789, None, None]))
        scheduler = Mock(side_effect=[None, 'finished'])
        m.setattr(nf, '_pbs_job_state', scheduler)
        owner = {'pid': 123, 'host': nf.socket.gethostname(), 'start_ticks': 456,
                 'pbs_job_id': '123.pbs.example'}
        assert nf.guard_is_stale(owner) is True
        scheduler.assert_not_called()
        assert nf.guard_is_stale(owner) is False
        assert nf.guard_is_stale(owner) is True


def test_legacy_and_new_guards_keep_unknown_or_failed_queries(monkeypatch):
    legacy = {'pid': 123, 'host': 'remote-node', 'pbs_job_id': '123.pbs.example'}
    probe = Mock(side_effect=[None, subprocess.TimeoutExpired('qstat', 5), 'finished', 'finished'])
    monkeypatch.setattr(nf, '_pbs_job_state', probe)
    assert nf.guard_is_stale(legacy) is False
    assert nf.guard_is_stale(legacy) is False
    assert nf.guard_is_stale(legacy) is True
    assert nf.guard_is_stale(dict(legacy, scheduler='pbs', job_id='456.pbs.example')) is True
    assert [call.args[0] for call in probe.call_args_list] == [legacy['pbs_job_id']]*3 + ['456.pbs.example']

    adapter = Mock()
    adapter.job_state.side_effect = [PermissionError(), 'finished']
    monkeypatch.setattr(nf, 'get_backend', Mock(return_value=adapter))
    owner = dict(legacy, scheduler='mock', job_id='123;federation', start_ticks=456)
    assert nf.guard_is_stale(owner) is False
    assert nf.guard_is_stale(owner) is True
    adapter.job_state.assert_called_with('123;federation', meta=owner)


def test_local_lock_uses_project_registration_even_with_same_hostname(tmp_path, monkeypatch):
    backend = Mock()
    backend.job_state.side_effect = [None, 'finished']
    monkeypatch.setattr(nf, 'get_backend', Mock(return_value=backend))
    plain_pid_probe = Mock(return_value=False)
    monkeypatch.setattr(nf, '_process_alive', plain_pid_probe)
    owner = {'pid': 456, 'host': nf.socket.gethostname(), 'scheduler': 'local',
             'job_id': 'local_123_20261220210000', 'workdir': str(tmp_path)}
    assert nf.guard_is_stale(owner) is False
    assert nf.guard_is_stale(owner) is True
    backend.job_state.assert_called_with(owner['job_id'], {'project': str(tmp_path)})
    plain_pid_probe.assert_not_called()


def test_lock_records_new_identity_and_retains_legacy_pbs_key(monkeypatch, tmp_path, no_allocation):
    monkeypatch.setenv('PBS_JOBID', '123.pbs.example')
    monkeypatch.setattr(nf, '_linux_start_ticks', Mock(return_value=456))
    with nf.output_lock(tmp_path):
        owner = json.loads((tmp_path/'.workflow.guard/owner.json').read_text(encoding='utf-8'))
        assert owner['start_ticks'] == 456
        assert owner['scheduler'] == 'pbs'
        assert owner['job_id'] == owner['pbs_job_id'] == '123.pbs.example'


def test_orca_auto_resolves_commands_and_preserves_inherited_environment(monkeypatch, tmp_path):
    mpi = tmp_path/'mpi'
    lib = mpi/'lib64'
    lib.mkdir(parents=True)
    orca, mpirun = tmp_path/'orca/bin/orca', mpi/'bin/mpirun'
    for executable in (orca, mpirun):
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.touch()
    command = {'orca': str(orca), 'mpirun': str(mpirun)}
    which = Mock(side_effect=lambda name, *, path: command.get(name))
    monkeypatch.setattr(env_runtime.shutil, 'which', which)
    monkeypatch.setattr(nf, 'ROOT', tmp_path)
    monkeypatch.setenv('PATH', 'site-bin')
    monkeypatch.setenv('LD_LIBRARY_PATH', 'site-lib')
    monkeypatch.setenv('OMPI_MCA_btl', '^tcp')
    cfg = {'software': {'orca': 'orca', 'openmpi': 'auto'}}
    env = nf._orca_env(cfg)
    assert env['PATH'].split(os.pathsep) == [mpirun.parent.as_posix(), orca.parent.as_posix(), 'site-bin']
    assert env['LD_LIBRARY_PATH'].split(os.pathsep) == [lib.as_posix(), orca.parent.as_posix(), 'site-lib']
    inherit_key = 'OMPI_MCA_BTL' if os.name == 'nt' else 'OMPI_MCA_btl'
    assert env[inherit_key] == '^tcp'
    assert env['OMP_NUM_THREADS'] == '1'
    assert all(call.kwargs['path'] == 'site-bin' for call in which.call_args_list)

    site = tmp_path/'config/cluster.json'
    site.parent.mkdir()
    site.write_text('{"orca_mpi_env":{"OMPI_MCA_btl":"self,vader,tcp"}}', encoding='utf-8')
    run = Mock()
    monkeypatch.setattr(nf, 'command', run)
    nf._run_orca(cfg, Path('test.inp'), tmp_path, tmp_path/'test.log')
    assert run.call_args.args[0] == [str(orca.resolve()), 'test.inp']
    assert run.call_args.kwargs['env']['OMPI_MCA_btl'] == 'self,vader,tcp'
    assert cfg == {'software': {'orca': 'orca', 'openmpi': 'auto'}}


def test_check_accepts_orca_command_and_auto_mpi_without_launching_compute(monkeypatch, tmp_path):
    cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
    isostat = nf.ROOT/'resources/isostat'
    exists = Path.exists
    monkeypatch.setattr(Path, 'exists', lambda path: path == isostat or exists(path))
    executable = Path(nf.sys.executable)
    cfg['software'] = dict.fromkeys(cfg['software'], str(executable))
    cfg['software'].update(orca='orca', openmpi='auto')
    cfg['candidates'] = [{'id': 'A', 'input': 'A.xyz'}]
    (tmp_path/'A.xyz').write_text('2\n-40.0\nH 0 0 0\nH 0 0 0.74\n', encoding='utf-8')
    config = tmp_path/'job.json'
    config.write_text(json.dumps(cfg), encoding='utf-8')
    monkeypatch.setattr(nf.sys, 'argv', ['nmrflow.py', 'check', str(config)])
    monkeypatch.setattr(nf, 'validate_input_structure', Mock(return_value=['H']))
    monkeypatch.setattr(nf, 'module_preflight', Mock())
    found = {'orca': str(executable), 'mpirun': str(executable)}
    monkeypatch.setattr(env_runtime.shutil, 'which', lambda name, *, path: found.get(name))
    command = Mock()
    monkeypatch.setattr(nf, 'command', command)
    nf.main()
    del found['mpirun']
    with pytest.raises(ValueError, match='openmpi=auto requires mpirun'):
        nf.main()
    cfg['software']['openmpi'] = str(tmp_path/'mpi')
    config.write_text(json.dumps(cfg), encoding='utf-8')
    with pytest.raises(ValueError, match='configured OpenMPI requires executable bin/mpirun'):
        nf.main()
    command.assert_not_called()


def test_standard_mpi_prefix_does_not_shadow_site_library_path(monkeypatch):
    monkeypatch.setattr(env_runtime.shutil, 'which', lambda name, *, path: '/usr/bin/mpirun')
    monkeypatch.setattr(env_runtime.Path, 'resolve', lambda path: path)
    monkeypatch.setattr(env_runtime.Path, 'is_dir', lambda path: True)
    runtime = env_runtime.orca_runtime({'openmpi': 'auto'},
                                       environ={'PATH': '/usr/bin', 'LD_LIBRARY_PATH': 'site-lib'})
    assert runtime.library_dirs == ()
    assert runtime.env['LD_LIBRARY_PATH'] == 'site-lib'


def test_gaussian_scratch_is_private_and_cleaned_but_legacy_directory_is_retained(monkeypatch, tmp_path):
    root, stage = tmp_path/'scratch-root', tmp_path/'stage'
    root.mkdir()
    stage.mkdir()
    sibling = root/'another-job'
    sibling.mkdir()
    monkeypatch.setenv('CONFONMR_SCRATCH_DIR', str(root))
    with pytest.raises(RuntimeError, match='fake failure'):
        with nf._gaussian_scratch(stage) as first, nf._gaussian_scratch(stage) as second:
            assert first.parent == second.parent == root
            assert first != second
            (first/'Gau.tmp').touch()
            raise RuntimeError('fake failure')
    assert list(root.iterdir()) == [sibling]
    assert not (stage/'scratch').exists()
    monkeypatch.delenv('CONFONMR_SCRATCH_DIR')
    with nf._gaussian_scratch(stage) as scratch:
        assert scratch == stage/'scratch'
    assert scratch.is_dir()


def test_quantum_passes_private_gaussian_scratch_to_child_and_cleans_after_failure(monkeypatch, tmp_path):
    cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
    root = tmp_path/'scratch-root'
    root.mkdir()
    monkeypatch.setenv('CONFONMR_SCRATCH_DIR', str(root))

    def fail(argv, directory, log, *, env, stdin):
        scratch = Path(env['GAUSS_SCRDIR'])
        assert scratch.is_dir() and scratch.parent == root
        (scratch/'Gau.tmp').touch()
        raise ValueError('fake Gaussian failure')

    monkeypatch.setattr(nf, 'command', fail)
    stage = tmp_path/'stage'
    with pytest.raises(ValueError, match='fake Gaussian failure'):
        nf.quantum(nf.ROOT/'resources/03_tem1.gjf', [['H', 0, 0, 0]], cfg, stage, 'opt')
    assert not list(root.iterdir())
    assert not (stage/'receipt.json').exists()
