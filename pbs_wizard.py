"""Desktop-only PBS workflow. Ports are bound only by a disposable test host."""
from copy import deepcopy
from threading import Lock

from pbs_environment import fingerprint
from task_requirements import quick_conformers


class Wizard:
    def __init__(self, site, upload, jobs_for, report_for, *, scope="derived", batch_size=2, prepare=None):
        target = upload.target
        if (site.site, site.owner, site.project) != (target.site, target.owner, upload.project.name):
            raise PermissionError("Different project or owner")
        if scope not in ("derived", "none") or type(batch_size) is not int or batch_size < 1:
            raise ValueError("Review the transfer scope and batch size")
        self._site, self._upload = site, upload
        self._jobs_for, self._report_for = jobs_for, report_for
        self._prepare = prepare
        self._scope, self._size = scope, batch_size
        self._jobs = self._report = self._plan = self._impact = None
        self._lock = Lock()
        self._revision = 0
        self._state = dict(step="connect", site=site.site, owner=site.owner, scope=scope,
                           batches=[], groups=[], counts={}, delivery="pending",
                           report="pending", online=False)

    def view(self):
        return deepcopy(dict(self._state, revision=self._revision))

    def _connection(self):
        result = self._site.connect()
        if result["state"] != "connected":
            raise PermissionError("Verify the registered site")
        state = self._state
        state.update(online=True, source=result["source"], pins=result["fingerprints"],
                     last_confirmed=result["last_confirmed"])
        if self._report and self._report.status()["report"] == "ready":
            state.update(self._report.status())
            state.update(step={"local": "local", "on-site": "restricted"}.get(state["delivery"], "resume"))
        elif self._jobs:
            self._observe(self._jobs.status())
        else:
            state.pop("preparation", None)
            state.update(step="preview")

    def _preview(self):
        inputs = self._upload.preview()
        ids = inputs["candidates"]
        groups = [ids[i:i+self._size] for i in range(0, len(ids), self._size)]
        mode = "quick" if quick_conformers(self._upload.manifest["modules"]) else "refine"
        budget = inputs["budget"]
        plan = self._site.preview(mode=mode, batches=len(groups), cores=budget["cores"],
                                  memory_gb=budget["memory_gb"], maxcore=budget["orca_maxcore_mb"])
        if plan["argv"] != inputs["argv"]:
            raise PermissionError("Check the reviewed allocation and software")
        if plan["missing"]:
            if not self._prepare:
                raise PermissionError("Review missing software with the site")
            repair = self._prepare(mode)
            if (repair["environment"] != plan["environment"] or repair["blocked"]
                    or repair["reuse"] != plan["order"] or repair["permission"] != "private-only"
                    or [item["name"] for item in repair["changes"]] != plan["missing"]
                    or any(item["direction"] != "site-local" for item in repair["changes"])):
                raise PermissionError("Review private installation requirements")
            self._state.update(step="prepare", mode=mode, reuse=plan["order"], preparation=repair)
            return
        self._state.pop("preparation", None)
        self._resources = {k: plan[k] for k in ("cores", "memory_gb", "maxcore", "queue", "nodes",
                           "walltime", "batches", "core_hours", "concurrent", "cost", "environment")}
        self._state.update(step="freeze", groups=groups, inputs=inputs, resources=self._resources,
                           mode=mode, environment=plan["environment"], reuse=plan["order"])

    def _freeze(self):
        request = self._state["inputs"]["request"]
        def authorize():
            self._site.authorize("create", request)
            self._site.authorize("transfer", request)

        receipt = self._upload.freeze(request, authorize=authorize)
        self._jobs = self._jobs_for(self._upload, self._site, self._resources, self._size)
        self._report = self._report_for(receipt, self._state["inputs"]["candidates"], self._scope)
        self._state.update(frozen=receipt["workflow_sha256"])
        self._observe(self._jobs.status())

    def _observe(self, status):
        self._plan = self._impact = None
        rows = status["batches"]
        self._state.update(step="refresh", counts=status["counts"], batches=rows, groups=[],
                           impact=None, last_confirmed=self._site.access.view()["last_confirmed"])
        if status["counts"]["unknown"]:
            self._state.update(step="reconcile")
        elif not rows or status["counts"]["unsent"] or status["counts"]["rejected"]:
            self._plan = self._jobs.preview()
            if self._plan["groups"]:
                self._state.update(step="submit", groups=self._plan["groups"],
                                   resources=self._plan["resources"], skipped=self._plan["skipped"])
        else:
            successful = {c for row in rows for c, v in row["results"].items() if v == "success"}
            if successful == set(self._state["inputs"]["candidates"]) and all(
                    row["queue_state"] in ("finished", "cancelled") for row in rows):
                self._state.update(step="publish")
            elif any("retryable" in row["results"].values() for row in rows):
                self._plan = self._jobs.retry_preview()
                if self._plan["groups"]:
                    self._state.update(step="retry", groups=self._plan["groups"], skipped=self._plan["skipped"])

    def _receive(self):
        self._site.authorize("transfer", self._upload.request)
        try:
            self._state.update(self._report.retrieve())
        except ConnectionError:
            self._state.update(self._report.status(), step="resume")
            return
        self._state.update(step="local" if self._state["delivery"] == "local" else "restricted")

    def _publish(self):
        self._site.authorize("publish", self._upload.request)
        self._upload.verify()
        self._state.update(self._report.publish(self._jobs.status()))
        if self._scope == "none":
            self._state.update(step="restricted")
        else:
            self._state.update(step="resume")
            self._receive()

    def act(self, action, revision, *, index=None):
        """Consume one rendered decision. Stale buttons cannot confirm a new plan."""
        with self._lock:
            if type(revision) is not int or revision != self._revision:
                raise ValueError("Refresh this window")
            state = self._state
            step = state["step"]
            if action == "cancel-preview" and step == "refresh":
                if type(index) is not int or not 0 <= index < len(state["batches"]):
                    raise ValueError("Select a registered batch")
                row = state["batches"][index]
                self._impact = self._jobs.cancel_preview(row["request"], row["number"])
                state.update(step="cancel", impact=self._impact)
            elif action == "back" and step == "cancel":
                self._observe(self._jobs.status())
            elif action == "logout" and state["online"]:
                self._site.logout()
                state.update(online=False, step="offline", impact=None)
            elif action != step or step in ("local", "restricted"):
                raise PermissionError("Unavailable action")
            elif action in ("connect", "offline"):
                self._connection()
            elif action == "preview":
                self._preview()
            elif action == "prepare":
                self._prepare(state["mode"], confirmation=fingerprint(state["preparation"]))
                self._preview()
            elif action == "freeze":
                self._freeze()
            elif action in ("submit", "retry"):
                self._observe(self._jobs.submit(self._plan))
            elif action == "reconcile":
                self._observe(self._jobs.reconcile())
            elif action == "cancel":
                self._observe(self._jobs.cancel(self._impact))
            elif action == "refresh":
                self._observe(self._jobs.status())
            elif action == "publish":
                self._publish()
            elif action == "resume":
                self._receive()
            else:
                raise PermissionError("Unregistered PBS operation")
            self._revision += 1
            return self.view()

    def offline(self):
        if self._state["delivery"] != "local":
            raise PermissionError("No registered local copy")
        return self._report.preview()

    def support(self):
        """Aggregate diagnostics. No host, path, input, session, job ID or report."""
        keys = ("step", "mode", "counts", "report", "delivery", "scope", "received", "reused")
        return deepcopy({k: self._state[k] for k in keys if k in self._state})
