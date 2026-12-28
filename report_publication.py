"""Publish through the full-project V5 gate. No scheduler, dispatch or compute calls."""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
import time

import module_options
import nmrflow as v5
from project_staging import require_pbs_project
from project_views import atomic_text
import report_store as store
from runtime_files import _checked, _read_member, runtime_paths


def render_resources():
    root = Path(__file__).resolve().parent
    return {name: v5.digest(root / name) for name in sorted(runtime_paths(pbs=False))
            if name.endswith((".json", ".py")) or name == "VERSION"}


@contextmanager
def _locked(output, candidates, *, reclaim):
    # Only retry entry. Retrying an exception from a renderer could publish twice.
    deadline = time.monotonic() + 30
    with ExitStack() as locks:
        while True:
            try:
                handles = locks.enter_context(v5.postprocess_lock(output, candidates, reclaim=reclaim))
                break
            except v5.GateBusy:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.1)
        yield handles


def _job(project):
    cfg = json.loads(_read_member(project, "job.json"))
    names = [row["id"] for row in cfg["candidates"]]
    v5.require(names and all(re.fullmatch(r"[A-Za-z0-9_-]+", cid) for cid in names)
               and len(set(cid.casefold() for cid in names)) == len(names), "Invalid project candidates")
    _checked(project / cfg["output"], directory=True)
    return v5.resolve_calculation_paths(cfg, project)


def _dependencies(project, cfg, mode, verdict, handles):
    output = Path(cfg["output"])
    approved = _job(project)
    v5.require(v5.calculation_config(cfg) == v5.calculation_config(approved),
               "Calculation or project candidate set changed")
    candidates = {}
    if mode == "managed":
        import local_project
        from project_staging import LOCAL_RECEIPT
        receipt = local_project._read_record(project, LOCAL_RECEIPT, "freeze_id")
        v5.require(receipt["freeze_id"] == verdict["freeze_id"]
                   and receipt["files"] == local_project._inventory(project)
                   and set(verdict["verified"]) == {c["id"] for c in approved["candidates"]},
                   "Frozen project changed during publication")
    for c in approved["candidates"]:
        cid = c["id"]
        run = output / cid
        if mode == "managed":
            import attempt_artifacts as artifacts
            seal = artifacts.inventory(project, cid, guarded=True, lock_handle=handles[cid])
            record = verdict["candidates"][cid]
            v5.require(artifacts.digest(seal) == record["digest"], "Managed evidence changed")
            candidates[cid] = dict(attempt=record["attempt_id"], seal=record["digest"],
                                   manifest=seal["files"]["conformers.json"])
            continue
        files = store.inventory(run)
        v5.require(v5.candidate_complete(run, {"config": cfg, "candidate": c}),
                   "Missing or stale candidate: " + cid)
        if mode == "replay":
            from candidate_evidence import inspect_candidate
            inspect_candidate(project, cid)
        source = Path(c["input"])
        from sampling import sdf_reference
        sdf = sdf_reference(source)
        inputs = dict(input_sha256=v5.digest(source))
        if sdf and sdf != source:
            inputs["sdf_sha256"] = v5.digest(sdf)
        identity = json.loads((run / "state.json").read_bytes())["identity"]
        if "input_sha256" in identity:
            v5.require(all(identity.get(k) == inputs.get(k) for k in ("input_sha256", "sdf_sha256")),
                       "Candidate input changed: " + cid)
        candidates[cid] = dict(manifest=files["conformers.json"]["sha256"],
                               artifacts=store.fingerprint(files), **inputs)
    return candidates


def _render(project, cfg, stage, final, samples):
    from report_evidence import render_sample
    from report_validation import validate_report
    rows = []
    for sample in samples:
        name = sample["sample"]
        v5.require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name), "Invalid sample")
        folder = stage / name
        inputs = "_inputs_" + name
        render_sample(project, cfg, sample, folder, stage / inputs, source=str(final / name))
        checks = validate_report(folder, cfg, Path(cfg["output"]), paired=sample["paired"])
        modules = {k: v["status"] for k, v in sample["module_evidence"].items()}
        rows.append(dict(sample=name, folder=name, paired=sample["paired"], validation=checks,
                         shift_status=sample["shift_status"], module_status=modules,
                         status="complete", report=name + "/诊断报告.html",
                         result=(final / name).relative_to(project).as_posix(),
                         inputs=(final / inputs).relative_to(project).as_posix()))
    index = dict(run=final.name, status="complete", samples=rows)
    atomic_text(stage / "batch.json", store.encoded(index) + "\n")
    return rows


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


def _publish(project, mode, *, requested=None, verdict=None, data_dir=None, prediction=False,
             callback=False, analysis=None, batch_settings=None):
    import project_console
    import report_evidence

    project = Path(project).resolve()
    job = _job(project)
    output = Path(job["output"])
    if requested is not None:
        requested = v5.resolve_calculation_paths(deepcopy(requested), project)
        v5.require(v5.calculation_config(requested) == v5.calculation_config(job),
                   "Requested calculation differs from full project")
    with _locked(output, job["candidates"], reclaim=mode == "pbs") as handles:
        _, base, settings = project_console.sync(project, write=False)
        resolved = v5.resolve_calculation_paths(base, project)
        cfg = requested if requested is not None and not callback else resolved
        if analysis is not None:
            cfg = dict(cfg, module_analysis={**cfg.get("module_analysis", {}), **analysis})
        module_options.validate(cfg)
        v5.require(v5.calculation_config(cfg) == v5.calculation_config(job), "Changed project")
        evidence_root = Path(data_dir).absolute() if data_dir is not None else project

        def snapshot():
            deps = _dependencies(project, cfg, mode, verdict, handles)
            _, current, ini = project_console.sync(project, write=False)
            v5.require(current == base and ini == settings, "Project settings changed")
            samples = report_evidence.plan(evidence_root, cfg, batch_settings or ini, prediction=prediction)
            return dict(schema=1, candidates=deps, authority=mode, prediction=prediction,
                        config=cfg, resources=render_resources(), samples=samples,
                        freeze_id=verdict["freeze_id"] if verdict else None)

        def render(stage, final, samples):
            return _render(project, cfg, stage, final, samples)

        manifest = store.publish(project, snapshot, render)
        return _views(project, cfg, manifest, callback=callback)


def publish_pbs(project, cfg, *, prediction=False, callback=False, settings=None):
    """Internal adapter, after the manual queue guard or at the end of a PBS batch."""
    require_pbs_project(project)
    return _publish(project, "pbs", requested=cfg, prediction=prediction, callback=callback,
                    batch_settings=deepcopy(settings))


def replay(project, *, data_dir=None, prediction=False, analysis=None):
    """Strict offline inspection of historical V5 results, never an admission or upgrade."""
    require_pbs_project(project)
    return _publish(project, "replay", data_dir=data_dir, prediction=prediction, analysis=analysis)


def publish_local(ledger, run_id, *, site, data_dir=None, prediction=False, analysis=None):
    """Bind one full freeze across all runs. Run assess before taking the native gates."""
    import managed_recovery as recovery
    with ledger._store.transaction() as db:
        row = recovery._project(db, run_id)
    with ledger._store.claims(row["project"]):
        verdict = recovery.assess(ledger, run_id, site=site)
        v5.require(verdict["state"] == "succeeded" and verdict["verified"]
                   and set(verdict["verified"]) == set(verdict["candidates"]),
                   "Every frozen candidate must be verified")
        return _publish(Path(row["root"]), "managed", verdict=verdict, data_dir=data_dir,
                        prediction=prediction, analysis=analysis)
