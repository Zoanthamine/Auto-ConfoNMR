"""User-wide reservations and simulated supervision. No process launcher."""
from copy import deepcopy
import json
from uuid import uuid4

import ledger_store as store
from ledger_capacity import check_capacity, volume_costs
import local_ledger
from local_ledger import Conflict


def _capacity(db, observation):
    limits = db.execute("SELECT limits FROM pool").fetchone()[0]
    check_capacity(json.loads(limits), local_ledger._active(db), observation)


class Supervisor:
    def __init__(self, database):
        self._store = database
        self._epoch = uuid4().hex
        with self._store.transaction("takeover") as db:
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

    def _verify(self, aid, state, site):
        with self._store.transaction() as db:
            row = self._expect(db, aid, state)
        frozen = json.loads(row["snapshot"])
        current = local_ledger.verified_project(row["root"], site=site, freeze_id=frozen["freeze_id"])
        if store.encode(current) != row["snapshot"]:
            raise Conflict("Frozen project changed")

    def reserve(self, aid, *, site, observation, costs=None):
        """Move one queued candidate into the pool, or roll back the entire decision."""
        self._verify(aid, "queued", site)
        charges = volume_costs({} if costs is None else costs)
        observation = deepcopy(observation)
        with self._store.transaction("reserve") as db:
            self._expect(db, aid, "queued")
            db.execute("UPDATE attempts SET state='reserved',volumes=? WHERE attempt_id=?",
                       (store.encode(charges), aid))
            store._checkpoint("reserve.row")
            # The provisional row is already included, exactly once.
            _capacity(db, observation)
            store.event(db, aid)
