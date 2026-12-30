"""Trusted, local Python entry. One detached Linux guardian per queued attempt."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __name__ == "__main__":
    # -I keeps the project, working directory and PYTHONPATH out of imports.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from ledger_capacity import CapacityError, check_capacity, volume_costs
from ledger_dispatch import Supervisor
import ledger_store
from local_ledger import Conflict, Ledger, _active
import managed_jobs as jobs
import managed_unit


def _environment():
    return {key: value for key, value in os.environ.items()
            if not key.startswith(("PBS_", "NMR_", "PYTHON"))}


def launch(ledger, run_id, *, site, output_bytes, scratch_bytes, attempt_ids=None, trusted_worker=None):
    """Start watchers only. The Linux ledger is the durable readback interface."""
    if sys.platform != "linux":
        raise ValueError("Native Linux supervision required")
    import fcntl
    from personal_site import validate_site
    site = validate_site(site)
    interpreter, entry = sys.executable, str(Path(__file__).resolve())
    env = _environment()
    if trusted_worker is not None:
        interpreter, entry = trusted_worker()
        if interpreter != site["python"] or not Path(entry).is_absolute():
            raise Conflict("Changed private compute target")
        env = dict(PATH="/usr/bin:/bin", HOME=str(Path.home()), LC_ALL="C.UTF-8",
                   OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    estimates = dict(output_bytes=output_bytes, scratch_bytes=scratch_bytes)
    if any(type(n) is not int or n <= 0 for n in estimates.values()):
        raise ValueError("Expected positive per-candidate storage estimates")
    queued = [row for row in jobs.status(ledger, run_id) if row["state"] == "queued"
              and (attempt_ids is None or row["attempt_id"] in attempt_ids)]
    if not queued:
        raise Conflict("No queued candidate for this run")
    manager = Supervisor(ledger._store, join=True)
    workers = []
    for row in queued:
        aid = row["attempt_id"]
        request = dict(instance=ledger._store.instance, epoch=manager._epoch, aid=aid,
                       site=site, estimates=estimates)
        path = ledger._store.root / (aid + ".log")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags, 0o600), "ab") as log:
            ledger_store._private(path)
            # stdout inherits this open file description across exec and
            # keeps the lock even after the launching client disconnects.
            try:
                fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            worker = subprocess.Popen([interpreter, "-IB", entry],
                                      stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                                      cwd=ledger._store.root, env=env,
                                      start_new_session=True, umask=0o077)
        workers.append(worker)
        with worker.stdin as stream:
            stream.write(json.dumps(request).encode("ascii"))
    return workers


def _serve(ledger, *, instance, epoch, aid, site, estimates):
    import managed_resources as resources
    if instance != ledger._store.instance:
        raise Conflict("Different ledger instance")
    manager = Supervisor(ledger._store, join=True)
    if epoch != manager._epoch:
        raise Conflict("Stale launch")
    with ledger._store.transaction() as db:
        row = manager._expect(db, aid, "queued")
        frozen = json.loads(row["snapshot"])

    def observe():
        return resources.observe(ledger, frozen)

    worker = managed_unit.current(instance, aid)
    while True:
        try:
            # A cheap, read-only rejection avoids repeated installation
            # probes while a sibling owns the only slot. Reserve rechecks.
            with ledger._store.transaction() as db:
                manager._expect(db, aid, "queued")
                active = _active(db)
                limits = json.loads(db.execute("SELECT limits FROM pool").fetchone()[0])
                limits.setdefault("max_groups", 1)
            charges = resources.costs(frozen, **estimates)
            active.append(dict(attempt_id=aid, project=row["project"], state="reserved",
                               uncertain=False, volumes=volume_costs(charges), budget=frozen["budget"]))
            check_capacity(limits, active, observe())
            manager.reserve(aid, site=site, observation=observe, costs=charges)
            break
        except CapacityError:
            # A waiting sibling is outside the charged unit. A cancellation
            # or takeover changes the next transactional state check.
            time.sleep(1)
    try:
        manager.register(aid, worker)
        while True:
            try:
                token = manager.grant(aid, worker, site=site, observation=observe)
                break
            except CapacityError:
                time.sleep(1)
        jobs.Session(manager, aid, worker).run(token, site=site, observation=observe)
    except Exception as exc:
        with ledger._store.transaction("interrupted") as db:
            jobs._unknown(db, aid, type(exc).__name__)
        raise
    finally:
        from managed_views import refresh
        refresh(ledger, row["run_id"])


def _main():
    request = json.load(sys.stdin)
    sys.stdin.close()
    ledger = Ledger()
    try:
        _serve(ledger, **request)
    except Conflict:
        # Queued cancellation can win before the first observation.
        with ledger._store.transaction() as db:
            row = db.execute("SELECT outcome FROM units WHERE attempt_id=?", (request["aid"],)).fetchone()
        if not row or row["outcome"] != "cancelled":
            raise


if __name__ == "__main__":
    _main()
