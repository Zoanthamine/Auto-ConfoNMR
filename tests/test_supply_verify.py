"""Offline staging check. No network, installation, extraction or execution of staged files."""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import tempfile

from runtime_files import _checked


TEST_NS = "confonmr-fixture-v1"
RELEASE_NS = "confonmr-release-v1"
# Reviewed out of band, never read from a download or an environment variable.
# Each release would pin (public_key, exact_document, absolute_trusted_ssh_keygen).
RELEASES = {}
TARGETS = ("windows-desktop", "ubuntu-desktop", "ubuntu-compute", "wsl-compute")


def encode(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def validate(doc, *, purpose):
    """Validate the trusted pin. Never interpret the network bytes as instructions."""
    if (type(doc) is not dict or set(doc) != {"schema", "purpose", "target", "version", "files"}
            or type(doc["schema"]) is not int or doc["schema"] != 1
            or purpose not in ("fixture", "release") or doc["purpose"] != purpose
            or doc["target"] not in TARGETS or not isinstance(doc["version"], str)
            or not re.fullmatch(r"[0-9][a-z0-9.+-]{0,63}", doc["version"])
            or type(doc["files"]) is not list or not doc["files"]):
        raise ValueError("invalid release pin")
    names = set()
    for item in doc["files"]:
        if type(item) is not dict or set(item) != {"name", "component", "bytes", "sha256"}:
            raise ValueError("invalid artifact fields")
        name = item["name"]
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,159}", name)
                or name.endswith(".") or PureWindowsPath(name).is_reserved()
                or name.casefold() in names or type(item["bytes"]) is not int or item["bytes"] <= 0
                or not isinstance(item["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", item["sha256"])
                or not isinstance(item["component"], str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", item["component"])
                or "orca" in item["component"] or name.casefold().startswith("orca")):
            raise ValueError("invalid artifact pin")
        names.add(name.casefold())


def _verify(raw, signature, directory, public, pinned, purpose, executable):
    validate(pinned, purpose=purpose)
    if (raw != encode(pinned) or not 0 < len(signature) <= 8192
            or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", public)):
        raise ValueError("wrong document, signer or signature")
    ns = TEST_NS if purpose == "fixture" else RELEASE_NS
    with tempfile.TemporaryDirectory() as scratch:
        signers = Path(scratch) / "allowed"
        signers.write_bytes(f"{purpose} {public}\n".encode("ascii"))
        sig = Path(scratch) / "signature"
        sig.write_bytes(signature)
        try:
            subprocess.run([executable, "-Y", "verify", "-f", str(signers), "-I", purpose,
                            "-n", ns, "-s", str(sig)], input=raw,
                           capture_output=True, check=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("signature verification failed") from exc
    directory = Path(directory)
    try:
        _checked(directory, directory=True)
        if {p.name for p in directory.iterdir()} != {f["name"] for f in pinned["files"]}:
            raise ValueError("staged files do not match pin")
        for item in pinned["files"]:
            path = directory / item["name"]
            before = _checked(path, directory=False)
            if before.st_nlink != 1 or before.st_size != item["bytes"]:
                raise ValueError("bad file size or link")
            with path.open("rb") as stream:
                if not os.path.samestat(before, os.fstat(stream.fileno())):
                    raise ValueError("artifact replaced")
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = _checked(path, directory=False)
            if (digest != item["sha256"] or not os.path.samestat(before, after)
                    or before.st_mtime_ns != after.st_mtime_ns or after.st_size != before.st_size):
                raise ValueError("artifact changed")
    except OSError as exc:
        raise ValueError("cannot inspect staged files") from exc


def verify_fixture(*, raw, signature, directory, public, pinned):
    _verify(raw, signature, directory, public, pinned, "fixture", "ssh-keygen")


def verify_release(raw, signature, directory, target):
    if target not in RELEASES:
        raise ValueError("no approved release trust root or download pin")
    public, pinned, executable = RELEASES[target]
    if pinned["target"] != target or not Path(executable).is_absolute():
        raise ValueError("invalid trust policy")
    _verify(raw, signature, directory, public, pinned, "release", executable)
