"""Read-only Studio projection of one sample in a trusted P09 publication."""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

import diagnostic_report
from report_origin import require_origin
import report_index
from evidence_files import _checked
from studio_delivery import sample_contexts


MAX_REPORT = 32 * 1024 * 1024
_TYPES = {".csv": "text/csv", ".xyz": "chemical/x-xyz", ".json": "application/json",
          ".svg": "image/svg+xml"}


@dataclass(frozen=True)
class Download:
    name: str
    media: str
    content: bytes


def _identity(meta):
    return meta.st_dev, meta.st_ino


@dataclass(frozen=True)
class _File:
    identity: tuple
    size: int
    mtime_ns: int


def _file_identity(meta):
    if meta.st_nlink != 1 or meta.st_size > MAX_REPORT:
        raise ValueError("Invalid report file")
    return _File(_identity(meta), meta.st_size, meta.st_mtime_ns)


def _directories(path):
    # Walk from the volume down: never inspect a child through a redirected parent.
    return tuple(_identity(_checked(part, directory=True)) for part in reversed(path.parents))


@dataclass(frozen=True)
class Member:
    path: Path
    size: int | None = None
    sha256: str | None = None
    _pin: tuple = field(init=False)

    def __post_init__(self):
        identity = self._inspect()
        if self.size is not None and not 0 < self.size == identity[1].size:
            raise ValueError("Invalid report size")
        object.__setattr__(self, "_pin", identity)

    def _inspect(self):
        parents = _directories(self.path)
        return parents, _file_identity(_checked(self.path, directory=False))

    def read(self):
        if self._inspect() != self._pin:
            raise ValueError("Replaced report member")
        expected = self._pin[1]
        with self.path.open("rb") as stream:
            if _file_identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("Changed report handle")
            content = stream.read(expected.size + 1)
            if _file_identity(os.fstat(stream.fileno())) != expected or self._inspect() != self._pin:
                raise ValueError("Report changed during read")
        if (len(content) != expected.size or
                (self.sha256 is not None and hashlib.sha256(content).hexdigest() != self.sha256)):
            raise ValueError("Invalid report contents")
        return content


def _check_exclusions(root, prefix, files):
    from conformer_exports import public_reason

    # Older P09 pages render exclusions even when the JSON has no download link.
    name = prefix + "module_exports/conformers/summary.json"
    if name in files:
        summaries = json.loads(Member(root / name, **files[name]).read())
        for summary in summaries.values():
            for exclusion in summary.get("exclusions", []):
                reason = exclusion.get("reason", "")
                if public_reason(reason) != reason:
                    raise ValueError("Republish before registering private exclusions")


class RegisteredReport:
    def __init__(self, project, sample, *, version=None, freeze_id=None, authority="pbs", digest=None):
        from comparison_audit import COUPLING_FIELDS

        project = Path(project)
        if not project.is_absolute() or ".." in project.parts or project.drive.startswith("\\"):
            raise ValueError("Expected an absolute private project directory")
        results = project / "results"
        pointer = json.loads(Member(results / "latest.json").read())
        if not re.fullmatch(r"release_[0-9a-f]{32}", pointer["version"]):
            raise ValueError("Invalid report version")
        root = results / pointer["version"]
        self.manifest = Member(root / "manifest.json", sha256=pointer["manifest_sha256"])
        manifest = report_index.verified(results, pointer)
        require_origin(manifest["inputs"], authority, freeze_id=freeze_id)
        if ((authority == "managed" and (version is None or digest != report_index.fingerprint(manifest)))
                or (version is not None and manifest["version"] != version)):
            raise ValueError("Report version or frozen project changed")
        if authority != "managed":
            from project_config_reader import require_pbs_project
            require_pbs_project(project)
        self.authority = authority
        rows = [row for row in manifest["samples"] if row["sample"] == sample]
        if len(rows) != 1:
            raise ValueError("Unknown or ambiguous report sample")
        if authority == "managed":
            self.context = next(row for row in sample_contexts(manifest) if row["sample"] == sample)
        page = rows[0]["report"]
        self.page = Member(root / page, **manifest["files"][page])
        self.files = {}
        self._keys = {}
        self._unavailable = set()
        prefix = sample + "/"
        _check_exclusions(root, prefix, manifest["files"])
        for path in manifest["attachments"].values():
            if not path.startswith(prefix):
                continue
            relative = path[len(prefix):]
            if not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(csv|xyz|json|svg)", relative):
                raise ValueError("Invalid public name")
            member = Member(root / path, **manifest["files"][path])
            if relative == "reproducibility_manifest.json":
                rows = json.loads(member.read()).get("coupling_provenance", [])
                if any(set(row) != set(COUPLING_FIELDS) for row in rows):
                    # Never rewrite bytes under an existing P09 digest.
                    self._unavailable.add(relative)
                    continue
            key = secrets.token_hex(16)
            self._keys[relative] = key
            self.files[key] = member
        self.preview()

    def preview(self):
        self.manifest.read()
        html = diagnostic_report.registered_links(self.page.read().decode("utf-8"), self._keys, self._unavailable)
        files = {key: dict(name=item.path.name, type=_TYPES[item.path.suffix],
                           size=item.size, sha256=item.sha256) for key, item in self.files.items()}
        preview = dict(html=html, files=files)
        if self.authority == "managed":
            paths = {key: self.context["sample"] + "/" + name for name, key in self._keys.items()}
            preview.update(context=self.context, paths=paths)
        return preview

    def download(self, key):
        item = self.files[key]
        # Check the pinned release, not the current latest pointer. A new
        # publication never changes what a previously issued ID can return.
        self.manifest.read()
        self.page.read()
        return Download(item.path.name, _TYPES[item.path.suffix], item.read())
