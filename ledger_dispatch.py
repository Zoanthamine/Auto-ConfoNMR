"""User-wide reservations, single-use permits and the simulation boundary."""
from copy import deepcopy
from dataclasses import asdict, dataclass
import json
from uuid import uuid4

import ledger_store as store
from ledger_capacity import check_capacity, volume_costs
import local_ledger
from local_ledger import Conflict


@dataclass(frozen=True)
class Worker:
    """Trusted supervisor observations. A PID alone cannot identify a worker."""
    owner: str
    instance: str
    boot_id: str
    pid: int
    start_ticks: int
    pgid: int
    unit: str

    def __post_init__(self):
        for value in (self.owner, self.instance, self.boot_id, self.unit):
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                raise ValueError("Missing worker identity")
        for value in (self.pid, self.start_ticks, self.pgid):
            if type(value) is not int or value <= 0:
                raise ValueError("Invalid process identity")


def _simulated_entry(attempt_id):
    """Deliberate no-op. Tests count this boundary independently of the ledger."""


def _capacity(db, observation):
    limits = db.execute("SELECT limits FROM pool").fetchone()[0]
    policy = json.loads(limits)
    # Unversioned historical pools have no recorded cross-project opt-in.
    policy.setdefault("max_groups", 1)
    check_capacity(policy, local_ledger._active(db), observation)


class Supervisor:
    def __init__(self, database, *, join=False):
        self._store = database
        self._epoch = uuid4().hex
        with self._store.transaction("join" if join else "takeover") as db:
            if join:
                # Sibling guardians share a generation. Only supervise() takes over.
                db.execute("UPDATE pool SET epoch=? WHERE epoch IS NULL", (self._epoch,))
                self._epoch = db.execute("SELECT epoch FROM pool").fetchone()[0]
                return
            db.execute("UPDATE pool SET epoch=?", (self._epoch,))
            # A disconnected worker could still be running. Preserve the last
            # durable phase and all charges. Queries alone never do this.
            affected = db.execute("""SELECT attempt_id FROM attempts WHERE uncertain=0
                                     AND state NOT IN ('queued','exited') ORDER BY rowid""").fetchall()
            for row in affected:
                db.execute("UPDATE attempts SET uncertain=1 WHERE attempt_id=?", (row[0],))
                store.event(db, row[0])

    def _expect(self, db, aid, state):
        row = db.execute("""SELECT a.*, p.root, p.snapshot FROM attempts a
                            JOIN projects p USING(project) JOIN pool ON pool.epoch=?
                            WHERE a.attempt_id=? AND a.state=? AND a.uncertain=0""",
                         (self._epoch, aid, state)).fetchone()
        if row is None:
            raise Conflict("Unknown, uncertain, stale or out-of-order attempt")
        return row

    def _bound(self, db, aid, state, worker, permit=None):
        row = self._expect(db, aid, state)
        if type(worker) is not Worker or row["worker"] != store.encode(asdict(worker)):
            raise Conflict("Worker does not match the registered attempt")
        if state == "permitted" and (not isinstance(permit, str) or row["permit"] != permit):
            raise Conflict("Missing or mismatched permit")
        return row

    def _verify(self, aid, state, site):
        with self._store.transaction() as db:
            row = self._expect(db, aid, state)
        frozen = json.loads(row["snapshot"])
        current = local_ledger.verified_project(row["root"], site=site, freeze_id=frozen["freeze_id"])
        if store.encode(current) != row["snapshot"]:
            raise Conflict("Frozen project changed")

    def _observe(self, observation):
        # The host samples after any slow probe, before taking the write lock.
        return deepcopy(observation() if callable(observation) else observation)

    def reserve(self, aid, *, site, observation, costs=None):
        """Move one queued candidate into the pool, or roll back the entire decision."""
        self._verify(aid, "queued", site)
        roles = {} if costs is None else deepcopy(costs)
        charges = volume_costs(roles)
        observation = self._observe(observation)
        with self._store.transaction("reserve") as db:
            self._expect(db, aid, "queued")
            db.execute("UPDATE attempts SET state='reserved',volumes=? WHERE attempt_id=?",
                       (store.encode(charges), aid))
            if roles and store.version(db) >= 2:
                db.execute("INSERT INTO bindings VALUES(?,?)", (aid, store.encode(roles)))
            store._checkpoint("reserve.row")
            # The provisional row is already included, exactly once.
            _capacity(db, observation)
            store.event(db, aid)

    def register(self, aid, worker):
        if type(worker) is not Worker or worker.owner != self._store.owner:
            raise Conflict("Worker belongs to another user")
        process = [worker.owner, worker.instance, worker.boot_id, worker.pid, worker.start_ticks]
        with self._store.transaction("register") as db:
            self._expect(db, aid, "reserved")
            if db.execute("SELECT 1 FROM attempts WHERE worker_id=?", (store.encode(process),)).fetchone():
                raise Conflict("Process identity already bound")
            db.execute("""UPDATE attempts SET state='registered',worker=?,worker_id=?
                          WHERE attempt_id=?""", (store.encode(asdict(worker)), store.encode(process), aid))
            store.event(db, aid)

    def grant(self, aid, worker, *, site, observation):
        """Bind one fresh permit to a registered attempt. Only return it after commit."""
        self._verify(aid, "registered", site)
        observation = self._observe(observation)
        token = uuid4().hex
        with self._store.transaction("grant") as db:
            self._bound(db, aid, "registered", worker)
            _capacity(db, observation)
            db.execute("UPDATE attempts SET state='permitted',permit=? WHERE attempt_id=?", (token, aid))
            store.event(db, aid)
        return token

    def _consume(self, aid, worker, permit, *, site, observation, managed=False):
        self._verify(aid, "permitted", site)
        observation = self._observe(observation)
        with self._store.transaction("consume") as db:
            self._bound(db, aid, "permitted", worker, permit)
            _capacity(db, observation)
            changed = db.execute("""UPDATE attempts SET state='consumed',permit=NULL
                                    WHERE attempt_id=? AND state='permitted' AND permit=?""", (aid, permit))
            if changed.rowcount != 1:
                raise Conflict("Permit already consumed")
            if managed:
                db.execute("INSERT INTO units(attempt_id) VALUES(?)", (aid,))
            store.event(db, aid)

    def simulate(self, aid, worker, permit, *, site, observation):
        """Consume once, then simulate outside the transaction. Never replay on error."""
        self._consume(aid, worker, permit, site=site, observation=observation)
        # A crash on either side leaves a charged, consumed attempt. A new
        # supervisor cannot infer whether the simulated action ever ran.
        store._checkpoint("entry.before")
        # A takeover or loss of storage already visible here must stop this
        # caller. Never hold the read transaction across the simulated call.
        with self._store.transaction() as db:
            self._bound(db, aid, "consumed", worker)
        _simulated_entry(aid)
        store._checkpoint("entry.after")
        with self._store.transaction("exit") as db:
            self._bound(db, aid, "consumed", worker)
            db.execute("UPDATE attempts SET state='exited' WHERE attempt_id=?", (aid,))
            store.event(db, aid)
