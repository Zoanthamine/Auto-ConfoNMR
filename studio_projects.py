"""Opt-in Studio project setup. No scheduler, job actions or execution permits."""
import base64
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from threading import Lock
from time import monotonic
from typing import Callable

import local_project
import personal_site
import portable_archive
from resource_budget import plan_budget
from runtime_files import _checked, _read_member
import site_doctor
from site_probes import fingerprint
import verified_ensemble


TTL = 300
_SELECTION = {"site", "request"}
_INPUT = _SELECTION | {"zip_base64"}
_DECISIONS = {"confirm", "accept_changes", "accept_concurrency", "accept_experiment"}
_FIELDS = {"/api/sites/probe": {"site", "task"}, "/api/sites/save": _SELECTION,
           "/api/sites/clear": set(), "/api/projects/plan": _INPUT,
           "/api/projects/create": _INPUT | _DECISIONS | {"review_id", "plan_id"}}
_UNKNOWN = 404, {"error": "not_found"}


def _invalid(value):
    raise ValueError("Unexpected value")


def _decode(raw, path):
    data = json.loads(raw.decode("utf8"), object_pairs_hook=personal_site._unique_fields,
                      parse_constant=_invalid, parse_float=_invalid)
    expected = _FIELDS[path]
    if isinstance(data, dict) and "ensemble" in data and "zip_base64" in expected:
        personal_site._check_id(data["ensemble"])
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


def _write(path, data):
    personal_site._replace(path, json.dumps(data, allow_nan=False).encode("utf8"))


@dataclass(frozen=True)
class Site:
    """The trusted host supplies a fresh profile loader OR an explicit P10 Channel."""
    load: Callable | None
    limits: dict
    request: dict
    channel: object = None
    ensembles: dict = field(default_factory=dict)

    def __post_init__(self):
        if (self.channel is None) != callable(self.load):
            raise ValueError("Choose one local profile or WSL channel")
        plan_budget(self.limits, self.request)
        if not isinstance(self.ensembles, dict):
            raise ValueError("Expected registered ensemble aliases")
        for alias, entry in self.ensembles.items():
            personal_site._check_id(alias)
            if (not isinstance(entry, dict) or entry.keys() != {"path", "sha256"}
                    or not isinstance(entry["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", entry["sha256"])):
                raise ValueError("Expected an ensemble path and independent SHA-256")
            personal_site._check_path("ensemble", entry["path"])

    def describe(self, key):
        return dict(id=key, backend="local" if self.load else "wsl",
                    limits=self.limits, request=self.request, ensembles=sorted(self.ensembles))

    def allows_source(self, source):
        # Reopening a snapshot never grants permission to start a withdrawn source.
        return source["kind"] == "new_sampling" or (
            source["kind"] == "verified_ensemble" and
            any(entry["sha256"] == source["sha256"] for entry in self.ensembles.values()))

    def read_ensemble(self, alias):
        entry = self.ensembles.get(alias)
        if entry is None:
            raise ValueError("Unregistered ensemble")
        try:
            return verified_ensemble.load(entry["path"], entry["sha256"])
        except OSError as exc:
            raise ValueError("Cannot read registered ensemble") from exc

    def probe(self, task):
        if task not in ("model", "quick", "refine") and not (task == "refine-xyz" and self.ensembles):
            raise ValueError("Expected a lightweight task")
        if self.channel is not None:
            self.channel.probe()
            return dict(status="unverified", items={"channel": "ok"})
        result = site_doctor.diagnose(self.load(), task, with_sdf=task == "refine-xyz",
                                      project_report=task != "model")
        return dict(status=result["status"], items={k: v["status"] for k, v in result["items"].items()})


@contextmanager
def _snapshot(site, files):
    if site.channel is None:
        yield files, deepcopy(site.load())
        return
    # P10 takes a directory. Materialize only P01's validated, fixed data names.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / "inputs").mkdir()
        for name, text in files.items():
            with (root / name).open("xb") as stream:
                stream.write(text.encode("utf8"))
        yield root / portable_archive.MANIFEST, None


class Expired(Exception):
    pass


class Projects:
    """One host-supplied private directory. Never discover projects by scanning a work root."""
    def __init__(self, state, sites, *, clock=monotonic):
        self.root = Path(state).absolute()
        _checked(self.root, directory=True)
        if os.name == "posix":
            info = self.root.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Use an owner-only state directory")
        self.sites = dict(sites)
        for key in self.sites:
            personal_site._check_id(key)
        self.clock = clock
        self.lock = Lock()
        self.reviews = {}

    def handle(self, path, raw, owner, token, guard):
        # Serialize this host's preferences and one-shot confirmations, never the
        # listener's session table. Revocation remains available during a probe.
        with self.lock:
            guard()
            try:
                _checked(self.root, directory=True)
                prefix = fingerprint(owner) + "-"
                preference = self.root / (prefix + "preference.json")
                if raw is None:
                    return self._read(path, prefix, preference)
                body = _decode(raw, path)
                if path == "/api/sites/clear":
                    guard()
                    preference.unlink(missing_ok=True)
                    return 200, {"ok": True}
                site = self.sites.get(body["site"])
                if site is None:
                    return _UNKNOWN
                if path == "/api/sites/probe":
                    return 200, site.probe(body["task"])
                if path == "/api/sites/save":
                    plan_budget(site.limits, body["request"])
                    guard()
                    _write(preference, body)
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
            if os.path.lexists(preference):
                try:
                    saved = _decode(_read_member(self.root, preference.name), "/api/sites/save")
                    plan_budget(self.sites[saved["site"]].limits, saved["request"])
                except (KeyError, ValueError, TypeError, RecursionError):
                    invalid = True
                    saved = None
            return 200, dict(sites=[s.describe(k) for k, s in self.sites.items()],
                             preference=saved, preference_invalid=invalid)
        # The HTTP guard accepts only a 32-hex project ID here. This is the
        # confirmation record, not an assertion about current tools or job state.
        project = path.rsplit("/", 1)[1]
        name = prefix + project + ".json"
        if not os.path.lexists(self.root / name):
            return _UNKNOWN
        saved = json.loads(_read_member(self.root, name))
        record = saved["record"]
        if (record["project_id"] != project or saved["digest"] != fingerprint([prefix, record])):
            return _conflict("record_changed")
        return 200, record

    def _project(self, site, body, prefix, token, guard):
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
            files = portable_archive.read_zip(archive, strict_transfer=alias is not None)
            guard()
            with _snapshot(site, files) as (source, profile):
                if site.channel is None:
                    plan = local_project.preview(source, site=profile, **options)
                else:
                    plan = site.channel.preview(source, **options)["plan"]
                guard()
                origin = plan["source"]
                if (origin["kind"] != ("verified_ensemble" if alias else "new_sampling")
                        or alias and origin["sha256"] != options["ensemble"]["sha256"]):
                    raise ValueError("Different ensemble in preview")
                peaks = len((json.loads(files[portable_archive.MANIFEST])["experiment"] or {}).get("rows", []))
                if not creating:
                    key = secrets.token_hex(16)
                    if len(self.reviews) >= 64:
                        del self.reviews[next(iter(self.reviews))]
                    self.reviews[key] = dict(session=token, site=body["site"], ensemble=alias, plan=plan,
                                             deadline=self.clock() + TTL, used=False)
                    return 200, dict(review_id=key, site=body["site"], plan=plan, peaks=peaks, ttl=TTL)

                def current():
                    guard()
                    if self.clock() >= review["deadline"]:
                        raise Expired

                def before_publish():
                    # For WSL this is the last local check, just before handing
                    # the immutable snapshot to the trusted Linux receiver.
                    if alias and site.read_ensemble(alias) != options["ensemble"]:
                        raise ValueError("Changed ensemble before creation")
                    current()

                current()
                differences = list(_diff(review["plan"], plan))
                if differences:
                    return _conflict("changed", differences)
                required = {"accept_experiment": peaks > 0,
                            "accept_changes": any(c["kind"] == "science" for c in plan["changes"]),
                            "accept_concurrency": plan["budget"]["concurrent"] > 1}
                missing = [dict(field=k, before=False, after=True) for k in required if required[k] and not body[k]]
                if missing:
                    return _conflict("confirmation_required", missing)

                project = secrets.token_hex(16)
                review.update(used=True, project=project)
                consent = dict(plan_id=body["plan_id"], accept_changes=body["accept_changes"],
                               accept_concurrency=body["accept_concurrency"])
                current()
                if site.channel is None:
                    receipt = local_project.create(Path(profile["work_root"]) / project, source,
                                                   site=profile, before_publish=before_publish, **consent, **options)
                else:
                    before_publish()
                    receipt = site.channel.create(source, project=project, **consent, **options)["receipt"]
        except PermissionError:
            raise
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, OverflowError, RecursionError) as exc:
            if not creating:
                raise
            if getattr(exc, "code", None) == "creation_unknown":
                return _conflict("creation_unknown", project_id=review["project"])
            return _conflict("recheck_required", _request_changes(review, body["request"]))

        record = dict(site=body["site"], project_id=project, plan=plan, peaks=peaks,
                      freeze_id=receipt["freeze_id"])
        try:
            _write(self.root / (prefix + project + ".json"),
                   dict(record=record, digest=fingerprint([prefix, record])))
        except OSError:
            return _conflict("creation_unknown", project_id=project)
        return 201, record
