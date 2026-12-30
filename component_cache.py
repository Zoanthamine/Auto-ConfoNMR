"""Desktop component staging. Activation belongs to the target's existing installer.

The desktop constructs a local source from its reviewed image. There are no
enabled production origins. Transport and trust are supplied by the host, never
by the page, a manifest, environment variables, or a redirect.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import http.client
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Callable

from local_windows_native import checked, private_directory, require
from personal_site import locked
import supply_verify as verify


# (fixed HTTPS hostname, UTC expiry) reviewed together with RELEASES.
ORIGINS = {}
RESERVE = 16 << 20


@dataclass(frozen=True)
class _Source:
    origin: str
    expires: int | None
    authorize: Callable
    open: Callable

    def review(self, target, origin):
        require(origin == self.origin, "wrong_source")
        require(self.expires is None or time.time() < self.expires, "expired")
        document = self.authorize()
        verify.validate(document, purpose=document["purpose"])
        require(document["target"] == target, "target")
        require(self.expires is None or time.time() < self.expires, "expired")
        return document


@contextmanager
def _download(host, item, connection=None):
    # Use a direct connection to a pinned host. Never follow Location or read proxy settings.
    client = (connection or http.client.HTTPSConnection)(host, timeout=30)
    try:
        client.request("GET", "/" + item["name"])
        with client.getresponse() as response:
            require(response.status == 200 and response.getheader("Content-Length") == str(item["bytes"])
                    and not response.getheader("Transfer-Encoding")
                    and not response.getheader("Content-Encoding"), "invalid_response")
            yield response
    finally:
        client.close()


def release_source(target, raw, signature):
    require(target in ORIGINS, "no_approved_source")
    host, expires = ORIGINS[target]
    require(re.fullmatch(r"[a-z0-9.-]+", host) and isinstance(expires, int), "wrong_source")
    return _Source(host, expires, lambda: verify.release_pin(raw, signature, target),
                   lambda item: _download(host, item))


def _copy(source, item, path, owner):
    require(shutil.disk_usage(path.parent).free >= item["bytes"] + RESERVE, "low_space")
    # Interrupted downloads have no reusable prefix. Only a complete, named,
    # digest-checked file may survive as a cache hit on the next request.
    with tempfile.TemporaryDirectory(dir=path.parent.parent) as temp:
        scratch = Path(temp) / "partial"
        with source.open(item) as stream, scratch.open("xb") as output:
            remaining = item["bytes"]
            while remaining:
                chunk = stream.read(min(remaining, 1 << 20))
                require(chunk and len(chunk) <= remaining, "truncated")
                output.write(chunk)
                remaining -= len(chunk)
            require(not stream.read(1), "archive_size")
            output.flush()
            os.fsync(output.fileno())
        verify.check_member(scratch, item)
        private_directory(path.parent)
        require(os.path.samestat(owner, checked(path.parent, folder=True)), "changed")
        if os.path.lexists(path):
            checked(path)
        os.replace(scratch, path)


def acquire(state, target, origin, source, *, expected=None, version=None):
    """Called only after user review. Return a verified cache, never an active version."""
    document = source.review(target, origin)
    if expected is not None:
        require(document["files"] == expected, "wrong_component")
    require(version is None or document["version"] == version, "wrong_version")
    raw = verify.encode(document)
    root = private_directory(state)
    user = checked(root, folder=True)
    folder = root / ("parts-" + hashlib.sha256(raw).hexdigest())
    with locked(root / "parts.lock"):
        require(os.path.samestat(user, checked(root, folder=True)), "changed")
        require(verify.encode(source.review(target, origin)) == raw, "changed")
        private_directory(folder, create=True)
        owner = checked(folder, folder=True)
        names = {item["name"] for item in document["files"]}
        require(all(p.name in names for p in folder.iterdir()), "changed")
        for item in document["files"]:
            path = folder / item["name"]
            if os.path.lexists(path):
                checked(path)
                try:
                    verify.check_member(path, item)
                    continue
                except ValueError:
                    pass  # Corrupt private copy. Re-fetch just this file from the reviewed source.
            _copy(source, item, path, owner)
        verify.check_files(folder, document)
        require(os.path.samestat(user, checked(root, folder=True))
                and os.path.samestat(owner, checked(folder, folder=True))
                and verify.encode(source.review(target, origin)) == raw, "changed")
        return folder


def _compute_member(target, kit):
    return dict(name="compute.tar.gz", component=target, bytes=kit["bytes"], sha256=kit["sha256"])


def compute_authority(target, kit, *, source=None, origin="bundled"):
    """Recheck permission without touching an archive or requesting a download."""
    if source is None:
        # An offline image independently pins its expanded tree. A verified
        # tree remains usable even after the original offline media is removed.
        require(origin == "bundled", "wrong_source")
        return (origin, target, kit["pin"], kit.get("version"), kit.get("sha256"), kit.get("bytes"))
    document = source.review(target, origin)
    require(document["files"] == [_compute_member(target, kit)], "wrong_component")
    require(document["version"] == kit["version"], "wrong_version")
    return (origin, target, kit["pin"], source.expires, verify.encode(document))


def compute_archive(state, target, kit, *, source=None, origin="bundled"):
    """Supply the exact compute peer named by the private desktop, even on a cache hit."""
    item = _compute_member(target, kit)
    if source is None:
        document = dict(schema=1, purpose="bundled", target=target,
                        version=kit["version"], files=[item])

        @contextmanager
        def offline(_):
            archive = kit["archive"]
            require(archive.is_file() and checked(archive).st_size == item["bytes"], "missing_kit")
            with archive.open("rb") as stream:
                yield stream

        source = _Source("bundled", None, lambda: document, offline)
    folder = acquire(state, target, origin, source, expected=[item], version=kit["version"])
    return folder / item["name"]
