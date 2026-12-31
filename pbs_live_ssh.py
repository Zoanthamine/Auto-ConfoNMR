"""Pinned, isolated project transport. No command line or general file operation."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from pbs_ssh import _argv, _registered_key, _unique
from pbs_report_site import ACTIONS
from runtime_files import _read_member, runtime_paths


STATION = {"pbs_access", "pbs_environment", "pbs_resources", "pbs_probe", "pbs_project",
           "resource_budget", "pbs_site_policy", "pbs_station", "pbs_live_contract",
           "pbs_material", "pbs_live_status", "pbs_preflight", "v62_request"}

REPORT_MODULES = {"pbs_report_site", "pbs_release", "pbs_receipts", "pbs_qstat", "personal_site",
                  "managed_contract", "runtime_files", "evidence_files", "report_index", "report_origin",
                  "v62_request", "v62_protocol", "science_runtime", "solvent_options"}


def _message(profile, action, request):
    allowed = {"connect": set(), "preview": {"seal", "spec"}, "status": {"seal", "spec"},
               "create": {"seal", "spec", "data", "proof"}, "submit": {"seal", "spec", "proof"}}
    allowed.update(ACTIONS)
    if action not in allowed or request.keys() != allowed[action]:
        raise PermissionError("Invalid PBS request")
    if action == "create":
        request = dict(request, data=base64.b64encode(request["data"]).decode("ascii"))
    root = Path(__file__).resolve().parent
    if action in ACTIONS:
        files = {name + ".py" for name in REPORT_MODULES}
    else:
        files = runtime_paths(pbs=True) | {name + ".py" for name in STATION}
    hashes = {name: sha256(_read_member(root, name)).hexdigest() for name in sorted(files)}
    args = dict(action=action, request=request, hashes=hashes,
                account=sha256(profile.user.encode()).hexdigest(),
                installation=profile.installation, server=profile.server)
    program = _read_member(root, "pbs_gateway.py")
    # A single JSON string literal; request data cannot become Python source.
    return program + b"\nmain(json.loads(" + ascii(json.dumps(args, allow_nan=False)).encode() + b"))\n"


def exchange(profile, action, **request):
    program = _message(profile, action, request)
    key = _registered_key(profile)
    with tempfile.TemporaryDirectory(prefix="confonmr-project-") as tmp:
        known = Path(tmp) / "pinned"
        with known.open("xb") as out:
            out.write(key)
        result = subprocess.run(_argv(profile, known), input=program, capture_output=True,
                                timeout=180 if action in ("create", "submit") else 55,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    limit = 512 * 1024 if action in ACTIONS else 16384
    if result.returncode or result.stderr or not 0 < len(result.stdout) <= limit:
        raise ConnectionError("No verified station acknowledgement")
    return json.loads(result.stdout, object_pairs_hook=_unique)
