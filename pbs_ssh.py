"""One-shot OpenSSH transport for a single pinned, key-only Linux PBS login.

The trusted desktop, never a workbench document, owns the registration. No
interactive prompts, ambient SSH profiles, forwarding or remote write methods.
"""
import base64
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from pbs_access import Handshake, Registration, Storage
from pbs_environment import required
from pbs_inspection import MODES


def _unique(items):
    data = dict(items)
    if len(items) != len(data):
        raise ValueError("Ambiguous PBS record")
    return data


def _ssh(name):
    if os.name == "nt":
        return str(Path(os.environ["SystemRoot"]) / "System32/OpenSSH" / (name + ".exe"))
    return "/usr/bin/" + name


def _relative(value):
    return (type(value) is str and 0 < len(value) <= 400 and all(
        part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.+-]+",part)
        for part in value.split("/")))


@dataclass(frozen=True, repr=False)
class Profile:
    host: str
    port: int
    user: str
    identity: Path
    known_hosts: Path
    pin: str
    python: str            # reviewed interpreter relative to the remote home
    installation: str      # reviewed source tree relative to the remote home
    server: str = ""

    def __post_init__(self):
        if (type(self.port) is not int or not 1 <= self.port <= 65535
                or not all(type(v) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}",v)
                           for v in (self.host, self.user, self.server or "default"))
                or type(self.server) is not str or not _relative(self.python)
                or not re.fullmatch(r"python(?:3(?:\.12)?)?", self.python.split("/")[-1])
                or not _relative(self.installation) or not re.fullmatch(r"[0-9a-f]{64}",self.pin)
                or any(not isinstance(p, Path) or not p.is_absolute()
                       or any(c in str(p) for c in '\r\n\0"%$') for p in (self.identity,self.known_hosts))):
            raise ValueError("Invalid private PBS registration")

    def site_tag(self):
        target = [self.pin, self.host, self.port, self.user, self.installation, self.server]
        return sha256(json.dumps(target, separators=(",", ":")).encode("utf8")).hexdigest()[:12]

    def registration(self):
        return Registration("registered", self.user, (self.pin,), "pinned-openssh", require_mfa=False)

    @classmethod
    def load(cls, raw):
        try:
            if len(raw) > 8192:
                raise ValueError
            data = json.loads(raw, object_pairs_hook=_unique)
            for name in ("identity", "known_hosts"):
                data[name] = Path(data[name])
            return cls(**data)
        except (TypeError, KeyError, ValueError, RecursionError):
            raise ValueError("Review private PBS registration") from None


def _registered_key(profile):
    for path in (profile.identity,profile.known_hosts):
        if not path.is_file() or path.is_symlink() or path.resolve(strict=True) != path:
            raise PermissionError("Missing trusted SSH files")
    endpoint = profile.host if profile.port == 22 else f"[{profile.host}]:{profile.port}"
    found = subprocess.run([_ssh("ssh-keygen"), "-F", endpoint, "-f", str(profile.known_hosts)],
                           capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
    if found.returncode or found.stderr or len(found.stdout) > 65536:
        raise PermissionError("Missing pinned host")
    approved = []
    for line in found.stdout.splitlines():
        if not line or line.startswith(b"#"):
            continue
        fields = line.split()
        if len(fields) < 3 or fields[0].startswith(b"@"):
            raise PermissionError("Unsupported host record")
        algo, key = fields[1:3]
        if (algo in (b"ssh-ed25519", b"ecdsa-sha2-nistp256", b"ssh-rsa")
                and sha256(base64.b64decode(key, validate=True)).hexdigest() == profile.pin):
            approved.append(b"pbs-approved " + algo + b" " + key + b"\n")
    if len(approved) != 1:
        raise PermissionError("Ambiguous or changed host key")
    return approved[0]


def _argv(profile, known):
    # Keep all registration data out of the remote command except the validated
    # home-relative interpreter name. No login configuration or remote shell API.
    if any(c in known.as_posix() for c in '\r\n\0"%$'):
        raise ValueError("Unsafe host key directory")
    opts = ("BatchMode=yes", "StrictHostKeyChecking=yes", "HostKeyAlias=pbs-approved",
            'UserKnownHostsFile="' + known.as_posix() + '"', "GlobalKnownHostsFile=none",
            "UpdateHostKeys=no", "IdentitiesOnly=yes", "IdentityAgent=none",
            "PreferredAuthentications=publickey", "ClearAllForwardings=yes",
            "ControlMaster=no", "ControlPath=none", "ConnectTimeout=10",
            "ConnectionAttempts=1", "PermitLocalCommand=no", "ForwardAgent=no")
    return [_ssh("ssh"), "-T", "-a", "-x", "-F", "none",
            *(arg for opt in opts for arg in ("-o",opt)), "-p", str(profile.port),
            "-i", str(profile.identity), "-l", profile.user, profile.host,
            'exec "$HOME"/' + profile.python + ' -IBS -']


def _payload(profile, mode):
    if mode not in ("identity", *MODES):
        raise PermissionError("Unregistered inspection")
    args = dict(mode=mode, account=sha256(profile.user.encode()).hexdigest(),
                installation=profile.installation, server=profile.server,
                tools=[] if mode == "identity" else list(required(mode)))
    program = Path(__file__).with_name("pbs_probe.py").read_text(encoding="utf8")
    return (program + "\nmain(" + repr(args) + ")\n").encode("utf8")


def inspect_site(profile, mode):
    """Launch only the bundled reader. No arbitrary command, file or transfer."""
    program = _payload(profile,mode)
    key = _registered_key(profile)
    with tempfile.TemporaryDirectory(prefix="confonmr-key-") as tmp:
        known = Path(tmp) / "pinned"
        with known.open("xb") as stream:
            stream.write(key)
        reply = subprocess.run(_argv(profile,known), input=program, capture_output=True,
                               timeout=35, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if reply.returncode or reply.stderr or not 0 < len(reply.stdout) <= 16384:
        raise ConnectionError("Cannot verify PBS login or response")
    return json.loads(reply.stdout,object_pairs_hook=_unique)


class ReadChannel:
    """Every probe gets a new pinned login, including a fresh account check."""
    def __init__(self, read, registration, expires):
        self.expires = expires
        self._read = read
        self._reg = registration
        self._connected = False

    def handshake(self):
        if not self._read or self._reg.require_mfa:
            raise PermissionError("Closed PBS channel")
        if not self._connected:
            raw = self._read("identity")
            if (type(raw) is not dict or raw.keys() != {"schema","identity","client"}
                    or type(raw["schema"]) is not int or raw["schema"] != 1
                    or raw["identity"] is not True or raw["client"] is not True):
                raise PermissionError("Wrong user or PBS client unavailable")
            self._connected = True
        return Handshake(self._reg.site,self._reg.owner,self._reg.pins,False,False,
                         self.expires,"pbs",True,(),frozenset({"check"}),
                         Storage(False,False,False,False,False,False,False,0))

    def inspect(self, mode):
        if not self._read or not self._connected or mode not in MODES:
            raise PermissionError("No live PBS check capability")
        return self._read(mode)

    def close(self):
        self._read = None
        self._connected = False
