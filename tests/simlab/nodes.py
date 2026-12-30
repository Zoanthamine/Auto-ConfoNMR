"""Offline S04 replay. No paths, credentials, commands or user data accepted."""
from pathlib import Path
from tempfile import TemporaryDirectory

from . import node_environment, node_reports, node_runner


def _effects(q, root):
    return len(q.accepted()), sum(t["event"] == "worker" for t in node_runner.workers(root))


def _observe(q, root, method, *args):
    accepted, calculations = _effects(q, root)
    result = method(*args)
    after, workers = _effects(q, root)
    return dict(result, new_acceptances=after - accepted, recalculations=workers - calculations)


def replay():
    sample = node_environment.sample
    evidence = {
        "SIM-03": {"complete": sample("complete"), "personal": sample("complete", "personal")},
        "SIM-04": {key: sample(key) for key in ("missing-dependency", "missing-orca", "no-install")},
        "SIM-05": {}, "SIM-13": {}, "SIM-14": {}, "SIM-15": {},
    }
    for fault in ("prerequisite", "conflict", "license"):
        evidence["SIM-04"][fault] = sample("complete", fault)
    for fault in node_runner.CASES:
        with node_runner.run(fault) as (execution, work, q):
            if fault != "partial":
                evidence["SIM-05"][fault] = execution
            if fault not in ("ok", "partial"):
                continue
            for case in node_reports.CASES:
                if (fault == "partial") != (case == "partial"):
                    continue
                with TemporaryDirectory(prefix=node_environment.PREFIX) as tmp:
                    source = Path(tmp)
                    record = _observe(q, work, node_reports.publish, source, execution,
                                      execution["results"], case)
                    evidence["SIM-13"][case] = record
                    if case != "ok":
                        continue
                    for group, faults in (("SIM-15", ("full", "derived", "none", "revoked",
                                                      "before-register")),
                                          ("SIM-14", ("resume", "same-size", "changed"))):
                        for mode in faults:
                            evidence[group][mode] = _observe(
                                q, work, node_reports.transfer, source, record["pin"], mode)
    return evidence
