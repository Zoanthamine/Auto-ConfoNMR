"""Trusted S03 composition for the B33–35 client. Never invokes external commands."""
from contextlib import contextmanager
import json
from pathlib import Path

from nmrflow import calculation_config
from pbs_dispatch import JobWizard
from pbs_monitor import Poller
from pbs_qstat import job_record_exists, read_job_record
from pbs_receipts import digest, file_digest
from .queue import SITE, USER, open_queue


class JobPort:
    """The scheduler and the separate durable site witness live beyond a window."""

    def __init__(self, scheduler, site=SITE, user=USER, authorize=None):
        self.q = scheduler
        self.site, self.user = site, user
        self.guard = authorize
        self.grants = {"status", "submit", "cancel"}
        self.online = True
        self.poller = Poller()
        self.reused = set()
        self.published = self.delivered = "unknown"
        with self.q._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS witness (token TEXT PRIMARY KEY, row_data TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS evidence (job TEXT PRIMARY KEY, row_data TEXT)")

    def now(self):
        with self.q._transaction() as db:
            return db.execute("SELECT tick FROM clock").fetchone()[0]

    def authorize(self, action, request="project"):
        if not self.online:
            raise ConnectionError("Disconnected")
        if action not in self.grants:
            raise PermissionError("Renew or request the operation")
        if self.guard:
            result = self.guard(action, request)
            if result.get("action") != action or result.get("request") != request:
                raise PermissionError("Changed operation")
        return self.site, self.user

    def _check(self, ticket, action):
        if self.authorize(action, ticket.request) != (ticket.site, ticket.account):
            raise PermissionError("Wrong subject")

    def submit(self, ticket, resources):
        self._check(ticket, "submit")
        reply = self.q.qsub(ticket.candidates, site=self.site, user=self.user,
                            name=ticket.token, queue=ticket.queue)
        # Independent site event, durable before the desktop sees a reply.
        rows = [row for row in self.q.accepted() if row["name"] == ticket.token]
        if len(rows) == 1:
            with self.q._transaction() as db:
                db.execute("INSERT INTO witness VALUES(?,?)", (ticket.token, json.dumps(rows[0])))
        return reply

    def receipt(self, ticket):
        self._check(ticket, "status")
        with self.q._transaction() as db:
            found = db.execute("SELECT row_data FROM witness WHERE token=?", (ticket.token,)).fetchone()
        if not found:
            return None
        record = json.loads(found[0])
        current = [row for row in self.q.accepted() if row["job_id"] == record["job_id"]]
        if (current != [record] or record["site"] != ticket.site or record["user"] != ticket.account
                or record["queue"] != ticket.queue or record["name"] != ticket.token
                or record["candidates"] != list(ticket.candidates)):
            raise ValueError("Changed job registration")
        return dict(ticket=ticket.token, job_id=record["job_id"], accepted_at=record["tick"])

    def query(self, ticket, job):
        self._check(ticket, "status")
        return self.q.qstat(job, user=self.user, site=self.site)

    def cancel(self, ticket, job):
        self._check(ticket, "cancel")
        ticket.verify(self.receipt(ticket), self.now(), job)
        return self.q.qdel(job, user=self.user, site=self.site)

    def finish(self, *, failed=(), completed=()):
        """Supply separate synthetic exit and artifact records, never inferred by status()."""
        for row in self.q.accepted():
            if (row["site"], row["user"]) != (self.site, self.user):
                continue
            job = row["job_id"]
            reply = self.q.qstat(job, user=self.user, site=self.site)
            if "job_state = F\n" not in reply.stdout:
                continue
            code = int(reply.stdout.split("exit_status = ")[-1])
            proof = digest(dict(ticket=row["name"], job_id=job, accepted_at=row["tick"]))
            results = {}
            for cid in row["candidates"]:
                if cid in failed:
                    results[cid] = dict(receipt=proof, candidate=cid, state="failed", retryable=True)
                elif code == 0 or cid in completed:
                    results[cid] = dict(receipt=proof, candidate=cid, state="success",
                                        sha256=digest(["synthetic", proof, cid]))
            evidence = dict(receipt=proof, exit_status=code, results=results)
            with self.q._transaction() as db:
                db.execute("INSERT OR IGNORE INTO evidence VALUES(?,?)", (job, json.dumps(evidence)))

    def history(self, ticket, job):
        self._check(ticket, "status")
        with self.q._transaction() as db:
            row = db.execute("SELECT row_data FROM evidence WHERE job=?", (job,)).fetchone()
        return json.loads(row[0]) if row else {}

    def result(self, ticket, job, cid):
        return self.history(ticket, job).get("results", {}).get(cid)

    def reusable(self, config, cid):
        return (config, cid) in self.reused

    def report(self, offline):
        return "unknown" if offline else self.published

    def delivery(self):
        return self.delivered


def window(project, port, *, candidates=None, queue="pub_cpu", resources=None, batch_size=2, verify=None):
    project = Path(project).resolve()
    cfg = read_job_record(project / "job.json")
    if verify is None:
        # Only the minimal unit-test fixture has no frozen project.
        def verify():
            if job_record_exists(project / "pbs-freeze.json"):
                raise ValueError("Supply the trusted freeze verifier")
            return dict(site=port.site, owner=port.user, project=project.name,
                        config_sha256=file_digest(project / "job.json"))
    if candidates is None:
        candidates = [item["id"] for item in cfg["candidates"]]
    if resources is None:
        resources = {"cores": cfg.get("cores", 4), "memory_gb": cfg.get("memory_gb", 12),
                     "walltime": "01:00:00", "nodes": 1}
    return JobWizard(project, port, candidates=candidates, queue=queue, resources=resources,
                     batch_size=batch_size, science=calculation_config(cfg), verify=verify)


@contextmanager
def open_jobs(project, *, site=SITE, user=USER, authorize=None, **kwargs):
    with open_queue() as scheduler:
        yield window(project, JobPort(scheduler, site, user, authorize), **kwargs), scheduler
