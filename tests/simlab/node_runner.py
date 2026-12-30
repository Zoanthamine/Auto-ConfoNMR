"""Render a pinned PBS template, isolate its dependencies and dispatch one batch."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

from project_console import render_pbs
from runtime_files import _read_member
from . import node_environment as modules
from . import node_task, queue


TEMPLATE = "0ef92cd49471c664dda0481a9d5899cd9074cd2f2e55c6b4e742bd6c7a9ef360"
WORKER = "25ee7c8a82795516cba885151c632877bd58daafde5799c4cc1748729f5544ee"
CASES = ("ok", "nodefile", "slots", "split", "memory", "shared", "noexec",
         "mpi", "login-only", "version", "license", "partial")
RUNTIME = b"""CONFONMR_PYTHON=node_python
node_python() { "$SIM_PYTHON" -I -S -B -X utf8 "$WORKFLOW_HOME/node_task.py" "$@"; }
"""
ROOT = Path(__file__).resolve().parents[2]


def pinned(directory, filename, digest):
    data = _read_member(directory, filename).replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Unreviewed node dependency: " + filename)
    return data


def dependencies(root):
    project = root / "job"
    workflow = project / "workflow"
    worker = pinned(Path(__file__).parent, "node_task.py", WORKER)
    template = pinned(ROOT, "run_nmr.pbs", TEMPLATE).decode("utf8")
    script = render_pbs(template, project)
    expected = template.replace("#PBS -N ConfoNMR", "#PBS -N job").replace(
        "'__PROJECT_WORKFLOW__'", shlex.quote(str(workflow)))
    if script != expected:
        raise ValueError("Unexpected scheduler script")
    return {"run_nmr.pbs": script.encode("utf8"), "node_task.py": worker,
            "cluster_runtime.sh": RUNTIME}


def freeze(root):
    node_task.member(root)
    project = root / "job"
    project.mkdir()
    workflow = project / "workflow"
    workflow.mkdir()
    files = dependencies(root)
    for name, data in files.items():
        (workflow / name).write_bytes(data)
    return files


def invoke(root, frozen, job):
    project = node_task.member(root, "job", directory=True)
    workflow = node_task.member(root, "job/workflow", directory=True)
    if frozen != dependencies(root) or set(workflow.iterdir()) != {workflow / name for name in frozen} or any(
            _read_member(workflow, name) != data for name, data in frozen.items()):
        raise ValueError("Changed frozen node workflow")
    node_task.validate(job)
    path = node_task.member(root, "job/job.json")
    if (not root.name.startswith(modules.PREFIX) or json.loads(path.read_bytes()) != job
            or set(project.iterdir()) != {path, workflow}):
        raise ValueError("Unexpected simulation project")
    node_task.member(root, "compute/scratch", directory=True)
    config = str(path)
    subset = ":".join(job["assigned"])
    if not sys.platform.startswith("linux"):
        flow = str(workflow / "nmrflow.py")
        status = node_task.dispatch(root, [flow, "check", config])
        if not status:
            status = node_task.dispatch(root, [flow, "run", config, "--candidates", subset])
        node_task.dispatch(root, [str(workflow / "project_views.py"), str(project), "--copy"])
        return "protocol", status

    # No inherited environment, shell initialization, scheduler or science PATH.
    tools = root / "bin"
    if ":" in str(tools):
        raise ValueError("Ambiguous simulation PATH")
    tools.mkdir()
    for name in ("dirname", "readlink", "mkdir", "tee", "flock"):
        (tools / name).symlink_to(Path("/usr/bin", name).resolve(strict=True))
    for name, value in (("date", "20000101_000000"), ("hostname", "node-sim")):
        path = tools / name
        path.write_bytes(f"#!/bin/bash\necho {value}\n".encode("ascii"))
        path.chmod(0o700)
    workdir = root / "compute"
    env = dict(HOME=str(workdir), TMPDIR=str(workdir / "scratch"), PATH=str(tools), LC_ALL="C.UTF-8",
               SIM_PYTHON=sys.executable, JOB_CONFIG=config, PBS_JOBID=job["id"],
               PBS_NODEFILE=str(workdir / "nodes"), PBS_O_WORKDIR=str(workdir),
               BATCH_TAG="sim01", CANDIDATE_SUBSET=subset)
    run = subprocess.run(["/bin/bash", "--noprofile", "--norc", str(workflow / "run_nmr.pbs")],
                         env=env, cwd=workdir, capture_output=True, timeout=30,
                         stdin=subprocess.DEVNULL)
    if run.returncode not in (0, 2, 3) or not (root / "trace.jsonl").is_file():
        raise RuntimeError(f"Frozen simulation stopped unexpectedly ({run.returncode})")
    return "bash", run.returncode


def allocation(root, fault):
    modules.create(root, "different-node" if fault == "mpi" else "complete", fault)
    (root / "results").mkdir()
    if fault != "shared":
        (root / "shared").mkdir()
        (root / "shared/input").write_bytes(b"synthetic")
    compute = root / "compute"
    names = ["node1"] * 4
    if fault == "slots":
        names = names[:2]
    if fault == "split":
        names[2:] = ["node2"] * 2
    if fault != "nodefile":
        (compute / "nodes").write_text("\n".join(names) + "\n", encoding="ascii")
    kib = 16 * 1024**2 + int(fault != "memory")
    (compute / "meminfo").write_text(f"MemAvailable: {kib} kB\n", encoding="ascii")
    (compute / "scratch").mkdir()
    (compute / "scratch/mount").write_bytes(b"noexec" if fault == "noexec" else b"exec")
    return dict(nodes=names if fault != "nodefile" else None, memory_kib=kib,
                shared=(root / "shared/input").is_file(),
                scratch=(compute / "scratch/mount").read_text(encoding="ascii"),
                compute=modules.discover(root, "compute"), login=modules.discover(root, "login"))


def workers(root):
    trace = (root / "trace.jsonl").read_text(encoding="utf8").splitlines()
    return [json.loads(line) for line in trace]


@contextmanager
def run(fault):
    if fault not in CASES:
        raise ValueError("Unknown node fixture")
    with TemporaryDirectory(prefix=modules.PREFIX) as tmp, queue.open_queue() as q:
        root = Path(tmp).resolve()
        inputs = allocation(root, fault)
        frozen = freeze(root)
        receipt = q.qsub(["A", "B"], queue="sim-cpu")
        job_id = receipt.stdout.strip()
        admission, = q.accepted()
        q.advance(1)
        if (receipt.returncode or job_id != admission["job_id"] or job_id != "1.pbs.test"
                or (admission["site"], admission["user"], admission["queue"])
                != ("lab.invalid", "pbs-user", "sim-cpu")
                or admission["candidates"] != ["A", "B"]
                or "job_state = R" not in q.qstat(job_id).stdout):
            raise ValueError("No matching simulated allocation")
        job = dict(source="synthetic", id=job_id, cores=4, memory_gb=12, candidates=["A", "B", "C"],
                   assigned=admission["candidates"], partial=fault == "partial")
        (root / "job/job.json").write_bytes(json.dumps(job).encode("ascii"))
        layer, code = invoke(root, frozen, job)
        trace = workers(root)
        if trace[0]["event"] != "check" or trace[-1]["event"] != "finish":
            raise ValueError("Incomplete node trace")
        q.advance(2)
        ended = "job_state = F" in q.qstat(job_id).stdout
        results = {p.name: json.loads(p.read_bytes()) for p in sorted((root / "results").iterdir())}
        evidence = dict(layer=layer, template=TEMPLATE, worker=WORKER, source="synthetic",
                        inputs=inputs, job_id=job_id, accepted=len(q.accepted()), events=q.events(),
                        queue_ended=ended, exit_code=code, reason=trace[0]["reason"], trace=trace,
                        ran=[item["candidate"] for item in trace if item["event"] == "worker"],
                        results=results)
        yield evidence, root, q
