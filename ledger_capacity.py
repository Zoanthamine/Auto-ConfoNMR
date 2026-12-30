"""Pure T19 checks over all active reservations, including the requested one."""
from collections import Counter

from resource_budget import CPU_LIMITS, MEMORY_LIMITS, _check, plan_budget


_LIVE_MEMORY = MEMORY_LIMITS - {"site_memory_bytes"}
_ACTIVE = ("reserved", "registered", "permitted", "consumed")


class CapacityError(ValueError):
    """The supervisor cannot prove that all reservations fit."""


def _core_limit(limits):
    _check(limits, {"affinity_cores", "available_bytes", "reserve_bytes"},
           CPU_LIMITS | MEMORY_LIMITS)
    return min(limits[k] // 1000 if k == "quota_millicores" else limits[k]
               for k in CPU_LIMITS.intersection(limits))


def _pool(limits):
    cores = _core_limit(limits)
    ceiling = min(limits[k] for k in MEMORY_LIMITS.intersection(limits))
    if cores < 1 or ceiling <= limits["reserve_bytes"]:
        raise ValueError("No allocatable CPU or memory in the user pool")
    return cores, ceiling


def validate_limits(limits):
    """The user pool fixes a total ceiling before any attempts consume it."""
    _pool(limits)


def _name(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError("Expected a nonempty identifier")


def _amount(key, value):
    _name(key)
    if type(value) is not int or value < 0:
        raise ValueError("Expected nonnegative integer bytes")
    return value


def _amounts(values):
    if not isinstance(values, dict):
        raise ValueError("Expected byte counts by identifier")
    for key, amount in values.items():
        _amount(key, amount)
    return values


def volume_costs(costs):
    """Combine scratch, backing storage and output claims on the same volume."""
    if not isinstance(costs, dict):
        raise ValueError("Expected volume claims by role")
    totals = Counter()
    for role, claim in costs.items():
        _name(role)
        if not isinstance(claim, tuple) or len(claim) != 2:
            raise ValueError("Expected (volume, bytes) for each storage role")
        volume, amount = claim
        amount = _amount(volume, amount)
        totals[volume] += amount
    return dict(totals)


def _budget(row):
    """Check the saved P04 record before using any derived capacity."""
    try:
        budget = row["budget"]
        v5 = budget["v5"]
        request = dict(cores=v5["cores"], orca_maxcore_mb=v5["orca_maxcore_mb"],
                       memory_bytes=budget["memory_bytes"], concurrent=budget["concurrent"])
        expected = plan_budget(budget["limits"], request)
        if (budget != expected or type(v5["memory_gb"]) is not int
                or any(type(budget[k]) is not int for k in expected.keys() - {"limits", "v5"})):
            raise ValueError("Inconsistent per-candidate budget")
        return expected
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid per-candidate budget") from exc


def check_capacity(limits, rows, observation):
    """Check one prospective transaction without modifying it or making probes.

    Each active attempt costs one group. A plan's earlier measurements of free
    memory are neither today's headroom nor a new ceiling for the whole user.
    """
    if isinstance(limits, dict) and "max_groups" in limits:
        limits = dict(limits)
        width = limits.pop("max_groups")
        if type(width) is not int or width < 1:
            raise ValueError("Invalid user pool group limit")
        if isinstance(rows, list) and len(rows) > width:
            raise CapacityError("Shared user pool concurrency limit exceeded")
    cores, ceiling = _pool(limits)
    if (not isinstance(observation, dict)
            or not {"limits"} <= observation.keys() <= {"limits", "used", "free"}):
        raise ValueError("Expected current resource observations")
    current = observation["limits"]
    cores = min(cores, _core_limit(current))
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected active reservations including the current attempt")

    attempts, consumed = set(), {}
    projects, volumes = Counter(), Counter()
    project_budgets = {}
    policies = [limits, current]
    total_cpu = total_memory = 0
    for row in rows:
        if (not isinstance(row, dict) or row.get("state") not in _ACTIVE
                or type(row.get("uncertain")) is not bool):
            raise ValueError("Expected a valid active attempt")
        aid, project = row.get("attempt_id"), row.get("project")
        _name(aid)
        if not isinstance(project, str) or not project or any(c in project for c in "\0\r\n"):
            raise ValueError("Expected a frozen project path")
        if aid in attempts:
            raise ValueError("Duplicate active attempt")
        attempts.add(aid)
        volumes.update(_amounts(row.get("volumes")))
        budget = _budget(row)
        if project_budgets.setdefault(project, budget) != budget:
            raise ValueError("One project cannot have different frozen budgets")
        policies.append(budget["limits"])
        cores = min(cores, budget["effective_cores"])
        total_cpu += budget["v5"]["cores"]
        total_memory += budget["memory_bytes"]
        projects[project] += 1
        if projects[project] > budget["concurrent"]:
            raise CapacityError("Project concurrency limit exceeded")
        if row["state"] == "consumed" and not row["uncertain"]:
            consumed[aid] = budget["memory_bytes"]

    reserve = max(p["reserve_bytes"] for p in policies)
    for policy in policies:
        if "site_memory_bytes" in policy:
            ceiling = min(ceiling, policy["site_memory_bytes"])
        if not (_LIVE_MEMORY | {"quota_millicores"}).intersection(policy) <= current.keys():
            raise CapacityError("Missing live resource limit")
    if total_cpu > cores:
        raise CapacityError("CPU limit exceeded")
    if total_memory + reserve > ceiling:
        raise CapacityError("Static memory limit exceeded")

    # Only subtract actual usage reflected in this layer's live measurement.
    # Never let excess use by one attempt pay for another one's reservation.
    live = _LIVE_MEMORY.intersection(current)
    used = observation.get("used", {})
    if not isinstance(used, dict) or not used.keys() <= live:
        raise ValueError("Expected usage for observed memory layers only")
    for layer in live:
        actual = _amounts(used.get(layer, {}))
        if not actual.keys() <= attempts:
            raise ValueError("Unknown attempt in memory observations")
        credit = sum(min(consumed.get(aid, 0), amount) for aid, amount in actual.items())
        if total_memory - credit + reserve > current[layer]:
            raise CapacityError("Insufficient headroom in " + layer)

    free = _amounts(observation.get("free", {}))
    for volume, required in volumes.items():
        if volume not in free or free[volume] < required:
            raise CapacityError("Missing or insufficient free space on a project volume")
