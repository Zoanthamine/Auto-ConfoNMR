"""One private display snapshot per frozen project. Never grant control from it."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys

import ledger_store as store
from local_ledger import Conflict
import managed_jobs as jobs
import progress_status
import project_views


def _project(ledger, run_id):
    with ledger._store.transaction() as db:
        row = db.execute("""SELECT p.project,p.snapshot FROM projects p JOIN runs r USING(project)
                            WHERE r.run_id=?""", (run_id,)).fetchone()
    if not row:
        raise Conflict("Unknown run")
    snapshot = json.loads(row["snapshot"])
    if snapshot["project"] != row["project"]:
        raise Conflict("Inconsistent project identity")
    name = hashlib.sha256(row["project"].encode("utf-8")).hexdigest()
    return snapshot, ledger._store.root / f"view-{name}.json"


@contextmanager
def _exclusive(path):
    if sys.platform != "linux":
        raise RuntimeError("Private project publication requires Linux")
    import fcntl
    # A separate persistent inode keeps the lock across JSON replacement.
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        store._private(path)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _stage(project, candidate, values):
    # P05 local freezes always use direct_v1. Do not follow paths from events
    # or open project files: the project may be offline or changed on disk.
    run = Path(project) / "过程文件" / candidate
    cwd = values.get("cwd") if isinstance(values, dict) else None
    if isinstance(cwd, str):
        path = Path(cwd)
        if ".." not in path.parts and path.is_relative_to(run):
            return progress_status.stage_label(path, run)
    return None


def _empty(candidate):
    return dict(candidate=candidate, state="unsubmitted", run_id=None, attempt_id=None,
                version=None, heartbeat=None, connection="pending", uncertain=False,
                cancelling=False, outcome=None, seq=0, utc=None, started=0, finished=0,
                number=0, software=None, stage=None)


def _snapshot(db, frozen):
    project = frozen["project"]
    candidates = {name: _empty(name) for name in frozen["candidates"]}
    for run, in db.execute("SELECT run_id FROM runs WHERE project=?", (project,)):
        for row in jobs._rows(db, run):
            item = candidates[row["candidate"]]
            item.update({key: row[key] for key in ("run_id", "attempt_id", "version",
                                                   "state", "heartbeat", "outcome")})
            item.update(connection=jobs._connection(row), uncertain=bool(row["uncertain"]),
                        cancelling=bool(row["cancelled"]) and row["state"] != "exited")
        for event in jobs._history(db, run):
            item = candidates[event["candidate"]]
            if (event["kind"] == "late" or item["run_id"] != run
                    or item["attempt_id"] != event["attempt_id"]):
                continue
            item.update(seq=event["seq"], utc=event["utc"])
            if event["kind"] == "software":
                data = event["data"]
                item[data["event"]] += 1
                item.update(number=data["number"], software=data,
                            stage=_stage(project, item["candidate"], data["values"]))
    return dict(project=project, freeze_id=frozen["freeze_id"],
                seq=max(item["seq"] for item in candidates.values()),
                checked_at=datetime.now(timezone.utc).isoformat(),
                candidates=list(candidates.values()))


def refresh(ledger, run_id):
    """Rebuild cumulative counters from accepted events across every project run."""
    frozen, path = _project(ledger, run_id)
    # Lock before taking the snapshot, not just before renaming it. Readers
    # can still see the previous complete version while this writer runs.
    with _exclusive(path.with_suffix(".lock")):
        with ledger._store.transaction() as db:
            result = _snapshot(db, frozen)
        project_views.atomic_text(path, store.encode(result) + "\n")
    return result


def read(ledger, run_id):
    """Return the last published display, or None before the first refresh."""
    frozen, path = _project(ledger, run_id)
    try:
        store._private(path)
    except FileNotFoundError:
        return None
    result = json.loads(path.read_bytes())
    if result["project"] != frozen["project"] or result["freeze_id"] != frozen["freeze_id"]:
        raise Conflict("Wrong project display")
    return result
