"""S03 local PBS double. The scheduler reads neither the product ledgers nor its decisions."""
from contextlib import closing, contextmanager, ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from subprocess import CompletedProcess
import sys
import tempfile


SITE = "lab.invalid"
USER = "pbs-user"
_SERVERS = {(SITE, USER): "pbs.test", (SITE, "other-user"): "other.test",
            ("backup.invalid", USER): "backup.test"}
_FAULTS = {"reject": "qsub", "lost": "qsub", "bad-receipt": "qsub",
           "mixed": "qstat", "wrong-id": "qstat"}
_SCHEMA = """
CREATE TABLE clock(tick INTEGER);
INSERT INTO clock VALUES (0);
CREATE TABLE injections(command TEXT, attempt INTEGER, fault TEXT, PRIMARY KEY(command, attempt));
CREATE TABLE admissions(job_id TEXT PRIMARY KEY, tick INTEGER, site TEXT, user TEXT,
                        name TEXT, queue TEXT, candidates TEXT);
CREATE TABLE revoked(job_id TEXT PRIMARY KEY);
CREATE TABLE cancellations(job_id TEXT PRIMARY KEY, tick INTEGER);
CREATE TABLE events(tick INTEGER, site TEXT, user TEXT, command TEXT, target TEXT,
                    result TEXT, affected TEXT);
"""


def _identity(path, directory=False):
    info = path.lstat()
    regular = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    valid = stat.S_ISDIR(info.st_mode) if directory else regular
    if not valid or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Unsafe simulator path")
    return info.st_dev, info.st_ino


@contextmanager
def open_queue():
    """Create a disposable scheduler. Never create a database on reconnect."""
    root = Path(tempfile.mkdtemp(prefix="confonmr-sim-queue-")).resolve()
    root_id = _identity(root, True)
    path = root / "scheduler.db"
    path.touch(exist_ok=False)
    db_id = _identity(path)
    with ExitStack() as pins:
        # Keep Linux inodes live even when an interrupted client unlinks a file.
        if sys.platform == "linux":
            for item in (root, path):
                pins.callback(os.close, os.open(item, os.O_PATH | os.O_NOFOLLOW))
        try:
            with closing(sqlite3.connect(path)) as db:
                db.executescript(_SCHEMA)
            yield Queue(root, root_id, db_id)
        finally:
            # No recursive cleanup: leave unknown objects for the owner to inspect.
            if (_identity(root, True) != root_id or _identity(path) != db_id
                    or set(root.iterdir()) != {path}):
                raise ValueError("Simulation storage changed; refusing cleanup")
            path.unlink()
            root.rmdir()


def _tick(db):
    return db.execute("SELECT tick FROM clock").fetchone()[0]


def _next_attempt(db, command):
    # Listing requests do not consume detail-query fault numbers.
    return db.execute("SELECT count(*) + 1 FROM events WHERE command=? AND result!='listing'",
                      (command,)).fetchone()[0]


def _fault(db, command):
    attempt = _next_attempt(db, command)
    row = db.execute("SELECT fault FROM injections WHERE command=? AND attempt=?",
                     (command, attempt)).fetchone()
    return row[0] if row else None


def _event(db, site, user, command, target, result, affected=(), *, out="", err="", code=0):
    db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?)",
               (_tick(db), site, user, command, target, result, json.dumps(affected)))
    return CompletedProcess([command, target], code, out, err)


def _state(db, job):
    tick = _tick(db)
    cancel = db.execute("SELECT tick FROM cancellations WHERE job_id=?", (job["job_id"],)).fetchone()
    if cancel:
        age = tick - cancel[0]
        return "E" if age == 0 else "cancelled" if age < 3 else "missing"
    age = tick - job["tick"]
    if age == 0:
        return "Q"
    if age < 3:
        return "R"
    return "finished" if age < 5 else "missing"


def _lookup(db, target, site, user):
    if not isinstance(target, str) or not re.fullmatch(r"[0-9]+(?:\.[a-z]+)+", target):
        return None, "invalid"
    job = db.execute("SELECT * FROM admissions WHERE job_id=?", (target,)).fetchone()
    if not job:
        return None, "missing"
    if job["site"] != site or job["user"] != user:
        return None, "foreign"
    return job, _state(db, job)


@dataclass(frozen=True)
class Queue:
    root: Path
    root_id: tuple
    db_id: tuple

    @contextmanager
    def _transaction(self):
        path = self.root / "scheduler.db"
        if (_identity(self.root, True) != self.root_id or _identity(path) != self.db_id
                or any(p.name not in ("scheduler.db", "scheduler.db-journal")
                       for p in self.root.iterdir())):
            raise ValueError("Unexpected queue contents")
        try:
            _identity(self.root / "scheduler.db-journal")
        except FileNotFoundError:
            pass
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db

    def inject(self, attempt, fault):
        """Number qsub and qstat -f independently from 1 across all clients."""
        if type(attempt) is not int or attempt < 1 or fault not in _FAULTS:
            raise ValueError("Invalid injection")
        with self._transaction() as db:
            command = _FAULTS[fault]
            if attempt < _next_attempt(db, command):
                raise ValueError("Fault point has already passed")
            db.execute("INSERT INTO injections VALUES(?,?,?)", (command, attempt, fault))

    def advance(self, ticks):
        if type(ticks) is not int or not 0 < ticks <= 10000:
            raise ValueError("Invalid increment")
        with self._transaction() as db:
            db.execute("UPDATE clock SET tick = tick + ?", (ticks,))
            _event(db, SITE, USER, "clock", str(_tick(db)), "advanced")

    def revoke(self, target):
        with self._transaction() as db:
            job, state = _lookup(db, target, SITE, USER)
            if not job or state not in ("Q", "R"):
                raise ValueError("Inactive or unowned job")
            db.execute("INSERT INTO revoked VALUES(?)", (target,))
            _event(db, SITE, USER, "revoke", target, "revoked")

    def accepted(self):
        with self._transaction() as db:
            return [dict(row, candidates=json.loads(row["candidates"]))
                    for row in db.execute("SELECT * FROM admissions ORDER BY rowid")]

    def events(self):
        with self._transaction() as db:
            return [dict(row, affected=json.loads(row["affected"]))
                    for row in db.execute("SELECT * FROM events ORDER BY rowid")]

    def qsub(self, candidates, *, name="run_nmr", user=USER, site=SITE, queue="pub_cpu"):
        if ((site, user) not in _SERVERS or queue not in ("pub_cpu", "sim-cpu")
                or not isinstance(candidates, (tuple, list)) or not candidates
                or not all(isinstance(val, str) and re.fullmatch(r"[A-Za-z0-9_-]+", val)
                           for val in (name, *candidates))
                or len(set(candidates)) != len(candidates)):
            raise ValueError("Invalid simulated batch")
        with self._transaction() as db:
            fault = _fault(db, "qsub")
            if fault == "reject":
                return _event(db, site, user, "qsub", ":".join(candidates), "rejected",
                              code=1, err="fixture: qsub rejected batch\n")
            number = db.execute("SELECT count(*)+1 FROM admissions WHERE user=? AND site=?",
                                (user, site)).fetchone()[0]
            target = f"{number}.{_SERVERS[site, user]}"
            db.execute("INSERT INTO admissions VALUES(?,?,?,?,?,?,?)",
                       (target, _tick(db), site, user, name, queue, json.dumps(candidates)))
            if fault == "lost":
                return _event(db, site, user, "qsub", target, "lost", candidates, code=75)
            receipt = "999.wrong.test" if fault == "bad-receipt" else target
            return _event(db, site, user, "qsub", target, fault or "accepted", candidates,
                          out=receipt + "\n")

    def listing(self):
        with self._transaction() as db:
            lines = []
            for job in db.execute("SELECT * FROM admissions WHERE user=? AND site=? ORDER BY rowid",
                                  (USER, SITE)):
                state = _state(db, job)
                if state in ("Q", "R", "E"):
                    lines.append(f"{job['job_id']} {job['name']} {USER} 00:00:00 {state} {job['queue']}\n")
            return _event(db, SITE, USER, "qstat", USER, "listing", out="".join(lines))

    def qstat(self, target, *, user=USER, site=SITE):
        if (site, user) not in _SERVERS:
            raise ValueError("Unknown simulated identity")
        with self._transaction() as db:
            job, state = _lookup(db, target, site, user)
            fault = _fault(db, "qstat")
            if state in ("invalid", "foreign"):
                return _event(db, site, user, "qstat", target, state, code=1, err="qstat: Unauthorized\n")
            if fault == "mixed":
                return _event(db, site, user, "qstat", target, fault, code=1,
                              out=f"qstat: Unknown Job Id {target}\n", err="qstat: Unauthorized\n")
            if state == "missing":
                return _event(db, site, user, "qstat", target, state, code=1,
                              err=f"qstat: Unknown Job Id {target}\n")
            reported = "999.wrong.test" if fault == "wrong-id" else target
            done = state in ("cancelled", "finished")
            out = (f"Job Id: {reported}\n    Job_Name = {job['name']}\n    Job_Owner = {user}@{site}\n"
                   f"    queue = {job['queue']}\n    job_state = {'F' if done else state}\n")
            if done:
                out += f"    exit_status = {271 if state == 'cancelled' else 0}\n"
            return _event(db, site, user, "qstat", target, fault or state, out=out)

    def qdel(self, target, *, user=USER, site=SITE):
        if (site, user) not in _SERVERS:
            raise ValueError("Unknown simulated identity")
        with self._transaction() as db:
            job, state = _lookup(db, target, site, user)
            if state in ("Q", "R"):
                if not db.execute("SELECT 1 FROM revoked WHERE job_id=?", (target,)).fetchone():
                    db.execute("INSERT INTO cancellations VALUES(?,?)", (target, _tick(db)))
                    return _event(db, site, user, "qdel", target, "cancelling", json.loads(job["candidates"]))
                state = "denied"
            return _event(db, site, user, "qdel", target, state, code=1, err=f"qdel: {state}\n")

    def install(self, fixture):
        """Bind only the private Linux SubmissionTest bin, after its normal setUp."""
        root = fixture.root
        folder = root / "bin"
        if (sys.platform != "linux" or root.parent != Path(tempfile.gettempdir()).resolve()
                or root.resolve() != root or fixture.project.parent != root
                or fixture.workflow != fixture.project / "workflow" or fixture.job != fixture.project / "job.json"
                or fixture.env.get("PATH") != str(folder) or fixture.env.get("HOME") != str(root)
                or fixture.env.get("LOGNAME") != USER or os.path.lexists(folder / "qdel")):
            raise ValueError("Not an isolated submission fixture")
        ids = _fixture_ids(fixture.project)
        for name in ("qsub", "qstat"):
            _identity(folder / name)
            if b"fixture: qsub rejected batch" not in (folder / name).read_bytes():
                raise ValueError("Missing original PBS fixture")
        # No shell, PATH lookup, inherited Python modules or user-provided script.
        for name in ("qsub", "qstat", "qdel"):
            path = folder / name
            path.write_bytes(self._script(name, fixture.project, ids))
            path.chmod(0o700)

    def _script(self, name, project, ids):
        tests = str(Path(__file__).resolve().parents[1])
        return (f"#!{sys.executable} -ISB\n"
                f"import sys\nsys.path.insert(0, {tests!r})\n"
                "from pathlib import Path\nfrom simlab.queue import Queue, _command\n"
                f"q = Queue(Path({str(self.root)!r}), {self.root_id!r}, {self.db_id!r})\n"
                f"_command(q, {name!r}, Path({str(project)!r}), {ids!r}, sys.argv[1:])\n").encode("utf8")


def _fixture_ids(project):
    return tuple(_identity(p, True) for p in (project.parent, project.parent / "bin",
                                               project, project / "workflow"))


def _command(q, name, project, ids, args):
    root = project.parent
    allowed = {"HOME", "LOGNAME", "PATH", "PWD", "SHLVL", "LC_CTYPE", "PYTHONDONTWRITEBYTECODE",
               "PYTHONUTF8", "CONFONMR_PYTHON", "OMP_STACKSIZE"}
    if (_fixture_ids(project) != ids or os.environ.get("HOME") != str(root)
            or os.environ.get("LOGNAME") != USER or os.environ.get("PATH") != str(root / "bin")
            or set(os.environ) - allowed):
        raise SystemExit("Unsafe simulation environment")
    for tool in ("qsub", "qstat", "qdel"):
        path = root / "bin" / tool
        _identity(path)
        if path.read_bytes() != q._script(tool, project, ids) or not os.access(path, os.X_OK):
            raise SystemExit("Changed simulation tool")
    if name == "qstat" and args == ["-u", USER]:
        reply = q.listing()
    elif name == "qstat" and len(args) == 2 and args[0] == "-f":
        reply = q.qstat(args[1])
    elif name == "qdel" and len(args) == 1:
        reply = q.qdel(args[0])
    elif (name == "qsub" and len(args) == 13 and args[-1] == str(project / "workflow/run_nmr.pbs")
          and Path.cwd() == project):
        job = project / "job.json"
        _identity(job)
        cfg = json.loads(job.read_bytes())
        resources = ["-q", "pub_cpu", "-l", f"nodes=1:ppn={cfg['cores']}", "-l", "walltime=13:42:01",
                     "-A", "nmr", "-W", "group_list=research", "-v"]
        exports = args[-2].split(",")
        if args[:-2] != resources or exports[0] != f"JOB_CONFIG={job}" or len(exports) not in (1, 3):
            raise SystemExit("Invalid simulated job")
        all_ids = [c["id"] for c in cfg["candidates"]]
        candidates = all_ids
        if len(exports) == 3:
            subset = exports[1].partition("=")[2]
            tag = sha256(subset.encode()).hexdigest()[:8]
            if exports[1:] != [f"CANDIDATE_SUBSET={subset}", f"BATCH_TAG=b_{tag}"]:
                raise SystemExit("Invalid simulated subset")
            candidates = subset.split(":")
            if not set(candidates) <= set(all_ids):
                raise SystemExit("Unknown simulated candidate")
        reply = q.qsub(candidates)
    else:
        raise SystemExit("Unsupported simulated command")
    sys.stdout.write(reply.stdout)
    sys.stderr.write(reply.stderr)
    raise SystemExit(reply.returncode)


def replay():
    """Same commands and inputs on each fresh queue. Expectations live in tests."""
    traces = {}
    with open_queue() as q:
        q.inject(1, "mixed")
        q.inject(2, "wrong-id")
        job = q.qsub(["A", "B"]).stdout.strip()
        q.qstat(job)
        q.qstat(job)
        q.advance(5)
        q.qstat(job)
        traces["SIM-10"] = dict(accepted=q.accepted(), events=q.events())
    with open_queue() as q:
        job = q.qsub(["C", "D"]).stdout.strip()
        foreign = q.qsub(["X"], user="other-user").stdout.strip()
        q.advance(1)
        q.qstat(job)
        q.qdel(foreign)
        q.qdel(job.split(".")[0])
        q.advance(2)
        q.qdel(job)
        q.qstat(job)
        second = q.qsub(["C", "D"]).stdout.strip()
        q.advance(1)
        q.qstat(second)
        q.revoke(second)
        q.qdel(second)
        q.qstat(second)
        traces["SIM-11"] = dict(accepted=q.accepted(), events=q.events())
    with open_queue() as q:
        job = q.qsub(["C", "D"]).stdout.strip()
        other = q.qsub(["E"]).stdout.strip()
        q.advance(1)
        q.qstat(job)
        q.qdel(job)
        q.qstat(job)
        q.advance(1)
        q.qstat(job)
        q.qstat(other)
        traces["SIM-12"] = dict(accepted=q.accepted(), events=q.events())
    return traces
