"""One target-side application service for managed v3 requests, including P11."""
from typing import Protocol

from managed_contract import STUDIO, assessment, check_request


class JobPort(Protocol):
    """Bound by the host. Transport credentials are never part of the body."""
    def __call__(self, operation: str, body: dict) -> dict: ...


class Target(Protocol):
    """One trusted site, project and open ledger for the duration of a request."""
    def admit(self, body, *, whole_project): ...
    def bound(self, body, *, whole_project): ...
    def reconcile(self, run): ...
    def cancel(self, run, subject, *, require_fresh): ...
    def retry(self, run, subject, body): ...
    def launch(self, run, attempts, body): ...
    def publish(self, run, body): ...
    def snapshot(self, run, after, *, progress): ...
    def assess(self, run): ...


def operate(target: Target, operation: str, body: dict) -> dict:
    """Only a newly committed whole-project admission or retry may start a guardian."""
    check_request(operation, body)
    whole = operation in STUDIO
    action = operation.removeprefix("studio_")
    new = ()
    if action == "admit":
        new = target.admit(body, whole_project=whole)
    run = target.bound(body, whole_project=whole)
    if action == "publish":
        return target.publish(run, body)
    if action == "reconcile":
        target.reconcile(run)
    if action in ("cancel", "retry"):
        subject = {k: body[k] for k in ("candidate", "attempt_id", "version")}
        if action == "cancel":
            target.cancel(run, subject, require_fresh=whole)
        else:
            new = target.retry(run, subject, body)
    if whole and new:
        target.launch(run, new, body)
    result = target.snapshot(run, body["after"], progress=whole)
    if whole:
        _assessment(target, result)
    return result


def _coverage(evidence):
    from managed_contract import _COVERAGE
    counts = {key: evidence[key] for key in _COVERAGE}
    counts["stages"] = {k: dict(entering=row["entering"], retained=row["retained"])
                        for k, row in evidence["accounting"].get("stages", {}).items()}
    return counts


def _assessment(target, result):
    """Exit is not a scientific result. A verdict must describe this exact snapshot."""
    attempts = result["attempts"]
    verdict = None
    if any(a["outcome"] in ("verifying", "failed") for a in attempts):
        try:
            fresh = target.assess(result["run_id"])
            if all(all(fresh["candidates"][a["candidate"]][k] == a[k]
                       for k in ("run_id", "attempt_id", "version")) for a in attempts):
                verdict = fresh
        except (ValueError, OSError):
            # Retain process evidence. Never offer retry based on cached science.
            pass

    for item in attempts:
        cid = item["candidate"]
        match = verdict["candidates"][cid] if verdict else {}
        item.update(verified=False, retryable=False, reason=None, coverage=None)
        if item["uncertain"]:
            item["reason"] = "unknown"
        elif item["outcome"] == "cancelled":
            item["reason"] = "cancelled"
        elif match.get("state") == "succeeded":
            item.update(verified=True, coverage=_coverage(match["evidence"]))
        elif match.get("state") == "failed":
            item.update(reason="nonzero_exit", retryable=cid in verdict["retryable"])
        elif item["outcome"] is not None:
            item["reason"] = "invalid_evidence" if verdict else "verification_unavailable"
    result["assessment"] = assessment(attempts)
