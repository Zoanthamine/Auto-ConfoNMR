"""Site configuration and generated runtime, without running chemistry or scheduler jobs."""
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import cluster_config as cc


@pytest.fixture
def site(tmp_path):
    value = json.loads((cc.ROOT/'config/cluster.example.json').read_text(encoding='utf-8'))
    for key in ('projects_root', 'scratch_root', 'resource_bundle'):
        value[key] = str(tmp_path/key)
    value['python'] = sys.executable
    value['software'] = {key: str(tmp_path/'programs'/key) for key in cc.SOFTWARE}
    value['gaussian_profile'] = ''
    value['modules'] = []
    value['scheduler']['queue'] = 'test_queue'
    return value


@pytest.fixture
def bash():
    executable = shutil.which('bash')
    if not executable and os.name == 'nt' and (git := shutil.which('git')):
        candidate = Path(git).parent.parent/'usr/bin/sh.exe'
        if candidate.is_file():
            executable = str(candidate)
    if not executable:
        pytest.skip('Bash-compatible shell unavailable')
    return executable


def write_site(path, site):
    path.write_text(json.dumps(site), encoding='utf-8-sig')
    return cc.load_site(path)


def source_runtime(bash, directory, site, check, **env_overrides):
    source = directory/'cluster_runtime.sh'
    source.write_text(cc.runtime_text(site), encoding='utf-8', newline='\n')
    env = {k: v for k, v in os.environ.items()
           if k not in ('BASH_ENV', 'ENV', 'GAUSS_EXEDIR', 'MODULESHOME', 'OMP_STACKSIZE')}
    env.update(env_overrides)
    subprocess.run([bash, '-n', source.as_posix()], env=env, check=True, timeout=10)
    return subprocess.run([bash, '--noprofile', '--norc', '-c', check, 'test-runtime', source.as_posix()],
                          env=env, capture_output=True, text=True, encoding='utf-8', timeout=10)


def test_direct_paths_match_legacy_empty_modules(site, tmp_path, bash):
    path = tmp_path/'site.json'
    legacy = cc.runtime_text(write_site(path, site))
    del site['modules']
    direct = write_site(path, site)
    assert cc.runtime_text(direct) == legacy
    assert 'type module' not in legacy and 'MODULESHOME' not in legacy
    result = source_runtime(bash, tmp_path, direct,
                            'set -eu; module() { exit 73; }; source "$1"')
    assert result.returncode == 0, result.stderr


def test_optional_site_fields_and_legacy_shape(site, tmp_path):
    path = tmp_path/'site.json'
    assert set(write_site(path, site)) == set(site)
    site.update(module_init=str(tmp_path/'init.sh'), module_use=['/module root'], module_purge=True,
                env_setup=[str(tmp_path/'my site.sh')], extra_env={'OMP_STACKSIZE': '8G'},
                orca_mpi_env={'OMPI_MCA_btl': 'self,tcp'},
                defaults={'cores': 8, 'memory_gb': 24, 'orca_maxcore_mb': 1000, 'mem_safety_margin_gb': 0.5})
    site['software'].update(openmpi='auto', orca='orca')
    assert write_site(path, site) == site


@pytest.mark.parametrize(('key', 'value'), [
    ('module_init', 'relative.sh'), ('module_init', None),
    ('module_use', ['module\rroot']), ('module_use', 'modules'), ('module_purge', 1),
    ('env_setup', ['relative.sh']), ('env_setup', [None]),
    ('extra_env', {'BAD-NAME': 'true'}), ('extra_env', {'KEY': 'a\nb'}), ('extra_env', {'KEY': 1}),
    ('orca_mpi_env', {'NOT=VALID': 'a'}), ('orca_mpi_env', {'KEY': 'a\x00b'}),
    ('defaults', {'cores': 0}), ('defaults', {'cores': True}), ('defaults', {'memory_gb': 24.5}),
    ('defaults', {'orca_maxcore_mb': -1}), ('defaults', {'mem_safety_margin_gb': -1}),
    ('defaults', {'mem_safety_margin_gb': float('inf')}), ('defaults', {'unexpected': 2}),
])
def test_site_rejects_invalid_optionals(site, tmp_path, key, value):
    site[key] = value
    with pytest.raises(ValueError, match=key):
        write_site(tmp_path/'site.json', site)


@pytest.mark.parametrize('explicit', [False, True])
def test_runtime_loads_module_in_order_under_nounset(site, tmp_path, bash, explicit):
    home = tmp_path/'modules home'
    init = home/'init/bash'
    init.parent.mkdir(parents=True)
    init.write_text('''[[ -z $not_defined_in_module_init ]] || return 2
module() {
    [[ -z $not_defined_in_module_function ]] || return 2
    printf '%s|%s\\n' "$1" "${2:-}"
}
''', encoding='utf-8', newline='\n')
    site.update(module_purge=True, module_use=["space + 'quote'"], modules=['site/1.0', 'mpi/2.0'])
    if explicit:
        site['module_init'] = init.as_posix()
    result = source_runtime(bash, tmp_path, site, 'set -eu; source "$1"; [[ $- == *u* ]]',
                            MODULESHOME='' if explicit else home.as_posix())
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['purge|', "use|space + 'quote'", 'load|site/1.0', 'load|mpi/2.0']


def test_runtime_without_module_quotes_environment_and_preserves_flags(site, tmp_path, bash):
    setup = tmp_path/'nonlogin env.sh'
    setup.write_text('export SETUP_VALUE="${unset_for_test}works"\nset -u\n', encoding='utf-8', newline='\n')
    next_setup = tmp_path/'second env.sh'
    next_setup.write_text('export SETUP_VALUE="$SETUP_VALUE$another_unset_for_test!"\n', encoding='utf-8', newline='\n')
    literal = "spaces ' quote ; $(printf nonliteral) $SETUP_VALUE"
    site.update(env_setup=[setup.as_posix(), next_setup.as_posix()],
                extra_env={'LITERAL': literal, 'OMP_STACKSIZE': '16G'}, defaults={'mem_safety_margin_gb': 0})
    site['path_prepend'] = ['/prefix with space']
    site['ld_library_path_prepend'] = ['/site/lib']
    runtime = cc.runtime_text(site)
    assert 'type module' not in runtime and 'module load' not in runtime and 'MODULESHOME' not in runtime
    result = source_runtime(bash, tmp_path, site,
                            'set +u; OLD_PATH=$PATH; export LD_LIBRARY_PATH=/original/lib; '
                            'source "$1" || exit $?; [[ $- != *u* ]] || exit 5; '
                            '[[ "$PATH" == *":/prefix with space:$OLD_PATH" ]] || exit 6; '
                            'printf "%s\\n" "$LITERAL" "$SETUP_VALUE" "$LD_LIBRARY_PATH" '
                            '"$OMP_STACKSIZE" "$PYTHONUTF8" "$PYTHONIOENCODING" "$CONFONMR_DEFAULT_MEM_MARGIN_GB"')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [literal, 'works!', '/site/lib:/original/lib', '16G', '1', 'utf-8', '0']


def test_runtime_failure_restores_nounset(site, tmp_path, bash):
    profile = tmp_path/'unusable.sh'
    profile.write_text('return 9\n', encoding='utf-8', newline='\n')
    site['env_setup'] = [profile.as_posix()]
    result = source_runtime(bash, tmp_path, site, 'set -eu; if source "$1"; then exit 2; fi; [[ $- == *u* ]]')
    assert result.returncode == 0, result.stderr
    assert 'env_setup' in result.stderr


def test_gaussian_symlink_resolves_and_keeps_existing_environment(site, tmp_path, bash):
    real = tmp_path/'Gaussian home/g16/g16'
    real.parent.mkdir(parents=True)
    real.touch()
    link = tmp_path/'g16'
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip('host cannot create a symlink')
    site['software']['g16'] = str(link)
    script = 'set -eu; source "$1"; printf "%s\\n" "$g16root" "$GAUSS_EXEDIR"'
    fallback = source_runtime(bash, tmp_path, site, script)
    assert fallback.returncode == 0, fallback.stderr
    assert fallback.stdout.splitlines() == [str(real.resolve().parent.parent), str(real.resolve().parent)]
    preserved = source_runtime(bash, tmp_path, site, script, g16root='/user/root', GAUSS_EXEDIR='/user/g16')
    assert preserved.returncode == 0, preserved.stderr
    assert preserved.stdout.splitlines() == ['/user/root', '/user/g16']


def test_gaussian_profile_uses_resolved_g16_and_can_read_unset_vars(site, tmp_path, bash, monkeypatch):
    # The native symlink test above may be skipped on Windows without privilege.
    link = tmp_path/'g16'
    resolved = tmp_path/'real gaussian/g16/g16'
    profile = tmp_path/'vendor profile.sh'
    profile.write_text('[[ -z $vendor_optional ]] || return 2\nexport GAUSS_EXEDIR="$g16root/g16"\n',
                       encoding='utf-8', newline='\n')
    site['software']['g16'] = str(link)
    site['gaussian_profile'] = profile.as_posix()
    real_resolve = Path.resolve
    monkeypatch.setattr(Path, 'resolve', lambda path, *a, **kw:
                        resolved if path == link else real_resolve(path, *a, **kw))
    result = source_runtime(bash, tmp_path, site,
                            'set -eu; source "$1"; [[ $- == *u* ]]; printf "%s\\n" "$GAUSS_EXEDIR"')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f'{resolved.parent.parent}/g16']


def test_scheduler_cli_reads_bom_and_emits_contracts(site, tmp_path, monkeypatch, capsys):
    job = tmp_path/'job.json'
    job.write_text(json.dumps({'cores': 8, 'memory_gb': 24}), encoding='utf-8-sig')
    monkeypatch.setattr(cc, 'load_site', lambda: site)
    monkeypatch.setattr(cc, 'ROOT', tmp_path)
    monkeypatch.setattr(sys, 'stdin', StringIO('\n123.pbs.example.org\n'))
    assert cc.main(['scheduler-type']) is None
    assert capsys.readouterr().out == 'pbs\n'
    assert cc.main(['scheduler-args', str(job)]) is None
    scheduler_args = capsys.readouterr().out.splitlines()
    assert scheduler_args == cc.scheduler_arguments(site, {'cores': 8, 'memory_gb': 24})
    assert cc.main(['submit-cmd', str(job), 'one,two']) is None
    tag = 'b_'+sha256(b'one:two').hexdigest()[:8]
    assert json.loads(capsys.readouterr().out) == [
        'qsub', *scheduler_args, '-v', f'JOB_CONFIG={job.resolve()},CANDIDATE_SUBSET=one:two,BATCH_TAG={tag}',
        str(tmp_path/'run_nmr.pbs'),
    ]
    assert cc.main(['parse-job-id']) is None
    assert capsys.readouterr().out == '123.pbs.example.org\n'
    with pytest.raises(ValueError, match='Candidate subset'):
        cc.main(['submit-cmd', str(job), 'one;two'])


def test_doctor_json_does_not_leak_runtime_output(site, tmp_path, bash, monkeypatch, capsys):
    hook = tmp_path/'hook.sh'
    hook.write_text('echo "$PRIVATE_VALUE"\necho "$PRIVATE_VALUE" >&2\n', encoding='utf-8', newline='\n')
    site.update(env_setup=[hook.as_posix()], extra_env={'OTHER_SECRET': 'site-token'})
    monkeypatch.setenv('PRIVATE_VALUE', 'secret-from-runtime')
    monkeypatch.setattr(cc.shutil, 'which', lambda command: bash if command == 'bash' else None)
    monkeypatch.setattr(cc, 'load_site', lambda: site)
    output = tmp_path/'report.json'
    assert cc.main(['doctor', '--json', '--output', str(output)]) == 1  # resources missing
    text = capsys.readouterr().out
    assert json.loads(text) == json.loads(output.read_text(encoding='utf-8'))
    assert 'secret-from-runtime' not in text and 'site-token' not in text and str(tmp_path) not in text
    checks = json.loads(text)['checks']
    assert checks['runtime']['status'] == 'pass'
    assert checks['resources']['status'] == 'fail'
    assert all(set(item) == {'status', 'summary', 'detail', 'hint'} for item in checks.values())
