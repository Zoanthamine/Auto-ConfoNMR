"""Preview, freeze or verify a Studio project from a trusted local installation.

No scheduler, worker, execution permit or import from the target workflow.
"""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import json
from pathlib import Path
import sys

from evidence_files import _read_member
import personal_site
import portable_archive as archive
from project_config_reader import LOCAL_RECEIPT
from project_files import atomic_text
import project_freeze
from project_freeze import _digest, _inventory, _read_record
import project_render
from project_staging import destination, staged_project
from runtime_files import copy_runtime, runtime_paths
import site_doctor
import verified_ensemble
from site_probes import file_info
from task_requirements import requirements


ROOT = Path(__file__).resolve().parent


def _site(site):
    site = personal_site.validate_site(deepcopy(site))
    if "work_root" not in site:
        raise ValueError("Select a local work_root")
    site.pop("preferences", None)  # The plan already has an explicit resource request.
    return site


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


def _installation():
    return {name: _digest(ROOT, name) for name in runtime_paths(pbs=False)}


def _validate(project, plan, cfg, tools, *, expected_files=None):
    return project_freeze.verify_files(project, plan, cfg, tools, installation=_installation,
                                       expected_files=expected_files)


def _save(path, data):
    atomic_text(path, json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def _render(project, files, site, plan, cfg):
    workflow = project / "workflow"
    copy_runtime(ROOT, workflow, pbs=False)
    source = Path(site["software"]["isostat"])
    helper = workflow / "resources/isostat"
    helper.write_bytes(_read_member(source.parent, source.name))
    helper.chmod(0o755)
    (project / "inputs").mkdir()
    for name, text in files.items():
        if name != archive.MANIFEST:
            (project / name).write_bytes(text.encode("utf-8"))
    project_render.write_table_templates(project)
    _save(project / "plan.json", plan)
    _save(project / "job.json", cfg)
    atomic_text(project / "project.ini", project_render.settings_text(cfg, plan=plan))
    project_render.write_module_selection(project, cfg)
    project_render.publish_overview(project, cfg, plan=plan)
    (project / "参数预览").mkdir()
    project_render.preview_inputs(project, cfg, workflow, plan=plan)
    project_render.manifest(project, workflow)


class _NativeTarget:
    """The local installation owns every file and probe operation."""
    profile = staticmethod(_site)
    tools = staticmethod(_tools)
    stage = staticmethod(staged_project)
    render = staticmethod(_render)
    save = staticmethod(_save)

    @staticmethod
    def destination(project):
        return destination(project, ROOT)

    @staticmethod
    def diagnose(site, task, **options):
        return site_doctor.diagnose(site, task, **options)

    @staticmethod
    def validate(project, plan, cfg, tools, *, expected_files=None):
        return _validate(project, plan, cfg, tools, expected_files=expected_files)


def preview(files, *, site, **options):
    return project_freeze.preview(files, target=_NativeTarget(), site=site, **options)


def create(project, files, *, plan_id, site, accept_changes=False, accept_concurrency=False,
           before_publish=None, **options):
    return project_freeze.create(project, files, target=_NativeTarget(), plan_id=plan_id, site=site,
                                 accept_changes=accept_changes, accept_concurrency=accept_concurrency,
                                 before_publish=before_publish, **options)


def read_snapshot(project, *, site):
    return project_freeze.read_snapshot(project, target=_NativeTarget(), site=site)


def check(project, *, site):
    return project_freeze.check(project, target=_NativeTarget(), site=site)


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
