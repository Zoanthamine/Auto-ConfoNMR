"""PBS status evidence as consumed by the legacy workflow lock."""
import subprocess
from unittest.mock import Mock

import pytest

import nmrflow as nf
import scheduler_backend as sb


def test_history_can_show_that_an_unknown_live_job_is_still_running(monkeypatch):
    job = '123.pbs.hpc.edu.cn'
    unknown = subprocess.CompletedProcess([], 153, '', f'qstat: Unknown Job Id {job}\n')
    running = subprocess.CompletedProcess([], 0, f'Job Id: {job}\n    job_state = R\n', '')
    run = Mock(side_effect=[unknown, running])
    monkeypatch.setattr(nf.shutil, 'which', lambda _: '/usr/bin/qstat')
    monkeypatch.setattr(nf.subprocess, 'run', run)
    monkeypatch.delenv('PBS_SERVER', raising=False)

    owner = {'pid': 123, 'host': 'another-host', 'pbs_job_id': job}
    assert nf.guard_is_stale(owner) is False
    assert [call.args[0][1:] for call in run.call_args_list] == [['-f', job], ['-xf', job]]
    assert all(call.kwargs['env']['PBS_SERVER'] == 'pbs.hpc.edu.cn' for call in run.call_args_list)


JOB = '123.pbs.hpc.edu.cn'
ABSENT = subprocess.CompletedProcess([], 153, '', f'qstat: Unknown Job Id {JOB}\n')


def pbs_state(code):
    return subprocess.CompletedProcess([], 0, f'Job Id: {JOB}\n    job_state = {code}\n', '')


@pytest.mark.parametrize(('response', 'expected'), [
    (pbs_state('Q'), 'queued'), (pbs_state('H'), 'queued'), (pbs_state('E'), 'running'),
    (pbs_state('C'), 'finished'), (pbs_state('F'), 'finished'), (pbs_state('X'), 'finished'),
    (pbs_state('Y'), None), (subprocess.CompletedProcess([], 0, 'unrecognized output', ''), None),
    (subprocess.CompletedProcess([], 1, 'job_state = F\n', 'Unauthorized'), None),
    (subprocess.CompletedProcess([], 1, ABSENT.stderr, 'Connection refused'), None),
    (subprocess.CompletedProcess([], 153, '', 'qstat: Unknown Job Id 456'), None),
    (subprocess.CompletedProcess([], 0, 'Job Id: 456.pbs.hpc.edu.cn\njob_state = F\n', ''), None),
    (subprocess.CompletedProcess([], 0, 'Job Id: 456 invalid\njob_state = F\n', ''), None),
    (subprocess.CompletedProcess([], 0, 'job_state = F\njob_state = R (running)\n', ''), None),
    (subprocess.CompletedProcess([], 0, 'qstat: Permission denied\njob_state = F\n', ''), None),
    (PermissionError('denied'), None), (FileNotFoundError('qstat'), None),
    (subprocess.TimeoutExpired('qstat', 15), None),
])
def test_live_query_requires_parseable_scheduler_evidence(monkeypatch, response, expected):
    run = Mock(side_effect=[response])
    monkeypatch.setattr(sb.shutil, 'which', lambda _: 'qstat')
    monkeypatch.setattr(sb.subprocess, 'run', run)
    assert sb.PBSBackend().job_state(JOB) == expected
    assert run.call_count == 1


@pytest.mark.parametrize(('history', 'expected'), [
    (pbs_state('X'), 'finished'), (ABSENT, 'finished'),
    (subprocess.CompletedProcess([], 1, '', "qstat: invalid option -- 'x'"), 'finished'),
    (subprocess.CompletedProcess([], 1, '', 'qstat: Job History is not enabled'), 'finished'),
    (subprocess.CompletedProcess([], 0, '<?xml version="1.0"?><Data/>', ''), 'finished'),
    (subprocess.CompletedProcess([], 0, '<Data><Job/></Data>', ''), None),
    (subprocess.CompletedProcess([], 1, '', 'qstat: Job History is not enabled\nUnauthorized'), None),
    (subprocess.CompletedProcess([], 1, '', 'cannot connect to server'), None),
    (subprocess.TimeoutExpired('qstat', 15), None),
])
def test_history_fallback_distinguishes_finished_from_unverifiable(monkeypatch, history, expected):
    run = Mock(side_effect=[ABSENT, history])
    monkeypatch.setattr(sb.shutil, 'which', lambda _: 'qstat')
    monkeypatch.setattr(sb.subprocess, 'run', run)
    assert sb.PBSBackend().job_state(JOB) == expected
    assert run.call_args.args[0] == ['qstat', '-xf', JOB]


@pytest.mark.parametrize(('paths', 'expected'), [
    ({'/opt/pbs/bin/qstat', '/opt/gridview/pbs/dispatcher/bin/qstat'}, '/opt/pbs/bin/qstat'),
    ({'/opt/gridview/pbs/dispatcher/bin/qstat'}, '/opt/gridview/pbs/dispatcher/bin/qstat'),
    (set(), None),
])
def test_discovery_falls_back_to_installed_pbs_commands(monkeypatch, paths, expected):
    run = Mock(return_value=pbs_state('R'))
    monkeypatch.setenv('PBS_SERVER', 'site-default')
    monkeypatch.setattr(sb.shutil, 'which', lambda _: None)
    with monkeypatch.context() as m:
        m.setattr(sb.Path, 'is_file', lambda path: path.as_posix() in paths)
        m.setattr(sb.os, 'access', lambda path, mode: path in paths and mode == sb.os.X_OK)
        m.setattr(sb.subprocess, 'run', run)
        actual = sb.PBSBackend().job_state(JOB)
    if expected is None:
        assert actual is None
        run.assert_not_called()
    else:
        assert actual == 'running'
        assert run.call_args.args[0] == [expected, '-f', JOB]
        assert run.call_args.kwargs['env']['PBS_SERVER'] == 'site-default'


def test_pbs_submission_retains_legacy_resources_and_full_job_id():
    scheduler = {'type': 'pbs', 'queue': 'short', 'walltime': '72:00:00',
                 'node_resource': 'select=1:ncpus={cores}:mem={memory_gb}gb',
                 'extra_qsub_args': ['-A', 'project']}
    site = {'scheduler': scheduler}
    backend = sb.get_backend(site)
    backend.validate_config(scheduler)
    assert backend.build_submit_command(site, {'cores': 8, 'memory_gb': 24},
                                        '/workflow/run_nmr.pbs', {'JOB_CONFIG': '/job.json'}) == [
        'qsub', '-q', 'short', '-l', 'select=1:ncpus=8:mem=24gb', '-l', 'walltime=72:00:00',
        '-A', 'project', '-v', 'JOB_CONFIG=/job.json', '/workflow/run_nmr.pbs',
    ]
    assert backend.parse_job_id(f'\n{JOB}\n') == JOB
    with pytest.raises(ValueError):
        backend.parse_job_id(f'{JOB}\n456.pbs.hpc.edu.cn\n')


def test_scheduler_resolution_prefers_allocation_then_site_and_frozen_project(monkeypatch, tmp_path):
    for key in ('CONFONMR_SCHEDULER', 'PBS_JOBID', 'SLURM_JOB_ID', 'CONFONMR_JOB_ID'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sb, 'ROOT', tmp_path/'template')
    config = tmp_path/'project'/'workflow'/'config'/'cluster.json'
    config.parent.mkdir(parents=True)
    config.write_text('{"scheduler":{"type":"local"}}', encoding='utf-8')
    project = config.parents[2]
    assert sb.resolve_scheduler_type(project) == 'local'
    assert sb.resolve_scheduler_type() == 'pbs'
    assert sb.resolve_scheduler_type(project, {'scheduler': {'type': 'pbs'}}) == 'pbs'
    assert sb.has_compute_allocation({}) is False
    monkeypatch.setenv('PBS_JOBID', JOB)
    assert sb.resolve_scheduler_type(project) == 'pbs'
    assert sb.has_compute_allocation({}) is True
    monkeypatch.setenv('CONFONMR_SCHEDULER', 'not-registered')
    assert sb.resolve_scheduler_type(project) == 'not-registered'
    assert sb.has_compute_allocation({}) is False
    assert sb.has_compute_allocation({'allow_local_compute': True}) is True


def test_queue_listing_reports_job_ids_but_rejects_garbage(monkeypatch):
    listing = '\n'.join(['pbs.host:', "                             Req'd Req'd Elap",
                         'Job ID Username Queue Jobname S Time', '------ -------- ----- ---- - ----',
                         '123.pbs.host user work NMR R 00:02', '456.pbs.host user work NMR F 00:01'])
    valid = subprocess.CompletedProcess([], 0, listing, '')
    invalid = subprocess.CompletedProcess([], 0, 'unrecognized output', '')
    run = Mock(side_effect=[valid, invalid, invalid])
    monkeypatch.setattr(sb.shutil, 'which', lambda _: 'qstat')
    monkeypatch.setattr(sb.subprocess, 'run', run)
    backend = sb.PBSBackend()
    assert backend.active_user_jobs() == {'123.pbs.host'}
    assert backend.active_user_jobs() is None
    assert backend.verify_queue() is False


def test_describe_queue_preserves_observation_only_fields(monkeypatch):
    output = subprocess.CompletedProcess([], 0, f'Job Id: {JOB}\n    job_state = X\n'
                                         '    Exit_status = 42\n    Variable_List = secret\n', '')
    monkeypatch.setattr(sb.shutil, 'which', lambda _: 'qstat')
    monkeypatch.setattr(sb.subprocess, 'run', Mock(return_value=output))
    status = sb.PBSBackend().describe_queue(JOB)
    assert f'队列作业：{JOB}' in status and 'job_state = X' in status and 'Exit_status = 42' in status
    assert 'secret' not in status
