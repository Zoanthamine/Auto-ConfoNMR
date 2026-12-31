"""Single PBS adapter for the local command line and a trusted target host.

No transport selection, fallback to local execution, result collection or
publication. The host owns the existing project gate for all mutations.
"""
from datetime import datetime, timezone
import getpass
import hashlib
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

from cluster_config import load_site, scheduler_arguments
from pbs_qstat import JobState, job_record_exists, listed_jobs, read_job_record, valid_job_id
import pbs_qstat
import pbs_receipts as receipts


def torque_queues(project=None):
    """Only the trusted site snapshot can opt into Torque routing."""
    root = Path(__file__).resolve().parent if project is None else Path(project) / "workflow"
    site = root / "config/cluster.json"
    if not site.is_file() or (project is None and root.name != "workflow"):
        return ()
    return tuple(load_site(site)["scheduler"].get("torque_execution_queues", ()))


def query_job(job, *, executable="qstat", env=None, project=None):
    return pbs_qstat.query_job(job, run=subprocess.run, executable=executable, env=env,
                               unfolded=bool(torque_queues(project)))


def inspect_owner(owner):
    """Best-effort diagnosis never turns a foreign lock into a reclaimable one."""
    if owner and owner.get("host") != socket.gethostname() and valid_job_id(owner.get("pbs_job_id")):
        try:
            query_job(owner["pbs_job_id"])
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass


def check_clear(project):
    receipts.load(project).clear()


def guard(project):
    result = subprocess.run(["qstat", "-u", getpass.getuser()], capture_output=True, text=True, timeout=15)
    active = listed_jobs(result.returncode, result.stdout, result.stderr)
    if active is None:
        error = result.stderr.strip() if isinstance(result.stderr, str) else ""
        raise ValueError("调度服务无法核实，暂不提交，防止重复作业：" + (error or "列表回复异常"))
    records = receipts.load(project)
    for name, record in sorted(records.jobs.items()):
        job = record["job_id"]
        # A listing may abbreviate the server. A missing detail record must
        # not override an active row with the same short or qualified name.
        if any(name == other or name.startswith(other + ".") or other.startswith(name + ".")
               for other in map(str.lower, active)):
            raise ValueError("已有作业活动中，拒绝重复提交：" + job)
        state, _ = query_job(job, project=project)
        if state == JobState.ACTIVE:
            raise ValueError("已有作业活动中，拒绝重复提交：" + job)
        if state not in (JobState.TERMINAL, JobState.MISSING):
            raise ValueError("无法确认旧作业状态，暂不提交：" + job)
    records.clear()


def observe(project, *, offline=False):
    """Read-only. Expose both command availability and receipt provenance."""
    records = receipts.load(project)
    labels = {"unsent": "未发送", "unknown": "待核实", "accepted": "已受理", "rejected": "明确拒绝"}
    lines = []
    if records.conflicts:
        lines.append("提交记录冲突，待核实，禁止重提：" + "、".join(records.conflicts))
    for request in records.requests:
        lines.append("请求 " + request["request"])
        for i, batch in enumerate(request["batches"]):
            last = batch["events"][-1] if batch["events"] else {}
            detail = last.get("job_id") or last.get("note", "")
            label = labels[receipts.state(batch)]
            lines.append(f"批次 {i+1} {'/'.join(request['groups'][i])} {label} {detail}")
            if batch.get("cancel"):
                lines.append("整批取消：" + batch["cancel"]["state"])
    for row in records.jobs.values():
        job = row["job_id"]
        lines.append("来源 " + "、".join(row["sources"]))
        if offline:
            lines.append(f"{job} 未查询调度器")
            continue
        try:
            state, result = query_job(job, project=project)
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            lines.append(f"队列查询暂不可用：{job} {exc}")
            continue
        if state == JobState.UNKNOWN:
            lines.append(f"队列作业 {job} 状态无法核实，请检查站点和调度器。")
        elif state == JobState.MISSING:
            lines.append(f"作业 {job} 已不在调度器记录中；请结合PBS结束日志核实退出状态。")
        else:
            lines.append("队列作业：" + job)
            lines.extend(line.strip() for line in result.stdout.splitlines()
                         if re.match(r"\s*(job_state|resources_used\.(?:walltime|cput)|exit_status)\s*=", line))
    return "\n".join(lines) if lines else "尚无提交记录；未查询或提交计算。"


def require_gate(project, *, parent=False):
    gate = project / "运行日志/提交互斥/.workflow.guard/owner.json"
    owner = read_job_record(gate)
    if (owner.get("host") != socket.gethostname() or owner.get("guard_name") != ".workflow.guard"
            or owner.get("pid") != (os.getppid() if parent else os.getpid()) or not owner.get("token")):
        raise ValueError("当前进程未持有工程提交互斥")
    return owner["token"]


def _torque_server(site, owner):
    server = owner["server"]
    if not site["scheduler"].get("torque_execution_queues") or not server:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", server):
        raise ValueError("Invalid Torque server")
    return server


def plan(project, cfg, pending, batch_size, science):
    """Same read-only rendering for the CLI and the target adapter."""
    project = Path(project).resolve()
    records = receipts.load(project)
    records.clear()
    owner = receipts.binding(project)
    config = project / "workflow/config/cluster.json"
    site = load_site(config)
    _torque_server(site, owner)
    args = scheduler_arguments(site, cfg)
    identity = receipts.digest(science)
    prior = {cid for request in records.requests if request["science"] == identity
             for group, batch in zip(request["groups"], request["batches"])
             if receipts.state(batch) == "accepted" for cid in group}
    # Terminal and absent are scheduler observations, not evidence that a
    # previously admitted candidate is authorized for a second submission.
    remaining = [cid for cid in pending if cid not in prior]
    if not remaining:
        raise ValueError("该计算请求已受理，禁止重提")
    if (len(set(remaining)) != len(remaining)
            or any(not re.fullmatch(r"[A-Za-z0-9_-]+", cid) for cid in remaining)):
        raise ValueError("候选编号无效")
    size = max(1, int(batch_size or 1))
    groups = [remaining[i:i+size] for i in range(0, len(remaining), size)]
    result = dict(owner=owner, sequence=len(records.requests), groups=groups, scheduler=args,
                  science=identity, settings=receipts.digest(cfg),
                  subset=len(remaining) < len(cfg["candidates"]) or len(groups) > 1)
    return dict(result, request=receipts.plan_id(result))


def _subset(request, index):
    return ":".join(request["groups"][index]) if request["subset"] else ""


def _ticket(request, index, token):
    return receipts.digest([request["request"], index, token])


def _verify(project, request):
    if (request["request"] != receipts.plan_id(request) or request["owner"] != receipts.binding(project)
            or request["config_sha256"] != receipts.file_digest(project / "job.json")
            or request["settings"] != receipts.digest(read_job_record(project / "job.json"))):
        raise ValueError("提交输入、身份或站点改变，请重新确认")


def dispatch(project, script, approved, write_log):
    """Precommit one uncertain batch before entering its single-use shell helper."""
    project = Path(project).resolve()
    token = require_gate(project)
    records = receipts.load(project)
    records.clear()
    if approved["sequence"] != len(records.requests):
        raise ValueError("请求已处理，请查询原回执")
    request = dict(approved, config_sha256=receipts.file_digest(project / "job.json"),
                   batches=[dict(events=[]) for _ in approved["groups"]])
    records.requests.append(request)
    submitted = []
    for i, batch in enumerate(request["batches"]):
        _verify(project, request)
        before = receipts.load(project)
        before.clear()
        if before.requests != (records.requests if i else records.requests[:-1]):
            raise ValueError("提交记录在确认后发生变化")
        batch["tsv_count"] = len(before.tsv)
        batch["tsv_prefix"] = receipts.digest(before.tsv)
        receipts.event(batch, "unknown", "已登记意图，等待核实")
        receipts.persist(project, records.requests)
        cmd = ["bash", str(script), str(project / "job.json")]
        if request["subset"]:
            cmd.append(_subset(request, i))
        result = subprocess.run(cmd, cwd=str(project), capture_output=True, text=True,
                                input=_ticket(request, i, token) + "\n")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        write_log(project / "运行日志" / ("submit_" + stamp + ".log"), result.stdout + result.stderr)
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        after = receipts.load(project)
        after.check()
        if after.requests != records.requests or after.history != before.history:
            raise ValueError("提交记录在受理时发生变化，待核实")
        if result.returncode:
            reason = None
            if result.returncode == 77 and result.stderr.endswith("PBS: preflight failed before qsub\n"):
                reason = "本地预检未通过，未调用 qsub"
            elif result.returncode == 78 and result.stderr.endswith("PBS: confirmed rejection\n"):
                reason = "站点明确拒绝"
            if reason and after.tsv == before.tsv:
                receipts.event(batch, "rejected", reason + "，详见 submit_" + stamp + ".log")
                receipts.persist(project, records.requests)
            raise ValueError("检查或提交未成功；先查看运行日志/submit文件，不盲目再次提交")
        matches = re.findall(r"^Submitted (\S+)\.(?: Monitor with qstat -f \1)?$", result.stdout, re.M)
        if len(matches) != 1 or not valid_job_id(matches[0]) or matches[0].lower() in before.jobs:
            raise ValueError("提交返回值无法识别；请检查submissions.tsv和队列，禁止直接重提")
        job = matches[0]
        if after.tsv == before.tsv + [job]:
            batch["tsv_index"] = len(before.tsv)
        else:
            raise ValueError("提交回执与 TSV 不匹配，待核实")
        receipts.event(batch, "accepted", "调度器返回作业号", job=job)
        receipts.persist(project, records.requests)
        row = dict(job_id=job, candidates=request["groups"][i])
        submitted.append(row)
        records.history.append(dict(row, submitted=stamp, config_sha256=request["config_sha256"],
                                    request=request["request"], batch=i))
    return submitted, records.history


def _lookup(records, request_id, number):
    records.check()
    for request in records.requests:
        if request["request"] == request_id and type(number) is int and 1 <= number <= len(request["groups"]):
            return request, request["batches"][number - 1]
    raise ValueError("没有对应请求和批次")


def reconcile(project, request_id, number, finding, evidence, *, job=None, authority=None):
    """Record a trusted operator's site finding, without issuing a command."""
    require_gate(project)
    records = receipts.load(project)
    request, batch = _lookup(records, request_id, number)
    if receipts.state(batch) != "unknown":
        raise ValueError("仅可核实未确认的批次")
    _verify(project, request)
    if finding != "unknown":
        # The trusted host binds an authenticated operator source. Neither a
        # project path nor the typing of a local note can supply this capability.
        key = dict(request=request_id, batch=number, owner=request["owner"].copy(),
                   candidates=list(request["groups"][number - 1]))
        if authority is None or not callable(authority):
            raise ValueError("缺少受信站点核实依据")
        proof = authority(request_id, number)
        if (not isinstance(proof, dict)
                or proof != dict(key, finding=finding, job_id=job, reference=evidence,
                                 administrator=proof.get("administrator"))
                or not isinstance(proof["administrator"], str) or not proof["administrator"].strip()):
            raise ValueError("站点核实依据不匹配")
    new = records.tsv[batch["tsv_count"]:]
    if finding != "unknown" and new and (finding != "accepted" or new != [job]):
        raise ValueError("已有 TSV 回执，核实结论冲突")
    if finding == "accepted" and valid_job_id(job):
        row = records.jobs.get(job.lower())
        if row and (not new or row["sources"] != [receipts.TSV]):
            raise ValueError("作业号已有归属")
    receipts.event(batch, finding, evidence, job=job, manual=True)
    if finding != "unknown":
        batch["events"][-1]["administrator"] = proof["administrator"]
        if new:
            batch["tsv_index"] = batch["tsv_count"]
    receipts.persist(project, records.requests)


def cancel(project, request_id, number, job, confirmed_candidates):
    """Target-side action. Require the whole batch and current queue ownership."""
    require_gate(project)
    records = receipts.load(project)
    records.clear()
    request, batch = _lookup(records, request_id, number)
    _verify(project, request)
    if (receipts.state(batch) != "accepted" or batch["events"][-1]["job_id"] != job
            or "cancel" in batch or request["groups"][number - 1] != confirmed_candidates
            or not request["scheduler"]):
        raise ValueError("取消需要核对作业、请求与整批候选，不能重复申请")
    state, details = query_job(job, project=project)
    owners = re.findall(r"^ *Job_Owner\s*=\s*([^@\s]+)@\S+\s*$", details.stdout, re.M)
    queues = re.findall(r"^ *queue\s*=\s*(\S+)\s*$", details.stdout, re.M)
    if (state != JobState.ACTIVE or owners != [request["owner"]["user"]]
            or len(queues) != 1 or f"Job Id: {job}" not in details.stdout.splitlines()
            or not pbs_qstat.queue_matches(request["scheduler"][1], queues[0],
                                           details.stdout, torque_queues(project))):
        raise ValueError("无法核实当前作业、队列或用户，停止取消")
    batch["cancel"] = dict(state="待核实", operator=getpass.getuser(), time=datetime.now(timezone.utc).isoformat())
    receipts.persist(project, records.requests)
    reply = subprocess.run(["qdel", job], capture_output=True, text=True, timeout=15)
    if reply.returncode or reply.stderr.strip() or reply.stdout.strip():
        raise ValueError("未确认取消，请核实原作业")
    batch["cancel"]["state"] = "已发出，等待核实退出"
    receipts.persist(project, records.requests)


def send_one(config, python, check_script, subset):
    """Only called from the gate owner's exec'd child. Never take site args from stdin."""
    path = Path(config).resolve(strict=True)
    project, workflow = path.parent, Path(__file__).resolve().parent
    if (path.name != "job.json" or workflow != project / "workflow" or project != Path.cwd()
            or os.path.lexists(project / "local-freeze.json") or check_script != str(workflow / "nmrflow.py")):
        raise ValueError("提交工程与运行目录不符")
    token = require_gate(project, parent=True)
    records = receipts.load(project)
    records.check()
    ((request, index),) = records.pending()
    _verify(project, request)
    if (sys.stdin.readline().strip() != _ticket(request, index, token)
            or subset != _subset(request, index)):
        raise ValueError("批次未经确认")
    site = load_site(workflow / "config/cluster.json")
    args = scheduler_arguments(site, read_job_record(path))
    if args != request["scheduler"] or python != site["python"]:
        raise ValueError("站点资源或程序与确认不符")
    # No direct invocation of submit.sh can bypass the parent gate. Even two
    # concurrent consumers of a handoff cannot consume the same batch twice.
    marker = project / "运行日志" / receipts.claim_name(request, index)
    with marker.open("xb") as output:
        output.write(b"claimed\n")
        output.flush()
        os.fsync(output.fileno())
    receipts.sync_directory(marker.parent)
    if subprocess.run([python, check_script, "check", config]).returncode:
        print("PBS: preflight failed before qsub", file=sys.stderr)
        return 77
    variables = "JOB_CONFIG=" + config
    server = _torque_server(site, request["owner"])
    if server:
        # Match the server recorded at admission even in a non-login batch shell.
        variables += ",PBS_SERVER=" + server
    if subset:
        tag = hashlib.sha256(subset.encode()).hexdigest()[:8]
        variables += f",CANDIDATE_SUBSET={subset},BATCH_TAG=b_{tag}"
    _verify(project, request)
    require_gate(project, parent=True)
    reply = subprocess.run(["qsub", *args, "-v", variables, str(workflow / "run_nmr.pbs")],
                           text=True, capture_output=True, timeout=60)
    job = reply.stdout.strip()
    if reply.returncode or reply.stderr.strip() or not valid_job_id(job) or job.lower() in records.jobs:
        print(reply.stdout, end="")
        print(reply.stderr, end="", file=sys.stderr)
        # Only an explicit, standalone negative acknowledgement is conclusive.
        # Non-zero exits, timeouts, broken pipes or a mixed reply stay unknown.
        if reply.returncode > 0 and not job and re.fullmatch(
                r"(?:[\w.-]+: )?qsub rejected batch", reply.stderr.strip()):
            print("PBS: confirmed rejection", file=sys.stderr)
            return 78
        return 1
    ledger = project / receipts.TSV
    job_record_exists(ledger)
    with ledger.open("a", encoding="utf-8") as stream:
        stream.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')}\t{job}\t{config}\n")
        stream.flush()
        os.fsync(stream.fileno())
    receipts.sync_directory(workflow)
    print(f"Submitted {job}. Monitor with qstat -f {job}")
    return 0


if __name__ == "__main__":
    try:
        if len(sys.argv) != 5:
            sys.exit(2)
        sys.exit(send_one(*sys.argv[1:]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit("停止：" + str(exc))
