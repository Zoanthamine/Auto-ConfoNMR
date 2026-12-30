"""Single-node PBS policy, cost preview and per-allocation checks."""
from dataclasses import dataclass
import re

from pbs_environment import fingerprint
from pbs_qstat import valid_job_id
from resource_budget import GIB, plan_budget


@dataclass(frozen=True)
class Policy:
    queue: str
    template: str
    cores: int
    memory_gib: int
    minutes: int
    concurrent: int
    remaining_jobs: int
    account: str | None = None
    rate_per_core_hour: int | None = None
    permitted: bool = False
    verified: bool = False
    scheduler: str = "pbs"

    def __post_init__(self):
        if (self.scheduler != "pbs" or not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,63}", self.queue, re.ASCII)
                or self.template not in ("nodes", "select", "select-mpi")
                or (self.queue == "pub_cpu" and self.template == "select-mpi")
                or (self.template == "select-mpi" and not self.account)
                or (self.account is not None and not re.fullmatch(
                    r"[A-Za-z0-9][\w.-]{0,63}", self.account, re.ASCII))
                or any(type(n) is not int or n < 1 for n in
                       (self.cores, self.memory_gib, self.minutes, self.concurrent))
                or type(self.remaining_jobs) is not int or self.remaining_jobs < 0
                or (self.rate_per_core_hour is not None and (
                    type(self.rate_per_core_hour) is not int or self.rate_per_core_hour < 0))):
            raise ValueError("Unrecognized PBS queue policy")

    @property
    def state(self):
        if self.permitted is not True:
            return "visible"
        return "verified" if self.verified is True else "permitted"


def _budget(policy, cores, memory_gb, maxcore, limits):
    return plan_budget(dict(**limits, site_cores=policy.cores, site_memory_bytes=policy.memory_gib * GIB,
                            reserve_bytes=4 * GIB + 1),
                       dict(cores=cores, memory_bytes=memory_gb * GIB, orca_maxcore_mb=maxcore))


def preview(policy, *, batches, cores, memory_gb, maxcore, walltime):
    """No arbitrary argv or format strings. Only registered templates render."""
    if type(policy) is not Policy or policy.state != "verified":
        raise PermissionError("Queue application is not verified")
    if (any(type(n) is not int or n < 1 for n in (batches, cores, memory_gb, maxcore))
            or batches > policy.remaining_jobs or type(walltime) is not str
            or not re.fullmatch(r"[0-9]{1,4}:[0-5][0-9]:[0-5][0-9]", walltime)):
        raise ValueError("Invalid PBS request or quota exceeded")
    h, m, s = map(int, walltime.split(":"))
    seconds = h * 3600 + m * 60 + s
    if not 0 < seconds <= policy.minutes * 60:
        raise ValueError("PBS walltime outside the registered range")
    _budget(policy, cores, memory_gb, maxcore,
            dict(affinity_cores=policy.cores, available_bytes=policy.memory_gib * GIB))
    resource = f"nodes=1:ppn={cores}" if policy.template == "nodes" else f"select=1:ncpus={cores}"
    if policy.template == "select-mpi":
        resource += f":mpiprocs={cores}:mem={policy.memory_gib}gb"
    argv = ["-q", policy.queue, "-l", resource, "-l", "walltime=" + walltime]
    if policy.account:
        argv.extend(("-A", policy.account))
    core_hours = batches * cores * seconds / 3600
    rate = policy.rate_per_core_hour
    return dict(queue=policy.queue, state=policy.state, argv=argv, cores=cores, memory_gb=memory_gb,
                maxcore=maxcore, walltime=walltime, batches=batches, nodes=1, slots_required=cores,
                concurrent=min(batches, policy.concurrent), core_hours=core_hours, account=policy.account,
                rate_per_core_hour=rate, cost=None if rate is None else core_hours * rate)


def verify_node(policy, request, initial, actual, *, job_id, allocation):
    """Check fresh allocated resources, not cached login-node observations."""
    if (not valid_job_id(job_id)
            or allocation.get("job_id") != job_id or allocation.get("queue") != policy.queue
            or allocation.get("approved") is not True):
        raise PermissionError("Verify the assigned PBS job and queue")
    if (initial["missing"] or actual["missing"] or initial["environment"] != actual["environment"]
            or initial["scope"] != actual["scope"]):
        raise ValueError("Reload approved compute modules and verify their libraries")
    keys = ("batches", "cores", "memory_gb", "maxcore", "walltime")
    expected = preview(policy, **{k: request[k] for k in keys})
    if any(request.get(k) != v for k, v in expected.items()):
        raise ValueError("PBS resource preview changed")
    slots = allocation.get("nodes")
    if (type(slots) not in (list, tuple) or len(slots) < request["slots_required"]
            or any(type(n) is not str or not re.fullmatch(r"[A-Za-z0-9][\w.-]*", n, re.ASCII)
                   for n in slots) or len(set(slots)) != 1):
        raise ValueError("Check PBS_NODEFILE for sufficient slots on one node")
    if (not all(allocation.get(key) is True for key in ("shared", "executable", "cpu_compatible"))
            or any(type(allocation.get(key)) is not int or allocation[key] <= 0
                   for key in ("work_free", "scratch_free", "work_required", "scratch_required"))
            or allocation["work_free"] < allocation["work_required"]
            or allocation["scratch_free"] < allocation["scratch_required"]):
        raise ValueError("Check CPU, shared storage, scratch space and execution permissions")
    limits = allocation["limits"]
    if not limits.keys() <= {"affinity_cores", "available_bytes", "quota_millicores",
                             "cgroup_remaining_bytes", "host_available_bytes"}:
        raise ValueError("Unknown runtime limit")
    facts = _budget(policy, request["cores"], request["memory_gb"], request["maxcore"], limits)
    return dict(node_status="verified", job_id=job_id, slots=len(slots),
                environment=actual["environment"], effective_cores=facts["effective_cores"],
                ceiling_bytes=facts["ceiling_bytes"],
                verification=fingerprint([actual["scope"], actual["environment"], expected]))
