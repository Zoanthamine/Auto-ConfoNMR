"""Read-only decisions for reviewed, synthetic single-node site briefs (B25).

These values describe a policy. They cannot authorize a transport or a job.
v1 contains closed identifiers only. None means the reviewer has no answer.
"""
from dataclasses import dataclass

ACTIONS = ("connect", "query", "upload", "create", "probe",
           "submit", "cancel", "report", "retrieve")
_QUEUES = ("sim-cpu", "sim-view")


@dataclass(frozen=True, slots=True, kw_only=True)
class SiteCard:
    version: int
    environment: str
    entry: str | None = None
    auth: str | None = None
    fingerprint_source: str | None = None
    scheduler: str | None = None
    billing: str | None = None
    visible_queues: tuple[str, ...] | None = None
    usable_queues: tuple[str, ...] | None = None
    cores: int | None = None
    memory_gib: int | None = None  # Whole node, not per core.
    minutes: int | None = None
    jobs_per_hour: int | None = None
    shared: bool | None = None
    software: tuple[str, ...] | None = None
    node: str | None = None
    install: str | None = None
    egress: str | None = None
    grants: tuple[str, ...] | None = None

    def __post_init__(self):
        if (type(self.version) is not int or self.version != 1
                or type(self.environment) is not str or self.environment != "simulation"):
            raise ValueError("Unreviewed site card version or environment")
        for value, choices in (
            (self.entry, ("lab.invalid",)), (self.auth, ("ephemeral",)),
            (self.fingerprint_source, ("test-register",)), (self.scheduler, ("pbs-sim-v1",)),
            (self.billing, ("test-budget",)), (self.node, ("matching", "mpi-mismatch")),
            (self.install, ("personal", "preinstalled", "portable")),
            (self.egress, ("none", "summary", "report")),
        ):
            if value is not None and (type(value) is not str or value not in choices):
                raise ValueError("Unrecognized site policy")
        for values, choices in (
            (self.visible_queues, _QUEUES), (self.usable_queues, _QUEUES),
            (self.software, ("python", "crest", "xtb", "orca")), (self.grants, ACTIONS),
        ):
            if values is not None and (
                type(values) is not tuple or any(type(v) is not str or v not in choices for v in values)
                or len(set(values)) != len(values)
            ):
                raise ValueError("Invalid site policy list")
        for value in (self.cores, self.memory_gib, self.minutes, self.jobs_per_hour):
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError("Invalid site limit")
        if self.shared is not None and type(self.shared) is not bool:
            raise ValueError("Invalid storage rule")

    def allocatable(self, queue: str) -> bool:
        """Check only the queue and resource brief. Never grants submission."""
        return (type(queue) is str and queue in (self.visible_queues or ())
                and queue in (self.usable_queues or ()) and self.shared is True
                and None not in (self.billing, self.scheduler, self.cores, self.memory_gib,
                                 self.minutes, self.jobs_per_hour))

    def policy(self, action: str) -> str:
        """Site declarations. A grant for one action never implies another."""
        if type(action) is not str or action not in ACTIONS:
            return "disabled"
        if action == "retrieve" and self.egress == "none":
            return "disabled"
        if self.grants is None:
            return "pending"
        if action not in self.grants:
            return "disabled"
        if action == "retrieve" and self.egress is None:
            return "pending"
        return "declared"

    def prototype(self, action: str) -> str:
        """Apply the narrower read-only experiment, including its prerequisites."""
        if type(action) is not str:
            return "disabled"
        if action == "export":
            return "local-only"
        if action not in ("connect", "query"):
            return "disabled"
        policies = (self.policy("connect"), self.policy(action))
        if "disabled" in policies:
            return "disabled"
        if ("pending" in policies or None in (self.entry, self.auth, self.fingerprint_source)
                or (action == "query" and None in (self.scheduler, self.visible_queues))):
            return "pending"
        return "read-only"
