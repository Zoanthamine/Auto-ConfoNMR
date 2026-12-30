"""Host-only report adapters. Ledger code never travels with a project snapshot."""
from functools import partial
from pathlib import Path

import attempt_artifacts as artifacts
import managed_publication
import managed_recovery as recovery
from report_index import latest
from report_publication import _publish, _recorded, project_reader
import report_store


def _publish_locked(project, mode, **options):
    return _publish(project, mode, read_settings=project_reader(),
                    publication_lock=report_store.publication_lock, **options)


def replay(project, *, data_dir=None, prediction=False, analysis=None):
    return managed_publication.replay(
        Path(project), check_history=report_store.check_historical_snapshot,
        recorded=_recorded, publish=_publish_locked, data_dir=data_dir,
        prediction=prediction, analysis=analysis)


def _current(root):
    try:
        (root / "results/latest.json").lstat()
    except FileNotFoundError:
        return None
    return latest(root)["version"]


def publish_local(ledger, run_id, *, site, data_dir=None, prediction=False, analysis=None,
                  expected_version=...):
    with ledger.recovery() as session:
        row = session.project(run_id)
    ports = managed_publication.ManagedPorts(
        claims=ledger.claim_project, current=_current,
        assess=partial(recovery.assess, ledger, run_id), inventory=artifacts.inventory,
        digest=artifacts.digest, publish=_publish_locked)
    return managed_publication.publish_local(
        ports, row["project"], Path(row["root"]), site=site, data_dir=data_dir,
        prediction=prediction, analysis=analysis, expected_version=expected_version)
