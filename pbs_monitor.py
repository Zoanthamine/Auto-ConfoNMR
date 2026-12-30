"""Read-only projections of owned PBS requests. No shell or collection fallback."""
from copy import deepcopy
from dataclasses import dataclass
import re
from threading import RLock

from pbs_qstat import JobState, classify_job, valid_job_id
from pbs_receipts import digest


@dataclass(frozen=True)
class Ticket:
    """The site must independently attest the entire intent, including its time."""
    site: str
    account: str
    queue: str
    request: str
    number: int
    candidates: tuple
    issued: int

    @classmethod
    def from_batch(cls, request, index):
        return cls(request["site"], request["account"], request["scheduler"][1],
                   request["request"], index + 1, tuple(request["groups"][index]),
                   request["batches"][index]["issued"])

    @property
    def token(self):
        return digest(vars(self))

    def verify(self, receipt, now, job=None):
        if (not isinstance(receipt, dict) or receipt.get("ticket") != self.token
                or not valid_job_id(receipt.get("job_id"))
                or job is not None and receipt["job_id"] != job
                or type(receipt.get("accepted_at")) is not int
                or not self.issued <= receipt["accepted_at"] <= now):
            raise ValueError("Unverified PBS admission")
        return receipt["job_id"]


def _queue(ticket, job, reply):
    state = classify_job(job, reply.returncode, reply.stdout, reply.stderr)
    if state == JobState.MISSING:
        return "missing", None, {}
    if state == JobState.UNKNOWN or f"Job Id: {job}" not in reply.stdout.splitlines():
        raise ValueError("Ambiguous scheduler reply")

    def field(name):
        # Identify *all* occurrences first. Matching only well-formed values
        # would discard a malformed second owner, queue or exit record.
        pattern = re.compile(r"(" + re.escape(name) + r")\s*=\s*(.*)", re.I)
        matches = [m.groups() for line in reply.stdout.splitlines() if (m := pattern.fullmatch(line.strip()))]
        if not matches:
            return None
        if (len(matches) != 1 or matches[0][0] != name
                or not re.fullmatch(r"\S+", matches[0][1].strip())):
            raise ValueError("Duplicate or malformed scheduler field")
        return matches[0][1].strip()

    if (field("Job_Owner") != f"{ticket.account}@{ticket.site}"
            or field("queue") != ticket.queue):
        raise ValueError("Foreign scheduler reply")
    status = field("job_state")
    code = field("exit_status")
    if state == JobState.ACTIVE and code is not None:
        raise ValueError("Active job contains conflicting exit evidence")
    used = {}
    for key in ("walltime", "cput", "mem"):
        value = field("resources_used." + key)
        if value and re.fullmatch(r"[\d:]{1,20}(?:kb|mb|gb)?", value, re.I):
            used[key] = value
    if state == JobState.TERMINAL and code and re.fullmatch(r"-?\d{1,8}", code):
        return "finished", int(code), used
    return {"Q": "queued", "R": "running", "E": "exiting", "H": "held"}.get(status, "unknown"), None, used


def observe(port, ticket, job, receipt_hash):
    """Read only the authenticated job and already verified candidate records."""
    proof = port.receipt(ticket)
    ticket.verify(proof, port.now(), job)
    if digest(proof) != receipt_hash:
        raise ValueError("Changed PBS admission")
    state, code, used = _queue(ticket, job, port.query(ticket, job))
    if state == "missing":
        history = port.history(ticket, job)
        if (history and history.get("receipt") == receipt_hash
                and type(history.get("exit_status")) is int):
            state, code = "finished", history["exit_status"]
        else:
            state = "unknown"
    if state == "finished" and code == 271:
        state = "cancelled"
    results, artifacts = {}, {}
    for cid in ticket.candidates:
        row = port.result(ticket, job, cid)
        status = "unknown"
        if (row and row.get("receipt") == receipt_hash and row.get("candidate") == cid):
            if row.get("state") == "success" and re.fullmatch("[0-9a-f]{64}", row.get("sha256", "")):
                artifacts[cid] = row["sha256"]
                status = "success"
            elif (row.get("state") == "failed" and row.get("retryable") is True
                  and state in ("finished", "cancelled")):
                status = "retryable"
        results[cid] = status
    return dict(queue_state=state, exit_status=code, used=used, results=results, artifacts=artifacts,
                reason={"queued": "waiting", "held": "held"}.get(state),
                log_summary=None if code is None else f"exit_status={code}")


class Poller:
    """One per trusted session broker, shared by its windows. Never authorizes writes."""
    def __init__(self, interval=1):
        if type(interval) is not int or interval < 1:
            raise ValueError("Invalid poll interval")
        self.interval = interval
        self._lock = RLock()
        self._cache = {}

    def read(self, port, ticket, job, receipt_hash, *, offline=False):
        key = ticket.token, job, receipt_hash
        with self._lock:
            due, delay, last, prior = self._cache.get(key, (0, 0, None, None))
            if not offline:
                now = port.now()
                if now < due:
                    return deepcopy(prior)
                try:
                    view = observe(port, ticket, job, receipt_hash)
                except (OSError, ValueError):
                    view = None
            if offline or not view:
                view = dict(queue_state="unknown", results={}, artifacts={}, used={}, reason=None,
                            log_summary=None, exit_status=None)
            known = view["queue_state"] != "unknown"
            view["last_confirmed"] = now if known else last
            if not offline:
                delay = self.interval if known else max(self.interval, min(self.interval * 16, 2 * delay))
                self._cache[key] = now + delay, delay, view["last_confirmed"], deepcopy(view)
            return view
