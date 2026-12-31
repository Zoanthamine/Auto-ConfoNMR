"""Fixed, isolated Python-stdin entry for the opt-in project host only."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import traceback


def _check(source, hashes):
    """Pin the same installed workflow, resources and station modules on both ends."""
    if source.resolve(strict=True) != source or not hashes:
        raise PermissionError
    for name, digest in hashes.items():
        path = source / name
        meta = path.lstat()
        if (not path.is_relative_to(source) or path.resolve() != path or not stat.S_ISREG(meta.st_mode)
                or meta.st_mode & 0o022 or sha256(path.read_bytes()).hexdigest() != digest):
            raise PermissionError
    return sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def select_service(env, server):
    """Identical to the read-only probe. Never inherit a login override."""
    env.pop("PBS_SERVER", None)
    if server:
        env["PBS_SERVER"] = server


def main(message):
    import pwd
    os.umask(0o077)
    # Keep even native diagnostics off the protocol channel.
    reply = os.dup(1)
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    stage = "login"
    try:
        user = pwd.getpwuid(os.geteuid()).pw_name
        if (os.getuid() != os.geteuid() or not os.getuid() or os.environ.get("SSH_AUTH_SOCK")
                or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode
                or sha256(user.encode()).hexdigest() != message["account"]):
            raise PermissionError
        base = Path.home().resolve()
        source = base / message["installation"]
        if not source.is_relative_to(base):
            raise PermissionError
        stage = "runtime"
        runtime = _check(source, message["hashes"])
        for name in ("PYTHONPATH", "PYTHONHOME", "BASH_ENV", "ENV", "PBS_JOBID", "PBS_NODEFILE"):
            os.environ.pop(name, None)
        os.environ.update(USER=user, LOGNAME=user, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                          OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MPLBACKEND="Agg")
        select_service(os.environ, message["server"])
        prefix = Path(sys.executable).parent.parent
        packages = prefix / "lib" / ("python%d.%d" % sys.version_info[:2]) / "site-packages"
        sys.path.extend([str(source), str(packages)])
        stage = "policy"
        action = message["action"]
        if action in ("reports", "review-report", "check-report", "report-block"):
            from pbs_report_site import ReportDesk
            station = ReportDesk(source, user)
        else:
            from pbs_station import Station
            station = Station(source, user, runtime)
        stage = "action"
        if action in ("create", "submit"):
            # Private on-site log only after an explicit write decision.
            with tempfile.NamedTemporaryFile(prefix=".wizard-", suffix=".log", mode="w",
                                             dir=source.parent, delete=False) as log:
                os.dup2(log.fileno(), 1)
                os.dup2(log.fileno(), 2)
                try:
                    result = station.handle(action, message["request"])
                except Exception:
                    traceback.print_exc(file=log)
                    raise
                finally:
                    sys.stdout.flush()
                    sys.stderr.flush()
        else:
            result = station.handle(action, message["request"])
    except Exception:
        result = {"error": stage}
    with os.fdopen(reply, "wb") as output:
        output.write(json.dumps(result, allow_nan=False).encode("ascii"))
