"""Linux-only live measurements for the existing ledger capacity checks."""
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

import ledger_store as store
from ledger_capacity import CapacityError, volume_costs


def _linux():
    if sys.platform != "linux":
        raise ValueError("Managed resource observations require Linux")


def _volume(path):
    if path.resolve(strict=True) != path:
        raise ValueError("Expected a canonical storage directory")
    store._local_volume(path)
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        device = os.fstat(fd).st_dev
        stats = os.fstatvfs(fd)
        if (stats.f_flag & os.ST_RDONLY or not os.fstat(fd).st_mode & 0o222
                or not os.access(".", os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True)):
            raise ValueError("Output or scratch volume is read-only")
        return f"dev:{os.major(device)}:{os.minor(device)}", stats.f_bavail * stats.f_frsize
    finally:
        os.close(fd)


def _volumes(snapshot):
    project = Path(snapshot["project"])
    output = project / "过程文件"
    try:
        output.lstat()
    except FileNotFoundError:
        output = project
    return dict(output=_volume(output), scratch=_volume(Path(snapshot["scratch"])))


def costs(snapshot, *, output_bytes, scratch_bytes):
    """Return role charges. P06 combines output and scratch by filesystem device."""
    amounts = dict(output=output_bytes, scratch=scratch_bytes)
    if any(type(n) is not int or n <= 0 for n in amounts.values()):
        raise ValueError("Expected positive storage estimates in bytes")
    _linux()
    return {role: (device, amounts[role]) for role, (device, _) in _volumes(snapshot).items()}


def _number(text):
    if not re.fullmatch("[0-9]+", text):
        raise ValueError("Invalid cgroup measurement")
    return int(text)


def _cgroup(root, membership):
    match = re.fullmatch(r"0::(/[^\r\n]*)\n?", membership)
    if not match or ".." in PurePosixPath(match[1]).parts or match[1].startswith("//"):
        raise ValueError("Expected an unambiguous cgroup v2 hierarchy")
    node = root.joinpath(*PurePosixPath(match[1]).parts[1:])
    limits = {}
    while True:
        controllers = (node / "cgroup.controllers").read_text().split()
        for controller in ("cpu", "memory"):
            if controller not in controllers:
                if node == root:
                    raise ValueError("Required cgroup controller unavailable")
                continue  # Not delegated here. Parent constraints still apply.
            try:
                maximum = (node / (controller + ".max")).read_text().strip()
            except FileNotFoundError:
                if node == root:
                    continue  # True root has no parent enforcing a limit.
                raise
            if controller == "cpu":
                quota, period = maximum.split()
                period = _number(period)
                if not period:
                    raise ValueError("Invalid CPU period")
                if quota == "max":
                    continue
                key, amount = "quota_millicores", _number(quota) * 1000 // period
            else:
                used = _number((node / "memory.current").read_text().strip())
                if maximum == "max":
                    continue
                key, amount = "cgroup_remaining_bytes", _number(maximum) - used
            if amount <= 0:
                raise CapacityError("No remaining cgroup capacity")
            limits[key] = min(amount, limits.get(key, amount))
        if node == root:
            return limits
        node = node.parent


def _limits(snapshot):
    root = Path("/sys/fs/cgroup")
    mounts = Path("/proc/self/mountinfo").read_bytes().splitlines()
    if not any(line.split()[3:5] == [b"/", b"/sys/fs/cgroup"] and b" - cgroup2 " in line for line in mounts):
        raise ValueError("Expected a complete cgroup v2 mount")
    limits = _cgroup(root, Path("/proc/self/cgroup").read_text())
    available = re.search(rb"^MemAvailable:[ \t]+([0-9]+) kB$", Path("/proc/meminfo").read_bytes(), re.M)
    cores = len(os.sched_getaffinity(0))
    if not available or not cores:
        raise ValueError("Cannot confirm available memory or CPU affinity")
    if not int(available[1]):
        raise CapacityError("No available memory")
    return dict(limits, available_bytes=int(available[1]) * 1024, affinity_cores=cores,
                reserve_bytes=snapshot["budget"]["limits"]["reserve_bytes"])


def _check_bindings(row, volumes):
    if row["attempt_id"] is None:
        return  # Queued, not yet charged.
    devices = {device for device, _ in volumes.values()}
    if row["roles"] is None:
        # P06 retained only totals. A multi-device assignment cannot be inferred.
        totals = json.loads(row["volumes"] or "null")
        if (len(devices) != 1 or not isinstance(totals, dict) or set(totals) != devices
                or any(type(size) is not int or size <= 0 for size in totals.values())):
            raise ValueError("Cannot confirm legacy storage devices")
        return
    roles = json.loads(row["roles"])
    if (not isinstance(roles, dict) or roles.keys() != volumes.keys()
            or any(not isinstance(claim, list) or len(claim) != 2
                   or type(claim[1]) is not int or claim[1] <= 0
                   or claim[0] != volumes[role][0] for role, claim in roles.items())):
        raise ValueError("Storage role changed device")
    totals = volume_costs({role: tuple(claim) for role, claim in roles.items()})
    if store.encode(totals) != row["volumes"]:
        raise ValueError("Storage role totals differ from the reservation")


def observe(ledger, snapshot):
    """Read all active bindings first. Probe outside SQLite, without usage credits."""
    _linux()
    with ledger._store.transaction() as db:
        rows = db.execute("""
            SELECT p.snapshot, a.attempt_id, a.volumes, b.roles FROM projects p LEFT JOIN attempts a
            ON p.project=a.project AND a.state NOT IN ('queued','exited')
            LEFT JOIN bindings b ON b.attempt_id=a.attempt_id
            WHERE p.project=? OR a.attempt_id IS NOT NULL""", (snapshot["project"],)).fetchall()
    accepted = store.encode(snapshot)
    if not any(row["snapshot"] == accepted for row in rows):
        raise ValueError("Expected the accepted project snapshot")
    free = {}
    for row in rows:
        volumes = _volumes(json.loads(row["snapshot"]))
        _check_bindings(row, volumes)
        for device, amount in volumes.values():
            free[device] = min(amount, free.get(device, amount))
    return dict(limits=_limits(snapshot), free=free)
