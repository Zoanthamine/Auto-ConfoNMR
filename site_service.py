"""Site capabilities and confirmed projects. No transport selection or job authority."""
import base64
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import secrets
from threading import Lock
from time import monotonic
from typing import Callable, Protocol

from resource_budget import plan_budget


TTL = 300
_SELECTION = {"site", "request"}
_INPUT = _SELECTION | {"zip_base64"}
_DECISIONS = {"confirm", "accept_changes", "accept_concurrency", "accept_experiment"}
_FIELDS = {"/api/sites/probe": {"site", "task"}, "/api/sites/save": _SELECTION,
           "/api/sites/clear": set(), "/api/projects/plan": _INPUT,
           "/api/projects/create": _INPUT | _DECISIONS | {"review_id", "plan_id"}}
_UNKNOWN = 404, {"error": "not_found"}


class Discovery(Protocol):
    backend: str

    def discover(self, task: str) -> dict: ...


class Repair(Protocol):
    """Optional, restricted host operation. Browser data is never a repair payload."""
    def preview(self) -> dict: ...
    def apply(self, expected: dict, *, confirmed: bool) -> None: ...


class Snapshot(Protocol):
    identity: str

    def preview(self, **options) -> dict: ...
    def freeze(self, project: str, *, before_publish, **options) -> dict: ...


class ProjectTarget(Protocol):
    def snapshot(self, files: dict) -> AbstractContextManager[Snapshot]: ...


def _decode(raw, path, storage):
    data = storage.decode(raw)
    expected = _FIELDS[path]
    if isinstance(data, dict) and "ensemble" in data and "zip_base64" in expected:
        storage.check_id(data["ensemble"])
        expected = expected | {"ensemble"}
    if not isinstance(data, dict) or data.keys() != expected:
        raise ValueError("Invalid fields")
    if "confirm" in data and not all(type(data[k]) is bool for k in _DECISIONS):
        raise ValueError("Expected separate decisions")
    return data


def _diff(before, after, field=""):
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            yield from _diff(before.get(key), after.get(key), f"{field}.{key}" if field else key)
    elif before != after or type(before) is not type(after):
        yield dict(field=field, before=before, after=after)


def _conflict(error, differences=None, **extra):
    return 409, dict(error=error, differences=differences or [
        dict(field=error, before=None, after=None)], **extra)


def _request_changes(review, request):
    # Even a rejected request can explain which integers are no longer the same.
    # Do not reflect arbitrary client fields in errors.
    if not isinstance(request, dict):
        return []
    budget = review["plan"]["budget"]
    previous = dict(cores=budget["v5"]["cores"], memory_bytes=budget["memory_bytes"],
                    orca_maxcore_mb=budget["v5"]["orca_maxcore_mb"], concurrent=budget["concurrent"])
    current = {key: request[key] for key in previous if type(request.get(key)) is int}
    current.setdefault("concurrent", 1)
    return list(_diff(previous, current, "request"))


@dataclass(frozen=True)
class RegisteredSite:
    """Discovery alone grants neither a profile change nor a project writer."""
    limits: dict
    request: dict
    ensembles: dict
    discovery: Discovery
    projects: ProjectTarget | None = None
    repair: Repair | None = None
    read_source: Callable | None = None

    def __post_init__(self):
        plan_budget(self.limits, self.request)
        if self.ensembles and not callable(self.read_source):
            raise ValueError("No authorized source reader")

    @property
    def backend(self):
        return self.discovery.backend

    def describe(self, key):
        return dict(id=key, backend=self.backend, limits=deepcopy(self.limits),
                    request=deepcopy(self.request), ensembles=sorted(self.ensembles),
                    can_create=self.projects is not None, can_repair=self.repair is not None)

    def allows_source(self, source):
        # Reopening a snapshot never grants permission to start a withdrawn source.
        return self.projects is not None and (source["kind"] == "new_sampling" or (
            source["kind"] == "verified_ensemble" and
            any(entry["sha256"] == source["sha256"] for entry in self.ensembles.values())))

    def read_ensemble(self, alias):
        entry = self.ensembles.get(alias)
        if entry is None:
            raise ValueError("Unregistered ensemble")
        try:
            return self.read_source(entry["path"], entry["sha256"])
        except OSError as exc:
            raise ValueError("Cannot read registered ensemble") from exc

    def probe(self, task):
        if task not in ("model", "quick", "refine") and not (task == "refine-xyz" and self.ensembles):
            raise ValueError("Expected a lightweight task")
        facts = self.discovery.discover(task)
        items, sources = facts["items"], facts["sources"]
        if (facts["task"] != task or not isinstance(items, dict) or not isinstance(sources, dict)
                or sources.keys() != items.keys() or facts["status"] not in ("ready", "blocked", "unverified")
                or not re.fullmatch("[a-f0-9]{64}", facts["fingerprint"])):
            raise ValueError("Incomplete site observation")
        reasons = {k: v for k, v in items.items() if v != "ok"}
        status = "blocked" if reasons or facts["status"] == "blocked" else "unverified"
        if (task == "model" and {"rdkit", "python", "registry", "version_file", "loopback", "work_root"}
                <= items.keys() and not reasons and facts["status"] == "ready"):
            status = "ready"
        policy = [task, self.backend, self.limits, self.request, self.ensembles, self.projects is not None,
                  self.repair is not None, facts["fingerprint"]]
        digest = sha256(json.dumps(policy, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return dict(task=task, backend=self.backend, status=status, items=items, sources=sources,
                    reasons=reasons, fingerprint=digest, scope="discovery",
                    can_execute=False, can_install=False)

    def recheck(self, previous):
        current = self.probe(previous["task"])
        return dict(current=current, invalidated=previous != current,
                    reason="identity_policy_or_tools_changed" if previous != current else None)

    def preview_repair(self, task):
        if self.repair is None:
            raise PermissionError("Read-only site")
        return dict(before=self.probe(task), change=self.repair.preview())

    def apply_repair(self, review, *, confirmed=False):
        if confirmed is not True or self.repair is None:
            raise PermissionError("Explicit profile confirmation required")
        current = self.preview_repair(review["before"]["task"])
        if review != current:
            raise ValueError("Stale repair review")
        self.repair.apply(current["change"], confirmed=True)
        return self.recheck(current["before"])


class Expired(Exception):
    pass


class Projects:
    """One host-supplied private directory. Never discover projects by scanning a work root."""
    def __init__(self, storage, sites, *, clock=monotonic):
        self.storage = storage
        self.root = storage.root  # Existing private history lookup, shared with the job index.
        self.sites = dict(sites)
        for key in self.sites:
            storage.check_id(key)
        self.clock = clock
        self.lock = Lock()
        self.reviews = {}

    def handle(self, path, raw, owner, token, guard):
        # Serialize this host's preferences and one-shot confirmations, never the
        # listener's session table. Revocation remains available during a probe.
        with self.lock:
            guard()
            try:
                self.storage.check()
                prefix = self.storage.fingerprint(owner) + "-"
                preference = prefix + "preference.json"
                if raw is None:
                    return self._read(path, prefix, preference)
                if getattr(self, "history_only", False):
                    return _conflict("history_only")
                body = _decode(raw, path, self.storage)
                if path == "/api/sites/clear":
                    guard()
                    self.storage.clear(preference)
                    return 200, {"ok": True}
                site = self.sites.get(body["site"])
                if site is None:
                    return _UNKNOWN
                if path == "/api/sites/probe":
                    result = site.probe(body["task"])
                    guard()
                    return 200, result
                if path == "/api/sites/save":
                    plan_budget(site.limits, body["request"])
                    guard()
                    self.storage.write(preference, body)
                    return 200, {"ok": True}
                return self._project(site, body, prefix, token, guard)
            except PermissionError:
                raise
            except Expired:
                return _conflict("expired")
            except (ValueError, TypeError, KeyError, OSError, RuntimeError, OverflowError, RecursionError):
                return 400, {"error": "invalid_input"}

    def _read(self, path, prefix, preference):
        if path == "/api/sites":
            saved = None
            invalid = False
            if self.storage.exists(preference):
                try:
                    saved = _decode(self.storage.read(preference), "/api/sites/save", self.storage)
                    plan_budget(self.sites[saved["site"]].limits, saved["request"])
                except (KeyError, ValueError, TypeError, RecursionError):
                    invalid = True
                    saved = None
            return 200, dict(sites=[s.describe(k) for k, s in self.sites.items()],
                             preference=saved, preference_invalid=invalid)
        # The HTTP guard accepts only a 32-hex project ID here. This is the
        # confirmation record, not an assertion about current tools or job state.
        return self.receipt(prefix, path.rsplit("/", 1)[1])

    def receipt(self, prefix, project):
        if not re.fullmatch("[a-f0-9]{64}-", prefix) or not re.fullmatch("[a-f0-9]{32}", project):
            return _UNKNOWN
        name = prefix + project + ".json"
        if not self.storage.exists(name):
            return _UNKNOWN
        saved = json.loads(self.storage.read(name))
        record = saved["record"]
        if record["project_id"] != project or saved["digest"] != self.storage.fingerprint([prefix, record]):
            return _conflict("record_changed")
        return 200, record

    @staticmethod
    def _confirm(review, body, plan, target, input_review, peaks):
        """Compare the target's fresh preview before consuming the one-shot confirmation."""
        differences = list(_diff(review["plan"], plan))
        if review["input_review"] != input_review:
            differences.append(dict(field="input_review", before=None, after=None))
        if review["target"] != target:
            differences.append(dict(field="site_identity", before=None, after=None))
        if differences:
            return _conflict("changed", differences)
        required = {"accept_experiment": peaks > 0,
                    "accept_changes": any(c["kind"] == "science" for c in plan["changes"]),
                    "accept_concurrency": plan["budget"]["concurrent"] > 1}
        missing = [dict(field=k, before=False, after=True) for k in required if required[k] and not body[k]]
        if missing:
            return _conflict("confirmation_required", missing)

    def _project(self, site, body, prefix, token, guard):
        if site.projects is None:
            return _conflict("read_only_site")
        creating = "review_id" in body
        alias = body.get("ensemble")
        if creating:
            review = self.reviews.get(body["review_id"])
            if review is None or review["session"] != token:
                return _UNKNOWN
            if review["used"]:
                return _conflict("already_used", project_id=review["project"])
            if self.clock() >= review["deadline"]:
                return _conflict("expired")
            if body["site"] != review["site"]:
                return _conflict("changed", list(_diff(review["site"], body["site"], "site")))
            if site is not review["registration"]:
                return _conflict("registration_changed")
            if alias != review["ensemble"]:
                return _conflict("changed", list(_diff(review["ensemble"], alias, "ensemble")))
            if not body["confirm"] or body["plan_id"] != review["plan"]["plan_id"]:
                return _conflict("confirmation_required")

        try:
            options = dict(limits=deepcopy(site.limits), request=body["request"])
            plan_budget(**options)
            if alias is not None:
                if alias not in site.ensembles:
                    return _conflict("ensemble_unavailable") if creating else _UNKNOWN
                try:
                    options["ensemble"] = site.read_ensemble(alias)
                except ValueError:
                    return _conflict("ensemble_changed") if creating else (400, {"error": "invalid_ensemble"})
            archive = base64.b64decode(body["zip_base64"], validate=True)
            files, input_review = self.storage.inputs(archive, strict_transfer=alias is not None)
            peaks = sum(input_review["nuclei"].values())
            # Hash the normalized input that will be frozen, not the ZIP container.
            expected = {name: sha256(text.encode("utf8")).hexdigest() for name, text in files.items()}
            guard()
            with site.projects.snapshot(files) as snapshot:
                plan = snapshot.preview(**options)
                guard()
                origin = plan["source"]
                if (origin["kind"] != ("verified_ensemble" if alias else "new_sampling")
                        or alias and origin["sha256"] != options["ensemble"]["sha256"]):
                    raise ValueError("Different ensemble in preview")
                hashes = plan["input_sha256"]
                if ([c["id"] for c in origin["candidates"]] != [c["id"] for c in input_review["candidates"]]
                        or not isinstance(hashes, dict) or not expected.items() <= hashes.items()
                        or any((name in expected) != (name in hashes)
                               for name in ("experiment.csv", "assignments.csv"))):
                    raise ValueError("Different inputs in preview")
                if not creating:
                    key = secrets.token_hex(16)
                    if len(self.reviews) >= 64:
                        del self.reviews[next(iter(self.reviews))]
                    self.reviews[key] = dict(session=token, site=body["site"], ensemble=alias, plan=deepcopy(plan),
                                             input_review=deepcopy(input_review),
                                             registration=site, target=snapshot.identity,
                                             deadline=self.clock() + TTL, used=False)
                    return 200, dict(review_id=key, site=body["site"], plan=plan, peaks=peaks,
                                     input_review=input_review, ttl=TTL)

                def current():
                    guard()
                    if self.clock() >= review["deadline"]:
                        raise Expired

                def before_publish():
                    if self.sites.get(body["site"]) is not site or site.limits != options["limits"]:
                        raise ValueError("Changed registration")
                    if alias and site.read_ensemble(alias) != options["ensemble"]:
                        raise ValueError("Changed ensemble before creation")
                    current()

                current()
                conflict = self._confirm(review, body, plan, snapshot.identity, input_review, peaks)
                if conflict:
                    return conflict

                project = secrets.token_hex(16)
                review.update(used=True, project=project)
                consent = dict(plan_id=body["plan_id"], accept_changes=body["accept_changes"],
                               accept_concurrency=body["accept_concurrency"])
                current()
                receipt = snapshot.freeze(project, before_publish=before_publish, **consent, **options)
        except PermissionError:
            raise
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, OverflowError, RecursionError) as exc:
            if not creating:
                raise
            if getattr(exc, "code", None) == "creation_unknown":
                return _conflict("creation_unknown", project_id=review["project"])
            return _conflict("recheck_required", _request_changes(review, body["request"]))

        record = dict(site=body["site"], project_id=project, plan=plan, peaks=peaks,
                      input_review=input_review, freeze_id=receipt["freeze_id"])
        try:
            self.storage.write(prefix + project + ".json",
                               dict(record=record, digest=self.storage.fingerprint([prefix, record])))
        except (OSError, ValueError):
            return _conflict("creation_unknown", project_id=project)
        return 201, record
