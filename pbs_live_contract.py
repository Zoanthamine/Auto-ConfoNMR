"""The live wizard has its own explicit capabilities and finite transitions.

Only a pinned host can supply a grant. User input selects a preset, never a
queue flag, remote path, executable, job id or previous approval.
"""
import copy
from hashlib import sha256
import re

from pbs_access import Access, ENTRY, Handshake, Operation, Storage
from pbs_resources import Policy, preview
from orca7 import shielding_maxcore
from v62_request import MODES as V62, portable_candidate, review
from v62_protocol import CPU_DEFAULT, valid_cores


LIMIT = 131072
MODES = ("quick", "refine", *V62)
OBSERVABLE = ("accepted", "queued", "running", "finishing", "awaiting", "complete", "failed",
              "missing", "unknown")
RESULTS = dict(preview=("review", "blocked", "frozen", *OBSERVABLE), create=("frozen", "blocked"),
               submit=OBSERVABLE, status=OBSERVABLE)


def digest(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def preview_resources(grant, preset):
    """Mirror the scheduler request using the existing single-node policy."""
    if not _integer(preset, 0, len(grant["options"]) - 1):
        raise ValueError("Select a registered allocation")
    option = grant["options"][preset]
    if (type(option) is not dict or option.keys() != {"cores", "memory_gb", "maxcore"}
            or not all(_integer(v, 1, 10**6) for v in option.values())):
        raise ValueError("Invalid resource preset")
    # The registered walltime is fixed, not a client-selected interval.
    wall = grant["walltime"]
    if type(wall) is not str or not re.fullmatch(r"[0-9]{1,4}:[0-5][0-9]:[0-5][0-9]", wall):
        raise ValueError("Check scheduler.walltime")
    h, m, s = map(int, wall.split(":"))
    policy = Policy("pub_cpu", grant["template"], option["cores"], grant["node_gib"],
                    h * 60 + m + int(s > 0), 1, 1, permitted=True, verified=True)
    return preview(policy, batches=1, walltime=grant["walltime"], **option)


def registration(raw):
    advanced = (type(raw) is dict and type(raw.get("modes")) is list
                and any(mode in V62 for mode in raw["modes"]))
    extra = {"v62_dft_max"} if advanced else set()
    if advanced and "v62_cores" in raw:
        extra.add("v62_cores")
    if (type(raw) is not dict or raw.keys() != extra | {
            "seal", "ttl", "publication", "modes", "options", "node_gib", "walltime", "template"}
            or not digest(raw["seal"]) or not _integer(raw["ttl"], 1, 900)
            or raw["publication"] not in ("exclusive", "reserved")
            or type(raw["modes"]) is not list or not 1 <= len(raw["modes"]) <= len(MODES)
            or any(m not in MODES for m in raw["modes"])
            or len(set(raw["modes"])) != len(raw["modes"])
            or raw["template"] not in ("nodes", "select")
            or not _integer(raw["node_gib"], 5, 65536)
            or type(raw["options"]) is not list or not 1 <= len(raw["options"]) <= 8):
        raise ValueError("Unverified PBS policy")
    for i in range(len(raw["options"])):
        preview_resources(raw, i)
    if advanced:
        # An old mixed-mode grant only approved 8 for V6.2, even if V5 had larger presets.
        allowed = raw.get("v62_cores", [CPU_DEFAULT])
        if (not _integer(raw["v62_dft_max"], 1, 9999) or type(allowed) is not list
                or not 1 <= len(allowed) <= len(raw["options"]) or not all(map(valid_cores, allowed))
                or len(set(allowed)) != len(allowed)
                or not set(allowed) <= {r["cores"] for r in raw["options"]}):
            raise ValueError("V6.2 needs explicitly approved CPU presets and a DFT budget")
    return copy.deepcopy(raw)


def selection(spec, grant, data=None):
    advanced = type(spec) is dict and spec.get("mode") in V62
    extra = {"solvent", "n_dft"} if advanced else set()
    if advanced and "cores" in spec:
        if not valid_cores(spec["cores"]) or spec["cores"] == CPU_DEFAULT:
            raise ValueError("Invalid or redundant CPU override")
        extra.add("cores")
    if (type(spec) is not dict or spec.keys() != extra | {"candidate", "mode", "preset", "atoms", "size", "sha256"}
            or type(spec["candidate"]) is not str
            or not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,23}", spec["candidate"])
            or spec["mode"] not in grant["modes"] or not digest(spec["sha256"])
            or not _integer(spec["atoms"], 2, 256) or not _integer(spec["size"], 1, LIMIT)
            or (data is not None and (type(data) is not bytes or len(data) != spec["size"]
                                       or sha256(data).hexdigest() != spec["sha256"]))):
        raise ValueError("Invalid single-candidate input")
    resource = preview_resources(grant, spec["preset"])
    if advanced:
        if not portable_candidate(spec["candidate"]):
            raise ValueError("Choose a portable candidate name")
        plan = review(spec)
        if (resource["cores"] != plan.get("cores", CPU_DEFAULT)
                or resource["cores"] not in grant.get("v62_cores", [CPU_DEFAULT])
                or plan["n_dft"] > grant["v62_dft_max"]):
            raise ValueError("V6.2 needs a matching approved CPU allocation and DFT limit")
    return resource


class Link:
    """Short-lived capability based only on a fresh authenticated grant."""
    def __init__(self, reg, grant, expires):
        self.reg, self.expires = reg, expires
        self.reserved = grant["publication"] == "reserved"

    def handshake(self):
        if not self.reg or self.reg.require_mfa:
            raise PermissionError("Reconnect with an approved registration")
        return Handshake(self.reg.site, self.reg.owner, self.reg.pins, False, False,
                         self.expires, "pbs", True, (ENTRY,),
                         frozenset(("check", "transfer", "create", "submit", "status")),
                         Storage(True, True, True, not self.reserved, True, True, True,
                                 LIMIT, private_reserved=self.reserved))

    def close(self):
        self.reg = None


def _result(op, raw):
    if (type(raw) is not dict or raw.keys() != {"stage", "proof", "files", "attachments"}
            or raw["stage"] not in RESULTS[op] or not digest(raw["proof"])
            or not all(_integer(raw[key], 0, 100000) for key in ("files", "attachments"))
            or raw["attachments"] > raw["files"]
            or (raw["stage"] == "complete" and not raw["files"])
            or (raw["stage"] not in ("complete", "missing") and raw["files"])):
        raise ValueError("Unexpected station response")
    return raw


class ProjectSession:
    """Host owns pending material, revision and full station proofs."""
    def __init__(self, reg, clock, call):
        self.reg, self.clock, self.call = reg, clock, call
        self.access = Access(reg, "single", clock)
        self.rev = 0
        self._drop("offline")

    def _drop(self, state):
        self.access.disconnect(state)
        self.step, self.until = state, 0
        self.frozen_proof = None
        self.spec = self.data = self.grant = self.reply = None

    def view(self):
        if self.grant and self.clock() >= self.until:
            self._drop("expired")
            self.rev += 1
        v = dict(revision=self.rev, step=self.step)
        if self.grant:
            v.update(modes=self.grant["modes"], options=self.grant["options"],
                     walltime=self.grant["walltime"], node_gib=self.grant["node_gib"])
            if "v62_dft_max" in self.grant:
                v["v62_dft_max"] = self.grant["v62_dft_max"]
                v["v62_cores"] = self.grant.get("v62_cores", [CPU_DEFAULT])
        if self.spec:
            v.update(candidate=self.spec["candidate"], atoms=self.spec["atoms"],
                     mode=self.spec["mode"], size=self.spec["size"], tag=self.spec["sha256"][:12],
                     resources=selection(self.spec, self.grant))
            if self.spec["mode"] in V62:
                v.update(review(self.spec))
            if self.spec["mode"] != "quick":
                v["nmr_maxcore"] = shielding_maxcore(v["resources"]["maxcore"])
        if self.frozen_proof:
            v["receipt"] = self.frozen_proof[:12]
        if self.reply:
            v.update(receipt=self.reply["proof"][:12], files=self.reply["files"],
                     attachments=self.reply["attachments"])
        return copy.deepcopy(v)

    def act(self, action, revision, *, spec=None, data=None, confirmed=False, guard=lambda: None):
        view = self.view()
        if type(revision) is not int or revision != view["revision"]:
            raise ValueError("Stale PBS decision")
        if action == "logout":
            self._drop("offline")
            self.rev += 1
            return self.view()
        if action == "connect" and not self.grant:
            guard()
            self.rev += 1
            start = int(self.clock())
            try:
                grant = registration(self.call("connect"))
                guard()
                self.until = start + grant["ttl"]
                self.access.connect(Link(self.reg, grant, self.until))
                self.grant, self.step = grant, "edit"
            except Exception:
                self._drop("offline")
                raise PermissionError("Check station registration or policy") from None
            return self.view()
        if not self.grant:
            raise PermissionError("Connect first")
        if action == "back" and self.step == "review":
            self.step, self.spec, self.data, self.reply = "edit", None, None, None
            self.rev += 1
            return self.view()
        request = dict(seal=self.grant["seal"])
        if action == "preview" and self.step == "edit" and type(data) is bytes:
            selection(spec, self.grant, data)
            request.update(spec=copy.deepcopy(spec))
            grants = ("check",)
        elif action == "create" and self.step == "review":
            selection(self.spec, self.grant, self.data)
            request.update(spec=self.spec, data=self.data, proof=self.reply["proof"])
            grants = ("transfer", "create")
        elif action == "submit" and self.step == "frozen" and confirmed is True:
            request.update(spec=self.spec, proof=self.reply["proof"])
            grants = ("submit",)
        elif action == "status" and self.step in OBSERVABLE:
            request.update(spec=self.spec)
            grants = ("status",)
        else:
            raise PermissionError("Review and confirm this step first")
        for verb in grants:
            self.access.authorize(Operation(self.reg.site, self.reg.owner, "single", ENTRY,
                                            verb, request["spec"]["sha256"], self.until))
        guard()
        self.rev += 1
        self.spec = request["spec"]
        self.data = self.reply = None
        self.step = "unknown"
        try:
            response = _result(action, self.call(action, **request))
            if action in ("submit", "status") and (not self.frozen_proof or response["proof"] != self.frozen_proof):
                raise PermissionError("Confirmation does not match this receipt")
            guard()
        except Exception:
            if action == "preview":
                self._drop("offline")
                raise PermissionError("Check the approved input and site policy") from None
            # A missing acknowledgement never authorizes another write.
            return self.view()
        if action in ("preview", "create") and response["stage"] not in ("review", "blocked"):
            self.frozen_proof = response["proof"]
        self.reply, self.step = response, response["stage"]
        self.data = data if self.step == "review" else None
        return self.view()
