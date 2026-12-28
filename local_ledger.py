"""Durable local admission. This host-side API never runs a calculation."""
import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import ledger_store as store


def verified_project(project, *, site, freeze_id):
    # Response recovery and accounting must work without loading V5 or a site.
    from ledger_project import verified_project as verify
    return verify(project, site=site, freeze_id=freeze_id)


class Conflict(ValueError):
    """Request key, candidate ownership or transition conflict (future HTTP 409)."""


def _request(key, candidates):
    if not isinstance(key, str) or not key.isprintable() or not key.strip() or len(key) > 256:
        raise ValueError("Expected a nonempty request key of at most 256 characters")
    if (not isinstance(candidates, (list, tuple)) or not candidates
            or not all(isinstance(c, str) for c in candidates)
            or len(set(candidates)) != len(candidates)):
        raise ValueError("Expected distinct candidate names")
    return sorted(candidates)


def _existing(db, name, key, freeze_id, intent, batch):
    row = db.execute("""SELECT r.run_id, r.intent, r.members, p.snapshot
                        FROM runs r LEFT JOIN projects p USING(project)
                        WHERE r.project=? AND r.request_key=?""", (name, key)).fetchone()
    if row is None:
        return None
    if not row["snapshot"]:
        raise ValueError("Missing accepted project")
    if (row["intent"] != intent or row["members"] != batch
            or json.loads(row["snapshot"])["freeze_id"] != freeze_id):
        raise Conflict("Request key reused with different content")
    return row["run_id"]


def _active(db):
    rows = db.execute("""SELECT a.attempt_id, a.project, a.state, a.uncertain, a.volumes, p.snapshot
                         FROM attempts a LEFT JOIN projects p USING(project)
                         WHERE a.state NOT IN ('queued','exited') ORDER BY a.rowid""").fetchall()
    if any(not row["snapshot"] for row in rows):
        raise ValueError("Unconfirmed reservation without project metadata")
    return [dict(attempt_id=a["attempt_id"], project=a["project"], state=a["state"],
                 uncertain=bool(a["uncertain"]), volumes=json.loads(a["volumes"]),
                 budget=json.loads(a["snapshot"])["budget"]) for a in rows]


class Ledger:
    """Open an existing user ledger. Opening for queries never takes over supervision."""

    @classmethod
    def initialize(cls, limits):
        from ledger_capacity import validate_limits
        limits = deepcopy(limits)
        validate_limits(limits)
        store.Store(initialize=limits)
        return cls()

    def __init__(self):
        self._store = store.Store()
        self.owner = self._store.owner

    def admit(self, project, *, site, freeze_id, key, candidates, intent="compute"):
        """Return the run ID only after committing all claims and initial events."""
        members = _request(key, candidates)
        batch = store.encode(members)
        name = os.path.normcase(os.path.abspath(project))
        # Replaying an accepted request is a lookup. It must also work when the
        # original site has since gone offline. Dispatch revalidates separately.
        with self._store.transaction() as db:
            existing = _existing(db, name, key, freeze_id, intent, batch)
            if existing:
                return existing
        root = str(Path(project).resolve())
        if name != os.path.normcase(root):
            raise ValueError("Use the canonical project root for admission and recovery")
        # Full installation checks and probes stay outside the write transaction.
        snapshot = verified_project(project, site=site, freeze_id=freeze_id)
        if name != snapshot["project"] or not set(members).issubset(snapshot["candidates"]):
            raise ValueError("Unknown project or candidate")
        encoded = store.encode(snapshot)
        with self._store.transaction("admit") as db:
            # Another caller may have committed while the first probe was running.
            existing = _existing(db, name, key, freeze_id, intent, batch)
            if existing:
                return existing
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
                                       ON CONFLICT(project,candidate) DO NOTHING""",
                                    (aid, run_id, name, cid))
                if cursor.rowcount != 1:
                    raise Conflict("Candidate already claimed: " + cid)
                store.event(db, aid)
                store._checkpoint("admit.row")
        return run_id

    def lookup(self, project, key):
        """Recover a lost response even if the project or its tools are now offline."""
        name = os.path.normcase(os.path.abspath(project))
        with self._store.transaction() as db:
            row = db.execute("SELECT run_id FROM runs WHERE project=? AND request_key=?",
                             (name, key)).fetchone()
            return row[0] if row else None

    def attempts(self, run_id):
        with self._store.transaction() as db:
            return [dict(row) for row in db.execute(
                """SELECT run_id,attempt_id,project,candidate,state,uncertain
                   FROM attempts WHERE run_id=? ORDER BY candidate""", (run_id,))]

    def events(self, *, after=0, run_id=None):
        with self._store.transaction() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM events WHERE seq>? AND (? IS NULL OR run_id=?) ORDER BY seq",
                (after, run_id, run_id))]

    def reservations(self):
        with self._store.transaction() as db:
            return _active(db)

    def supervise(self):
        """Explicit takeover fences the previous supervisor, including stale workers."""
        from ledger_dispatch import Supervisor
        return Supervisor(self._store)
