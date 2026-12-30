"""S04. The only Python worker in the disposable frozen PBS workflow.

Run from a private copy with -I -B -S. Never evaluate -c, import the
user's workflow, call a scheduler, load a module or execute an input file.
"""
import json
import os
from pathlib import Path
import stat
import sys


VERSIONS = dict(compiler=1, mpi=4, python=312, xtb=6, crest=3, orca=7)
REQUIRES = {"mpi": ["compiler"], "orca": ["mpi"], "crest": ["xtb"]}


def member(root, name="", *, directory=False, optional=False):
    """Only fixed child names. Refuse links at every level, even dangling ones."""
    path = root
    parts = Path(name).parts
    if Path(name).anchor or ".." in parts:
        raise ValueError("Invalid simulation member")
    for index, part in enumerate(("", *parts)):
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            if optional and index == len(parts):
                return path
            raise
        folder = index < len(parts) or directory or not parts
        if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (not stat.S_ISDIR(info.st_mode) if folder
                    else not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
            raise ValueError("Unsafe simulation member")
    return path


def validate(job):
    if (job.get("source") != "synthetic" or job.get("id") != "1.pbs.test"
            or job.get("assigned") != ["A", "B"] or job.get("candidates") != ["A", "B", "C"]
            or job.get("cores") != 4 or job.get("memory_gb") != 12
            or type(job.get("partial")) is not bool):
        raise ValueError("Unrecognized simulated allocation")


def emit(root, event, **details):
    with member(root, "trace.jsonl", optional=True).open("a", encoding="utf8") as stream:
        print(json.dumps(dict(source="synthetic", event=event, **details)), file=stream)


def rejection(root, job):
    nodefile = member(root, "compute/nodes", optional=True)
    if not nodefile.is_file():
        return "nodefile"
    nodes = nodefile.read_text(encoding="ascii").split()
    if len(nodes) < job["cores"]:
        return "slots"
    if len(set(nodes)) != 1:
        return "split"
    memory = member(root, "compute/meminfo").read_text(encoding="ascii").split()
    if int(memory[1]) <= (job["memory_gb"] + 4) * 1024**2:
        return "memory"
    if (not member(root, "shared", directory=True, optional=True).is_dir()
            or not member(root, "shared/input", optional=True).is_file()):
        return "shared"
    if member(root, "compute/scratch/mount").read_bytes() != b"exec":
        return "noexec"
    compute = json.loads(member(root, "compute/modules.json").read_bytes())
    login = json.loads(member(root, "login/modules.json").read_bytes())
    for name, version in VERSIONS.items():
        if name not in compute:
            return "login-only"
        for role in (login, compute):
            tool = role.get(name, {})
            if tool.get("version") != version:
                return "mpi" if name == "mpi" else "version"
            if tool.get("licensed") is not True:
                return "license"
            if tool.get("source") != "synthetic" or tool.get("requires") != REQUIRES.get(name, []):
                return "prerequisite"
    return None


def dispatch(root, argv):
    """Emulate only the four exact invocations in the pinned shell template."""
    project = root / "job"
    config = member(root, "job/job.json")
    flow = str(project / "workflow/nmrflow.py")
    views = str(project / "workflow/project_views.py")
    job = json.loads(config.read_bytes())
    validate(job)
    if argv == ["-c", 'import json,sys;print(json.load(open(sys.argv[1], encoding="utf-8"))["cores"])',
                str(config)]:
        print(job["cores"])
        return 0
    if argv == [views, str(project), "--copy"]:
        emit(root, "finish")
        return 0
    if argv == [flow, "check", str(config)]:
        reason = rejection(root, job)
        emit(root, "check", reason=reason)
        return 2 if reason else 0
    if argv != [flow, "run", str(config), "--candidates", "A:B"]:
        raise ValueError("Unapproved invocation")
    if rejection(root, job):
        raise ValueError("Invalid allocation")
    if tuple(member(root, "results", directory=True).iterdir()):
        raise ValueError("Unexpected prior result")
    for candidate in job["assigned"]:
        failed = job["partial"] and candidate == "B"
        emit(root, "worker", candidate=candidate, failed=failed)
        if failed:
            return 3
        result = dict(source="synthetic", sample="S", candidate=candidate, job=job["id"])
        with (root / "results" / candidate).open("xb") as stream:
            stream.write(json.dumps(result).encode("ascii"))
    return 0


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    if (not root.name.startswith("confonmr-sim-nodes-")
            or Path.cwd() != root / "compute"
            or os.environ["PBS_O_WORKDIR"] != str(root / "compute")
            or os.environ["PBS_NODEFILE"] != str(root / "compute/nodes")
            or os.environ["PBS_JOBID"] != "1.pbs.test"
            or os.environ["JOB_CONFIG"] != str(root / "job/job.json")):
        raise SystemExit("Not a disposable node fixture")
    raise SystemExit(dispatch(root, sys.argv[1:]))
