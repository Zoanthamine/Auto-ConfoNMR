"""Preview, freeze or verify a Studio project from a trusted local installation.

No scheduler, worker, execution permit or import from the target workflow.
"""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys

import effective_plan
from init_project import write_table_templates
import nmrflow
import personal_site
import portable_archive as archive
import project_console as pc
import project_config_reader as reader
from nmrflow import project_rules
from project_staging import LOCAL_RECEIPT, destination, staged_project
from runtime_files import _checked, _read_member, copy_runtime, runtime_paths
import site_doctor
import verified_ensemble
from site_probes import file_info, fingerprint
from task_requirements import quick_conformers, requirements


def _site(site):
    site = personal_site.validate_site(deepcopy(site))
    if "work_root" not in site:
        raise ValueError("Select a local work_root")
    site.pop("preferences", None)  # The plan already has an explicit resource request.
    return site


def _probe(site, cfg):
    modules = cfg["modules"]
    if quick_conformers(modules):
        task, selection = "quick", None
    else:
        task = "refine"
        selection = {k: modules[k] for k in ("base", "coupling", "spectra", "noe", "ecd")}
        if selection["ecd"]:
            selection["ecd_methods"] = modules["ecd_methods"]
    xyz = "input_energy_model" in cfg
    report = site_doctor.diagnose(site, task + "-xyz" if xyz else task, modules=selection,
                                  project_report=True, **({"with_sdf": True} if xyz else {}))
    if report["status"] not in ("ready", "unverified"):
        issues = [k for k, v in report["items"].items() if v["status"] != "ok"]
        raise ValueError("Blocked site: " + ", ".join(issues))
    return report


def _prepare(files, site, options):
    if any(not archive.is_studio_data(name) for name in files):
        raise ValueError("Expected only Studio data from portable_archive")
    draft = effective_plan.resolve_plan(files, **options)
    report = _probe(site, draft["config"])
    return effective_plan.bind_site(draft, report["fingerprint"]), report


def preview(files, *, site, **options):
    """Use current limits, request and optional P04 edits. No project is created."""
    return _prepare(dict(files), _site(site), options)[0]


def _tools(site, cfg):
    """Re-read selected executables independently, before any repeat probe."""
    needed = requirements(cfg["modules"], sampling="input_energy_model" not in cfg,
                          authoritative=True, project_report=True)
    names = set(needed["tools"])
    names.add("isostat")  # Also frozen and verified when the supplied ensemble skips sampling.
    if "crest" in names and "xtb" in site["software"]:
        names.add("xtb")
    missing = names - site["software"].keys()
    if missing:
        raise ValueError("Missing local tool: " + ", ".join(sorted(missing)))
    software = {key: site["software"][key] for key in sorted(names)}
    paths = dict(software, python=site["python"])
    if "openmpi" in paths:
        paths["openmpi"] = Path(paths["openmpi"]) / "bin/mpirun"
    if "xtb" in paths:
        if "xtb_data" not in site:
            raise ValueError("Missing local xtb_data")
        paths["xtb_data"] = Path(site["xtb_data"]) / "param_gfn2-xtb.txt"
    tools = {name: file_info(path) for name, path in paths.items()}
    del software["isostat"]  # V5 loads the frozen resource, never a job-specified command.
    return software, tools


def _digest(root, name):
    return hashlib.sha256(_read_member(root, name)).hexdigest()


def _inventory(project):
    """Index known roots only. Never traverse a path supplied by the receipt."""
    names = ["plan.json", "job.json", "project.ini", "模块选择.json", "计算方案.md", "程序版本SHA256.json"]
    names.extend(name for name in archive.TABLES if (project / name).exists())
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


def _validate(project, plan, cfg, tools, *, expected_files=None):
    hashes = _inventory(project)
    if expected_files is not None and hashes != expected_files:
        raise ValueError("Frozen files have changed")
    nmrflow.validate_config(cfg)
    _, synced, _ = reader.read_project(project, rules=project_rules(), frozen=True)
    if synced != cfg:
        raise ValueError("Frozen job differs from the approved plan and site")
    for name, expected in plan["input_sha256"].items():
        if name != archive.MANIFEST and hashes.get(name) != expected:
            raise ValueError("Changed Studio input: " + name)
    runtime = {name.removeprefix("workflow/"): digest for name, digest in hashes.items()
               if name.startswith("workflow/")}
    expected = {name: _digest(pc.ROOT, name) for name in runtime_paths(pbs=False)}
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


def _save(path, data):
    pc.atomic_text(path, json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def _render(project, files, site, plan, cfg):
    workflow = project / "workflow"
    copy_runtime(pc.ROOT, workflow, pbs=False)
    source = Path(site["software"]["isostat"])
    helper = workflow / "resources/isostat"
    helper.write_bytes(_read_member(source.parent, source.name))
    helper.chmod(0o755)
    (project / "inputs").mkdir()
    for name, text in files.items():
        if name != archive.MANIFEST:
            (project / name).write_bytes(text.encode("utf-8"))
    write_table_templates(project)
    _save(project / "plan.json", plan)
    _save(project / "job.json", cfg)
    pc.atomic_text(project / "project.ini", pc.settings_text(cfg, plan=plan))
    pc.write_module_selection(project, cfg)
    pc.publish_overview(project, cfg, plan=plan)
    (project / "参数预览").mkdir()
    pc.preview_inputs(project, cfg, workflow, plan=plan)
    pc.manifest(project, workflow)


def _inside(project, site):
    if Path(site["work_root"]).resolve(strict=True) not in project.parents:
        raise ValueError("Project must be inside the selected work_root")


def create(project, files, *, plan_id, site, accept_changes=False, accept_concurrency=False,
           before_publish=None, **options):
    """Recompute before consuming consent. Only a complete project gets its final name."""
    site = _site(site)
    final = destination(project, pc.ROOT)
    _inside(final, site)
    files = dict(files)
    plan, report = _prepare(files, site, options)
    effective_plan.check_confirmation(plan_id, plan, accept_changes, accept_concurrency)
    if options.get("ensemble") is not None:
        files.update(verified_ensemble.extra_files(options["ensemble"]))
    software, tools = _tools(site, plan["config"])
    for name, tool in tools.items():
        if name in report["items"] and report["items"][name]["sha256"] != tool["sha256"]:
            raise ValueError("Tool changed during site check: " + name)
    cfg = dict(plan["config"], software=software)
    with staged_project(final) as stage:
        _render(stage, files, site, plan, cfg)
        hashes = _validate(stage, plan, cfg, tools)
        receipt = dict(schema_version=1, backend="local", root=str(final), plan_id=plan_id,
                       site=site["id"], site_fingerprint=report["fingerprint"],
                       status=report["status"], tools=tools, files=hashes)
        receipt["freeze_id"] = fingerprint(receipt)
        _save(stage / LOCAL_RECEIPT, receipt)
        if before_publish is not None:
            before_publish()  # A local host may withdraw consent before the exclusive rename.
    return receipt


def _read_record(project, name, key):
    record = json.loads(_read_member(project, name))
    if not isinstance(record, dict) or record.get(key) != fingerprint({k: v for k, v in record.items() if k != key}):
        raise ValueError("Invalid frozen record: " + name)
    return record


def _snapshot_files(project, site):
    site = _site(site)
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
    software, tools = _tools(site, plan["config"])
    for key in tools:
        if receipt["tools"].get(key) != tools[key]:
            raise ValueError("Changed local tool: " + key)
    cfg = dict(plan["config"], software=software)
    _validate(project, plan, cfg, tools, expected_files=receipt["files"])
    return receipt, site, cfg


def read_snapshot(project, *, site):
    """Observe frozen files and tool identities. Does not exercise live capabilities."""
    return _snapshot_files(project, site)[0]


def check(project, *, site):
    """Compare the trusted installation and re-probe the current local site.

    A matching digest is evidence of consistency, never an execution permit.
    """
    receipt, site, cfg = _snapshot_files(project, site)
    report = _probe(site, cfg)
    if report["fingerprint"] != receipt["site_fingerprint"] or report["status"] != receipt["status"]:
        raise ValueError("Changed site fingerprint or status")
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("preview", "create", "check"):
        command = actions.add_parser(action, allow_abbrev=False)
        command.add_argument("--site", required=True, help="Saved personal site ID")
        if action != "check":
            command.add_argument("--export", type=Path, required=True, help="Studio ZIP or manifest")
            command.add_argument("--options", type=Path, required=True, help="Local P04 planning options JSON")
            command.add_argument("--ensemble", type=Path, help="Complete GFN2 source for a new refinement")
            command.add_argument("--ensemble-sha256", help="Independently approved source digest")
        if action == "create":
            command.add_argument("--plan-id", required=True)
            command.add_argument("--accept-changes", action="store_true")
            command.add_argument("--accept-concurrency", action="store_true")
        if action != "preview":
            command.add_argument("project", type=Path)
    args = parser.parse_args(argv)
    site = personal_site.load_site(args.site)
    with redirect_stdout(sys.stderr):
        if args.action == "check":
            result = check(args.project, site=site)
        else:
            if args.export.suffix.lower() == ".zip":
                with args.export.open("rb") as stream:
                    files = archive.read_zip(stream.read(archive.MAX_ZIP_BYTES + 1),
                                             strict_transfer=args.ensemble is not None)
            else:
                files = archive.read_directory(args.export, strict_transfer=args.ensemble is not None)
            options = json.loads(args.options.read_text(encoding="utf-8-sig"))
            allowed = {"limits", "request", "edits", "append_methods", "recommend_polyol", "report_preferences"}
            if not isinstance(options, dict) or not {"limits", "request"} <= options.keys() <= allowed:
                raise ValueError("Missing or unknown local planning options")
            if (args.ensemble is None) != (args.ensemble_sha256 is None):
                raise ValueError("Specify both --ensemble and --ensemble-sha256")
            if args.ensemble is not None:
                options["ensemble"] = verified_ensemble.load(args.ensemble, args.ensemble_sha256)
            if args.action == "preview":
                result = preview(files, site=site, **options)
            else:
                result = create(args.project, files, plan_id=args.plan_id, site=site, **options,
                                accept_changes=args.accept_changes, accept_concurrency=args.accept_concurrency)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        sys.exit("Cannot freeze or verify project: " + str(exc))
