import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def shell():
    executable = shutil.which('bash')
    if os.name == 'nt' and (git := shutil.which('git')):
        git_bin = Path(git).parent.parent / 'usr/bin'
        # Git for Windows can bundle a Bash-compatible sh.exe but no bash.exe.
        for candidate in (git_bin / 'bash.exe', git_bin / 'sh.exe'):
            if candidate.is_file():
                executable = str(candidate)
                break
    if executable is None:
        pytest.skip('These tests require Bash')
    return executable


def write(path, text):
    path.write_text(text, encoding='utf-8', newline='\n')


def run(shell, cwd, *args, **overrides):
    env = dict(os.environ)
    for name in ('PBS_JOBID', 'PBS_O_WORKDIR', 'CONFONMR_SCHEDULER', 'CONFONMR_JOB_ID',
                 'CONFONMR_WORKDIR', 'CONFONMR_PYTHON', 'BATCH_TAG', 'CANDIDATE_SUBSET'):
        env.pop(name, None)
    env.update(PATH=os.pathsep.join((str(Path(shell).parent), env['PATH'])),
               TEST_PYTHON=Path(sys.executable).as_posix(), **overrides)
    return subprocess.run([shell, *map(str, args)], cwd=cwd, env=env,
                          capture_output=True, text=True, encoding='utf-8', timeout=20)


@pytest.fixture
def submit_project(tmp_path):
    shutil.copyfile(ROOT / 'submit.sh', tmp_path / 'submit.sh')
    write(tmp_path / 'job.json', '{}\n')
    write(tmp_path / 'cluster_runtime.sh', '''
CONFONMR_PYTHON="$TEST_PYTHON"
qsub() { printf '%s\\n' "$@" > qsub.argv; printf '%s\\n' "${TEST_QSUB_OUTPUT-123.pbs.site}"; }
sha256sum() { return 97; }
date() { return 97; }
''')
    write(tmp_path / 'nmrflow.py', '''
import sys
from pathlib import Path
assert sys.argv[1] == "check" and Path(sys.argv[2]).is_file()
''')
    write(tmp_path / 'cluster_config.py', '''
import os
import sys
if sys.argv[1] == "scheduler-type":
    scheduler = os.environ["TEST_SCHEDULER"]
    if scheduler == "legacy":
        sys.exit("error: argument action: invalid choice: 'scheduler-type'")
    if scheduler == "broken":
        sys.exit("cannot parse scheduler configuration")
    print(scheduler)
elif sys.argv[1] == "scheduler-args":
    print("-q\\nnormal\\n-l\\nselect=1:ncpus=4\\n-A\\naccount with spaces")
else:
    sys.exit(2)
''')
    return tmp_path


@pytest.mark.parametrize('scheduler', ['pbs', 'legacy'])
def test_pbs_submit_argv_and_metadata(shell, submit_project, scheduler):
    root = submit_project
    result = run(shell, root, 'submit.sh', 'job.json', 'c1,c2', TEST_SCHEDULER=scheduler)
    assert result.returncode == 0, result.stderr
    assert result.stdout == 'Submitted 123.pbs.site. Monitor with qstat -f 123.pbs.site\n'
    args = (root / 'qsub.argv').read_text(encoding='utf-8').splitlines()
    assert args[:7] == ['-q', 'normal', '-l', 'select=1:ncpus=4', '-A', 'account with spaces', '-v']
    config = (root / 'job.json').resolve().as_posix()
    tag = 'b_' + hashlib.sha256(b'c1:c2').hexdigest()[:8]
    assert args[7] == f'JOB_CONFIG={config},CANDIDATE_SUBSET=c1:c2,BATCH_TAG={tag}'
    assert args[8].replace('\\', '/').endswith('/run_nmr.pbs')
    assert len(args) == 9
    timestamp, job_id, recorded_config = (root / 'submissions.tsv').read_text(encoding='utf-8').strip().split('\t')
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d', timestamp)
    assert (job_id, recorded_config) == ('123.pbs.site', config)


@pytest.mark.parametrize(('output', 'job_id'), [
    (' \t\n 123[].pbs.site@server \r\nother output', '123[].pbs.site@server'),
    (' \n\t\n', None),
    ('not a job ID\n123.pbs.site', None),
])
def test_qsub_records_only_a_recognizable_first_line(shell, submit_project, output, job_id):
    root = submit_project
    result = run(shell, root, 'submit.sh', 'job.json', TEST_SCHEDULER='pbs', TEST_QSUB_OUTPUT=output)
    assert (root / 'qsub.argv').is_file()
    if job_id is None:
        assert result.returncode == 1
        assert 'check the queue before retrying' in result.stderr
        assert 'Submitted' not in result.stdout
        assert not (root / 'submissions.tsv').exists()
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith(f'Submitted {job_id}.')
        (row,) = (root / 'submissions.tsv').read_text(encoding='utf-8').splitlines()
        assert row.split('\t')[1] == job_id


@pytest.mark.parametrize(('scheduler', 'message'), [
    ('slurm', 'Scheduler slurm is not supported'),
    ('local', 'Scheduler local is not supported'),
    ('broken', 'cannot parse scheduler configuration'),
])
def test_non_pbs_or_error_never_invokes_qsub(shell, submit_project, scheduler, message):
    root = submit_project
    result = run(shell, root, 'submit.sh', 'job.json', TEST_SCHEDULER=scheduler)
    assert result.returncode != 0
    assert message in result.stderr
    assert not (root / 'qsub.argv').exists()
    assert not (root / 'submissions.tsv').exists()


@pytest.mark.parametrize(('busy', 'exit_code'), [(False, 0), (False, 23), (True, 1)])
def test_spooled_pbs_wrapper_runs_frozen_core_and_restores_exit_status(shell, tmp_path, busy, exit_code):
    root = tmp_path / '项目'
    workflow = root / 'workflow'
    workflow.mkdir(parents=True)
    shutil.copyfile(ROOT / 'run_nmr_core.sh', workflow / 'run_nmr_core.sh')
    pbs = (ROOT / 'run_nmr.pbs').read_text(encoding='utf-8')
    assert pbs.splitlines()[1:4] == ['#PBS -N ConfoNMR', '#PBS -j oe', '#PBS -S /bin/bash']
    write(tmp_path / 'spooled.pbs', pbs.replace('__PROJECT_WORKFLOW__', workflow.as_posix()))
    write(root / 'job.json', '\ufeff{"cores": 4}\n')
    write(workflow / 'cluster_runtime.sh', '''
CONFONMR_PYTHON="$TEST_PYTHON"
flock() { [[ "$*" == "-n"$'\\n'9 && "$TEST_BUSY" == 0 ]]; }
module() { printf 'unexpected-module-call\\n' >> "$TEST_TRACE"; return 12; }
''')
    # Fake CLI records the observed workflow entry, cwd, and environment only.
    write(workflow / 'nmrflow.py', '''
import json, os, pathlib, sys
with open(os.environ["TEST_TRACE"], "a", encoding="utf-8") as trace:
    trace.write(json.dumps([pathlib.Path.cwd().as_posix(), sys.argv[1:],
                            os.environ["CONFONMR_SCHEDULER"], os.environ["CONFONMR_JOB_ID"],
                            os.environ["OMP_NUM_THREADS"]]) + "\\n")
if sys.argv[1] == "run":
    sys.exit(int(os.environ["TEST_RUN_RESULT"]))
''')
    write(workflow / 'project_views.py', '''
import json, os, pathlib, sys
with open(os.environ["TEST_TRACE"], "a", encoding="utf-8") as trace:
    trace.write(json.dumps([pathlib.Path(sys.argv[1]).as_posix(), sys.argv[2]]) + "\\n")
''')
    trace = tmp_path / 'trace.jsonl'
    # Simulate tee for minimal Git Bash; no scheduler/compute tools run.
    result = run(shell, tmp_path, '-c', '''
tee() {
    while IFS= read -r line; do
        printf '%s\\n' "$line"
        printf '%s\\n' "$line" >> "$2"
    done
}
export -f tee
exec "$BASH" ./spooled.pbs
''', JOB_CONFIG=(root / 'job.json').as_posix(), PBS_JOBID='123.pbs.site',
        PBS_O_WORKDIR=tmp_path.as_posix(), TEST_TRACE=trace.as_posix(),
        CANDIDATE_SUBSET='c1:c2', BATCH_TAG='b_TEST', TEST_BUSY=str(int(busy)),
        TEST_RUN_RESULT=str(exit_code))
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert f'PBS运行结束，返回值：{exit_code}' in result.stdout
    (log,) = (root / '运行日志').glob('run_*_123.pbs.site.log')
    assert '作业：123.pbs.site' in log.read_text(encoding='utf-8')
    assert (root / 'job.json.b_TEST.run.lock').exists()
    commands = [json.loads(line) for line in trace.read_text(encoding='utf-8').splitlines()]
    expected = [] if busy else [
        [tmp_path.as_posix(), ['check', (root / 'job.json').as_posix()], 'pbs', '123.pbs.site', '4'],
        [tmp_path.as_posix(), ['run', (root / 'job.json').as_posix(), '--candidates', 'c1:c2'], 'pbs', '123.pbs.site', '4'],
    ]
    assert commands == [*expected, [root.as_posix(), '--copy']]


def test_prepare_reads_bom_site_file_with_python_fallback(shell, tmp_path):
    shutil.copyfile(ROOT / '00_new_project.sh', tmp_path / '00_new_project.sh')
    (tmp_path / 'config').mkdir()
    write(tmp_path / 'config/cluster.json', '\ufeff' + json.dumps({'python': Path(sys.executable).as_posix()}))
    write(tmp_path / 'project_console.py', 'import json, sys; print(json.dumps(sys.argv[1:]))\n')
    result = run(shell, tmp_path, '-c', '''
python3() { return 127; }
python() { "$TEST_PYTHON" "$@"; }
source ./00_new_project.sh "$@"
''', 'prepare-test', '项目')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ['prepare', '项目']


def test_spooled_extension_core_uses_only_its_frozen_runtime(shell, tmp_path):
    project = tmp_path/'project'
    workflow = project/'workflow'
    workflow.mkdir(parents=True)
    shutil.copyfile(ROOT/'run_nmr_core.sh', tmp_path/'spooled-wrapper.sh')
    write(project/'job.json', '{"cores": 2}\n')
    write(workflow/'cluster_runtime.sh', '''
CONFONMR_PYTHON="$TEST_PYTHON"
flock() { return 0; }
''')
    write(workflow/'cluster_config.py', '''
import sys
assert sys.argv[1] == 'runtime-context'
print('custom\\nmatched-job\\n')
''')
    write(workflow/'nmrflow.py', 'import os; assert os.environ["CONFONMR_JOB_ID"] == "matched-job"\n')
    write(workflow/'project_views.py', '')
    result = run(shell, tmp_path, '-c', '''
tee() { while IFS= read -r line; do printf '%s\\n' "$line"; done; }
export -f tee
exec "$BASH" ./spooled-wrapper.sh
''', JOB_CONFIG=(project/'job.json').as_posix(), CONFONMR_SCHEDULER='custom',
        CONFONMR_WORKFLOW_HOME=workflow.as_posix())
    assert result.returncode == 0, result.stdout + result.stderr
    assert '作业：matched-job' in result.stdout
    assert (project/'job.json.run.lock').is_file()
