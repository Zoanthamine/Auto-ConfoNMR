"""Reversible removal of the active registration. Never traverse or purge user data."""
import os

import local_compute as package
from local_provision import pool_state
from site_probes import fingerprint


KEEP = ["versions", "cache", "ORCA", "licenses", "archives", "profiles", "ledger",
        "projects", "reports", "WSL", "system"]


def plan(compute, operation, *, previous_pin=None):
    if operation not in ("rollback", "uninstall"):
        raise ValueError("operation")
    scope, active = compute._state()
    if not active or not compute._matches(active):
        raise ValueError("activation_changed")
    previous = None
    if operation == "rollback":
        previous = compute._previous(scope, active)
        if previous["pin"] not in (compute.pin, previous_pin):
            raise ValueError("no_previous")
        old = package.Compute(compute.root, None, previous["pin"], mode=previous["mode"],
                              external_xtb=previous["external_xtb"])
        old.inspect(version=previous["version"])
    pool = pool_state()
    if pool["active"]:
        raise ValueError("active_work")
    state = dict(operation=operation, scope=scope, active=active, previous=previous, pool=pool,
                 keep=KEEP, remove=["active.json"], delete_user_files=False)
    removed = compute._removed()
    if removed:
        state["removed"] = removed
    return dict(state, confirmation=fingerprint(state))


def apply(compute, operation, confirmation, *, confirmed, previous_pin=None):
    if confirmed is not True:
        raise PermissionError("confirmation")
    with package._lock(compute.root):
        view = plan(compute, operation, previous_pin=previous_pin)
        if view["confirmation"] != confirmation:
            raise ValueError("activation_changed")
        # The journal and the previous pointer survive even if power fails here.
        # A rollback is a single atomic replace. Reinstall can reuse the immutable tree.
        if operation == "rollback":
            compute._finish_previous(view["scope"], view["active"])
        latest = pool_state()
        if latest["active"]:
            raise ValueError("active_work")
        if (latest != view["pool"] or compute._state() != (view["scope"], view["active"])
                or compute._removed() != view.get("removed")):
            raise ValueError("activation_changed")
        if operation == "rollback":
            package._atomic(compute.active, view["previous"])
        elif "removed" in view:
            # The prior receipt is already preserved byte for byte in the journal.
            os.replace(compute.active, compute.root/"removed.json")
            package._sync(compute.root)
        else:
            package._publish(compute.active, compute.root/"removed.json")
        return dict(state=operation, active=compute.versions()["active"], keep=KEEP)
