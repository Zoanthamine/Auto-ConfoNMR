"""Read-only Studio v1 planning. A confirmed plan confers no execution rights."""
from copy import deepcopy
import hashlib
from pathlib import Path
import re

import nmrflow
import orca7
import verified_ensemble
from plan_protocol import plan_protocol, scientific_settings
from resource_budget import plan_budget
from evidence_files import fingerprint
from studio_export import STUDIO_EXPORT_OPTIONS, read_export
from task_requirements import requirements


PLAN_VERSION = 1
ROOT = Path(__file__).resolve().parent


def _structure(name, text, cfg):
    """Compare ordered atoms, stereochemistry, bonds and coordinates, not headers."""
    from rdkit import Chem

    if name.endswith(".sdf"):
        mol = Chem.MolFromMolBlock(text.partition("\n$$$$")[0], removeHs=False)
    else:
        mol = Chem.MolFromPDBBlock(text, removeHs=False, sanitize=False, proximityBonding=False)
    if mol is None or not mol.GetNumConformers():
        raise ValueError(f"No structure coordinates: {name}")
    nmrflow.validate_electrons([atom.GetSymbol() for atom in mol.GetAtoms()], cfg)
    geometry = mol.GetConformer()
    atoms = [(a.GetAtomicNum(), a.GetIsotope(), a.GetFormalCharge(), a.GetNumRadicalElectrons(),
              str(a.GetChiralTag()), list(geometry.GetAtomPosition(a.GetIdx()))) for a in mol.GetAtoms()]
    bonds = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx(), str(b.GetBondType()), str(b.GetStereo()),
              list(b.GetStereoAtoms())) for b in mol.GetBonds()]
    return fingerprint([atoms, sorted(bonds)])


def _templates(cfg):
    needed = requirements(cfg["modules"], sampling="input_energy_model" not in cfg,
                          authoritative=True, project_report=True)
    return {name: nmrflow.digest(ROOT / "resources" / name) for name in needed["templates"]}


def preview_plan(files, *, site_fingerprint, limits, request, edits=None, recommend_polyol=False,
                 append_methods=(), report_preferences=None, ensemble=None):
    """Plan from a fresh portable_archive snapshot and trusted local observations.

    Report preferences and all planning metadata stay outside the V5 job.
    No station probing, directory creation, slot allocation or subprocesses.
    """
    draft = resolve_plan(files, limits=limits, request=request, edits=edits,
                         recommend_polyol=recommend_polyol, append_methods=append_methods,
                         report_preferences=report_preferences, ensemble=ensemble)
    return bind_site(draft, site_fingerprint)


def resolve_plan(files, *, limits, request, edits=None, recommend_polyol=False,
                 append_methods=(), report_preferences=None, ensemble=None):
    """Resolve effective modules first, so the host can probe exactly their dependencies."""
    if report_preferences is not None and not isinstance(report_preferences, dict):
        raise ValueError("Expected report preferences as a mapping")
    budget = plan_budget(limits, request)
    if not isinstance(files, dict) or "studio_export.json" not in files:
        raise ValueError("Expected a Studio export snapshot")
    files = dict(files)
    data, _ = read_export(files)
    options = {key: data[key] for key in (*STUDIO_EXPORT_OPTIONS, "calibration") if key in data}
    candidates = [dict(id=item["id"], input=item.get("sdf", item["input"]))
                  for item in data["candidates"]]
    if budget["concurrent"] > len(candidates):
        raise ValueError("Requested more concurrent groups than candidates")
    protocol = plan_protocol(options, candidates, budget["v5"], edits=edits,
                             recommend_polyol=recommend_polyol, append_methods=append_methods)
    cfg = protocol["config"]
    source = dict(kind="new_sampling", candidates=[
        dict(id=c["id"], input=c["input"],
             structure_sha256=_structure(c["input"], files[c["input"]], cfg))
        for c in candidates])
    comparison = source
    settings = scientific_settings(cfg)
    if ensemble is not None:
        cfg["candidates"] = [dict(id=c["id"], input=f'inputs/{c["id"]}.xyz') for c in candidates]
        cfg["input_energy_model"] = "gfn2"
        source = verified_ensemble.verify(ensemble, files, cfg)
        files.update(verified_ensemble.extra_files(ensemble))
        comparison = dict(kind=source["kind"], energy_model=source["energy_model"],
                          energy_unit=source["energy_unit"], candidates=[
                              dict(structure, records=row["records"], atom_map_sha256=row["atom_map_sha256"])
                              for structure, row in zip(comparison["candidates"], source["candidates"], strict=True)])
        protocol["sampling"] = {}
        # Keep native config fields for V5 identity, but inactive sampling knobs
        # must not change the scientific comparison or the effective stages.
        settings = {k: v for k, v in settings.items() if not k.startswith("sampling")
                    and k not in ("openconf", "fallback_tier")}
        protocol["changes"] = [c for c in protocol["changes"]
                               if not c["field"].startswith(("sampling", "openconf", "fallback_tier"))]
        protocol["changes"].append(dict(field="source", before="new_sampling",
                                        after="verified_ensemble", kind="science"))
    templates = _templates(cfg)
    registry = fingerprint(orca7.REG)
    calibration = fingerprint(orca7.parameters(cfg))
    science = dict(source=comparison, settings=settings, templates=templates,
                   registry=registry, calibration=calibration)
    return dict(version=PLAN_VERSION, source=source,
                input_sha256={k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in files.items()},
                template_sha256=templates, registry_id=registry, calibration_id=calibration,
                budget=budget, **protocol,
                science_id=fingerprint(science), v5_config_id=fingerprint(nmrflow.calculation_config(cfg)),
                report_preferences=deepcopy(report_preferences or {}))


def bind_site(draft, site_fingerprint):
    if not isinstance(site_fingerprint, str) or not re.fullmatch("[0-9a-f]{64}", site_fingerprint):
        raise ValueError("Expected a current site fingerprint")
    plan = dict(draft, site_fingerprint=site_fingerprint)
    plan["plan_id"] = fingerprint(plan)
    return plan


def confirm_plan(plan_id, files, *, accept_changes=False, accept_concurrency=False, **current):
    """Rebuild from current facts. Never take a caller's edited preview as a job."""
    plan = preview_plan(files, **current)
    check_confirmation(plan_id, plan, accept_changes, accept_concurrency)
    return plan


def check_confirmation(plan_id, plan, accept_changes, accept_concurrency):
    """Compare consent with a freshly rebuilt plan. This never authorizes execution."""
    if plan_id != plan["plan_id"]:
        raise ValueError("Plan is stale. Review the new preview.")
    if any(row["kind"] == "science" for row in plan["changes"]) and accept_changes is not True:
        raise ValueError("Confirm the scientific changes for this plan")
    if plan["budget"]["concurrent"] > 1 and accept_concurrency is not True:
        raise ValueError("Confirm concurrent candidates for this plan")
