"""S05. Reset each run, monitor the Linux process tree, verify observations out of process."""
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from . import oracle


def identity(path):
    s = path.lstat()
    if getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError("Unexpected reparse point")
    return s.st_dev, s.st_ino, stat.S_IFMT(s.st_mode)


@contextmanager
def owned():
    """Only dispose a registered directory when all children have been accounted for."""
    root = Path(tempfile.mkdtemp(prefix='isolated-v5-')).resolve()
    expected = identity(root)
    descriptor = os.open(root, os.O_DIRECTORY | os.O_RDONLY) if os.name == 'posix' else None
    try:
        yield root
    finally:
        try:
            if identity(root) != expected or list(root.iterdir()):
                raise RuntimeError("Unverified workspace retained for review: " + root.name)
            root.rmdir()
        finally:
            if descriptor is not None:
                os.close(descriptor)


def interruption():
    """Abort inside a live fixture, keep a diagnostic copy outside that fixture."""
    from .queue import open_queue
    try:
        with owned() as root, open_queue() as q:
            q.qsub(["control"])
            diagnostic = dict(accepted=q.accepted(), events=q.events())
            path = q.root
            raise InterruptedError("simulated stop")
    except InterruptedError as exc:
        if exc.args != ("simulated stop",):
            raise
    if os.path.lexists(path) or os.path.lexists(root) or len(diagnostic["accepted"]) != 1:
        raise RuntimeError("Unverified interrupted reset")
    return dict(clean=True, retained=diagnostic)


def monitor(lines, root, mode, row):
    """Independently count actual exec and network destinations, including descendants."""
    tools = Counter()
    addresses = Counter()
    system = {"/bin/bash", "/usr/bin/bash", "/usr/bin/env", str(Path(sys.executable))}
    private = {"bash", "python3", "site-python", "dirname", "readlink", "date", "sha256sum",
               "cut", "mkdir", "tee", "hostname", "flock", "qsub", "qstat", "qdel"}
    for raw in lines:
        line = re.sub(r"^\s*(?:\d+\s+)?", "", raw)
        if line.startswith("execveat("):
            raise ValueError("Unexpected execveat")
        if line.startswith('execve('):
            match = re.match(r'execve\("([^"]+)"', line)
            if not match:
                raise ValueError("Incomplete execution observation")
            command = Path(match[1])
            # Read-only dynamic library discovery by the isolated SSH dependency.
            if (str(command) in ("/sbin/ldconfig", "/sbin/ldconfig.real")
                    and f'["{command}", "-p"]' in line):
                tools['library-info'] += 1
                continue
            if str(command) == "ld" and '["ld", "-t", "-o", "/dev/null",' in line and "ENOENT" in line:
                continue
            if (not command.is_absolute() or ".." in command.parts
                    or (str(command) not in system and
                        (command.name not in private or not command.is_relative_to(root)))):
                raise ValueError("Unexpected command " + command.name)
            tools[command.name] += 1
        if line.startswith(("connect(", "bind(", "sendto(", "sendmsg(", "sendmmsg(")):
            if line.startswith("sendto(") and re.search(r', (?:NULL|0), 0\)', line):
                continue  # connected TCP socket, destination was checked on connect
            if 'sa_family=AF_UNIX' in line and '/var/run/nscd/socket' in line:
                continue  # glibc local account lookup
            if not line.startswith(("connect(", "bind(")) or mode == 'commands':
                raise ValueError("Unexpected socket operation")
            if 'sa_family=AF_INET,' not in line or 'inet_addr("127.0.0.1")' not in line:
                raise ValueError("Non-test socket")
            addresses[line.split('(')[0]] += 1
    if not tools or not tools["bash"]:
        raise ValueError("Missing process evidence")
    first = re.match(r"^(\d+)\s+execve\(", lines[0])
    if (not first or 'round_worker.py"' not in lines[0]
            or not any(re.fullmatch(first[1] + r"\s+\+\+\+ exited with 0 \+\+\+", s) for s in lines)
            or not any('transport_endpoint.py"' in s and 'execve(' in s for s in lines)):
        raise ValueError("Incomplete simulation process trace")
    expected = Counter()
    for case in row.get("product", {}).values():
        expected.update(e['command'] for e in case['events'] if e['command'] in ('qstat', 'qsub', 'qdel'))
    for name in ('qstat', 'qsub', 'qdel'):
        oracle.equal(tools[name], expected[name], name + " execution count")
    expected_network = {} if mode == 'commands' else {"bind": 1, "connect": 10}
    oracle.equal(dict(addresses), expected_network, "wire connections")
    return {"observer": "strace", "tools": dict(tools), "loopback": dict(addresses),
            "external": 0, "production_pbs": 0, "commercial": 0}


def execute(mode, dependency):
    worker = Path(__file__).with_name("round_worker.py").resolve()
    layer = 'bash' if sys.platform == 'linux' else 'protocol'
    if mode != 'commands' and layer != 'bash':
        raise RuntimeError("An isolated Ubuntu test instance is required")
    with owned() as root:
        child = [sys.executable, "-ISB", "-X", "utf8", str(worker), mode, dependency]
        env = dict(HOME=str(root), USERPROFILE=str(root), TEMP=str(root), TMP=str(root),
                   TMPDIR=str(root), LOGNAME="simulation", USER="simulation", LC_ALL="C.UTF-8",
                   PATH="", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        observation = None
        # Command-only CI is portable. A full verdict always requires a Linux
        # kernel trace, even if all individual unit tests passed.
        traced = mode != 'commands'
        if traced:
            log = root / 'kernel.trace'
            log.touch(mode=0o600, exist_ok=False)
            registered = identity(log)
            child = ["/usr/bin/strace", "-f", "-q", "-s", "256", "-o", str(log),
                     "-e", "trace=execve,execveat,bind,connect,sendto,sendmsg,sendmmsg",
                     "-e", "raw=sendto,sendmsg,sendmmsg", *child]
        try:
            result = subprocess.run(child, cwd=root, env=env, stdout=subprocess.PIPE,
                                    timeout=240, stdin=subprocess.DEVNULL)
            if result.returncode:
                raise RuntimeError("Simulation child failed")
            row = json.loads(result.stdout)
            if traced:
                if identity(log) != registered or log.stat().st_nlink != 1:
                    raise RuntimeError("Untrusted trace")
                observation = monitor(log.read_text('utf8', errors='replace').splitlines(), root, mode, row)
            oracle.verify(row, mode, layer)
        finally:
            if traced and identity(log) == registered:
                log.unlink()
    if os.path.lexists(root):
        raise RuntimeError("Reset incomplete")
    return row, observation


def compare(mode):
    if not __debug__ or mode not in ('commands', 'endpoint', 'full'):
        raise ValueError("Unknown or weakened test mode")
    dependency = ''
    if mode != 'commands':
        from .transport import dependency_dir
        dependency = dependency_dir()
    row, first = execute(mode, dependency)
    proof = dict(notice=oracle.NOTICE, mode=mode, facts=row, monitors=[first],
                 fingerprints=[oracle.fingerprint(row)], interrupted=interruption())
    if mode == "full":
        second, observation = execute(mode, dependency)
        oracle.equal(second, row, 'SIM-16/rerun')
        proof["monitors"].append(observation)
        proof["fingerprints"].append(oracle.fingerprint(second))
        proof["rerun"] = second
        # The fresh negative-control queue must not hide a duplicate submission.
        from .queue import open_queue
        with open_queue() as control:
            for group in (["A", "B"], ["C", "D"], ["E"], ["C", "D"]):
                control.qsub(group).check_returncode()
            extra = control.accepted()
            oracle.equal([e["job_id"] for e in extra], [f"{i}.pbs.test" for i in range(1, 5)],
                         "SIM-16/control incorrectly deduplicated")
            proof["negative_control"] = dict(accepted=extra, events=control.events(), wrong_version="v1")
        proof["alarms"] = oracle.corruptions(row, extra[-1])
        proof["scenarios"] = ["SIM-%02d" % i for i in range(1, 17)]
    return proof
