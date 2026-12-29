"""Adapter for an already opened native user ledger. Never reconcile, refresh or admit."""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3

import ledger_store
import local_ledger
import managed_jobs
from task_query import Request


@dataclass(frozen=True)
class NativeRecord:
    """Trusted registration. Private fields stay on the native side of the port."""
    scope: Request
    ledger: local_ledger.Ledger
    owner: str
    instance: str
    project: Path
    freeze_id: str
    candidates: tuple[str, ...]


def _unique_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Conflicting project fields")
    return value


class NativeReader:
    def __init__(self, record, *, clock):
        self.scope = record.scope
        self._record = record
        self._clock = clock

    def read(self, request):
        record = self._record
        store = record.ledger._store
        if (request != record.scope or record.owner != store.owner or record.instance != store.instance
                or not record.project.is_absolute() or ".." in record.project.parts
                or not re.fullmatch("[0-9a-f]{64}", record.freeze_id)):
            raise PermissionError
        name = os.path.normcase(str(record.project))
        try:
            # Use the admission reader and the current-attempt reader in ONE
            # validated transaction. Never mix a retry with an older observation.
            with store.transaction(read_only=True) as db:
                members = sorted(record.candidates)
                run = local_ledger._existing(db, name, request.request, record.freeze_id,
                                             "compute", ledger_store.encode(members), whole_project=True)
                if run is None:
                    return None
                project = db.execute("SELECT root,snapshot FROM projects WHERE project=?", (name,)).fetchone()
                if not project or os.path.normcase(project["root"]) != name:
                    raise PermissionError
                snapshot = json.loads(project["snapshot"], object_pairs_hook=_unique_fields)
                if type(snapshot["candidates"]) is not list:
                    raise ValueError("Invalid candidate list")
                if snapshot["project"] != name:
                    raise PermissionError
                rows = managed_jobs._rows(db, run)
                if (not rows or [r["candidate"] for r in rows] != members
                        or not re.fullmatch("[0-9a-f]{32}", run)):
                    raise ValueError("Incomplete native record")
                attempts, stamps = [], []
                for row in rows:
                    if row["project"] != name:
                        raise PermissionError
                    event = db.execute("""
                        SELECT utc FROM events WHERE seq=? AND run_id=? AND attempt_id=?
                        AND candidate=? AND state=? AND uncertain=?""",
                        (row["version"], run, row["attempt_id"], row["candidate"], row["state"],
                         row["uncertain"])).fetchone()
                    if not event:
                        raise ValueError("Unconfirmed attempt")
                    stamp = datetime.fromisoformat(event["utc"])
                    if stamp.tzinfo != timezone.utc or stamp > self._clock():
                        raise ValueError("Unconfirmed attempt time")
                    stamps.append(stamp)
                    attempts.append(dict(candidate=row["candidate"], attempt=row["attempt_id"],
                                         state=row["state"], uncertain=bool(row["uncertain"])))
        except local_ledger.Conflict as exc:
            raise PermissionError from exc
        except sqlite3.Error as exc:
            raise OSError("Ledger unavailable") from exc
        # Bound the freshness of the whole record by its oldest current attempt.
        return dict(version=1, **asdict(record.scope), confirmed_at=min(stamps).isoformat(),
                    batches=[dict(batch=run, status="recorded", attempts=attempts)])
