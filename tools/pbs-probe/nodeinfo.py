"""Best-effort Linux counters for the probe process, without host or job names.

Limits cover only visible cgroup ancestors. Counters describe the whole group
or host, never just the child process. Missing readings are None, not zero.
"""
import hashlib
import os
from pathlib import Path
import re
import socket


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return ""


def _number(value):
    return int(value) if re.fullmatch(r"[0-9]{1,20}", value) else None


def _pairs(text):
    return {a[0]: _number(a[1]) for line in text.splitlines()
            if len(a := line.split()) == 2}


def _pbs():
    try:
        name = socket.gethostname().lower().rstrip(".")
    except OSError:
        name = ""
    token = hashlib.sha256(name.encode()).hexdigest()[:16] if name else None
    path = Path(os.environ.get("PBS_NODEFILE", ""))
    try:
        lines = _read(path).splitlines() if path.is_absolute() and path.is_file() else []
    except (OSError, ValueError):
        lines = []
    slots = [line.strip().lower().rstrip(".") for line in lines if line.strip()]
    hosts = set(slots)
    same = None
    if hosts and name:
        same = all(host == name or (("." not in host or "." not in name)
                   and host.split(".")[0] == name.split(".")[0]) for host in hosts)
    return dict(node_hash=token, pbs_slots=len(slots) or None,
                pbs_hosts=len(hosts) or None, pbs_matches_node=same)


def _cpu():
    try:
        allowed = os.sched_getaffinity(0)
    except (OSError, AttributeError, NotImplementedError):
        allowed = set()
    physical, speeds = set(), []
    for block in re.split(r"\n\s*\n", _read("/proc/cpuinfo")):
        fields = {key.strip(): val.strip() for line in block.splitlines()
                  for key, sep, val in [line.partition(":")] if sep}
        cpu = _number(fields.get("processor", ""))
        if cpu not in allowed:
            continue
        package = _number(fields.get("physical id", ""))
        core = _number(fields.get("core id", ""))
        if package is None or core is None:
            topo = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
            package = _number(_read(topo / "physical_package_id"))
            core = _number(_read(topo / "core_id"))
        if package is not None and core is not None:
            physical.add((cpu, package, core))
        mhz = fields.get("cpu MHz", "")
        if re.fullmatch(r"\d{1,6}(?:\.\d+)?", mhz):
            speeds.append(float(mhz))
    cores = len({pair[1:] for pair in physical}) if allowed and len(physical) == len(allowed) else None
    return dict(affinity_cpus=len(allowed) or None, physical_cores=cores,
                cpu_mhz_avg=round(sum(speeds)/len(speeds), 2) if speeds else None)


def _unescape(text):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), text)


def _chain(controller):
    """Return version and leaf-to-mount path list. Account for subtree mounts."""
    members = {}
    for line in _read("/proc/self/cgroup").splitlines():
        fields = line.split(":", 2)
        if len(fields) == 3:
            for key in fields[1].split(","):
                members[key] = Path(fields[2])
    version = 1 if controller in members else 2
    member = members.get(controller if version == 1 else "")
    if member is None or not member.is_absolute() or ".." in member.parts:
        return None, []
    for line in _read("/proc/self/mountinfo").splitlines():
        left, _, right = line.partition(" - ")
        fields, fs = left.split(), right.split()
        if len(fields) < 5 or len(fs) < 3:
            continue
        if version == 1:
            if fs[0] != "cgroup" or controller not in fs[2].split(","):
                continue
        elif fs[0] != "cgroup2":
            continue
        root, mount = map(lambda x: Path(_unescape(x)), fields[3:5])
        if not mount.is_absolute():
            continue
        if member.is_relative_to(root):
            relative = member.relative_to(root)
        else:
            # A cgroup namespace can expose membership relative to its own root.
            relative = member.relative_to("/")
        chain = [mount / Path(*relative.parts[:i]) for i in range(len(relative.parts), -1, -1)]
        try:
            if chain[0].is_dir():
                return version, chain
        except (OSError, ValueError):
            continue
    return None, []


def _limits(version, chain, cpu):
    """Find tightest visible cap, keeping the ancestor for separate counters."""
    best, owner, seen = None, None, False
    for folder in chain:
        if cpu:
            if version == 2:
                pair = _read(folder / "cpu.max").split()
                if len(pair) != 2:
                    continue
                raw, period = pair
            else:
                raw = _read(folder / "cpu.cfs_quota_us")
                period = _read(folder / "cpu.cfs_period_us")
            if not _number(period):
                continue
            value = _number(raw)
            if value is not None:
                value /= int(period)
        else:
            raw = _read(folder / ("memory.max" if version == 2 else "memory.limit_in_bytes"))
            value = _number(raw)
            if version == 1 and value is not None and value >= 2**60:
                seen = True
                continue
        if raw in ("max", "-1"):
            seen = True
        if value is not None and (best is None or value < best):
            best, owner = value, folder
    state = "finite" if owner else ("no_visible_cap" if seen else "unknown")
    return best, owner, state


def _throttle(folder, version):
    fields = _pairs(_read(folder / "cpu.stat")) if folder else {}
    micros = fields.get("throttled_usec")
    if version == 1 and fields.get("throttled_time") is not None:
        micros = fields["throttled_time"] // 1000
    return dict(nr_periods=fields.get("nr_periods"), nr_throttled=fields.get("nr_throttled"),
                throttled_usec=micros)


def _cpuset(history=None):
    """Width of the effective cpuset, distinct from the observer's affinity."""
    version, folders = _chain("cpuset")
    if not folders:
        return None
    leaf = folders[0]
    if version == 1:
        raw = _read(leaf / "cpuset.effective_cpus") or _read(leaf / "cpuset.cpus")
    else:
        raw = _read(leaf / "cpuset.cpus.effective")
    count, last = 0, -1
    for item in raw.split(","):
        if not re.fullmatch(r"\d{1,8}(?:-\d{1,8})?", item):
            return None
        first, end = int(item.split("-")[0]), int(item.split("-")[-1])
        if first <= last or end < first:
            return None
        count += end - first + 1
        last = end
    if history is not None:
        history.append(raw)
    return count


def _cpu_usage(folder, version):
    # In a v1 hierarchy cpuacct need not share the cpu controller's mount.
    acct_version, acct = _chain("cpuacct")
    if acct_version == 1 and acct:
        ns = _number(_read(acct[0] / "cpuacct.usage"))
        return ns // 1000 if ns is not None else None
    if version == 2 and folder:
        return _pairs(_read(folder / "cpu.stat")).get("usage_usec")
    return None


def _pressure(text, prefix):
    totals = dict(re.findall(r"^(some|full) .*\btotal=(\d+)\s*$", text, re.M))
    return {prefix + "_" + kind + "_usec": _number(totals.get(kind, ""))
            for kind in ("some", "full")}


def snapshot(cpuset_history=None):
    """Sample affinity, visible caps, memory, load and cumulative PSI/CPU counters."""
    result = {**_pbs(), **_cpu()}
    load = _read("/proc/loadavg").split()
    for i, key in enumerate(("load1", "load5", "load15")):
        result[key] = (float(load[i]) if i < len(load) and
                       re.fullmatch(r"\d{1,12}(?:\.\d+)?", load[i]) else None)
    info = _read("/proc/meminfo")
    for field, key in (("MemTotal", "mem_total_bytes"), ("MemAvailable", "mem_available_bytes")):
        match = re.search(r"^" + field + r":\s+(\d{1,20})\s+kB$", info, re.M)
        result[key] = int(match[1]) * 1024 if match else None
    cv, cpus = _chain("cpu")
    mv, mems = _chain("memory")
    quota, cpu_owner, cpu_state = _limits(cv, cpus, True)
    limit, mem_owner, mem_state = _limits(mv, mems, False)
    cpu = cpus[0] if cpus else None
    current = "memory.current" if mv == 2 else "memory.usage_in_bytes"
    masks = []
    result.update(cpu_cgroup_version=cv, memory_cgroup_version=mv, cpuset_cpus=_cpuset(masks),
                  quota_cores=quota, cpu_limit_status=cpu_state,
                  memory_limit_bytes=limit, memory_limit_status=mem_state,
                  memory_current_bytes=_number(_read(mems[0] / current)) if mems else None,
                  memory_at_limit_bytes=_number(_read(mem_owner / current)) if mem_owner else None,
                  quota_is_parent=cpu_owner != cpu if cpu_owner else None)
    if cpuset_history is not None:
        result["cpuset_changed"] = masks != cpuset_history if masks and cpuset_history else None
        cpuset_history[:] = masks  # Only the comparison leaves this process.
    counters = _throttle(cpu, cv)
    counters["cg_cpu_usage_usec"] = _cpu_usage(cpu, cv)
    counters.update({"limit_" + k: v for k, v in _throttle(cpu_owner, cv).items()})
    for resource in ("cpu", "io", "memory"):
        counters.update(_pressure(_read("/proc/pressure/" + resource), "host_" + resource))
        path = cpu if cv == 2 else (mems[0] if mv == 2 else None)
        text = _read(path / (resource + ".pressure")) if path else ""
        counters.update(_pressure(text, "cg_" + resource))
    result["counters"] = counters
    return result


def delta(before, after):
    """Differences over one run on the same node. Discard missing/reset counters."""
    first, last = before.get("counters", {}), after.get("counters", {})
    result = {}
    for key in first.keys() | last.keys():
        a, b = first.get(key), last.get(key)
        same = before.get("node_hash") == after.get("node_hash")
        if key.startswith("limit_"):
            same &= (before.get("quota_cores") == after.get("quota_cores")
                     and before.get("quota_is_parent") == after.get("quota_is_parent"))
        result[key] = b - a if same and a is not None and b is not None and b >= a else None
    return result
