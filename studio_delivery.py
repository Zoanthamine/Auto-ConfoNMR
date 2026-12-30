"""Bind the Studio report viewer and managed publisher to one verified snapshot."""
import report_origin
from managed_contract import ChannelError, require


def sample_contexts(manifest):
    """Project known labels from a verified local release, never the private evidence."""
    inputs = manifest["inputs"]
    contexts = []
    for row, evidence in zip(manifest["samples"], inputs["samples"], strict=True):
        require(row["sample"] == evidence["sample"], "conflict")
        prediction = inputs.get("prediction")
        if type(prediction) is not bool or evidence.get("prediction") is not prediction:
            prediction = None
        shift = row.get("shift_status")
        paired = row.get("paired")
        # Both automatic sorting and an explicit assignment table are paired.
        # Neither a module match nor a peak count establishes a shift pairing.
        if (shift not in ("paired_experiment", "auto_sorted_unassigned", "assignment_required",
                          "theory_only", "disabled")
                or shift != evidence.get("shift_status")
                or paired is not (shift in ("paired_experiment", "auto_sorted_unassigned"))
                or paired is not evidence.get("paired")):
            shift = paired = None
        modules = {}
        statuses = row.get("module_status")
        sources = evidence.get("module_evidence")
        if isinstance(statuses, dict) and isinstance(sources, dict):
            for kind in ("j", "noe", "ecd"):
                value = statuses.get(kind)
                source = sources.get(kind)
                if (value in ("paired_experiment", "unpaired_for_sample", "theory_only", "disabled")
                        and isinstance(source, dict) and source.get("status") == value):
                    modules[kind] = value
        if prediction is None or (prediction and (
                shift not in ("theory_only", "disabled") or
                any(v not in ("theory_only", "disabled") for v in modules.values()))):
            prediction = shift = paired = None
            modules.clear()
        contexts.append(dict(sample=row["sample"], version=manifest["version"], prediction=prediction,
                             shift_status=shift, paired=paired, module_status=modules))
    return contexts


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
                    sample_contexts=sample_contexts(local) if local else [],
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
