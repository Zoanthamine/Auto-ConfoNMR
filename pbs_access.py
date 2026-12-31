"""Desktop-side PBS handshake and operation policy. No live transport binding.

The desktop injects an authenticated channel, a reviewed registration and its
clock. Neither an imported project nor an HTTP request is a source for these.
The public view is only a receipt. It cannot restore the channel.
"""
from dataclasses import dataclass
from hashlib import sha256
import re


OPERATIONS = frozenset(("check", "prepare", "create", "submit", "status", "cancel",
                        "publish", "transfer"))
ENTRY = "pbs-entry-v1"


def identifier(text):
    if type(text) is not str or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", text):
        raise ValueError("Invalid PBS reference")
    return text


@dataclass(frozen=True)
class Registration:
    site: str
    owner: str
    pins: tuple[str, ...]  # In order, including any trusted intermediate.
    source: str
    require_mfa: bool = True
    entry_digest: str | None = None

    def __post_init__(self):
        for field in (self.site, self.owner, self.source):
            identifier(field)
        if (type(self.pins) is not tuple or not self.pins or type(self.require_mfa) is not bool
                or (self.entry_digest is not None and not re.fullmatch(r"[0-9a-f]{64}", self.entry_digest))
                or any(type(pin) is not str or not re.fullmatch(r"[0-9a-f]{64}", pin)
                       for pin in self.pins)):
            raise ValueError("Missing trusted PBS fingerprints")


@dataclass(frozen=True)
class Storage:
    private: bool
    scratch: bool
    same_volume: bool
    rename: bool
    lock: bool
    executable: bool
    node_visible: bool
    available: int
    private_reserved: bool = False

    def safe(self):
        # An independently reviewed private mkdir/link publication is an
        # alternative only when the host explicitly attests that capability.
        publication = ((self.rename is True and self.private_reserved is False)
                       or (self.rename is False and self.private_reserved is True))
        return (all(flag is True for flag in (self.private, self.scratch, self.same_volume,
                                              publication, self.lock, self.executable, self.node_visible))
                and type(self.available) is int and self.available > 0)


@dataclass(frozen=True)
class Handshake:
    site: str
    owner: str
    pins: tuple[str, ...]
    mfa: bool
    agent_forwarded: bool
    expires: int
    scheduler: str
    client: bool
    versions: tuple[str, ...]
    grants: frozenset[str]
    storage: Storage


@dataclass(frozen=True)
class Operation:
    site: str
    owner: str
    project: str
    version: str
    action: str
    request: str
    expires: int


class Access:
    """Bind one project to one identity. Verify session continuity on every call."""

    def __init__(self, registration, project, clock):
        self.registration = registration
        self.project = identifier(project)
        self._clock = clock
        self._channel = self._peer = None
        self._last = None
        self._reason = "offline"

    def view(self):
        reg = self.registration
        peer = self._peer
        if peer and self._clock() >= peer.expires:
            return self.disconnect("expired")
        return dict(site=reg.site, owner=reg.owner, project=self.project,
                    source=reg.source, fingerprints=list(reg.pins), last_confirmed=self._last,
                    state=self._reason, version=ENTRY if peer and ENTRY in peer.versions else None,
                    shared=bool(peer and peer.storage.safe()),
                    capabilities=sorted(peer.grants) if peer else [])

    def disconnect(self, reason="logout"):
        channel = self._channel
        self._channel = self._peer = None
        self._reason = reason if reason in ("logout", "sleep", "offline", "expired") else "offline"
        if channel is not None:
            channel.close()
        return self.view()

    def _verify(self, peer):
        reg = self.registration
        if (type(peer) is not Handshake or peer.site != reg.site or peer.owner != reg.owner
                or peer.pins != reg.pins or peer.agent_forwarded is not False
                or (reg.require_mfa and peer.mfa is not True)
                or peer.scheduler != "pbs" or peer.client is not True
                or type(peer.versions) is not tuple or type(peer.storage) is not Storage
                or type(peer.grants) is not frozenset or not peer.grants <= OPERATIONS
                or "check" not in peer.grants):
            raise PermissionError("Verify PBS identity, login factors and capabilities")
        if type(peer.expires) is not int or self._clock() >= peer.expires:
            self.disconnect("expired")
            raise PermissionError("Renew the PBS session")

    def connect(self, channel):
        self.disconnect("offline")
        self._channel = channel
        try:
            peer = channel.handshake()
            self._verify(peer)
        except Exception:
            self.disconnect("offline")
            raise PermissionError("PBS handshake failed") from None
        self._peer = peer
        self._last = self._clock()
        self._reason = "connected"
        return self.view()

    def _current(self):
        if self._channel is None:
            raise PermissionError("Reconnect to the original PBS account")
        try:
            peer = self._channel.handshake()
            self._verify(peer)
            if peer != self._peer:
                raise PermissionError("Recheck PBS identity or changed capabilities")
        except Exception:
            if self._channel is not None:
                self.disconnect("offline")
            raise PermissionError("Reconnect to the original PBS account") from None
        self._last = self._clock()
        return peer

    def authorize(self, operation):
        """Only a scope check. Each write still requires its own confirmed plan."""
        peer = self._current()
        if (type(operation) is not Operation or operation.site != peer.site
                or operation.owner != peer.owner or operation.project != self.project
                or operation.version != ENTRY or operation.action not in peer.grants
                or type(operation.expires) is not int
                or not self._clock() < operation.expires <= peer.expires):
            raise PermissionError("Operation is outside the registered PBS scope")
        identifier(operation.request)
        if operation.action not in ("check", "prepare") and ENTRY not in peer.versions:
            raise PermissionError("Prepare a reviewed PBS entry first")
        if operation.action in ("create", "submit", "publish") and not peer.storage.safe():
            raise PermissionError("Verify shared project and scratch storage first")
        return dict(action=operation.action, request=operation.request, checked=self._last)

    def bootstrap(self, operation, artifact, *, confirmed=False):
        """Only pre-approved entry bytes may be staged in a private version slot."""
        self.authorize(operation)
        if operation.action != "prepare":
            raise PermissionError("Entry preparation not granted")
        peer = self._peer
        size = len(artifact)
        if type(artifact) is not bytes or not size or sha256(artifact).hexdigest() != self.registration.entry_digest:
            raise ValueError("Unreviewed bootstrap")
        reuse = ENTRY in peer.versions
        result = dict(version=ENTRY, destination="private/entries/" + ENTRY, reuse=reuse,
                      bytes=0 if reuse else size, permission="owner-only", installed=False)
        if confirmed is True and not reuse:
            if (peer.storage.private is not True or type(peer.storage.available) is not int
                    or peer.storage.available < size):
                raise PermissionError("Insufficient private space")
            self._channel.install_entry(ENTRY, artifact)
            self.disconnect("offline")  # New capabilities require a fresh handshake.
            result["installed"] = True
        return result
