"""Desktop-only, portable preferences. No site activation, probes, or job authority."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import tempfile
import time

from local_windows_native import checked, private_directory
from orca7 import SHIELD
import personal_site
from resource_budget import GIB, plan_budget
from studio_export import STUDIO_EXPORT_FORMAT, build_options, read_manifest
from studio_requests import _form_settings, _PORTABLE_ANALYSIS

FORMAT = "confonmr_settings"
VERSION = Path(__file__).with_name("VERSION").read_text(encoding="utf-8-sig").strip()
MAX_BYTES = 1 << 20
GROUPS = ("interface", "project", "resources", "source")
PROJECT = {
    "solvent", "budget_profile", "cap", "gfn2_energy_window_kcal", "sampling_engine",
    "sampling_solvation", "openconf_enabled", "opt_engine", "opt_solvation", "modules",
    "module_analysis", "nmr_profile", "clustering_profile", "task_preset", "nmr_methods",
    "calibration", "hbond_profile", "hbond_reserve_slots", "sp_freq_window_kcal",
}
MODULES = {
    "base", "conformer_weight", "coupling", "ecd", "spectra", "noe",
    "ecd_engine", "ecd_methods", "ecd_states", "ecd_solvent",
}
SITE_FIELDS = {"cores_per_candidate": "cores", "memory_gb": "memory_bytes",
               "max_parallel_candidates": "concurrent", "orca_maxcore_mb": "orca_maxcore_mb"}
RESOURCE_KEYS = set(SITE_FIELDS.values())


class _Rejected(ValueError):
    pass


def _check(ok, code="invalid"):
    if not ok:
        raise _Rejected(code)


def _parse(text):
    _check(type(text) is str and len(text.encode("utf-8")) <= MAX_BYTES)
    data = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=personal_site._unique_fields,
                      parse_constant=personal_site._invalid)
    _check(type(data) is dict)
    return data


def _project(data, *, strict):
    """Only round-trip the supported form fields, never the input manifest."""
    _check(type(data) is dict and data.keys() & PROJECT)
    clean = {k: data[k] for k in PROJECT & data.keys()}
    _check(type(clean.get("task_preset", "custom")) is str)
    _methods(clean)
    for key, allowed in (("modules", MODULES), ("module_analysis", _PORTABLE_ANALYSIS)):
        values = clean.get(key, {})
        _check(type(values) is dict)
        clean[key] = {k: values[k] for k in values.keys() & allowed}
    options = build_options(clean)
    form = _form_settings(options)
    out = {k: options[k] for k in options.keys() & PROJECT}
    out.update(nmr_methods=form["effective_methods"], task_preset=out.get("task_preset", "custom"),
               modules={k: form["effective_modules"][k] for k in MODULES},
               module_analysis=form["restored_analysis"])
    for group in (out, out["modules"], out["module_analysis"]):
        _check(all(abs(v) < 2**53 for v in group.values() if type(v) in (int, float)))
    if strict:
        # The Studio validators enforce numeric types. JSON clients may spell
        # whole-valued floats as integers, so compare values, not encoded bytes.
        _check(out == data)
    return out


def _methods(data):
    ids = data.get("nmr_methods", [])
    _check(type(ids) is list and all(type(m) is str and m in SHIELD for m in ids), "method")


def _resources(request, *, partial=False):
    _check(type(request) is dict and request.keys() <= RESOURCE_KEYS)
    _check(partial or request.keys() == RESOURCE_KEYS)
    _check(all(type(v) is int and 0 < v < 2**53 for v in request.values()))
    if "memory_bytes" in request:
        _check(request["memory_bytes"] % GIB == 0)
    return dict(request)


def _site_preferences(data):
    """Validate the old schema without resolving paths from another machine."""
    def path(value):
        _check(type(value) is str and not re.search(r"[\x00-\x1f]", value)
               and (PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()))
        # validate_site expects a native absolute path. Never use the actual path.
        return Path(__file__).anchor

    _check(type(data.get("software")) is dict)
    site = dict(data, software={k: path(v) for k, v in data["software"].items()})
    for key in {"python"} | (personal_site._ROOTS & data.keys()):
        site[key] = path(data[key])
    personal_site.validate_site(site)
    request = {SITE_FIELDS[k]: value for k, value in site.get("preferences", {}).items()}
    if "memory_bytes" in request:
        request["memory_bytes"] *= GIB
    return _resources(request, partial=True)


def review_budget(request, limits=None):
    """Offer a separate suggestion using only an explicitly measured target."""
    if request is None:
        return None
    request = _resources(request)
    if limits is None:
        return dict(state="pending", suggestion=None)
    try:
        plan_budget(limits, request)
        return dict(state="fits", suggestion=None)
    except ValueError:
        pass
    # Establish available ceilings through the same validator used by the site.
    try:
        floor = plan_budget(limits, dict(cores=1, memory_bytes=GIB, orca_maxcore_mb=1))
    except ValueError:
        return dict(state="over", suggestion=None)
    memory = min(request["memory_bytes"], floor["allocatable_bytes"] // GIB * GIB)
    cores = min(request["cores"], floor["effective_cores"])
    maximum = ((memory >> 20) * 85 - 1) // (cores * 100)
    if maximum < 1:
        return dict(state="over", suggestion=None)
    suggestion = dict(cores=cores, memory_bytes=memory,
                      concurrent=min(request["concurrent"], floor["effective_cores"] // cores,
                                     floor["allocatable_bytes"] // memory),
                      orca_maxcore_mb=min(request["orca_maxcore_mb"], maximum))
    plan_budget(limits, suggestion)
    return dict(state="over", suggestion=suggestion)


def _settings(groups, *, strict=True):
    _check(type(groups) is dict and groups.keys() <= set(GROUPS))
    out = {}
    if "interface" in groups:
        ui = groups["interface"]
        _check(type(ui) is dict and ui.keys() == {"language", "target"})
        _check(ui["language"] in ("zh", "en") and ui["target"] in ("model", "local", "portable", "pbs"))
        out["interface"] = dict(ui)
    if "project" in groups:
        out["project"] = _project(groups["project"], strict=strict)
    if "resources" in groups:
        out["resources"] = _resources(groups["resources"])
    if "source" in groups:
        source = groups["source"]
        _check(type(source) is dict and source.keys() == {"channel"})
        _check(source["channel"] in ("bundled", "offline", "official"))
        out["source"] = dict(source)
    return out


def _select(names, available):
    _check(type(names) is list and names and all(name in available for name in names)
           and len(names) == len(set(names)), "groups")
    return {name: available[name] for name in names}


def export_settings(settings, groups):
    selected = _settings(_select(groups, settings), strict=False)
    return json.dumps(dict(format=FORMAT, version=1, app_version=VERSION, settings=selected),
                      indent=2, sort_keys=True, allow_nan=False) + "\n"


def _decode(text):
    data = _parse(text)
    if "format" in data:
        _check(type(data.get("version")) is int and data["version"] == 1, "version")
    if data.get("format") == FORMAT:
        _check(data.keys() == {"format", "version", "app_version", "settings"})
        _check(re.fullmatch(r"[0-9][0-9a-zA-Z.+_-]{0,63}", data["app_version"]))
        groups = data["settings"]
        _check(type(groups) is dict and groups)
        omitted = []
        if "source" in groups:
            source = groups["source"]
            _check(type(source) is dict and source.keys() == {"channel"} and type(source["channel"]) is str)
            if source["channel"] not in ("bundled", "offline", "official"):
                del groups["source"]
                omitted.append("source.channel")
        return "settings", _settings(groups), omitted
    if data.get("format") == STUDIO_EXPORT_FORMAT:
        # Validate old exports exactly as Studio does. Never return an old
        # manifest (it can contain candidates and the raw experimental peaks).
        _methods(data)
        old = read_manifest(text.removeprefix("\ufeff"))
        omitted = [k for k in ("candidates", "experiment", "assignments", "charge", "multiplicity")
                   if k in old]
        omitted.extend("module_analysis." + k for k in _form_settings(old)["omitted_analysis"])
        return "legacy", {"project": _project(old, strict=False)}, omitted
    if data.keys() == {"site", "request"} and isinstance(data["site"], str) and data["site"]:
        request = data["request"]
        _check(type(request) is dict and RESOURCE_KEYS - request.keys() <= {"concurrent"})
        return "preferences", {"resources": _resources(request, partial=True)}, ["site"]
    if personal_site._REQUIRED <= data.keys():
        return "preferences", {"resources": _site_preferences(data)}, ["site", "software"]
    raise _Rejected("invalid")


def _rows(before, after, key=""):
    if type(before) is dict or type(after) is dict:
        old, new = before or {}, after or {}
        for name in sorted(old.keys() | new.keys()):
            yield from _rows(old.get(name), new.get(name), f"{key}.{name}" if key else name)
    else:
        group, _, field = key.partition(".")
        state = ("same" if before == after else "review" if group in ("source", "resources")
                 else "conflict" if before is not None else "apply")
        yield dict(group=group, key=field, before=before, after=after, state=state)


def _read(root):
    """Read a single profile with embedded backup. Missing means untouched."""
    _check(root.is_absolute() and ".." not in root.parts
           and not (os.name == "nt" and root.drive.startswith("\\\\")), "storage")
    for parent in reversed(root.parents):
        if not os.path.lexists(parent):
            break
        checked(parent, folder=True)
    file = root / "preferences.json"
    empty = dict(current={}, backup=None, revision=None)
    if not os.path.lexists(root):
        return empty
    private_directory(root)
    if not os.path.lexists(file):
        return empty
    meta = checked(file)
    _check(meta.st_size <= MAX_BYTES, "storage")
    if os.name != "nt":
        _check(meta.st_uid == os.getuid() and not meta.st_mode & 0o077, "storage")
    with file.open("rb") as stream:
        _check(os.path.samestat(meta, os.fstat(stream.fileno())), "storage")
        raw = stream.read(MAX_BYTES + 1)
    record = _parse(raw.decode("utf-8"))
    _check(record.keys() == {"current", "backup", "revision"}
           and re.fullmatch(r"[a-f0-9]{32}", record["revision"]), "storage")
    _settings(record["current"])
    _settings(record["backup"])
    return record


def _publish(root, record, check):
    """Both versions commit in a single rename, including when restoring emptiness."""
    raw = json.dumps(record, sort_keys=True, allow_nan=False).encode("ascii")
    fd, name = tempfile.mkstemp(dir=root, prefix=".preferences-")
    try:
        with os.fdopen(fd, "wb") as temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        _check(Path(name).read_bytes() == raw, "storage")
        check()
        os.replace(name, root / "preferences.json")
        name = None
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


class SettingsTransfer:
    """One pending, expiring approval per authenticated desktop window."""

    def __init__(self, root=None, *, guard=None, limits=None):
        if root is None:
            base = ((os.getenv("APPDATA") or Path.home() / "AppData/Roaming") if os.name == "nt"
                    else (os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config"))
            root = Path(base) / "Auto-ConfoNMR" / "settings"
        self.root = Path(root)
        self.guard = guard
        self.limits = limits
        self.pending = None

    def invalidate(self):
        self.pending = None

    def _guard(self):
        if self.guard is not None and self.guard() is False:
            raise PermissionError

    def _diagnosis(self, settings):
        """Host supplies only cached observations, optionally tagged with the target revision."""
        if "resources" not in settings:
            return None, None
        observed = self.limits() if callable(self.limits) else self.limits
        revision, limits = observed if isinstance(observed, tuple) else (None, observed)
        return deepcopy((revision, limits))

    def _details(self, record):
        current = record["current"]
        project = current.get("project")
        form = dict(manifest=project, **_form_settings(project)) if project else None
        return dict(ok=True, settings=current, form=form, backup=record["backup"] is not None)

    def _result(self, record):
        current = record["current"]
        return dict(self._details(record), budget=review_budget(current.get("resources"),
                                                               self._diagnosis(current)[1]))

    def _preview(self, req, record):
        current = record["current"]
        if req["op"] == "restore":
            _check(record["backup"] is not None, "no_backup")
            kind, incoming, omitted = "restore", record["backup"], []
            original = current
        else:
            kind, incoming, omitted = _decode(req["text"])
            original = {k: current[k] for k in current.keys() & incoming.keys()}
        missing = []
        if kind == "preferences":
            known = incoming["resources"]
            missing = [field for field in SITE_FIELDS.values() if field not in known]
            if missing:
                # Never infer a missing preference from defaults or the destination.
                original = {"resources": {k: v for k, v in current.get("resources", {}).items()
                                          if k in known}}
        rows = list(_rows(original, incoming))
        if missing:
            original, incoming = {}, {}
        groups = [g for g in GROUPS if g in original or g in incoming]
        token = secrets.token_hex(24)
        diagnosis = self._diagnosis(incoming)
        budget = review_budget(incoming.get("resources"), diagnosis[1])
        # Bind the confirmation to a detached copy, never reread a user path.
        # A digest includes the backup and revision to detect A -> B -> A.
        self.pending = (token, time.monotonic() + 300, _digest(record), kind,
                        deepcopy(incoming), groups.copy(), deepcopy(budget), diagnosis)
        return dict(self._details(record), token=token, groups=groups, kind=kind,
                    incoming=incoming, omitted=omitted, budget=budget, missing=missing, rows=rows)

    def _apply(self, req, record):
        pending, self.pending = self.pending, None
        _check(pending is not None, "expired")
        token, expires, stamp, kind, incoming, available, budget, diagnosis = pending
        _check(req.get("token") == token, "expired")
        restore = kind == "restore"
        if restore:
            _check(req["groups"] == available, "groups")
            changed = incoming
        else:
            changed = dict(record["current"], **_select(req["groups"], incoming))
        suggested = req.get("use_suggestion", False)
        _check(type(suggested) is bool)
        if suggested:
            _check(not restore and "resources" in req["groups"] and budget and budget["suggestion"])
            changed["resources"] = budget["suggestion"]
        elif not restore and "resources" in req["groups"]:
            _check(budget["state"] != "over")

        def confirm():
            self._guard()
            _check(time.monotonic() < expires and _digest(_read(self.root)) == stamp, "expired")
            if "resources" in req["groups"]:
                _check(diagnosis == self._diagnosis(incoming), "expired")

        _settings(changed)
        confirm()
        if changed == record["current"]:
            return self._result(record)
        # Even the config directory is not created until the first confirmation.
        for directory in reversed(self.root.parents):
            if not os.path.lexists(directory):
                directory.mkdir(mode=0o700, exist_ok=True)
            checked(directory, folder=True)
        private_directory(self.root, create=True)
        published = False
        try:
            with personal_site.locked(self.root / "preferences.lock"):
                confirm()
                new = dict(current=changed, backup=record["current"], revision=secrets.token_hex(16))
                _publish(self.root, new, confirm)
                published = True
                saved = _read(self.root)
                _check(saved == new, "unconfirmed")
                return self._result(saved)
        except Exception as exc:
            if published:
                # A failed readback cannot establish which version is now visible.
                # Preserve the committed pair for inspection, never retry or roll it back.
                raise _Rejected("unconfirmed") from exc
            raise

    def handle(self, request):
        """The host checks the main frame and owner before dispatching here."""
        try:
            self._guard()
            op = request["op"]
            allowed = {"load": set(), "export": {"settings", "groups"}, "preview": {"text"},
                       "apply": {"groups", "token", "use_suggestion"}, "restore": set(), "cancel": set()}
            _check(op in allowed and request.keys() - {"op"} <= allowed[op])
            if op != "apply":
                self.invalidate()
            if op == "cancel":
                return dict(ok=True)
            record = _read(self.root)
            if op == "load":
                return self._result(record)
            if op == "export":
                return dict(self._result(record),
                            text=export_settings(request["settings"], request["groups"]))
            if op in ("preview", "restore"):
                return self._preview(request, record)
            if op == "apply":
                return self._apply(request, record)
            raise _Rejected("invalid")
        except _Rejected as exc:
            code = str(exc)
        except OSError:
            code = "storage"
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OverflowError):
            code = "invalid"
        self.invalidate()
        return dict(ok=False, code=code)


def _digest(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).digest()
