"""P09 release protocol. A request selects indices in a pinned manifest, never paths."""
import base64
import hashlib
import os
from pathlib import Path

import portable_archive
from report_origin import require_origin
import report_store as store
from runtime_files import _checked
from site_probes import fingerprint
from wsl_control import RELEASE, matches, number
from wsl_protocol import ChannelError, MAX_WIRE, SHA, decode, fields, require


BATCH = 12 << 20
MAX_MEMBERS = 16384
MAX_RANGES = 512


def digest(data):
    return hashlib.sha256(data).hexdigest()


def raw_manifest(manifest):
    return (store.encoded(manifest) + "\n").encode()


def pointer(manifest):
    return dict(version=manifest["version"], input_sha256=manifest["input_sha256"],
                manifest_sha256=digest(raw_manifest(manifest)))


def validate(manifest, freeze):
    fields(manifest, ("schema", "version", "input_sha256", "inputs", "samples", "files", "attachments"))
    require(number(manifest["schema"]) and manifest["schema"] == 1
            and matches(RELEASE, manifest["version"]))
    inputs = manifest["inputs"]
    require_origin(inputs, "managed", freeze_id=freeze)
    require(store.fingerprint(inputs) == manifest["input_sha256"])
    files = manifest["files"]
    require(isinstance(files, dict) and 0 < len(files) <= MAX_MEMBERS)
    seen = {}
    portable_archive._check_name("manifest.json", False, seen)
    for name, item in files.items():
        # Do not let a DOS short name alias another component of the report.
        require(isinstance(name, str) and "~" not in name)
        portable_archive._check_name(name, False, seen)
        fields(item, ("size", "sha256"))
        require(matches(SHA, item["sha256"]) and number(item["size"], 0))
    require(isinstance(manifest["samples"], list) and manifest["samples"]
            and isinstance(manifest["attachments"], dict))
    names = set()
    for sample in manifest["samples"]:
        require(isinstance(sample, dict) and isinstance(sample.get("sample"), str)
                and sample["sample"].casefold() not in names and sample["report"] in files
                and sample["report"] == sample["sample"] + "/诊断报告.html")
        names.add(sample["sample"].casefold())
    require([s["sample"] for s in manifest["samples"]] == [s["sample"] for s in inputs["samples"]])
    require(all(name in files for name in manifest["attachments"].values()))


def check_read(action, body, scope):
    if action == "manifest":
        return fields(body, scope)
    fields(body, scope | {"version", "manifest_sha256", "ranges"})
    require(matches(RELEASE, body["version"]) and matches(SHA, body["manifest_sha256"]))
    ranges = body["ranges"]
    require(isinstance(ranges, list) and 0 < len(ranges) <= MAX_RANGES)
    last, total = -1, 0
    for row in ranges:
        require(isinstance(row, list) and len(row) == 3 and all(number(n, 0) for n in row))
        index, _, length = row
        total += length
        require(last < index < MAX_MEMBERS and total <= BATCH)
        last = index


def check_delivery(action, body, data):
    if action == "manifest":
        fields(data, ("pointer", "manifest"))
        validate(data["manifest"], body["freeze_id"])
        require(data["pointer"] == pointer(data["manifest"]))
    else:
        fields(data, ("version", "manifest_sha256", "chunks"))
        require(all(body[k] == data[k] for k in ("version", "manifest_sha256")))
        chunks = data["chunks"]
        require(isinstance(chunks, list) and len(chunks) == len(body["ranges"]))
        for chunk, (_, _, length) in zip(chunks, body["ranges"]):
            require(isinstance(chunk, str) and len(base64.b64decode(chunk, validate=True)) == length)


def _chunk(root, name, expected, offset, length):
    require(offset + length <= expected["size"])
    for part in name.split("/")[:-1]:
        root /= part
        _checked(root, directory=True)
    path = root / Path(name).name
    meta = _checked(path, directory=False)
    require(meta.st_nlink == 1 and meta.st_size == expected["size"])
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require(opened.st_nlink == 1 and os.path.samestat(opened, meta))
        stream.seek(offset)
        data = stream.read(length)
        require(len(data) == length)
    return base64.b64encode(data).decode("ascii")


def _metadata(path):
    meta = _checked(path, directory=False)
    require(meta.st_nlink == 1 and meta.st_size <= MAX_WIRE)
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require(opened.st_nlink == 1 and os.path.samestat(meta, opened))
        raw = stream.read(meta.st_size + 1)
        require(len(raw) == meta.st_size and os.fstat(stream.fileno()).st_nlink == 1)
    return raw


def _deliver(action, body, site, project):
    from project_staging import LOCAL_RECEIPT
    _checked(project, directory=True)
    receipt = decode(_metadata(project / LOCAL_RECEIPT))
    require(isinstance(receipt, dict))
    seal = receipt.pop("freeze_id")
    require(seal == body["freeze_id"] == fingerprint(receipt))
    require(receipt["backend"] == "local" and receipt["site"] == site["id"]
            and receipt["root"] == str(project) and number(receipt["schema_version"])
            and receipt["schema_version"] == 1)
    results = project / "results"
    _checked(results, directory=True)
    current = decode(_metadata(results / "latest.json"))
    version = current["version"]
    require(matches(RELEASE, version))
    root = results / version
    _checked(root, directory=True)
    raw = _metadata(root / "manifest.json")
    require(digest(raw) == current["manifest_sha256"])
    manifest = decode(raw)
    validate(manifest, body["freeze_id"])
    require(pointer(manifest) == current)
    if action == "manifest":
        require(store.verified(results, current) == manifest)
        require(decode(_metadata(results / "latest.json")) == current, "stale_release")
        return dict(pointer=current, manifest=manifest)
    require(version == body["version"] and current["manifest_sha256"] == body["manifest_sha256"],
            "stale_release")
    # Full inventory at both ends of transfer. Pin intermediate reads to those same manifest bytes.
    names = sorted(manifest["files"])
    chunks = []
    for index, offset, length in body["ranges"]:
        require(index < len(names))
        name = names[index]
        chunks.append(_chunk(root, name, manifest["files"][name], offset, length))
    return dict(version=version, manifest_sha256=current["manifest_sha256"], chunks=chunks)


def deliver(action, body, site, project):
    try:
        return _deliver(action, body, site, project)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, ChannelError) and exc.code == "stale_release":
            raise
        raise ChannelError("invalid_report") from exc
