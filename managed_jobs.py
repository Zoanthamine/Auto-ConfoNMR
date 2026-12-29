"""Private Linux controls. The client requests cancellation by version, never PID."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import time

from ledger_dispatch import Worker
from ledger_capacity import CapacityError
import ledger_store as store
from local_ledger import Conflict
import managed_unit


def upgrade(ledger):
    """Opt into managed records. Retry support requires a drained ledger."""
    ledger._store.upgrade()


def _detail(db, aid, kind, **data):
    seq = store.event(db, aid)
    db.execute("INSERT INTO details VALUES(?,?,?)", (seq, kind, store.encode(data)))


def history(ledger, run_id, *, after=0):
    """Cursor includes rejected messages for audit. They never update the view."""
    with ledger._store.transaction() as db:
        return _history(db, run_id, after=after)


def _history(db, run_id, *, after=0):
    rows = db.execute("""SELECT e.*,coalesce(d.kind,'transition') AS kind,d.data
                       FROM events e LEFT JOIN details d USING(seq)
                       WHERE e.run_id=? AND e.seq>? ORDER BY e.seq""", (run_id, after))
    return [dict(row, data=json.loads(row["data"] or "{}")) for row in rows]


def _connection(row):
    if row["uncertain"]:
        return "unknown"
    if row["state"] == "exited":
        return "closed"
    if not row["heartbeat"]:
        return "pending"
    age = datetime.now(timezone.utc) - datetime.fromisoformat(row["heartbeat"])
    return "connected" if 0 <= age.total_seconds() < 10 else "stale"


def _rows(db, run_id):
    # A cursor moves with every event. A control version moves only on a
    # transition, so polling and software telemetry cannot starve cancellation.
    return db.execute(f"""
        SELECT a.*, u.cancelled, u.heartbeat, u.outcome, u.receipt, u.entry, u.child,
            (SELECT MAX(e.seq) FROM events e LEFT JOIN details d USING(seq)
             WHERE e.attempt_id=a.attempt_id AND
             (d.kind IS NULL OR d.kind IN ('cancel','exit','unknown','retry'))) AS version
        FROM {store.current_attempts(db)} a LEFT JOIN units u USING(attempt_id)
        WHERE a.run_id=? ORDER BY a.candidate""", (run_id,)).fetchall()


def status(ledger, run_id):
    """Reconnect without taking over, granting a permit or exposing its value."""
    with ledger._store.transaction() as db:
        result = []
        for row in _rows(db, run_id):
            item = {k: row[k] for k in ("run_id", "candidate", "attempt_id", "version",
                                        "state", "uncertain", "heartbeat", "outcome")}
            item["cancelling"] = bool(row["cancelled"]) and row["state"] != "exited"
            item["connection"] = _connection(row)
            item["receipt"] = json.loads(row["receipt"]) if row["receipt"] else None
            result.append(item)
        return result


def _live(ledger, row):
    worker = Worker(**json.loads(row["worker"]))
    return (worker.instance == ledger._store.instance and worker.unit == row["attempt_id"]
            and worker.owner == ledger.owner and managed_unit.matches(worker))


def _unknown(db, aid, reason):
    changed = db.execute("""UPDATE attempts SET uncertain=1 WHERE attempt_id=?
                            AND state NOT IN ('queued','exited') AND uncertain=0""", (aid,))
    if changed.rowcount:
        _detail(db, aid, "unknown", reason=reason)


def reconcile(ledger, run_id):
    """Conservative restart. Never infer that a missing supervisor had no children."""
    with ledger._store.transaction("reconcile") as db:
        for row in _rows(db, run_id):
            if (row["state"] == "consumed" and row["cancelled"] is not None
                    and not row["uncertain"] and not _live(ledger, row)):
                _unknown(db, row["attempt_id"], "unconfirmed supervisor")
    return status(ledger, run_id)


def _exit(db, aid, outcome, receipt):
    db.execute("UPDATE attempts SET state='exited',permit=NULL WHERE attempt_id=?", (aid,))
    db.execute("UPDATE units SET outcome=?,receipt=? WHERE attempt_id=?",
               (outcome, store.encode(receipt), aid))
    _detail(db, aid, "exit", outcome=outcome, **receipt)


def _not_started(db, aid):
    _exit(db, aid, "cancelled", dict(started=False, v5_authorized=False, returncode=None,
                                     signals=[], reaped=[], empty=True))


def cancel(ledger, *, run_id, candidate, attempt_id, version, require_fresh=False):
    """Commit only an intent for a consumed attempt. Only its owner can signal."""
    with ledger._store.transaction("cancel") as db:
        row = next((r for r in _rows(db, run_id) if r["attempt_id"] == attempt_id
                    and r["candidate"] == candidate), None)
        if (not row or type(version) is not int or version != row["version"]
                or row["uncertain"] or row["cancelled"] or row["state"] == "exited"
                or (require_fresh and _connection(row) == "stale")):
            raise Conflict("Stale, terminal or uncertain attempt")
        if row["state"] == "consumed":
            if row["cancelled"] is None:
                raise Conflict("No managed owner")
            if not _live(ledger, row):
                raise Conflict("Cannot confirm the active owner")
            db.execute("UPDATE units SET cancelled=1 WHERE attempt_id=?", (attempt_id,))
            _detail(db, attempt_id, "cancel")
        else:
            # A concurrent consumer either won the write lock first, changing
            # the version, or will see exited and no permit when it gets in.
            db.execute("INSERT INTO units(attempt_id,cancelled) VALUES(?,1)", (attempt_id,))
            _not_started(db, attempt_id)


def _spawn(row, site):
    from managed_v5 import spawn
    return spawn(row, site)


def _report(db, aid, number, kind, values, *, active):
    if type(number) is not int or number < 1 or kind not in ("started", "finished"):
        raise ValueError("Invalid software message")
    accepted = False
    if active:
        changed = db.execute("""UPDATE units SET last_message=?
                                WHERE attempt_id=? AND entry=1 AND last_message<?""",
                             (number, aid, number))
        accepted = changed.rowcount == 1
    _detail(db, aid, "software" if accepted else "late",
            number=number, event=kind, values=values)
    return accepted


class Session:
    """One dedicated supervisor process for one attempt. Never reuse the process."""

    def __init__(self, manager, aid, worker):
        self.manager = manager
        self.store = manager._store
        self.aid = aid
        self.worker = worker
        self.next_beat = 0.0

    def _identity(self):
        if managed_unit.current(self.store.instance, self.aid) != self.worker:
            raise Conflict("Supervisor identity changed")

    def _check(self, db):
        self._identity()
        return self.manager._bound(db, self.aid, "consumed", self.worker)

    def _cancelled(self, db):
        return bool(db.execute("SELECT cancelled FROM units WHERE attempt_id=?", (self.aid,)).fetchone()[0])

    @contextmanager
    def authorize(self):
        # Fence takeover until the nonblocking pidfd operation is complete.
        with self.store.transaction("signal") as db:
            self._check(db)
            if not self._cancelled(db):
                raise Conflict("Missing cancellation request")
            yield

    def pulse(self):
        now = time.monotonic()
        beat = now >= self.next_beat
        with self.store.transaction("heartbeat" if beat else None) as db:
            self._check(db)
            if beat:
                db.execute("UPDATE units SET heartbeat=? WHERE attempt_id=?",
                           (datetime.now(timezone.utc).isoformat(), self.aid))
                self.next_beat = now + 1.0
            return self._cancelled(db)

    def report(self, number, kind, values):
        """Order by the attempt's producer counter, independently of the audit cursor."""
        with self.store.transaction("report") as db:
            try:
                self._check(db)
            except Conflict:
                active = False
            else:
                active = True
            return _report(db, self.aid, number, kind, values, active=active)

    def _claim_entry(self):
        with self.store.transaction("entry") as db:
            row = self._check(db)
            if self._cancelled(db):
                _not_started(db, self.aid)
                return None
            changed = db.execute("UPDATE units SET entry=1 WHERE attempt_id=? AND entry=0", (self.aid,))
            if changed.rowcount != 1:
                raise Conflict("Entry already claimed")
            _detail(db, self.aid, "entry", worker=json.loads(row["worker"]))
            return row

    def run(self, permit, *, site, observation):
        while True:
            self._identity()
            try:
                self.manager._consume(self.aid, self.worker, permit, site=site,
                                      observation=observation, managed=True)
                break
            except CapacityError:
                # Only retry a rolled-back check, never the entry below.
                if not callable(observation):
                    raise
                time.sleep(1)
        try:
            self._run(site)
        except Exception as exc:
            # Failure to write this diagnostic still leaves consumed charged.
            with self.store.transaction("lost") as db:
                _unknown(db, self.aid, type(exc).__name__)
            raise

    def _run(self, site):
        managed_unit.arm()
        row = self._claim_entry()
        if row is None:
            return
        process = _spawn(row, site)
        receipt = managed_unit.monitor(process, pulse=self.pulse, authorize=self.authorize)
        code = receipt["returncode"]
        if (receipt["empty"] is not True or type(code) is not int
                or dict(pid=process.pid, returncode=code) not in receipt["reaped"]):
            raise Conflict("Missing complete unit exit evidence")
        with self.store.transaction("exit") as db:
            self._check(db)
            authorized = db.execute("SELECT child IS NOT NULL FROM units WHERE attempt_id=?",
                                    (self.aid,)).fetchone()[0]
            withheld = db.execute("""SELECT 1 FROM events JOIN details USING(seq)
                                     WHERE attempt_id=? AND kind IN ('withheld','tool_withheld')""",
                                  (self.aid,)).fetchone()
            if (receipt["signals"] or withheld) and self._cancelled(db):
                outcome = "cancelled"
            else:
                outcome = "failed" if code or not authorized else "verifying"
            _exit(db, self.aid, outcome, dict(started=True, v5_authorized=bool(authorized), **receipt))
