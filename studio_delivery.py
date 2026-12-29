"""Bind the Studio report viewer and managed publisher to one verified snapshot."""
import os
from pathlib import Path

import report_store
from studio_reports import RegisteredReport
from wsl_control import _job
from wsl_jobs import WslProject
from wsl_protocol import ChannelError, require


class Delivery:
    def __init__(self, engine, record):
        self.scope = dict(project=record["project_id"], freeze_id=record["freeze_id"])
        require(engine.scope == self.scope, "conflict")
        if engine.site.channel is None:
            self.site = engine.site.load()
            self.root = Path(self.site["work_root"]) / self.scope["project"]
            self.remote = None
        else:
            self.remote = WslProject(engine.site.channel, self.scope["project"], self.scope["freeze_id"])
            self.root = self.remote.root

    def latest(self):
        if not os.path.lexists(self.root / "results/latest.json"):
            return None
        manifest = report_store.latest(self.root)
        require(manifest["inputs"]["authority"] == "managed"
                and manifest["inputs"]["freeze_id"] == self.scope["freeze_id"], "conflict")
        return manifest

    def status(self, enabled):
        local = self.latest()
        source = local
        if self.remote:
            try:
                source = self.remote.manifest()
            except ChannelError as exc:
                if exc.code != "invalid_report":
                    raise
                # The channel also uses invalid_report for an absent pointer.
                # Only the Linux publisher may decide a first publication is safe.
                source = None
        return dict(enabled=enabled, remote=bool(self.remote), transfer_id=None,
                    source=source and source["version"], local=local and local["version"],
                    samples=[s["sample"] for s in local["samples"]] if local else [],
                    state="pending" if not source else "published" if not self.remote
                    else "verified" if source == local else "transfer_required")

    def publish(self, key, view, data):
        body = dict(key=key, run_id=view["run_id"], instance=view["instance"], after=0,
                    expected_version=data["expected_version"], prediction=data["prediction"])
        if self.remote:
            return self.remote._call("publish", **body)
        return _job("publish", dict(self.scope, **body), self.site, self.root)

    def report(self, data):
        try:
            return RegisteredReport(self.root, data["sample"], version=data["expected_version"],
                                    freeze_id=self.scope["freeze_id"])
        except (KeyError, ValueError, OSError) as exc:
            raise ChannelError("conflict") from exc
