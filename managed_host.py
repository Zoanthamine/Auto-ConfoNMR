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

from ledger_capacity import CapacityError
from ledger_dispatch import Supervisor
from local_ledger import Conflict, Ledger
import managed_jobs as jobs
import managed_unit


def _environment():
    return {key: value for key, value in os.environ.items()
            if not key.startswith(("PBS_", "NMR_", "PYTHON"))}


def launch(ledger, run_id, *, site, output_bytes, scratch_bytes):
    """Start watchers only. The Linux ledger is the durable readback interface."""
    if sys.platform != "linux":
        raise ValueError("Native Linux supervision required")
    from personal_site import validate_site
    site = validate_site(site)
    estimates = dict(output_bytes=output_bytes, scratch_bytes=scratch_bytes)
    if any(type(n) is not int or n <= 0 for n in estimates.values()):
        raise ValueError("Expected positive per-candidate storage estimates")
    queued = [row for row in jobs.status(ledger, run_id) if row["state"] == "queued"]
    if not queued:
        raise Conflict("No queued candidate for this run")
    manager = Supervisor(ledger._store, join=True)
    workers = []
    for row in queued:
        aid = row["attempt_id"]
        request = dict(instance=ledger._store.instance, epoch=manager._epoch, aid=aid,
                       site=site, estimates=estimates)
        with (ledger._store.root / (aid + ".log")).open("ab") as log:
            worker = subprocess.Popen([sys.executable, "-IB", str(Path(__file__).resolve())],
                                      stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                                      cwd=ledger._store.root, env=_environment(),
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
            charges = resources.costs(frozen, **estimates)
            manager.reserve(aid, site=site, observation=observe, costs=charges)
            break
        except CapacityError:
            # A waiting sibling is outside the charged unit. A cancellation
            # or takeover changes the next transactional state check.
            time.sleep(1)
    try:
        manager.register(aid, worker)
        token = manager.grant(aid, worker, site=site, observation=observe)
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
