"""Trusted process and allocation adapter. No publisher or console imports."""
from contextlib import contextmanager
import getpass
import hashlib
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

import nmrflow as flow
import pbs_receipts
import pbs_scheduler
from pbs_qstat import JobState, job_record_exists, queue_matches, read_job_record, valid_job_id
from project_config_reader import require_pbs_project
from runtime_files import require_runtime_path
import science_runtime as runtime
from science_runtime import AuthorizationError, require
from workflow_lock import (_guard_owner, _project_post_guard, candidate_locks, postprocess_lock,
                           unlock_project)


# Binding a fake scientific port is useful for replay but never grants a real
# launch. Only the two verified entries enroll an individual live adapter.
_drivers = set()


class _Candidate:
    """One short-lived worker, bound to one source, config and directory."""

    def __init__(self, project, cfg, candidate, *, resources, event, check_tool, environment=None,
                 ensemble=None):
        self.project = project
        self.config = cfg
        self.identity = pbs_receipts.digest(cfg)
        self.target = candidate
        self.source = Path(candidate["input"])
        self.run = Path(cfg["output"]) / candidate["id"]
        self.resources = resources
        self.event = event
        self.check_tool = check_tool
        self.environment = environment
        self.resume = environment is None
        self.ensemble = ensemble
        self.started = False

    def check(self, cfg, directory):
        path = Path(directory)
        require(runtime.current() is self and cfg is self.config
                and pbs_receipts.digest(cfg) == self.identity
                and path.is_relative_to(self.run) and path.resolve() == path,
                "Different candidate, configuration or work directory")

    def begin(self, candidate, cfg, run, project):
        self.check(cfg, run)
        require(not self.started and project == self.project and run == self.run
                and candidate is self.target and Path(candidate["input"]) == self.source,
                "Wrong or repeated candidate")
        self.started = True

    def check_sampling(self, source, cfg, work):
        self.check(cfg, work)
        require(self.ensemble is None and Path(source) == self.source
                and self.source.suffix.lower() != ".xyz" and work == self.run / "sampling",
                "Wrong sampling allocation")

    def _report(self, kind, *, argv, **details):
        try:
            if kind == "started":
                self.check_tool(argv[0])
            self.event(kind, argv=argv, **details)
        except Exception as exc:
            raise AuthorizationError("Cannot confirm software event") from exc

    def command(self, argv, cwd, log, env=None, stdin=None):
        require(self in _drivers, "No live driver allocation")
        self.check(self.config, cwd)
        self.check(self.config, log)
        require(not Path(log).exists() or Path(log).stat().st_nlink == 1, "Linked tool log")
        cwd = Path(cwd)
        cwd.mkdir(parents=True, exist_ok=True)
        stream = os.environ.get("NMR_STREAM_LOG") == "1"
        detail = stream and (env if env is not None else os.environ).get("NMR_DETAIL_LOG", "1") != "0"

        def report(kind, **details):
            self._report(kind, argv=[str(a) for a in argv], cwd=str(cwd), log=str(log), **details)

        if stream:
            print('\n=== 软件开始 {} | {} ===\n工作目录：{}\n独立日志：{}'.format(
                time.strftime('%Y-%m-%d %H:%M:%S'), ' '.join(str(a) for a in argv), cwd, log), flush=True)
        with Path(log).open('wb') as out:
            report('started')
            if detail:
                # A temporary input file avoids pipe deadlocks for interactive batch menus.
                with tempfile.TemporaryFile() as inp:
                    if stdin is not None:
                        inp.write(stdin.encode()); inp.seek(0)
                    with subprocess.Popen([str(a) for a in argv],cwd=str(cwd),env=env,stdin=inp,
                                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as process:
                        while True:
                            chunk = process.stdout.read1(65536)
                            if not chunk:
                                break
                            out.write(chunk); out.flush()
                            if hasattr(sys.stdout,'buffer'):
                                sys.stdout.buffer.write(chunk); sys.stdout.buffer.flush()
                            else:
                                sys.stdout.write(chunk.decode('utf-8',errors='replace')); sys.stdout.flush()
                        code = process.wait()
            else:
                result = subprocess.run([str(a) for a in argv], cwd=str(cwd), env=env,
                                        input=stdin.encode() if stdin is not None else None,
                                        stdout=out, stderr=subprocess.STDOUT)
                code = result.returncode
        report('finished', returncode=code)
        if stream:
            print('\n=== 软件结束 {} | 返回值 {} | {} ==='.format(time.strftime('%Y-%m-%d %H:%M:%S'),code,log),flush=True)
        require(code == 0, 'Command failed ({}); see {}'.format(code, log))

    def run_orca(self, cfg, inp, directory, log):
        self.check(cfg, directory)
        require(Path(inp).parent == Path(directory), "Different ORCA input location")
        self.check(cfg, inp)
        driver = flow._orca_driver(cfg)
        if self.environment:
            env = self.environment(cfg["software"])
        else:
            env = os.environ.copy()
            env['NMR_DETAIL_LOG'] = '0'
            mpi = cfg['software']['openmpi']
            orca_dir = str(Path(driver).parent)
            env['PATH'] = mpi + '/bin:' + orca_dir + ':/usr/bin:/bin'
            env['LD_LIBRARY_PATH'] = mpi + '/lib:' + orca_dir + ':' + env.get('LD_LIBRARY_PATH', '')
            env.update(OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', OMPI_MCA_btl='self,vader,tcp')
        return self.command([driver, inp.name], directory, log, env=env)

    def openconf(self, work, args):
        from sampling import _OPENCONF_SUBPROCESS_SCRIPT
        require(self in _drivers, "No live driver allocation")
        self.check_sampling(self.source, self.config, work)
        local = not self.resume
        prefix = [sys.executable, '-IB', '-c'] if local else [sys.executable, '-c']
        if local:
            # Record the tool identity, never the embedded program text.
            details = dict(argv=[*prefix, '<OpenConf>'], cwd=str(work), log=str(work/'openconf_report.json'))
            self._report('started', **details)
        else:
            try:
                self.check_tool(sys.executable)
            except Exception as exc:
                raise AuthorizationError("Cannot confirm OpenConf allocation") from exc
        try:
            proc = subprocess.run([*prefix, _OPENCONF_SUBPROCESS_SCRIPT, *args],
                                  cwd=work if local else None, capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if not local:
                raise
            self._report('finished', **details, returncode=None, error=type(exc).__name__)
            # TimeoutExpired includes the full command in its message.
            raise RuntimeError('OpenConf subprocess failed: '+type(exc).__name__) from None
        if local:
            self._report('finished', **details, returncode=proc.returncode)
        return proc


def _unlock(args, cfg):
    require(args.candidates is None, 'unlock accepts --candidate for a single candidate')
    output = Path(cfg['output'])
    if args.candidate is not None:
        require(re.fullmatch(r'[A-Za-z0-9_-]+', args.candidate) is not None, 'Invalid candidate ID')
        names = ['.workflow.guard_cand_'+args.candidate]
        legacy = '.workflow.guard_'+args.candidate
        # Old candidate IDs may overlap the names now used by project/new candidate guards.
        if legacy == '.workflow.guard_post' or legacy.startswith('.workflow.guard_cand_'):
            owner = _guard_owner(output/legacy/'owner.json')
            if owner and 'guard_name' not in owner:
                names.append(legacy)
        else:
            names.append(legacy)
    else:
        names = sorted(path.name for path in output.glob('.workflow.guard*')
                       if re.fullmatch(r'\.workflow\.guard(?:_[A-Za-z0-9_-]+)?', path.name))
    errors = []
    for name in names:
        try:
            unlock_project(output, force=args.force, guard_name=name)
        except ValueError as exc:
            errors.append(str(exc))
    require(not errors, '\n'.join(errors))
    if not names:
        print('No workflow gates to release: '+str(output))
    return


def _memory():
    return Path("/proc/meminfo").read_text(encoding="ascii")


def _same_node(left, right):
    left, right = left.rstrip(".").casefold(), right.rstrip(".").casefold()
    return left == right or ("." not in left or "." not in right) and left.split(".")[0] == right.split(".")[0]


def _allocation(project, output, cfg):
    """Do not trust NCPUS or job data in place of the real node file."""
    require_pbs_project(project)
    job = os.environ.get("PBS_JOBID")
    require(valid_job_id(job), "Computations require a qualified PBS allocation")
    require(not re.search(r"\.(?:pbs|other|backup|wrong)\.test(?:[.@]|$)|\.invalid$", job.casefold())
            and not os.environ.get("SIMULATION_ID")
            and cfg.get("source") not in ("synthetic", "simulation", "replay"),
            "Simulation records cannot prove a PBS allocation")
    # Torque may include a doubled separator. Bind the original environment
    # string separately from the Path used for file and content checks.
    raw_nodefile = os.environ.get("PBS_NODEFILE", "")
    nodefile = Path(raw_nodefile)
    for path in (project, output, nodefile):
        require_runtime_path(path)
    require(nodefile.is_absolute() and job_record_exists(nodefile),
            "PBS_NODEFILE is required to verify the actual single-node allocation")
    data = nodefile.read_bytes()
    slots = [line.strip() for line in data.decode("ascii").splitlines() if line.strip()]
    require(slots and len(set(slots)) == 1 and cfg["cores"] <= len(slots),
            "This workflow requires enough allocated CPU slots on one node")
    node = slots[0]
    require(re.fullmatch(r"[\w.-]+", node) and _same_node(node, socket.gethostname()),
            "PBS allocation belongs to a different node")
    available = re.search(r"^MemAvailable:\s+(\d+)", _memory(), re.M)
    require(available and int(available[1]) > (cfg["memory_gb"] + 4) * 1024 * 1024,
            "Node available memory is below application memory plus safety margin")
    if str(nodefile) != raw_nodefile:
        print("PBS_NODEFILE uses a non-canonical spelling; original binding retained.", flush=True)
    return job, raw_nodefile, data, node


def _effective_user():
    if os.name != "posix":
        raise ValueError("PBS execution requires a POSIX worker")
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_name


def _running(job, node, cores, queue, *, project=None):
    """A locally forged nodefile and environment do not establish an active allocation."""
    user = _effective_user()
    require(getpass.getuser() == user, "Unexpected PBS login identity")
    state, reply = pbs_scheduler.query_job(job, project=project)
    record = reply.stdout.replace("\n\t", "")

    def field(name):
        values = re.findall(r"^ {0,4}" + name + r"[ \t]*=[ \t]*(\S+)[ \t]*$", record, re.M)
        require(len(values) == 1, "Missing or ambiguous PBS allocation " + name)
        return values[0]

    require(state == JobState.ACTIVE and ("Job Id: " + job) in record.splitlines()
            and field("job_state") == "R"
            and re.fullmatch(re.escape(user) + r"@[^@\s]+", field("Job_Owner"))
            and (not queue or queue_matches(queue, field("queue"), reply.stdout,
                                             pbs_scheduler.torque_queues(project))),
            "Different PBS allocation identity")
    seen = set()
    slots = 0
    for item in field("exec_host").split("+"):
        host = re.fullmatch(r"([\w.-]+)/(\d+)(?:\*(\d+))?", item)
        require(host and _same_node(host[1], node) and int(host[2]) not in seen,
                "Different or repeated PBS execution slot")
        seen.add(int(host[2]))
        slots += int(host[3] or 1)
    require(slots >= cores, "Insufficient live PBS allocation")


def _approved_batch(project, path, job, selected, candidates):
    """Match the accepted batch, including its literal shell hand-off and queue."""
    expected = os.environ.get("CANDIDATE_SUBSET", "")
    tag = "b_" + hashlib.sha256(expected.encode()).hexdigest()[:8] if expected else ""
    require(os.environ.get("BATCH_TAG", "") == tag and (not expected or expected == ":".join(selected)),
            "Different PBS batch")
    require(path == project / "job.json" and flow.ROOT == project / "workflow"
            and (flow.ROOT / "run_nmr.pbs").is_file() and (project / "project.ini").is_file()
            and os.environ.get("JOB_CONFIG") == str(path)
            and os.environ.get("NMR_PROJECT_DIR") == str(project)
            and os.environ.get("PBS_O_WORKDIR") == str(project),
            "Different PBS project or launch directory")
    records = pbs_receipts.load(project)
    records.check()
    row = records.jobs.get(job.casefold())
    require(row and pbs_receipts.JOURNAL in row["sources"] and row["job_id"] == job,
            "No accepted PBS allocation")
    request, = [item for item in records.requests if item["request"] == row["request"]]
    pbs_scheduler._verify(project, request)
    batch = request["batches"][row["batch"]]
    require("cancel" not in batch and row["candidates"] == (selected or candidates)
            and expected == pbs_scheduler._subset(request, row["batch"]),
            "Wrong or cancelled PBS batch")
    scheduler = request["scheduler"]
    require(len(scheduler) >= 2 and scheduler[0] == "-q" and scheduler[1], "Missing PBS queue")
    return scheduler[1]


def run_pbs(path, cfg, candidate_id, batch, *, event, automatic):
    project = path.parent
    output = Path(cfg["output"])
    job, raw_nodefile, allocation, node = _allocation(project, output, cfg)
    nodefile = Path(raw_nodefile)
    flow.validate_config(cfg)
    require(not (candidate_id and batch), "Conflicting PBS selection")
    selected = [candidate_id] if candidate_id else list(batch)
    known = [item["id"] for item in cfg["candidates"]]
    ids = selected or known
    require(len(set(ids)) == len(ids) and set(ids) <= set(known), "Invalid PBS batch")
    digest = pbs_receipts.file_digest(path)
    require(flow.resolve_calculation_paths(read_job_record(path), project) == cfg,
            "Different PBS job configuration")
    queue = _approved_batch(project, path, job, selected, known)
    _running(job, node, cfg["cores"], queue, project=project)

    def verify(program):
        require(os.environ.get("PBS_JOBID") == job and os.environ.get("PBS_NODEFILE") == raw_nodefile,
                "Stale PBS allocation: job or nodefile binding changed")
        require(job_record_exists(nodefile) and nodefile.read_bytes() == allocation,
                "Stale PBS allocation: nodefile missing or changed")
        require(pbs_receipts.file_digest(path) == digest, "Stale PBS allocation: job configuration changed")
        if program is not None:
            tools = {str(flow.ROOT / "resources/isostat"), sys.executable}
            tools.update(cfg["software"].get(k) for k in ("crest", "obabel", "shermo"))
            from v62_protocol import enabled
            if enabled(cfg):
                tools.add(cfg["software"]["xtb"])
            if program not in tools and cfg["software"].get("orca"):
                tools.add(flow._orca_driver(cfg))
            require(program in tools, "Unexpected PBS tool")

    @contextmanager
    def scope(candidate):
        require(candidate["id"] in ids, "Different PBS candidate")
        verify(None)
        require(queue == _approved_batch(project, path, job, selected, known), "PBS batch changed")
        worker = _Candidate(project, cfg, candidate, resources=flow.ROOT / "resources",
                            event=event, check_tool=verify)
        with runtime._bind(worker):
            _drivers.add(worker)
            try:
                yield
            finally:
                _drivers.discard(worker)

    try:
        with candidate_locks(output, ids):
            results = flow.execute("run", cfg, output, project, candidate_id=candidate_id,
                                   candidate_ids=batch or None, _scope=scope)
            if not selected and not automatic:
                with _project_post_guard(output, cfg["candidates"], complete=flow.candidate_complete):
                    flow._export_results(cfg, output, project)
    except AuthorizationError as exc:
        raise exc.__cause__ from None
    if selected:
        print("Candidate {} complete; postprocessing deferred until all candidates finish.".format(
            ",".join(item for item in known if item in selected)), flush=True)
    return results


def export(cfg, project):
    output = Path(cfg["output"])
    with postprocess_lock(output, cfg["candidates"], complete=flow.candidate_complete):
        from dp5_single import auto_score
        flow._export_results(cfg, output, project, run_dp5=True, score_dp5=auto_score)
