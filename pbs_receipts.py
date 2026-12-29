"""PBS project records. Callers hold the shared project gate during mutations.

The intent log supplies request identity even when no scheduler ID came back.
It never replaces or repairs historical scheduler receipts. Only a confirmed
rejection can release an uncertain batch without a matching full job ID.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import tempfile

from pbs_qstat import job_record_exists, read_job_record, valid_job_id


JOURNAL = "pbs-requests.json"
REQUIRED = ".pbs-requests-required"
TSV = "workflow/submissions.tsv"
HISTORY = "提交记录.json"
LEGACY = "SUBMISSION.json"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def file_digest(path):
    if not job_record_exists(path):
        raise FileNotFoundError(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def binding(project):
    """Bind the journal to the original root, frozen site and caller."""
    config = project / "workflow/config/cluster.json"
    return dict(project=str(project.resolve(strict=True)), user=getpass.getuser(),
                uid=os.getuid() if hasattr(os, "getuid") else None,
                server=os.getenv("PBS_SERVER"), site=file_digest(config) if job_record_exists(config) else None)


@dataclass
class Records:
    jobs: dict
    tsv: list
    history: list
    conflicts: list
    requests: list

    def check(self):
        if self.conflicts:
            raise ValueError("提交记录冲突，待核实：" + "、".join(self.conflicts))

    def pending(self):
        for request in self.requests:
            for index, row in enumerate(request["batches"]):
                if state(row) == "unknown":
                    yield request, index

    def clear(self):
        self.check()
        if any(self.pending()):
            raise ValueError("存在无回执的提交意图，待核实，禁止重提")


def state(batch):
    return batch["events"][-1]["state"] if batch["events"] else "unsent"


def plan_id(plan):
    # The INI synchronizer can normalize JSON whitespace. Confirm semantic
    # settings first and pin the exact resulting bytes at dispatch as well.
    return digest({key: val for key, val in plan.items() if key not in ("request", "batches", "config_sha256")})


def event(batch, result, note, *, job=None, manual=False):
    if result not in ("accepted", "rejected", "unknown") or (result == "accepted") != (job is not None):
        raise ValueError("核实结论与作业号不匹配")
    if job is not None and not valid_job_id(job):
        raise ValueError("须提供完整作业号")
    if not isinstance(note, str) or not note.strip() or len(note) > 512 or not note.isprintable():
        raise ValueError("须提供核实依据，限单行 512 字")
    if state(batch) not in ("unsent", "unknown"):
        raise ValueError("批次已有确认结论")
    batch["events"].append(dict(state=result, job_id=job, note=note, manual=manual,
                                operator=getpass.getuser(), time=datetime.now(timezone.utc).isoformat()))


def _read_requests(project):
    path = project / JOURNAL
    required = job_record_exists(project / REQUIRED)
    if not job_record_exists(path):
        if required:
            raise ValueError("提交意图丢失，待核实")
        return []
    if not required or (project / REQUIRED).read_bytes() != b"1\n":
        raise ValueError("提交意图标记缺失，待核实")
    data = read_job_record(path)
    if (not isinstance(data, dict) or set(data) != {"v", "requests", "sha256"} or data["v"] != 1
            or not isinstance(data["requests"], list) or not data["requests"]
            or data["sha256"] != digest(data["requests"])):
        raise ValueError("提交意图损坏，待核实")
    owner = binding(project)
    seen = set()
    try:
        for number, request in enumerate(data["requests"]):
            groups = request["groups"]
            if (request["sequence"] != number or request["request"] != plan_id(request)
                    or request["owner"] != owner or not groups
                    or len(groups) != len(request["batches"])):
                raise ValueError("提交意图与工程、站点、用户或批次不符")
            stopped = False
            for group, batch in zip(groups, request["batches"]):
                entries = batch["events"]
                if (not group or not isinstance(entries, list) or (entries and stopped)
                        or (entries and entries[0]["state"] != "unknown")):
                    raise ValueError("批次顺序异常")
                for index, entry in enumerate(entries):
                    job = entry["job_id"]
                    if (entry["state"] not in ("unknown", "accepted", "rejected")
                            or (entry["state"] == "accepted") != (job is not None)
                            or (job is not None and (not valid_job_id(job) or job.lower() in seen))
                            or (index and entries[index - 1]["state"] != "unknown")
                            or entry["operator"] != owner["user"] or not entry["note"] or not entry["time"]):
                        raise ValueError("批次回执异常")
                    if job:
                        seen.add(job.lower())
                stopped = state(batch) != "accepted"
            if stopped and state(batch) == "unknown" and number != len(data["requests"]) - 1:
                raise ValueError("未确认请求之后存在新请求")
    except (TypeError, AttributeError, KeyError, IndexError) as exc:
        raise ValueError("无法读取提交意图，待核实") from exc
    return data["requests"]


def load(project):
    project = Path(project)
    result = Records({}, [], [], [], [])
    claims = {}

    def remember(row, source):
        job = row.get("job_id") if isinstance(row, dict) else None
        if not valid_job_id(job):
            raise ValueError("无法确认旧作业状态，暂不提交：" + str(job))
        key = job.lower()
        previous = result.jobs.setdefault(key, dict(job_id=job, sources=[]))
        if source not in previous["sources"]:
            previous["sources"].append(source)
        for field in ("config_sha256", "candidates", "request", "batch"):
            if field in row and previous.setdefault(field, row[field]) != row[field]:
                result.conflicts.append(job)
        if "request" in row:
            claim = (str(row["request"]), str(row.get("batch")))
            if claims.setdefault(claim, key) != key:
                result.conflicts.append(job)

    if job_record_exists(project / HISTORY):
        result.history = read_job_record(project / HISTORY)
        if not isinstance(result.history, list):
            raise ValueError("提交记录格式异常，请先核对：" + str(project / HISTORY))
        for row in result.history:
            remember(row, HISTORY)
    if job_record_exists(project / LEGACY):
        row = read_job_record(project / LEGACY)
        remember(row, LEGACY)
        old = [entry for entry in result.history if "request" not in entry]
        if old and row["job_id"].lower() != old[-1]["job_id"].lower():
            result.conflicts.append(LEGACY)
    path = project / TSV
    if job_record_exists(path):
        for line in path.read_text(encoding="utf-8").splitlines():
            fields = line.split("\t")
            if len(fields) != 3 or not fields[0] or not fields[2]:
                raise ValueError("底层提交台账格式异常，请先核对：" + str(path))
            if Path(fields[2]) != project.resolve() / "job.json":
                result.conflicts.append(TSV)
            remember({"job_id": fields[1]}, TSV)
            result.tsv.append(fields[1])
    result.requests = _read_requests(project)
    claimed = set()
    for request in result.requests:
        for i, batch in enumerate(request["batches"]):
            if batch["events"]:
                claimed.add(claim_name(request, i))
                count = batch.get("tsv_count")
                if (type(count) is not int or not 0 <= count <= len(result.tsv)
                        or digest(result.tsv[:count]) != batch.get("tsv_prefix")):
                    result.conflicts.append(TSV)
            if state(batch) == "accepted":
                job = batch["events"][-1]["job_id"]
                remember(dict(job_id=job, request=request["request"], batch=i,
                              config_sha256=request["config_sha256"], candidates=request["groups"][i]), JOURNAL)
                if "tsv_index" in batch:
                    pos = batch["tsv_index"]
                    if type(pos) is not int or pos != count or result.tsv[pos:pos+1] != [job]:
                        result.conflicts.append(TSV)
    if any(JOURNAL not in row["sources"] and "request" in row for row in result.jobs.values()):
        result.conflicts.append(JOURNAL)
    # A restored older journal must never forget a detached qsub in flight,
    # even when no scheduler ID reached the TSV at all.
    folder = project / "运行日志"
    if os.path.lexists(folder):
        for marker in folder.iterdir():
            if marker.name.startswith("pbs-") and marker.name.endswith(".sent"):
                if (marker.name not in claimed or not job_record_exists(marker)
                        or marker.read_bytes() != b"claimed\n"):
                    result.conflicts.append(marker.name)
    return result


def claim_name(request, index):
    return f"pbs-{request['request']}-{index}.sent"


def sync_directory(folder):
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def persist(project, requests):
    path = project / JOURNAL
    if not job_record_exists(path):
        with (project / REQUIRED).open("xb") as marker:
            marker.write(b"1\n")
            marker.flush()
            os.fsync(marker.fileno())
        sync_directory(project)
    fd, name = tempfile.mkstemp(prefix=".pbs-", dir=project)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(dict(v=1, requests=requests, sha256=digest(requests)), stream,
                      ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        sync_directory(project)
    finally:
        Path(name).unlink(missing_ok=True)
