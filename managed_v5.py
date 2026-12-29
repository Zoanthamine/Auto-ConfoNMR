"""The sole child of a managed guardian. Only an approved single V5 run is valid."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger_store as store
from local_ledger import Conflict, Ledger
import managed_jobs as jobs
import managed_unit


def _argv(root, candidate):
    return ["run", str(Path(root) / "job.json"), "--candidate", candidate]


def spawn(row, site):
    """Called after consumption, with the same host site used for all verifications."""
    from managed_host import _environment
    frozen = json.loads(row["snapshot"])
    aid = row["attempt_id"]
    temp = tempfile.mkdtemp(prefix="nmr-" + aid + "-", dir=frozen["scratch"])
    env = _environment()
    env.update(TMPDIR=temp, TMP=temp, TEMP=temp, OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
               OMP_NUM_THREADS=str(frozen["budget"]["v5"]["cores"]))
    if frozen.get("sampling", True) and "xtb" in site["software"]:
        env["PATH"] = str(Path(site["software"]["xtb"]).parent) + os.pathsep + env.get("PATH", "")
        env["XTBPATH"] = site["xtb_data"]
    argv = [site["python"], "-IB", str(Path(__file__).resolve()), *_argv(row["root"], row["candidate"])]
    process = subprocess.Popen(argv, env=env, cwd=temp, stdin=subprocess.PIPE, umask=0o077)
    with process.stdin as stream:
        stream.write(aid.encode("ascii"))
    return process


def _parent(ledger, row):
    return (row["state"] == "consumed" and not row["uncertain"] and row["entry"]
            and json.loads(row["worker"])["pid"] == os.getppid() and jobs._live(ledger, row))


def _enter(ledger, aid, argv):
    with ledger._store.transaction("child") as db:
        row = db.execute("""SELECT a.*,p.root,p.snapshot,u.entry,u.cancelled,u.child
                            FROM attempts a JOIN projects p USING(project)
                            JOIN units u USING(attempt_id) WHERE attempt_id=?""", (aid,)).fetchone()
        if (not row or row["child"] or argv != _argv(row["root"], row["candidate"])
                or not _parent(ledger, row)):
            raise Conflict("No matching managed parent")
        if row["cancelled"]:
            jobs._detail(db, aid, "withheld")
            return None
        child = managed_unit.current(ledger._store.instance, aid)
        db.execute("UPDATE units SET child=? WHERE attempt_id=?", (store.encode(asdict(child)), aid))
        jobs._detail(db, aid, "v5", argv=argv, identity=asdict(child))
        return row, child


def _main():
    aid = sys.stdin.read()
    sys.stdin.close()
    ledger = Ledger()
    entry = _enter(ledger, aid, sys.argv[1:])
    if entry is None:
        return
    row, child = entry
    number = 0

    def event(kind, **values):
        nonlocal number
        number += 1
        with ledger._store.transaction("software") as db:
            now = db.execute("""SELECT a.*,u.entry,u.child,u.cancelled FROM attempts a
                                JOIN units u USING(attempt_id) WHERE attempt_id=?""", (aid,)).fetchone()
            active = (_parent(ledger, now) and now["child"] == store.encode(asdict(child))
                      and managed_unit.current(ledger._store.instance, aid) == child)
            if active and kind == "started" and now["cancelled"]:
                jobs._detail(db, aid, "tool_withheld", number=number)
                accepted = False
            else:
                accepted = jobs._report(db, aid, number, kind, values, active=active)
        if not accepted:
            raise Conflict("Cancelled or stale software event")

    import attempt_artifacts as artifacts
    import nmrflow
    root, cid = Path(row["root"]), row["candidate"]
    artifacts.require_fresh(root, cid)
    finished = False
    try:
        nmrflow._managed_main(root / "job.json", cid, event,
                              freeze_id=json.loads(row["snapshot"])["freeze_id"])
        finished = True
    finally:
        # Only a worker which actually reached a tool in a fresh V5 directory
        # can attest to its outputs. A missing seal never permits adoption.
        if number and (root / "过程文件" / cid / "state.json").is_file():
            digest = artifacts.digest(artifacts.inventory(root, cid))
            with ledger._store.transaction("artifacts") as db:
                now = db.execute("""SELECT a.*,u.entry,u.child FROM attempts a JOIN units u
                                    USING(attempt_id) WHERE attempt_id=?""", (aid,)).fetchone()
                if (not _parent(ledger, now) or now["child"] != store.encode(asdict(child))
                        or managed_unit.current(ledger._store.instance, aid) != child):
                    raise Conflict("Stale managed child")
                jobs._detail(db, aid, "artifacts", digest=digest, finished=finished)


if __name__ == "__main__":
    _main()
