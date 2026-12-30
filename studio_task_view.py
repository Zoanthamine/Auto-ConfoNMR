"""Display capabilities for the Studio task panel. These are never execution grants."""
import re

from task_query import Observation, Request


def _action(blocked):
    return dict(enabled=not blocked, reason=blocked)


def _attempt_actions(row, online, submit):
    reason = ("offline" if not online else
              "checking" if row["cancelling"] else
              "unknown" if row["uncertain"] or row["connection"] not in {"closed", "pending", "connected"}
              else None)
    return {
        "cancel": _action(reason or ("finished" if row["state"] == "exited" else None)),
        "retry": _action(reason or ("read_only" if not submit else
                                    None if row["retryable"] else "not_retryable")),
    }


def present(result, *, report_access=True):
    """A managed request is one admission containing independent candidate attempts."""
    rows = result["attempts"]
    online = result["online"]
    delivery = result.get("delivery") or {}
    verified = (result["assessment"] == "succeeded" and bool(rows)
                and all(row["verified"] and not row["uncertain"] for row in rows))
    if result["assessment"] == "succeeded" and not verified:
        result["assessment"] = "blocked"
    blocked = ("offline" if not online else "unverified" if not verified else
               "unknown" if delivery.get("state") not in {
                   "published", "pending", "verified", "transfer_required"} else
               None if delivery.get("enabled") else "read_only")
    attempts = {row["attempt_id"]: _attempt_actions(row, online, result["submit"]) for row in rows}
    # A verified local mirror remains readable while the compute host is offline.
    readable = report_access and verified and delivery.get("local") and delivery.get("samples")
    result["actions"] = dict(attempts=attempts, publish=_action(blocked),
                             transfer=_action(blocked or (None if delivery.get("transfer_id") else "no_source")),
                             open=_action(None if readable else "no_report"))
    result["report_version"] = delivery.get("local") or delivery.get("source")
    result["refreshable"] = online and any(row["state"] != "exited" and not row["uncertain"] for row in rows)
    result["batches"] = [dict(id=result["run_id"], candidates=[row["candidate"] for row in rows],
                              scope="attempt", cancel=_action("individual_only"))]
    return result


class Receipts:
    """Bind a single A02 read port and its authorized candidate groups to this panel."""

    def __init__(self, owner, reader, request, groups):
        if (not isinstance(request, Request) or request.subject != owner or not callable(reader)
                or not re.fullmatch("[a-f0-9]{64}", request.request)):
            raise ValueError("Expected a single authorized task")
        self.request = request
        self.reader = reader
        self.groups = {}
        for batch, candidates in groups.items():
            if (not re.fullmatch("[a-zA-Z0-9_-]{1,80}", batch)
                    or not isinstance(candidates, (list, tuple)) or not 1 <= len(candidates) <= 1024
                    or not all(re.fullmatch("[a-zA-Z0-9_-]{1,255}", name) for name in candidates)
                    or len(set(candidates)) != len(candidates)):
                raise ValueError("Expected confirmed batch membership")
            self.groups[batch] = list(candidates)

    def handle(self, path, raw, owner, token, guard):
        request = self.request
        key = request.request
        if (raw is not None or owner != request.subject or
                path not in ("/api/runs", "/api/runs/key/" + key)):
            return 404, {"error": "not_found"}
        guard()
        observed = self.reader(request)
        guard()
        if not isinstance(observed, Observation) or observed.request != request or observed.status == "denied":
            return 403, {"error": "denied"}
        header = dict(key=key, run_id=key, project_id=None, site=request.site, confirmed_utc=observed.confirmed_at)
        if path == "/api/runs":
            return 200, dict(runs=[header], damaged=0, sites=[], submit=False)
        batches = []
        for batch in observed.batches:
            candidates = [row.candidate for row in batch.attempts] or self.groups.get(batch.batch, [])
            state = "unconfirmed" if any(row.uncertain for row in batch.attempts) else batch.status
            batches.append(dict(id=batch.batch, candidates=candidates, status=state, cancel=_action("read_only"),
                                scope="attempt" if batch.attempts else "batch",
                                attempts=[dict(candidate=row.candidate, attempt_id=row.attempt,
                                               state="unknown" if row.uncertain else row.state)
                                          for row in batch.attempts]))
        return 200, dict(header, receipt=True, assessment=observed.status, batches=batches, attempts=[],
                         actions={}, submit=False, report_version=None, refreshable=False, online=True,
                         delivery=None, cursor=0, events=[], more=False)
