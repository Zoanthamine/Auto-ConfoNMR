"""One isolated supervisor and fixed, bounded Linux payloads for T21."""
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from unittest.mock import patch


SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parents[1]))
READY = Path("ready")
DONE = Path("done")


def wait_until(predicate):
    deadline = time.monotonic() + 6
    while not predicate():
        if time.monotonic() >= deadline:
            raise TimeoutError("Test fixture did not reach the requested state")
        time.sleep(.005)


def payload(case):
    if case == "nonzero":
        return 23
    if case == "race":
        return 0
    if case in ("baseline", "detached"):
        supervisor = os.getppid()
        if os.fork():
            return 0
        os.setsid()
        wait_until(lambda: os.getppid() == supervisor)
        Path("adopted").write_text(str(os.getpid()))
    if case in ("resist", "fence", "outsider", "unreadable"):
        def receive(sig, frame):
            with Path(case + ".signals").open("a") as stream:
                print(sig, file=stream)
        signal.signal(signal.SIGTERM, receive)
    if case == "outsider":
        Path("outsider.ready").touch()
        wait_until(Path("outsider.done").exists)
    else:
        READY.touch()
        wait_until(DONE.exists)
    return 0


def start(case):
    return subprocess.Popen([sys.executable, "-IB", str(SCRIPT), "payload", case],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def baseline():
    # This test-only reaper lets us clean up the orphan after demonstrating
    # exactly what Popen.wait() fails to observe. No production import.
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0):
        raise OSError("Cannot create fixture subreaper")
    root = start("baseline")
    code = root.wait(timeout=5)
    wait_until(READY.exists)
    adopted = int(Path("adopted").read_text())
    detached = os.getsid(adopted) == adopted
    pending = os.waitpid(adopted, os.WNOHANG) == (0, 0)
    DONE.touch()
    os.waitpid(adopted, 0)
    return dict(parent=code, detached=detached, pending_after_wait=pending)


def supervise(case):
    import managed_unit as unit

    if case == "occupied":
        other = start("normal")
        try:
            unit.arm()
        except RuntimeError:
            return dict(refused=True)
        finally:
            DONE.touch()
            other.wait(timeout=5)
        raise AssertionError("Adopted a pre-existing child")

    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    unit.arm()
    root = start(case)
    if case == "race":
        os.waitid(os.P_PID, root.pid, os.WEXITED | os.WNOWAIT)
    authorization = []

    def pulse():
        if case == "normal":
            DONE.touch()
            return False
        return case == "race" or (case != "nonzero" and READY.exists())

    @contextmanager
    def authorize():
        authorization.append(time.monotonic())
        if case == "fence" and len(authorization) == 2:
            raise PermissionError("Supervisor replaced")
        if case == "unreadable":
            # Access was lost while waiting for the cancellation transaction.
            with patch.object(Path, "read_bytes", side_effect=PermissionError):
                yield
        else:
            yield

    try:
        result = unit.monitor(root, pulse=pulse, authorize=authorize, grace=.1)
    except PermissionError:
        if case not in ("fence", "unreadable"):
            raise
        DONE.touch()
        result = dict(refused=True, returncode=root.wait(timeout=5))
    assert root.returncode == result["returncode"]
    result["authorization"] = authorization
    if case == "detached":
        result["adopted"] = int(Path("adopted").read_text())
    return result


if __name__ == "__main__":
    name = sys.argv[1]
    if name == "payload":
        sys.exit(payload(sys.argv[2]))
    print(json.dumps(baseline() if name == "baseline" else supervise(name)))
