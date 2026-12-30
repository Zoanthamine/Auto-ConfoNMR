"""Temporary user state and verified-project doubles for SQLite contract tests."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from resource_budget import GIB, plan_budget


LIMITS = dict(affinity_cores=8, available_bytes=31 * GIB, reserve_bytes=4 * GIB)
REQUEST = dict(cores=4, memory_bytes=12 * GIB, orca_maxcore_mb=2048, concurrent=2)
FREEZE = "a" * 64
NOW = dict(site={}, observation=dict(limits=LIMITS))


def verified(project, *, site, freeze_id):
    name = os.path.normcase(str(Path(project).resolve()))
    request = dict(REQUEST, concurrent=site.get("width", 2))
    return dict(project=name, freeze_id=freeze_id, budget=plan_budget(LIMITS, request),
                candidates=["A", "B"], scratch=name + "-scratch")


class LedgerCase(unittest.TestCase):
    def setUp(self):
        import local_ledger
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / "state"
        self.project = self.root / "first"
        self.other = self.root / "second"
        self.enterContext(patch("ledger_store._directory", return_value=self.state))
        self.verify = self.enterContext(patch("local_ledger.verified_project", side_effect=verified))
        self.db = local_ledger.Ledger.initialize(LIMITS, max_groups=2)

    def admit(self, key="client", candidates=("A", "B"), project=None, **options):
        kwargs = dict(site={}, freeze_id=FREEZE, key=key, candidates=candidates)
        return self.db.admit(project or self.project, **{**kwargs, **options})

    def ids(self, run_id):
        return [row["attempt_id"] for row in self.db.attempts(run_id)]

    def worker(self, number=1):
        from ledger_dispatch import Worker
        return Worker(owner=self.db.owner, instance="test", boot_id="boot",
                      pid=100 + number, start_ticks=123, pgid=100 + number, unit=f"unit-{number}")


class PowerLoss(BaseException):
    pass


def interrupt(point):
    def fail(name):
        if name == point:
            raise PowerLoss(name)
    return patch("ledger_store._checkpoint", side_effect=fail)
