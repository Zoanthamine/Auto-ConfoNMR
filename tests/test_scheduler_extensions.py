import json
import subprocess

import pytest

from scheduler_extensions import CustomBackend, LSFBackend, SGEBackend


CUSTOM = {
    'type': 'custom',
    'submit_cmd': ['site-submit', '--resources={cores}:{memory_gb}', '--env', '{env}', '{script}'],
    'status_cmd': ['site-status', '{job_id}'],
    'list_cmd': ['site-list', '{user}'],
    'cancel_cmd': ['site-cancel', '{job_id}'],
    'job_id_regex': r'ticket: ([A-Za-z0-9._-]+)',
    'queued_states': ['waiting'],
    'running_states': ['active'],
    'finished_states': ['done'],
}


def test_custom_templates_preserve_argument_boundaries_and_normalize_scheduler_identity():
    backend = CustomBackend()
    backend.site = {'scheduler': CUSTOM}
    command = backend.build_submit_command(
        backend.site, {'cores': 8, 'memory_gb': 24}, '/tmp/work flow/run_nmr_core.sh',
        {'JOB_CONFIG': '/tmp/job dir/$literal;.json', 'CONFONMR_SCHEDULER': 'pbs'},
    )
    assert command == [
        'site-submit', '--resources=8:24', '--env',
        'JOB_CONFIG=/tmp/job dir/$literal;.json,CONFONMR_SCHEDULER=custom',
        '/tmp/work flow/run_nmr_core.sh',
    ]
    assert backend.parse_job_id('ticket: nmr-894\n') == 'nmr-894'
    for ambiguous in ('warning\nticket: nmr-894', 'ticket: nmr-894\nticket: nmr-895', 'ticket: -flag'):
        with pytest.raises(ValueError):
            backend.parse_job_id(ambiguous)


def test_status_requires_authoritative_exact_job_evidence(monkeypatch):
    backend = CustomBackend()
    backend.site = {'scheduler': CUSTOM}
    samples = iter([
        ('nmr-894 waiting\n', '', 0), ('nmr-894 active', '', 0), ('nmr-894 done', '', 0),
        ('nmr-895 done', '', 0), ('nmr-894 done\nnmr-894 done', '', 0),
        ('nmr-894 done', 'Connection refused', 0), ('nmr-894 done', '', 1),
        ('nmr-894 unrecognized', '', 0), ('', '', 0),
    ])

    def run(argv, **kwargs):
        assert argv == ['site-status', 'nmr-894']
        stdout, stderr, returncode = next(samples)
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, 'run', run)
    assert backend.job_state('nmr-894') == 'queued'
    assert backend.job_state('nmr-894') == 'running'
    assert backend.job_state('nmr-894') == 'finished'
    assert backend.job_state('-nmr-894') is None  # must never reach the executable
    assert [backend.job_state('nmr-894') for _ in range(6)] == [None] * 6


def test_lsf_builtin_argv_and_job_protocol(monkeypatch):
    backend = LSFBackend()
    backend.site = {'scheduler': {'type': 'lsf'}}
    monkeypatch.setattr('getpass.getuser', lambda: 'alice')
    assert backend.build_submit_command(backend.site, {'cores': 4, 'memory_gb': 16},
                                        '/work/run_nmr_core.sh', {'JOB_CONFIG': '/work/job.json'}) == [
        'bsub', '-n', '4', '-R', 'span[hosts=1]', '-env',
        'all,JOB_CONFIG=/work/job.json,CONFONMR_SCHEDULER=lsf', '/work/run_nmr_core.sh',
    ]
    assert backend.parse_job_id('Job <42> is submitted to default queue <normal>.\n') == '42'
    responses = {
        ('bjobs', '-a', '-noheader', '-o', 'jobid stat', '42'): '42 EXIT\n',
        ('bjobs', '-noheader', '-o', 'jobid stat', '-u', 'alice'): '27 RUN\n61 PEND\n10 DONE\n',
        ('bkill', '42'): 'Job <42> is being terminated\n',
    }
    monkeypatch.setattr(subprocess, 'run', lambda argv, **kw: subprocess.CompletedProcess(
        argv, 0, responses[tuple(argv)], ''))
    assert backend.job_state('42') == 'finished'
    assert backend.active_user_jobs() == {'27', '61'}
    assert backend.cancel_job('42') is None


def test_sge_builtin_submission_explicitly_runs_the_core_with_bash():
    backend = SGEBackend()
    site = {'scheduler': {'type': 'sge'}}
    assert backend.build_submit_command(site, {'cores': 4, 'memory_gb': 16},
                                        '/work/run_nmr_core.sh', {'JOB_CONFIG': '/work/job.json'}) == [
        'qsub', '-terse', '-cwd', '-S', '/bin/bash', '-pe', 'smp', '4', '-v',
        'JOB_CONFIG=/work/job.json,CONFONMR_SCHEDULER=sge', '/work/run_nmr_core.sh',
    ]


def test_sge_builtin_xml_uses_exact_job_id_and_never_equates_absence_with_finished(monkeypatch):
    backend = SGEBackend()
    backend.site = {'scheduler': {'type': 'sge'}}
    monkeypatch.setattr('getpass.getuser', lambda: 'alice')
    xml = '''<job_info><queue_info>
      <job_list state="running"><JB_job_number>18</JB_job_number><state>r</state></job_list>
    </queue_info><job_info>
      <job_list state="pending"><JB_job_number>179</JB_job_number><state>hqw</state></job_list>
    </job_info></job_info>'''

    def run(argv, **kwargs):
        assert argv == ['qstat', '-xml', '-u', 'alice']
        return subprocess.CompletedProcess(argv, 0, xml, '')

    monkeypatch.setattr(subprocess, 'run', run)
    assert backend.parse_job_id('179\n') == '179'
    assert backend.job_state('18') == 'running'
    assert backend.job_state('17') is None
    assert backend.job_state('179') == 'queued'
    assert backend.active_user_jobs() == {'18', '179'}


@pytest.mark.parametrize('backend_type,returncode,stdout,expected', [
    (LSFBackend, 0, 'No unfinished job found\n', set()),
    (LSFBackend, 1, 'No unfinished job found\n', None),
    (LSFBackend, 0, 'No unfinished job found\nConnection refused', None),
    (SGEBackend, 0, '<job_info><queue_info/><job_info/></job_info>', set()),
    (SGEBackend, 0, '<job_info><queue_info>error</queue_info><job_info/></job_info>', None),
    (SGEBackend, 0, '<job_info><queue_info/></job_info>', None),
    (SGEBackend, 0, '', None),
])
def test_list_distinguishes_confirmed_empty_from_partial_or_failed_output(
    monkeypatch, backend_type, returncode, stdout, expected,
):
    backend = backend_type()
    backend.site = {'scheduler': {'type': backend.name}}
    monkeypatch.setattr('getpass.getuser', lambda: 'alice')
    monkeypatch.setattr(subprocess, 'run', lambda argv, **kw: subprocess.CompletedProcess(argv, returncode, stdout, ''))
    assert backend.active_user_jobs() == expected


@pytest.mark.parametrize('returncode,stdout,stderr,override,expected', [
    (0, '', 'No unfinished job found\n', False, set()),
    (1, '', 'No unfinished job found\n', False, None),
    (0, '42 RUN\n', 'No unfinished job found\n', False, None),
    (0, 'No unfinished job found\n', 'No unfinished job found\n', False, None),
    (0, '', 'No unfinished job found\nConnection refused', False, None),
    (0, '', 'No unfinished job found.\n', False, None),
    (0, '', 'No unfinished job found\n', True, None),
])
def test_lsf_empty_stderr_requires_clean_native_list(monkeypatch, returncode, stdout, stderr, override, expected):
    backend = LSFBackend()
    scheduler = {'type': 'lsf'}
    if override:
        scheduler['list_cmd'] = list(backend.commands['list_cmd'])
    backend.site = {'scheduler': scheduler}
    monkeypatch.setattr('getpass.getuser', lambda: 'alice')

    def run(argv, **kwargs):
        assert argv == ['bjobs', '-noheader', '-o', 'jobid stat', '-u', 'alice']
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, 'run', run)
    assert backend.active_user_jobs() == expected


@pytest.mark.parametrize('field,value', [
    ('submit_cmd', 'site-submit {script} {env}'),
    ('submit_cmd', ['{script}', '{env}']),
    ('submit_cmd', ['site-submit', '{script}']),
    ('submit_cmd', ['site-submit', '{script!r}', '{env}']),
    ('submit_cmd', ['site-submit', '{script}', '{env}', '{job_id}']),
    ('status_cmd', ['site-status', '{job_id.__class__}']),
    ('status_cmd', ['site-status', '{job_id:}']),
    ('status_cmd', ['site-status', '{{job_id}}']),
    ('status_cmd', ['site-status\nextra', '{job_id}']),
    ('cancel_cmd', ['site-cancel', '{user}']),
    ('job_id_regex', '.*'),
    ('job_id_regex', r'(a)(b)'),
    ('finished_states', ['active']),
    ('workdir_env', 'NOT A VAR'),
])
def test_invalid_site_command_or_protocol_is_rejected_at_configuration(field, value):
    with pytest.raises(ValueError):
        CustomBackend().validate_config({**CUSTOM, field: value})


def test_queue_queries_use_frozen_site_and_fail_closed_on_config_errors(monkeypatch, tmp_path):
    frozen = tmp_path/'workflow/config/cluster.json'
    frozen.parent.mkdir(parents=True)
    scheduler = {**CUSTOM, 'status_cmd': ['frozen-status', '{job_id}']}
    frozen.write_text(json.dumps({'scheduler': scheduler}), encoding='utf-8-sig')
    meta = {'project': tmp_path}
    backend = CustomBackend()
    backend.site = {'scheduler': CUSTOM}

    def run(argv, **kwargs):
        assert argv == ['frozen-status', 'nmr-894']
        return subprocess.CompletedProcess(argv, 0, 'nmr-894 done', '')

    monkeypatch.setattr(subprocess, 'run', run)
    assert backend.job_state('nmr-894', meta) == 'finished'
    frozen.write_text('{bad', encoding='utf-8')
    assert backend.job_state('nmr-894', meta) is None
    assert backend.active_user_jobs(meta) is None
    assert not backend.verify_queue(meta)


@pytest.mark.parametrize('failure', [
    FileNotFoundError(), PermissionError(), subprocess.TimeoutExpired(['site-status'], 15),
])
def test_command_failures_do_not_release_locks_or_confirm_cancellation(monkeypatch, failure):
    backend = CustomBackend()
    backend.site = {'scheduler': CUSTOM}

    def run(argv, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, 'run', run)
    assert backend.job_state('nmr-894') is None
    assert backend.active_user_jobs() is None
    with pytest.raises(ValueError, match='取消结果无法确认'):
        backend.cancel_job('nmr-894')


def test_optional_custom_commands_are_not_guessed(monkeypatch):
    backend = CustomBackend()
    backend.site = {'scheduler': {key: value for key, value in CUSTOM.items() if key not in ('list_cmd', 'cancel_cmd')}}

    def unexpected(*args, **kwargs):
        pytest.fail('must not invoke an unconfigured command')

    monkeypatch.setattr(subprocess, 'run', unexpected)
    assert backend.active_user_jobs() is None
    with pytest.raises(ValueError, match='未配置 cancel_cmd'):
        backend.cancel_job('nmr-894')


@pytest.mark.parametrize('backend_type,scheduler,env,job_id', [
    (LSFBackend, {'type': 'lsf'}, {'LSB_JOBID': '134', 'LS_SUBCWD': '/project', 'LSB_MCPU_HOSTS': 'n1 8'}, '134'),
    (SGEBackend, {'type': 'sge'}, {'JOB_ID': '243', 'SGE_O_WORKDIR': '/project', 'NSLOTS': '8', 'NHOSTS': '1'}, '243'),
    (CustomBackend, {**CUSTOM, 'job_id_env': 'SITE_TICKET', 'workdir_env': 'SITE_WORK',
                     'slots_env': 'SITE_CORES', 'hosts_env': 'SITE_NODES'},
     {'SITE_TICKET': 'work-1', 'SITE_WORK': '/project', 'SITE_CORES': '8', 'SITE_NODES': '1'}, 'work-1'),
])
def test_compute_allocation_requires_enough_slots_on_one_node(monkeypatch, backend_type, scheduler, env, job_id):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv('CONFONMR_WORKDIR', raising=False)
    backend = backend_type()
    backend.site = {'scheduler': scheduler}
    assert backend.current_runtime_context() | {'host': None} == {
        'scheduler': scheduler['type'], 'job_id': job_id, 'workdir': '/project', 'host': None,
    }
    checked = []
    monkeypatch.setattr('scheduler_extensions.require_memory', lambda cfg, site: checked.append((cfg, site)))
    cfg = {'cores': 8, 'memory_gb': 16}
    backend.check_allocation(cfg, backend.site)
    assert checked == [(cfg, backend.site)]
    with pytest.raises(ValueError, match='single-node'):
        backend.check_allocation({**cfg, 'cores': 9}, backend.site)
    if backend_type is LSFBackend:
        monkeypatch.setenv('LSB_MCPU_HOSTS', 'n1 4 n2 4')
    else:
        monkeypatch.setenv('NHOSTS' if backend_type is SGEBackend else 'SITE_NODES', '2')
    with pytest.raises(ValueError, match='single-node'):
        backend.check_allocation(cfg, backend.site)
