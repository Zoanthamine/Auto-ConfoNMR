"""Coordinate full-project report snapshots under the supplied publication lock."""
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import re

import module_options
from project_config_reader import require_pbs_project
from project_files import atomic_text
from report_index import inventory
from report_origin import encoded, fingerprint, require_origin
from science_config import calculation_config, resolve_calculation_paths
from science_runtime import digest, require


@dataclass(frozen=True)
class PublicationPorts:
    job: Callable[[Path], dict]
    complete: Callable[..., bool]
    dependencies: Callable
    verify_runtime: Callable
    resources: Callable[[], dict]
    render: Callable
    commit: Callable
    views: Callable


def recorded(project, cfg, *, complete):
    from sampling_chemistry import sdf_reference
    output = Path(cfg["output"])
    candidates = {}
    for c in cfg["candidates"]:
        cid = c["id"]
        run = output / cid
        files = inventory(run)
        require(complete(run, {"config": cfg, "candidate": c}),
                   "Missing or stale candidate: " + cid)
        # A manifest can carry absolute log paths. All logs read by V5 must
        # belong to the candidate and frame covered by the digest above.
        manifest = json.loads((run / "conformers.json").read_bytes())
        for record in manifest["records"]:
            frame = record["id"]
            require(re.fullmatch(r"c[0-9]+", frame), "Invalid conformer identifier")
            for kind in ("nmr", "coupling", "ecd"):
                for method, value in (record.get(kind) or {}).items():
                    stage = method if kind == "coupling" else kind + method
                    path = Path(value)
                    expected = run / "conformers" / frame / stage
                    require(path.parent == expected and path.relative_to(run).as_posix() in files,
                               "Property log outside candidate frame: " + cid)
        source = Path(c["input"])
        sdf = sdf_reference(source)
        inputs = dict(input_sha256=digest(source))
        if sdf and sdf != source:
            inputs["sdf_sha256"] = digest(sdf)
        identity = json.loads((run / "state.json").read_bytes())["identity"]
        if "input_sha256" in identity:
            require(all(identity.get(k) == inputs.get(k) for k in ("input_sha256", "sdf_sha256")),
                       "Candidate input changed: " + cid)
        candidates[cid] = dict(manifest=files["conformers.json"]["sha256"],
                               artifacts=fingerprint(files), **inputs)
    return candidates


def render_samples(project, cfg, stage, final, samples, *, score_dp5):
    from report_evidence import render_sample, validate_snapshot
    from report_validation import validate_report
    for sample in samples:
        name = sample["sample"]
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name), "Invalid sample")
        folder = stage / name
        inputs = "_inputs_" + name
        render_sample(project, cfg, sample, folder, stage / inputs, source=str(final / name),
                      score_dp5=score_dp5)
    # A later sample must never overwrite an earlier one after its validation.
    before = inventory(stage)
    rows = []
    for sample in samples:
        name = sample["sample"]
        folder = stage / name
        inputs = "_inputs_" + name
        validate_snapshot(stage / inputs, sample, cfg)
        checks = validate_report(folder, cfg, Path(cfg["output"]), paired=sample["paired"])
        modules = {k: v["status"] for k, v in sample["module_evidence"].items()}
        rows.append(dict(sample=name, folder=name, paired=sample["paired"], validation=checks,
                         shift_status=sample["shift_status"], module_status=modules,
                         status="complete", report=name + "/诊断报告.html",
                         result=(final / name).relative_to(project).as_posix(),
                         inputs=(final / inputs).relative_to(project).as_posix()))
    require(before == inventory(stage), "Report changed during validation")
    index = dict(run=final.name, status="complete", samples=rows)
    atomic_text(stage / "batch.json", encoded(index) + "\n")
    return rows, before


def publish(ports: PublicationPorts, project, mode, *, requested=None, verify=None, freeze_id=None, data_dir=None, prediction=False,
             callback=False, analysis=None, batch_settings=None, read_settings, publication_lock):
    import report_evidence

    project = Path(project).resolve()
    job = ports.job(project)
    output = Path(job["output"])
    if requested is not None:
        requested = resolve_calculation_paths(deepcopy(requested), project)
        require(calculation_config(requested) == calculation_config(job),
                   "Requested calculation differs from full project")
    with publication_lock(output, job["candidates"], complete=ports.complete, reclaim=mode == "pbs") as handles:
        _, base, settings = read_settings(project)
        resolved = resolve_calculation_paths(base, project)
        cfg = requested if requested is not None and not callback else resolved
        if analysis is not None:
            cfg = dict(cfg, module_analysis={**cfg.get("module_analysis", {}), **analysis})
        module_options.validate(cfg)
        require(calculation_config(cfg) == calculation_config(job), "Changed project")
        evidence_root = Path(data_dir).absolute() if data_dir is not None else project

        def snapshot():
            if mode == "pbs":
                require_pbs_project(project)
                ports.verify_runtime(project)
            deps = ports.dependencies(project, cfg, handles, verify)
            _, current, ini = read_settings(project)
            require(current == base and ini == settings, "Project settings changed")
            samples = report_evidence.plan(evidence_root, cfg, batch_settings or ini, prediction=prediction)
            inputs = dict(schema=1, candidates=deps, authority=mode, prediction=prediction,
                          config=cfg, resources=ports.resources(), samples=samples,
                          freeze_id=freeze_id)
            require_origin(inputs, mode, freeze_id=freeze_id)
            return inputs

        def render(stage, final, samples):
            return ports.render(project, cfg, stage, final, samples)

        manifest = ports.commit(project, snapshot, render)
        return ports.views(project, cfg, manifest, callback=callback)
