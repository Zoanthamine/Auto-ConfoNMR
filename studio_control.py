"""Process-local authority for a dedicated Studio loopback listener.

Only the trusted host can issue sessions or register resources. The HTTP
surface exposes metadata, verified reports, opt-in project setup and self-revocation.
"""
from ipaddress import ip_address
import re
import secrets
from threading import Lock
from time import monotonic

from studio_reports import RegisteredReport


_RESOURCE = re.compile(r"/api/resources/([0-9a-f]{32})")
_REPORT = re.compile(r"/api/reports/([0-9a-f]{32})(?:/files/([0-9a-f]{32}))?")
_BEARER = re.compile(r"Bearer ([0-9a-f]{64})")
_FORBIDDEN = (403, {"ok": False})
_UNKNOWN = (404, {"ok": False})
_WRITES = {"/api/sites/" + key for key in ("probe", "save", "clear")} | {
    "/api/projects/plan", "/api/projects/create"}
_PROJECT = re.compile(r"/api/projects/([0-9a-f]{32})")
_RUN_WRITE = re.compile(r"/api/(?:runs(?:/[0-9a-f]{32}/(?:cancel|retry|open|publish))?"
                        r"|reports/[0-9a-f]{32}/transfer)")
_RUN_READ = re.compile(r"/api/runs(?:/project/[0-9a-f]{32}|/key/[0-9a-f]{64}"
                       r"|/[0-9a-f]{32}(?:\?after=(?:0|[1-9][0-9]{0,17}))?)?")


class _WritesStopped(Exception):
    """An in-flight desktop request lost its write grant before a guarded step."""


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
    lengths = fields.get_all("Content-Length", [])
    if handler.command == "POST" and (handler.path in _WRITES or _RUN_WRITE.fullmatch(handler.path)):
        limit = (12 << 20 if handler.path.startswith("/api/projects/") else
                 512 << 10 if handler.path == "/api/runs" else 4096)
        return ("Transfer-Encoding" not in fields and "Content-Encoding" not in fields
                and fields.get_all("Content-Type") == ["application/json"]
                and len(lengths) == 1 and re.fullmatch("[1-9][0-9]{0,7}", lengths[0])
                and int(lengths[0]) <= limit)
    return ("Transfer-Encoding" not in fields
            and (lengths == ["0"] or (handler.command == "GET" and not lengths)))


class LocalControl:
    def __init__(self, origin):
        self._origin = origin
        self._sessions = {}
        self._resources = {}
        self._reports = {}
        self._projects = {}
        self._runs = {}
        self._local_tokens = {}
        self._lock = Lock()
        self._closed = False

    def issue(self, owner, *, ttl=900, environment=None):
        _check_owner(owner)
        if environment is not None and not callable(environment):
            raise ValueError("The desktop supplies a read-only catalogue")
        if type(ttl) is not int or not 1 <= ttl <= 900:
            raise ValueError("Expected a lifetime of 1 to 900 seconds")
        with self._lock:
            if self._closed:
                raise RuntimeError("Control service closed")
            now = monotonic()
            for key, pair in list(self._sessions.items()):
                if now >= pair[1]:
                    self._release(key)
            token = secrets.token_hex(32)
            self._sessions[token] = (owner, now + ttl, environment)
            return token

    def revoke(self, token):
        """The desktop discards its previous grant on navigation or close."""
        with self._lock:
            self._release(token)

    def _release(self, token):
        pair = self._sessions.pop(token, None)
        if pair and self._local_tokens.get(pair[0]) == token:
            panel = self._runs[pair[0]]
            panel.submit = panel.publish = False
            del self._local_tokens[pair[0]]

    def local_grants(self, owner, token, *, stop=False):
        """Desktop only. Keep the mounted query/cancel ports and their ledger."""
        with self._lock:
            pair = self._sessions.get(token)
            if (not pair or pair[0] != owner or monotonic() >= pair[1]
                    or self._local_tokens.get(owner) != token):
                return None
            panel = self._runs[owner]
            if stop:
                panel.submit = panel.publish = False
            return dict(submit=panel.submit, publish=panel.publish)

    def enable_projects(self, owner, projects):
        """Opt in only for a host-selected principal and set of trusted sites."""
        from site_service import Projects
        _check_owner(owner)
        with self._lock:
            if self._closed or owner in self._projects or not isinstance(projects, Projects):
                raise ValueError("Cannot enable project setup")
            self._projects[owner] = projects

    def enable_runs(self, owner, engines, *, submit=False, publish=False):
        """Install host factories independently of project creation. No browser switch."""
        from studio_runs import Runs
        _check_owner(owner)
        with self._lock:
            if self._closed or owner in self._runs or owner not in self._projects:
                raise ValueError("Cannot enable job history")
            self._runs[owner] = Runs(self._projects[owner], engines, submit, publish,
                                     lambda report: self._register(owner, "report", report))

    def desktop_guard(self, owner, token):
        with self._lock:
            pair = self._sessions.get(token)
            if self._closed or not pair or pair[0] != owner or monotonic() >= pair[1]:
                raise PermissionError("expired")

    def mount_local(self, owner, token, projects, engines, *, submit, publish, verify):
        """Only the trusted desktop can replace the current window's local site."""
        from studio_runs import Runs
        panel = Runs(projects, engines, submit, publish,
                     lambda report: self._register(owner, "report", report), verify=verify)
        with self._lock:
            pair = self._sessions.get(token)
            if self._closed or not pair or pair[0] != owner or monotonic() >= pair[1]:
                raise PermissionError("expired")
            self._projects[owner] = projects
            self._runs[owner] = panel
            self._local_tokens[owner] = token

    def enable_receipts(self, owner, reader, request, *, groups=None):
        """Alternative to job control. A read-only port has no mutation handler."""
        from studio_task_view import Receipts
        _check_owner(owner)
        panel = Receipts(owner, reader, request, groups if groups is not None else {})
        with self._lock:
            if self._closed or owner in self._runs:
                raise ValueError("Cannot enable receipt history")
            self._runs[owner] = panel

    def register(self, owner, kind):
        _check_owner(owner)
        if kind not in ("site", "project", "run", "report"):
            raise ValueError("Unknown resource kind")
        return self._register(owner, kind)

    def register_report(self, owner, project, sample, *, authority="pbs"):
        """Trusted host only. Verify and pin one published sample outside the session lock."""
        _check_owner(owner)
        return self._register(owner, "report", RegisteredReport(project, sample, authority=authority))

    def _register(self, owner, kind, report=None):
        with self._lock:
            if self._closed:
                raise RuntimeError("Control service closed")
            rid = secrets.token_hex(16)
            self._resources[rid] = (owner, kind)
            if report is not None:
                self._reports[rid] = report
            return rid

    def close(self):
        with self._lock:
            self._closed = True
            self._sessions.clear()
            self._resources.clear()
            self._reports.clear()
            self._projects.clear()
            self._runs.clear()
            self._local_tokens.clear()

    def _project_request(self, handler, projects, session, token):
        # Recheck after waiting for the body, site probes and any other requester.
        writing = (handler.command == "POST" and _RUN_WRITE.fullmatch(handler.path)
                   and not handler.path.endswith(("/open", "/cancel"))
                   and getattr(projects, "verify", None) is not None
                   and (projects.submit or projects.publish))

        def guard(*, completed=False):
            with self._lock:
                if self._sessions.get(token) != session or monotonic() >= session[1]:
                    raise PermissionError
                if projects not in (self._projects.get(session[0]), self._runs.get(session[0])):
                    raise PermissionError
                if writing and not completed and not (projects.submit or projects.publish):
                    raise _WritesStopped
        try:
            raw = None
            if handler.command == "POST":
                size = int(handler.headers["Content-Length"])
                handler.body_consumed = True
                raw = handler.rfile.read(size)
                if len(raw) != size:
                    return _FORBIDDEN
            guard()
            result = projects.handle(handler.path, raw, session[0], token, guard)
            # Preserve a returned receipt (or the original unknown outcome) if
            # the desktop stopped writes while a dispatched action was in flight.
            guard(completed=True)
            return result
        except _WritesStopped:
            return 409, {"error": "conflict"}
        except PermissionError:
            return _FORBIDDEN
        except OSError:
            return 400, {"error": "unavailable"}

    def handle(self, handler):
        if not _admitted(handler, self._origin):
            return _FORBIDDEN
        method, path = handler.command, handler.path
        if method == "GET" and path == "/":
            return 200, {"service": "Studio local control"}
        if method == "GET" and path == "/viewer":
            return 200, None  # Static shell. No credentials or data.
        if method == "GET" and path == "/wizard":
            from studio_wizard import WIZARD
            return 200, WIZARD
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
                self._release(token)
                return 200, {"ok": True}
            resource = _RESOURCE.fullmatch(path)
            if method == "GET" and resource:
                rid = resource[1]
                entry = self._resources.get(rid)
                if entry and entry[0] == session[0]:
                    return 200, {"id": rid, "kind": entry[1]}
            setup = ((method == "POST" and path in _WRITES)
                     or (method == "GET" and (path == "/api/sites" or _PROJECT.fullmatch(path))))
            runs = ((method == "POST" and _RUN_WRITE.fullmatch(path))
                    or (method == "GET" and _RUN_READ.fullmatch(path)))
            environment = method == "GET" and path == "/api/environment"
            if environment:
                if session[2] is None:
                    return _UNKNOWN
                owner = session[0]
                projects, tasks = owner in self._projects, owner in self._runs
            elif setup or runs:
                projects = (self._runs if runs else self._projects).get(session[0])
                if projects is None:
                    return _UNKNOWN
            else:
                route = _REPORT.fullmatch(path)
                if method != "GET" or not route:
                    return _UNKNOWN
                rid, key = route.groups()
                report = self._reports.get(rid)
                if report is None or self._resources[rid][0] != session[0]:
                    return _UNKNOWN
        if environment:
            try:
                result = dict(session[2](), projects=projects, tasks=tasks)
            except (OSError, ValueError, RuntimeError):
                return 503, {"error": "unavailable"}
            with self._lock:
                if self._sessions.get(token) != session or monotonic() >= session[1]:
                    return _FORBIDDEN
            return 200, result
        if setup or runs:
            return self._project_request(handler, projects, session, token)
        try:
            result = report.preview() if key is None else report.download(key)
        except (KeyError, ValueError, OSError):
            return _UNKNOWN
        with self._lock:
            if self._sessions.get(token) != session or monotonic() >= session[1]:
                return _FORBIDDEN
            return 200, result
