"""Publish through the full-project V5 gate. No scheduler, dispatch or compute calls."""
from copy import deepcopy
import json
from pathlib import Path
import re
import sys

import module_options
import nmrflow as v5
from project_config_reader import read_project, require_pbs_project
from project_files import atomic_text
from publication_case import PublicationPorts, publish, recorded, render_samples
import report_store as store
from evidence_files import _checked, _read_member
from runtime_files import runtime_paths, verify_report_runtime


def render_resources():
    root = Path(__file__).resolve().parent
    return {name: v5.digest(root / name) for name in sorted(runtime_paths(pbs=False))
            if name.endswith((".json", ".py")) or name == "VERSION"}


def _job(project):
    cfg = json.loads(_read_member(project, "job.json"))
    names = [row["id"] for row in cfg["candidates"]]
    v5.require(names and all(re.fullmatch(r"[A-Za-z0-9_-]+", cid) for cid in names)
               and len(set(cid.casefold() for cid in names)) == len(names), "Invalid project candidates")
    _checked(project / cfg["output"], directory=True)
    return v5.resolve_calculation_paths(cfg, project)


def _dependencies(project, cfg, handles, verify):
    approved = _job(project)
    v5.require(v5.calculation_config(cfg) == v5.calculation_config(approved),
               "Calculation or project candidate set changed")
    if verify is not None:
        return verify(project, approved, handles)
    return _recorded(project, approved)


def _recorded(project, cfg):
    return recorded(project, cfg, complete=v5.candidate_complete)


def _render(project, cfg, stage, final, samples):
    from dp5_single import auto_score
    return render_samples(project, cfg, stage, final, samples, score_dp5=auto_score)


def _views(project, cfg, manifest, *, callback):
    # Legacy text and batch indexes are convenience views of an already committed version.
    version, samples = manifest["version"], manifest["samples"]
    root = project / "results" / version
    conformers = module_options.options(cfg)["base"] == "conformers"
    result = dict(run=version, version=version, input_sha256=manifest["input_sha256"],
                  samples=samples, status="complete")
    if len(samples) == 1 and not samples[0]["paired"]:
        result["status"] = "conformers_only" if conformers else "prediction"
        if "paired_experiment" in samples[0]["module_status"].values():
            result["status"] = "partial_comparison"
        result["report"] = str(root / samples[0]["report"])
    try:
        if callback:
            marker = Path(cfg["output"]) / "automatic_postprocess.json"
            atomic_text(marker, store.encoded(dict(status="complete", result=result)) + "\n")
        if result["status"] in ("prediction", "conformers_only"):
            title = "构象" if conformers else "预测"
            atomic_text(project / "最终结果" / f"最新_{title}报告位置.txt", result["report"] + "\n")
        else:
            atomic_text(project / "results/latest_batch.json", (root / "batch.json").read_text(encoding="utf-8"))
            for row in samples:
                path = project / "最终结果" / ("最新_" + row["sample"] + "_结果位置.txt")
                atomic_text(path, str(project / row["result"]) + "\n")
    except OSError as exc:
        print("正式报告已发布，兼容视图待刷新：" + str(exc), file=sys.stderr)
    return result


def _publish(project, mode, *, requested=None, verify=None, freeze_id=None, data_dir=None, prediction=False,
             callback=False, analysis=None, batch_settings=None, read_settings, publication_lock):
    ports = PublicationPorts(job=_job, complete=v5.candidate_complete,
                             dependencies=_dependencies, verify_runtime=verify_report_runtime,
                             resources=render_resources, render=_render, commit=store.publish,
                             views=_views)
    return publish(ports, project, mode, requested=requested, verify=verify, freeze_id=freeze_id,
                   data_dir=data_dir, prediction=prediction, callback=callback, analysis=analysis,
                   batch_settings=batch_settings, read_settings=read_settings,
                   publication_lock=publication_lock)


def project_reader():
    from functools import partial
    return partial(read_project, rules=v5.project_rules())


def publish_pbs(project, cfg, *, prediction=False, callback=False, settings=None):
    """Internal adapter, after the manual queue guard or at the end of a PBS batch."""
    require_pbs_project(project)
    return _publish(project, "pbs", requested=cfg, prediction=prediction, callback=callback,
                    batch_settings=deepcopy(settings), read_settings=project_reader(),
                    publication_lock=store.publication_lock)
