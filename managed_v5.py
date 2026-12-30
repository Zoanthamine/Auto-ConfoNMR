"""The sole child of a managed guardian. Only an approved single V5 run is valid."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import re
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger_store as store
from local_ledger import Conflict, Ledger
import managed_jobs as jobs
import managed_unit
from science_runtime import AuthorizationError, _bind, require


def _argv(root, candidate):
    return ["run", str(Path(root) / "job.json"), "--candidate", candidate]


def spawn(row, site):
    """Called after consumption, with the same host site used for all verifications."""
    from managed_host import _environment
    frozen = json.loads(row["snapshot"])
    aid = row["attempt_id"]
    temp = tempfile.mkdtemp(prefix="nmr-" + aid + "-", dir=frozen["scratch"])
    env = _environment()
    env.update(TMPDIR=temp, TMP=temp, TEMP=temp, OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
               OMP_NUM_THREADS=str(frozen["budget"]["v5"]["cores"]))
    if frozen.get("sampling", True) and "xtb" in site["software"]:
        env["PATH"] = str(Path(site["software"]["xtb"]).parent) + os.pathsep + env.get("PATH", "")
        env["XTBPATH"] = site["xtb_data"]
    argv = [site["python"], "-IB", str(Path(__file__).resolve()), *_argv(row["root"], row["candidate"])]
    process = subprocess.Popen(argv, env=env, cwd=temp, stdin=subprocess.PIPE, umask=0o077)
    with process.stdin as stream:
        stream.write(aid.encode("ascii"))
    return process


def _parent(ledger, row):
    return (row["state"] == "consumed" and not row["uncertain"] and row["entry"]
            and json.loads(row["worker"])["pid"] == os.getppid() and jobs._live(ledger, row))


def _enter(ledger, aid, argv):
    with ledger._store.transaction("child") as db:
        row = db.execute("""SELECT a.*,p.root,p.snapshot,u.entry,u.cancelled,u.child
                            FROM attempts a JOIN projects p USING(project)
                            JOIN units u USING(attempt_id) WHERE attempt_id=?""", (aid,)).fetchone()
        if (not row or row["child"] or argv != _argv(row["root"], row["candidate"])
                or not _parent(ledger, row)):
            raise Conflict("No matching managed parent")
        if row["cancelled"]:
            jobs._detail(db, aid, "withheld")
            return None
        child = managed_unit.current(ledger._store.instance, aid)
        db.execute("UPDATE units SET child=? WHERE attempt_id=?", (store.encode(asdict(child)), aid))
        jobs._detail(db, aid, "v5", argv=argv, identity=asdict(child))
        return row, child


@contextmanager
def _authorized():
    """Only a consumed attempt with the current parent can reach this yield."""
    aid = sys.stdin.read()
    sys.stdin.close()
    ledger = Ledger()
    entry = _enter(ledger, aid, sys.argv[1:])
    if entry is None:
        yield None
        return
    row, child = entry
    number = 0
    reached_tool = False

    def current(db):
        now = db.execute("""SELECT a.*,p.root,p.snapshot,u.entry,u.child,u.cancelled
                            FROM attempts a JOIN projects p USING(project)
                            JOIN units u USING(attempt_id) WHERE attempt_id=?""", (aid,)).fetchone()
        keys = ("run_id", "project", "candidate", "root", "snapshot", "worker")
        if (now and all(now[k] == row[k] for k in keys) and _parent(ledger, now)
                and now["child"] == store.encode(asdict(child))
                and managed_unit.current(ledger._store.instance, aid) == child):
            return now
        return None

    def event(kind, **values):
        nonlocal number, reached_tool
        number += 1
        with ledger._store.transaction("software") as db:
            now = current(db)
            active = now is not None
            if active and kind == "started" and now["cancelled"]:
                jobs._detail(db, aid, "tool_withheld", number=number)
                accepted = False
            else:
                accepted = jobs._report(db, aid, number, kind, values, active=active)
        if not accepted:
            raise Conflict("Cancelled or stale software event")
        reached_tool |= kind == "started"

    import attempt_artifacts as artifacts
    root, cid = Path(row["root"]), row["candidate"]
    artifacts.require_fresh(root, cid)
    finished = False
    try:
        yield root / "job.json", cid, event, json.loads(row["snapshot"])["freeze_id"]
        finished = True
    finally:
        # Only a worker which actually reached a tool in a fresh V5 directory
        # can attest to its outputs. A missing seal never permits adoption.
        if reached_tool and (root / "过程文件" / cid / "state.json").is_file():
            digest = artifacts.digest(artifacts.inventory(root, cid))
            with ledger._store.transaction("artifacts") as db:
                if current(db) is None:
                    raise Conflict("Stale managed child")
                jobs._detail(db, aid, "artifacts", digest=digest, finished=finished)


def _frozen(config_path, candidate_id, event, *, freeze_id):
    """Pin approved bytes and tools without opening any execution scope."""
    from project_config_reader import LOCAL_RECEIPT
    from runtime_files import _read_member

    require(callable(event), 'Invalid local worker context')
    require(not any(k.startswith('PBS_') for k in os.environ), 'Unexpected PBS environment')
    require(isinstance(candidate_id, str) and re.fullmatch(r'[A-Za-z0-9_-]+', candidate_id),
            'Expected one candidate')
    project = Path(config_path).parent.resolve(strict=True)
    require(Path(config_path) == project/'job.json', 'Expected canonical local job path')
    receipt = json.loads(_read_member(project, LOCAL_RECEIPT))
    recorded = receipt.pop('freeze_id', None)
    import site_probes as probes
    require(recorded == freeze_id == probes.fingerprint(receipt) and
            receipt.get('backend') == 'local' and receipt.get('root') == str(project),
            'Different local freeze')

    # The caller checked the full installation and site. Bind the bytes used
    # here to that same approved record, without importing any project code.
    def checked(name):
        data = _read_member(project, name)
        require(hashlib.sha256(data).hexdigest() == receipt['files'].get(name),
                'Changed frozen file: '+name)
        return data

    cfg = json.loads(checked('job.json'))
    targets = [c for c in cfg['candidates'] if c['id'] == candidate_id]
    require(len(targets) == 1 and cfg['output_layout'] == 'direct_v1' and cfg['output'] == '过程文件',
            'Expected one frozen local candidate')
    source = targets[0]['input']
    pinned = None
    if source == f'inputs/{candidate_id}.xyz':
        origin = json.loads(checked('plan.json'))['source']
        require(origin['kind'] == 'verified_ensemble' and cfg.get('input_energy_model') == 'gfn2'
                and origin['sha256'] == hashlib.sha256(checked('inputs/ensemble.json')).hexdigest(),
                'Unexpected local ensemble')
        pinned = (checked(source), checked(f'inputs/{candidate_id}.sdf'))
    else:
        require(source in (f'inputs/{candidate_id}.sdf', f'inputs/{candidate_id}.pdb'),
                'Unexpected local candidate input')
        checked(source)
    if source.endswith('.pdb'):
        # sampling.sdf_reference would otherwise prefer an unapproved new sibling.
        require(not os.path.lexists((project/source).with_suffix('.sdf')), 'Unexpected SDF reference')
    checked('workflow/resources/isostat')

    def verify_tool(program):
        # Long sampling can separate entry and the next executable by hours.
        # Compare with the original record, never a reloaded project receipt.
        require(not any(k.startswith('PBS_') for k in os.environ), 'Unexpected PBS environment')
        checked('job.json')
        checked(source)
        if pinned:
            checked(f'inputs/{candidate_id}.sdf')
            checked('inputs/ensemble.json')
        if source.endswith('.pdb'):
            require(not os.path.lexists((project/source).with_suffix('.sdf')), 'Unexpected SDF reference')
        if Path(program) == project/'workflow/resources/isostat':
            checked('workflow/resources/isostat')
            require(os.access(program, os.X_OK), 'Frozen isostat is not executable')
            return
        tools = receipt['tools']
        names = [key for key in ('python', 'obabel', 'crest', 'orca', 'shermo')
                 if key in tools and tools[key]['path'] == program]
        require(names, 'Unrecognized managed program')
        if 'orca' in names:
            names.append('openmpi')
        if 'crest' in names and 'xtb' in tools:
            names.extend(('xtb', 'xtb_data'))
        for key in names:
            expected = tools[key]
            require(probes.file_info(expected['path']) == expected, 'Changed local tool: '+key)

    require(receipt["tools"]["python"]["path"] == sys.executable, "Different worker interpreter")
    verify_tool(sys.executable)
    return cfg, verify_tool, probes.orca_environment, pinned


def _main():
    import nmrflow
    from workflow_execution import _Candidate, _drivers
    from workflow_lock import candidate_locks

    with _authorized() as permit:
        if permit is None:
            return
        path, cid, event, freeze_id = permit
        project = path.parent
        job, verify, environment, ensemble = _frozen(path, cid, event, freeze_id=freeze_id)
        cfg = nmrflow.resolve_calculation_paths(job, project)
        nmrflow.validate_config(cfg)
        output = project / "过程文件"
        require(not output.is_symlink() and str(output) == cfg["output"], "Different managed output")

        @contextmanager
        def scope(candidate):
            require(candidate["id"] == cid, "Different managed candidate")
            worker = _Candidate(project, cfg, candidate, resources=project / "workflow/resources",
                                event=event, check_tool=verify, environment=environment, ensemble=ensemble)
            with _bind(worker):
                _drivers.add(worker)
                try:
                    yield
                finally:
                    _drivers.discard(worker)

        try:
            with candidate_locks(output, [cid], fresh=True):
                return nmrflow.execute("run", cfg, output, project, candidate_id=cid, _scope=scope)
        except AuthorizationError as exc:
            raise exc.__cause__ from None


if __name__ == "__main__":
    _main()
