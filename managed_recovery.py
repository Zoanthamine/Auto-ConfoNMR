"""Host-only recovery of admitted, frozen projects. Never dispatches calculations."""
import json
from pathlib import Path

from evidence_files import _read_member
from managed_contract import Conflict, aggregate as _aggregate, encode_record


def _versions(rows):
    # A heartbeat during a slow probe must not starve a read-only verdict.
    return {cid: (r["attempt_id"], r["version"], r["state"], r["uncertain"])
            for cid, r in rows.items()}


def _proof(session, row):
    outcome = row["outcome"]
    if outcome not in ("failed", "verifying") or not session.confirmed_exit(row, outcome):
        return None
    records = session.evidence(row)
    if [r["kind"] for r in records] != ["v5", "artifacts"]:
        return None
    try:
        entry, seal = (json.loads(r["data"]) for r in records)
        if (encode_record(entry["identity"]) == row["child"]
                and seal["finished"] is (outcome == "verifying")
                and isinstance(seal["digest"], str)):
            return seal["digest"]
    except (ValueError, KeyError, TypeError):
        return None
    return None


def _inspect(ledger, root, row, proof):
    import candidate_evidence as evidence

    cid = row["candidate"]
    if not proof:
        raise Conflict("Missing managed exit or artifact evidence")
    if ledger.candidate_digest(root, cid) != proof:
        raise Conflict("Candidate artifacts changed")
    if row["outcome"] == "verifying":
        return dict(state="succeeded", evidence=evidence.inspect_candidate(root, cid), digest=proof)
    # No resume from a partial stage, even when a log says it finished.
    state = json.loads(_read_member(root, f"过程文件/{cid}/state.json"))
    expected = dict(identity=evidence.expected_identity(root, cid), status="running")
    if encode_record(state) != encode_record(expected):
        raise Conflict("No matching unfinished candidate")
    return dict(state="failed", reason="nonzero_exit", digest=proof)


def assess(ledger, run_id, *, site):
    """Recompute a project-wide read-only verdict. No authority from cached views."""
    with ledger.recovery() as session:
        project = session.project(run_id)
        rows = session.current(project["project"])
        proofs = {cid: _proof(session, row) for cid, row in rows.items()}
    root = Path(project["root"])
    frozen = json.loads(project["snapshot"])
    current = ledger.verify_recovery(root, site=site, freeze_id=frozen["freeze_id"])
    if encode_record(current) != project["snapshot"]:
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
                item.update(_inspect(ledger, root, row, proofs[cid]))
            except (ValueError, OSError) as exc:
                item.update(state="invalid", reason=str(exc))

    with ledger.recovery() as session:
        if _versions(session.current(project["project"])) != _versions(rows):
            raise Conflict("Project state changed during verification")
    state = _aggregate({r["state"] for r in candidates.values()})
    verified = [cid for cid, r in candidates.items() if r["state"] == "succeeded"]
    retryable = [cid for cid, r in candidates.items() if r["state"] == "failed" and state != "blocked"]
    return dict(project=project["project"], freeze_id=frozen["freeze_id"], state=state,
                verified=verified, retryable=retryable, candidates=candidates)


def retry(ledger, *, site, key, freeze_id, run_id, candidate, attempt_id, version,
          with_attempts=False):
    """Return the retry ID, optionally paired with new dispatch IDs as in Ledger.admit."""
    with ledger.recovery() as session:
        project = session.project(run_id)
        request = dict(project=project["project"], key=key, freeze_id=freeze_id, run_id=run_id,
                       candidate=candidate, attempt_id=attempt_id, version=version)
        prior = session.previous_retry(**request)
        if prior:
            return (prior, ()) if with_attempts else prior

    with ledger.claim_project(project["project"]):
        with ledger.recovery() as session:
            prior = session.previous_retry(**request)
            if prior:
                return (prior, ()) if with_attempts else prior
            row = session.current(project["project"]).get(candidate)
            if (not row or row["attempt_id"] != attempt_id or row["run_id"] != run_id
                    or row["version"] != version or not session.confirmed_exit(row, "failed")):
                raise Conflict("Not the current failed attempt")

        review = assess(ledger, run_id, site=site)
        if candidate not in review["retryable"]:
            raise Conflict("Insufficient evidence for explicit retry")
        try:
            archive = ledger.isolate_failed(project["root"], candidate, attempt_id,
                                        review["candidates"][candidate]["digest"])
            for peer in review["verified"]:
                current = ledger.candidate_digest(project["root"], peer)
                if current != review["candidates"][peer]["digest"]:
                    raise Conflict("Successful peer changed during quarantine")
        except OSError as exc:
            raise Conflict("Cannot isolate failed attempt") from exc
        with ledger.recovery(write=True) as session:
            for cid, record in session.current(project["project"]).items():
                prior = review["candidates"][cid]
                # A queued or running peer may advance independently while we
                # inspect files. Only terminal versions backed this decision.
                terminal = prior["state"] in ("succeeded", "failed", "cancelled")
                if (record["uncertain"] or record["attempt_id"] != prior["attempt_id"]
                        or (terminal and record["version"] != prior["version"])):
                    raise Conflict("Project changed during quarantine")
            new = session.commit_retry(archive=archive, **request)
            return (new, (new,)) if with_attempts else new
