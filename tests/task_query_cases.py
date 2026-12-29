"""Replay one registered request against an isolated v3 ledger and a memory double."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import ledger_store
import local_ledger
from native_task_reader import NativeRecord
from task_host import bind_memory, bind_native
from task_query import Capability, Request


NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
CONFIRMED = "2026-12-29T11:59:30+00:00"
REQUEST = Request("local-demo", "reader-1", "dc15" * 16)
CAP = Capability(REQUEST.site, REQUEST.subject, "direct", "managed", 1, True,
                 datetime(2026, 12, 30, tzinfo=timezone.utc))
BATCH = "ac01" * 8
ATTEMPT = "fa18" * 8
FREEZE = "bf19" * 16


def sample():
    # Construct independently of the SQL projection and the application's parser.
    return dict(version=1, **asdict(REQUEST), confirmed_at=CONFIRMED, batches=[
        dict(batch=BATCH, status="recorded", attempts=[
            dict(candidate="A", attempt=ATTEMPT, state="queued", uncertain=False)])])


def multi_batch():
    request = Request("pbs-demo", REQUEST.subject, "bc56" * 16)
    capability = replace(CAP, site=request.site, channel="ssh", scheduler="pbs")
    reader = MemoryReader()
    reader.scope = request
    reader.reply.update(**asdict(request), batches=[
        dict(batch="group-1", status="recorded", attempts=[]),
        dict(batch="group-2", status="unconfirmed", attempts=[]),
        dict(batch="group-3", status="unsent", attempts=[])])
    return capability, request, reader


class MemoryReader:
    scope = REQUEST

    def __init__(self):
        self.reply = sample()

    def read(self, request):
        if request != self.scope:
            raise PermissionError
        return deepcopy(self.reply)


@contextmanager
def fixture():
    # No real home, real credentials, project inputs, admissions or launchers.
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        project = root / "project"
        project.mkdir()
        name = os.path.normcase(str(project))
        with patch("ledger_store._directory", return_value=root / "state"):
            ledger = local_ledger.Ledger.initialize(dict(affinity_cores=2, available_bytes=8 << 30,
                                                          reserve_bytes=1 << 30))
            store = ledger._store
            snapshot = dict(project=name, freeze_id=FREEZE, candidates=["A"])
            with store.transaction("seed") as db:
                db.execute("INSERT INTO projects VALUES(?,?,?)", (name, str(project), ledger_store.encode(snapshot)))
                db.execute("INSERT INTO runs VALUES(?,?,?,?,?)",
                           (BATCH, name, REQUEST.request, "compute", ledger_store.encode(["A"])))
                db.execute("INSERT INTO attempts(attempt_id,run_id,project,candidate,state) VALUES(?,?,?,?,?)",
                           (ATTEMPT, BATCH, name, "A", "queued"))
                db.execute("INSERT INTO events VALUES(1,?,?,?,?,?,0)", (CONFIRMED, BATCH, "A", ATTEMPT, "queued"))
            record = NativeRecord(REQUEST, ledger, ledger.owner, store.instance, project, FREEZE, ("A",))
            yield Cases(root, record)


class Cases:
    def __init__(self, root, record):
        self.root = root
        self.record = record
        self.memory = MemoryReader()

    def host(self, source, capability=CAP):
        if source == "native":
            return bind_native(capability, self.record, clock=lambda: NOW)
        if source == "memory":
            return bind_memory(capability, self.memory, clock=lambda: NOW)
        raise ValueError(source)

    def state(self):
        files = {p.relative_to(self.root).as_posix():
                 (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
                 for p in self.root.rglob("*")}
        with self.record.ledger._store.transaction(read_only=True) as db:
            rows = {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                    for name in ("runs", "attempts", "events", "retries", "units")}
        return files, rows
