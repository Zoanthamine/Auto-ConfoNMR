"""Trusted desktop mirroring and offline projection for PBS publications only."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile

from diagnostic_report import registered_links
from pbs_release import BLOCK, digest, require, safe_paths
from personal_site import check_parents, locked, write_record
from report_origin import fingerprint
from report_index import download_links, inventory
from runtime_files import _checked
from science_runtime import publish_directory
from studio_reports import Download, Member, _TYPES


@dataclass(frozen=True)
class Ticket:
    """Retain this receipt in the host registry, separately from untrusted mirror files."""
    origin: str
    release: str
    version: str
    scope: str
    index_sha256: str


def _folder(root, ticket):
    require(digest(ticket.index_sha256), "Invalid index digest")
    return root / ticket.index_sha256


def _read_pointer(root):
    try:
        return json.loads(Member(root / "current.json").read())
    except FileNotFoundError:
        return None


def _verify_index(index, ticket, origin):
    require(ticket.origin == origin.key and fingerprint(index) == ticket.index_sha256 and
            index["scope"] == ticket.scope and ticket.scope in ("derived", "full") and
            index["authority"] == "pbs" and index["schema"] == 1 and index["release"] == ticket.release and
            index["version"] == ticket.version and index["pages"] ==
            {s: s + "/诊断报告.html" for s in origin.samples}, "Incorrect PBS registration")
    safe_paths(index["files"])
    public = list(index["pages"].values()) + index["attachments"]
    safe_paths(public)
    require(set(public) <= index["files"].keys() and
            (ticket.scope == "full" or set(public) == index["files"].keys()),
            "Unexpected transfer contents")
    for item in index["files"].values():
        size = item["size"]
        require(type(size) is int and size >= 0 and digest(item["sha256"]) and
                len(item["blocks"]) == (size + BLOCK - 1) // BLOCK and all(map(digest, item["blocks"])),
                "Invalid PBS transfer ranges")


def _members(index):
    # Never turn a path supplied by a server into a local path, even for full packages.
    return {name: f"file-{i}" for i, name in enumerate(sorted(index["files"]))}


def _verify_files(root, index, pin):
    raw = Member(root / "index.json").read()
    require(fingerprint(json.loads(raw)) == pin, "Mirror index changed")
    expected = {leaf: dict(size=index["files"][name]["size"], sha256=index["files"][name]["sha256"])
                for name, leaf in _members(index).items()}
    expected["index.json"] = dict(size=len(raw), sha256=sha256(raw).hexdigest())
    require(inventory(root) == expected, "Mirror inventory changed")


def _stream(path):
    check_parents(path)
    try:
        meta = _checked(path, directory=False)
    except FileNotFoundError:
        return path.open("x+b")
    require(meta.st_nlink == 1, "Linked transfer part")
    stream = path.open("r+b")
    if not os.path.samestat(meta, os.fstat(stream.fileno())):
        stream.close()
        raise ValueError("Replaced transfer part")
    return stream


def _stage(source, folder, index):
    received = reused = 0
    for name, leaf in _members(index).items():
        item = index["files"][name]
        path = folder / leaf
        with _stream(path) as stream:
            for number, expected in enumerate(item["blocks"]):
                source.check()
                offset = number * BLOCK
                length = min(BLOCK, item["size"] - offset)
                stream.seek(offset)
                existing = stream.read(length)
                if len(existing) == length and sha256(existing).hexdigest() == expected:
                    reused += length
                    continue
                if shutil.disk_usage(folder).free < length + 4096:
                    raise OSError("Insufficient local space")
                data = source.read(name, number)
                source.check()
                require(len(data) == length and sha256(data).hexdigest() == expected,
                        "Bad report block")
                check_parents(path)
                meta = _checked(path, directory=False)
                require(meta.st_nlink == 1 and os.path.samestat(meta, os.fstat(stream.fileno())),
                        "Staged report replaced")
                stream.seek(offset)
                stream.write(data)
                stream.flush()
                received += length
            stream.truncate(item["size"])
            stream.flush()
            os.fsync(stream.fileno())
    check_parents(folder / "index.json")
    # Interrupted writes must never leave a foreign file in the strict inventory.
    # The transfer root is private and checked to be on the staging volume.
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".index-") as scratch:
        temp = Path(scratch) / "index.json"
        write_record(temp, index)
        os.replace(temp, folder / "index.json")
    return received, reused


def retrieve(root, source, release, scope, *, previous):
    """Resume the approved version only. The host supplies its previous trusted receipt."""
    require(root.is_absolute() and ".." not in root.parts and not root.drive.startswith("\\"),
            "Expected a private local directory")
    require(source.release == release and source.scope == scope, "Wrong source")
    source.check()
    index = json.loads(json.dumps(source.index))
    ticket = Ticket(release.origin.key, release.key, release.version, scope, source.pin)
    _verify_index(index, ticket, release.origin)
    with locked(root / "transfer.lock"):
        before = _read_pointer(root)
        require((before is None if previous is None else
                 previous.origin == ticket.origin and asdict(previous) == before), "Local version changed")
        destination = _folder(root, ticket)
        if not os.path.lexists(destination):
            stage = root / ("pending-" + ticket.index_sha256)
            stage.mkdir(mode=0o700, exist_ok=True)
            require(_checked(stage, directory=True).st_dev == root.stat().st_dev, "Different volume")
            received, reused = _stage(source, stage, index)
            _verify_files(stage, index, source.pin)
            source.check(final=True)
            check_parents(destination)
            require(not os.path.lexists(destination), "Unexpected release")
            publish_directory(stage, destination)
        else:
            received, reused = 0, sum(row["size"] for row in index["files"].values())
        _verify_files(destination, index, ticket.index_sha256)
        source.check(final=True)
        require(source.pin == ticket.index_sha256 and source.release == release and
                fingerprint(source.index) == source.pin and _read_pointer(root) == before,
                "Publication or local pointer changed")
        if asdict(ticket) != before:
            write_record(root / "current.json", asdict(ticket))
        return ticket, dict(received=received, reused=reused, excluded=index["excluded"],
                            version=ticket.version, scope=scope)


class OfflineReport:
    """An opened view stays pinned even when a later release becomes current."""
    def __init__(self, root, ticket, origin, sample):
        require(asdict(ticket) == _read_pointer(root) and sample in origin.samples,
                "Unregistered PBS sample or version")
        folder = _folder(root, ticket)
        self.meta = Member(folder / "index.json")
        index = json.loads(self.meta.read())
        _verify_index(index, ticket, origin)
        _verify_files(folder, index, ticket.index_sha256)
        members = _members(index)

        def checked(name):
            item = index["files"][name]
            return Member(folder / members[name], item["size"], item["sha256"])

        self.page = checked(index["pages"][sample])
        self.files = {}
        prefix = sample + "/"
        for name in index["attachments"]:
            if name.startswith(prefix):
                filename = Path(name).name
                require(Path(filename).suffix in _TYPES, "Unknown attachment type")
                self.files[secrets.token_hex(16)] = (name[len(prefix):], checked(name))
        self.version = ticket.version
        self.excluded = index["excluded"]
        self.preview()

    def preview(self):
        self.meta.read()
        text = self.page.read().decode("utf-8")
        keys = {relative: key for key, (relative, _) in self.files.items()}
        unavailable = {link[2] for link in download_links(text)} - keys.keys()
        files = {key: dict(name=Path(name).name, type=_TYPES[Path(name).suffix],
                           size=item.size, sha256=item.sha256)
                 for key, (name, item) in self.files.items()}
        projected = registered_links(text, keys, unavailable)
        projected = projected.replace(
            '<a aria-disabled="true" title="旧版附件含本机信息，请重新发布">（需重新发布）',
            '<a aria-disabled="true" title="未获准回传 · Outside approved scope">（仅站内 / On-site）')
        return dict(html=projected, files=files,
                    version=self.version, excluded=self.excluded)

    def download(self, key):
        name, member = self.files[key]
        self.meta.read()
        self.page.read()
        return Download(Path(name).name, _TYPES[Path(name).suffix], member.read())
