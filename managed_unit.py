"""One dedicated Linux supervisor per attempt, with exclusive ownership of wait().

Finish probing before arm(). Between arm() and monitor() spawn exactly one V5
child. No other code in this process (including pulse) may launch or reap jobs.
An exception is not an exit receipt. Keep the reservation for reconciliation.
"""
import ctypes
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from ledger_dispatch import Worker


# Linux UAPI, prctl.h and wait.h. Include clone children with nonstandard
# termination signals when proving that the unit is empty.
_SET_SUBREAPER = 36
_GET_SUBREAPER = 37
_WALL = 0x40000000
_armed_pid = None


def worker_environment():
    """Guardians and their managed children cannot inherit cluster or Python overrides."""
    return {key: value for key, value in os.environ.items()
            if not key.startswith(("PBS_", "NMR_", "PYTHON"))}


def _linux():
    if sys.platform != "linux":
        raise RuntimeError("Managed execution requires Linux")


def _identity(pid):
    proc = Path("/proc") / str(pid)
    # stat field 2 (comm) can itself contain spaces, ')' or newlines.
    fields = (proc / "stat").read_bytes().rsplit(b")", 1)[1].split()
    status = (proc / "status").read_bytes().splitlines()
    uids = next((line.split()[1:] for line in status if line.startswith(b"Uid:")), [])
    if uids != [str(os.getuid()).encode("ascii")] * 4:
        raise PermissionError("Unconfirmed process owner")
    return int(fields[1]), int(fields[2]), int(fields[19]), fields[0]  # PPID, PGID, start, state


def _worker(pid, instance, unit):
    _linux()
    _, pgid, ticks, state = _identity(pid)
    if state in (b"Z", b"X", b"x"):
        raise ProcessLookupError("Exited worker")
    boot = Path("/proc/sys/kernel/random/boot_id").read_bytes().decode("ascii").strip()
    return Worker(str(os.getuid()), instance, boot, pid, ticks, pgid, unit)


def current(instance, unit):
    return _worker(os.getpid(), instance, unit)


def matches(worker):
    """Check kernel identity only. The ledger must separately bind instance and unit."""
    if sys.platform != "linux" or type(worker) is not Worker:
        return False
    try:
        return worker == _worker(worker.pid, worker.instance, worker.unit)
    except (OSError, ValueError, IndexError):
        return False


def _check_reaper():
    enabled = ctypes.c_int()
    prctl = ctypes.CDLL(None).prctl
    if (prctl(_GET_SUBREAPER, ctypes.byref(enabled), 0, 0, 0) != 0 or enabled.value != 1
            or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL):
        raise RuntimeError("Cannot confirm exclusive child reaping")


def _pidfd(pid):
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    # Some Python builds omit os.pidfd_open even on a modern kernel. Linux
    # x86-64 and arm64 both define __NR_pidfd_open as 434. Never use kill(pid).
    if os.uname().machine not in ("x86_64", "aarch64") or ctypes.sizeof(ctypes.c_long) != 8:
        raise RuntimeError("Missing native pidfd_open")
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.syscall(434, pid, 0)
    if fd == -1:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return fd


def arm():
    """Establish orphan adoption in the dedicated process before launching V5."""
    global _armed_pid
    _linux()
    if not (hasattr(os, "P_PIDFD") and hasattr(signal, "pidfd_send_signal")):
        raise RuntimeError("Linux pidfd support is required")
    try:
        os.waitid(os.P_ALL, 0, os.WNOHANG | os.WEXITED | os.WNOWAIT | _WALL)
    except ChildProcessError:
        pass
    else:
        raise RuntimeError("A supervisor cannot own unrelated children")
    os.close(_pidfd(os.getpid()))  # Verify support before spawning any child.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    if ctypes.CDLL(None).prctl(_SET_SUBREAPER, 1, 0, 0, 0) != 0:
        raise RuntimeError("Cannot enable Linux child subreaper")
    _check_reaper()
    _armed_pid = os.getpid()


def _children():
    # A hint only. A disappearing or incomplete proc list never proves exit.
    return {int(pid) for task in Path("/proc/self/task").iterdir()
            for pid in (task / "children").read_bytes().split()}


def _cancel(pending, signals, authorize, grace):
    for pid in _children():
        now = time.monotonic()
        if pid in pending and now < pending[pid][0]:
            continue
        fd = _pidfd(pid)
        try:
            sig = signal.SIGKILL if pid in pending else signal.SIGTERM
            # Recheck both the attempt and the target after any wait for the
            # write lock. waitid binds the pinned fd to our own live child.
            with authorize():
                parent, group, start, _ = _identity(pid)
                if (parent != os.getpid() or group <= 0 or start <= 0
                        or (pid in pending and pending[pid][1:] != (group, start))):
                    raise PermissionError("Child identity changed")
                if os.waitid(os.P_PIDFD, fd, os.WNOHANG | os.WEXITED | os.WNOWAIT | _WALL):
                    continue
                signal.pidfd_send_signal(fd, sig)
            deadline = math.inf if sig == signal.SIGKILL else time.monotonic() + grace
            pending[pid] = (deadline, group, start)
            signals.append(dict(pid=pid, pgid=group, start_ticks=start, signal=sig.name))
        finally:
            os.close(fd)


def monitor(process, *, pulse, authorize, grace=5.0):
    """Wait for the main status AND kernel ECHILD, including detached descendants."""
    global _armed_pid
    _linux()
    if (_armed_pid != os.getpid() or not isinstance(process, subprocess.Popen)
            or process.returncode is not None or not math.isfinite(grace) or grace < 0):
        raise RuntimeError("Expected an armed unit and an unwaited child")
    _armed_pid = None
    _check_reaper()
    reaped, signals, pending = [], [], {}
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG | _WALL)
        except ChildProcessError:
            _check_reaper()
            if process.returncode is None:
                raise RuntimeError("Missing main process status")
            return dict(returncode=process.returncode, reaped=reaped, signals=signals, empty=True)
        if pid:
            code = os.waitstatus_to_exitcode(status)
            if pid == process.pid and process.returncode is None:
                process.returncode = code
            reaped.append(dict(pid=pid, returncode=code))
            pending.pop(pid, None)
            continue
        if pulse():
            _cancel(pending, signals, authorize, grace)
        time.sleep(.05)
