"""Host-only capabilities for approved PBS projections and offline reopening."""
import base64
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import time

import pbs_delivery
import v62_request
from pbs_release import Origin, Release, digest, require
from pbs_report_site import LIMIT
from personal_site import check_parents, locked, write_record
from report_origin import fingerprint
from runtime_files import _checked, _read_member


def _release(raw):
    fields = dict(raw["origin"])
    for key in ("samples", "candidates"):
        require(type(fields[key]) is list and len(fields[key]) == 1, "Single report only")
        fields[key] = tuple(fields[key])
    origin = Origin(**fields)
    release = Release(**dict(raw, origin=origin))
    require(all(map(digest, (origin.site, origin.account, origin.project, release.execution,
                             release.input_sha256, release.manifest_sha256)))
            and re.fullmatch(r"release_[0-9a-f]{32}", release.version), "Unexpected report identity")
    return release


def catalog(call, proof=None):
    rows = call("reports")["items"]
    require(type(rows) is list and len(rows) <= 32, "Invalid catalog")
    for row in rows:
        require(row.keys() == {"pin", "proof", "mode"} and digest(row["pin"]) and digest(row["proof"])
                and row["mode"] in ("quick", "refine", *v62_request.MODES), "Invalid report entry")
    require(len({r["pin"] for r in rows}) == len(rows), "Repeated entry")
    return [r for r in rows if proof is None or r["proof"] == proof]


class Remote:
    scope = "derived"

    def __init__(self, call, row):
        self.call, self.row, self.pin = call, dict(row), row["pin"]
        self.until = time.monotonic() + 900
        raw = call("review-report", pin=self.pin)
        self.release = _release(raw["release"])
        self.index = idx = raw["index"]
        self.guard = lambda: None
        self.progress = lambda received: None
        self.received = 0
        self.check()
        require(raw["pin"] == self.pin and fingerprint(idx) == self.pin and
                self.release.execution == fingerprint([row["proof"], row["mode"], self.release.pointer]),
                "Different publication")
        ticket = pbs_delivery.Ticket(self.release.origin.key, self.release.key, self.release.version,
                                     self.scope, self.pin)
        pbs_delivery._verify_index(idx, ticket, self.release.origin)
        sample, = self.release.origin.samples
        self.size = sum(v["size"] for v in idx["files"].values())
        require(len(idx["files"]) <= 64 and 0 < self.size <= LIMIT and type(idx["excluded"]) is int
                and idx["excluded"] >= 0 and all(name.startswith(sample + "/") and
                name.endswith((".csv", ".svg")) for name in idx["attachments"]), "Wrong delivery scope")

    def check(self, *, final=False):
        self.guard()
        if final:
            require(self.call("check-report", pin=self.pin) == {"pin": self.pin}, "Expired grant")
            self.guard()
        require(time.monotonic() < self.until, "Refresh report preview")

    def read(self, name, number):
        self.check()
        raw = self.call("report-block", pin=self.pin, file=name, number=number)
        require(raw["pin"] == self.pin, "Publication changed")
        data = base64.b64decode(raw["data"], validate=True)
        self.received += len(data)
        self.progress(self.received)
        return data


def _folder(folder):
    require(folder.is_absolute() and ".." not in folder.parts and not folder.drive.startswith("\\"),
            "Local storage only")
    check_parents(folder)
    folder.mkdir(mode=0o700, exist_ok=True)
    meta = _checked(folder, directory=True)
    if os.name != "nt":
        require(meta.st_uid == os.geteuid() and not meta.st_mode & 0o077, "Expected private storage")
    return folder


class Library:
    def __init__(self, base):
        self.base = _folder(base)
        self.registry = _folder(base / "receipts")
        self.cache = _folder(base / "content")

    def _load(self, pin):
        require(digest(pin), "Unregistered receipt")
        check_parents(self.registry / (pin + ".json"))
        row = json.loads(_read_member(self.registry, pin + ".json"))
        ticket = pbs_delivery.Ticket(**row["ticket"])
        release = _release(row["release"])
        require(ticket.index_sha256 == pin and ticket.release == release.key and ticket.scope == "derived"
                and ticket.origin == release.origin.key and ticket.version == release.version
                and row["mode"] in ("quick", "refine", *v62_request.MODES), "Mismatched registration")
        if row.keys() == {"ticket", "release", "mode"}:
            # V1 receipts lack the independent proof. Keep verified bytes usable
            # offline without presenting a protocol or selecting a project.
            return None, release, ticket
        require(row.get("schema") == 2 and digest(row.get("proof"))
                and release.execution == fingerprint([row["proof"], row["mode"], release.pointer]),
                "Unverified report mode")
        return row["mode"], release, ticket

    def entries(self, proof=None):
        items = []
        for path in sorted(self.registry.glob("*.json")):
            try:
                mode, release, ticket = self._load(path.stem)
                if proof is not None and (mode is None or release.execution != fingerprint([proof, mode, release.pointer])):
                    continue
                items.append(dict(mode=mode, sample=release.origin.samples[0], candidate=release.origin.candidates[0],
                                  version=ticket.version,
                                  pin=ticket.index_sha256))
            except (ValueError, KeyError, TypeError, OSError, AttributeError):
                items.append(None)
        return items

    def save(self, source):
        pin = source.pin
        require(digest(pin), "Unregistered report")
        with locked(self.base / "library.lock"):
            path = self.registry / (pin + ".json")
            root = _folder(self.cache / pin)
            ticket = pbs_delivery.Ticket(source.release.origin.key, source.release.key, source.release.version,
                                         "derived", pin)
            if os.path.lexists(path):
                require(self._load(pin)[2] == ticket, "Conflicting registration")
            # A crash between publishing the mirror and the separate receipt may
            # only be recovered against the freshly authenticated, exact index.
            previous = ticket if os.path.lexists(root / "current.json") else None
            saved, stats = pbs_delivery.retrieve(root, source, source.release, "derived", previous=previous)
            require(saved == ticket, "Unexpected registration")
            self._open(source.release, ticket)
            source.check()
            require(source.release.execution == fingerprint([source.row["proof"], source.row["mode"],
                                                             source.release.pointer]), "Changed transfer identity")
            write_record(path, dict(schema=2, proof=source.row["proof"], ticket=asdict(saved),
                                    release=asdict(source.release), mode=source.row["mode"]))
            return stats

    def _open(self, release, ticket):
        root = self.cache / ticket.index_sha256
        check_parents(root / "current.json")
        return pbs_delivery.OfflineReport(root, ticket, release.origin, release.origin.samples[0])

    def open(self, pin, proof=None):
        mode, release, ticket = self._load(pin)
        require(proof is None or (mode is not None and release.execution == fingerprint([proof, mode, release.pointer])),
                "Wrong frozen receipt")
        return self._open(release, ticket)
