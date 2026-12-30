"""Site-owned, time-limited permission for the single-candidate wizard."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import time

from cluster_config import load_site, scheduler_arguments
from pbs_environment import fingerprint, required
from pbs_live_contract import digest, preview_resources, registration
from pbs_probe import _scheduler, _tools, _unique
from runtime_files import _checked, _read_member


def require(value):
    if not value:
        raise PermissionError("Check the registered PBS project or site policy")


def private(path, folder=True):
    meta = _checked(path, directory=folder)
    require(path.resolve(strict=True) == path and meta.st_uid == os.geteuid()
            and not meta.st_mode & 0o077 and (folder or meta.st_nlink == 1))


def checked_json(folder, name):
    private(folder / name, False)
    return json.loads(_read_member(folder, name), object_pairs_hook=_unique)


def load_policy(source, owner, runtime):
    """Read only. Installer and site operator must separately enable this path."""
    private(source.parent)
    policy = checked_json(source.parent, "pbs-wizard.json")
    config = source / "config/cluster.json"
    private(config, False)
    raw = _read_member(source, "config/cluster.json")
    site = load_site(config)
    require(site == json.loads(raw, object_pairs_hook=_unique))
    require(type(policy) is dict and policy.keys() == {
        "expires", "site_sha256", "input_sha256", "modes", "options", "node_gib",
        "storage_verified", "scheduler_verified", "orca_wrapper_verified", "orca_use_authorized"})
    require(type(policy["expires"]) is int and policy["site_sha256"] == sha256(raw).hexdigest()
            and policy["storage_verified"] is True and policy["scheduler_verified"] is True
            and type(policy["input_sha256"]) is list and 1 <= len(policy["input_sha256"]) <= 32
            and all(map(digest, policy["input_sha256"])))
    queue = site["scheduler"]
    template = {"nodes=1:ppn={cores}": "nodes", "select=1:ncpus={cores}": "select"}
    seal = fingerprint([owner, runtime, os.environ.get("PBS_SERVER"), policy])
    grant = registration(dict(seal=seal, ttl=min(900, policy["expires"] - int(time.time())),
                              publication="reserved" if site.get("pbs_publication") == "private_reserved"
                              else "exclusive", modes=policy["modes"], options=policy["options"],
                              node_gib=policy["node_gib"], walltime=queue["walltime"],
                              template=template[queue["node_resource"]]))
    if "refine" in grant["modes"]:
        require(policy["orca_wrapper_verified"] is True and policy["orca_use_authorized"] is True)
    require(not queue["extra_qsub_args"] and queue["queue"] == "pub_cpu")
    for i, option in enumerate(grant["options"]):
        resource = preview_resources(grant, i)
        require(resource["argv"] == scheduler_arguments(site, option))
    root = Path(site["projects_root"])
    private(root)
    return site, policy, grant


def available(source, site, modes):
    """Queue and tools are live observations. Node checks still run in the worker."""
    root, scratch = Path(site["projects_root"]), Path(site["scratch_root"])
    for folder in (root, scratch):
        require(folder.is_dir() and os.access(folder, os.W_OK | os.X_OK)
                and shutil.disk_usage(folder).free > 2 * 1024**3)
    client = shutil.which("qstat")
    require(client and shutil.which("qsub") and shutil.which("shellcheck") and shutil.which("bash"))
    _, _, queue, route = _scheduler(client, site, os.environ.get("PBS_SERVER", ""))
    expected = ("route", "matched") if site["scheduler"].get("torque_execution_queues") else ("execution", "direct")
    require((queue, route) == expected)
    tools = _tools(source, site, sorted({name for mode in modes for name in required(mode)}))
    require(all(value == "visible" for value in tools.values()))
