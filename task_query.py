"""Read one registered receipt. An observation never confers execution authority."""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Protocol


@dataclass(frozen=True)
class Request:
    site: str
    subject: str
    request: str


@dataclass(frozen=True)
class Capability:
    site: str
    subject: str
    channel: str
    scheduler: str
    version: int
    allowed: bool
    expires: datetime


class Reader(Protocol):
    """Host-scoped port. None means an authoritative lookup found no such key."""
    scope: Request

    def read(self, request: Request) -> dict | None: ...


@dataclass(frozen=True)
class Attempt:
    candidate: str
    attempt: str
    state: str
    uncertain: bool


@dataclass(frozen=True)
class Batch:
    batch: str
    status: str
    attempts: tuple[Attempt, ...]


@dataclass(frozen=True)
class Observation:
    request: Request
    source: str
    status: str
    confirmed_at: str | None = None
    batches: tuple[Batch, ...] = ()


def _matches(value, pattern):
    return type(value) is str and re.fullmatch(pattern, value)


def _require(condition):
    if not condition:
        raise ValueError("Invalid receipt")


def _batches(rows, by_attempt):
    _require(type(rows) is list and 0 < len(rows) <= 1024)
    batch_ids, attempt_ids, candidates = set(), set(), set()
    for row in rows:
        _require(type(row) is dict and row.keys() == {"batch", "status", "attempts"})
        batch, status, items = row["batch"], row["status"], row["attempts"]
        _require(_matches(batch, r"[a-zA-Z0-9_-]{1,80}") and batch not in batch_ids)
        batch_ids.add(batch)
        _require(status in ("recorded", "unconfirmed", "unsent", "rejected"))
        _require(type(items) is list and len(items) <= 1024)
        _require(bool(items) == (by_attempt and status == "recorded"))
        attempts = []
        for item in items:
            _require(type(item) is dict and item.keys() == {"candidate", "attempt", "state", "uncertain"})
            attempt = Attempt(**item)
            _require(_matches(attempt.candidate, r"[a-zA-Z0-9_-]{1,255}") and
                     attempt.candidate not in candidates)
            _require(_matches(attempt.attempt, r"[0-9a-f]{32}") and attempt.attempt not in attempt_ids)
            _require(attempt.state in ("queued", "reserved", "registered", "permitted", "consumed", "exited")
                     and type(attempt.uncertain) is bool)
            candidates.add(attempt.candidate)
            attempt_ids.add(attempt.attempt)
            attempts.append(attempt)
        yield Batch(batch, status, tuple(attempts))


def observe(request: Request, *, capability: Capability | None, reader: Reader | None,
            source: str, now: datetime, by_attempt: bool) -> Observation:
    """Check scope before reading and verify the response independently of its source."""
    denied = Observation(request, source, "denied")
    if (reader is None or capability is None or request != reader.scope
            or not _matches(request.request, r"[0-9a-f]{64}")
            or not _matches(request.site, r"[a-zA-Z0-9_-]{1,80}")
            or not _matches(request.subject, r"[a-zA-Z0-9_-]{1,80}")
            or capability.site != request.site or capability.subject != request.subject
            or capability.allowed is not True or type(capability.version) is not int or capability.version != 1
            or not isinstance(capability.expires, datetime) or capability.expires.tzinfo is None
            or capability.expires <= now):
        return denied
    try:
        reply = reader.read(request)
        if reply is None:
            return Observation(request, source, "missing")
        _require(type(reply) is dict and reply.keys() == {
            "version", "site", "subject", "request", "confirmed_at", "batches"})
        _require(type(reply["version"]) is int and reply["version"] == 1)
        _require(all(reply[key] == value for key, value in asdict(request).items()))
        stamp = datetime.fromisoformat(reply["confirmed_at"])
        _require(stamp.tzinfo == timezone.utc and stamp <= now)
        batches = tuple(_batches(reply["batches"], by_attempt))
    except PermissionError:
        return denied
    except (ValueError, TypeError, LookupError, OSError, OverflowError, RuntimeError):
        return Observation(request, source, "unknown")
    status = "available"
    if now - stamp > timedelta(minutes=5):
        status = "stale"
    elif any(batch.status in ("unconfirmed", "unsent") or any(a.uncertain for a in batch.attempts)
             for batch in batches):
        status = "unknown"
    elif any(batch.status == "rejected" for batch in batches):
        status = "rejected"
    return Observation(request, source, status, reply["confirmed_at"], batches)
