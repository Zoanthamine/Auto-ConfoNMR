"""Version 1. One bounded UTF-8 document per process, with no command field."""
from dataclasses import asdict, dataclass
import hashlib
from itertools import chain
import json
import math
from pathlib import PurePosixPath
import re

from managed_contract import BASIC, ChannelError, PROJECT, SHA, STUDIO, fields, require
import portable_archive as archive
from personal_site import _check_id, _unique_fields
from resource_budget import plan_budget
from site_probes import fingerprint


VERSION = 1
MAX_WIRE = 48 << 20
MAX_FILES = 1024
ERRORS = {"invalid_request", "incompatible", "wrong_target", "wrong_user", "site_unavailable",
          "unsafe_root", "invalid_input", "linux_space", "resources", "plan_rejected",
          "project_exists", "creation_failed", "creation_unknown", "probe_failed",
          "not_found", "conflict", "operation_unknown", "publication_rejected", "ledger_unavailable",
          "invalid_report", "stale_release"}
CONTROL = (*BASIC, "manifest", "read", "ledger_identity", *STUDIO)


def _number(text):
    n = float(text)
    require(math.isfinite(n))
    return n


def decode(raw):
    require(isinstance(raw, bytes) and len(raw) <= MAX_WIRE)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields,
                          parse_float=_number, parse_constant=_number)
    except (ValueError, RecursionError) as exc:
        raise ChannelError("invalid_request") from exc


def encode(data):
    try:
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError) as exc:
        raise ChannelError("invalid_request") from exc
    require(len(raw) <= MAX_WIRE)
    return raw


@dataclass(frozen=True)
class Target:
    """Confirmed local settings. Never construct these from imported project data."""
    distro: str
    user: str
    uid: int
    python: str
    entry: str
    site: str

    def __post_init__(self):
        require(isinstance(self.distro, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", self.distro))
        require(isinstance(self.user, str) and self.user != "root"
                and re.fullmatch("[a-z_][a-z0-9_-]{0,31}", self.user))
        require(type(self.uid) is int and 0 < self.uid < 2**32 - 1)
        for path in (self.python, self.entry):
            require(isinstance(path, str) and path.isprintable() and "\\" not in path
                    and path.startswith("/") and not path.startswith("//")
                    and str(PurePosixPath(path)) == path and ".." not in PurePosixPath(path).parts)
        require(self.entry.endswith("/wsl_entry.py"))
        try:
            _check_id(self.site)
        except ValueError as exc:
            raise ChannelError("invalid_request") from exc


def packet(files, *, ensemble=None):
    """The bytes hashed here must survive both JSON and P05's text boundary."""
    require(isinstance(files, dict) and archive.MANIFEST in files and len(files) <= MAX_FILES,
            "invalid_input")
    seen, hashes, total = set(), {}, 0
    extra = {}
    try:
        # P01 files cannot supply XYZ. Derive those bytes independently on both
        # hosts and include them in the same limits and P04/P05 hash checks.
        if ensemble is not None:
            from verified_ensemble import extra_files
            extra = extra_files(ensemble)
            require(len(files) + len(extra) <= MAX_FILES)
        for name, text in chain(files.items(), extra.items()):
            require(isinstance(name, str) and (name not in files or archive.is_studio_data(name))
                    and name.casefold() not in seen and isinstance(text, str)
                    and not text.startswith("\ufeff"))
            archive.validate_relative_path(name)
            seen.add(name.casefold())
            raw = text.encode()
            total += len(raw)
            require(total <= archive.MAX_TOTAL_BYTES)
            if name in files and name.startswith("inputs/"):
                require(len(raw) <= archive.MAX_STRUCTURE_BYTES)
            hashes[name] = hashlib.sha256(raw).hexdigest()
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ChannelError("invalid_input") from exc
    data = dict(files=dict(files), sha256=hashes)
    if ensemble is not None:
        data["ensemble"] = dict(ensemble)
    return data


def unpack(data):
    require(isinstance(data, dict))
    if "ensemble" in data:
        fields(data, ("files", "sha256", "ensemble"))
        fields(data["ensemble"], ("text", "sha256"))
    else:
        fields(data, ("files", "sha256"))
    hashes = packet(data["files"], ensemble=data.get("ensemble"))["sha256"]
    require(hashes == data["sha256"], "invalid_input")
    return data["files"]


def check_body(action, body):
    if action in CONTROL:
        from wsl_control import check_request
        return check_request(action, body)
    if action == "hello":
        fields(body, ())
        return
    require(action in ("probe", "discover", "preview", "create"))
    keys = ["storage"]
    if action == "discover":
        keys.append("task")
    if action in ("preview", "create"):
        keys.extend(("data", "limits", "request"))
    if action == "create":
        keys.extend(("project", "plan_id", "accept_changes", "accept_concurrency"))
    fields(body, keys)
    fields(body["storage"], ("work", "scratch", "output"))
    require(all(type(n) is int and 0 < n < 2**63 for n in body["storage"].values()))
    if action == "create":
        require(isinstance(body["project"], str) and PROJECT.fullmatch(body["project"]))
        require(isinstance(body["plan_id"], str) and SHA.fullmatch(body["plan_id"]))
        require(all(type(body[k]) is bool for k in ("accept_changes", "accept_concurrency")))
    if action == "discover":
        from site_doctor import LIGHT_TASKS
        require(body["task"] in LIGHT_TASKS)
    if action in ("preview", "create"):
        unpack(body["data"])
        try:
            plan_budget(body["limits"], body["request"])
        except (ValueError, TypeError) as exc:
            raise ChannelError("resources") from exc


def request(target, action, body, request_id):
    check_body(action, body)
    return dict(version=VERSION, id=request_id, action=action, target=asdict(target), body=body)


def parse(message):
    fields(message, ("version", "id", "action", "target", "body"))
    require(type(message["version"]) is int and message["version"] == VERSION, "incompatible")
    require(isinstance(message["id"], str) and re.fullmatch("[a-f0-9]{32}", message["id"]))
    fields(message["target"], Target.__annotations__)
    target = Target(**message["target"])
    check_body(message["action"], message["body"])
    return target


def _check_storage(record, costs):
    fields(record, ("roles", "volumes"))
    roles, volumes = record["roles"], record["volumes"]
    fields(roles, ("work", "scratch"))
    require(all(isinstance(dev, str) and dev for dev in roles.values()))
    fields(volumes, roles.values())
    for dev, row in volumes.items():
        fields(row, ("required_bytes", "free_bytes"))
        required = sum(costs[role] for role in roles if roles[role] == dev)
        require(all(type(n) is int for n in row.values()))
        require(row["required_bytes"] == required <= row["free_bytes"])


def _sealed(record, key, version):
    require(isinstance(record, dict) and type(record[version]) is int and record[version] == 1)
    require(record[key] == fingerprint({k: v for k, v in record.items() if k != key}))
    require(SHA.fullmatch(record["site_fingerprint"]))


def _check_result(message, result, work_root):
    action, body = message["action"], message["body"]
    if action in CONTROL:
        from wsl_control import check_reply
        return check_reply(message, result, work_root)
    if action == "hello":
        fields(result, ("target", "work_root"))
        require(fingerprint(result["target"]) == fingerprint(message["target"]))
        root = result["work_root"]
        require(isinstance(root, str) and root.isprintable() and root.startswith("/")
                and not root.startswith("//") and str(PurePosixPath(root)) == root
                and ".." not in PurePosixPath(root).parts)
        return
    _check_storage(result["volumes"], body["storage"])
    if action == "probe":
        fields(result, ("volumes",))
        return
    if action == "discover":
        from site_doctor import ITEM_SOURCES, ITEM_STATUSES
        fields(result, ("volumes", "observation"))
        facts = result["observation"]
        fields(facts, ("task", "status", "fingerprint", "items", "sources"))
        require(facts["task"] == body["task"] and SHA.fullmatch(facts["fingerprint"]))
        require(facts["status"] in ("ready", "unverified", "blocked"))
        items = facts["items"]
        require(isinstance(items, dict) and items.keys() <= ITEM_SOURCES.keys())
        require(facts["sources"] == {k: ITEM_SOURCES[k] for k in items})
        require(set(items.values()) <= ITEM_STATUSES)
        require(facts["status"] == "blocked" or all(v == "ok" for v in items.values()))
        if facts["status"] == "ready":
            require(body["task"] == "model" and {
                "python", "registry", "version_file", "loopback", "rdkit", "work_root"} <= items.keys())
        return
    fields(result, ("volumes", "live", "sha256", "plan" if action == "preview" else "receipt"))
    hashes = body["data"]["sha256"]
    require(result["sha256"] == hashes)
    require(result["live"]["reserve_bytes"] == body["limits"]["reserve_bytes"])
    plan_budget(result["live"], body["request"])
    if action == "preview":
        plan = result["plan"]
        _sealed(plan, "plan_id", "version")
        require(plan["input_sha256"] == hashes and isinstance(plan["changes"], list)
                and isinstance(plan["config"], dict))
        data = body["data"]
        if "ensemble" in data:
            from verified_ensemble import verify
            expected_source = verify(data["ensemble"], data["files"], plan["config"])
            require(fingerprint(plan["source"]) == fingerprint(expected_source))
        expected = plan_budget(body["limits"], body["request"])
        require(fingerprint(plan["budget"]) == fingerprint(expected))
        return
    receipt = result["receipt"]
    _sealed(receipt, "freeze_id", "schema_version")
    require(receipt["backend"] == "local" and receipt["site"] == message["target"]["site"]
            and receipt["plan_id"] == body["plan_id"] and receipt["status"] in ("ready", "unverified")
            and receipt["root"] == str(PurePosixPath(work_root) / body["project"]))
    files = receipt["files"]
    require(isinstance(files, dict) and {"plan.json", "job.json"} <= files.keys())
    require(all(SHA.fullmatch(digest) for digest in files.values()))
    require(all(files.get(k) == v for k, v in hashes.items() if k != archive.MANIFEST))


def check_result(message, result, work_root):
    """Verify the P04/P05 records against the requested operation, not just the envelope."""
    try:
        _check_result(message, result, work_root)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        code = "wrong_target" if message["action"] == "hello" else "invalid_response"
        raise ChannelError(code) from exc
