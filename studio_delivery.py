"""Bind the Studio report viewer and managed publisher to one verified snapshot."""
import report_origin
from managed_contract import ChannelError, require


class Delivery:
    def __init__(self, engine, record):
        self.scope = dict(project=record["project_id"], freeze_id=record["freeze_id"])
        require(engine.scope == self.scope, "conflict")
        ports = engine.reports()
        self.versions = ports.versions
        self.remote = ports.transfer
        self.publish_request = engine.publish
        self.candidates = {row["id"] for row in record["plan"]["source"]["candidates"]}

    def _verified(self, manifest):
        try:
            report_origin.require_origin(manifest["inputs"], "managed", freeze_id=self.scope["freeze_id"])
            require(self.candidates == set(manifest["inputs"]["candidates"])
                    and report_origin.fingerprint(manifest["inputs"]) == manifest["input_sha256"], "conflict")
        except (KeyError, TypeError, ValueError) as exc:
            raise ChannelError("conflict") from exc
        return manifest

    def status(self, enabled):
        local = self.versions.latest()
        if local is not None:
            self._verified(local)
        source = local
        if self.remote:
            try:
                source = self._verified(self.remote.manifest())
            except ChannelError as exc:
                if exc.code != "invalid_report":
                    raise
                # The channel also uses invalid_report for an absent pointer.
                # Only the Linux publisher may decide a first publication is safe.
                source = None
        return dict(enabled=enabled, remote=bool(self.remote), transfer_id=None,
                    source=source and source["version"], local=local and local["version"],
                    source_digest=source and report_origin.fingerprint(source),
                    local_digest=local and report_origin.fingerprint(local),
                    samples=[s["sample"] for s in local["samples"]] if local else [],
                    state="pending" if not source else "published" if not self.remote
                    else "verified" if source == local else "transfer_required")

    def publish(self, key, view, data):
        body = dict(key=key, run_id=view["run_id"], instance=view["instance"], after=0,
                    expected_version=data["expected_version"], prediction=data["prediction"])
        return self.publish_request(**body)

    def transfer(self, version, guard, *, digest):
        require(self.remote is not None, "conflict")
        guard()
        source = self._verified(self.remote.manifest())
        require(source["version"] == version and report_origin.fingerprint(source) == digest, "stale_release")
        guard()
        return self.remote.transfer(version, guard=guard, expected=source)

    def report(self, data, *, digest):
        try:
            return self.versions.open(data["sample"], version=data["expected_version"],
                                      freeze_id=self.scope["freeze_id"], digest=digest)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise ChannelError("conflict") from exc
