"""Host-only managed runs. P11 and local callers share one Linux implementation."""
import json
from pathlib import Path
import re
import sqlite3

import wsl_control as control
from wsl_protocol import ChannelError, STUDIO, fields, require


_STORAGE = {"output_bytes", "scratch_bytes"}
_PROGRESS = {"started", "finished", "stage", "verified", "retryable", "reason", "coverage"}
_COVERAGE = ("ensemble_total", "dft_selected", "coverage_within_computed_ensemble")
_STAGES = ("energy_window", "selection", "optimization", "dft_dedup", "sp_gate",
           "positive_frequency", "property_selection")
# Only progress_status labels, never a fallback directory, command or log.
_STAGE = re.compile(r"(?:c[0-9]{1,12} / )?(?:频率|ORCA单点|CREST GFN-FF搜索|CREST GFN2搜索|"
                    r"CREST 池 GFN2 精修|OpenConf 池 GFN2 精修|GFN2聚类|J耦合|CH2 DU4耦合|"
                    r"J分支屏蔽|NMR[0-9]{1,6}|DFT优化[0-9]{0,6}|ECD[0-9]{1,6}|阶段切换)")


class Engine:
    """Constructed only by the trusted host from its registered frozen project."""
    def __init__(self, site, project_id, freeze_id, *, output_bytes, scratch_bytes):
        self.site = site
        self.scope = dict(project=project_id, freeze_id=freeze_id)
        self.storage = dict(output_bytes=output_bytes, scratch_bytes=scratch_bytes)
        require(all(control.number(n) for n in self.storage.values()))

    def call(self, action, *, key, run_id, instance, after, **options):
        require(isinstance(action, str))
        operation = "studio_" + action
        require(operation in STUDIO and not options.keys() & (_STORAGE | self.scope.keys() | {"root_id"}))
        body = dict(self.scope, key=key, run_id=run_id, instance=instance, after=after, **options)
        if action in ("admit", "retry"):
            body.update(self.storage)
        # Validate the exact same schema before touching the site or connecting.
        check_request(operation, dict(body, root_id="0"*64))
        try:
            if self.site.channel is not None:
                return self.site.channel._control(operation, body)
            site = self.site.load()
            project = Path(site["work_root"]) / self.scope["project"]
            result = control._job(operation, body, site, project)
            check_view(body, result)
            return result
        except ChannelError:
            raise
        except (ValueError, KeyError, TypeError, RuntimeError, OSError, sqlite3.Error) as exc:
            code = "site_unavailable" if action == "query" else "operation_unknown"
            raise ChannelError(code) from exc


def check_request(operation, body):
    """A Studio dispatch request is distinct from a P11 admission without launch."""
    require(operation in STUDIO and isinstance(body, dict))
    base = dict(body)
    action = operation.removeprefix("studio_")
    if action in ("admit", "retry"):
        require(all(control.number(base.pop(k, None)) for k in _STORAGE))
    if action == "retry":
        key = base.pop("retry_key", None)
        require(isinstance(key, str) and key.isprintable() and key.strip() and len(key) <= 256)
        # A retry and a cancellation both bind one current attempt and version.
        action = "cancel"
    control.check_request(action, base)


def add_progress(db, run, attempts):
    """Populate counts from accepted events in the very same ledger read transaction."""
    import managed_views
    row = db.execute("SELECT snapshot FROM projects JOIN runs USING(project) WHERE run_id=?", (run,)).fetchone()
    frozen = json.loads(row["snapshot"])
    require(sorted(frozen["candidates"]) == [a["candidate"] for a in attempts], "conflict")
    snapshot = managed_views._snapshot(db, frozen)
    progress = {item["attempt_id"]: item for item in snapshot["candidates"]}
    for item in attempts:
        data = progress[item["attempt_id"]]
        stage = data["stage"]
        item.update(started=data["started"], finished=data["finished"],
                    stage=stage if control.matches(_STAGE, stage) else None)


def _coverage(evidence):
    counts = {key: evidence[key] for key in _COVERAGE}
    counts["stages"] = {k: dict(entering=row["entering"], retained=row["retained"])
                        for k, row in evidence["accounting"].get("stages", {}).items()}
    return counts


def _assessment(ledger, site, result):
    """Exit is not a scientific result. A verdict must describe this exact snapshot."""
    import managed_recovery as recovery
    attempts = result["attempts"]
    verdict = None
    if any(a["outcome"] in ("verifying", "failed") for a in attempts):
        try:
            fresh = recovery.assess(ledger, result["run_id"], site=site)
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
    result["assessment"] = _aggregate(attempts)


def _aggregate(attempts):
    from managed_recovery import _aggregate as aggregate
    def state(row):
        if row["verified"]:
            return "succeeded"
        if row["reason"] == "nonzero_exit":
            return "failed"
        if row["reason"] == "cancelled":
            return "cancelled"
        return "invalid" if row["reason"] else row["state"]
    return aggregate({state(a) for a in attempts})


def _check_coverage(coverage):
    fields(coverage, (*_COVERAGE, "stages"))
    count, dft, fraction = (coverage[key] for key in _COVERAGE)
    require(control.number(count) and control.number(dft, 0) and dft <= count
            and type(fraction) in (int, float) and 0 < fraction <= 1 + 1e-8)
    stages = coverage["stages"]
    fields(stages, _STAGES if dft else ())
    if not dft:
        require(fraction == 1.0)
        return
    for name in _STAGES:
        row = stages[name]
        fields(row, ("entering", "retained"))
        require(control.number(row["entering"]) and row["entering"] == count
                and control.number(row["retained"]) and row["retained"] <= count)
        count = row["retained"]
        if name == "selection":
            require(count == dft)


def check_view(body, data):
    """Check P11 identity, cursor and transitions, then the Studio-only projections."""
    require(isinstance(data, dict) and isinstance(data.get("attempts"), list))
    require(all(isinstance(row, dict) and _PROGRESS <= row.keys() for row in data["attempts"]))
    plain = {k: v for k, v in data.items() if k != "assessment"}
    plain["attempts"] = [{k: v for k, v in a.items() if k not in _PROGRESS} for a in data["attempts"]]
    if "retry_key" in body:
        # A retry must advance to a different attempt, not acknowledge cancellation.
        control._check_view({k: v for k, v in body.items() if k != "attempt_id"}, plain)
        require(any(a["candidate"] == body["candidate"] and a["attempt_id"] != body["attempt_id"]
                    and a["version"] > body["version"] for a in plain["attempts"]))
    else:
        control._check_view(body, plain)
    for a in data["attempts"]:
        if a["state"] not in ("consumed", "exited"):
            require(a["started"] == a["finished"] == 0 and a["stage"] is None)
        if not a["uncertain"] and a["state"] != "exited":
            require((a["connection"] == "pending") == (a["heartbeat"] is None))
        require(control.number(a["started"], 0) and control.number(a["finished"], 0)
                and a["finished"] <= a["started"]
                and (a["stage"] is None or control.matches(_STAGE, a["stage"]))
                and type(a["verified"]) is bool and type(a["retryable"]) is bool)
        reason, outcome = a["reason"], a["outcome"]
        if a["uncertain"]:
            require(reason == "unknown")
        elif outcome == "cancelled":
            require(reason == "cancelled")
        elif outcome in ("failed", "verifying"):
            expected = "nonzero_exit" if outcome == "failed" else None
            require(reason in (expected, "invalid_evidence", "verification_unavailable"))
        else:
            require(reason is None)
        require(a["verified"] == (outcome == "verifying" and reason is None))
        require(a["retryable"] == (reason == "nonzero_exit" and data["assessment"] != "blocked"))
        if a["verified"]:
            _check_coverage(a["coverage"])
        else:
            require(a["coverage"] is None)
    require(data["assessment"] == _aggregate(data["attempts"]))


def operate(ledger, operation, body, site, project):
    """Linux only. A commit lost before launch remains queued for investigation."""
    import managed_host
    import managed_jobs as jobs
    import managed_recovery as recovery

    # A work root may be shared by several site aliases. Verify the immutable
    # binding without probing tools, including when only cancellation is enabled.
    import local_project
    try:
        receipt = local_project._read_record(project, local_project.LOCAL_RECEIPT, "freeze_id")
    except (OSError, ValueError) as exc:
        raise ChannelError("conflict") from exc
    require(receipt.get("freeze_id") == body["freeze_id"] and receipt.get("site") == site["id"]
            and receipt.get("root") == str(project) and receipt.get("backend") == "local", "conflict")
    new = ()
    if operation == "studio_admit":
        _, new = ledger.admit(project, site=site, freeze_id=body["freeze_id"], key=body["key"],
                              candidates=body["candidates"], whole_project=True, with_attempts=True)
    run = control._bound(ledger, project, body, whole_project=True)
    jobs.reconcile(ledger, run)
    if operation in ("studio_cancel", "studio_retry"):
        subject = {k: body[k] for k in ("candidate", "attempt_id", "version")}
        if operation == "studio_cancel":
            jobs.cancel(ledger, run_id=run, require_fresh=True, **subject)
        else:
            _, new = recovery.retry(ledger, site=site, key=body["retry_key"], freeze_id=body["freeze_id"],
                                    run_id=run, with_attempts=True, **subject)
    if new:
        try:
            managed_host.launch(ledger, run, site=site, attempt_ids=new,
                                output_bytes=body["output_bytes"], scratch_bytes=body["scratch_bytes"])
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            raise ChannelError("operation_unknown") from exc
    result = control._snapshot(ledger, run, body["after"], studio=True)
    _assessment(ledger, site, result)
    return result
