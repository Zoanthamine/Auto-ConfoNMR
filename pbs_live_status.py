"""Observe one approved batch without accepting a path or job id from the GUI."""
import json
import re

import nmrflow
import pbs_qstat
import pbs_receipts
import pbs_scheduler
import report_store
from pbs_site_policy import require
from runtime_files import _read_member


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


def _report(p, spec, job):
    cid = spec["candidate"]
    work = p / "过程文件" / cid
    require(nmrflow.candidate_complete(work))
    receipt = json.loads(_read_member(work, "sampling/receipt.json"))
    require(receipt["source_sha256"] == spec["sha256"])
    pointer = json.loads(_read_member(p, "results/latest.json"))
    manifest = report_store.verified(p / "results", pointer)
    auto = json.loads(_read_member(p, "过程文件/automatic_postprocess.json"))
    kind = "conformers_only" if spec["mode"] == "quick" else "prediction"
    require(auto["status"] == "complete" and auto["result"]["version"] == pointer["version"]
            and auto["result"]["status"] == kind and len(manifest["samples"]) == 1
            and not manifest["samples"][0]["paired"] and _read_member(p, "计算总览.html"))
    log, = (p / "运行日志").glob("run_*.log")
    text = _read_member(p, log.relative_to(p)).decode("utf8", errors="replace")
    require("返回值：0" in text and str(p) in text and job in text and "Workflow stopped" not in text)
    return len(manifest["files"]), len(manifest["attachments"])


def observe(p, spec, plan, proof):
    job = accepted(p, plan)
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
    except (OSError, ValueError, TypeError, KeyError):
        return response("unknown", proof)
    return response("complete", proof, *counts)
