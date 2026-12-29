"""Host-only recovery of admitted, frozen projects. Never dispatches calculations."""
import json
from pathlib import Path

import attempt_artifacts as artifacts
import ledger_store as store
import local_ledger as local
from local_ledger import Conflict
import managed_jobs as jobs
from runtime_files import _read_member


def _project(db, run_id):
    row = db.execute("""SELECT p.* FROM projects p JOIN runs r USING(project)
                        WHERE r.run_id=?""", (run_id,)).fetchone()
    if not row or store.version(db) < 3:
        raise Conflict("Unknown run or explicit ledger upgrade required")
    return row


def _current(db, name):
    # The selection for a run can be a strict subset of the frozen project.
    rows = {}
    for run, in db.execute("SELECT run_id FROM runs WHERE project=?", (name,)):
        for row in jobs._rows(db, run):
            rows[row["candidate"]] = row
    return rows


def _versions(rows):
    # A heartbeat during a slow probe must not starve a read-only verdict.
    return {cid: (r["attempt_id"], r["version"], r["state"], r["uncertain"])
            for cid, r in rows.items()}


def _proof(db, row):
    outcome = row["outcome"]
    if outcome not in ("failed", "verifying") or not local._confirmed_exit(db, row, outcome):
        return None
    records = db.execute("""SELECT d.kind,d.data FROM events e JOIN details d USING(seq)
                            WHERE e.attempt_id=? AND e.run_id=? AND e.candidate=? AND e.seq<?
                            AND d.kind IN ('v5','artifacts') AND e.state='consumed'
                            AND e.uncertain=0 ORDER BY e.seq""",
                         (row["attempt_id"], row["run_id"], row["candidate"], row["version"])).fetchall()
    if [r["kind"] for r in records] != ["v5", "artifacts"]:
        return None
    try:
        entry, seal = (json.loads(r["data"]) for r in records)
        if (store.encode(entry["identity"]) == row["child"]
                and seal["finished"] is (outcome == "verifying")
                and isinstance(seal["digest"], str)):
            return seal["digest"]
    except (ValueError, KeyError, TypeError):
        return None
    return None


def _inspect(root, row, proof):
    import candidate_evidence as evidence

    cid = row["candidate"]
    if not proof:
        raise Conflict("Missing managed exit or artifact evidence")
    if artifacts.digest(artifacts.inventory(root, cid)) != proof:
        raise Conflict("Candidate artifacts changed")
    if row["outcome"] == "verifying":
        return dict(state="succeeded", evidence=evidence.inspect_candidate(root, cid), digest=proof)
    # No resume from a partial stage, even when a log says it finished.
    state = json.loads(_read_member(root, f"过程文件/{cid}/state.json"))
    expected = dict(identity=evidence.expected_identity(root, cid), status="running")
    if store.encode(state) != store.encode(expected):
        raise Conflict("No matching unfinished candidate")
    return dict(state="failed", reason="nonzero_exit", digest=proof)


def _aggregate(states):
    if "invalid" in states or "unknown" in states:
        return "blocked"
    if states == {"succeeded"}:
        return "succeeded"
    if states == {"failed"}:
        return "failed"
    if states == {"cancelled"}:
        return "cancelled"
    if states <= {"succeeded", "failed", "cancelled"}:
        return "partial_failure" if "succeeded" in states else "failed"
    return "incomplete"


def assess(ledger, run_id, *, site):
    """Recompute a project-wide read-only verdict. No authority from cached views."""
    with ledger._store.transaction() as db:
        project = _project(db, run_id)
        rows = _current(db, project["project"])
        proofs = {cid: _proof(db, row) for cid, row in rows.items()}
    root = Path(project["root"])
    frozen = json.loads(project["snapshot"])
    current = local.verified_project(root, site=site, freeze_id=frozen["freeze_id"])
    if store.encode(current) != project["snapshot"]:
        raise Conflict("Frozen project changed")

    candidates = {}
    for cid in frozen["candidates"]:
        row = rows.get(cid)
        if row is None:
            candidates[cid] = dict(state="unsubmitted")
            continue
        item = candidates[cid] = {k: row[k] for k in ("attempt_id", "run_id", "version")}
        if row["uncertain"]:
            item.update(state="unknown")
        elif row["state"] != "exited":
            item.update(state=row["state"])
        elif row["outcome"] == "cancelled":
            item.update(state="cancelled")
        else:
            try:
                item.update(_inspect(root, row, proofs[cid]))
            except (ValueError, OSError) as exc:
                item.update(state="invalid", reason=str(exc))

    with ledger._store.transaction() as db:
        if _versions(_current(db, project["project"])) != _versions(rows):
            raise Conflict("Project state changed during verification")
    state = _aggregate({r["state"] for r in candidates.values()})
    verified = [cid for cid, r in candidates.items() if r["state"] == "succeeded"]
    retryable = [cid for cid, r in candidates.items() if r["state"] == "failed" and state != "blocked"]
    return dict(project=project["project"], freeze_id=frozen["freeze_id"], state=state,
                verified=verified, retryable=retryable, candidates=candidates)


def retry(ledger, *, site, key, freeze_id, run_id, candidate, attempt_id, version,
          with_attempts=False):
    """Return the retry ID, optionally paired with new dispatch IDs as in Ledger.admit."""
    with ledger._store.transaction() as db:
        project = _project(db, run_id)
        request = dict(project=project["project"], key=key, freeze_id=freeze_id, run_id=run_id,
                       candidate=candidate, attempt_id=attempt_id, version=version)
        prior = local._retry_existing(db, **request)
        if prior:
            return (prior, ()) if with_attempts else prior

    with ledger._store.claims(project["project"]):
        with ledger._store.transaction() as db:
            prior = local._retry_existing(db, **request)
            if prior:
                return (prior, ()) if with_attempts else prior
            row = _current(db, project["project"]).get(candidate)
            if (not row or row["attempt_id"] != attempt_id or row["run_id"] != run_id
                    or row["version"] != version or not local._confirmed_exit(db, row, "failed")):
                raise Conflict("Not the current failed attempt")

        review = assess(ledger, run_id, site=site)
        if candidate not in review["retryable"]:
            raise Conflict("Insufficient evidence for explicit retry")
        try:
            archive = artifacts.isolate(project["root"], candidate, attempt_id,
                                        review["candidates"][candidate]["digest"])
            for peer in review["verified"]:
                current = artifacts.inventory(project["root"], peer)
                if artifacts.digest(current) != review["candidates"][peer]["digest"]:
                    raise Conflict("Successful peer changed during quarantine")
        except OSError as exc:
            raise Conflict("Cannot isolate failed attempt") from exc
        with ledger._store.transaction("retry") as db:
            for cid, record in _current(db, project["project"]).items():
                prior = review["candidates"][cid]
                # A queued or running peer may advance independently while we
                # inspect files. Only terminal versions backed this decision.
                terminal = prior["state"] in ("succeeded", "failed", "cancelled")
                if (record["uncertain"] or record["attempt_id"] != prior["attempt_id"]
                        or (terminal and record["version"] != prior["version"])):
                    raise Conflict("Project changed during quarantine")
            new = local._retry_commit(db, archive=archive, **request)
            return (new, (new,)) if with_attempts else new
