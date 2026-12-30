"""Plan experimental inputs by sample, then render from private copies under the caller's lock."""
from copy import deepcopy
import html
import json
from pathlib import Path
import re

import sample_analysis as batch
import module_options as mo
from science_config import resolve_calculation_paths
from science_runtime import digest, require, save
from evidence_files import _checked, _read_member


def _check(root, path):
    """Check before discovery opens a header or follows a configured filename."""
    relative = path.relative_to(root)
    require(relative.parts and ".." not in relative.parts, "Invalid evidence path")
    try:
        parent = root
        for part in relative.parts[:-1]:
            parent /= part
            _checked(parent, directory=True)
        require(_checked(path, directory=False).st_nlink == 1, "Linked experimental input")
    except FileNotFoundError:
        return False
    return True


def _file(root, path):
    if path and _check(root, path):
        return dict(path=str(path), sha256=digest(path))
    return None


def _discover(root, cfg, settings, enabled):
    """Include independent module samples even when there is no shift CSV."""
    configured = mo.analysis(cfg)
    for section in ("对比", "模块后处理"):
        if settings.has_section(section):
            configured.update({key: value.strip() for key, value in settings.items(section)})
    reserved, overrides = set(), set()
    for key, value in configured.items():
        if not value:
            continue
        for kind, keys in mo.EVIDENCE_FILES.items():
            if key in keys or key.startswith(tuple(k + "_" for k in keys)):
                path = root / value
                present = _check(root, path)
                reserved.add(path)
                if present and enabled[kind] and key.startswith(kind + "_experiment_"):
                    overrides.add(key[len(kind + "_experiment_"):])
        if key in ("experiment", "assignments", "upper_experiment", "upper_assignments",
                   "lower_experiment", "lower_assignments"):
            _check(root, root / value)

    candidates = []
    for path in root.iterdir():
        if not path.name.startswith(("experiment_", "assignments_")) or not path.name.endswith(".csv"):
            continue
        _check(root, path)
        match = re.fullmatch(r"experiment_(j|noe|ecd)_([A-Za-z0-9][A-Za-z0-9_-]*)\.csv", path.name)
        if match and enabled[match[1]] and path not in reserved:
            candidates.append((path, match[2]))

    items = batch.discover(root, settings, allow_empty=True, require_assignments=False,
                           module_paths=reserved) if mo.options(cfg)["base"] == "nmr" else []
    shifts = {item["sample"]: item for item in items}
    shift_paths = {item["experiment"] for item in items}
    for path, name in candidates:
        if path not in shift_paths:
            shifts.setdefault(name, {})
    folded = {name.casefold() for name in shifts}
    require(len(folded) == len(shifts), "Ambiguous sample spelling")
    for name in overrides - folded:
        shifts[name] = {}
    return shifts or {"single": {}}


def plan(project, cfg, settings, *, prediction=False):
    """Return JSON data suitable for hashing. Prediction never probes experiment sources."""
    modules = mo.options(cfg)
    nmr = modules["base"] == "nmr"
    enabled = dict(j=modules["coupling"] or modules["spectra"], noe=modules["noe"], ecd=modules["ecd"])
    if prediction:
        empty = {kind: dict(status="theory_only" if active else "disabled", origin=None,
                            requested={}, files={}) for kind, active in enabled.items()}
        return [dict(sample="single", shift_status="theory_only" if nmr else "disabled", paired=False,
                     prediction=True, shifts={}, module_evidence=empty, ch2=None, traces=[])]

    root = Path(project).absolute()
    _checked(root, directory=True)
    # Reject a linked root first, then match discover()'s resolved paths
    # even when Windows supplied a short (8.3) name for a parent directory.
    root = root.resolve(strict=True)
    # Report-time overrides are effective only for this publication. Keep
    # per-sample selections and the original INI unchanged for the next run.
    if settings.has_section("模块后处理"):
        settings = deepcopy(settings)
        for keys in mo.EVIDENCE_FILES.values():
            for key in keys:
                if key in cfg.get("module_analysis", {}):
                    settings["模块后处理"][key] = cfg["module_analysis"][key]
    items = _discover(root, cfg, settings, enabled)
    traces = []
    if modules["spectra"]:
        for name in mo.analysis(cfg)["anmr_files"].split(","):
            if name.strip():
                trace = _file(root, root / name.strip())
                require(trace, "Missing external spectrum: " + name)
                traces.append(trace)
    multiple = len(items) > 1
    samples = []
    for name in sorted(items, key=str.casefold):
        item = items[name]
        shifts = {key: _file(root, item.get(key)) for key in ("experiment", "assignments")}
        status = "theory_only" if nmr else "disabled"
        if shifts["experiment"]:
            status = ("paired_experiment" if shifts["assignments"] else
                      "auto_sorted_unassigned" if cfg.get("auto_assign_unassigned") else "assignment_required")
        paired = status in ("paired_experiment", "auto_sorted_unassigned")
        evidence = batch.sample_module_evidence(root, cfg, settings, name, multiple, enabled=enabled)
        ch2 = None
        if paired:
            ch2 = _file(root, root / f"ch2_experimental_peaks_{name}.csv")
            if not multiple and not ch2:
                ch2 = _file(root, root / "ch2_experimental_peaks.csv")
        samples.append(dict(sample=name, shift_status=status, paired=paired, prediction=False,
                            root=str(root), shifts=shifts, module_evidence=evidence, ch2=ch2, traces=traces))
    return samples


def _copy(sample, record, target):
    root = Path(sample["root"])
    path = Path(record["path"])
    require(_check(root, path), "Missing evidence: " + path.name)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        stream.write(_read_member(root, path.relative_to(root)))
    require(digest(target) == record["sha256"], "Evidence changed: " + path.name)


def _layout(sample, inputs, cfg):
    """Map evidence to private destinations identically for copying and audit."""
    copies = {}
    for key, record in sample["shifts"].items():
        if record:
            copies[inputs / (key + ".csv")] = record
    if sample["ch2"]:
        copies[inputs / "ch2_experimental_peaks.csv"] = sample["ch2"]
    analysis = mo.analysis(cfg)
    evidence = {}
    for kind, pairing in sample["module_evidence"].items():
        files = {}
        for key in mo.EVIDENCE_FILES[kind]:
            analysis[key] = key + ".csv"
            if key in pairing["files"]:
                files[key] = inputs / analysis[key]
                copies[files[key]] = pairing["files"][key]
        evidence[kind] = dict(status=pairing["status"], origin=pairing["origin"], files=files)
    traces = []
    for index, record in enumerate(sample["traces"]):
        target = Path(f"trace_{index}") / Path(record["path"]).name
        copies[inputs / target] = record
        traces.append(target.as_posix())
    analysis["anmr_files"] = ",".join(traces)
    point = dict(cfg, experiment="experiment.csv", assignments="assignments.csv", module_analysis=analysis,
                 auto_assign_unassigned=sample["shift_status"] == "auto_sorted_unassigned")
    return point, evidence, copies


def _snapshot(sample, inputs, cfg):
    inputs.mkdir()
    point, evidence, copies = _layout(sample, inputs, cfg)
    for path, record in copies.items():
        _copy(sample, record, path)
    save(inputs / "job_post.json", point)
    return point, evidence


def validate_snapshot(inputs, sample, cfg):
    point, _, copies = _layout(sample, inputs, cfg)
    require(json.loads(_read_member(inputs, "job_post.json")) == point, "Changed sample settings")
    check = json.loads(_read_member(inputs, "data_check.json"))
    for key in ("sample", "module_evidence", "shift_status"):
        require(check[key] == sample[key], "Changed sample evidence: " + key)
    for path, record in copies.items():
        require(path.is_file() and digest(path) == record["sha256"], "Missing or changed input: " + path.name)


def check_rendered_sample(folder, paired):
    from diagnostic_report import sample_marker
    page = _read_member(folder, "诊断报告.html").decode("utf8")
    require(page.startswith("<!DOCTYPE html>") and page.endswith("</body></html>")
            and '<section id="downloads">' in page and '<section id="conformers"' in page,
            "Incomplete diagnostic report")
    inputs = folder.parent / ("_inputs_" + folder.name)
    check = json.loads(_read_member(inputs, "data_check.json"))
    sample = html.escape(check["sample"])
    require(sample_marker(folder, digest(inputs / "data_check.json")) in page
            and f"<title>诊断报告 · {sample}</title>" in page
            and f"<h1>Auto-ConfoNMR 诊断报告 · {sample}</h1>" in page,
            "Diagnostic report belongs to a different sample")
    modules = mo.options(json.loads(_read_member(inputs, "job_post.json")))
    # Shift assignments and each module's experimental pairing are independent.
    for module, kind, name, key in (
        ("coupling", "j", "coupling/comparison_status.json", "experiment_status"),
        ("spectra", "j", "spectra/spectrum_protocol.json", "j_experiment_status"),
        ("noe", "noe", "noe/noe_summary.json", "experiment_status"),
        ("ecd", "ecd", "ecd/metadata.json", "experiment_status"),
    ):
        if modules[module]:
            expected = check["module_evidence"][kind]["status"]
            actual = json.loads(_read_member(folder / "module_exports", name))
            require(actual[key] == expected, "Inconsistent sample evidence: " + module)
            if kind == "noe" and expected == "paired_experiment":
                require(actual["status"] in ("comparison_complete", "rdkit_unavailable", "no_hh_pairs"),
                        "Missing NOE comparison")
    if not paired:
        require('id="v5-scores"' not in page and 'data-export-table="rankings"' not in page,
                "Ranking without a shift comparison")
        return
    require('id="v5-scores"' in page, "Missing comparison section")
    for key in ("experiment", "assignments", "ch2_experimental_peaks"):
        expected = check.get(key + "_sha256")
        if expected:
            path = inputs / (key + ".csv")
            require(path.is_file() and digest(path) == expected, "Missing or changed evidence: " + key)


def _conformers(point, output, folder):
    from isomer_align import load_candidate_mol

    ensembles = {}
    for candidate in point["candidates"]:
        cid = candidate["id"]
        manifest = json.loads((output / cid / "conformers.json").read_bytes())
        records = [{key: row[key] for key in ("id", "weight", "geometry")} for row in manifest["records"]]
        representative = max(records, key=lambda row: row["weight"])
        try:
            mol = load_candidate_mol(output, cid, representative["geometry"],
                                     Path(candidate["input"]), point.get("charge", 0))
        except (ImportError, ValueError):
            bonds = []
        else:
            bonds = [[b.GetBeginAtomIdx()+1, b.GetEndAtomIdx()+1] for b in mol.GetBonds()]
        ensembles[cid] = dict(conformers=records, bonds=bonds)
    save(folder / "structure_ensembles.json",
         dict(mode="conformers_only", charge=point.get("charge", 0), candidates=ensembles))


def render_sample(project, cfg, sample, folder, inputs, *, source, score_dp5=None):
    """Render the complete candidate set without taking another lock or writing any pointer."""
    from diagnostic_report import build
    from postprocess import export

    resolved = resolve_calculation_paths(cfg, project)
    output = Path(resolved["output"])
    point, evidence = _snapshot(sample, inputs, resolved)
    name = sample["sample"]
    report = dict(sample=name, source=source, warnings=[])
    if sample["paired"]:
        item = dict(sample=name, experiment=inputs / point["experiment"],
                    assignments=inputs / point["assignments"] if sample["shifts"]["assignments"] else None)
        validate = batch.validate_sample if item["assignments"] else batch.validate_experiment_only
        report.update(validate(item, point, output))
        report["experiment"] = point["experiment"]
        if item["assignments"]:
            report["assignments"] = point["assignments"]
        if sample["ch2"]:
            batch.validate_ch2_peaks(report, inputs / "ch2_experimental_peaks.csv")
    report.update(module_evidence=sample["module_evidence"], shift_status=sample["shift_status"])
    save(inputs / "data_check.json", report)
    # Only the publisher builds a new, staged attachment set. Legacy offline
    # reports and ad-hoc HTML regeneration keep their original relative links.
    report["publish_attachments"] = True
    report["checked_sha256"] = digest(inputs / "data_check.json")
    if sample["paired"]:
        batch.render_comparison(project, point, output, folder, inputs, report, evidence,
                                batch.hydrogen_alignment(project, point), require_report=True,
                                data_dir=inputs, score_dp5=score_dp5)
        return
    if mo.options(point)["base"] == "conformers":
        _conformers(point, output, folder)
    else:
        export(point, output, inputs, destination=folder, run_dp5=False)
        waiting = ("已选择纯预测，未读取实验资料。" if sample["prediction"] else
                   "已有实验峰表，尚缺原子归属。" if sample["shift_status"] == "assignment_required"
                   else "未找到实验核磁位移表。")
        # Keep intent separate from missing assignments and independent module pairs.
        save(folder / "prediction_status.json", dict(waiting=waiting, prediction=sample["prediction"],
                                                     shift_status=sample["shift_status"]))
        status = folder / "comparison_status.json"
        needed = [] if sample["prediction"] else [cfg["assignments"], cfg["experiment"]]
        save(status, dict(json.loads(status.read_bytes()), needed=needed))
    batch._export_sample_modules(point, output, inputs, folder, evidence)
    build(folder, report=report)
