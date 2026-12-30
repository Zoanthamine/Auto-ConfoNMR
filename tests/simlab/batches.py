"""Linux S05 probe. Only the isolated Bash fixture knows how to start a command.

The three observations are the simulator's own log, the frozen project's raw
journal, and the public read-only receipt view in a new interpreter.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys

from simlab import queue

_HOST = """
import json, sys
from pathlib import Path
project = Path(sys.argv[1])
sys.path.insert(0, str(project / 'workflow'))
import project_console as console
plan = json.loads(sys.argv[2])
"""
_CONFIRM = _HOST + "console.submit(project, 2, confirmation=plan)"
_RESOLVE = _HOST + """
admission = json.loads(sys.argv[3])
if (plan['groups'][1] != admission['candidates'] or plan['owner']['user'] != admission['user']
        or admission['site'] != 'lab.invalid'):
    raise ValueError('Unrelated simulator receipt')
job = admission['job_id']
def proof(request, batch):
    return dict(request=plan['request'], batch=2, owner=plan['owner'],
                candidates=admission['candidates'], finding='accepted', job_id=job,
                reference='simulation-admission-2', administrator='test-witness')
console.reconcile(project, plan['request'], 2, 'accepted', 'simulation-admission-2',
                  job=job, authority=proof)
"""


@contextmanager
def fixture(scheduler, names):
    from test_pbs_submission import SubmissionTest
    case = SubmissionTest("test_split_batches")
    try:
        case.setUp()
        case.project = case.root / "Batches"
        case.workflow = case.project / "workflow"
        case.job = case.project / "job.json"
        inputs = []
        for name in names:
            path = case.root / (name + '.xyz')
            path.write_text("1\nsynthetic\nHe 0 0 0\n", encoding='ascii')
            inputs.append(path)
        case.invoke(sys.executable, "-BS", case.root / "source/project_console.py",
                    "prepare", case.project, "--inputs", *inputs)
        scheduler.install(case)
        tools = case.root / 'bin'
        if (case.env["PATH"] != str(tools)
                or any(not (tools / name).is_file() or (tools / name).is_symlink()
                       for name in ('qsub', 'qstat', 'qdel', 'site-python'))):
            raise ValueError("Incomplete PBS fixture")
        yield case
    finally:
        case.doCleanups()


def view(case, action, *args):
    return case.invoke(sys.executable, "-BS", case.workflow / 'project_console.py',
                       action, case.project, *args).stdout


def preview(case):
    return json.loads(view(case, 'preview', '--batch-size', '2'))


def host(case, plan):
    return [sys.executable, '-BS', '-c', _CONFIRM, case.project, json.dumps(plan)]


def old(case):
    return ['bash', case.project / '01_submit.sh', '--batch-size', '2']


def contents(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest()
                                  if p.is_file() else None) for p in root.rglob('*')}


def observe(case):
    before = contents(case.project)
    journal = json.loads((case.project / 'pbs-requests.json').read_bytes())['requests']
    requests = {}
    rows = []
    for record in journal:
        alias = 'request-' + str(len(requests) + 1)
        key = record['request']
        if key in requests or len(key) != 64:
            raise ValueError('Inconsistent request identity')
        requests[key] = alias
        for index, (group, batch) in enumerate(zip(record['groups'], record['batches'], strict=True), 1):
            last = batch['events'][-1] if batch['events'] else {}
            rows.append([alias, index, group, last.get('state', 'unsent'), last.get('job_id')])
    public = []
    current = None
    for line in view(case, 'receipts').splitlines():
        if line.startswith('请求 '):
            current = requests[line.split()[1]]
        if line.startswith('批次 '):
            _, index, names, status, *tail = line.split()
            public.append([current, int(index), names.split('/'), status,
                           tail[0] if status == '已受理' else None])
    if contents(case.project) != before:
        raise AssertionError('Read-only query modified project')
    return {'journal': rows, 'display': public}


def race():
    # This barrier is in the private check double, after acquiring the project
    # gate and journalling the intent but before the first qsub.
    with queue.open_queue() as q, fixture(q, 'AB') as case:
        check = case.root / 'bin/site-python'
        with check.open('a', encoding='utf8') as stub:
            stub.write("""
if name == 'site-python' and args[1] == 'check':
    with open(Path.home() / 'enter', 'wb') as gate:
        gate.write(b'1')
    with open(Path.home() / 'resume', 'rb') as gate:
        if gate.read(1) != b'1': raise SystemExit(1)
""")
        for name in ('enter', 'resume'):
            os.mkfifo(case.root / name, mode=0o600)
        plan = preview(case)
        with (case.root / 'enter').open('r+b', buffering=0) as entered, \
                (case.root / 'resume').open('r+b', buffering=0) as resume, \
                subprocess.Popen(host(case, plan), cwd=case.root, env=case.env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) as first:
            try:
                if not select.select([entered], [], [], 20)[0] or entered.read(1) != b'1':
                    raise RuntimeError('Simulation barrier not reached')
                stop = observe(case)
                for entry in (host(case, plan), old(case)):
                    result = case.invoke(*entry, expected_exit=1)
                    if "holds the submission gate" not in result.stderr:
                        raise AssertionError("Unexpected denial")
                before = q.accepted()
            finally:
                resume.write(b'1')
                _, err = first.communicate(timeout=30)
            if first.returncode:
                raise RuntimeError(err.decode(errors='replace'))
        return dict(stop=stop, before=before, accepted=q.accepted(), events=q.events(), final=observe(case))


def interrupted(fault):
    with queue.open_queue() as q, fixture(q, 'ABCDE') as case:
        q.inject(2, fault)
        plan = preview(case)
        case.invoke(*host(case, plan), expected_exit=1)
        stop = observe(case)
        admitted = q.accepted()
        q.advance(3)
        case.invoke(*host(case, plan), expected_exit=1)
        if fault == 'lost':
            case.invoke(*old(case), expected_exit=1)
            case.invoke(sys.executable, '-BS', '-c', _RESOLVE, case.project,
                        json.dumps(plan), json.dumps(admitted[1]))
        before = q.accepted()
        new = preview(case)
        case.invoke(*host(case, new))
        return dict(stop=stop, admitted=admitted, before=before, confirmed=new['groups'],
                    accepted=q.accepted(), events=q.events(), final=observe(case))


def conflict():
    with queue.open_queue() as q, fixture(q, 'ABC') as case:
        q.inject(2, 'reject')
        case.invoke(*old(case), expected_exit=1)
        admitted = q.accepted()
        job = admitted[0]['job_id']
        q.inject(1, 'mixed')
        before = contents(case.project)
        mixed = view(case, 'observe')
        q.advance(5)
        missing = view(case, 'observe')
        changed = contents(case.project) != before
        for name, candidates in [('SUBMISSION.json', ['A', 'B']), ('提交记录.json', ['C'])]:
            row = dict(job_id=job, candidates=candidates)
            (case.project / name).write_text(json.dumps(row if name == 'SUBMISSION.json' else [row]),
                                              encoding='utf8')
        before = contents(case.project)
        conflict_text = view(case, 'receipts')
        return dict(conflict='提交记录冲突，待核实' in conflict_text,
                    mixed='状态无法核实' in mixed, missing='已不在调度器记录' in missing,
                    changed=changed or contents(case.project) != before,
                    admitted=admitted, accepted=q.accepted(), events=q.events())


def replay():
    if not __debug__ or sys.platform != 'linux':
        raise RuntimeError('Linux Bash required for frozen product comparison')
    return {'SIM-07': race(), 'SIM-08': interrupted('lost'), 'SIM-09': interrupted('reject'),
            'SIM-10': conflict()}
