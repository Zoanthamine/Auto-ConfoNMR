"""Process-local authority for a dedicated Studio loopback listener.

Only the trusted host can issue sessions or register resources. The HTTP
surface exposes metadata and self-revocation, never a command dispatcher.
"""
from ipaddress import ip_address
import re
import secrets
from threading import Lock
from time import monotonic


_RESOURCE = re.compile(r"/api/resources/([0-9a-f]{32})")
_BEARER = re.compile(r"Bearer ([0-9a-f]{64})")
_FORBIDDEN = (403, {"ok": False})
_UNKNOWN = (404, {"ok": False})


def _check_owner(owner):
    if not isinstance(owner, str) or not owner or owner.strip() != owner:
        raise ValueError("Expected a stable owner from the local host")


def _admitted(handler, origin):
    # Check both the socket and the canonical authority. An allowed modelling
    # origin, a loopback alias or a proxy header cannot substitute for either.
    fields = handler.headers
    authority = origin.removeprefix("http://")
    local = handler.connection.getsockname()
    if (local[:2] != handler.server.server_address[:2]
            or not ip_address(local[0]).is_loopback
            or not ip_address(handler.client_address[0]).is_loopback
            or fields.defects or fields.get_all("Host") != [authority]):
        return False
    origins = fields.get_all("Origin", [])
    if (origins or handler.command == "POST") and origins != [origin]:
        return False
    # There are no body-bearing control operations yet.
    lengths = fields.get_all("Content-Length", [])
    return ("Transfer-Encoding" not in fields
            and (lengths == ["0"] or (handler.command == "GET" and not lengths)))


class LocalControl:
    def __init__(self, origin):
        self._origin = origin
        self._sessions = {}
        self._resources = {}
        self._lock = Lock()
        self._closed = False

    def issue(self, owner, *, ttl=900):
        _check_owner(owner)
        if type(ttl) is not int or not 1 <= ttl <= 900:
            raise ValueError("Expected a lifetime of 1 to 900 seconds")
        with self._lock:
            if self._closed:
                raise RuntimeError("Control service closed")
            now = monotonic()
            self._sessions = {key: pair for key, pair in self._sessions.items() if now < pair[1]}
            token = secrets.token_hex(32)
            self._sessions[token] = (owner, now + ttl)
            return token

    def register(self, owner, kind):
        _check_owner(owner)
        if kind not in ("site", "project", "run", "report"):
            raise ValueError("Unknown resource kind")
        with self._lock:
            if self._closed:
                raise RuntimeError("Control service closed")
            rid = secrets.token_hex(16)
            self._resources[rid] = (owner, kind)
            return rid

    def close(self):
        with self._lock:
            self._closed = True
            self._sessions.clear()
            self._resources.clear()

    def handle(self, handler):
        if not _admitted(handler, self._origin):
            return _FORBIDDEN
        method, path = handler.command, handler.path
        if method == "GET" and path == "/":
            return 200, {"service": "Studio local control"}
        auth = handler.headers.get_all("Authorization", [])
        match = _BEARER.fullmatch(auth[0]) if len(auth) == 1 else None
        if not match:
            return _FORBIDDEN
        token = match[1]
        # Serialize expiry, lookup and revocation. Never hold this lock across
        # request-body reads, sending a response, or any external work.
        with self._lock:
            session = self._sessions.get(token)
            if session is None or monotonic() >= session[1]:
                return _FORBIDDEN
            if method == "POST" and path == "/api/session/revoke":
                del self._sessions[token]
                return 200, {"ok": True}
            resource = _RESOURCE.fullmatch(path)
            if method == "GET" and resource:
                rid = resource[1]
                entry = self._resources.get(rid)
                if entry and entry[0] == session[0]:
                    return 200, {"id": rid, "kind": entry[1]}
            return _UNKNOWN
