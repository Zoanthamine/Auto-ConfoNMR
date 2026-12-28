"""Isolated SQLite client for test_ledger_process. No live worker or user store."""
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch


LOST = 73


def entry(attempt_id):
    # Preserve an independent observation even if the process exits immediately.
    with Path("entries").open("a", encoding="ascii") as target:
        target.write(attempt_id + "\n")
        target.flush()
        os.fsync(target.fileno())


def main(point, index, count):
    from ledger_fixtures import FREEZE, NOW, verified
    from local_ledger import Ledger

    def crash(name):
        if name == point:
            os._exit(LOST)  # No Python unwinding, SQLite close or explicit rollback.

    root = Path.cwd().resolve()
    with (patch("ledger_store._directory", return_value=root / "state"),
          patch("local_ledger.verified_project", new=verified),
          patch("ledger_store._checkpoint", new=crash)):
        db = Ledger()
        if point == "race":
            (root / f"ready-{index}").touch(exist_ok=False)
            deadline = time.monotonic() + 45
            while len(list(root.glob("ready-*"))) < count:
                if time.monotonic() > deadline:
                    raise TimeoutError("SQLite clients did not reach the gate")
                time.sleep(0.02)
        run = db.admit(root / "first", site={}, key="client", freeze_id=FREEZE,
                       candidates=["B", "A"] if index % 2 else ["A", "B"])
        if point == "race":
            print(run)
            return
        if point in ("consume.after_commit", "entry.after"):
            from ledger_dispatch import Worker
            worker = Worker(owner=db.owner, instance="test", boot_id="boot", pid=101,
                            start_ticks=123, pgid=101, unit="unit-1")
            manager = db.supervise()
            aid = db.attempts(run)[0]["attempt_id"]
            manager.reserve(aid, **NOW)
            manager.register(aid, worker)
            permit = manager.grant(aid, worker, **NOW)
            Path("test-permit").write_text(permit, encoding="ascii")
            with patch("ledger_dispatch._simulated_entry", new=entry):
                manager.simulate(aid, worker, permit, **NOW)
        raise AssertionError("Checkpoint not reached: " + point)


if __name__ == "__main__":
    tests = Path(__file__).resolve().parent
    sys.path[:0] = [str(tests.parent), str(tests)]
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
