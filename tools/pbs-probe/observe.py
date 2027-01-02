"""Sample one permitted Linux PBS process tree, never enumerate /proc.

cpu_pct = 100 per busy logical CPU. Thread deltas use only surviving tasks.
Short-lived children can disappear entirely between snapshots. No signals,
ptrace, scheduler commands, command lines or writes to the observed project.
"""
import argparse
from collections import Counter, namedtuple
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
import numa_topology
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

        read.directory = directory

        def tasks():
            fd = os.open("task", os.O_RDONLY | os.O_DIRECTORY, dir_fd=directory)
            try:
                return [int(s) for s in os.listdir(fd) if s.isdecimal()]
            finally:
                os.close(fd)
        yield read, tasks
    finally:
        os.close(directory)


def _environment(raw):
    """Filter /proc/.../environ immediately. This is exec-time, not live BLAS/Torch state."""
    present = (b"OMP_PLACES", b"GOMP_CPU_AFFINITY", b"KMP_AFFINITY")
    threads = {key.decode("ascii") + "_set": False for key in present}
    jobs, ranks, sizes = [], [], []
    for entry in raw.split(b"\0"):
        key, _, value = entry.partition(b"=")
        if key == b"PBS_JOBID":
            jobs.append(value)
        elif key in (b"OMPI_COMM_WORLD_RANK", b"OMPI_COMM_WORLD_SIZE"):
            values = ranks if key == b"OMPI_COMM_WORLD_RANK" else sizes
            values.append(int(value) if re.fullmatch(rb"[0-9]{1,7}", value) else None)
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
    mpi = None
    if any(rank is not None for rank in ranks):
        # Keep the old role classification, but don't trust repeated keys.
        size = sizes[0] if len(sizes) == 1 and sizes[0] else None
        rank = ranks[0] if len(ranks) == 1 else None
        if rank is not None and size is not None and rank >= size:
            rank = None
        mpi = rank, size
    return jobs, threads, mpi


def _initial(raw):
    jobs, threads, mpi = _environment(raw)
    return jobs, threads, mpi is not None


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
    return numa_topology.cpulist(_field(raw, b"Cpus_allowed_list"))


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
    raw = read(prefix + "stat")
    _, state, _, birth, ticks, _ = _stat(raw)
    # delayacct_blkio_ticks is field 42. Use per-task values, not just the leader.
    fields = raw.rpartition(b") ")[2].split()
    blocked = int(fields[39]) if len(fields) > 39 and fields[39].isdigit() else None
    try:
        status = read(prefix + "status")
    except PermissionError:
        # Optional per-thread counters. Process identity is checked separately
        # by _member and must still succeed, as must the children interface.
        status = b""
    try:
        sched = read(prefix + "schedstat").split()
    except (FileNotFoundError, PermissionError):
        sched = []  # Optional kernel feature.
    counters = (int(sched[1]) if len(sched) >= 2 and sched[1].isdigit() else None,
                *[int(v) if (v := _field(status, key)) else None
                  for key in (b"voluntary_ctxt_switches", b"nonvoluntary_ctxt_switches")],
                ticks, blocked)
    try:
        children = [int(v) for v in read(prefix + "children").split()]
    except FileNotFoundError:
        read(prefix + "stat")  # If the task exited, the caller skips it.
        raise PermissionError from None  # Live kernel lacks the children interface.
    return (tid, birth), state, _affinity(status), counters, children, status


def _changes(prev, now, hz):
    common = prev.keys() & now.keys()
    out = {"matched_threads": len(common)}
    out["threads_with_cpu_ticks"] = sum(now[t][3] > prev[t][3] for t in common) if common else None
    for i, key, scale in ((0, "runqueue_wait_s", 1e9), (1, "voluntary_switches", None),
                          (2, "involuntary_switches", None), (4, "blkio_delay_s", hz)):
        pairs = [(prev[t][i], now[t][i]) for t in common]
        out[key] = None
        if pairs and all(a is not None and b is not None and b >= a for a, b in pairs):
            inc = sum(b - a for a, b in pairs)
            out[key] = round(inc / scale, 6) if scale else inc
    return out


def _io_counts(read):
    """Process-wide logical and storage counters. Never infer a particular mount."""
    try:
        raw = read("io")
    except (FileNotFoundError, PermissionError):
        raw = b""
    counts = {}
    for key in ("read_bytes", "write_bytes", "rchar", "wchar"):
        value = _field(raw, key.encode("ascii"))
        counts["io_" + key] = int(value) if value.isdigit() else None
    return counts


def _io_changes(old, new):
    return {key: val - old[key] if val is not None and old.get(key) is not None
            and val >= old[key] else None for key, val in new.items()}


_Reading = namedtuple("_Reading", "stamp ticks data tag leader union io numa")
_Placement = namedtuple("_Placement", "topology total known stable")
_NUMA_ROLES = ("xtb", "orca", "orca_mpi")


def _numa_summary(previous, current, earlier, later, *, ranks_complete):
    """Compare actual thread identities and masks in memory. Publish counts only."""
    assessed = disjoint = unknown = 0
    comparable = ranks_complete and earlier.keys() == later.keys()
    if comparable:
        # All processes in a scan share one topology. Compare it once per role.
        first = next(iter(later))
        comparable = previous[first].numa.topology == current[first].numa.topology
    changed = False
    for pid in later:
        now = current[pid].numa
        assessed += len(now.known)
        disjoint += sum(value[2] for value in now.known.values())
        unknown += now.total - len(now.known)
        if comparable:
            old = previous[pid].numa
            comparable = (old.stable and now.stable and previous[pid].tag == current[pid].tag
                          and old.known.keys() == now.known.keys())
            changed |= old.known != now.known
    return dict(assessed_threads=assessed, disjoint_threads=disjoint,
                unknown_threads=unknown, changed=changed if comparable else None)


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
            jobs, initial, mpi = _environment(read("environ"))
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


def _mpi_summary(previous, current, earlier, later):
    """Describe observed Open MPI rank numbers, not proof of a complete launch."""
    scopes, ranks, sizes = set(), set(), set()
    for pid in later:
        tag = current[pid].tag
        rank, size = tag[-1]
        scopes.add(tag[:-1])  # Same launch ancestor, stage, candidate and conformer.
        ranks.add(rank)
        sizes.add(size)
    ranks.discard(None)
    world = next(iter(sizes)) if len(sizes) == 1 else None
    result = dict(ranks_seen=len(ranks), world_size=None, rank_coverage="unknown",
                  main_shared_cpus=None, main_masks_changed=None)
    if len(scopes) != 1 or len(ranks) != len(later) or len(sizes - {None}) > 1:
        result["rank_coverage"] = "ambiguous"
        return result
    launcher = scopes.pop()[-1]
    if launcher is None or world is None:
        return result
    result.update(world_size=world, rank_coverage="complete" if len(ranks) == world else "partial")
    if all(current[p].leader for p in later):
        # Count shared logical CPUs once, without materializing rank pairs.
        owners = Counter()
        for p in later:
            owners.update(current[p].leader)
        result["main_shared_cpus"] = sum(n > 1 for n in owners.values())
        if earlier.keys() == later.keys() and all(
                previous[p].leader and previous[p].tag == current[p].tag for p in later):
            result["main_masks_changed"] = sum(previous[p].leader != current[p].leader for p in later)
    return result


def _tree(root, identity, seen, previous, hz, candidates, detail=None, topology=None):
    group = identity[1]
    pending, rows, current, masks = [(root, None, None)], [], {}, {}
    while pending:
        pid, parent, launcher = pending.pop()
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
                conformer = None
                if kind in ("xtb", "orca") and stage.startswith(kind + "_"):
                    folder = PurePosixPath(cwd).parent.name
                    if re.fullmatch(r"c[0-9]{1,9}", folder):
                        conformer = int(folder[1:])
                stamp = time.monotonic()
                io = _io_counts(read)
                data, states, allowed, children, union = {}, Counter(), [], [], set()
                known = {}
                leader = _affinity(status)
                main_children = None
                tids = tasks()
                for tid in tids:
                    try:
                        key, tstate, mask, values, kids, thread_status = _task(read, tid)
                    except (FileNotFoundError, ProcessLookupError):
                        continue
                    states[tstate] += 1
                    data[key] = values
                    if mask:
                        allowed.append(len(mask))
                        union.update(mask)
                    children.extend(kids)
                    if tid == pid:
                        main_children = kids
                    if topology is not None and role in _NUMA_ROLES:
                        placement = numa_topology.placement(thread_status, mask, topology)
                        if placement is not None and tid == pid and status != thread_status:
                            # A leader rebind during this scan makes the observation ambiguous.
                            if placement != numa_topology.placement(status, leader, topology):
                                placement = None
                        if placement is not None:
                            known[key] = placement
                final_raw = read("stat")
                final = _stat(final_raw)
                if final[1] in ("Z", "X", "x"):
                    continue
                _require(final[3] == birth and read("cgroup") == group)
                progress = None
                if detail is not None:
                    if pid == root and kind == "python":
                        detail.full(read, member, main_children, final_raw, hz)
                    elif parent == root and role == "orca" and stage.startswith("orca_"):
                        progress = detail.log.sample(read.directory, cwd, seq, identity[0])
        except (FileNotFoundError, ProcessLookupError):
            continue
        if role in ("orca", "mpirun", "mpiexec", "prterun"):
            launcher = seq
        pending.extend((child, pid, launcher) for child in children)
        # A new role (exec) or a change of stage should not absorb prior CPU time.
        tag = role, stage, candidate, conformer
        if role == "orca_mpi":
            tag += (launcher, mpi)
        # Retain the mask only in memory. A partial thread list cannot prove a change.
        complete = union if len(data) == len(allowed) == count == final[5] and union else None
        numa = None
        if role in _NUMA_ROLES:
            # Count vanished tasks as unknown. Never manufacture a zero-risk sample.
            total = max(count, final[5], len(tids))
            stable = (main_children is not None and len(known) == count == final[5] == len(tids))
            numa = _Placement(topology, total, known, stable)
        current[pid] = _Reading(stamp, ticks, data, tag, leader, complete, io, numa)
        old = previous.get(pid)
        last_leader = old.leader if old else None
        parent_leader = current[parent].leader if parent is not None else None
        same = old is not None and tag == old.tag
        cpu = None
        if same and stamp > old.stamp and ticks >= old.ticks:
            cpu = round(100 * (ticks - old.ticks) / hz / (stamp - old.stamp), 2)
        masks.setdefault(role, set()).update(union)
        rows.append(dict(kind=kind, role=role, process_seq=seq,
                         parent_seq=seen[parent][1] if parent is not None else None,
                         stage=stage, first_seen_candidate=candidate, initial_threads=initial,
                         state=state, threads=count, thread_states=dict(states),
                         affinity_cpus=len(leader) or None,
                         main_affinity_changed=(leader != last_leader if leader and last_leader else None),
                         thread_affinity_union_changed=(complete != old.union if old and old.union and complete
                                                        else None),
                         parent_main_affinity_same=(leader == parent_leader if leader and parent_leader else None),
                         thread_affinity_union=len(union) or None, thread_affinity_min=min(allowed, default=None),
                         thread_affinity_max=max(allowed, default=None), cpu_pct=cpu,
                         **_io_changes(old.io if same else {}, io),
                         **_changes(old.data if same else {}, data, hz)))
        if conformer is not None:
            rows[-1]["conformer"] = conformer
        if progress is not None:
            rows[-1]["orca_progress"] = progress
        if role == "orca_mpi":
            rows[-1].update(mpi_rank=mpi[0], mpi_size=mpi[1])
    # MPI processes can share the same cores. Never add affinity counts.
    by_role = {}
    for role, mask in masks.items():
        members = [r for r in rows if r["role"] == role]
        cpus = [r["cpu_pct"] for r in members if r["cpu_pct"] is not None]
        earlier = {p: r.union for p, r in previous.items() if r.tag[0] == role}
        later = {p: r.union for p, r in current.items() if r.tag[0] == role}
        changed = None
        if earlier and all(earlier.values()) and all(later.values()):
            changed = set().union(*earlier.values()) != mask
        by_role[role] = dict(processes=len(members), measured_processes=len(cpus),
                             members_changed=(earlier.keys() != later.keys() if previous else None),
                             thread_affinity_union_changed=changed,
                             thread_affinity_union=len(mask) or None,
                             cpu_pct=round(sum(cpus), 2) if cpus else None)
        if role == "orca_mpi":
            by_role[role].update(_mpi_summary(previous, current, earlier, later))
        if role in _NUMA_ROLES:
            ranks_complete = role != "orca_mpi" or by_role[role]["rank_coverage"] == "complete"
            by_role[role]["numa"] = _numa_summary(previous, current, earlier, later,
                                                  ranks_complete=ranks_complete)
    return rows, current, by_role


def observe(pid, interval, samples, *, detail=False):
    identity = _job()
    hz = os.sysconf("SC_CLK_TCK")
    seen, previous, candidates = {}, {}, {}
    before, last_start = None, None
    _require(pid != os.getpid())
    tracking = None
    if detail:
        from handoff import Handoff
        tracking = Handoff(pid, identity, seen, candidates)
    cpuset_history = []
    topology = numa_topology.Topology()
    for i in range(samples):
        start = time.monotonic()
        node = nodeinfo.snapshot(cpuset_history)
        _require(node["pbs_hosts"] == 1 and node["pbs_matches_node"] is True and _job() == identity)
        rows, previous, by_role = _tree(pid, identity, seen, previous, hz, candidates,
                                        tracking, topology.snapshot())
        if not rows:
            _require(i > 0)
            return
        payload = dict(sample=i + 1, time_unix_s=round(time.time(), 3), processes=rows, by_role=by_role,
                       interval_s=round(start-last_start, 6) if last_start is not None else None,
                       node=node, delta=nodeinfo.delta(before, node) if before else None)
        if tracking is not None:
            payload["handoff"] = tracking.flush()
        payload["scan_s"] = round(time.monotonic() - start, 6)
        print(json.dumps(payload, separators=(",", ":"), allow_nan=False), flush=True)
        before, last_start = node, start
        if i + 1 < samples:
            if tracking is not None and rows[0]["role"] == "python":
                tracking.between(start, interval)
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
