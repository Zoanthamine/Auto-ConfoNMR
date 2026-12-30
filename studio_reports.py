"""Read-only Studio projection of one sample in a trusted P09 publication."""
from dataclasses import dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import zipfile

import diagnostic_report
from report_origin import require_origin
import report_index
from evidence_files import _checked
from studio_delivery import sample_contexts


MAX_REPORT = 32 * 1024 * 1024
MAX_INVENTORY = 2 * 1024 * 1024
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

    def check_identity(self):
        if self._inspect() != self._pin:
            raise ValueError("Replaced report member")

    def read(self):
        self.check_identity()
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


def _portable_names(folder, members):
    """All archive paths must stay distinct when reopened on Windows."""
    prefixes = {}
    for name in members:
        if len((folder + "/" + name).encode("utf-8")) > 240:
            return False
        path = ""
        parts = name.split("/")
        for i, part in enumerate(parts):
            if re.fullmatch(r"con|aux|prn|nul|com[1-9]|lpt[1-9]", part.split(".")[0], re.I):
                return False
            path += "/" + part
            entry = (path, i == len(parts) - 1)
            if prefixes.setdefault(path.casefold(), entry) != entry:
                return False
    return True


def _package_layout(folder, members):
    """Preflight a stored ZIP32 without reading any attachment payload."""
    if len(members) >= 65535 or not _portable_names(folder, members):
        return None
    inventory = "".join(f"{item.sha256}  {name}\n" for name, item in sorted(members.items())).encode()
    if len(inventory) > MAX_INVENTORY:
        return None
    # One local and one central header per file, plus the end record.
    names = [*members, "report.sha256"]
    size = 22 + len(inventory) + sum(item.size for item in members.values())
    size += sum(76 + 2 * len((folder + "/" + name).encode()) for name in names)
    return (inventory, size) if size <= MAX_REPORT else None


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
        self._package_key = None
        # Only the outer managed viewer receives this key. Legacy pages
        # with a private directory header or withheld links stay preview-only.
        if (authority == "managed" and not self._unavailable
                and "<p>结果目录：".encode() not in self.page.read()):
            self._folder = f"report-{sample}-{version}"
            self._members = {"诊断报告.html": self.page}
            self._members.update((name, self.files[key]) for name, key in self._keys.items())
            layout = _package_layout(self._folder, self._members)
            if layout:
                self._inventory, self._package_size = layout
                self._package_key = secrets.token_hex(16)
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
            if self._package_key:
                preview["package"] = dict(key=self._package_key, name=self._folder + ".zip",
                                          size=self._package_size)
        return preview

    def _package(self):
        self.manifest.read()
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", allowZip64=False) as archive:
            def write(name, content):
                entry = zipfile.ZipInfo(self._folder + "/" + name)
                entry.create_system = 3
                entry.external_attr = 0o600 << 16
                archive.writestr(entry, content)

            for name, item in sorted(self._members.items()):
                write(name, item.read())
            write("report.sha256", self._inventory)
        if data.tell() != self._package_size:
            raise ValueError("Unexpected report archive size")
        # A later attachment may have taken time to read. Check every
        # identity again, then let the control service recheck the session.
        for item in self._members.values():
            item.check_identity()
        self.manifest.read()
        return Download(self._folder + ".zip", "application/zip", data.getvalue())

    def download(self, key):
        if self._package_key is not None and key == self._package_key:
            return self._package()
        item = self.files[key]
        # Check the pinned release, not the current latest pointer. A new
        # publication never changes what a previously issued ID can return.
        self.manifest.read()
        self.page.read()
        return Download(item.path.name, _TYPES[item.path.suffix], item.read())
