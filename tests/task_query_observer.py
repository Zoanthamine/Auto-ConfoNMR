"""Observe the Python test process only, between fixture setup and evidence export."""
from contextlib import contextmanager, ExitStack
import os
import sys
from unittest.mock import patch

import local_ledger
import managed_host
import managed_jobs


_counts = None


def _reject(key):
    _counts[key] += 1
    raise AssertionError(f"Unexpected side effect: {key}")


def _audit(event, args):
    if _counts is None:
        return
    if event == "open" and args[2] & (os.O_APPEND | os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR):
        _reject("writes")
    if event in {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.chmod", "os.link", "os.symlink",
                 "os.utime", "os.truncate"}:
        _reject("writes")
    if event.startswith("socket."):
        _reject("network")
    if event in {"subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.fork"}:
        for command in ("qsub", "orca"):
            if command in str(args[:2]).lower():
                _counts[command] += 1
        _reject("processes")
    if event == "import" and args[0].startswith("wsl_"):
        _reject("wsl_imports")
    if event == "sqlite3.connect":
        if not str(args[0]).endswith("?mode=ro"):
            _reject("writable_connections")
        _counts["readonly_connections"] += 1


sys.addaudithook(_audit)


@contextmanager
def observe(cases):
    global _counts
    before = cases.state()
    counts = dict.fromkeys(("readonly_connections", "writable_connections", "writes", "network",
                            "processes", "qsub", "orca", "wsl_imports", "admit", "launch", "cancel",
                            "reconcile"), 0)
    with ExitStack() as stack:
        for obj, name in ((local_ledger.Ledger, "admit"), (managed_host, "launch"),
                          (managed_jobs, "cancel"), (managed_jobs, "reconcile")):
            stack.enter_context(patch.object(obj, name, side_effect=lambda *a, key=name, **kw: _reject(key)))
        _counts = counts
        try:
            yield counts
        finally:
            _counts = None
    after = cases.state()
    if before != after or any(v for k, v in counts.items() if k != "readonly_connections"):
        raise AssertionError("Business data or side-effect counters changed")
    counts["before"] = before[1]
    counts["after"] = after[1]
    counts["unchanged_files_and_directories"] = len(after[0])
