"""Sample one permitted Linux PBS process tree, never enumerate /proc.

cpu_pct = 100 per busy logical CPU. Thread deltas use only surviving tasks.
Short-lived children can disappear entirely between snapshots. No signals,
ptrace, scheduler commands, command lines or writes to the observed project.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import json
import math
import os
import re
import sys
import time

import nodeinfo


def _require(condition):
    if not condition:
        raise PermissionError


@contextmanager
def _process(pid):
    # Relative opens on a pinned directory cannot follow a recycled PID.
    directory = os.open(f"/proc/{pid}", os.O_RDONLY | os.O_DIRECTORY)
    try:
        def read(name):
            fd = os.open(name, os.O_RDONLY, dir_fd=directory)
            with os.fdopen(fd, "rb") as f:
                if name == "environ":
                    # Procfs provides no single-key lookup. Retain only PBS_JOBID.
                    return [entry[10:] for entry in f.read().split(b"\0")
                            if entry.startswith(b"PBS_JOBID=")]
                return f.read()

        def tasks():
            fd = os.open("task", os.O_RDONLY | os.O_DIRECTORY, dir_fd=directory)
            try:
                return [int(s) for s in os.listdir(fd) if s.isdecimal()]
            finally:
                os.close(fd)
        yield read, tasks
    finally:
        os.close(directory)


def _job():
    job = os.environ.get("PBS_JOBID", "")
    _require(sys.platform == "linux" and os.getuid() == os.geteuid()
             and re.fullmatch(r"[0-9]+(?:\[[0-9]*\])?(?:\.[a-zA-Z0-9][a-zA-Z0-9_-]*)+", job))
    with _process("self") as (read, _):
        cg = read("cgroup")
        _require(cg.strip() and read("environ") == [job.encode()])
    return os.getuid(), cg, job.encode()


def _kind(comm):
    name = comm.lower()
    if re.fullmatch(rb"orca(?:_[a-z0-9_]+)?", name):
        return "orca"
    if re.fullmatch(rb"python(?:[0-9.]+)?", name):
        return "python"
    if name in (b"xtb", b"crest", b"shermo", b"obabel", b"isostat", b"mpirun",
                b"prterun", b"mpiexec", b"orted", b"bash", b"sh"):
        return name.decode("ascii")
    return "other"


def _stat(raw):
    prefix, _, rest = raw.rpartition(b") ")
    fields = rest.split()  # Field 3 (state) onward.
    state = fields[0].decode("ascii")
    _require(state in tuple("RSDZTtXxKWPI"))
    return (_kind(prefix.partition(b"(")[2]), state, int(fields[1]),
            int(fields[19]), int(fields[11]) + int(fields[12]), int(fields[17]))


def _field(raw, name):
    for line in raw.splitlines():
        if line.startswith(name + b":"):
            return line.split(b":", 1)[1].strip()
    return b""


def _affinity(raw):
    # Use processor numbers transiently to distinguish threads pinned together.
    value = _field(raw, b"Cpus_allowed_list")
    cpus = set()
    if value:
        for part in value.split(b","):
            bounds = part.split(b"-")
            cpus.update(range(int(bounds[0]), int(bounds[-1]) + 1))
    return cpus


def _task(read, tid):
    prefix = f"task/{tid}/"
    _, state, _, birth, _, _ = _stat(read(prefix + "stat"))
    status = read(prefix + "status")
    try:
        sched = read(prefix + "schedstat").split()
    except FileNotFoundError:
        sched = []  # Optional kernel feature.
    counters = (int(sched[1]) if len(sched) >= 2 else None,
                *[int(v) if (v := _field(status, key)) else None
                  for key in (b"voluntary_ctxt_switches", b"nonvoluntary_ctxt_switches")])
    try:
        children = [int(v) for v in read(prefix + "children").split()]
    except FileNotFoundError:
        read(prefix + "stat")  # If the task exited, the caller skips it.
        raise PermissionError from None  # Live kernel lacks the children interface.
    return (tid, birth), state, _affinity(status), counters, children


def _changes(prev, now):
    common = prev.keys() & now.keys()
    out = {"matched_threads": len(common)}
    for i, key in enumerate(("runqueue_wait_s", "voluntary_switches", "involuntary_switches")):
        pairs = [(prev[t][i], now[t][i]) for t in common]
        out[key] = None
        if pairs and all(a is not None and b is not None and b >= a for a, b in pairs):
            inc = sum(b - a for a, b in pairs)
            out[key] = round(inc / 1e9, 6) if i == 0 else inc
    return out


def _tree(root, identity, seen, previous, hz):
    uid, group, job = identity
    pending, rows, current = [(root, None)], [], {}
    while pending:
        pid, parent = pending.pop()
        if pid in current or pid == os.getpid():
            continue
        try:
            with _process(pid) as (read, tasks):
                kind, state, ppid, birth, ticks, count = _stat(read("stat"))
                _require(seen.setdefault(pid, birth) == birth)
                if state in ("Z", "X", "x"):
                    continue
                _require(parent is None or parent == ppid)
                status = read("status")
                _require(_field(status, b"Uid").split() == [str(uid).encode()] * 4
                         and read("cgroup") == group and read("environ") == [job])
                stamp = time.monotonic()
                data, states, allowed, children, union = {}, Counter(), [], [], set()
                for tid in tasks():
                    try:
                        key, tstate, mask, values, kids = _task(read, tid)
                    except (FileNotFoundError, ProcessLookupError):
                        continue
                    states[tstate] += 1
                    data[key] = values
                    if mask:
                        allowed.append(len(mask))
                        union.update(mask)
                    children.extend(kids)
                _require(_stat(read("stat"))[3] == birth and read("cgroup") == group)
        except (FileNotFoundError, ProcessLookupError):
            continue
        pending.extend((child, pid) for child in children)
        current[pid] = stamp, ticks, data, kind
        start, old, prior, prior_kind = previous.get(pid, (stamp, ticks, {}, kind))
        cpu = None
        if stamp > start and ticks >= old and kind == prior_kind:
            cpu = round(100 * (ticks - old) / hz / (stamp - start), 2)
        rows.append(dict(kind=kind, state=state, threads=count, thread_states=dict(states),
                         affinity_cpus=len(_affinity(status)) or None,
                         thread_affinity_union=len(union) or None, thread_affinity_min=min(allowed, default=None),
                         thread_affinity_max=max(allowed, default=None), cpu_pct=cpu,
                         **_changes(prior if kind == prior_kind else {}, data)))
    return rows, current


def observe(pid, interval, samples):
    identity = _job()
    hz = os.sysconf("SC_CLK_TCK")
    seen, previous, before = {}, {}, None
    _require(pid != os.getpid())
    for i in range(samples):
        start = time.monotonic()
        node = nodeinfo.snapshot()
        _require(node["pbs_hosts"] == 1 and node["pbs_matches_node"] is True and _job() == identity)
        rows, previous = _tree(pid, identity, seen, previous, hz)
        if not rows:
            _require(i > 0)
            return
        payload = dict(sample=i + 1, time_unix_s=round(time.time(), 3), processes=rows,
                       node=node, delta=nodeinfo.delta(before, node) if before else None)
        print(json.dumps(payload, separators=(",", ":"), allow_nan=False), flush=True)
        before = node
        if i + 1 < samples:
            time.sleep(max(0., interval - (time.monotonic() - start)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--interval", type=float, default=10.)
    parser.add_argument("--samples", type=int, default=360)
    args = parser.parse_args()
    if not (args.pid > 0 and 1 <= args.interval <= 86400 and math.isfinite(args.interval)
            and args.samples > 0):
        parser.error("Use a positive PID and sample count and interval between 1 and 86400 s.")
    try:
        observe(args.pid, args.interval, args.samples)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, IndexError, AttributeError, OverflowError):
        print("Observation stopped. Cannot verify the live PBS tree or access required counters.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
