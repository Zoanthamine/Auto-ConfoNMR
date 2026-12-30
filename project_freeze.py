"""Confirm a local plan, verify its immutable inputs and publish only a complete project.

The trusted caller supplies the site and installation operations. Neither the plan nor
an imported project can select a probe, a runtime root or a publication method.
"""
import hashlib
import json
import os
from pathlib import Path
from typing import Protocol

import effective_plan
from evidence_files import _checked, _read_member, fingerprint
import nmrflow
import project_config_reader as reader
from project_config_reader import LOCAL_RECEIPT
from project_inputs import MANIFEST, TABLES, is_studio_data
from task_requirements import quick_conformers
import verified_ensemble


class Target(Protocol):
    def profile(self, site): ...
    def diagnose(self, site, task, **options): ...
    def tools(self, site, cfg): ...
    def destination(self, project): ...
    def stage(self, final): ...
    def render(self, project, files, site, plan, cfg): ...
    def validate(self, project, plan, cfg, tools, *, expected_files=None): ...
    def save(self, path, data): ...


def _probe(target, site, cfg):
    modules = cfg["modules"]
    if quick_conformers(modules):
        task, selection = "quick", None
    else:
        task = "refine"
        selection = {k: modules[k] for k in ("base", "coupling", "spectra", "noe", "ecd")}
        if selection["ecd"]:
            selection["ecd_methods"] = modules["ecd_methods"]
    xyz = "input_energy_model" in cfg
    report = target.diagnose(site, task + "-xyz" if xyz else task, modules=selection,
                             project_report=True, **({"with_sdf": True} if xyz else {}))
    if report["status"] not in ("ready", "unverified"):
        issues = [k for k, v in report["items"].items() if v["status"] != "ok"]
        raise ValueError("Blocked site: " + ", ".join(issues))
    return report


def _prepare(target, files, site, options):
    if any(not is_studio_data(name) for name in files):
        raise ValueError("Expected only Studio data from portable_archive")
    draft = effective_plan.resolve_plan(files, **options)
    report = _probe(target, site, draft["config"])
    return effective_plan.bind_site(draft, report["fingerprint"]), report


def preview(files, *, target: Target, site, **options):
    """Use current limits, request and optional P04 edits. No project is created."""
    return _prepare(target, dict(files), target.profile(site), options)[0]


def _digest(root, name):
    return hashlib.sha256(_read_member(root, name)).hexdigest()


def _inventory(project):
    """Index known roots only. Never traverse a path supplied by the receipt."""
    names = ["plan.json", "job.json", "project.ini", "模块选择.json", "计算方案.md", "程序版本SHA256.json"]
    names.extend(name for name in TABLES if (project / name).exists())
    pending = [project / name for name in ("workflow", "inputs", "参数预览")]
    while pending:
        folder = pending.pop()
        _checked(folder, directory=True)
        for path in folder.iterdir():
            if path.is_dir():
                pending.append(path)
            else:
                names.append(path.relative_to(project).as_posix())
    return {name: _digest(project, name) for name in sorted(names)}


def verify_files(project, plan, cfg, tools, *, installation, expected_files=None):
    hashes = _inventory(project)
    if expected_files is not None and hashes != expected_files:
        raise ValueError("Frozen files have changed")
    nmrflow.validate_config(cfg)
    _, synced, _ = reader.read_project(project, rules=nmrflow.project_rules(), frozen=True)
    if synced != cfg:
        raise ValueError("Frozen job differs from the approved plan and site")
    for name, expected in plan["input_sha256"].items():
        if name != MANIFEST and hashes.get(name) != expected:
            raise ValueError("Changed Studio input: " + name)
    runtime = {name.removeprefix("workflow/"): digest for name, digest in hashes.items()
               if name.startswith("workflow/")}
    expected = installation()
    expected["resources/isostat"] = tools["isostat"]["sha256"]
    if runtime != expected:
        raise ValueError("Unexpected or changed workflow dependency")
    if not os.access(project / "workflow/resources/isostat", os.X_OK):
        raise ValueError("Frozen isostat is not executable on the project volume")
    output = project / "过程文件"
    if cfg["output"] != output.name or cfg["output_layout"] != "direct_v1":
        raise ValueError("Unexpected local output location")
    if os.path.lexists(output):
        _checked(output, directory=True)
    for name, digest in plan["template_sha256"].items():
        if runtime.get("resources/" + name) != digest:
            raise ValueError("Changed template: " + name)
    for item in cfg["candidates"]:
        name = item["input"]
        if name not in hashes or not name.startswith("inputs/"):
            raise ValueError("Invalid frozen candidate path")
        for element in nmrflow.validate_input_structure(project / name, cfg):
            if element in nmrflow.UNSUPPORTED_ELEMENTS:
                raise ValueError(nmrflow.UNSUPPORTED_ELEMENTS[element])
    nmrflow.module_preflight(cfg, project, cfg["modules"])
    return hashes


def _inside(project, site):
    if Path(site["work_root"]).resolve(strict=True) not in project.parents:
        raise ValueError("Project must be inside the selected work_root")


def create(project, files, *, target: Target, plan_id, site, accept_changes=False, accept_concurrency=False,
           before_publish=None, **options):
    """Recompute before consuming consent. Only a complete project gets its final name."""
    site = target.profile(site)
    final = target.destination(project)
    _inside(final, site)
    files = dict(files)
    plan, report = _prepare(target, files, site, options)
    effective_plan.check_confirmation(plan_id, plan, accept_changes, accept_concurrency)
    if options.get("ensemble") is not None:
        files.update(verified_ensemble.extra_files(options["ensemble"]))
    software, tools = target.tools(site, plan["config"])
    for name, tool in tools.items():
        if name in report["items"] and report["items"][name]["sha256"] != tool["sha256"]:
            raise ValueError("Tool changed during site check: " + name)
    cfg = dict(plan["config"], software=software)
    with target.stage(final) as stage:
        target.render(stage, files, site, plan, cfg)
        hashes = target.validate(stage, plan, cfg, tools)
        receipt = dict(schema_version=1, backend="local", root=str(final), plan_id=plan_id,
                       site=site["id"], site_fingerprint=report["fingerprint"],
                       status=report["status"], tools=tools, files=hashes)
        receipt["freeze_id"] = fingerprint(receipt)
        target.save(stage / LOCAL_RECEIPT, receipt)
        if before_publish is not None:
            before_publish()  # A local host may withdraw consent before the exclusive rename.
    return receipt


def _read_record(project, name, key):
    record = json.loads(_read_member(project, name))
    if not isinstance(record, dict) or record.get(key) != fingerprint({k: v for k, v in record.items() if k != key}):
        raise ValueError("Invalid frozen record: " + name)
    return record


def _snapshot_files(project, target, site):
    site = target.profile(site)
    project = Path(project).absolute()
    _checked(project, directory=True)
    project = project.resolve(strict=True)
    _inside(project, site)
    receipt = _read_record(project, LOCAL_RECEIPT, "freeze_id")
    if not isinstance(receipt.get("files"), dict):
        raise ValueError("Missing frozen file inventory")
    plan = _read_record(project, "plan.json", "plan_id")
    if (receipt["schema_version"] != 1 or receipt["backend"] != "local" or receipt["root"] != str(project)
            or receipt["site"] != site["id"] or receipt["plan_id"] != plan["plan_id"]
            or receipt["site_fingerprint"] != plan["site_fingerprint"]):
        raise ValueError("Different project root, local site or plan")
    software, tools = target.tools(site, plan["config"])
    for key in tools:
        if receipt["tools"].get(key) != tools[key]:
            raise ValueError("Changed local tool: " + key)
    cfg = dict(plan["config"], software=software)
    target.validate(project, plan, cfg, tools, expected_files=receipt["files"])
    return receipt, site, cfg


def read_snapshot(project, *, target: Target, site):
    """Observe frozen files and tool identities. Does not exercise live capabilities."""
    return _snapshot_files(project, target, site)[0]


def check(project, *, target: Target, site):
    """Compare the trusted installation and re-probe the current local site.

    A matching digest is evidence of consistency, never an execution permit.
    """
    receipt, site, cfg = _snapshot_files(project, target, site)
    report = _probe(target, site, cfg)
    if report["fingerprint"] != receipt["site_fingerprint"] or report["status"] != receipt["status"]:
        raise ValueError("Changed site fingerprint or status")
    return receipt
