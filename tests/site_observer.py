"""Independent CPython audit guard for the synchronous S01 memory fixtures.

The guard covers the monitored Python interval only. It is not an OS sandbox.
Never pass untrusted programs, plugins, native callbacks or real tools to it.
"""
from contextlib import contextmanager
import sys


class Intercepted(RuntimeError):
    """An unexpected operation was blocked before dispatch."""


_REAL = ("connections", "qsub", "pbs", "orca", "processes", "files")
_SIM = ("calls", "accepted", "cancelled", "processes", "bytes", "qsub", "orca", "uploads", "installs")
_ACTIVE = None


class Measurement:
    def __init__(self):
        self.real = dict.fromkeys(_REAL, 0)
        self.simulation = dict.fromkeys(_SIM, 0)
        self.started = self.finished = self.blocked = False

    def report(self):
        valid = self.started and self.finished
        for counters, required in ((self.real, _REAL), (self.simulation, _SIM)):
            valid &= counters.keys() == set(required)
            valid &= all(type(n) is int and n >= 0 for n in counters.values())
        if self.blocked or any(self.real.values()):
            status = "failed"
        else:
            status = "observed" if valid else "untested"
        return {"status": status, "simulation": self.simulation.copy() if valid else None,
                "real": self.real.copy() if valid else None}

    def reject(self, counter):
        self.blocked = True
        self.real[counter] += 1
        raise Intercepted(counter)


def _audit(event, args):
    monitor = _ACTIVE
    if monitor is None:
        return
    if event == "site.measure.start" and args == (monitor,):
        monitor.started = True
    elif event == "site.measure.finish" and args == (monitor,):
        monitor.finished = True
    elif event == "site.stub.call":
        monitor.simulation["calls"] += 1
        if args[0] in ("qsub", "orca"):
            monitor.simulation[args[0]] += 1
    elif event == "site.stub.accept":
        monitor.simulation["accepted"] += 1
    elif event == "site.stub.cancel":
        monitor.simulation["cancelled"] += 1
    elif event == "site.stub.worker":
        monitor.simulation["processes"] += 1
    elif event == "site.stub.upload":
        monitor.simulation["uploads"] += 1
        monitor.simulation["bytes"] += len(args[0])
    elif event == "site.stub.install":
        monitor.simulation["installs"] += 1
    elif event.startswith("socket."):
        monitor.reject("connections")
    elif event in {"subprocess.Popen", "_winapi.CreateProcess", "os.system", "os.exec",
                   "os.posix_spawn", "os.spawn", "os.fork", "os.startfile", "os.forkpty"}:
        command = str(args[:2]).lower()
        for tool in ("qsub", "orca"):
            if tool in command:
                monitor.real[tool] += 1
        if any(tool in command for tool in ("qstat", "qsub", "qdel", "qalter", "qselect")):
            monitor.real["pbs"] += 1
        monitor.reject("processes")
    elif event in {"open", "sqlite3.connect", "ctypes.dlopen"} or event.startswith("os."):
        monitor.reject("files")


sys.addaudithook(_audit)


@contextmanager
def observe():
    global _ACTIVE
    if _ACTIVE is not None:
        raise RuntimeError("Use one monitored case at a time")
    monitor = _ACTIVE = Measurement()
    try:
        sys.audit("site.measure.start", monitor)
        yield monitor
    finally:
        try:
            sys.audit("site.measure.finish", monitor)
        finally:
            _ACTIVE = None
