"""Read-only PBS inspection. Only a registered desktop host supplies the peer."""
from copy import deepcopy
import re
from threading import Lock

from pbs_access import Access, ENTRY, Operation
from pbs_environment import required


MODES = ("quick", "refine", "fixed", "ecd")
FIELDS = {
    "arch": ("x86_64", "aarch64", "other"),
    "queue": ("route", "execution", "disabled", "unknown", "unsupported"),
    "route": ("matched", "mismatch", "unknown", "direct"),
    "scheduler": ("pbs", "torque", "unknown"),
    "storage": ("private", "visible", "missing", "unknown"),
    "scratch": ("visible", "missing", "unknown"),
    "publication": ("reserved", "exclusive", "unknown"),
}


def facts(mode, raw):
    """Only return allowlisted facts. Visibility is not a version or licence check."""
    if (type(raw) is not dict or set(raw) != set(FIELDS) | {
            "schema", "identity", "client", "python", "version", "mode", "available_gib", "tools", "optional"}
            or type(raw["schema"]) is not int or raw["schema"] != 1 or raw["mode"] != mode
            or raw["identity"] is not True or raw["client"] is not True
            or any(raw[k] not in values for k, values in FIELDS.items())
            or type(raw["python"]) is not str or not re.fullmatch(r"3\.[0-9]{1,2}\.[0-9]{1,3}",raw["python"])
            or type(raw["version"]) is not str or not re.fullmatch(r"unknown|[0-9]{1,3}(?:\.[0-9]{1,3}){1,3}",raw["version"])
            or type(raw["available_gib"]) is not int or not 0 <= raw["available_gib"] < 2**35
            or type(raw["tools"]) is not dict or set(raw["tools"]) != set(required(mode))
            or type(raw["optional"]) is not dict
            or set(raw["optional"]) != (set() if mode == "quick" else {"scipy"})
            or any(v not in ("visible", "missing", "unknown") for v in raw["optional"].values())
            or any(v not in ("visible", "missing", "unknown") for v in raw["tools"].values())):
        raise ValueError("Invalid PBS probe response")
    return dict(**{k:raw[k] for k in FIELDS}, python=raw["python"], mode=mode,
                available_gib=raw["available_gib"], node="pending", version=raw["version"],
                tools={k:raw["tools"][k] for k in required(mode)}, optional=raw["optional"].copy())


class Inspection:
    """One expiring check-only capability, separate from every project and writer."""
    def __init__(self, registration, clock, channel):
        self._clock, self._make = clock, channel
        self._access = Access(registration, "inspection", clock)
        self._channel = None
        self._lock = Lock()
        self._state = dict(step="connect", revision=0)

    def _clear(self, reason="offline"):
        self._access.disconnect(reason)
        self._channel = None
        self._state = dict(step=reason, revision=self._state["revision"] + 1)

    def _expire(self):
        if self._channel and self._access.view()["state"] != "connected":
            self._clear("expired")

    def view(self):
        with self._lock:
            self._expire()
            return deepcopy(self._state)

    def close(self):
        with self._lock:
            self._clear()

    def act(self, action, revision, *, guard=lambda: None):
        with self._lock:
            self._expire()
            if type(revision) is not int or self._state["revision"] != revision:
                raise ValueError("Expired PBS view")
            if type(action) is not str or action not in (("connect",) if not self._channel else (*MODES, "logout")):
                raise PermissionError("Unavailable read-only action")
            if action == "logout":
                self._clear()
                return deepcopy(self._state)
            try:
                guard()
                if action == "connect":
                    self._channel = self._make()
                    peer = self._access.connect(self._channel)
                    if peer["capabilities"] != ["check"] or peer["version"] or peer["shared"]:
                        raise PermissionError("Unexpected capabilities")
                    state = dict(step="connected")
                else:
                    reg = self._access.registration
                    self._access.authorize(Operation(reg.site, reg.owner, "inspection", ENTRY, "check",
                                                     action, self._channel.expires))
                    raw = self._channel.inspect(action)
                    state = dict(step="checked", facts=facts(action, raw), checked=self._clock())
                guard()
                if self._access.view()["state"] != "connected":
                    raise PermissionError("Expired session")
                self._state = dict(**state, revision=revision+1)
                return deepcopy(self._state)
            except Exception:
                self._clear()
                raise PermissionError("PBS inspection stopped. Verify the private registration and connection.") from None
