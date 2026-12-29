"""Fixed Linux receiver. Invoke only from a trusted installation with Python -I."""
from contextlib import redirect_stdout
from dataclasses import asdict
import os
from pathlib import Path
import sys


def _isolate():
    if sys.platform != "linux" or not sys.flags.isolated or len(sys.argv) != 1:
        raise SystemExit(2)
    import pwd
    account = pwd.getpwuid(os.getuid())
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    os.umask(0o077)
    os.chdir("/")
    os.environ.clear()
    os.environ.update(HOME=account.pw_dir, USER=account.pw_name, WSL_DISTRO_NAME=distro,
                      LANG="C.UTF-8", LC_ALL="C.UTF-8", PATH="/usr/bin:/bin", MPLBACKEND="Agg",
                      OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    sys.path.insert(0, str(Path(__file__).resolve(strict=True).parent))


if __name__ == "__main__":
    _isolate()

import ledger_store
import local_project
import managed_resources
import personal_site
from resource_budget import plan_budget
from wsl_protocol import CONTROL, ChannelError, MAX_WIRE, VERSION, decode, encode, parse, require


def _identity(target):
    import pwd
    require(os.getuid() == os.geteuid() == target.uid and pwd.getpwuid(target.uid).pw_name == target.user,
            "wrong_user")
    require(os.environ.get("WSL_DISTRO_NAME") == target.distro and target.python == sys.executable
            and target.entry == str(Path(__file__).resolve(strict=True)), "wrong_target")


def _on_distro_disk(root):
    return root.stat().st_dev == Path("/").stat().st_dev


def _storage(site, costs):
    roles, volumes = {}, {}
    try:
        for role in ("work", "scratch"):
            root = Path(site[role + "_root"])
            ledger_store._private(root, directory=True)
            device, free = managed_resources._volume(root)
            # A second Linux disk is not covered by the registered distro VHDX.
            require(_on_distro_disk(root) and os.access(root, os.W_OK | os.X_OK),
                    "unsafe_root")
            roles[role] = device
            row = volumes.setdefault(device, dict(required_bytes=0, free_bytes=free))
            row["required_bytes"] += costs[role]
            row["free_bytes"] = min(row["free_bytes"], free)
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        raise ChannelError("unsafe_root") from exc
    require(all(row["required_bytes"] <= row["free_bytes"] for row in volumes.values()), "linux_space")
    return dict(roles=roles, volumes=volumes)


def _capacity(body):
    # Keep the static P04 confirmation stable while checking today's affinity,
    # cgroup and available memory separately. P06 still owns reservations.
    try:
        live = managed_resources._limits(dict(budget=dict(limits=body["limits"])))
        plan_budget(live, body["request"])
    except (ValueError, RuntimeError, OSError) as exc:
        raise ChannelError("resources") from exc
    return live


def _dispatch(message):
    target = parse(message)
    _identity(target)
    try:
        site = personal_site.load_site(target.site)
        require(site["python"] == sys.executable and site["id"] == target.site, "site_unavailable")
    except (ValueError, OSError) as exc:
        raise ChannelError("site_unavailable") from exc
    action, body = message["action"], message["body"]
    if action == "hello":
        require("work_root" in site, "site_unavailable")
        return dict(target=asdict(target), work_root=site["work_root"])
    if action in CONTROL:
        from wsl_control import dispatch
        root = Path(site["work_root"])
        try:
            ledger_store._private(root, directory=True)
            require(root.resolve(strict=True) == root and _on_distro_disk(root), "unsafe_root")
        except (OSError, ValueError, RuntimeError) as exc:
            raise ChannelError("unsafe_root") from exc
        from managed_host import launch
        return dispatch(message, site, root / body["project"], launch=launch)
    result = dict(volumes=_storage(site, body["storage"]))
    if action == "probe":
        return result
    if action == "discover":
        from site_doctor import inspect_task
        result["observation"] = inspect_task(site, body["task"])
        return result

    result["live"] = _capacity(body)
    data = body["data"]  # parse recomputed all hashes before looking up the site.
    result["sha256"] = data["sha256"]
    options = dict(site=site, limits=body["limits"], request=body["request"])
    if "ensemble" in data:
        options["ensemble"] = data["ensemble"]
    try:
        if action == "preview":
            result["plan"] = local_project.preview(data["files"], **options)
        else:
            project = Path(site["work_root"]) / body["project"]

            def recheck():
                _identity(target)
                require(personal_site.load_site(target.site) == site, "site_unavailable")
                _storage(site, body["storage"])
                _capacity(body)

            result["receipt"] = local_project.create(
                project, data["files"], **options, plan_id=body["plan_id"],
                accept_changes=body["accept_changes"], accept_concurrency=body["accept_concurrency"],
                before_publish=recheck)
    except ChannelError:
        raise
    except FileExistsError as exc:
        raise ChannelError("project_exists") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise ChannelError("plan_rejected") from exc
    except (RuntimeError, OSError) as exc:
        raise ChannelError("creation_failed" if action == "create" else "probe_failed") from exc
    return result


def respond(raw):
    meta = dict(version=VERSION, id=None, action=None)
    try:
        message = decode(raw)
        require(isinstance(message, dict))
        for key in ("id", "action"):
            value = message.get(key)
            if isinstance(value, str) and len(value) <= 32 and value.isascii():
                meta[key] = value
        with redirect_stdout(sys.stderr):
            result = _dispatch(message)
        return encode(dict(meta, result=result))
    except ChannelError as exc:
        return encode(dict(meta, error=exc.code))
    except Exception:
        # Never expose a traceback or silently retry a possibly committed write.
        error = "creation_unknown" if meta["action"] == "create" else "probe_failed"
        if meta["action"] in CONTROL:
            error = "operation_unknown"
        return encode(dict(meta, error=error))


if __name__ == "__main__":
    sys.stdout.buffer.write(respond(sys.stdin.buffer.read(MAX_WIRE + 1)))
