"""Trusted, host-side PBS batch operations. No default port, shell or web route.

The port authenticates the subject, supplies the site's durable admissions and
verified candidate evidence, and is the only actor able to send queue commands.
The existing project gate and request journal are also used by 01_submit.sh.
"""
from copy import deepcopy
import os
from pathlib import Path
import re

import pbs_receipts as ledger
import pbs_scheduler as scheduler
from pbs_monitor import Ticket, observe
from pbs_qstat import read_job_record, valid_job_id
from project_config_reader import require_pbs_project
from runtime_files import _checked
from workflow_lock import output_lock


def _single_use(project, request, index):
    marker = project / "运行日志" / ledger.claim_name(request, index)
    with marker.open("xb") as stream:
        stream.write(b"claimed\n")
        stream.flush()
        os.fsync(stream.fileno())
    ledger.sync_directory(marker.parent)


class JobWizard:
    """Bound by the trusted host to a verified project and a fixed allocation."""

    def __init__(self, project, port, *, candidates, batch_size, queue, resources, science, verify):
        self.project = Path(project).resolve(strict=True)
        self.port = port
        self.site, self.account = port.authorize("status")
        self.batch_size = batch_size
        self.candidates = tuple(candidates)
        self.resources = deepcopy(resources)
        self.queue = queue
        self.science = ledger.digest(science)
        self.owner = ledger.binding(self.project)
        self.config = ledger.file_digest(self.project / "job.json")
        self._verify = verify
        self.freeze = self._freeze()
        cfg = read_job_record(self.project / "job.json")
        if (type(batch_size) is not int or batch_size < 1 or not self.owner["site"]
                or not self.candidates or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,63}", queue, re.ASCII)
                or resources.get("queue", queue) != queue or resources.get("nodes", 1) != 1
                or len(set(self.candidates)) != len(self.candidates)
                or not all(re.fullmatch(r"[A-Za-z0-9_-]+", cid) for cid in self.candidates)
                or tuple(item["id"] for item in cfg["candidates"]) != self.candidates):
            raise ValueError("Invalid frozen PBS project or batch size")
        self.settings = ledger.digest(cfg)
        self._records()

    def _freeze(self):
        receipt = self._verify()
        if ((receipt["site"], receipt["owner"], receipt["project"], receipt["config_sha256"])
                != (self.site, self.account, self.project.name, self.config)):
            raise ValueError("Frozen PBS project belongs to another scope")
        return ledger.digest(receipt)

    def _authorize(self, action):
        if self.port.authorize(action) != (self.site, self.account):
            raise PermissionError("Reconnect to the original PBS account")

    def _records(self):
        require_pbs_project(self.project)
        for name in ("workflow", "workflow/config", "运行日志", "运行日志/提交互斥"):
            path = self.project / name
            if os.path.lexists(path):
                _checked(path, directory=True)
        if (ledger.binding(self.project) != self.owner
                or ledger.file_digest(self.project / "job.json") != self.config):
            raise ValueError("The frozen project changed")
        records = ledger.load(self.project)
        records.check()
        for request in records.requests:
            if ((request.get("site"), request.get("account")) != (self.site, self.account)
                    or request["config_sha256"] != self.config or request["science"] != self.science
                    or request.get("frozen") != self.freeze
                    or request["scheduler"] != ["-q", self.queue]):
                raise ValueError("Unregistered request, scope or account")
        if any(ledger.JOURNAL not in row["sources"] for row in records.jobs.values()):
            raise ValueError("Legacy PBS receipts require independent reconciliation")
        return records

    def _gate(self, action):
        self._authorize(action)
        self._records()
        if self._freeze() != self.freeze:
            raise ValueError("Frozen PBS input or workflow changed")
        return output_lock(self.project / "运行日志/提交互斥", reclaim=False)

    def _plan(self, retry):
        self._authorize("status")
        records = self._records()
        records.clear()
        latest = {}
        for request in records.requests:
            for i, batch in enumerate(request["batches"]):
                if ledger.state(batch) == "accepted":
                    ticket = Ticket.from_batch(request, i)
                    event = batch["events"][-1]
                    proof = self.port.receipt(ticket)
                    ticket.verify(proof, self.port.now(), event["job_id"])
                    if ledger.digest(proof) != event["note"]:
                        raise ValueError("Changed PBS admission")
                    results = observe(self.port, ticket, event["job_id"], event["note"])["results"] if retry else {}
                    for cid in ticket.candidates:
                        latest[cid] = results.get(cid, "accepted")
        pending, skipped = [], {}
        for cid in self.candidates:
            if self.port.reusable(self.config, cid):
                skipped[cid] = "verified"
            elif (retry and latest.get(cid) == "retryable") or (not retry and cid not in latest):
                pending.append(cid)
            else:
                skipped[cid] = latest.get(cid, "not-failed")
        size = self.batch_size
        groups = [pending[i:i+size] for i in range(0, len(pending), size)]
        limits = deepcopy(self.resources)
        if "batches" in limits:
            if len(groups) > limits["batches"]:
                raise ValueError("Batch count exceeds reviewed PBS budget")
            for key in ("core_hours", "cost"):
                if limits.get(key) is not None:
                    limits[key] = limits[key] * len(groups) / limits["batches"]
            limits["batches"] = len(groups)
            if "concurrent" in limits:
                limits["concurrent"] = min(limits["concurrent"], len(groups))
        public = dict(site=self.site, account=self.account, groups=groups, skipped=skipped,
                      qsub=len(groups), resources=limits, retry=retry,
                      sequence=len(records.requests), scheduler=["-q", self.queue])
        private = dict(public, owner=self.owner, settings=self.settings, science=self.science,
                       subset=len(groups) > 1 or len(pending) < len(self.candidates),
                       frozen=self.freeze)
        request = ledger.plan_id(private)
        return dict(public, request=request), dict(private, request=request), records

    def preview(self):
        return self._plan(False)[0]

    def retry_preview(self):
        """A new request only for explicitly retryable failures with terminal evidence."""
        return self._plan(True)[0]

    def submit(self, confirmation):
        with self._gate("submit"):
            approved, request, records = self._plan(isinstance(confirmation, dict)
                                                   and confirmation.get("retry") is True)
            if not approved["groups"] or ledger.digest(confirmation) != ledger.digest(approved):
                raise ValueError("Recheck the batch preview")
            request.update(config_sha256=self.config, batches=[dict(events=[]) for _ in request["groups"]])
            for i in range(len(request["batches"])):
                self._authorize("submit")
                scheduler.require_gate(self.project)
                if self._freeze() != self.freeze:
                    raise ValueError("Frozen PBS input or workflow changed")
                before = self._records()
                before.clear()
                if before != records:
                    raise ValueError("Request changed during submission")
                if not i:
                    records.requests.append(request)
                batch = request["batches"][i]
                batch.update(tsv_count=len(records.tsv), tsv_prefix=ledger.digest(records.tsv),
                             issued=self.port.now())
                ledger.event(batch, "unknown", "Awaiting site receipt")
                ledger.persist(self.project, records.requests)
                _single_use(self.project, request, i)
                pending = self._records()
                if pending.requests != records.requests:
                    raise ValueError("PBS intent changed")
                ticket = Ticket.from_batch(request, i)
                try:
                    reply = self.port.submit(ticket, deepcopy(request["resources"]))
                    if (reply.returncode > 0 and not reply.stdout.strip()
                            and re.fullmatch(r"(?:[\w.-]+: )?qsub rejected batch", reply.stderr.strip())
                            and self.port.receipt(ticket) is None):
                        ledger.event(batch, "rejected", "Explicit site rejection")
                    elif not reply.returncode and not reply.stderr.strip() and valid_job_id(reply.stdout.strip()):
                        proof = self.port.receipt(ticket)
                        job = ticket.verify(proof, self.port.now(), reply.stdout.strip())
                        if job.lower() in before.jobs:
                            break
                        ledger.event(batch, "accepted", ledger.digest(proof), job=job)
                    else:
                        break
                except (OSError, ValueError):
                    break  # Ambiguous response: the pre-committed intent is authoritative.
                scheduler.require_gate(self.project)
                if self._records() != pending:
                    raise ValueError("Submission journal changed")
                ledger.persist(self.project, records.requests)
                if ledger.state(batch) != "accepted":
                    break
                records = self._records()
                request = records.requests[-1]
        return self.status()

    def reconcile(self):
        """An explicit recovery action. No submission even on a positive finding."""
        with self._gate("submit"):
            for request, index in self._records().pending():
                ticket = Ticket.from_batch(request, index)
                proof = self.port.receipt(ticket)
                if proof is None:
                    continue
                job = ticket.verify(proof, self.port.now())
                reference = ledger.digest(proof)
                if observe(self.port, ticket, job, reference)["queue_state"] == "unknown":
                    continue
                witness = dict(request=ticket.request, batch=ticket.number, owner=request["owner"],
                               candidates=list(ticket.candidates), finding="accepted", job_id=job,
                               reference=reference, administrator=self.site)
                scheduler.reconcile(self.project, ticket.request, ticket.number, "accepted", reference,
                                    job=job, authority=lambda *_: witness)
        return self.status()

    def status(self):
        """Never reconcile implicitly. A lost response stays unknown until verified."""
        try:
            self._authorize("status")
            offline = False
        except ConnectionError:
            offline = True
        rows = []
        for request in self._records().requests:
            for i, batch in enumerate(request["batches"]):
                state = ledger.state(batch)
                row = dict(request=request["request"], number=i + 1, candidates=request["groups"][i],
                           state=state, job_id=None, queue_state="unknown", exit_status=None, cancel=None,
                           last_confirmed=None, reason=None, log_summary=None, used={}, results={}, artifacts={})
                if state == "accepted":
                    ticket = Ticket.from_batch(request, i)
                    event = batch["events"][-1]
                    row["job_id"] = event["job_id"]
                    row.update(self.port.poller.read(self.port, ticket, event["job_id"], event["note"],
                                                     offline=offline))
                    if batch.get("cancel"):
                        row["cancel"] = {"cancelled": "confirmed", "finished": "finished"}.get(
                            row["queue_state"], "pending")
                rows.append(row)
        # A fresh confirmation may consume an earlier unsent or refused group.
        # Preserve the original journal, and keep superseded rows out of live totals.
        history, current, covered = [], [], set()
        for row in reversed(rows):
            superseded = row["state"] in ("unsent", "rejected") and covered.issuperset(row["candidates"])
            (history if superseded else current).append(row)
            covered.update(row["candidates"])
        rows = list(reversed(current))
        counts = {state: sum(r["state"] == state for r in rows)
                  for state in ("accepted", "unknown", "unsent", "rejected")}
        return dict(site=self.site, account=self.account, project=self.project.name, config_sha256=self.config,
                    batches=rows, history=list(reversed(history)), counts=counts, offline=offline,
                    report=self.port.report(offline),
                    delivery=self.port.delivery())

    def _impact(self, request_id, number):
        self._authorize("cancel")
        records = self._records()
        records.clear()
        request, batch = scheduler._lookup(records, request_id, number)
        if ledger.state(batch) != "accepted" or "cancel" in batch:
            raise ValueError("Not eligible for cancellation")
        ticket = Ticket.from_batch(request, number - 1)
        event = batch["events"][-1]
        job = event["job_id"]
        fresh = observe(self.port, ticket, job, event["note"])
        if fresh["queue_state"] not in ("queued", "running"):
            raise ValueError("Job no longer cancellable")
        impact = dict(site=self.site, account=self.account, request=request_id, number=number, job_id=job,
                      candidates=list(ticket.candidates), completed=sorted(fresh["artifacts"]),
                      resources=request["resources"], used=fresh["used"], queue_state=fresh["queue_state"])
        return impact, records, batch, ticket

    def cancel_preview(self, request, number):
        return self._impact(request, number)[0]

    def cancel(self, confirmation):
        if not isinstance(confirmation, dict):
            raise ValueError("Confirm the entire PBS job")
        with self._gate("cancel"):
            impact, records, batch, ticket = self._impact(confirmation.get("request"), confirmation.get("number"))
            if ledger.digest(confirmation) != ledger.digest(impact):
                raise ValueError("Recheck the entire PBS job")
            self._authorize("cancel")
            scheduler.require_gate(self.project)
            batch["cancel"] = dict(state="pending", time=self.port.now(), operator=self.account)
            ledger.persist(self.project, records.requests)
            try:
                self.port.cancel(ticket, impact["job_id"])
            except OSError:
                pass  # A lost cancel receipt is not permission for a second send.
        return self.status()
