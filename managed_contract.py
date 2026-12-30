"""P11 and P15 job contracts. No transport, desktop or local database dependencies."""
from datetime import datetime, timezone
import json
import re


PROJECT = re.compile("[a-z0-9][a-z0-9_-]{0,63}")
SHA = re.compile("[0-9a-f]{64}")
STUDIO = ("studio_admit", "studio_query", "studio_reconcile", "studio_cancel", "studio_retry")
BASIC = ("admit", "query", "reconcile", "cancel", "publish")


class Conflict(ValueError):
    """Request key, candidate ownership or transition conflict (future HTTP 409)."""


def encode_record(value):
    """Canonical v1-v3 ledger identity, including whitespace and ASCII escaping."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ChannelError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(ok, code="invalid_request"):
    if not ok:
        raise ChannelError(code)


def fields(data, keys):
    require(isinstance(data, dict) and data.keys() == set(keys))


HEX_ID = re.compile("[0-9a-f]{32}")
RELEASE = re.compile("release_[0-9a-f]{32}")
CANDIDATE = re.compile("[A-Za-z0-9_-]{1,255}")
PAGE = 256
STATES = ("queued", "reserved", "registered", "permitted", "consumed", "exited")
KINDS = ("transition", "entry", "v5", "artifacts", "software", "late", "unknown", "exit",
         "cancel", "withheld", "tool_withheld", "retry")
TRANSITIONS = ("transition", "exit", "cancel", "unknown", "retry")


_STORAGE = {"output_bytes", "scratch_bytes"}
_PROGRESS = {"started", "finished", "stage", "verified", "retryable", "reason", "coverage"}
_COVERAGE = ("ensemble_total", "dft_selected", "coverage_within_computed_ensemble")
_STAGES = ("energy_window", "selection", "optimization", "dft_dedup", "sp_gate",
           "positive_frequency", "property_selection")
# Only progress_status labels, never a fallback directory, command or log.
_STAGE = re.compile(r"(?:c[0-9]{1,12} / )?(?:频率|ORCA单点|CREST GFN-FF搜索|CREST GFN2搜索|"
                    r"CREST 池 GFN2 精修|OpenConf 池 GFN2 精修|GFN2聚类|J耦合|CH2 DU4耦合|"
                    r"J分支屏蔽|NMR[0-9]{1,6}|DFT优化[0-9]{0,6}|ECD[0-9]{1,6}|阶段切换)")


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value)


def number(value, minimum=1):
    return type(value) is int and minimum <= value < 2**63


def members(names):
    require(isinstance(names, list) and 0 < len(names) <= 1024
            and all(matches(CANDIDATE, c) for c in names) and names == sorted(set(names)))


def check_request(operation, body):
    """Validate the closed job vocabulary on both sides of the port."""
    require(operation in (*BASIC, *STUDIO, "ledger_identity") and isinstance(body, dict))
    require(matches(PROJECT, body.get("project")) and matches(SHA, body.get("freeze_id")))
    if operation == "ledger_identity":
        fields(body, {"project", "freeze_id"})
        return
    action = operation.removeprefix("studio_")
    body = dict(body)
    if "origin_instance" in body:
        require(action in ("admit", "query") and body.get("instance") is None
                and matches(HEX_ID, body.pop("origin_instance")))
    if operation in ("studio_admit", "studio_retry"):
        require(all(number(body.pop(k, None)) for k in _STORAGE))
    if action == "retry":
        key = body.pop("retry_key", None)
        require(isinstance(key, str) and key.isprintable() and key.strip() and len(key) <= 256)
        action = "cancel"  # Both bind one current attempt and version.
    scope = {"project", "freeze_id"}
    extra = dict(admit={"candidates"}, query=set(), reconcile=set(), cancel={"candidate", "attempt_id", "version"},
                 publish={"expected_version", "prediction"})
    fields(body, scope | {"key", "instance", "run_id", "after"} | extra[action])
    key = body["key"]
    require(isinstance(key, str) and key.isprintable() and key.strip() and len(key) <= 256)
    require(number(body["after"], 0))
    if body["instance"] is None:
        require(action in ("admit", "query") and body["run_id"] is None and not body["after"])
    else:
        require(action != "admit" and matches(HEX_ID, body["instance"]) and matches(HEX_ID, body["run_id"]))
    if action == "admit":
        members(body["candidates"])
    elif action == "cancel":
        require(matches(CANDIDATE, body["candidate"]) and matches(HEX_ID, body["attempt_id"])
                and number(body["version"]))
    elif action == "publish":
        require(type(body["prediction"]) is bool
                and (body["expected_version"] is None or matches(RELEASE, body["expected_version"])))


def _timestamp(value):
    require(isinstance(value, str) and datetime.fromisoformat(value).tzinfo == timezone.utc)


def _subject(row, run):
    require(row["run_id"] == run and matches(CANDIDATE, row["candidate"])
            and matches(HEX_ID, row["attempt_id"]) and row["state"] in STATES
            and type(row["uncertain"]) is bool)


def _check_view(body, view):
    fields(view, ("run_id", "instance", "cursor", "events", "attempts", "more", "confirmed_utc"))
    run = view["run_id"]
    require(matches(HEX_ID, run) and matches(HEX_ID, view["instance"]))
    if body["instance"] is not None:
        require(body["instance"] == view["instance"] and body["run_id"] == run)
    _timestamp(view["confirmed_utc"])
    attempts = view["attempts"]
    require(isinstance(attempts, list))
    names = []
    for row in attempts:
        fields(row, ("run_id", "candidate", "attempt_id", "version", "state", "uncertain",
                     "heartbeat", "outcome", "cancelling", "connection"))
        _subject(row, run)
        names.append(row["candidate"])
        require(number(row["version"]) and type(row["cancelling"]) is bool)
        require(row["connection"] in ("pending", "connected", "closed", "stale", "unknown"))
        require((row["connection"] == "unknown") == row["uncertain"])
        require((row["connection"] == "closed") == (row["state"] == "exited"))
        require(row["outcome"] in (None, "failed", "cancelled", "verifying")
                and (row["outcome"] is None) == (row["state"] != "exited"))
        if row["heartbeat"] is not None:
            _timestamp(row["heartbeat"])
    members(names)
    require(len({a["attempt_id"] for a in attempts}) == len(names))
    if "candidates" in body:
        require(body["candidates"] == names)
    events = view["events"]
    require(isinstance(events, list) and len(events) <= PAGE and type(view["more"]) is bool
            and (not view["more"] or len(events) == PAGE))
    cursor = body["after"]
    changes = {}
    for row in events:
        fields(row, ("seq", "utc", "run_id", "candidate", "attempt_id", "state", "uncertain", "kind"))
        _subject(row, run)
        _timestamp(row["utc"])
        require(number(row["seq"]) and row["seq"] > cursor and row["candidate"] in names
                and row["kind"] in KINDS)
        cursor = row["seq"]
        if row["kind"] in TRANSITIONS:
            changes[row["candidate"]] = row
    require(number(view["cursor"]) and view["cursor"] == cursor)
    for item in attempts:
        version = item["version"]
        change = changes.get(item["candidate"])
        if version > cursor:
            require(view["more"])
        elif version > body["after"] or change:
            require(change and change["seq"] == version)
            require(all(change[k] == item[k] for k in ("attempt_id", "state", "uncertain")))
            require((change["kind"] == "cancel") == item["cancelling"] or item["uncertain"])
            require((change["kind"] == "exit") == (item["state"] == "exited"))
    if "attempt_id" in body:
        require(any(a["candidate"] == body["candidate"] and a["attempt_id"] == body["attempt_id"]
                    and a["version"] > body["version"] and (a["cancelling"] or a["state"] == "exited")
                    for a in attempts))


def check_progress(previous, current, action):
    """An empty event page may refresh heartbeat time, never rewrite the same transition."""
    error = "operation_unknown" if action == "cancel" else "invalid_response"
    old = {a["candidate"]: a for a in previous["attempts"]}
    stable = ("attempt_id", "state", "uncertain", "cancelling", "outcome")
    for item in current["attempts"]:
        prior = old.get(item["candidate"])
        require(prior and prior["version"] <= item["version"], error)
        if prior["version"] == item["version"]:
            require(all(prior[k] == item[k] for k in stable), error)
        else:
            require(item["version"] > previous["cursor"], error)


def aggregate(states):
    if "invalid" in states or "unknown" in states:
        return "blocked"
    if states == {"succeeded"}:
        return "succeeded"
    if states == {"failed"}:
        return "failed"
    if states == {"cancelled"}:
        return "cancelled"
    if states <= {"succeeded", "failed", "cancelled"}:
        return "partial_failure" if "succeeded" in states else "failed"
    return "incomplete"


def assessment(attempts):
    def state(row):
        if row["verified"]:
            return "succeeded"
        if row["reason"] == "nonzero_exit":
            return "failed"
        if row["reason"] == "cancelled":
            return "cancelled"
        return "invalid" if row["reason"] else row["state"]
    return aggregate({state(a) for a in attempts})


def _check_coverage(coverage):
    fields(coverage, (*_COVERAGE, "stages"))
    count, dft, fraction = (coverage[key] for key in _COVERAGE)
    require(number(count) and number(dft, 0) and dft <= count
            and type(fraction) in (int, float) and 0 < fraction <= 1 + 1e-8)
    stages = coverage["stages"]
    fields(stages, _STAGES if dft else ())
    if not dft:
        require(fraction == 1.0)
        return
    for name in _STAGES:
        row = stages[name]
        fields(row, ("entering", "retained"))
        require(number(row["entering"]) and row["entering"] == count
                and number(row["retained"]) and row["retained"] <= count)
        count = row["retained"]
        if name == "selection":
            require(count == dft)


def check_view(body, data):
    """Check P11 identity, cursor and transitions, then the Studio-only projections."""
    require(isinstance(data, dict) and isinstance(data.get("attempts"), list))
    require(all(isinstance(row, dict) and _PROGRESS <= row.keys() for row in data["attempts"]))
    plain = {k: v for k, v in data.items() if k != "assessment"}
    plain["attempts"] = [{k: v for k, v in a.items() if k not in _PROGRESS} for a in data["attempts"]]
    if "retry_key" in body:
        # A retry must advance to a different attempt, not acknowledge cancellation.
        _check_view({k: v for k, v in body.items() if k != "attempt_id"}, plain)
        require(any(a["candidate"] == body["candidate"] and a["attempt_id"] != body["attempt_id"]
                    and a["version"] > body["version"] for a in plain["attempts"]))
    else:
        _check_view(body, plain)
    for a in data["attempts"]:
        if a["state"] not in ("consumed", "exited"):
            require(a["started"] == a["finished"] == 0 and a["stage"] is None)
        if not a["uncertain"] and a["state"] != "exited":
            require((a["connection"] == "pending") == (a["heartbeat"] is None))
        require(number(a["started"], 0) and number(a["finished"], 0)
                and a["finished"] <= a["started"]
                and (a["stage"] is None or matches(_STAGE, a["stage"]))
                and type(a["verified"]) is bool and type(a["retryable"]) is bool)
        reason, outcome = a["reason"], a["outcome"]
        if a["uncertain"]:
            require(reason == "unknown")
        elif outcome == "cancelled":
            require(reason == "cancelled")
        elif outcome in ("failed", "verifying"):
            expected = "nonzero_exit" if outcome == "failed" else None
            require(reason in (expected, "invalid_evidence", "verification_unavailable"))
        else:
            require(reason is None)
        require(a["verified"] == (outcome == "verifying" and reason is None))
        require(a["retryable"] == (reason == "nonzero_exit" and data["assessment"] != "blocked"))
        if a["verified"]:
            _check_coverage(a["coverage"])
        else:
            require(a["coverage"] is None)
    require(data["assessment"] == assessment(data["attempts"]))
