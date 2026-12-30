"""Host-only report adapters. Ledger code never travels with a project snapshot."""
from pathlib import Path

import attempt_artifacts as artifacts
from candidate_evidence import inspect_candidate
import local_project
import managed_recovery as recovery
import report_store
from nmrflow import require
from project_staging import LOCAL_RECEIPT, require_pbs_project
from report_publication import _publish, _recorded, project_reader


def _historical_project(project):
    require_pbs_project(project)
    report_store.check_historical_snapshot(Path(project))


def replay(project, *, data_dir=None, prediction=False, analysis=None):
    """Strict historical V5 replay, never an admission or a receipt upgrade."""
    _historical_project(project)

    def verify(root, cfg, handles):
        _historical_project(root)
        for candidate in cfg["candidates"]:
            inspect_candidate(root, candidate["id"])
        return _recorded(root, cfg)

    return _publish(project, "replay", read_settings=project_reader(), verify=verify, data_dir=data_dir,
                    prediction=prediction, analysis=analysis, publication_lock=report_store.publication_lock)


def publish_local(ledger, run_id, *, site, data_dir=None, prediction=False, analysis=None,
                  expected_version=...):
    """Assess all runs before taking native locks, then check seals under those locks."""
    with ledger._store.transaction() as db:
        row = recovery._project(db, run_id)
    with ledger._store.claims(row["project"]):
        # All managed publishers take this lock. None explicitly means first publication.
        if expected_version is not ...:
            from local_ledger import Conflict
            root = Path(row["root"])
            try:
                (root / "results/latest.json").lstat()
            except FileNotFoundError:
                current = None
            else:
                current = report_store.latest(root)["version"]
            if current != expected_version:
                raise Conflict("Report version changed")
        verdict = recovery.assess(ledger, run_id, site=site)
        require(verdict["state"] == "succeeded" and verdict["verified"]
                and set(verdict["verified"]) == set(verdict["candidates"]),
                "Every frozen candidate must be verified")

        def verify(root, cfg, handles):
            receipt = local_project._read_record(root, LOCAL_RECEIPT, "freeze_id")
            require(receipt["freeze_id"] == verdict["freeze_id"]
                    and receipt["backend"] == "local" and receipt["site"] == site["id"]
                    and receipt["root"] == str(root)
                    and receipt["files"] == local_project._inventory(root)
                    and set(verdict["verified"]) == {c["id"] for c in cfg["candidates"]},
                    "Frozen project changed during publication")
            if "experiment.csv" not in receipt["files"]:
                require(prediction is True and data_dir is None, "A zero-peak freeze is prediction-only")
            candidates = {}
            for cid in verdict["verified"]:
                seal = artifacts.inventory(root, cid, guarded=True, lock_handle=handles[cid])
                record = verdict["candidates"][cid]
                require(artifacts.digest(seal) == record["digest"], "Managed evidence changed")
                candidates[cid] = dict(attempt=record["attempt_id"], seal=record["digest"],
                                       manifest=seal["files"]["conformers.json"])
            return candidates

        return _publish(Path(row["root"]), "managed", read_settings=project_reader(), verify=verify, freeze_id=verdict["freeze_id"],
                        data_dir=data_dir, prediction=prediction, analysis=analysis,
                        publication_lock=report_store.publication_lock)
