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
        previous = package._pointer(compute.root/"previous.json")
        if (previous == active or previous["pin"] not in (compute.pin, previous_pin)
                or compute._record(previous["version"]) != previous):
            raise ValueError("no_previous")
        old = package.Compute(compute.root, None, previous["pin"], mode=previous["mode"],
                              external_xtb=previous["external_xtb"])
        old.inspect(version=previous["version"])
    pool = pool_state()
    if pool["active"]:
        raise ValueError("active_work")
    state = dict(operation=operation, scope=scope, active=active, previous=previous, pool=pool,
                 keep=KEEP, remove=["active.json"], delete_user_files=False)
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
            package._atomic(compute.active, view["previous"])
        else:
            os.replace(compute.active, compute.root/"removed.json")
            package._sync(compute.root)
        return dict(state=operation, active=compute.versions()["active"], keep=KEEP)
