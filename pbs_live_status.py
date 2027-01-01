"""Observe one approved batch without accepting a path or job id from the GUI."""
from hashlib import sha256
import json
import re

import nmrflow
import orca7
import v62_request
import pbs_qstat
import pbs_receipts
import pbs_scheduler
import report_store
from pbs_site_policy import require
from runtime_files import _checked, _read_member


def response(stage, proof, files=0, attachments=0):
    return dict(stage=stage, proof=proof, files=files, attachments=attachments)


def accepted(project, plan):
    records = pbs_receipts.load(project)
    records.clear()
    require(len(records.requests) == len(records.jobs) == len(records.tsv) == len(records.history) == 1)
    req, = records.requests
    job, = records.jobs.values()
    batch, = req["batches"]
    require(all(req.get(k) == value for k, value in plan.items()))
    require(pbs_receipts.state(batch) == "accepted" and len(job["sources"]) == 3
            and batch["events"][-1]["job_id"] == job["job_id"]
            and job["candidates"] == plan["groups"][0])
    return job["job_id"]


def _science(p, work, spec, result):
    """A committed HTML release can become visible before the final NMR receipt."""
    require(result["candidate"] == spec["candidate"])
    if spec["mode"] == "quick":
        require(result["weight_model"] == "gfn2_electronic_energy"
                and result["dft_selected"] == 0 and not result["nmr_ids"]
                and len(result["records"]) == result["ensemble_total"] > 0)
        return
    cfg = json.loads(_read_member(p, "job.json"))
    if spec["mode"] in v62_request.MODES:
        v62_request.check_job(cfg, v62_request.review(spec))
        ids = result["nmr_ids"]
        rows = {item["id"]:item for item in result["records"]}
        require(len(rows) == len(result["records"]) and 0 < len(ids) == len(set(ids))
                and set(ids) <= rows.keys() and len(rows) <= result["dft_selected"] <= spec["n_dft"]
                and result["weight_model"] == "orca_shermo_free_energy")
        for name in ids:
            _shielding(work, cfg, rows[name])
        return
    row, = result["records"]
    require(cfg["methods"] == ["NMR_fast"] and result["dft_selected"] == 1
            and result["nmr_ids"] == [row["id"]])
    _shielding(work, cfg, row)


def _shielding(work, cfg, row):
    name = row["id"]
    require(re.fullmatch(r"c[0-9]{4,}", name))
    folder = work / "conformers" / name / "nmrNMR_fast"
    log = folder / "nmr.log"
    require(row["nmr"] == {"NMR_fast": str(log)})
    for directory in (work / "conformers", folder.parent, folder):
        _checked(directory, directory=True)
    for leaf in ("nmr.inp", "nmr.log", "receipt.json"):
        require(_checked(folder / leaf, directory=False).st_nlink == 1)
    orca7.read(log, cfg, "NMR_fast", row["geometry"])


def _report(p, spec, job):
    cid = spec["candidate"]
    work = p / "过程文件" / cid
    _checked(work.parent, directory=True)
    _checked(work, directory=True)
    _checked(work / "state.json", directory=False)
    result = json.loads(_read_member(work, "conformers.json"))
    require(nmrflow.candidate_complete(work))
    require(sha256(_read_member(p, f"inputs/{cid}.sdf")).hexdigest() == spec["sha256"])
    if spec["mode"] in v62_request.MODES:
        state = json.loads(_read_member(work, "state.json"))
        require(state["identity"]["input_sha256"] == spec["sha256"])
        cfg = json.loads(_read_member(p, "job.json"))
        require(result["config"] == nmrflow.resolve_calculation_paths(cfg,p))
    else:
        receipt = json.loads(_read_member(work,"sampling/receipt.json"))
        require(receipt["source_sha256"] == spec["sha256"]
                and receipt["output_sha256"] == sha256(_read_member(work, "sampling/gfn2.xyz")).hexdigest())
    _science(p, work, spec, result)
    pointer = json.loads(_read_member(p, "results/latest.json"))
    manifest = report_store.verified(p / "results", pointer)
    auto = json.loads(_read_member(p, "过程文件/automatic_postprocess.json"))
    kind = "conformers_only" if spec["mode"] == "quick" else "prediction"
    require(auto["status"] == "complete" and auto["result"]["version"] == pointer["version"]
            and auto["result"]["status"] == kind and len(manifest["samples"]) == 1
            and not manifest["samples"][0]["paired"] and _read_member(p, "计算总览.html"))
    logs = list((p / "运行日志").glob("run_*.log"))
    if not logs:
        raise FileNotFoundError("Pending worker log")
    log, = logs
    text = _read_member(p, log.relative_to(p)).decode("utf8", errors="replace")
    require("返回值：0" in text and str(p) in text and job in text and "Workflow stopped" not in text)
    return len(manifest["files"]), len(manifest["attachments"])


def observe(p, spec, plan, proof):
    # Reopening a consumed confirmation without three matching records must
    # remain a read-only investigation, including on a fresh desktop session.
    try:
        job = accepted(p, plan)
    except (OSError, ValueError, TypeError, KeyError):
        return response("unknown", proof)
    state, result = pbs_scheduler.query_job(job, project=p)
    if state == pbs_qstat.JobState.MISSING:
        try:
            counts = _report(p, spec, job)
        except (OSError, ValueError, TypeError, KeyError):
            counts = (0, 0)
        return response("missing", proof, *counts)
    if state == pbs_qstat.JobState.UNKNOWN:
        return response("unknown", proof)
    text = result.stdout
    owners = re.findall(r"^ *Job_Owner\s*=\s*([^@\s]+)@\S+\s*$", text, re.M)
    queues = re.findall(r"^ *queue\s*=\s*(\S+)\s*$", text, re.M)
    require(owners == [plan["owner"]["user"]] and f"Job Id: {job}" in text.splitlines()
            and len(queues) == 1 and pbs_qstat.queue_matches(
                plan["scheduler"][1], queues[0], text, pbs_scheduler.torque_queues(p)))
    if state == pbs_qstat.JobState.ACTIVE:
        code, = re.findall(r"^ *job_state\s*=\s*([A-Z])\s*$", text, re.M)
        label = {"R": "running", "Q": "queued", "W": "queued", "E": "finishing"}.get(code, "accepted")
        return response(label, proof)
    exits = re.findall(r"^ *[Ee]xit_status\s*=\s*(-?\d+)\s*$", text, re.M)
    if state != pbs_qstat.JobState.TERMINAL or len(exits) != 1:
        return response("unknown", proof)
    if exits != ["0"]:
        return response("failed", proof)
    try:
        counts = _report(p, spec, job)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        # _read_member wraps a missing dependency in ValueError. Never conflate
        # a delayed file with a mismatched digest or a reported job failure.
        if isinstance(exc, FileNotFoundError) or isinstance(exc.__cause__, FileNotFoundError):
            return response("awaiting", proof)
        return response("unknown", proof)
    return response("complete", proof, *counts)
