"""Read the approved local snapshot before opening a ledger transaction."""
import configparser
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re

import effective_plan
import local_project
import nmrflow
import verified_ensemble
from portable_archive import validate_relative_path
from resource_budget import GIB, plan_budget
from runtime_files import _read_member
from site_probes import fingerprint


def _read(project, files, name):
    # Hash exactly the bytes used below, even if a file changed after check().
    raw = _read_member(project, name)
    if hashlib.sha256(raw).hexdigest() != files[name]:
        raise ValueError("Changed frozen file: " + name)
    return raw


def _candidates(project, files, plan, job):
    if plan["source"]["kind"] == "verified_ensemble":
        name = verified_ensemble.MANIFEST
        ensemble = dict(text=_read(project, files, name).decode(), sha256=plan["source"]["sha256"])
        data = verified_ensemble.extra_files(ensemble)
        for item in job["candidates"]:
            cid = item["id"]
            for suffix in ("pdb", "sdf"):
                key = f"inputs/{cid}.{suffix}"
                validate_relative_path(key)
                data[key] = _read(project, files, key).decode()
        for key, text in data.items():
            if (plan["input_sha256"][key] != files[key] or _read(project, files, key) != text.encode()):
                raise ValueError("Different frozen ensemble input")
        source = verified_ensemble.verify(ensemble, data, job)
        if fingerprint(source) != fingerprint(plan["source"]):
            raise ValueError("Frozen ensemble source mismatch")
        return sorted(item["id"] for item in source["candidates"])
    source = []
    seen = set()
    for item in job["candidates"]:
        cid = item["id"]
        pdb, sdf = f"inputs/{cid}.pdb", f"inputs/{cid}.sdf"
        validate_relative_path(pdb)
        name = sdf if sdf in files else pdb
        if (cid.casefold() in seen or item["input"] != name or pdb not in files
                or plan["input_sha256"][name] != files[name]):
            raise ValueError("Invalid frozen candidate")
        seen.add(cid.casefold())
        text = _read(project, files, name).decode("utf-8")
        digest = effective_plan._structure(name, text, job)
        source.append(dict(id=cid, input=name, structure_sha256=digest))
    if not source or plan["source"] != dict(kind="new_sampling", candidates=source):
        raise ValueError("Frozen candidate source mismatch")
    return sorted(item["id"] for item in source)


def _budget(record, job, count):
    # V5 charges whole GiB per candidate. Rebuild all totals and limits
    # from the actual job, including the optional CPU and memory constraints.
    request = dict(cores=job["cores"], memory_bytes=job["memory_gb"] * GIB,
                   orca_maxcore_mb=job["orca_maxcore_mb"], concurrent=record["concurrent"])
    expected = plan_budget(record["limits"], request)
    # JSON equality distinguishes true, 1 and 1.0 where Python equality cannot.
    if expected["concurrent"] > count or fingerprint(expected) != fingerprint(record):
        raise ValueError("Frozen budget differs from the job")
    return expected


def verified_project(project, *, site, freeze_id, observation=False):
    """Bind a trusted caller's explicit freeze ID to ledger inputs, never a permit."""
    if not isinstance(freeze_id, str) or not re.fullmatch("[0-9a-f]{64}", freeze_id):
        raise ValueError("Expected an approved freeze ID")
    try:
        site = deepcopy(site)
        check = local_project.read_snapshot if observation else local_project.check
        receipt = check(project, site=site)
        root = Path(project).resolve(strict=True)
        if (type(receipt["schema_version"]) is not int or receipt["schema_version"] != 1
                or receipt["freeze_id"] != freeze_id or receipt["root"] != str(root)
                or receipt["backend"] != "local" or receipt["site"] != site["id"]):
            raise ValueError("Different local project, site or freeze ID")
        files = receipt["files"]
        plan = json.loads(_read(root, files, "plan.json"))
        job = json.loads(_read(root, files, "job.json"))
        config = {key: value for key, value in job.items() if key != "software"}
        if (type(plan["version"]) is not int or plan["version"] != effective_plan.PLAN_VERSION
                or plan["plan_id"] != receipt["plan_id"]
                or fingerprint(config) != fingerprint(plan["config"])
                or fingerprint(nmrflow.calculation_config(config)) != plan["v5_config_id"]):
            raise ValueError("Different frozen plan or job")
        candidates = _candidates(root, files, plan, job)
        budget = _budget(plan["budget"], job, len(candidates))
        scratch = Path(site.get("scratch_root", root)).resolve(strict=True)
        if not scratch.is_dir():
            raise ValueError("Expected a scratch directory")
        record = dict(project=os.path.normcase(str(root)), freeze_id=freeze_id,
                      candidates=candidates, budget=budget, scratch=str(scratch))
        if plan["source"]["kind"] == "verified_ensemble":
            record["sampling"] = False
        return record
    except (OSError, TypeError, LookupError, AttributeError, OverflowError, RuntimeError,
            configparser.Error) as exc:
        raise ValueError("Cannot verify frozen ledger project") from exc
