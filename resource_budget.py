"""Static, per-candidate estimates from explicit observations. No reservations."""

GIB = 1 << 30
CPU_LIMITS = {"affinity_cores", "site_cores", "quota_millicores"}
MEMORY_LIMITS = {"available_bytes", "cgroup_remaining_bytes", "host_available_bytes",
                 "site_memory_bytes"}


def _check(values, required, optional):
    if not isinstance(values, dict) or not required <= values.keys() <= required | optional:
        raise ValueError(f"Expected {sorted(required)} and optional {sorted(optional)}")
    for key, value in values.items():
        if type(value) is not int or value < 0 or (value == 0 and key != "reserve_bytes"):
            raise ValueError(f"Invalid integer budget field: {key}")


def plan_budget(limits, request):
    """Return the capacity and requested width, never reduce a scientific setting.

    Missing optional limits mean unbounded at that layer. A measured zero
    cannot be omitted or interpreted as unlimited. Each active group runs
    one candidate, with one ORCA process per requested core.
    """
    _check(limits, {"affinity_cores", "available_bytes", "reserve_bytes"},
           CPU_LIMITS | MEMORY_LIMITS)
    _check(request, {"cores", "memory_bytes", "orca_maxcore_mb"}, {"concurrent"})
    effective = min(limits[key] // 1000 if key == "quota_millicores" else limits[key]
                    for key in CPU_LIMITS.intersection(limits))
    ceiling = min(limits[key] for key in MEMORY_LIMITS.intersection(limits))
    allocatable = ceiling - limits["reserve_bytes"]
    cores, memory = request["cores"], request["memory_bytes"]
    maxcore = request["orca_maxcore_mb"]
    if cores > effective:
        raise ValueError(f"Requested {cores} cores, effective CPU limit is {effective}")
    if memory > allocatable:
        raise ValueError(f"Requested memory {memory} bytes exceeds {allocatable} available after reserve")
    # V5's historical memory_gb uses 1024 MiB per unit. Preserve both its
    # integer representation and strict MaxCore margin, including equality.
    gib, remainder = divmod(memory, GIB)
    if remainder:
        raise ValueError("V5 memory_gb requires whole GiB per candidate")
    if cores * maxcore * 100 >= gib * 1024 * 85:
        raise ValueError("ORCA MaxCore leaves insufficient memory margin")

    capacity = min(effective // cores, allocatable // memory)
    concurrent = request.get("concurrent", 1)
    if concurrent > capacity:
        raise ValueError(f"Requested {concurrent} concurrent candidates, maximum is {capacity}")
    return dict(limits=dict(limits), effective_cores=effective, ceiling_bytes=ceiling,
                allocatable_bytes=allocatable, memory_bytes=memory, group_maxcore_mb=cores * maxcore,
                v5=dict(cores=cores, memory_gb=gib, orca_maxcore_mb=maxcore),
                max_concurrent=capacity, concurrent=concurrent,
                total_cores=cores * concurrent, total_bytes=memory * concurrent)
