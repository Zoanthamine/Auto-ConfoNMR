"""B12–B14. Linux host facts, explicit site creation and separate water verification."""
from datetime import datetime, timezone
import json
import os
import sqlite3
from pathlib import Path
import uuid

import ledger_store
from ledger_capacity import validate_limits
from local_ledger import Ledger
import managed_resources
import personal_site
from resource_budget import CPU_LIMITS, MEMORY_LIMITS, GIB, plan_budget
import site_doctor
from site_probes import fingerprint, orca_environment

MODES = {"sdf-quick":"quick", "xyz-quick":"quick-xyz", "sdf-refine":"refine", "xyz-refine":"refine-xyz",
         "sdf-core-refine":"refine", "xyz-core-refine":"refine-xyz"}
WATER = dict(cores=4, memory_bytes=4*GIB, orca_maxcore_mb=768)


def linux_home():
    import pwd
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if (not os.getuid() or os.getuid() != os.geteuid() or home != Path.home()
            or home.resolve(strict=True) != home or home.stat().st_uid != os.getuid()):
        raise PermissionError("identity")
    return home


def private(path, *, create=False):
    """Check each parent. Do not follow symlinks or take ownership of any pre-existing path."""
    home = linux_home()
    if not path.is_relative_to(home) or ".." in path.parts:
        raise PermissionError("directory")
    here = home
    for part in path.relative_to(home).parts:
        here /= part
        if not os.path.lexists(here):
            if not create:
                return here.parent
            here.mkdir(mode=0o700, exist_ok=True)
        info = here.lstat()
        if (here.is_symlink() or not here.is_dir() or info.st_uid != os.getuid()
                or info.st_mode & (0o077 if here == path else 0o022)):
            raise PermissionError("directory")
    return path


def pool_state():
    """A missing marker inside an existing directory is never treated as first use."""
    root = ledger_store._directory()
    if not os.path.lexists(root):
        if root.resolve() != root:
            raise ValueError("ledger_recovery")
        return dict(state="new", instance=None, active=0, projects=0, limits={})
    try:
        store = Ledger(read_only=True)._store
        with store.transaction(read_only=True) as db:
            if ledger_store.version(db) != 3:
                raise ValueError("ledger_recovery")
            limits = json.loads(db.execute("SELECT limits FROM pool").fetchone()[0])
            groups = limits.pop("max_groups", 1)
            validate_limits(limits)
            if type(groups) is not int or groups < 1:
                raise ValueError("ledger_recovery")
            active = db.execute("SELECT count(*) FROM attempts WHERE state <> 'exited' OR uncertain=1").fetchone()[0]
            projects = db.execute("SELECT count(*) FROM projects").fetchone()[0]
        return dict(state="v3", instance=store.instance, active=active, projects=projects, limits=limits)
    except (ValueError, OSError, TypeError, KeyError, sqlite3.Error) as exc:
        raise ValueError("ledger_recovery") from exc


def measure():
    return managed_resources._limits({"budget":{"limits":{"reserve_bytes":0}}})


def capacity(live, fixed):
    validate_limits(live)
    limits = dict(live)
    if fixed:
        validate_limits(fixed)
        limits["site_cores"] = min(fixed[k]//1000 if k == "quota_millicores" else fixed[k]
                                   for k in CPU_LIMITS & fixed.keys())
        limits["site_memory_bytes"] = min(fixed[k] for k in MEMORY_LIMITS & fixed.keys())
        for k in ("site_cores", "site_memory_bytes"):
            limits[k] = min(limits[k], live.get(k, limits[k]))
    available = min(limits[k] for k in MEMORY_LIMITS & limits.keys())
    # A stable 1–4 GiB reserve, increased by an existing, stricter user policy.
    limits["reserve_bytes"] = max(fixed.get("reserve_bytes",0), live["reserve_bytes"],
                                  min(4, max(1, available // (8*GIB))) * GIB)
    cores = min(limits[k]//1000 if k == "quota_millicores" else limits[k]
                for k in CPU_LIMITS & limits.keys())
    size = min(12, (available-limits["reserve_bytes"])//GIB)
    if size < 1 or not cores:
        raise ValueError("low_memory_or_cpu")
    request = dict(cores=min(cores,4), memory_bytes=size*GIB, concurrent=1,
                   orca_maxcore_mb=min(2048, size*768//min(cores,4)))
    plan_budget(limits, request)
    return limits, request


def volume_table(rows):
    """Group by actual device. Existing and retained versions already reduce measured free."""
    volumes = {}
    for role, (device, free, amount) in rows.items():
        if not device or any(type(n) is not int or n < 0 for n in (free, amount)):
            raise ValueError("unknown_volume")
        v = volumes.setdefault(device, dict(roles={}, required_bytes=0, free_bytes=free))
        v["roles"][role] = amount
        v["required_bytes"] += amount
        v["free_bytes"] = min(free, v["free_bytes"])
    if any(v["free_bytes"] < v["required_bytes"] for v in volumes.values()):
        raise ValueError("low_space")
    return volumes


def diagnostics(site, mode):
    task = MODES[mode]
    result = site_doctor.diagnose(site, task, project_report=True, with_sdf=task.endswith("-xyz"))
    items = {k:v["status"] for k,v in result["items"].items()}
    remedies = {k:("directory" if k in ("scratch_root","work_root") else
                 "refine" if k in ("orca","openmpi","mpi_version","orca_libraries","mpi_libraries",
                                   "orca_leanscf_mpi","cpu","environment") else "kit")
                for k,v in items.items() if v != "ok"}
    return dict(task=task, items=items, remedies=remedies,
                status=result["status"], fingerprint=result["fingerprint"],
                checked=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def proposed(runtime, refinement=None):
    mode = runtime["mode"]
    base = linux_home()/".local/share/Auto-ConfoNMR"
    work, scratch = base/"projects", base/"scratch"
    probe_work, probe_scratch = private(work), private(scratch)
    if runtime.get("compute_authority") is not False or mode not in MODES:
        raise ValueError("runtime")
    software = dict(runtime["software"])
    opts = {}
    if mode.endswith("refine"):
        if not refinement or refinement["state"] != "configured":
            raise ValueError("refinement_missing")
        software.update(refinement["software"])
        opts.update(mpi_version=refinement["mpi_version"],cpu_flag=refinement["cpu_flag"])
    if runtime.get("xtb_data"):
        opts["xtb_data"] = runtime["xtb_data"]
    identity = fingerprint([runtime["fingerprint"], mode, os.getuid(), str(work), software,
                            refinement and refinement["fingerprint"], opts])
    key = "local-" + identity[:24]
    site = personal_site.validate_site(dict(schema_version=1, kind="local", id=key,
            python=runtime["python"], work_root=str(work), scratch_root=str(scratch),
            software=software, **opts))
    profile = personal_site._site_path(key)
    if profile != linux_home()/".config/Auto-ConfoNMR/sites"/(key+".json"):
        raise ValueError("profile_root")
    private(profile.parent)
    if os.path.lexists(profile):
        ledger_store._private(profile)
        if personal_site.load_site(key) != site:
            raise ValueError("profile_changed")
    # Preflight the enclosing filesystems before there are any private project directories.
    probe = diagnostics(dict(site, work_root=str(probe_work), scratch_root=str(probe_scratch)), mode)
    pool = pool_state()
    live = measure()
    host = runtime.get("host_limits")
    if host is not None:
        if host.keys() != {"host_available_bytes", "site_cores"}:
            raise ValueError("host_limits")
        live.update(host)
    limits, request = capacity(live, pool["limits"])
    storage = dict(work=2*GIB, scratch=4*GIB, output=GIB)
    rows = {"work":(*managed_resources._volume(probe_work),storage["work"]),
            "scratch":(*managed_resources._volume(probe_scratch),storage["scratch"])}
    if not host:
        rows["output"] = (*managed_resources._volume(probe_work), storage["output"])
    volumes = volume_table(rows)
    return dict(site=site, entry=runtime["entry"], mode=mode, identity=identity, pool=pool,
                limits=limits, request=request, storage=storage, volumes=volumes, probe=probe)


def approval(plan):
    return fingerprint([plan[k] for k in ("site","entry","mode","identity","pool","limits","request","storage")]
                       + [plan["probe"]["fingerprint"], sorted(plan["volumes"])])


def check_resources(live, request):
    try:
        return plan_budget(live, request)
    except ValueError as exc:
        raise ValueError("budget_changed") from exc


def apply_plan(runtime, refinement, reviewed, *, confirmed):
    if confirmed is not True:
        raise PermissionError("confirmation")
    current = proposed(runtime, refinement)
    check_resources(current["limits"], reviewed["request"])
    # Free bytes vary constantly. Keep the approved ceilings and recheck actual resources.
    if current["probe"]["status"] == "blocked" or approval(dict(current, limits=reviewed["limits"],
              request=reviewed["request"])) != approval(reviewed):
        raise ValueError("plan_changed")
    site = current["site"]
    home = linux_home()
    base = home/".local/share/Auto-ConfoNMR"
    private(base, create=True)
    with personal_site.locked(base/"provision.lock"):
        for directory in (Path(site["work_root"]), Path(site["scratch_root"]),
                          personal_site._site_path(site["id"]).parent):
            private(directory, create=True)
        pool = pool_state()
        if pool != reviewed["pool"]:
            raise ValueError("ledger_changed")
        if pool["state"] == "new":
            Ledger.initialize(reviewed["limits"], max_groups=1)
        actual = pool_state()
        if actual["state"] != "v3" or pool["instance"] not in (None, actual["instance"]):
            raise ValueError("ledger_changed")
        diag = diagnostics(site, current["mode"])
        if diag["status"] == "blocked":
            raise ValueError("recheck_blocked")
        path = personal_site._site_path(site["id"])
        # Generated sites are immutable. A new toolchain gets a new ID.
        if not os.path.lexists(path):
            personal_site.save_site(site, confirmed=True)
        if personal_site.load_site(site["id"]) != site:
            raise ValueError("profile_changed")
        record = dict(site=site["id"], python=site["python"], entry=current["entry"],
                    identity=current["identity"], ledger=actual["instance"],
                    mode=current["mode"], limits=reviewed["limits"], request=reviewed["request"],
                    storage=current["storage"], diagnosis=diag, state="configured")
        personal_site.write_record(path.with_suffix(".approval"), {"digest":fingerprint(record)})
        return record


def history(runtime, record):
    """The recorded entrance and pool must still match even when free space is exhausted."""
    key = record["site"]
    path = personal_site._site_path(key)
    private(path.parent)
    if not path.exists() or not path.with_suffix(".approval").exists():
        raise ValueError("site_changed")
    ledger_store._private(path)
    site = personal_site.load_site(key)
    receipt = path.with_suffix(".approval")
    ledger_store._private(receipt)
    if (receipt.stat().st_size > 256 or json.loads(receipt.read_bytes()) != {"digest":fingerprint(record)}
            or record["ledger"] != pool_state()["instance"] or site["python"] != runtime["python"]
            or any(record[k] != runtime[k] for k in ("python","entry","mode"))):
        raise ValueError("site_changed")
    return dict(site=key, state="history")


def verify(runtime, refinement, record):
    history(runtime, record)
    plan = proposed(runtime, refinement)
    site = plan["site"]
    if (plan["identity"] != record["identity"] or plan["pool"]["instance"] != record["ledger"]
            or record["python"] != site["python"]
            or any(record[k] != plan[k] for k in ("entry","mode","storage"))
            or record["request"].get("concurrent") != 1 or record["state"] != "configured"
            or record["diagnosis"]["status"] != "unverified"
            or site["id"] != record["site"] or personal_site.load_site(record["site"]) != site
            or plan["probe"]["fingerprint"] != record["diagnosis"]["fingerprint"]
            or plan["probe"]["status"] == "blocked"):
        raise ValueError("site_changed")
    validate_limits(record["limits"])
    check_resources(record["limits"], record["request"])
    check_resources(plan["limits"], record["request"])
    return plan


def water(plan, *, confirmed):
    from orca_smoke import run_water
    if confirmed is not True or not plan["mode"].endswith("refine"):
        raise PermissionError("separate_approval")
    if plan["pool"]["active"]:
        raise ValueError("active_work")
    check_resources(plan["limits"], WATER)
    site = plan["site"]
    result = site_doctor.diagnose(site, "water")
    if result["status"] != "unverified":
        raise ValueError("water_blocked")
    path = Path(site["scratch_root"])/("water-"+uuid.uuid4().hex)
    data = run_water(site["software"]["orca"], path, env=orca_environment(site["software"]),
                     timeout=120, confirmed=True)
    return dict(state="verified_water_only", runs=[row["exit_code"] for row in data["results"]],
                energy_span_Eh=data["energy_span_Eh"], identity=plan["identity"])
