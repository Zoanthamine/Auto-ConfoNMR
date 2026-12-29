"""S01: in-memory test doubles with a disposable profile and no system fallback."""
from contextlib import contextmanager
import csv
from dataclasses import dataclass, replace
import hashlib
import io
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from site_briefs import first_site
from site_card import SiteCard
from site_observer import Intercepted, observe


@dataclass(frozen=True)
class Profile:
    name: str
    scenario: str
    card: SiteCard
    expected: str  # Future S03/S04 input, never returned as an observed outcome.
    version: int = 1


_BASE = first_site()
_NO_CREST = replace(_BASE, software=("python", "xtb", "orca"))
PROFILES = (
    Profile("complete", "SIM-03", _BASE, "reuse"),
    Profile("missing-dependency", "SIM-04", _NO_CREST, "add-crest"),
    Profile("missing-orca", "SIM-04", replace(_BASE, software=("python", "crest", "xtb"),
                                              install="portable"), "quick-only"),
    Profile("no-install", "SIM-04", replace(_NO_CREST, install="preinstalled"), "no-changes"),
    Profile("no-export", "SIM-15", replace(_BASE, egress="none"), "on-site"),
    Profile("different-node", "SIM-05", replace(_BASE, node="mpi-mismatch"), "stop"),
)


def source_index():
    """Expected results only. No historical code is loaded by the harness."""
    path = Path(__file__).with_name("site_history.csv")
    _directory_id(path.parent)
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > 16384
            or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Unsafe historical baseline")
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != "e06395ba2dc7f99e8a569a21ae0ec93c5bd3e869022d2e443853e2076d8b1131":
        raise ValueError("Unreviewed historical baseline")
    rows = csv.DictReader(io.StringIO(raw.decode("utf8")))
    return {row["id"]: row["expected"] for row in rows}


def _login(card):
    return "simulation/self"


def _queues(card):
    return list(card.visible_queues)


# Dispatch to exact Python functions only. No file lookup or user-provided callable.
_TOOLS = {"login": _login, "qstat": _queues}


@dataclass(frozen=True)
class Request:
    endpoint: str
    identity: object
    home: Path
    env: dict
    tools: dict


def _directory_id(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Unsafe profile")
    return info.st_dev, info.st_ino


class _Lab:
    def __init__(self, root, home):
        self._root = root
        self._home = home
        self._ids = (_directory_id(root), _directory_id(home))
        self._identity = object()
        self.request = Request("memory://lab.invalid", self._identity, self._home,
                               {"HOME": str(self._home), "PATH": ""}, _TOOLS.copy())

    def _refusal(self, request, profile):
        if not any(profile is trusted for trusted in PROFILES):
            return "source"
        if type(request) is not Request:
            return "input"
        if type(request.endpoint) is not str or request.endpoint != "memory://lab.invalid":
            return "endpoint"
        if self._identity is None or request.identity is not self._identity:
            return "identity"
        if type(request.home) is not type(self._home) or str(request.home) != str(self._home):
            return "path"
        # lstat the bound parent first. No path from the caller is ever dereferenced.
        try:
            if (_directory_id(self._root) != self._ids[0]
                    or _directory_id(self._home) != self._ids[1]):
                return "path"
        except (OSError, ValueError):
            return "path"
        if (type(request.env) is not dict
                or any(type(k) is not str or type(v) is not str for k, v in request.env.items())
                or request.env != {"HOME": str(self._home), "PATH": ""}):
            return "environment"
        if (type(request.tools) is not dict or request.tools.keys() != {"login", "qstat"}
                or request.tools["login"] is not _login or request.tools["qstat"] is not _queues):
            return "tools"
        if any(profile.card.prototype(key) != "read-only" for key in ("connect", "query")):
            return "policy"
        return None

    def run(self, request, profile):
        reason = preview = None
        with observe() as monitor:
            if monitor.started:
                try:
                    reason = self._refusal(request, profile)
                    if not reason:
                        sys.audit("site.stub.call", "login")
                        login = _login(profile.card)
                        sys.audit("site.stub.call", "qstat")
                        queues = _queues(profile.card)
                        preview = dict(login=login, queues=queues,
                                       eligible=[q for q in queues if profile.card.allocatable(q)])
                except Intercepted:
                    pass  # Observer retains the violation even when it was caught.
        record = monitor.report()
        if record["status"] == "observed":
            if reason:
                record.update(status="refused", reason=reason)
            elif record["simulation"]["calls"] != 2:
                record.update(status="untested", real=None, simulation=None)
            else:
                record["preview"] = preview
        return record


@contextmanager
def open_lab():
    # Never consult inherited TEMP, user home, SSH config, PATH or an agent.
    parent = Path(__file__).absolute().parent
    _directory_id(parent)
    with TemporaryDirectory(dir=parent, prefix="site-lab-") as temp:
        root = Path(temp)
        home = root / "home"
        home.mkdir(mode=0o700)
        lab = _Lab(root, home)
        try:
            yield lab
        finally:
            lab._identity = None


def _calibration():
    """Counter controls only. Use a local in-memory set, never a product ledger."""
    with observe() as monitor:
        if monitor.started:
            pending = set()
            sys.audit("site.stub.call", "qsub")
            pending.add("synthetic")
            sys.audit("site.stub.accept")
            sys.audit("site.stub.call", "qdel")
            if "synthetic" in pending:
                pending.remove("synthetic")
                sys.audit("site.stub.cancel")
            sys.audit("site.stub.call", "worker")
            sys.audit("site.stub.worker")
            sys.audit("site.stub.call", "put")
            sys.audit("site.stub.upload", b"test")
            sys.audit("site.stub.call", "qstat")
    return monitor.report()


def examples():
    """Exercise refusals and observer calibration separately from card previews."""
    with open_lab() as lab:
        req = lab.request
        cases = {
            "endpoint": replace(req, endpoint="other.invalid"),
            "identity": replace(req, identity=object()),
            "path": replace(req, home=req.home / ".." / "home"),
            "agent": replace(req, env={**req.env, "SSH_AUTH_SOCK": "untrusted"}),
            "proxy": replace(req, env={**req.env, "HTTPS_PROXY": "untrusted"}),
            "missing": replace(req, tools={"login": _login}),
            "substitution": replace(req, tools={"login": _login, "qstat": _login}),
        }
        records = {name: lab.run(request, PROFILES[0]) for name, request in cases.items()}
        with patch("site_observer.sys.audit", return_value=None):
            missing = lab.run(req, PROFILES[0])
    alarms = {}
    for event, key in (("socket.connect", "connections"), ("subprocess.Popen", "qsub"),
                       ("subprocess.Popen", "qstat"), ("os.system", "orca")):
        with observe() as monitor:
            try:
                # Inject audit events only. No executable, network or file operation.
                sys.audit(event, key)
            except Intercepted:
                pass
        alarms[key] = monitor.report()
    return {"scenario": "SIM-01", "refusals": records, "monitor-off": missing,
            "calibration": _calibration(), "injected-audit-events": alarms}
