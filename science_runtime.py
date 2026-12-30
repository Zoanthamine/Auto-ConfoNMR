"""Scientific file utilities and a process-local port bound for one candidate.

No platform, controller, process launcher or scheduler imports. A project can
supply data to a caller but cannot reconstruct this live port from that data.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import threading
import time


def require(ok, message):
    if not ok:
        raise ValueError(message)


def publish_directory(source, target, *, replace=False):
    """Retry Windows sharing conflicts. Only atomic file writes allow replacement."""
    for attempt in range(6):
        try:
            return source.replace(target) if replace else source.rename(target)
        except PermissionError:
            if os.name != 'nt' or attempt == 5 or (not replace and target.exists()):
                raise
            time.sleep(0.05 * 2**attempt)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    publish_directory(tmp, path, replace=True)


class AuthorizationError(RuntimeError):
    """Never convert a lost tool grant or ledger failure into a CREST fallback."""


_active = ContextVar("candidate_runtime", default=None)


@contextmanager
def _bind(runtime):
    """Only the installed entry binds a port, never a flag in job.json."""
    require(_active.get() is None, "Nested compute allocation")
    # Resetting a ContextVar alone would leave a copied context usable.
    holder = [os.getpid(), threading.get_ident(), runtime]
    token = _active.set(holder)
    try:
        yield
    finally:
        holder.clear()
        _active.reset(token)


def current():
    holder = _active.get()
    require(holder and holder[:2] == [os.getpid(), threading.get_ident()],
            "Computations require a live compute allocation")
    return holder[2]


def resources(default):
    return current().resources if _active.get() else default


def command(argv, cwd, log, env=None, stdin=None):
    return current().command(argv, cwd, log, env=env, stdin=stdin)


def run_orca(cfg, inp, directory, log):
    return current().run_orca(cfg, inp, directory, log)
