"""Closed, single-request target protocol, inside the approved compute interpreter."""
import json
import os
from pathlib import Path
import sys

if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import local_compute
import local_maintenance
import local_provision as sites
import personal_site


def dispatch(action, payload):
    root = sites.linux_home()/".local/share/Auto-ConfoNMR/compute"
    compute = local_compute.Compute(root, None, payload["pin"], mode=payload["mode"],
                                    external_xtb=payload["external_xtb"])
    if action == "history":
        return sites.history(compute.inspect(), payload["record"])
    if action == "maintain":
        if "confirmation" not in payload:
            return local_maintenance.plan(compute, payload["operation"], previous_pin=payload.get("previous_pin"))
        return local_maintenance.apply(compute, payload["operation"], payload["confirmation"],
                                       confirmed=payload["confirmed"], previous_pin=payload.get("previous_pin"))
    runtime = compute.inspect()
    if "host_limits" in payload:
        runtime["host_limits"] = payload["host_limits"]
    if action == "inspect":
        return runtime
    refinement = None
    if runtime["mode"].endswith("refine"):
        from local_refine import inspect_refine
        refinement = inspect_refine()
    if action == "plan":
        return sites.proposed(runtime, refinement)
    if action == "apply":
        with local_compute._lock(root):
            if compute.inspect()["fingerprint"] != runtime["fingerprint"]:
                raise ValueError("activation_changed")
            return sites.apply_plan(runtime, refinement, payload["plan"], confirmed=payload["confirmed"])
    if action in ("verify", "water"):
        if action == "water":
            with local_compute._lock(root):
                plan = sites.verify(compute.inspect() | {"host_limits":runtime.get("host_limits")},
                                    refinement, payload["record"])
                return sites.water(plan, confirmed=payload["confirmed"])
        return sites.verify(runtime, refinement, payload["record"])
    raise ValueError("action")


def main():
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode or len(sys.argv) != 1:
        raise ValueError("isolation")
    os.umask(0o077)
    raw = sys.stdin.buffer.read(131073)
    if len(raw) > 131072:
        raise ValueError("size")
    data = json.loads(raw.decode(), object_pairs_hook=personal_site._unique_fields,
                      parse_constant=personal_site._invalid)
    if data.keys() != {"action", "payload"} or type(data["payload"]) is not dict:
        raise ValueError("request")
    try:
        reply = dispatch(**data)
    except (ValueError, OSError, RuntimeError) as exc:
        code = getattr(exc, "code", str(exc))
        reply = dict(blocked=code if isinstance(code, str) and code.isidentifier()
                     and len(code) <= 64 else "target_check")
    sys.stdout.buffer.write(json.dumps(reply, allow_nan=False).encode())


if __name__ == "__main__":
    main()
