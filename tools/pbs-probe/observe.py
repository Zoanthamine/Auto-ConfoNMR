"""Sample one permitted Linux PBS process tree, never enumerate /proc.

cpu_pct = 100 per busy logical CPU. Thread deltas use only surviving tasks.
Short-lived children can disappear entirely between snapshots. No signals,
ptrace, scheduler commands, command lines or writes to the observed project.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import PurePosixPath
import re
import sys
import time

import nodeinfo
from probe import stage_kind


def _require(condition):
    if not condition:
        raise PermissionError


@contextmanager
def _process(pid):
    # Relative opens on a pinned directory cannot follow a recycled PID.
    directory = os.open(f"/proc/{pid}", os.O_RDONLY | os.O_DIRECTORY)
    try:
        def read(name):
            if name == "cwd":
                return os.readlink(name, dir_fd=directory)
            fd = os.open(name, os.O_RDONLY, dir_fd=directory)
            with os.fdopen(fd, "rb") as f:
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


def _initial(raw):
    """Filter /proc/.../environ immediately. This is exec-time, not live BLAS/Torch state."""
    present = (b"OMP_PLACES", b"GOMP_CPU_AFFINITY", b"KMP_AFFINITY")
    threads = {key.decode("ascii") + "_set": False for key in present}
    jobs, mpi = [], False
    for entry in raw.split(b"\0"):
        key, _, value = entry.partition(b"=")
        if key == b"PBS_JOBID":
            jobs.append(value)
        elif key == b"OMPI_COMM_WORLD_RANK" and re.fullmatch(rb"[0-9]{1,7}", value):
            mpi = True
        elif key in present:
            threads[key.decode("ascii") + "_set"] = True
        elif key == b"OMP_PROC_BIND":
            modes = [v.strip().lower() for v in value.split(b",", 8)]
            valid = (b"master", b"primary", b"close", b"spread")
            if modes in ([b"true"], [b"false"]) or (len(modes) <= 8 and all(m in valid for m in modes)):
                threads["OMP_PROC_BIND"] = [m.decode("ascii") for m in modes]
        elif key == b"OMP_NUM_THREADS" and re.fullmatch(rb"\s*\d{1,7}(?:\s*,\s*\d{1,7}){0,7}\s*", value):
            threads["OMP_NUM_THREADS"] = [int(n) for n in value.split(b",")]
        elif key in (b"OMP_THREAD_LIMIT", b"OMP_MAX_ACTIVE_LEVELS", b"MKL_NUM_THREADS",
                    b"OPENBLAS_NUM_THREADS", b"BLIS_NUM_THREADS", b"NUMEXPR_NUM_THREADS"):
            if re.fullmatch(rb"[0-9]{1,7}", value):
                threads[key.decode("ascii")] = int(value)
    return jobs, threads, mpi


def _job():
    job = os.environ.get("PBS_JOBID", "")
    _require(sys.platform == "linux" and os.getuid() == os.geteuid()
             and re.fullmatch(r"[0-9]+(?:\[[0-9]*\])?(?:\.[a-zA-Z0-9][a-zA-Z0-9_-]*)+", job))
    with _process("self") as (read, _):
        cg = read("cgroup")
        _require(cg.strip() and _initial(read("environ"))[0] == [job.encode()])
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


def _stage(cwd, candidates):
    """Keep only classified cwd suffixes and a session-local candidate ordinal."""
    stage = stage_kind(cwd)
    if stage == "other":
        return stage, None
    for folder in PurePosixPath(cwd).parents:
        if folder.name in ("sampling", "conformers"):
            key = hashlib.sha256(os.fsencode(str(folder.parent))).digest()
            return stage, candidates.setdefault(key, len(candidates) + 1)
    return stage, None


def _task(read, tid):
    prefix = f"task/{tid}/"
    _, state, _, birth, ticks, _ = _stat(read(prefix + "stat"))
    status = read(prefix + "status")
    try:
        sched = read(prefix + "schedstat").split()
    except FileNotFoundError:
        sched = []  # Optional kernel feature.
    counters = (int(sched[1]) if len(sched) >= 2 else None,
                *[int(v) if (v := _field(status, key)) else None
                  for key in (b"voluntary_ctxt_switches", b"nonvoluntary_ctxt_switches")], ticks)
    try:
        children = [int(v) for v in read(prefix + "children").split()]
    except FileNotFoundError:
        read(prefix + "stat")  # If the task exited, the caller skips it.
        raise PermissionError from None  # Live kernel lacks the children interface.
    return (tid, birth), state, _affinity(status), counters, children


def _changes(prev, now):
    common = prev.keys() & now.keys()
    out = {"matched_threads": len(common)}
    out["threads_with_cpu_ticks"] = sum(now[t][3] > prev[t][3] for t in common) if common else None
    for i, key in enumerate(("runqueue_wait_s", "voluntary_switches", "involuntary_switches")):
        pairs = [(prev[t][i], now[t][i]) for t in common]
        out[key] = None
        if pairs and all(a is not None and b is not None and b >= a for a, b in pairs):
            inc = sum(b - a for a, b in pairs)
            out[key] = round(inc / 1e9, 6) if i == 0 else inc
    return out


def _member(read, pid, parent, identity, seen):
    """Recheck a transient exec/exit on the same pinned proc directory, once."""
    uid, group, job = identity
    for attempt in range(2):
        if attempt:
            time.sleep(.01)
        kind, state, ppid, birth, ticks, count = _stat(read("stat"))
        born, seq = seen.setdefault(pid, (birth, len(seen) + 1))
        _require(born == birth)
        if state in ("Z", "X", "x"):
            return None
        _require(parent is None or parent == ppid)
        status = read("status")
        _require(_field(status, b"Uid").split() == [str(uid).encode()] * 4
                 and read("cgroup") == group)
        try:
            jobs, initial, mpi = _initial(read("environ"))
        except PermissionError:
            continue
        if not jobs:
            continue
        _require(jobs == [job])  # A conflicting job is never retried.
        try:
            cwd = read("cwd") if kind in ("xtb", "orca", "crest") else None
        except PermissionError:
            continue
        return kind, state, birth, ticks, count, seq, status, initial, mpi, cwd
    raise PermissionError


def _tree(root, identity, seen, previous, hz, candidates):
    group = identity[1]
    pending, rows, current, masks = [(root, None)], [], {}, {}
    while pending:
        pid, parent = pending.pop()
        if pid in current or pid == os.getpid():
            continue
        try:
            with _process(pid) as (read, tasks):
                member = _member(read, pid, parent, identity, seen)
                if member is None:
                    continue
                kind, state, birth, ticks, count, seq, status, initial, mpi, cwd = member
                role = "orca_mpi" if kind == "orca" and mpi else kind
                stage, candidate = _stage(cwd, candidates) if cwd else ("other", None)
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
                final = _stat(read("stat"))
                if final[1] in ("Z", "X", "x"):
                    continue
                _require(final[3] == birth and read("cgroup") == group)
        except (FileNotFoundError, ProcessLookupError):
            continue
        pending.extend((child, pid) for child in children)
        # A new role (exec) or a change of stage should not absorb prior CPU time.
        tag = role, stage, candidate
        leader = _affinity(status)
        current[pid] = stamp, ticks, data, tag, leader
        start, old, prior, prior_tag, last_leader = previous.get(pid, (stamp, ticks, {}, tag, None))
        parent_leader = current[parent][4] if parent is not None else None
        cpu = None
        if stamp > start and ticks >= old and tag == prior_tag:
            cpu = round(100 * (ticks - old) / hz / (stamp - start), 2)
        masks.setdefault(role, set()).update(union)
        rows.append(dict(kind=kind, role=role, process_seq=seq,
                         parent_seq=seen[parent][1] if parent is not None else None,
                         stage=stage, first_seen_candidate=candidate, initial_threads=initial,
                         state=state, threads=count, thread_states=dict(states),
                         affinity_cpus=len(leader) or None,
                         main_affinity_changed=(leader != last_leader if leader and last_leader else None),
                         parent_main_affinity_same=(leader == parent_leader if leader and parent_leader else None),
                         thread_affinity_union=len(union) or None, thread_affinity_min=min(allowed, default=None),
                         thread_affinity_max=max(allowed, default=None), cpu_pct=cpu,
                         **_changes(prior if tag == prior_tag else {}, data)))
    # MPI processes can share the same cores. Never add affinity counts.
    by_role = {}
    for role, mask in masks.items():
        members = [r for r in rows if r["role"] == role]
        cpus = [r["cpu_pct"] for r in members if r["cpu_pct"] is not None]
        by_role[role] = dict(processes=len(members), measured_processes=len(cpus),
                             thread_affinity_union=len(mask) or None,
                             cpu_pct=round(sum(cpus), 2) if cpus else None)
    return rows, current, by_role


def observe(pid, interval, samples):
    identity = _job()
    hz = os.sysconf("SC_CLK_TCK")
    seen, previous, candidates = {}, {}, {}
    before, last_start = None, None
    _require(pid != os.getpid())
    for i in range(samples):
        start = time.monotonic()
        node = nodeinfo.snapshot()
        _require(node["pbs_hosts"] == 1 and node["pbs_matches_node"] is True and _job() == identity)
        rows, previous, by_role = _tree(pid, identity, seen, previous, hz, candidates)
        if not rows:
            _require(i > 0)
            return
        payload = dict(sample=i + 1, time_unix_s=round(time.time(), 3), processes=rows, by_role=by_role,
                       interval_s=round(start-last_start, 6) if last_start is not None else None,
                       node=node, delta=nodeinfo.delta(before, node) if before else None)
        print(json.dumps(payload, separators=(",", ":"), allow_nan=False), flush=True)
        before, last_start = node, start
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
