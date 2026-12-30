"""Host-bound adapter for the Linux v3 ledger. One private handle per request."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

import ledger_store
import local_ledger
import managed_jobs as jobs
import managed_recovery as recovery
from managed_contract import ChannelError, PAGE, _STAGE, check_request, matches, members, require
from managed_service import operate


def add_progress(db, run, attempts):
    """Populate counts from accepted events in the very same ledger read transaction."""
    import managed_views
    row = db.execute("SELECT snapshot FROM projects JOIN runs USING(project) WHERE run_id=?", (run,)).fetchone()
    frozen = json.loads(row["snapshot"])
    require(sorted(frozen["candidates"]) == [a["candidate"] for a in attempts], "conflict")
    snapshot = managed_views._snapshot(db, frozen)
    progress = {item["attempt_id"]: item for item in snapshot["candidates"]}
    for item in attempts:
        data = progress[item["attempt_id"]]
        stage = data["stage"]
        item.update(started=data["started"], finished=data["finished"],
                    stage=stage if matches(_STAGE, stage) else None)


def _snapshot(ledger, run, after, *, studio=False):
    """One SQLite snapshot. An audit event need not advance a control version."""
    with ledger._store.transaction() as db:
        attempts = []
        for row in jobs._rows(db, run):
            item = {k: row[k] for k in ("run_id", "candidate", "attempt_id", "version", "state",
                                        "heartbeat", "outcome")}
            item.update(uncertain=bool(row["uncertain"]), connection=jobs._connection(row),
                        cancelling=bool(row["cancelled"]) and row["state"] != "exited")
            attempts.append(item)
        if studio:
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
    with ledger._store.transaction() as db:
        row = db.execute("""SELECT r.run_id,r.members,r.intent,p.root,p.snapshot FROM runs r JOIN projects p USING(project)
                            WHERE r.project=? AND r.request_key=?""",
                         (os.path.normcase(str(project)), body["key"])).fetchone()
        require(row, "not_found")
        run = row["run_id"]
        from personal_site import _unique_fields
        frozen = json.loads(row["snapshot"], object_pairs_hook=_unique_fields)
        names = json.loads(row["members"])
        members(names)
        require(isinstance(frozen["candidates"], list)
                and set(names) <= set(frozen["candidates"]), "conflict")
        attempts = jobs._rows(db, run)
        require([r["candidate"] for r in attempts] == names
                and all(r["project"] == frozen["project"] for r in attempts), "conflict")
        # Bind each current control version before allowing any side effect.
        # Telemetry may advance the cursor independently of this transition.
        for attempt in attempts:
            require(db.execute("""SELECT 1 FROM events WHERE seq=:version AND run_id=:run_id
                                  AND candidate=:candidate AND attempt_id=:attempt_id
                                  AND state=:state AND uncertain=:uncertain""",
                               dict(attempt)).fetchone(), "conflict")
        require(row["intent"] == "compute" and row["root"] == str(project)
                and frozen["project"] == os.path.normcase(str(project))
                and frozen["freeze_id"] == body["freeze_id"]
                and (not whole_project or names == sorted(frozen["candidates"]))
                and (body["instance"] is None or
                     (ledger._store.instance == body["instance"] and body["run_id"] == run)), "conflict")
        if body["after"]:
            require(db.execute("SELECT 1 FROM events WHERE run_id=? AND seq=?",
                               (run, body["after"])).fetchone(), "conflict")
    return run


class _Target:
    def __init__(self, site, project, launch, *, read_only):
        self.site, self.project, self._launch = site, project, launch
        try:
            self.ledger = local_ledger.Ledger(read_only=read_only)
            with self.ledger._store.transaction() as db:
                require(ledger_store.version(db) == 3, "ledger_unavailable")
        except (ValueError, OSError, sqlite3.Error) as exc:
            raise ChannelError("ledger_unavailable") from exc

    def admit(self, body, *, whole_project):
        _, fresh = self.ledger.admit(
            self.project, site=self.site, freeze_id=body["freeze_id"], key=body["key"],
            candidates=body["candidates"], whole_project=whole_project, with_attempts=True)
        return fresh

    def bound(self, body, *, whole_project):
        run = _bound(self.ledger, self.project, body, whole_project=whole_project)
        if self.ledger._store.read_only:
            # A missing key is distinct from a key bound to another site or freeze.
            _check_site(self.site, self.project, body["freeze_id"])
        return run

    def reconcile(self, run):
        jobs.reconcile(self.ledger, run)

    def cancel(self, run, subject, *, require_fresh):
        jobs.cancel(self.ledger, run_id=run, require_fresh=require_fresh, **subject)

    def retry(self, run, subject, body):
        _, fresh = recovery.retry(
            self.ledger, site=self.site, run_id=run, key=body["retry_key"],
            freeze_id=body["freeze_id"], with_attempts=True, **subject)
        return fresh

    def launch(self, run, attempts, body):
        try:
            self._launch(self.ledger, run, site=self.site, attempt_ids=attempts,
                         output_bytes=body["output_bytes"], scratch_bytes=body["scratch_bytes"])
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            raise ChannelError("operation_unknown") from exc

    def publish(self, run, body):
        import managed_reports
        try:
            record = managed_reports.publish_local(
                self.ledger, run, site=self.site, prediction=body["prediction"],
                expected_version=body["expected_version"])
        except local_ledger.Conflict:
            raise
        except ValueError as exc:
            raise ChannelError("publication_rejected") from exc
        return dict(run_id=run, version=record["version"], input_sha256=record["input_sha256"])

    def snapshot(self, run, after, *, progress):
        return _snapshot(self.ledger, run, after, studio=progress)

    def assess(self, run):
        return recovery.assess(self.ledger, run, site=self.site)


def _check_site(site, project, freeze_id):
    """Several sites can share a root. Never authorize a job by a directory name."""
    import local_project
    try:
        receipt = local_project._read_record(project, local_project.LOCAL_RECEIPT, "freeze_id")
    except (OSError, ValueError) as exc:
        raise ChannelError("conflict") from exc
    require(receipt.get("freeze_id") == freeze_id and receipt.get("site") == site["id"]
            and receipt.get("root") == str(project) and receipt.get("backend") == "local", "conflict")


def handle(operation, body, site, *, launch):
    check_request(operation, body)
    project = Path(site["work_root"]) / body["project"]
    require(project.is_absolute() and project.resolve() == project, "conflict")
    read_only = operation in ("query", "studio_query", "ledger_identity")
    try:
        target = _Target(site, project, launch, read_only=read_only)
        if operation == "ledger_identity":
            _check_site(site, project, body["freeze_id"])
            return {"instance": target.ledger._store.instance}
        # Compare against the very object that will access the ledger, not a
        # previous connection. Fail before admission even on a valid new site.
        if "origin_instance" in body:
            require(target.ledger._store.instance == body["origin_instance"], "conflict")
        if not read_only:
            _check_site(site, project, body["freeze_id"])
        return operate(target, operation, body)
    except local_ledger.Conflict as exc:
        raise ChannelError("conflict") from exc
    except sqlite3.Error as exc:
        raise ChannelError("site_unavailable" if read_only else "operation_unknown") from exc


def native(load, *, launch):
    """No client protocol, WSL import or external process is needed to observe a run."""
    def send(operation, body):
        return handle(operation, body, load(), launch=launch)
    return send
