"""Private PBS target. The existing console owns the only submission path."""
import base64
import json
import os
from pathlib import Path
import re

from pbs_environment import fingerprint
from pbs_live_contract import LIMIT, digest, selection
from pbs_live_status import accepted, observe, response
from pbs_preflight import inventory, preflight
from pbs_project import Reservation, Upload
from pbs_material import bundle
import v62_request
import pbs_receipts
import pbs_scheduler
from pbs_site_policy import available, checked_json, load_policy, private, require
import project_console as pc
from runtime_files import _read_member


FIELDS = {"connect": set(), "preview": {"seal", "spec"}, "status": {"seal", "spec"},
          "create": {"seal", "spec", "proof", "data"}, "submit": {"seal", "spec", "proof"}}


def _write(path, obj):
    # Exclusive, durable and fail closed. Partial records are never reused.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(json.dumps(obj, allow_nan=False, sort_keys=True, indent=2).encode("utf8"))
        out.flush()
        os.fsync(out.fileno())
    pbs_receipts.sync_directory(path.parent)


class Station:
    def __init__(self, source, owner, runtime):
        self.source, self.owner, self.runtime = source, owner, runtime
        self.site, self.policy, self.grant = load_policy(source, owner, runtime)
        self.root = Path(self.site["projects_root"])

    def _current(self):
        site, _, grant = load_policy(self.source, self.owner, self.runtime)
        require(grant["seal"] == self.grant["seal"] and self.site == site)

    def _upload(self, spec, resource, data):
        selection(spec, self.grant, data)
        config = "config/cluster.v62.json" if self.grant.get("v62_dft_max") else "config/cluster.json"
        target = Reservation(self.source / config, "registered", self.owner,
                             resource["cores"], resource["memory_gb"], resource["maxcore"],
                             tuple(resource["argv"]))
        plan = v62_request.review(spec) if spec["mode"] in v62_request.MODES else None
        return Upload(target, bundle(spec, data), v62=plan, private_reserved=self.grant["publication"] == "reserved")

    @staticmethod
    def _plan(p, spec, resource):
        plan = pc.preview_submission(p, 1)
        require(plan["groups"] == [[spec["candidate"]]] and plan["sequence"] == 0
                and plan["scheduler"] == resource["argv"] and not plan["subset"])
        records = pbs_receipts.load(p)
        records.clear()
        require(not any((records.requests, records.jobs, records.history, records.tsv)))
        return plan

    def _create(self, spec, slot, resource, review, data):
        require(type(data) is str and len(data) <= 4 * ((LIMIT + 2) // 3))
        upload = self._upload(spec, resource, base64.b64decode(data, validate=True))
        p = upload.project
        self._current()
        require(not os.path.lexists(p))
        slot.mkdir(mode=0o700)
        pbs_receipts.sync_directory(slot.parent)
        _write(slot / "claim.json", dict(spec=spec, project=p.name, review=review))
        receipt = upload.freeze(upload.request, authorize=self._current)
        private(p)
        require(receipt["kind"] == spec["mode"] and receipt["candidates"] == 1)
        plan = self._plan(p, spec, resource)
        require(plan["owner"]["user"] == self.owner)
        pbs_scheduler.guard(p)
        checks = preflight(p, slot, self.site, spec)
        self._current()
        require(upload.verify() == receipt and self._plan(p, spec, resource) == plan)
        record = dict(version=1, review=review, receipt=receipt, plan=plan, **checks)
        _write(p / "preflight.json", record)
        proof = fingerprint(record)
        _write(slot / "ready.json", dict(proof=proof))
        return response("frozen", proof)

    def _reopen(self, action, spec, slot, resource, review, request):
        private(slot)
        claim = checked_json(slot, "claim.json")
        require(claim["spec"] == spec and claim["review"] == review
                and re.fullmatch("p-[0-9a-f]{24}", claim["project"]))
        p = self.root / claim["project"]
        if not os.path.lexists(slot / "ready.json"):
            return response("blocked", review)
        private(p)
        record = checked_json(p, "preflight.json")
        proof = fingerprint(record)
        require(record["review"] == review and checked_json(slot, "ready.json") == dict(proof=proof))
        plan = record["plan"]
        require(plan["owner"] == pbs_receipts.binding(p) and plan["owner"]["user"] == self.owner
                and plan["scheduler"] == resource["argv"] and plan["groups"] == [[spec["candidate"]]])
        if os.path.lexists(slot / "confirmed.json"):
            require(action in ("status", "preview"))
            require(checked_json(slot, "confirmed.json") == dict(proof=proof))
            return observe(p, spec, plan, proof)
        if action == "status":
            return response("unknown", proof)
        require(action in ("preview", "submit"))
        data = _read_member(p, "inputs/" + spec["candidate"] + ".sdf")
        upload = self._upload(spec, resource, data)
        require(upload.project == p and upload.verify() == record["receipt"]
                and inventory(p)[1] == record["files"] and self._plan(p, spec, resource) == plan)
        if action == "preview":
            return response("frozen", proof)
        require(request["proof"] == proof)
        pbs_scheduler.guard(p)
        self._current()
        # No retry, even after a lost SSH channel or process death. A second
        # desktop cannot pass this exclusive creation or the console's gate.
        _write(slot / "confirmed.json", dict(proof=proof))
        pc.submit(p, 1, confirmation=plan, _pbs_target=upload)
        accepted(p, plan)
        return response("accepted", proof)

    def handle(self, action, request):
        require(action in FIELDS and type(request) is dict and request.keys() == FIELDS[action])
        if action == "connect":
            available(self.source, self.site, self.grant["modes"], pinned_python="v62_dft_max" in self.grant)
            return self.grant
        spec = request["spec"]
        resource = selection(spec, self.grant)
        require(request["seal"] == self.grant["seal"] and spec["sha256"] in self.policy["input_sha256"])
        if action in ("create", "submit"):
            require(digest(request["proof"]))
            available(self.source, self.site, [spec["mode"]], pinned_python="v62_dft_max" in self.grant)
        review = fingerprint([self.grant["seal"], spec, resource])
        # The duplicate boundary intentionally ignores candidate alias and preset.
        slot = self.root / (".pbs-wizard-" + fingerprint([spec["sha256"], spec["mode"]]))
        if os.path.lexists(slot):
            return self._reopen(action, spec, slot, resource, review, request)
        if action == "preview":
            return response("review", review)
        if action == "status":
            return response("unknown", review)
        require(action == "create" and request["proof"] == review)
        return self._create(spec, slot, resource, review, request["data"])
