"""Fixed actions for a frozen project. Only the Linux side opens the ledger."""
from datetime import datetime, timezone
import json
import re
import sqlite3

from site_probes import fingerprint
from wsl_protocol import ChannelError, PROJECT, SHA, STUDIO, fields, require

HEX_ID = re.compile("[0-9a-f]{32}")
RELEASE = re.compile("release_[0-9a-f]{32}")
CANDIDATE = re.compile("[A-Za-z0-9_-]{1,255}")
PAGE = 256
STATES = ("queued", "reserved", "registered", "permitted", "consumed", "exited")
KINDS = ("transition", "entry", "v5", "artifacts", "software", "late", "unknown", "exit",
         "cancel", "withheld", "tool_withheld", "retry")
TRANSITIONS = ("transition", "exit", "cancel", "unknown", "retry")


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value)


def number(value, minimum=1):
    return type(value) is int and minimum <= value < 2**63


def members(names):
    require(isinstance(names, list) and 0 < len(names) <= 1024
            and all(matches(CANDIDATE, c) for c in names) and names == sorted(set(names)))


def check_request(action, body):
    if action in STUDIO:
        from studio_engine import check_request as studio_request
        return studio_request(action, body)
    require(isinstance(body, dict) and matches(PROJECT, body.get("project"))
            and matches(SHA, body.get("freeze_id")) and matches(SHA, body.get("root_id")))
    scope = {"project", "freeze_id", "root_id"}
    if action in ("manifest", "read"):
        from wsl_delivery import check_read
        return check_read(action, body, scope)
    extra = dict(admit={"candidates"}, query=set(), cancel={"candidate", "attempt_id", "version"},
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


def check_reply(message, result, work_root):
    body = message["body"]
    require(body["root_id"] == fingerprint(work_root))
    fields(result, ("payload", "digest"))
    data = result["payload"]
    require(result["digest"] == fingerprint([message, data]))
    if message["action"] in STUDIO:
        from studio_engine import check_view
        check_view(body, data)
    elif message["action"] in ("manifest", "read"):
        from wsl_delivery import check_delivery
        check_delivery(message["action"], body, data)
    elif message["action"] == "publish":
        fields(data, ("run_id", "version", "input_sha256"))
        require(data["run_id"] == body["run_id"] and matches(RELEASE, data["version"])
                and matches(SHA, data["input_sha256"]))
    else:
        _check_view(body, data)


def _snapshot(ledger, run, after, *, studio=False):
    """One SQLite snapshot. An audit event need not advance a control version."""
    import managed_jobs as jobs
    with ledger._store.transaction() as db:
        attempts = []
        for row in jobs._rows(db, run):
            item = {k: row[k] for k in ("run_id", "candidate", "attempt_id", "version", "state",
                                        "heartbeat", "outcome")}
            item.update(uncertain=bool(row["uncertain"]), connection=jobs._connection(row),
                        cancelling=bool(row["cancelled"]) and row["state"] != "exited")
            attempts.append(item)
        if studio:
            from studio_engine import add_progress
            add_progress(db, run, attempts)
        rows = db.execute("""SELECT e.*,coalesce(d.kind,'transition') AS kind
                             FROM events e LEFT JOIN details d USING(seq)
                             WHERE e.run_id=? AND e.seq>? ORDER BY e.seq LIMIT ?""",
                          (run, after, PAGE + 1)).fetchall()
        events = [dict(row, uncertain=bool(row["uncertain"])) for row in rows[:PAGE]]
        return dict(run_id=run, instance=ledger._store.instance, attempts=attempts, events=events,
                    cursor=events[-1]["seq"] if events else after, more=len(rows) > PAGE,
                    confirmed_utc=datetime.now(timezone.utc).isoformat())


def _bound(ledger, project, body, *, whole_project=False):
    import os
    with ledger._store.transaction() as db:
        row = db.execute("""SELECT r.run_id,r.members,p.snapshot FROM runs r JOIN projects p USING(project)
                            WHERE r.project=? AND r.request_key=?""",
                         (os.path.normcase(str(project)), body["key"])).fetchone()
        require(row, "not_found")
        run = row["run_id"]
        frozen = json.loads(row["snapshot"])
        require(frozen["freeze_id"] == body["freeze_id"]
                and (not whole_project or json.loads(row["members"]) == sorted(frozen["candidates"]))
                and (body["instance"] is None or
                     (ledger._store.instance == body["instance"] and body["run_id"] == run)), "conflict")
        if body["after"]:
            require(db.execute("SELECT 1 FROM events WHERE run_id=? AND seq=?",
                               (run, body["after"])).fetchone(), "conflict")
    return run


def _job(action, body, site, project):
    import ledger_store
    import local_ledger
    import managed_jobs as jobs
    try:
        ledger = local_ledger.Ledger()
        with ledger._store.transaction() as db:
            require(ledger_store.version(db) == 3, "ledger_unavailable")
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise ChannelError("ledger_unavailable") from exc
    try:
        if action in STUDIO:
            from studio_engine import operate
            return operate(ledger, action, body, site, project)
        if action == "admit":
            ledger.admit(project, site=site, freeze_id=body["freeze_id"], key=body["key"],
                         candidates=body["candidates"])
        run = _bound(ledger, project, body)
        if action == "publish":
            import managed_reports
            try:
                published = managed_reports.publish_local(ledger, run, site=site,
                                                          prediction=body["prediction"],
                                                          expected_version=body["expected_version"])
            except local_ledger.Conflict:
                raise
            except ValueError as exc:
                raise ChannelError("publication_rejected") from exc
            return dict(run_id=run, version=published["version"], input_sha256=published["input_sha256"])
        jobs.reconcile(ledger, run)
        if action == "cancel":
            jobs.cancel(ledger, run_id=run, candidate=body["candidate"],
                        attempt_id=body["attempt_id"], version=body["version"])
        return _snapshot(ledger, run, body["after"])
    except local_ledger.Conflict as exc:
        raise ChannelError("conflict") from exc


def dispatch(message, site, project):
    body, action = message["body"], message["action"]
    require(body["root_id"] == fingerprint(site["work_root"]), "wrong_target")
    if action in ("manifest", "read"):
        from wsl_delivery import deliver
        payload = deliver(action, body, site, project)
    else:
        payload = _job(action, body, site, project)
    return dict(payload=payload, digest=fingerprint([message, payload]))
