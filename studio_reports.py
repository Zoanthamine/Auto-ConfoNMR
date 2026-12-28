"""Read-only Studio projection of one sample in a trusted P09 publication."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import secrets

import diagnostic_report
import report_store
from runtime_files import _checked


MAX_REPORT = 32 * 1024 * 1024
_TYPES = {".csv": "text/csv", ".xyz": "chemical/x-xyz", ".json": "application/json",
          ".svg": "image/svg+xml"}


@dataclass(frozen=True)
class Download:
    name: str
    media: str
    content: bytes


@dataclass(frozen=True)
class Member:
    path: Path
    size: int
    sha256: str

    def read(self):
        meta = _checked(self.path, directory=False)
        if meta.st_nlink != 1 or not 0 < self.size == meta.st_size <= MAX_REPORT:
            raise ValueError("Invalid attachment")
        with self.path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if opened.st_nlink != 1 or not os.path.samestat(meta, opened):
                raise ValueError("Changed attachment")
            content = stream.read(self.size + 1)
        if len(content) != self.size or hashlib.sha256(content).hexdigest() != self.sha256:
            raise ValueError("Invalid attachment contents")
        return content


class RegisteredReport:
    def __init__(self, project, sample):
        project = Path(project)
        if not project.is_absolute() or ".." in project.parts:
            raise ValueError("Expected an absolute private project directory")
        _checked(project, directory=True)
        manifest = report_store.latest(project)
        rows = [row for row in manifest["samples"] if row["sample"] == sample]
        if len(rows) != 1:
            raise ValueError("Unknown or ambiguous report sample")
        root = project / "results" / manifest["version"]
        page = rows[0]["report"]
        self.page = Member(root / page, **manifest["files"][page])
        self.files = {}
        self._keys = {}
        prefix = sample + "/"
        for path in manifest["attachments"].values():
            if not path.startswith(prefix):
                continue
            relative = path[len(prefix):]
            if not re.fullmatch(r"[A-Za-z0-9_/-]+\.(csv|xyz|json|svg)", relative):
                raise ValueError("Invalid public name")
            key = secrets.token_hex(16)
            self._keys[relative] = key
            self.files[key] = Member(root / path, **manifest["files"][path])
        self.preview()

    def preview(self):
        html = diagnostic_report.registered_links(self.page.read().decode("utf-8"), self._keys)
        files = {key: dict(name=item.path.name, type=_TYPES[item.path.suffix],
                           size=item.size, sha256=item.sha256) for key, item in self.files.items()}
        return dict(html=html, files=files)

    def download(self, key):
        item = self.files[key]
        return Download(item.path.name, _TYPES[item.path.suffix], item.read())
