"""Durable local admission. This host-side API never runs a calculation."""
from contextlib import contextmanager
import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import ledger_store as store
from managed_contract import Conflict


def verified_project(project, *, site, freeze_id, observation=False):
    # Response recovery and accounting must work without loading V5 or a site.
    from ledger_project import verified_project as verify
    return verify(project, site=site, freeze_id=freeze_id, observation=observation)


def _request(key, candidates):
    if not isinstance(key, str) or not key.isprintable() or not key.strip() or len(key) > 256:
        raise ValueError("Expected a nonempty request key of at most 256 characters")
    if (not isinstance(candidates, (list, tuple)) or not candidates
            or not all(isinstance(c, str) for c in candidates)
            or len(set(candidates)) != len(candidates)):
        raise ValueError("Expected distinct candidate names")
    return sorted(candidates)


def _existing(db, name, key, freeze_id, intent, batch, whole_project=False):
    if _retry_row(db, name, key):
        raise Conflict("Request key already belongs to a retry")
    row = db.execute("""SELECT r.run_id, r.intent, r.members, p.snapshot
                        FROM runs r LEFT JOIN projects p USING(project)
                        WHERE r.project=? AND r.request_key=?""", (name, key)).fetchone()
    if row is None:
        return None
    if not row["snapshot"]:
        raise ValueError("Missing accepted project")
    snapshot = json.loads(row["snapshot"])
    if (row["intent"] != intent or row["members"] != batch or snapshot["freeze_id"] != freeze_id
            or (whole_project and sorted(snapshot["candidates"]) != json.loads(batch))):
        raise Conflict("Request key reused with different content")
    return row["run_id"]


def _retry_row(db, name, key):
    if store.version(db) >= 3:
        return db.execute("SELECT * FROM retries WHERE project=? AND request_key=?", (name, key)).fetchone()


def _retry_existing(db, project, key, freeze_id, run_id, candidate, attempt_id, version):
    """Replay even when the original attempt has since been superseded again."""
    _request(key, [candidate])
    if store.version(db) < 3:
        raise Conflict("Explicit ledger upgrade required for retry")
    if (type(version) is not int or version < 1
            or not all(isinstance(v, str) and v for v in (freeze_id, run_id, candidate, attempt_id))):
        raise Conflict("Invalid retry identity")
    name = os.path.normcase(os.path.abspath(project))
    if db.execute("SELECT 1 FROM runs WHERE project=? AND request_key=?", (name, key)).fetchone():
        raise Conflict("Request key already belongs to an admission")
    accepted = db.execute("SELECT snapshot FROM projects WHERE project=?", (name,)).fetchone()
    if not accepted or json.loads(accepted[0])["freeze_id"] != freeze_id:
        raise Conflict("Different frozen project")
    row = _retry_row(db, name, key)
    if row is None:
        return None
    if (row["run_id"], row["candidate"], row["previous"], row["version"]) != (
            run_id, candidate, attempt_id, version):
        raise Conflict("Request key reused with different retry content")
    return row["attempt_id"]


def _confirmed_exit(db, row, outcome):
    """Require the control version to identify the managed child's committed exit."""
    if (not row["entry"] or not row["child"] or not row["receipt"] or row["uncertain"]
            or row["state"] != "exited" or row["outcome"] != outcome
            or outcome not in ("verifying", "failed")):
        return False
    try:
        receipt = json.loads(row["receipt"])
        child = json.loads(row["child"])
    except (ValueError, TypeError):
        return False
    event = db.execute("""SELECT data FROM events JOIN details USING(seq)
                          WHERE seq=? AND kind='exit' AND state='exited' AND uncertain=0
                          AND attempt_id=? AND run_id=? AND candidate=?""",
                       (row["version"], row["attempt_id"], row["run_id"], row["candidate"])).fetchone()
    if not event or not isinstance(receipt, dict) or not isinstance(child, dict):
        return False
    code = receipt.get("returncode")
    pid = child.get("pid")
    reaped = receipt.get("reaped")
    return (event[0] == store.encode(dict(receipt, outcome=outcome))
            and child.get("unit") == row["attempt_id"] and type(pid) is int and pid > 0
            and type(code) is int and (code == 0) == (outcome == "verifying")
            and receipt.get("started") is True and receipt.get("signals") == []
            and receipt.get("empty") is True and receipt.get("v5_authorized") is True
            and isinstance(reaped, list)
            and all(isinstance(item, dict) and type(item.get("pid")) is int
                    and type(item.get("returncode")) is int for item in reaped)
            and dict(pid=pid, returncode=code) in reaped)


def _retry_commit(db, project, key, freeze_id, run_id, candidate, attempt_id, version, archive):
    """Called inside the final write transaction, after isolating the previous output."""
    import managed_jobs as jobs
    name = os.path.normcase(os.path.abspath(project))
    existing = _retry_existing(db, name, key, freeze_id, run_id, candidate, attempt_id, version)
    if existing:
        return existing
    row = next((r for r in jobs._rows(db, run_id) if r["candidate"] == candidate), None)
    if (not row or row["project"] != name or row["attempt_id"] != attempt_id
            or row["version"] != version or not _confirmed_exit(db, row, "failed")):
        raise Conflict("No matching current managed failure")
    if not isinstance(archive, dict) or not archive:
        raise Conflict("Missing isolation record")
    new = uuid4().hex
    db.execute("UPDATE attempts SET current=NULL WHERE attempt_id=?", (attempt_id,))
    db.execute("""INSERT INTO attempts(attempt_id,run_id,project,candidate,state)
                  VALUES(?,?,?,?,'queued')""", (new, run_id, name, candidate))
    db.execute("INSERT INTO retries VALUES(?,?,?,?,?,?,?)",
               (name, key, run_id, candidate, attempt_id, version, new))
    jobs._detail(db, new, "retry", previous=attempt_id, archive=archive)
    return new


def _active(db):
    rows = db.execute("""SELECT a.attempt_id, a.project, a.state, a.uncertain, a.volumes, p.snapshot
                         FROM attempts a LEFT JOIN projects p USING(project)
                         WHERE a.state NOT IN ('queued','exited') ORDER BY a.rowid""").fetchall()
    if any(not row["snapshot"] for row in rows):
        raise ValueError("Unconfirmed reservation without project metadata")
    return [dict(attempt_id=a["attempt_id"], project=a["project"], state=a["state"],
                 uncertain=bool(a["uncertain"]), volumes=json.loads(a["volumes"]),
                 budget=json.loads(a["snapshot"])["budget"]) for a in rows]


def _recovery_project(db, run_id):
    row = db.execute("""SELECT p.* FROM projects p JOIN runs r USING(project)
                        WHERE r.run_id=?""", (run_id,)).fetchone()
    if not row or store.version(db) < 3:
        raise Conflict("Unknown run or explicit ledger upgrade required")
    return row


class _RecoverySession:
    """Bound queries for one recovery snapshot or one retry commit."""
    def __init__(self, db, write):
        self._db = db
        self._write = write

    def project(self, run_id):
        return _recovery_project(self._db, run_id)

    def current(self, name):
        import managed_jobs as jobs
        db = self._db
        # The selection for a run can be a strict subset of the frozen project.
        rows = {}
        for run, in db.execute("SELECT run_id FROM runs WHERE project=?", (name,)):
            for row in jobs._rows(db, run):
                rows[row["candidate"]] = row
        return rows

    def confirmed_exit(self, row, outcome):
        return _confirmed_exit(self._db, row, outcome)

    def evidence(self, row):
        return self._db.execute("""SELECT d.kind,d.data FROM events e JOIN details d USING(seq)
                                WHERE e.attempt_id=? AND e.run_id=? AND e.candidate=? AND e.seq<?
                                AND d.kind IN ('v5','artifacts') AND e.state='consumed'
                                AND e.uncertain=0 ORDER BY e.seq""",
                             (row["attempt_id"], row["run_id"], row["candidate"], row["version"])).fetchall()

    def previous_retry(self, **request):
        return _retry_existing(self._db, **request)

    def commit_retry(self, **request):
        if not self._write:
            raise Conflict("Read-only recovery cannot retry")
        return _retry_commit(self._db, **request)


class Ledger:
    """Open an existing user ledger. Opening for queries never takes over supervision."""

    @classmethod
    def initialize(cls, limits, *, max_groups=1):
        """Only provisioning can raise the shared limit, never a project or page."""
        from ledger_capacity import validate_limits
        limits = deepcopy(limits)
        validate_limits(limits)
        if type(max_groups) is not int or not 1 <= max_groups <= limits['affinity_cores']:
            raise ValueError("Invalid user pool group limit")
        limits["max_groups"] = max_groups
        store.Store(initialize=limits)
        return cls()

    def __init__(self, *, read_only=False):
        self._store = store.Store(read_only=read_only)
        self.owner = self._store.owner

    @contextmanager
    def recovery(self, *, write=False):
        with self._store.transaction("retry" if write else None) as db:
            yield _RecoverySession(db, write)

    def claim_project(self, project):
        return self._store.claims(project)

    def verify_recovery(self, root, *, site, freeze_id):
        if self._store.read_only:
            return verified_project(root, site=site, freeze_id=freeze_id, observation=True)
        return verified_project(root, site=site, freeze_id=freeze_id)

    @staticmethod
    def candidate_digest(root, candidate):
        import attempt_artifacts as artifacts
        return artifacts.digest(artifacts.inventory(root, candidate))

    @staticmethod
    def isolate_failed(root, candidate, attempt_id, digest):
        import attempt_artifacts as artifacts
        return artifacts.isolate(root, candidate, attempt_id, digest)

    def admit(self, project, *, site, freeze_id, key, candidates, intent="compute",
              whole_project=False, with_attempts=False):
        """Return the committed run ID, optionally paired with newly inserted attempt IDs.

        Only the transaction winner receives IDs for dispatch. A replay gets an
        empty tuple even if its original attempts are still queued.
        """
        if self._store.read_only:
            raise Conflict("Read-only ledger cannot admit work")
        members = _request(key, candidates)
        batch = store.encode(members)
        name = os.path.normcase(os.path.abspath(project))
        # Replaying an accepted request is a lookup. It must also work when the
        # original site has since gone offline. Dispatch revalidates separately.
        with self._store.transaction() as db:
            existing = _existing(db, name, key, freeze_id, intent, batch, whole_project)
            if existing:
                return (existing, ()) if with_attempts else existing
        root = str(Path(project).resolve())
        if name != os.path.normcase(root):
            raise ValueError("Use the canonical project root for admission and recovery")
        # Full installation checks and probes stay outside the write transaction.
        snapshot = verified_project(project, site=site, freeze_id=freeze_id)
        if name != snapshot["project"] or not set(members).issubset(snapshot["candidates"]):
            raise ValueError("Unknown project or candidate")
        if whole_project and members != sorted(snapshot["candidates"]):
            raise Conflict("Submit the complete frozen candidate set")
        encoded = store.encode(snapshot)
        inserted = []
        with self._store.claims(name), self._store.transaction("admit") as db:
            # Another caller may have committed while the first probe was running.
            existing = _existing(db, name, key, freeze_id, intent, batch, whole_project)
            if existing:
                return (existing, ()) if with_attempts else existing
            prior = db.execute("SELECT snapshot FROM projects WHERE project=?", (name,)).fetchone()
            if prior and prior[0] != encoded:
                raise Conflict("Project already bound to another snapshot")
            if intent != "compute":
                raise ValueError("Unsupported operation")
            if not prior:
                db.execute("INSERT INTO projects VALUES(?,?,?)", (name, root, encoded))
            run_id = uuid4().hex
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?)", (run_id, name, key, intent, batch))
            for cid in members:
                aid = uuid4().hex
                # Claims survive exit. A fresh request key cannot act as a retry.
                cursor = db.execute("""INSERT INTO attempts(attempt_id,run_id,project,candidate,state)
                                       VALUES(?,?,?,?,'queued')
                                       ON CONFLICT DO NOTHING""",
                                    (aid, run_id, name, cid))
                if cursor.rowcount != 1:
                    raise Conflict("Candidate already claimed: " + cid)
                store.event(db, aid)
                inserted.append(aid)
                store._checkpoint("admit.row")
        return (run_id, tuple(inserted)) if with_attempts else run_id

    def lookup(self, project, key):
        """Recover a lost response even if the project or its tools are now offline."""
        name = os.path.normcase(os.path.abspath(project))
        with self._store.transaction() as db:
            row = db.execute("SELECT run_id FROM runs WHERE project=? AND request_key=?",
                             (name, key)).fetchone()
            if row:
                return row[0]
            retry = _retry_row(db, name, key)
            return retry["run_id"] if retry else None

    def attempts(self, run_id):
        with self._store.transaction() as db:
            return [dict(row) for row in db.execute(
                f"""SELECT run_id,attempt_id,project,candidate,state,uncertain
                    FROM {store.current_attempts(db)} WHERE run_id=? ORDER BY candidate""", (run_id,))]

    def events(self, *, after=0, run_id=None):
        with self._store.transaction() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM events WHERE seq>? AND (? IS NULL OR run_id=?) ORDER BY seq",
                (after, run_id, run_id))]

    def reservations(self):
        with self._store.transaction() as db:
            return _active(db)

    def backup(self):
        """Explicit local operator action. Never installs or activates an older store."""
        return self._store.backup()

    def supervise(self):
        """Explicit takeover fences the previous supervisor, including stale workers."""
        from ledger_dispatch import Supervisor
        return Supervisor(self._store)
