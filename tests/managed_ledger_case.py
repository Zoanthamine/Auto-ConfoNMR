"""Private Linux supervisor with a fixed synthetic workload, no site or V5."""
from pathlib import Path
import sys
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from ledger_fixtures import NOW, verified
from local_ledger import Ledger
import managed_jobs
import managed_unit
from managed_unit_case import start


def launch(row, site):
    return start("detached")


if __name__ == "__main__":
    run = sys.argv[1]
    shared = sys.argv[2:] == ["sibling"]
    base = Path.cwd().parent if shared else Path.cwd()
    with patch("ledger_store._directory", return_value=base / "state"), \
            patch("local_ledger.verified_project", side_effect=verified), \
            patch("managed_jobs._spawn", side_effect=launch):
        ledger = Ledger()
        aid = ledger.attempts(run)[0]["attempt_id"]
        from ledger_dispatch import Supervisor
        manager = Supervisor(ledger._store, join=True) if shared else ledger.supervise()
        worker = managed_unit.current(ledger._store.instance, aid)
        manager.reserve(aid, **NOW)
        manager.register(aid, worker)
        token = manager.grant(aid, worker, **NOW)
        managed_jobs.Session(manager, aid, worker).run(token, **NOW)
