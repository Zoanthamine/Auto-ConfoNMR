"""Freeze submission attempts before communicating with a scheduler."""
import json
import subprocess

import pytest

from scheduler_backend import PBSBackend
import submission


@pytest.fixture
def project(tmp_path, monkeypatch):
    # A PBS path cannot contain spaces; the observed path is otherwise synthetic.
    workflow = tmp_path/'workflow'
    workflow.mkdir()
    config = tmp_path/'job.json'
    config.write_text('{}\n', encoding='utf-8')
    backend = PBSBackend()
    monkeypatch.setattr(submission, 'ROOT', workflow)
    monkeypatch.setattr(submission, 'load_site', lambda _: {})
    monkeypatch.setattr(submission, 'get_backend', lambda _: backend)
    monkeypatch.setattr(submission, 'submit_command', lambda *args, **kwargs: ['mock-scheduler'])
    return config, workflow, backend


def test_unknown_scheduler_receipt_blocks_follow_up_attempt(project, monkeypatch):
    config, workflow, _ = project
    marker = workflow/submission.SUBMISSION_UNCERTAIN
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == 'mock-scheduler':
            assert json.loads(marker.read_text(encoding='utf-8'))['scheduler'] == 'pbs'
            return subprocess.CompletedProcess(argv, 0, 'unparseable result', '')
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(submission.subprocess, 'run', run)
    with pytest.raises(ValueError, match='上次提交结果未核实'):
        submission.submit(config)
    assert marker.is_file()
    assert not (workflow/'submissions.tsv').exists()
    with pytest.raises(ValueError, match='上次提交结果未核实'):
        submission.submit(config)
    assert len(calls) == 2


def test_missing_executable_does_not_leave_an_uncertain_attempt(project, monkeypatch):
    config, workflow, _ = project
    marker = workflow/submission.SUBMISSION_UNCERTAIN

    def run(argv, **kwargs):
        if argv[0] == 'mock-scheduler':
            assert marker.is_file()
            raise FileNotFoundError(argv[0])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(submission.subprocess, 'run', run)
    with pytest.raises(ValueError, match='未能启动提交命令'):
        submission.submit(config)
    assert not marker.exists()
    assert not (workflow/'submissions.tsv').exists()


def test_missing_file_after_scheduler_receipt_does_not_clear_uncertainty(project, monkeypatch):
    config, workflow, _ = project
    monkeypatch.setattr(submission.subprocess, 'run', lambda argv, **kw:
                        subprocess.CompletedProcess(argv, 0, '123.test\n', ''))

    def failed_record(*args):
        raise FileNotFoundError('submission ledger parent changed after receipt')

    monkeypatch.setattr(submission, '_record', failed_record)
    with pytest.raises(ValueError, match='上次提交结果未核实'):
        submission.submit(config)
    assert (workflow/submission.SUBMISSION_UNCERTAIN).is_file()


def test_valid_receipt_preserves_ledger_shape_before_reporting(project, monkeypatch, capsys):
    config, workflow, backend = project
    backend.name = 'slurm'
    monkeypatch.setattr(backend, 'parse_job_id', lambda out: out.strip())
    monkeypatch.setenv('JOB_CONFIG', 'ambient-job')
    monkeypatch.setenv('SBATCH_MEM_PER_NODE', 'ambient-memory')
    monkeypatch.setenv('SLURM_CLUSTERS', 'unconfigured-cluster')

    def run(argv, **kwargs):
        if argv[0] != 'mock-scheduler':
            return subprocess.CompletedProcess(argv, 0)
        assert all(key not in kwargs['env'] for key in ['JOB_CONFIG', 'SBATCH_MEM_PER_NODE', 'SLURM_CLUSTERS'])
        return subprocess.CompletedProcess(argv, 0, '789;cluster-a\n', '')

    monkeypatch.setattr(submission.subprocess, 'run', run)
    assert submission.submit(config) == 0
    assert not (workflow/submission.SUBMISSION_UNCERTAIN).exists()
    [(stamp, job, path)] = submission.submission_ledger(config.parent)
    assert stamp and (job, path) == ('789;cluster-a', str(config))
    assert capsys.readouterr().out == 'Submitted 789;cluster-a.\n'


def test_foreground_receipt_exists_while_output_streams(project, monkeypatch, capsys):
    config, workflow, backend = project
    backend.name = 'local'
    monkeypatch.setattr(backend, 'parse_job_id', lambda out: out.strip())
    monkeypatch.setattr(submission.subprocess, 'run', lambda argv, **kw: subprocess.CompletedProcess(argv, 0))
    marker = workflow/submission.SUBMISSION_UNCERTAIN

    class Foreground:
        def __enter__(self):
            self.stdout = self.output()
            return self

        def __exit__(self, *args):
            pass

        @staticmethod
        def wait():
            return 23

        @staticmethod
        def output():
            assert marker.is_file()
            yield 'local_123_20261220210000\n'
            assert not marker.exists()
            assert submission.submission_ledger(config.parent)[0][1] == 'local_123_20261220210000'
            yield 'worker logs follow\n'

    monkeypatch.setattr(submission.subprocess, 'Popen', lambda *args, **kwargs: Foreground())
    assert submission.submit(config, foreground=True) == 23
    assert capsys.readouterr().out == 'Submitted local_123_20261220210000.\nworker logs follow\n'
