"""Scheduler command stubs and Bash wrapper smoke tests; no real Slurm connection."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock

import pytest

import runtime_resources as resources
import scheduler_common
import scheduler_slurm as slurm


ROOT = Path(__file__).resolve().parents[1]
BASE = {'type': 'slurm', 'partition': 'short', 'time': '3-00:00:00'}
JOB_CONFIG = {'cores': 8, 'memory_gb': 24}
WINDOW = ['--states=all']
Q = ['squeue', '--clusters=remote.site', '-h', '-j', '456', '-o', '%T', *WINDOW]
A = ['sacct', '--clusters=remote.site', '-j', '456', '--format=JobIDRaw,State%64', '--noheader', '-P']
FORMER_JOB = 'slurm_load_jobs error: Invalid job id specified\n'


def response(stdout='', *, code=0, stderr=''):
    return subprocess.CompletedProcess([], code, stdout, stderr)


@pytest.fixture
def backend():
    return slurm.SlurmBackend()


@pytest.fixture
def stub(monkeypatch):
    run = Mock(side_effect=AssertionError('Unexpected real scheduler call'))
    monkeypatch.setattr(scheduler_common.subprocess, 'run', run)
    return run


def test_submit_command_and_sample(backend):
    sample = json.loads((ROOT/'config/cluster.slurm.example.json').read_text(encoding='utf-8'))
    sample['scheduler'].update(partition='short', time='3-00:00:00', account='acct', qos='normal',
                               constraint='zen4|skylake', gres='gpu:1', use_scheduler_tmpdir=True,
                               extra_sbatch_args=['--clusters=remote.site', '--comment', 'case with spaces'])
    cmd = backend.build_submit_command(sample, JOB_CONFIG, '/frozen path/run_nmr.slurm',
                                       {'JOB_CONFIG': '/project path/job.json',
                                        'CANDIDATE_SUBSET': 'a:b', 'BATCH_TAG': 'b_123'})
    assert cmd == ['sbatch', '--clusters=remote.site', '--comment', 'case with spaces', '--parsable',
                   '--job-name=ConfoNMR', '--partition=short', '--time=3-00:00:00', '--nodes=1',
                   '--ntasks=1', '--cpus-per-task=8', '--mem=29G', '--account=acct', '--qos=normal',
                   '--constraint=zen4|skylake', '--gres=gpu:1',
                   '--export=ALL,JOB_CONFIG=/project path/job.json,CANDIDATE_SUBSET=a:b,BATCH_TAG=b_123,'
                   'CONFONMR_SLURM_USE_TMPDIR=1,CONFONMR_SLURM_KEEP_CLUSTER=1', '/frozen path/run_nmr.slurm']


@pytest.mark.parametrize(('overrides', 'margin', 'expected_mem'), [
    ({}, 1.5, '--mem=27G'), ({'mem_format': '{memory_gb}G'}, 4, '--mem=24G'),
    ({'mem_format': None}, 4, None), ({'mem_format': '32768M'}, 4, '--mem=32768M'),
])
def test_memory_on_default_custom_and_no_mem_sites(backend, overrides, margin, expected_mem):
    site = {'scheduler': {**BASE, **overrides}, 'defaults': {'mem_safety_margin_gb': margin}}
    cmd = backend.build_submit_command(site, JOB_CONFIG, '/run_nmr.slurm', {'JOB_CONFIG': '/job.json'})
    assert [arg for arg in cmd if arg.startswith('--mem=')] == ([expected_mem] if expected_mem else [])
    assert cmd[-2].endswith('CONFONMR_SLURM_USE_TMPDIR=0,CONFONMR_SLURM_KEEP_CLUSTER=0')


@pytest.mark.parametrize('invalid', [
    {'extra_sbatch_args': ['--account=safe\n--wrap=bad']}, {'extra_sbatch_args': ['\x00']},
    {'extra_sbatch_args': '--exclusive'}, {'use_scheduler_tmpdir': 'false'}, {'partition': 'CHANGE_ME'},
    {'time': '3-00:73:00'}, {'mem_format': '{memory_gb.__class__}'}, {'mem_format': '{foo}'},
    {'cpus_per_task_format': '{cores:.2f}'}, {'unknown': 'field'},
])
def test_invalid_config(backend, invalid):
    with pytest.raises(ValueError):
        backend.validate_config({**BASE, **invalid})


@pytest.mark.parametrize('extra', [
    ['--', '/other.sh'], [':'], ['--wrap=command'], ['--wr=command'], ['--array', '0-3'], ['-a0-3'],
    ['--nodes=2'], ['-vN2'], ['--ntasks=5'], ['-n5'], ['--ntasks-per-node=4'], ['--tasks-per-node=4'],
    ['--cpus-per-task=64'], ['-c64'], ['--export=NONE'], ['--export-file=path'], ['--parsable'],
    ['-w', 'node[1-2]'], ['--nodel=node[1-2]'], ['--nodelist=node1,node2'], ['--nodefile=file'],
    ['/other.sh'], ['--exclusive', '/other.sh'], ['--account', '--'], ['--comment'], ['-M'],
    ['-W'], ['-vW'], ['--wait'], ['--wait=1'], ['--wai'],
    ['--clusters='], ['-Mall'], ['--clusters=remote.site,'], ['--clusters=a,a'], ['-Ma', '--cluster=b'],
])
def test_extra_args_cannot_change_topology_identity_or_script(backend, extra):
    with pytest.raises(ValueError, match='extra_sbatch_args'):
        backend.validate_config({**BASE, 'extra_sbatch_args': extra})


@pytest.mark.parametrize('extra', [
    ['-M', 'remote.site'], ['-vMremote.site'], ['--cluster=remote.site'], ['--clusters', 'remote.site'],
])
def test_extra_args_keep_site_flags_and_route_explicit_clusters(backend, extra):
    extra = [*extra, '--exclusive', '--comment', 'a note', '--mail-type=FAIL', '--nodelist=node1', '-w', 'node1']
    site = {'scheduler': {**BASE, 'extra_sbatch_args': extra}}
    cmd = backend.build_submit_command(site, JOB_CONFIG, '/wrapper', {'JOB_CONFIG': '/job.json'})
    assert cmd[1:1+len(extra)] == extra
    assert cmd[-2].endswith('CONFONMR_SLURM_KEEP_CLUSTER=1')


def test_submit_does_not_accept_foreground_or_ambiguous_exports(backend):
    site = {'scheduler': BASE}
    with pytest.raises(ValueError, match='foreground'):
        backend.build_submit_command(site, JOB_CONFIG, '/wrapper', {}, foreground=True)
    for path in ('/bad,path/job.json', '/bad\npath/job.json'):
        with pytest.raises(ValueError):
            backend.build_submit_command(site, JOB_CONFIG, '/wrapper', {'JOB_CONFIG': path})


@pytest.mark.parametrize('job', ['456', '456;remote.site'])
def test_parsable_job_id_preserved(backend, job):
    assert backend.parse_job_id(job+'\n') == job


@pytest.mark.parametrize('out', ['', 'Submitted batch job 456', '456\n789', '456;all', '456;',
                                 '456;a,b', '0', '456;--wrong'])
def test_reject_nonparsable_submission_response(backend, out):
    with pytest.raises(ValueError):
        backend.parse_job_id(out)


@pytest.mark.parametrize(('code', 'state'), [
    ('PENDING', 'queued'), ('CONFIGURING', 'queued'), ('REQUEUE_HOLD', 'queued'),
    ('RUNNING', 'running'), ('COMPLETING', 'running'), ('STOPPED', 'running'),
    ('SUSPENDED', 'running'), ('FUTURE_STATUS', None), ('RUNNING\nCOMPLETED', None),
    ('CLUSTER: remote.site\nRUNNING', 'running'), ('CLUSTER: other.site\nRUNNING', None),
    ('CLUSTER: remote.site\nCLUSTER: remote.site\nRUNNING', None),
])
def test_live_federated_query_does_not_consult_history(stub, backend, code, state):
    stub.side_effect = [response(code+'\n')]
    assert backend.job_state('456;remote.site') == state
    assert [call.args[0] for call in stub.call_args_list] == [Q]


@pytest.mark.parametrize('live', [
    response(), response(code=1, stderr=FORMER_JOB),
    response('CLUSTER: remote.site\n'),
    response('CLUSTER: remote.site\n', code=1, stderr='squeue: '+FORMER_JOB),
    response(code=1, stderr='squeue: error: Invalid job id specified\n'),
])
@pytest.mark.parametrize(('history', 'state'), [
    ('456.batch|COMPLETED\n456|OUT_OF_MEMORY\n456.extern|COMPLETED\n', 'finished'),
    ('456|CANCELLED by 1000\n', 'finished'), ('456|RUNNING\n', 'running'),
    ('456|CANCELLED+\n', None), ('456.batch|FAILED\n456.extern|COMPLETED\n', None),
    ('456|COMPLETED\n456|RUNNING\n', None), ('999|COMPLETED\n', None),
    ('456|COMPLETED|extra\n', None), ('', None),
])
def test_history_requires_unique_exact_main_job_record(stub, backend, live, history, state):
    stub.side_effect = [live, response(history)]
    assert backend.job_state('456;remote.site') == state
    assert [call.args[0] for call in stub.call_args_list] == [Q, A]


@pytest.mark.parametrize('error', [
    FileNotFoundError('missing command'), PermissionError('denied'),
    subprocess.TimeoutExpired('slurm', 15), UnicodeDecodeError('ascii', b'\xff', 0, 1, 'invalid'),
    response('COMPLETED', code=1, stderr='Permission denied'),
    response(code=1, stderr=FORMER_JOB+'Cannot connect to Slurm controller'),
    response('unexpected stdout', code=1, stderr=FORMER_JOB),
    response('CLUSTER: other.site\n', code=1, stderr=FORMER_JOB),
    response(code=1, stderr='warning: '+FORMER_JOB),
    response('COMPLETED', stderr='Unable to contact slurm controller'),
])
@pytest.mark.parametrize('history', [False, True])
def test_query_failure_never_means_finished(stub, backend, error, history):
    stub.side_effect = [response(), error] if history else [error]
    assert backend.job_state('456;remote.site') is None
    assert stub.call_count == (2 if history else 1)


@pytest.mark.parametrize(('out', 'expected'), [
    ('', set()), ('123 PENDING\n124_[1-5,7%2] RUNNING\n567+0 SUSPENDED\n789 COMPLETED\n',
                 {'123', '124_[1-5,7%2]', '567+0'}),
    ('123 RUNNING\nwrong row\n', None), ('123 UNKNOWN\n', None),
    ('CLUSTER: remote.site\n123 RUNNING\n', None),
])
def test_active_listing_validates_each_row(stub, backend, monkeypatch, out, expected):
    monkeypatch.setattr(slurm.getpass, 'getuser', lambda: 'researcher')
    monkeypatch.setenv('SQUEUE_STATES', 'RUNNING')
    monkeypatch.setenv('SLURM_CLUSTERS', 'unrelated')
    monkeypatch.setenv('SLURM_CONF', '/site/slurm.conf')
    stub.side_effect = [response(out)]
    assert backend.active_user_jobs() == expected
    assert stub.call_args.args[0] == ['squeue', '-h', '-u', 'researcher', '-o', '%i %T', *WINDOW]
    env = stub.call_args.kwargs['env']
    assert 'SQUEUE_STATES' not in env and 'SLURM_CLUSTERS' not in env
    assert env['SLURM_CONF'] == '/site/slurm.conf'


@pytest.mark.parametrize(('extra', 'clusters'), [
    (['--clusters=remote.site'], ['remote.site']), (['--clusters', 'remote.site'], ['remote.site']),
    (['-M', 'remote.site'], ['remote.site']), (['-vMremote.site,other.site'], ['remote.site', 'other.site']),
])
def test_active_listing_uses_frozen_cluster_targets(stub, backend, monkeypatch, tmp_path, extra, clusters):
    frozen = tmp_path/'workflow/config/cluster.json'
    frozen.parent.mkdir(parents=True)
    frozen.write_text(json.dumps({'scheduler': {**BASE, 'extra_sbatch_args': extra}}), encoding='utf-8-sig')
    backend.site = {'scheduler': {**BASE, 'extra_sbatch_args': ['-Mwrong.site']}}
    monkeypatch.setattr(slurm.getpass, 'getuser', lambda: 'researcher')
    monkeypatch.setenv('SLURM_CLUSTERS', 'unrelated.site')
    stub.side_effect = [response('CLUSTER: remote.site\n456;remote.site RUNNING\n'),
                        response('CLUSTER: other.site\n456 PENDING\n')]
    assert backend.active_user_jobs({'project': tmp_path}) == {f'456;{name}' for name in clusters}
    assert [call.args[0] for call in stub.call_args_list] == [
        ['squeue', f'--clusters={name}', '-h', '-u', 'researcher', '-o', '%i %T', *WINDOW] for name in clusters
    ]
    assert all('SLURM_CLUSTERS' not in call.kwargs['env'] for call in stub.call_args_list)


@pytest.mark.parametrize('out', ['CLUSTER: other.site\n', 'CLUSTER: remote.site\n456;other.site RUNNING\n',
                                 'CLUSTER: remote.site\nCLUSTER: remote.site\n'])
def test_active_listing_rejects_inconsistent_cluster_evidence(stub, backend, monkeypatch, out):
    backend.site = {'scheduler': {**BASE, 'extra_sbatch_args': ['-Mremote.site']}}
    monkeypatch.setattr(slurm.getpass, 'getuser', lambda: 'researcher')
    stub.side_effect = [response(out)]
    assert backend.active_user_jobs() is None


def test_active_listing_requires_all_configured_targets_to_reply(stub, backend, monkeypatch):
    backend.site = {'scheduler': {**BASE, 'extra_sbatch_args': ['-Mremote.site,other.site']}}
    monkeypatch.setattr(slurm.getpass, 'getuser', lambda: 'researcher')
    stub.side_effect = [response('CLUSTER: remote.site\n'),
                        response(code=1, stderr='Connection refused')]
    assert backend.active_user_jobs() is None
    assert stub.call_count == 2


def test_active_listing_fails_closed_if_frozen_site_cannot_be_read(stub, backend, tmp_path):
    backend.site = {'scheduler': BASE}
    assert backend.active_user_jobs({'project': tmp_path}) is None
    stub.assert_not_called()


def test_cancel_targets_only_the_requested_job(stub, backend):
    assert backend.job_state('456;all') is None
    with pytest.raises(ValueError, match='作业号'):
        backend.cancel_job('456;all')
    stub.assert_not_called()
    stub.side_effect = [response(), response(code=1, stderr='Access denied')]
    backend.cancel_job('456;remote.site')
    with pytest.raises(ValueError, match='无法确认'):
        backend.cancel_job('456')
    assert [call.args[0] for call in stub.call_args_list] == [
        ['scancel', '--clusters=remote.site', '456'], ['scancel', '456'],
    ]


def test_runtime_context_never_uses_a_pbs_job_id(backend, monkeypatch):
    monkeypatch.setenv('PBS_JOBID', 'wrong.pbs')
    monkeypatch.setenv('CONFONMR_JOB_ID', 'stale')
    monkeypatch.setenv('SLURM_JOB_ID', '456')
    monkeypatch.setenv('SLURM_SUBMIT_DIR', '/submit')
    monkeypatch.setenv('SLURM_CLUSTER_NAME', 'remote.site')
    monkeypatch.setenv('CONFONMR_SLURM_KEEP_CLUSTER', '0')
    assert backend.current_runtime_context()['job_id'] == '456'
    monkeypatch.setenv('CONFONMR_SLURM_KEEP_CLUSTER', '1')
    context = backend.current_runtime_context()
    assert (context['scheduler'], context['job_id'], context['workdir']) == ('slurm', '456;remote.site', '/submit')
    monkeypatch.delenv('SLURM_JOB_ID')
    assert backend.current_runtime_context()['job_id'] is None


@pytest.fixture
def allocation(monkeypatch, tmp_path):
    monkeypatch.setattr(slurm, 'available_cpu_count', lambda: 8)
    monkeypatch.setattr(resources, 'PROC', tmp_path/'proc')
    monkeypatch.setattr(resources, 'CGROUP', tmp_path/'cgroup')
    monkeypatch.setenv('SLURM_JOB_NUM_NODES', '1')
    monkeypatch.delenv('SLURM_NNODES', raising=False)
    monkeypatch.setenv('SLURM_CPUS_PER_TASK', '8')
    monkeypatch.setenv('SLURM_NTASKS', '1')
    monkeypatch.setenv('SLURM_MEM_PER_NODE', str(29*1024))
    monkeypatch.delenv('SLURM_MEM_PER_CPU', raising=False)
    monkeypatch.delenv('CONFONMR_DEFAULT_MEM_MARGIN_GB', raising=False)


@pytest.mark.parametrize(('name', 'value', 'message'), [
    ('SLURM_JOB_NUM_NODES', '2', 'one allocated Slurm node'),
    ('SLURM_NNODES', '2', 'one allocated Slurm node'),
    ('SLURM_NTASKS', '2', 'one allocated Slurm node'),
    ('SLURM_CPUS_PER_TASK', '7', 'allocated Slurm CPUs'),
    ('SLURM_MEM_PER_NODE', str(24*1024), 'below application memory'),
    ('SLURM_MEM_PER_CPU', str(3*1024), 'below application memory'),
])
def test_allocation_rejects_cpu_node_and_memory_shortfalls(backend, allocation, monkeypatch, name, value, message):
    backend.check_allocation(JOB_CONFIG)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=message):
        backend.check_allocation(JOB_CONFIG)


@pytest.fixture
def bash():
    if os.name == 'nt' and (git := shutil.which('git')):
        bin_path = Path(git).parent.parent/'usr/bin'
        for candidate in (bin_path/'bash.exe', bin_path/'sh.exe'):
            if candidate.is_file():
                return str(candidate)
    if executable := shutil.which('bash'):
        return executable
    pytest.skip('Slurm wrapper smoke requires a Bash-compatible interpreter')


@pytest.mark.parametrize(('opt_in', 'path_type', 'routed', 'native_id', 'expected_id'), [
    ('1', 'directory', '1', '456', '456;remote.site'), ('0', 'directory', '0', '456', '456'),
    ('1', 'missing', '0', '456', '456'), ('1', 'regular_file', '0', '456', '456'),
    ('1', 'unset', '0', '456', '456'), ('1', 'directory', '1', '', None),
])
def test_wrapper_normalizes_environment_and_opts_into_real_scratch_only(
        tmp_path, bash, opt_in, path_type, routed, native_id, expected_id):
    workflow = tmp_path/'workflow frozen'
    workflow.mkdir()
    wrapper = workflow/'run_nmr.slurm'
    literal = "readonly WORKFLOW_HOME='__PROJECT_WORKFLOW__'"
    original = (ROOT/'run_nmr.slurm').read_bytes()
    assert b'\r' not in original and original.count(literal.encode()) == 1
    wrapper.write_text(original.decode().replace(literal, f"readonly WORKFLOW_HOME='{workflow.as_posix()}'"),
                       encoding='utf-8', newline='\n')
    (workflow/'run_nmr_core.sh').write_text(
        'printf "%s\\n" "$CONFONMR_SCHEDULER" "$CONFONMR_JOB_ID" "$CONFONMR_WORKDIR" "${CONFONMR_SCRATCH_DIR-unset}"\n',
        encoding='utf-8', newline='\n')
    scratch = tmp_path/'node local scratch'
    if path_type == 'directory':
        scratch.mkdir()
    elif path_type == 'regular_file':
        scratch.touch()
    env = dict(os.environ, PBS_JOBID='wrong.pbs', PBS_O_WORKDIR='/wrong-pbs-workdir',
               CONFONMR_SCHEDULER='pbs', CONFONMR_JOB_ID='stale', CONFONMR_WORKDIR='/wrong-workdir',
               CONFONMR_SCRATCH_DIR='/wrong-scratch', CONFONMR_SLURM_USE_TMPDIR=opt_in,
               CONFONMR_SLURM_KEEP_CLUSTER=routed, SLURM_CLUSTER_NAME='remote.site',
               SLURM_JOB_ID=native_id, SLURM_SUBMIT_DIR=tmp_path.as_posix(),
               JOB_CONFIG=(tmp_path/'job.json').as_posix())
    env.pop('SLURM_TMPDIR', None)
    if path_type != 'unset':
        env['SLURM_TMPDIR'] = scratch.as_posix()
    run = subprocess.run([bash, wrapper.as_posix()], cwd=tmp_path, env=env,
                         text=True, capture_output=True, timeout=15)
    if expected_id is None:
        assert run.returncode and 'A Slurm allocation is required' in run.stderr
    else:
        assert run.returncode == 0, run.stderr
        expected_scratch = scratch.as_posix() if opt_in == '1' and path_type == 'directory' else 'unset'
        assert run.stdout.splitlines() == ['slurm', expected_id, tmp_path.as_posix(), expected_scratch]
