"""Project-facing scheduler integration, without making real submissions."""
import json
import shlex
import subprocess
import sys

import pytest

import progress_status as progress
import project_console as pc
from scheduler_backend import BACKEND_REGISTRY, SchedulerBackend

from test_v4_sampling import STUDIO_PDB, studio_workflow  # noqa: F401


def test_prepare_freezes_only_job_resource_defaults_and_quotes_wrappers(tmp_path, studio_workflow):
    site_file = studio_workflow/'config/cluster.json'
    site = json.loads(site_file.read_text(encoding='utf-8'))
    site['defaults'] = {'cores': 6, 'memory_gb': 24, 'orca_maxcore_mb': 1500,
                        'mem_safety_margin_gb': 2}
    site_file.write_text(json.dumps(site), encoding='utf-8')
    metadata = studio_workflow/'.local_jobs'
    metadata.mkdir(exist_ok=True)
    (metadata/'local_fixture.json').write_text('{}', encoding='utf-8')
    (studio_workflow/'.submission_uncertain.json').write_text('{}', encoding='utf-8')
    for name in ('run_nmr.slurm', 'run_nmr.local.sh'):
        (studio_workflow/name).write_text("#!/bin/bash\nreadonly WORKFLOW_HOME='__PROJECT_WORKFLOW__'\n",
                                          encoding='utf-8')
    structure = tmp_path/'input.pdb'
    structure.write_text(STUDIO_PDB, encoding='utf-8')
    project = tmp_path/"P's $data"

    pc.prepare(project, [structure])

    job = json.loads((project/'job.json').read_text(encoding='utf-8'))
    assert (job['cores'], job['memory_gb'], job['orca_maxcore_mb']) == (6, 24, 1500)
    assert 'mem_safety_margin_gb' not in job
    cfg = (project/'project.ini').read_text(encoding='utf-8')
    assert all(value in cfg for value in ('cores = 6', 'memory_gb = 24', 'orca_maxcore_mb = 1500'))
    wf = project/'workflow'
    assert not (wf/'.local_jobs').exists()
    assert not (wf/'.submission_uncertain.json').exists()
    manifest = json.loads((project/'程序版本SHA256.json').read_text(encoding='utf-8'))
    assert not any('.local_jobs' in name for name in manifest)
    for name in ('run_nmr.pbs', 'run_nmr.slurm', 'run_nmr.local.sh'):
        wrapper = wf/name
        assert b'\r\n' not in wrapper.read_bytes()
        line, = [line for line in wrapper.read_text(encoding='utf-8').splitlines()
                 if line.startswith('readonly WORKFLOW_HOME=')]
        assert shlex.split(line) == ['readonly', f'WORKFLOW_HOME={wf}']
    site['defaults']['cores'] = 9
    site_file.write_text(json.dumps(site), encoding='utf-8')
    _, frozen, _ = pc.sync(project, write=False)
    assert frozen['cores'] == 6


@pytest.mark.parametrize(('query', 'message'), [
    (subprocess.CompletedProcess([], 0, 'job_state = E\n', ''), '已有作业活动中'),
    (subprocess.CompletedProcess([], 0, 'job_state = U\n', ''), '无法确认旧作业状态'),
    (subprocess.CompletedProcess([], 0, 'unparseable', ''), '无法确认旧作业状态'),
    (subprocess.CompletedProcess([], 1, '', 'permission denied: Unknown Job'), '无法确认旧作业状态'),
])
def test_submitting_queries_legacy_ledger_before_mutating_job(tmp_path, monkeypatch, query, message):
    wf = tmp_path/'workflow'
    (wf/'config').mkdir(parents=True)
    (wf/'config/cluster.json').write_text('{"scheduler":{"type":"pbs"}}', encoding='utf-8')
    (wf/'submissions.tsv').write_text('date\t17.example.com\t/job.json\n', encoding='utf-8')
    job = tmp_path/'job.json'
    job.write_text('{"cores": 8}\n', encoding='utf-8')
    monkeypatch.setenv('CONFONMR_SCHEDULER', 'different-backend')
    calls = []

    def scheduler_gateway(command, **kwargs):
        calls.append(command)
        if command[1] == '-u':
            return subprocess.CompletedProcess(command, 0, '', '')
        assert command[1:] == ['-f', '17.example.com']
        return query

    monkeypatch.setattr(pc.subprocess, 'run', scheduler_gateway)
    with pytest.raises(ValueError, match=message):
        pc.submit_once(tmp_path)
    assert job.read_text(encoding='utf-8') == '{"cores": 8}\n'
    assert [call[1] for call in calls] == ['-u', '-f']


def test_status_reads_latest_shell_receipt_using_frozen_backend(tmp_path, monkeypatch):
    class ObservationBackend(SchedulerBackend):
        def describe_queue(self, job_id, meta=None):
            assert meta['project'] == tmp_path
            return f'{job_id}: 状态暂不可核实'

    monkeypatch.setitem(BACKEND_REGISTRY, 'local', ObservationBackend)
    (tmp_path/'workflow/config').mkdir(parents=True)
    (tmp_path/'workflow/config/cluster.json').write_text('{"scheduler":{"type":"local"}}', encoding='utf-8')
    (tmp_path/'提交记录.json').write_text('[{"job_id":"local_previous","scheduler":"local"}]', encoding='utf-8')
    (tmp_path/'workflow/submissions.tsv').write_text('date\tlocal_latest\t/job.json\n', encoding='utf-8')
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}

    assert progress.queue_text(tmp_path) == 'local_latest: 状态暂不可核实'
    assert {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == before


@pytest.mark.parametrize('failure', ['nonzero', 'duplicate', 'unverified'])
def test_foreground_keeps_successful_batch_and_never_invents_a_receipt(tmp_path, monkeypatch, failure):
    class LocalFake(SchedulerBackend):
        def active_user_jobs(self, meta=None):
            return set() if meta['project'] == tmp_path else None

        def parse_job_id(self, stdout):
            assert stdout in ('local_101', 'local_102')
            return stdout

        def job_state(self, job_id, meta=None):
            return None if job_id == 'local_102' and failure == 'unverified' else 'finished'

    monkeypatch.setitem(BACKEND_REGISTRY, 'local', LocalFake)
    wf = tmp_path/'workflow'
    (wf/'config').mkdir(parents=True)
    (wf/'config/cluster.json').write_text('{"scheduler":{"type":"local"}}', encoding='utf-8')
    cfg = json.loads((pc.ROOT/'job.example.json').read_text(encoding='utf-8'))
    cfg['candidates'] = [{'id': name, 'input': f'{name}.pdb'} for name in ('A', 'B')]
    path = tmp_path/'job.json'
    path.write_text(json.dumps(cfg), encoding='utf-8')
    monkeypatch.setattr(pc, 'sync', lambda *args, **kwargs: (path, cfg, None))
    ledger = wf/'submissions.tsv'
    calls = []

    def launch(command, cwd=None):
        calls.append(command)
        job = ('local_101' if len(calls) == 1 or failure == 'duplicate' else 'local_102')
        with ledger.open('a', encoding='utf-8') as f:
            f.write(f'date\t{job}\t{path}\n')
        return subprocess.CompletedProcess(command, int(failure == 'nonzero' and len(calls) == 2))

    monkeypatch.setattr(pc.subprocess, 'run', launch)
    with pytest.raises(ValueError):
        pc.submit_once(tmp_path, batch_size=1, foreground=True)

    assert [call[-2:] for call in calls] == [['A', '--foreground'], ['B', '--foreground']]
    rows = json.loads((tmp_path/'提交记录.json').read_text(encoding='utf-8'))
    expected = [('local_101', 'local', ['A'])]
    if failure == 'nonzero':
        expected.append(('local_102', 'local', ['B']))
        assert rows[-1]['foreground_returncode'] == 1
    assert [(r['job_id'], r['scheduler'], r['candidates']) for r in rows] == expected
    assert len(ledger.read_text(encoding='utf-8').splitlines()) == 2


def test_cancel_cli_only_dispatches_a_known_active_project_job(tmp_path, monkeypatch):
    cancelled = []

    class CancelBackend(SchedulerBackend):
        def job_state(self, job_id, meta=None):
            return 'running' if job_id == 'local_101' else None

        def cancel_job(self, job_id, meta=None):
            cancelled.append((job_id, meta['project']))

    monkeypatch.setitem(BACKEND_REGISTRY, 'local', CancelBackend)
    (tmp_path/'workflow/config').mkdir(parents=True)
    (tmp_path/'workflow/config/cluster.json').write_text('{"scheduler":{"type":"local"}}', encoding='utf-8')
    (tmp_path/'workflow/submissions.tsv').write_text(
        'date\tlocal_101\t/job.json\ndate\tlocal_102\t/job.json\n', encoding='utf-8')

    for job_id, expected in [('local_unknown', '未在本项目登记'), ('local_102', '状态无法核实')]:
        monkeypatch.setattr(sys, 'argv', ['project_console.py', 'cancel', str(tmp_path), '--job-id', job_id])
        with pytest.raises(ValueError, match=expected):
            pc.main()
    assert cancelled == []

    monkeypatch.setattr(sys, 'argv', ['project_console.py', 'cancel', str(tmp_path), '--job-id', 'local_101'])
    pc.main()
    assert cancelled == [('local_101', tmp_path)]


def test_unsettled_submission_marker_blocks_retry_without_revealing_content(tmp_path, monkeypatch):
    workflow = tmp_path/'workflow'
    workflow.mkdir()
    marker = workflow/'.submission_uncertain.json'
    marker.write_text('private scheduler response', encoding='utf-8')

    def unexpected(*args, **kwargs):
        raise AssertionError('Do not consult scheduler or rewrite the job without a verified receipt')

    monkeypatch.setattr(pc, 'sync', unexpected)
    monkeypatch.setattr(pc.subprocess, 'run', unexpected)
    with pytest.raises(ValueError, match='上次提交结果未核实'):
        pc.submit_once(tmp_path)
    status = progress.queue_text(tmp_path)
    assert '上次提交结果未核实' in status and 'private scheduler' not in status
    assert marker.read_text(encoding='utf-8') == 'private scheduler response'


def test_finished_job_does_not_override_unreadable_queue(tmp_path, monkeypatch):
    (tmp_path/'提交记录.json').write_text('[{"job_id":"17.example.com"}]', encoding='utf-8')

    def scheduler_gateway(command, **kwargs):
        stdout = 'unrecognized output' if command[1] == '-u' else 'job_state = F'
        return subprocess.CompletedProcess(command, 0, stdout, '')

    monkeypatch.setattr(pc.subprocess, 'run', scheduler_gateway)
    with pytest.raises(ValueError, match='调度服务无法核实'):
        pc.queue_guard(tmp_path)
