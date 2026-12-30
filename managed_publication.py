"""Admission rules for historical replay and publication from a managed freeze."""
from collections.abc import Callable
from dataclasses import dataclass

from candidate_evidence import inspect_candidate
from managed_contract import Conflict
from project_config_reader import LOCAL_RECEIPT, require_pbs_project
from project_freeze import _inventory, _read_record
from science_runtime import require


def replay(project, *, check_history, recorded, publish, data_dir=None, prediction=False, analysis=None):
    """Strict historical V5 replay, never an admission or a receipt upgrade."""
    require_pbs_project(project)
    check_history(project)

    def verify(root, cfg, handles):
        require_pbs_project(root)
        check_history(root)
        for candidate in cfg["candidates"]:
            inspect_candidate(root, candidate["id"])
        return recorded(root, cfg)

    return publish(project, "replay", verify=verify, data_dir=data_dir,
                   prediction=prediction, analysis=analysis)


@dataclass(frozen=True)
class ManagedPorts:
    claims: Callable
    current: Callable
    assess: Callable
    inventory: Callable
    digest: Callable
    publish: Callable


def publish_local(ports: ManagedPorts, project, root, *, site, data_dir=None, prediction=False,
                  analysis=None, expected_version=...):
    """Assess all runs before taking native locks, then check seals under those locks."""
    with ports.claims(project):
        # All managed publishers take this lock. None explicitly means first publication.
        if expected_version is not ... and ports.current(root) != expected_version:
            raise Conflict("Report version changed")
        verdict = ports.assess(site=site)
        require(verdict["state"] == "succeeded" and verdict["verified"]
                and set(verdict["verified"]) == set(verdict["candidates"]),
                "Every frozen candidate must be verified")

        def verify(root, cfg, handles):
            receipt = _read_record(root, LOCAL_RECEIPT, "freeze_id")
            require(receipt["freeze_id"] == verdict["freeze_id"]
                    and receipt["backend"] == "local" and receipt["site"] == site["id"]
                    and receipt["root"] == str(root)
                    and receipt["files"] == _inventory(root)
                    and set(verdict["verified"]) == {c["id"] for c in cfg["candidates"]},
                    "Frozen project changed during publication")
            if "experiment.csv" not in receipt["files"]:
                require(prediction is True and data_dir is None, "A zero-peak freeze is prediction-only")
            candidates = {}
            for cid in verdict["verified"]:
                seal = ports.inventory(root, cid, guarded=True, lock_handle=handles[cid])
                record = verdict["candidates"][cid]
                require(ports.digest(seal) == record["digest"], "Managed evidence changed")
                candidates[cid] = dict(attempt=record["attempt_id"], seal=record["digest"],
                                       manifest=seal["files"]["conformers.json"])
            return candidates

        return ports.publish(root, "managed", verify=verify, freeze_id=verdict["freeze_id"],
                             data_dir=data_dir, prediction=prediction, analysis=analysis)
