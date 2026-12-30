"""Reviewed V5 workflow files shared by local and PBS project snapshots."""
import hashlib
import json
import os
from pathlib import Path
import stat


def require_runtime_path(value):
    """Disposable simulator roots are never valid PBS installation inputs."""
    path = Path(value).expanduser()
    for candidate in (path, path.resolve(strict=False)):
        parts = [s.casefold() for s in candidate.parts]
        if (any(s.startswith(("confonmr-sim-", "site-lab-")) for s in parts)
                or ("tests", "simlab") in zip(parts, parts[1:])):
            raise ValueError("模拟测试目录不能用于正式集群配置")


# Keep lazy report dependencies and additive method resources available on
# resume. Site-specific programs and generated settings have separate sources.
_MODULES = """
ann_pra annpra_nmr annpra_tables calibration_profiles cluster_config comparison_audit
conformer_exports coupling coupling_methods diagnostic_report dp5_single ecd ecd_compare
experiment_batch init_project isomer_align model_numbering module_options nmr_assignment
nmrflow noe orca7 pbs_qstat polyol population_sensitivity portable_archive postprocess progress_status
project_console project_config_reader project_options project_staging project_views protocol_options report_structure3d
pbs_receipts pbs_scheduler
report_store report_origin report_publication report_evidence report_validation report_curves
science_runtime workflow_execution workflow_cli workflow_lock
runtime_files sampling sc03_core solvent_options spectrum stereo_enum stereocheck
stereocheck_v03 studio_export task_requirements v5_workbook workflow_log
""".split()
_PROFILES = (
    "v5_registry.json", "tms_6solv.json", "stereocheck_v02_model.json",
    "NMR_fast_dp4plus_stx150.json", "NMR_acc_dp4plus_stx150.json", "NMR_ctrl_dp4plus_stx150.json",
    "sts2020_schemeC_profiles.json", "sts2020_v2_profiles.json", "sts_heavy_exploratory.json",
)
_RESOURCES = (
    "03_orca_opt_tem1.inp", "03_orca_opt_tem2.inp", "04_orca_freq_tem.inp", "05_tem.inp",
    "07_orca_tem01_ecd.inp", "07_orca_tem02_ecd.inp", "07_orca_tem03_ecd.inp",
    "shermo_settings.ini",
)
_COMMON = frozenset({
    "LICENSE", "LICENSE_NOTICE.md", "VERSION", "job.example.json",
    "spectrum_scaling.json", "stereocheck_v03_model.json",
    *(name + ".py" for name in _MODULES),
    *("profiles/v5_orca7/" + name for name in _PROFILES),
    *("resources/" + name for name in _RESOURCES),
})
_PBS = frozenset({"submit.sh", "run_nmr.pbs"})


def runtime_paths(*, pbs):
    """Return relative POSIX names of files supplied by the installation."""
    return _COMMON | _PBS if pbs else _COMMON


def verify_report_runtime(project):
    """Verify installed inputs without following a filename from the project."""
    project = Path(project)
    source = Path(__file__).resolve().parent
    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError("Duplicate frozen runtime entry")
        return dict(items)
    recorded = json.loads(_read_member(project, "程序版本SHA256.json"), object_pairs_hook=unique)
    if not isinstance(recorded, dict):
        raise ValueError("Invalid frozen runtime inventory")
    for name in sorted(runtime_paths(pbs=False)):
        digest = hashlib.sha256(_read_member(project / "workflow", name)).hexdigest()
        if (recorded.get(str(Path(name))) != digest
                or hashlib.sha256(_read_member(source, name)).hexdigest() != digest):
            raise ValueError("Different frozen report runtime: " + name)


def _checked(path, *, directory):
    metadata = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(metadata.st_mode)
            or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Invalid workflow dependency, links and special files are forbidden: {path}")
    return metadata


def _read_member(root, name):
    path = root / name
    try:
        # The caller selects the installation root. Check it and every
        # component below it before opening the named dependency.
        parent = root
        _checked(parent, directory=True)
        for part in Path(name).parts[:-1]:
            parent = parent / part
            _checked(parent, directory=True)
        meta = _checked(path, directory=False)
        with path.open("rb") as stream:
            if not os.path.samestat(meta, os.fstat(stream.fileno())):
                raise ValueError(f"Workflow dependency changed while opening: {name}")
            return stream.read()
    except OSError as exc:
        raise ValueError(f"Cannot read workflow dependency {name}: {exc}") from exc


def copy_runtime(source, workflow, *, pbs):
    """Read all required files before populating a fresh workflow in private staging."""
    root = Path(source).absolute()
    files = {name: _read_member(root, name) for name in sorted(runtime_paths(pbs=pbs))}
    workflow = Path(workflow).absolute()
    _checked(workflow.parent, directory=True)
    workflow.mkdir()
    if pbs:
        (workflow / "config").mkdir()
    for name, content in files.items():
        target = workflow / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content)
        if name in _PBS:
            target.chmod(0o755)
