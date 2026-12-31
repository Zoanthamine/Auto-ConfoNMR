"""External expectations for S05. No product or simulator imports.

The fixture clock, submission order and synthetic report bytes are fixed inputs.
Compare each channel to that baseline, not just to another channel's answer.
"""
import copy
import hashlib
import json

NOTICE = "隔离模拟，未连接生产站点，未执行科学实算。"
FILES = ["report.html", "table.csv", "raw.bin"]
DIGESTS = {
    "report.html": (50, "4dc3c70d5964c83280ae00ca522383cfd8d8a4dffd55dbf5dc5095a6140ceb64"),
    "table.csv": (66, "db60e0aafdbd8ce50e9f78f97a5b2760d3c02b700ca4de03495f86f35856e18f"),
    "raw.bin": (199, "9028ad401a7aa96e2c754555e81b87e48d586dba933ea7f6c40356abacf3d76b"),
}
PIN = "04e557c170cf4a1eb66de84063c3b0e5b13084ee5f13a133b92029026a8891f0"
JOBS = [["A", "B"], ["C", "D"], ["E"]]
LABELS = dict(accepted="已受理", rejected="明确拒绝", unknown="待核实", unsent="未发送")
SCHEDULE = {
    "SIM-07": "listing accepted",
    "SIM-08": "listing accepted lost advanced listing finished listing finished listing finished finished accepted",
    "SIM-09": "listing accepted rejected advanced listing finished listing finished accepted accepted",
    "SIM-10": "listing accepted rejected mixed advanced missing",
}
LIFECYCLE = {
    "SIM-10": "accepted mixed wrong-id advanced missing",
    "SIM-11": "accepted accepted advanced R foreign invalid advanced finished finished accepted advanced R revoked denied R",
    "SIM-12": "accepted accepted advanced R cancelling E advanced cancelled R",
}
# Each entry binds one clock, caller and target to a specific operation.
QUEUE_STEPS = {
    "SIM-10": "0s1 0q1 0q1 5t5 5q1",
    "SIM-11": "0s1 0sx 1t1 1q1 1dx 1di 3t3 3d1 3q1 3s2 4t4 4q2 4r2 4d2 4q2",
    "SIM-12": "0s1 0s2 1t1 1q1 1d1 1q1 2t2 2q1 2q2",
}


class Difference(ValueError):
    pass


def equal(value, expected, label):
    if encode(value) != encode(expected):
        raise Difference(label)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def fingerprint(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def check_queue(row, outcomes, groups, key):
    equal([e["result"] for e in row["events"]], outcomes.split(), key + "/order")
    admissions = row["accepted"]
    equal([item["candidates"] for item in admissions], groups, key + "/admissions")
    positive = [e for e in row["events"] if e["command"] == "qsub" and e["result"] != "rejected"]
    equal(len(positive), len(groups), key + "/qsub")
    number = 0
    for group, item, event in zip(groups, admissions, positive, strict=True):
        foreign = group == ["X"]
        number += int(not foreign)
        job = "1.other.test" if foreign else f"{number}.pbs.test"
        user = "other-user" if foreign else "pbs-user"
        equal([item['job_id'], item['user'], item['site'], item['queue']],
              [job, user, 'lab.invalid', 'pub_cpu'], key + "/binding")
        equal([event['target'], event['user'], event['site'], event['affected'], event['tick']],
              [job, user, 'lab.invalid', group, item["tick"]], key + "/events")


def check_scheduler(data):
    groups = {"SIM-10": JOBS[:1], "SIM-11": [["C", "D"], ["X"], ["C", "D"]], "SIM-12": JOBS[1:]}
    equal(sorted(data), sorted(LIFECYCLE), "queue coverage")
    for key, sequence in LIFECYCLE.items():
        entry = data[key]
        check_queue(entry, sequence, groups[key], key)
        for event, step in zip(entry["events"], QUEUE_STEPS[key].split(), strict=True):
            tick, operation, number = step
            command = dict(s="qsub", q="qstat", d="qdel", t="clock", r="revoke")[operation]
            user = "other-user" if step == "0sx" else "pbs-user"
            target = number if operation == 't' else {"x": "1.other.test", "i": "1"}.get(
                number, number + ".pbs.test")
            equal([event[k] for k in ("tick", "command", "target", "user", "site")],
                  [int(tick), command, target, user, 'lab.invalid'], key + "/identity")
        deletes = [e for e in entry["events"] if e["command"] == "qdel"]
        equal([e["result"] for e in deletes],
              {"SIM-10": [], "SIM-11": ["foreign", "invalid", "finished", "denied"],
               "SIM-12": ["cancelling"]}[key], key + "/cancel")
        equal([[e["target"], e["affected"]] for e in deletes if e["affected"]],
              [["1.pbs.test", ["C", "D"]]] if key == "SIM-12" else [], key + "/scope")


def batch(request, index, group, state, job=None):
    return [f"request-{request}", index, group, state, f"{job}.pbs.test" if job else None]


def check_view(view, rows, key):
    equal(view["journal"], rows, key + "/journal")
    public = [[r, i, group, LABELS[state], job] for r, i, group, state, job in rows]
    equal(view["display"], public, key + "/display")


def check_product(data):
    equal(sorted(data), sorted(SCHEDULE), "Linux product coverage")
    first = batch(1, 1, JOBS[0], 'accepted', 1)
    last = batch(1, 3, JOBS[2], 'unsent')
    for key, sequence in SCHEDULE.items():
        row = data[key]
        check_queue(row, sequence, JOBS if key in ('SIM-08', 'SIM-09') else JOBS[:1], key)
        if key == 'SIM-07':
            equal(row['before'], [], key + "/gate")
            check_view(row['stop'], [batch(1, 1, JOBS[0], 'unknown')], key)
            check_view(row['final'], [first], key)
        elif key == "SIM-10":
            equal(row["admitted"], row["accepted"], key + "/admissions")
            equal([row[x] for x in ('conflict', 'mixed', 'missing', 'changed')],
                  [True, True, True, False], key + "/read-only")
        else:
            lost = key == 'SIM-08'
            count = 2 if lost else 1
            equal(row["admitted"], row["accepted"][:count], key + "/stop")
            equal(row["before"], row["admitted"], key + "/duplicate")
            equal(row["confirmed"], JOBS[count:], key + "/retry")
            middle = batch(1, 2, JOBS[1], 'unknown' if lost else 'rejected')
            check_view(row["stop"], [first, middle, last], key)
            if lost:
                middle = batch(1, 2, JOBS[1], 'accepted', 2)
            new = [batch(2, i + 1, group, 'accepted', count + i + 1)
                   for i, group in enumerate(JOBS[count:])]
            check_view(row["final"], [first, middle, last, *new], key)


def check_files(row, allowed, received, version, key, *, partial=False):
    equal(row["version"], version, key + "/version")
    equal(row["readable"], version == 'v2', key + "/readable")
    equal(row['allowed'], allowed, key + "/policy")
    equal(row['received'], received, key + "/received")
    files = {f: dict(size=DIGESTS[f][0], sha256=DIGESTS[f][1]) for f in received}
    if partial:
        files["raw.bin.part"] = dict(size=99, sha256="f96d4e0f092ede9072fa1e79f5b13f17cdb769ecdad16e966fa9a1adfa84745b")
    equal(row['files'], files, key + "/content")
    attempts = [(e['name'], e['bytes'], e['sha256']) for e in row['events'] if e['event'] == 'receive']
    transfers = [(f, *DIGESTS[f]) for f in received]
    if key == 'SIM-14':
        transfers = transfers[:2] + [('raw.bin', 99, 'f96d4e0f092ede9072fa1e79f5b13f17cdb769ecdad16e966fa9a1adfa84745b')]
        transfers.extend((f, *DIGESTS[f]) for f in row['retry'])
    equal(attempts, transfers, key + '/transfers')
    equal([e['version'] for e in row['events'] if e['event'] == 'register'],
          ['v2'] if version == 'v2' else [], key + '/registration')
    if row['reason'] == 'revoked':
        equal([e["event"] for e in row['events']], ['check'] + ['receive'] * len(received) + ['revoke'],
              key + '/revocation')


def check_workers(row, reason=None, partial=False):
    trace = [dict(source='synthetic', event='check', reason=reason)]
    if reason is None:
        trace.extend(dict(source='synthetic', event='worker', candidate=c, failed=partial and c == 'B')
                     for c in ('A', 'B'))
    trace.append(dict(source='synthetic', event='finish'))
    equal(row['trace'], trace, 'node/trace')
    equal(row['source'], 'synthetic', 'node/source')


def check_nodes(data, layer):
    groups = {
        "SIM-03": "complete personal",
        "SIM-04": "missing-dependency missing-orca no-install prerequisite conflict license",
        "SIM-05": "ok nodefile slots split memory shared noexec mpi login-only version license",
        "SIM-13": "ok missing missing-result stale damaged wrong-sample untagged partial",
        "SIM-14": "resume same-size changed", "SIM-15": "full derived none revoked before-register",
    }
    equal(sorted(data), sorted(groups), "node coverage")
    for key, cases in groups.items():
        equal(sorted(data[key]), sorted(cases.split()), key + "/coverage")
        for name, row in data[key].items():
            if key in ('SIM-03', 'SIM-04'):
                equal([row['installed'], row['retry_installed'], row['orca_uploads']],
                      [["crest"] if name == 'missing-dependency' else [], [], 0], key + "/install")
            elif key == 'SIM-05':
                equal([row['layer'], row['reason'], row['ran'], row['accepted']],
                      [layer, None if name == 'ok' else name, ['A', 'B'] if name == 'ok' else [], 1],
                      key + "/worker")
                check_workers(row, row['reason'])
                equal([e['result'] for e in row['events']], ['accepted', 'advanced', 'R', 'advanced', 'finished'],
                      key + "/queue")
            else:
                equal([row['source'], row['scientific'], row['new_acceptances'], row['recalculations']],
                      ['synthetic', False, 0, 0], key + "/provenance")
                equal(row['previous_intact'], True, key + "/previous")
                if key != 'SIM-13' or name == 'ok':
                    equal(row['pin'], PIN, key + "/pin")
                if key == 'SIM-13':
                    check_workers(row, partial=name == "partial")
                    equal([row['manifest_version'], row['manifest_source']],
                          ['v1' if name == 'stale' else 'v2', None if name == 'untagged' else 'synthetic'],
                          key + "/manifest")
                    equal([row['queue_ended'], row['version'], row['readable']],
                          [True, 'v2' if name == 'ok' else 'v1', False], key + "/publication")
                    equal(row['verified'], name not in ('partial', 'missing-result'), key + "/valid")
                    equal(row['reason'], {'ok': None, 'partial': 'failed'}.get(name, name), key + "/reason")
                elif key == 'SIM-14':
                    equal(row['retry'], {"resume": FILES[2:], "same-size": FILES[1:], "changed": []}[name],
                          key + "/resume")
                    changed = name == "changed"
                    equal(row['reason'], 'manifest-changed' if changed else None, key + "/reason")
                    check_files(row, FILES, FILES[:2] if changed else FILES, 'v1' if changed else 'v2',
                                key, partial=changed)
                else:
                    count = {"full": 3, "derived": 2, "none": 0, "revoked": 1, "before-register": 3}[name]
                    version = 'v2' if name in ('full', 'derived') else 'v1'
                    equal(row['reason'], None if version == 'v2' else 'on-site' if name == 'none' else 'revoked',
                          key + "/reason")
                    check_files(row, FILES[:count], FILES[:count], version, key)


def check_transport(data):
    identity, transfer = data['SIM-02'], data['SIM-06']
    equal(identity['events'], ['pinned', 'host-changed:verify-again', 'account-denied', 'key-denied',
          'revoked', 'second-factor-denied', 'simulated-challenge-ok', 'jump-unavailable', 'same-subject'],
          'SIM-02/auth')
    equal([identity['uploads'], identity['wrong_subject_writes']], [0, 0], 'SIM-02/writes')
    equal(transfer['events'], ['read-only-denied', 'link-denied', 'traversal-denied', 'quota-denied',
          'unknown-data-denied', 'partial-denied', 'disconnected', 'prefix-verified',
          'same-size-digest-denied', 'original-frozen'], 'SIM-06/steps')
    equal([transfer[k] for k in ('accepted', 'bad_activations', 'bytes', 'interrupted_at', 'quota', 'writes')],
          [0, 0, 27, 9, 18, [[0, 9], [9, 9], [9, 9]]], 'SIM-06/transfer')
    equal(transfer['digest'], 'df5ff142fed2a9fe7a85edf7b9bf2671c2bf28bdd0b84c067253d2be6c195c6a',
          'SIM-06/digest')
    equal([data['cleanup']['removed'], data['cleanup']['sessions'], data['handshake']['sftp']],
          [True, 0, 3], "SFTP cleanup")
    equal(data["isolation"], dict(loopback=10, external_connections=0, processes=0,
                                  real_pbs=0, real_orca=0), "SFTP isolation")


def verify(row, mode, layer):
    expected = ['isolation', 'queue', 'nodes', 'release']
    if mode in ('endpoint', 'full'):
        expected.append('transport')
    if mode == 'full':
        expected.append('product')
    equal(sorted(row), sorted(expected), "required layers")
    iso = row['isolation']
    equal(sorted(iso["refusals"]), sorted("endpoint identity path agent proxy missing substitution".split()),
          'SIM-01/coverage')
    for item in iso['refusals'].values():
        equal(item['status'], 'refused', 'SIM-01/refusal')
        equal(item['real'], dict(connections=0, qsub=0, pbs=0, orca=0, processes=0, files=0),
              'SIM-01/boundary')
        equal(item["simulation"], dict(calls=0, accepted=0, cancelled=0, processes=0, bytes=0,
              qsub=0, orca=0, uploads=0, installs=0), 'SIM-01/effects')
    equal(iso['monitor-off']['status'], 'untested', 'SIM-01/monitor')
    equal(iso['calibration']['status'], 'observed', 'SIM-01/control')
    equal(iso['calibration']['simulation'], dict(calls=5, accepted=1, cancelled=1, processes=1,
          bytes=4, qsub=1, orca=0, uploads=1, installs=0), 'SIM-01/calibration')
    equal(iso['monitor-off']['real'], None, 'SIM-01/unobserved')
    for signal in ('qsub', 'qstat', 'connections', 'orca'):
        rejected = iso['injected-audit-events'][signal]
        equal([rejected['status'], rejected['real']['pbs' if signal == 'qstat' else signal]],
              ['failed', 1], 'SIM-01/alarms')
    check_scheduler(row['queue'])
    check_nodes(row['nodes'], layer)
    if 'product' in expected:
        check_product(row['product'])
    if 'transport' in expected:
        check_transport(row['transport'])
    equal(row['release']['rejections'], dict(address="simulation residue", key="simulation residue",
          marker="simulation residue", queue="queue double", config="reserved root"), "SIM-16/release")
    # V6.2 adds four kernel modules, two setup modules and three GUI files.
    equal(row['release']['packages'], dict(desktop=239, remote=146, snapshot=100), 'package inventory')


def corruptions(row, extra):
    alarms = []
    for expected in ("SIM-08/admissions", "SIM-15/version"):
        trial = copy.deepcopy(row)
        if expected.endswith('/admissions'):
            trace = trial['product']['SIM-08']
            trace['accepted'].append(extra)
        else:
            trial['nodes']['SIM-15']['full']['version'] = 'v1'
        try:
            verify(trial, 'full', 'bash')
        except Difference as exc:
            equal(str(exc), expected, 'wrong detector')
            alarms.append(str(exc))
        else:
            raise Difference('SIM-16/undetected')
    return alarms
