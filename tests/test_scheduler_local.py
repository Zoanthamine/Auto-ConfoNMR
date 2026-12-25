"""Pure status tests and native Linux smoke (python -m pytest tests/test_scheduler_local.py)."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from cluster_config import runtime_text
import local_runner as runner
import scheduler_local as local


ROOT = Path(__file__).resolve().parents[1]
JOB = 'local_25428_20261220215130'
PID = 25428
TICKS = 9928192
BACKEND = local.LocalBackend()


def test_local_argv_first_stdout_id_and_no_module_runtime(tmp_path):
    example = json.loads((ROOT/'config/cluster.local.example.json').read_text(encoding='utf-8'))
    cfg = tmp_path/'项目 with space, comma'/'job.json'
    script = tmp_path/'run_nmr.local.sh'
    argv = BACKEND.build_submit_command(example, {}, script, {'JOB_CONFIG': str(cfg)}, foreground=True)
    assert argv == ['env', '-u', 'BASH_ENV', 'CANDIDATE_SUBSET=', 'BATCH_TAG=',
                    f'JOB_CONFIG={cfg}', f'CONFONMR_PYTHON={example["python"]}',
                    'bash', str(script), '--foreground']
    assert BACKEND.parse_job_id(f'\n  {JOB}\nlog') == JOB
    for malformed in ('wrapper log\n'+JOB, 'local_0_20261220215130', 'local_1_20261220215130',
                      'local_2_short', 'local_2_20261220215130;host'):
        with pytest.raises(ValueError):
            BACKEND.parse_job_id(malformed)
    assert 'module' not in runtime_text(example)


@pytest.mark.parametrize('extra', [{'unexpected': 1}, {'type': 'pbs'}, {'max_concurrent_batches': 0},
                                   {'max_cores': True}, {'max_memory_gb': -1}, {'lock_dir': 'relative'},
                                   {'lock_dir': '/tmp/unsafe\npath'}])
def test_local_site_validation(extra):
    with pytest.raises(ValueError):
        BACKEND.validate_config({'type': 'local', **extra})


def test_proc_comm_may_contain_brackets_spaces_and_newlines():
    fields = ' '.join(['S', '1', str(PID), str(PID), *(['0']*15), str(TICKS), '0'])
    assert local.parse_proc_stat(f'{PID} (x )with (bracket)\n and spaces) {fields}', PID) == (
        'S', PID, PID, TICKS)
    with pytest.raises(ValueError):
        local.parse_proc_stat(f'{PID} (valid) unparseable', PID)


def test_wrapper_delegates_to_frozen_python_with_no_stdout_prefix(tmp_path):
    """Shell wiring only; the stub makes no claim about real Linux behavior."""
    shell = shutil.which('bash') or shutil.which('sh')
    if not shell and os.name == 'nt' and (git := shutil.which('git')):
        candidate = Path(git).parent.parent/'usr/bin/sh.exe'
        if candidate.is_file():
            shell = str(candidate)
    if not shell:
        pytest.skip('Bash-compatible shell not on PATH')
    workflow = tmp_path/'workflow with spaces'
    workflow.mkdir()
    (workflow/'local_runner.py').write_text(
        f'import sys\nassert sys.argv[1:] == [{workflow.as_posix()!r}, "--foreground"]\n'
        f'print({JOB!r}, flush=True)\nprint("stub log")\nsys.exit(37)\n', encoding='utf-8')
    wrapper = workflow/'run_nmr.local.sh'
    wrapper.write_text((ROOT/wrapper.name).read_text(encoding='utf-8').replace(
        '__PROJECT_WORKFLOW__', workflow.as_posix()), encoding='utf-8')
    run = subprocess.run([shell, wrapper.as_posix(), '--foreground'], capture_output=True, text=True,
                         encoding='utf-8', timeout=8, env={**os.environ, 'JOB_CONFIG': 'stub',
                                                           'CONFONMR_PYTHON': Path(sys.executable).as_posix()})
    assert run.returncode == 37, run.stderr
    assert run.stdout.splitlines() == [JOB, 'stub log']


def test_foreground_launch_ignores_repeat_sigint_only_during_verified_cancellation(tmp_path, monkeypatch):
    config = tmp_path/'job.json'
    pipes = iter([(1, 2), (3, 4)])
    handlers = []

    def interrupt():
        raise KeyboardInterrupt

    def cancel(self, job, meta):
        assert job == JOB and meta == {'project': tmp_path}
        assert handlers == [(signal.SIGINT, signal.SIG_IGN)]

    def handle(sig, handler):
        handlers.append((sig, handler))
        return signal.default_int_handler

    monkeypatch.setattr(runner, 'os', SimpleNamespace(environ={}, pipe=lambda: next(pipes),
                        close=lambda _: None, read=lambda *_: JOB.encode('ascii'), write=lambda *_: 1))
    monkeypatch.setattr(runner, 'select', SimpleNamespace(select=lambda r, *_: (r, [], [])))
    monkeypatch.setattr(runner, 'signal', SimpleNamespace(SIGINT=signal.SIGINT, SIG_IGN=signal.SIG_IGN,
                                                        signal=handle))
    monkeypatch.setattr(runner, 'machine_scope', lambda: {})
    monkeypatch.setattr(runner, 'load_site', lambda _: {'scheduler': {'type': 'local'}})
    monkeypatch.setattr(runner, 'read_record', lambda *_: {'pid': PID})
    monkeypatch.setattr(runner, 'subprocess', SimpleNamespace(DEVNULL=subprocess.DEVNULL,
                        Popen=lambda *_, **__: SimpleNamespace(pid=PID, wait=interrupt)))
    monkeypatch.setattr(local.LocalBackend, 'job_state', lambda *_: 'queued')
    monkeypatch.setattr(local.LocalBackend, 'cancel_job', cancel)
    assert runner._launch(tmp_path/'workflow', config, foreground=True) == 130
    assert handlers == [(signal.SIGINT, signal.SIG_IGN), (signal.SIGINT, signal.default_int_handler)]


@pytest.fixture
def simulated_record(tmp_path, monkeypatch):
    # File type/owner protections use actual POSIX primitives in native smoke;
    # this fixture isolates the status state machine for any CI platform.
    project = tmp_path/'project'
    spool = project/'.local_jobs'
    spool.mkdir(parents=True)
    proc = tmp_path/'proc'
    (proc/str(PID)).mkdir(parents=True)
    uid = (proc/str(PID)).stat().st_uid
    scope = {'hostname': 'node01', 'boot_id': 'a1234567-b123-c123-d123-e12345678901',
             'pid_namespace': 'pid:[4026532100]', 'uid': uid}
    record = {**scope, 'job_id': JOB, 'pid': PID, 'pgid': PID, 'start_ticks': TICKS, 'phase': 'queued',
              'log_path': str(spool/f'{JOB}.log'), 'exit_code_path': str(spool/f'{JOB}.exit'),
              'config_path': str(project/'job.json')}

    def record_update(**changes):
        (spool/f'{JOB}.json').write_text(json.dumps({**record, **changes}), encoding='utf-8')

    record_update()
    monkeypatch.setattr(local, 'PROC', proc)
    monkeypatch.setattr(local, 'machine_scope', lambda: scope)
    monkeypatch.setattr(local, 'private_directory', lambda path: path if path.is_dir() else path.stat())
    monkeypatch.setattr(local, '_read_private', lambda path, _: path.read_text(encoding='utf-8'))
    monkeypatch.setattr(local, 'read_proc_stat', lambda _: local.ProcStat('S', PID, PID, TICKS))
    return {'project': project}, Path(record['exit_code_path']), record_update


def test_status_running_missing_reused_inaccessible_and_orphan(simulated_record, monkeypatch):
    meta, exit_path, update = simulated_record
    assert BACKEND.job_state(JOB, meta) == 'queued'
    assert BACKEND.active_user_jobs(meta) == {JOB}
    assert BACKEND.job_state('../x', meta) is None
    assert BACKEND.job_state(JOB) is None
    update(phase='running')
    assert BACKEND.job_state(JOB, meta) == 'running'
    monkeypatch.setattr(local.os, 'killpg', lambda *args: pytest.fail(f'Unexpected signal {args}'), raising=False)
    # A mismatched group is ambiguous; a mismatched start tick is proved PID reuse.
    monkeypatch.setattr(local, 'read_proc_stat', lambda _: local.ProcStat('S', PID+1, PID, TICKS))
    assert BACKEND.job_state(JOB, meta) is None
    with pytest.raises(ValueError, match='exact live'):
        BACKEND.cancel_job(JOB, meta)
    monkeypatch.setattr(local, 'read_proc_stat', lambda _: local.ProcStat('S', PID, PID, TICKS+1))
    assert BACKEND.job_state(JOB, meta) == 'finished'
    with pytest.raises(ValueError, match='exact live'):
        BACKEND.cancel_job(JOB, meta)

    def fail(error):
        def raise_error(*_args):
            raise error
        return raise_error

    monkeypatch.setattr(local, 'read_proc_stat', fail(PermissionError()))
    assert BACKEND.job_state(JOB, meta) is None
    assert BACKEND.active_user_jobs(meta) is None
    monkeypatch.setattr(local, 'read_proc_stat', fail(FileNotFoundError()))
    monkeypatch.setattr(local.os, 'killpg', lambda pid, sig: None)
    assert BACKEND.job_state(JOB, meta) is None  # an unanchored group still exists
    monkeypatch.setattr(local.os, 'killpg', fail(ProcessLookupError()))
    assert BACKEND.job_state(JOB, meta) == 'finished'
    exit_path.write_text('not a number', encoding='utf-8')
    assert BACKEND.job_state(JOB, meta) is None


def test_host_uid_boot_and_traversal_are_never_signalable(simulated_record, monkeypatch):
    meta, exit_path, update = simulated_record
    monkeypatch.setattr(local.os, 'killpg', lambda *args: pytest.fail(f'Unexpected signal {args}'), raising=False)
    for change in ({'hostname': 'remote'}, {'pid_namespace': 'pid:[1]'}, {'pgid': 0}, {'uid': -1},
                   {'log_path': '/another/unsafe/path'}, {'config_path': '/another/project/job.json'}):
        update(**change)
        assert BACKEND.job_state(JOB, meta) is None
        with pytest.raises(ValueError):
            BACKEND.cancel_job(JOB, meta)
    update(boot_id='00000000-0000-0000-0000-000000000000')
    assert BACKEND.job_state(JOB, meta) is None
    exit_path.write_text('143\n', encoding='utf-8')
    assert BACKEND.job_state(JOB, meta) == 'finished'
    with pytest.raises(ValueError):
        BACKEND.cancel_job(JOB, meta)


def test_cancellation_rechecks_identity_before_escalation(simulated_record, monkeypatch):
    meta, _, _ = simulated_record
    signals = []
    monkeypatch.setattr(signal, 'SIGKILL', 9, raising=False)  # POSIX signal number for the Windows mock.
    monkeypatch.setattr(local.os, 'killpg', lambda *args: signals.append(args), raising=False)
    monkeypatch.setattr(local, 'CANCEL_GRACE_SECONDS', 0)
    monkeypatch.setattr(local, 'CANCEL_CONFIRM_SECONDS', 0)
    # If the original group has not drained, sending KILL does not attest termination.
    with pytest.raises(ValueError, match='termination is not yet verified'):
        BACKEND.cancel_job(JOB, meta)
    assert not (meta['project']/'.local_jobs'/f'{JOB}.cancelled').exists()
    assert signals == [(PID, signal.SIGTERM), (PID, signal.SIGKILL), (PID, 0)]
    signals.clear()
    readings = iter([local.ProcStat('S', PID, PID, TICKS), local.ProcStat('S', PID, PID, TICKS+1)])
    monkeypatch.setattr(local, 'read_proc_stat', lambda _: next(readings))
    BACKEND.cancel_job(JOB, meta)
    assert signals == [(PID, signal.SIGTERM)]


def test_confirmed_escalation_records_group_absence_without_worker_exit_code(simulated_record, monkeypatch):
    meta, exit_path, update = simulated_record
    audit_path = exit_path.with_suffix('.cancelled')
    scope = local.machine_scope()
    signals = []
    monkeypatch.setattr(signal, 'SIGKILL', 9, raising=False)
    monkeypatch.setattr(local, 'CANCEL_GRACE_SECONDS', 0)

    def killpg(pid, sig):
        signals.append((pid, sig))
        if not sig:
            assert not audit_path.exists()
            raise ProcessLookupError()

    def write_new(path, content, *, new):
        assert new and path == audit_path
        with path.open('x', encoding='utf-8') as out:
            out.write(content)

    monkeypatch.setattr(local.os, 'killpg', killpg, raising=False)
    monkeypatch.setattr(local, 'write_local_text', write_new)
    BACKEND.cancel_job(JOB, meta)
    assert signals == [(PID, signal.SIGTERM), (PID, signal.SIGKILL), (PID, 0)]
    assert not exit_path.exists()
    payload = json.loads(audit_path.read_text(encoding='utf-8'))
    assert payload['type'] == 'sigkill_group_absent'
    assert payload['job_id'] == JOB
    assert payload['start_ticks'] == TICKS
    assert 'exit_code' not in payload
    # The proof was written in the original scope, so no PID is consulted after reboot.
    monkeypatch.setattr(local, 'machine_scope', lambda: {**scope, 'boot_id': '00000000-0000-0000-0000-000000000000'})
    assert BACKEND.job_state(JOB, meta) == 'finished'
    assert BACKEND.active_user_jobs(meta) == set()
    update(start_ticks=TICKS+1)
    assert BACKEND.job_state(JOB, meta) is None
    assert signals == [(PID, signal.SIGTERM), (PID, signal.SIGKILL), (PID, 0)]


def test_effective_cpu_and_memory_and_frozen_caps(monkeypatch):
    site = {'scheduler': {'type': 'local', 'max_cores': 4, 'max_memory_gb': 8},
            'defaults': {'mem_safety_margin_gb': 2}}
    monkeypatch.setattr(local, 'available_cpu_count', lambda: 2)
    monkeypatch.setattr(local, 'available_memory_bytes', lambda *, env: 8*local.GIB if env == {} else None)
    BACKEND.check_allocation({'cores': 2, 'memory_gb': 6}, site)
    for config, message in [({'cores': 3, 'memory_gb': 6}, 'CPU'),
                            ({'cores': 2, 'memory_gb': 7}, 'safety margin'),
                            ({'cores': 2, 'memory_gb': 9}, 'site limit')]:
        with pytest.raises(ValueError, match=message):
            BACKEND.check_allocation(config, site)
    monkeypatch.setattr(local, 'available_cpu_count', lambda: 8)
    with pytest.raises(ValueError, match='CPU or site limit'):
        BACKEND.check_allocation({'cores': 5, 'memory_gb': 6}, site)


def test_context_rejects_inherited_or_unscoped_ids(simulated_record, monkeypatch):
    meta, _, update = simulated_record
    update(phase='running')
    monkeypatch.setenv('CONFONMR_SCHEDULER', 'local')
    monkeypatch.setenv('CONFONMR_JOB_ID', JOB)
    monkeypatch.setenv('CONFONMR_WORKDIR', str(meta['project']))
    monkeypatch.setattr(local.os, 'getsid', lambda _: PID, raising=False)
    monkeypatch.setattr(local.os, 'getpgrp', lambda: PID+1, raising=False)
    assert BACKEND.current_runtime_context()['job_id'] is None
    monkeypatch.setattr(local.os, 'getpgrp', lambda: PID, raising=False)
    assert BACKEND.current_runtime_context()['job_id'] == JOB
    monkeypatch.setenv('CONFONMR_SCHEDULER', 'slurm')
    assert BACKEND.current_runtime_context()['job_id'] is None


@pytest.fixture
def linux_project(tmp_path):
    if sys.platform != 'linux' or not Path('/proc/self/stat').is_file():
        pytest.skip('Real process/session/flock smoke requires Linux with procfs')
    if not all(shutil.which(cmd) for cmd in ('bash', 'sleep')):
        pytest.skip('Linux smoke requires bash and sleep')
    if (local.available_memory_bytes(env={}) or 0) < local.GIB:
        pytest.skip('Linux fake job uses the supported 1 GiB minimum request')
    jobs = []

    def project(name, fake_core):
        root = tmp_path/name
        workflow = root/'workflow'
        (workflow/'config').mkdir(parents=True)
        # Only transport-independent config and scheduler modules, no scientific tools.
        for source in ROOT.glob('scheduler_*.py'):
            shutil.copyfile(source, workflow/source.name)
        for module in ('local_runner.py', 'cluster_config.py', 'runtime_resources.py', 'site_doctor.py'):
            shutil.copyfile(ROOT/module, workflow/module)
        site = json.loads((ROOT/'config/cluster.local.example.json').read_text(encoding='utf-8'))
        site.update(python=sys.executable, projects_root=str(tmp_path), scratch_root=str(tmp_path/'scratch'),
                    defaults={'mem_safety_margin_gb': 0})
        (workflow/'config/cluster.json').write_text(json.dumps(site), encoding='utf-8')
        (workflow/'run_nmr_core.sh').write_text(fake_core, encoding='utf-8')
        wrapper = workflow/'run_nmr.local.sh'
        wrapper.write_text((ROOT/wrapper.name).read_text(encoding='utf-8').replace('__PROJECT_WORKFLOW__', str(workflow)),
                           encoding='utf-8')
        config = root/'job.json'
        config.write_text('{"cores":1,"memory_gb":1}', encoding='utf-8')
        return root, wrapper, {**os.environ, 'JOB_CONFIG': str(config), 'CONFONMR_PYTHON': sys.executable,
                               'PBS_JOBID': 'legacy', 'SLURM_JOB_ID': 'foreign', 'CONFONMR_JOB_ID': 'inherited'}

    def submit_background(root, wrapper, env, *, own_session=False):
        result = subprocess.run(['bash', str(wrapper)], capture_output=True, text=True, encoding='utf-8',
                                timeout=8, env=env, check=True, start_new_session=own_session)
        job = BACKEND.parse_job_id(result.stdout)
        jobs.append((job, {'project': root}))
        assert result.stdout == job+'\n'
        assert (root/'.local_jobs'/f'{job}.json').is_file()
        return job

    yield project, submit_background, jobs

    for job, meta in jobs:
        if BACKEND.job_state(job, meta) in ('queued', 'running'):
            BACKEND.cancel_job(job, meta)
    for job, meta in jobs:
        _until(lambda: BACKEND.job_state(job, meta) == 'finished')


def _until(condition, *, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    assert condition(), 'Timed out waiting for fake Linux local job'


def test_linux_background_does_not_need_wrappers_and_ignores_hangup(linux_project, tmp_path):
    project, submit, _ = linux_project
    root, wrapper, env = project('detached', 'set -eu\ntouch started\nwhile [[ ! -f release ]]; do sleep 0.05; done\n')
    trap_bin = tmp_path/'launcher-stubs'
    trap_bin.mkdir()
    for name in ('nohup', 'setsid'):
        stub = trap_bin/name
        stub.write_text('#!/bin/sh\nexit 81\n', encoding='ascii')
        stub.chmod(0o700)
    env['PATH'] = f'{trap_bin}{os.pathsep}{env.get("PATH", os.defpath)}'
    job = submit(root, wrapper, env, own_session=True)
    meta = {'project': root}
    pid = int(job.split('_')[1])
    try:
        _until(lambda: (root/'started').exists())
        assert os.getpgid(pid) == os.getsid(pid) == pid
        status = Path(f'/proc/{pid}/status').read_text(encoding='utf-8', errors='replace')
        ignored = next(line.split()[1] for line in status.splitlines() if line.startswith('SigIgn:'))
        assert int(ignored, 16) & (1 << (signal.SIGHUP - 1))
        os.kill(pid, signal.SIGHUP)
    finally:
        (root/'release').touch()
    _until(lambda: BACKEND.job_state(job, meta) == 'finished')
    assert (root/'.local_jobs'/f'{job}.exit').read_text(encoding='ascii').strip() == '0'


def test_linux_background_slot_serializes_across_projects_and_foreground_reports_exit(linux_project):
    project, submit_background, jobs = linux_project
    slot_holder = 'set -eu\ntouch started\nfor i in {1..120}; do [[ ! -f release ]] || exit 7; sleep 0.1; done\nexit 1\n'
    root, wrapper, env = project('第一个 project', slot_holder)
    first = submit_background(root, wrapper, env)
    first_meta = {'project': root}
    _until(lambda: (root/'started').exists())
    assert BACKEND.job_state(first, first_meta) == 'running'

    child = ('set -eu\n[[ "$CONFONMR_SCHEDULER" == local && "$CONFONMR_FOREGROUND" == 1 ]]\n'
             '[[ -z ${PBS_JOBID:-}${SLURM_JOB_ID:-} && "$CONFONMR_JOB_ID" != inherited ]]\n'
             'PYTHONPATH="$CONFONMR_WORKDIR/workflow" "$CONFONMR_PYTHON" -c \'import os; '
             'from scheduler_local import LocalBackend; '
             'assert LocalBackend().current_runtime_context()["job_id"] == os.environ["CONFONMR_JOB_ID"]\'\n'
             'printf "fake core %s\\n" "$CONFONMR_JOB_ID"\nexit 23\n')
    root2, wrapper2, env2 = project('第二个 project', child)
    with subprocess.Popen(['bash', str(wrapper2), '--foreground'], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, encoding='utf-8', env=env2) as foreground:
        try:
            _until(lambda: (root2/'.local_jobs').is_dir() and any((root2/'.local_jobs').glob('*.json')))
            second = BACKEND.parse_job_id(foreground.stdout.readline())
            second_meta = {'project': root2}
            jobs.append((second, second_meta))
            assert BACKEND.job_state(second, second_meta) == 'queued'
            spool_log = root2/'.local_jobs'/f'{second}.log'
            _until(lambda: 'waiting for a site-wide execution slot' in spool_log.read_text(encoding='utf-8'))
            (root/'release').touch()
            forwarded, errors = foreground.communicate(timeout=8)
        finally:
            (root/'release').touch()
    assert foreground.returncode == 23, errors
    assert 'waiting for a site-wide execution slot' in forwarded
    assert f'fake core {second}' in forwarded
    assert (root2/'.local_jobs'/f'{second}.exit').read_text(encoding='ascii').strip() == '23'
    assert f'fake core {second}' in (root2/'.local_jobs'/f'{second}.log').read_text(encoding='utf-8')
    assert (root/'.local_jobs'/f'{first}.exit').read_text(encoding='ascii').strip() == '7'


def test_linux_term_drains_group_and_kill_escalates_for_stubborn_child(linux_project, monkeypatch):
    project, submit, _ = linux_project
    root, wrapper, env = project('terminates', 'set -eu\nsleep 20 &\necho $! > child\nwait\n')
    job = submit(root, wrapper, env)
    meta = {'project': root}
    _until(lambda: (root/'child').exists())
    group = int(job.split('_')[1])
    BACKEND.cancel_job(job, meta)
    _until(lambda: BACKEND.job_state(job, meta) == 'finished')
    assert not list(local.live_group_members(group))
    assert (root/'.local_jobs'/f'{job}.exit').read_text(encoding='ascii').strip() == '143'

    root, wrapper, env = project('escalates', 'set -eu\nbash -c \'trap "" TERM; touch ready; exec sleep 20\' &\nwait\n')
    job = submit(root, wrapper, env)
    group = int(job.split('_')[1])
    _until(lambda: (root/'ready').exists())
    assert list(local.live_group_members(group))
    monkeypatch.setattr(local, 'CANCEL_GRACE_SECONDS', 0.3)
    sent = []
    killpg = os.killpg

    def audited_killpg(pgid, sig):
        if sig:
            sent.append((pgid, sig))
        return killpg(pgid, sig)

    monkeypatch.setattr(os, 'killpg', audited_killpg)
    BACKEND.cancel_job(job, {'project': root})
    _until(lambda: BACKEND.job_state(job, {'project': root}) == 'finished')
    assert not list(local.live_group_members(group))
    assert sent == [(group, signal.SIGTERM), (group, signal.SIGKILL)]
    assert not (root/'.local_jobs'/f'{job}.exit').exists()
