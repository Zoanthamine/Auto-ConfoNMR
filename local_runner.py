"""Linux local launcher and detached session supervisor; invoked by the shell wrapper."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

from cluster_config import load_site
from scheduler_local import (LocalBackend, SCHEDULER_DEFAULTS, live_group_members,
                             machine_scope, private_directory, read_proc_stat, read_record)


REGISTRATION_TIMEOUT = 15
POLL_SECONDS = 0.1
_CANCELED = 128 + signal.SIGTERM


def _atomic_write(path, content, *, new=False):
    """Publish only complete records; never overwrite an unrelated registration."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.local-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as out:
            out.write(content + '\n')
            out.flush()
            os.fsync(out.fileno())
        if new:
            os.link(name, path)
        else:
            os.replace(name, path)
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        Path(name).unlink(missing_ok=True)


def _write_record(path, record, *, new=False):
    _atomic_write(path, json.dumps(record, ensure_ascii=False), new=new)


def _project_config(workflow):
    raw = os.environ.get('JOB_CONFIG')
    if not raw or not Path(raw).is_absolute():
        raise ValueError('JOB_CONFIG must be an absolute frozen project configuration')
    config = Path(raw).resolve(strict=True)
    if not config.is_file() or (config.parent/'workflow').resolve(strict=True) != workflow:
        raise ValueError('JOB_CONFIG and frozen workflow must belong to the same project')
    return config


def _batch_subset():
    subset, tag = (os.environ.get(key, '') for key in ('CANDIDATE_SUBSET', 'BATCH_TAG'))
    token = r'[A-Za-z0-9_-]+'
    if (subset and not re.fullmatch(rf'{token}(:{token})*', subset)) or (tag and not re.fullmatch(token, tag)):
        raise ValueError('Invalid local candidate subset or batch tag')
    return subset


def _slot(lock_dir, limit, stopping, log):
    # Imported only in a native worker, so discovery and tests can import on Windows.
    import fcntl

    waited = False
    while not stopping():
        for i in range(limit):
            fd = os.open(lock_dir/f'slot-{i}.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise ValueError('Unsafe local scheduler slot file')
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # run_nmr_core.sh uses fd 9 for the per-batch lock.
                lease = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)
            except BlockingIOError:
                os.close(fd)
            except BaseException:
                os.close(fd)
                raise
            else:
                os.close(fd)
                return lease
        if not waited:
            log(b'Local batch is waiting for a site-wide execution slot.\n')
            waited = True
        time.sleep(POLL_SECONDS)
    return None


def _transcript(handle, relay):
    """Worker-owned tee: a closed upstream consumer must not lose the local job log."""
    def write(payload):
        nonlocal relay
        handle.write(payload)
        if relay:
            try:
                sys.stdout.buffer.write(payload)
                sys.stdout.buffer.flush()
            except BrokenPipeError:
                relay = False
                fd = os.open(os.devnull, os.O_WRONLY)
                try:
                    os.dup2(fd, sys.stdout.fileno())
                finally:
                    os.close(fd)
    return write


def _core(workflow, config, job_id, slot, *, foreground, stopping, log):
    env = os.environ.copy()
    for key in ('PBS_JOBID', 'PBS_O_WORKDIR', 'PBS_NODEFILE', 'SLURM_JOB_ID', 'SLURM_JOBID',
                'SLURM_SUBMIT_DIR', 'SLURM_TMPDIR', 'SLURM_MEM_PER_NODE', 'CONFONMR_SCRATCH_DIR'):
        env.pop(key, None)
    env.update(JOB_CONFIG=str(config), CONFONMR_SCHEDULER='local', CONFONMR_JOB_ID=job_id,
               CONFONMR_WORKDIR=str(config.parent), CONFONMR_FOREGROUND='1' if foreground else '0')
    if stopping():
        return _CANCELED
    # The core retains the lease as well as the supervisor, so a sudden supervisor
    # death cannot free the slot while the core is still running.
    with subprocess.Popen(['bash', str(workflow/'run_nmr_core.sh')], cwd=config.parent, env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, pass_fds=(slot,)) as child:
        try:
            if stopping():  # TERM raced with child creation; also signal the new child.
                os.killpg(os.getpid(), signal.SIGTERM)
            while chunk := child.stdout.read1(65536):
                log(chunk)
        except BaseException:
            os.killpg(os.getpid(), signal.SIGTERM)
            raise
        code = child.wait()
    return _CANCELED if stopping() else code if code >= 0 else 128 - code


def _worker(workflow, config, *, foreground, ready, go):
    scope = machine_scope()
    pid = os.getpid()
    identity = read_proc_stat(pid)
    if pid < 2 or identity.pgid != pid or identity.sid != pid or not identity.start_ticks:
        raise ValueError('Local worker did not obtain an independent Linux session')
    canceled = False

    def on_term(_signum, _frame):
        # Keep the session leader alive as the identity anchor for safe escalation.
        nonlocal canceled
        canceled = True

    signal.signal(signal.SIGTERM, on_term)
    site = load_site(workflow/'config/cluster.json')
    backend = LocalBackend()
    backend.validate_config(site['scheduler'])
    limits = {**SCHEDULER_DEFAULTS, **site['scheduler']}
    lock_dir = (Path(limits['lock_dir']) if limits['lock_dir']
                else Path(site['scratch_root'])/'.confonmr_local_locks')
    private_directory(lock_dir, create=True)
    job = json.loads(config.read_text(encoding='utf-8-sig'))
    if not isinstance(job, dict):
        raise ValueError('JOB_CONFIG must contain a JSON object')
    spool = private_directory(config.parent/'.local_jobs', create=True)
    # Ensure the spool entry itself survives a successful submission receipt.
    dfd = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    started = datetime.now().astimezone()
    job_id = f'local_{pid}_{started:%Y%m%d%H%M%S}'
    metadata, exit_code, logfile = (spool/f'{job_id}.{suffix}' for suffix in ('json', 'exit', 'log'))
    record = {**scope, 'job_id': job_id, 'pid': pid, 'pgid': pid, 'start_ticks': identity.start_ticks,
              'phase': 'queued', 'log_path': str(logfile), 'exit_code_path': str(exit_code),
              'started_at': started.isoformat(timespec='seconds'), 'config_path': str(config),
              'subset': _batch_subset()}
    log_fd = os.open(logfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(log_fd, 'wb', buffering=0) as handle:
        _write_record(metadata, record, new=True)
        return _run_registered(workflow, config, foreground=foreground, ready=ready, go=go,
                               record=record, metadata=metadata, exit_code=exit_code, handle=handle,
                               lock_dir=lock_dir, slots=limits['max_concurrent_batches'],
                               backend=backend, site=site, job=job, stopping=lambda: canceled)


def _run_registered(workflow, config, *, foreground, ready, go, record, metadata, exit_code,
                    handle, lock_dir, slots, backend, site, job, stopping):
    log = _transcript(handle, foreground)
    slot, code = None, 1
    try:
        with os.fdopen(ready, 'wb', buffering=0) as out:
            out.write(record['job_id'].encode('ascii'))
        with os.fdopen(go, 'rb', buffering=0) as start:
            if start.read(1) != b'1':
                log(b'Local launcher did not acknowledge registration; not running.\n')
                return code
        slot = _slot(lock_dir, slots, stopping, log)
        if slot is None or stopping():
            code = _CANCELED
            return code
        backend.check_allocation(job, site)
        _write_record(metadata, {**record, 'phase': 'running'})
        code = _core(workflow, config, record['job_id'], slot, foreground=foreground, stopping=stopping, log=log)
        return code
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log(f'Local worker stopped: {exc}\n'.encode('utf-8', errors='replace'))
        return code
    finally:
        # Includes grandchildren left behind by a terminating core. Do not let
        # our session leader (or lease) go away while those processes are live.
        try:
            while next(live_group_members(record['pgid']), None) is not None:
                time.sleep(POLL_SECONDS)
            _atomic_write(exit_code, str(code), new=True)
        finally:
            if slot is not None:
                os.close(slot)


def _launch(workflow, config, *, foreground):
    scope = machine_scope()
    # Surface configuration failures to the caller before spawning a detached worker.
    _batch_subset()
    LocalBackend().validate_config(load_site(workflow/'config/cluster.json')['scheduler'])
    launcher = []
    if not foreground:
        for name in ('nohup', 'setsid'):
            command = shutil.which(name)
            if not command:
                raise ValueError(f'Local background launch requires {name}')
            launcher.append(command)
    ready_recv, ready_send = os.pipe()
    start_recv, start_send = os.pipe()
    out = None if foreground else subprocess.DEVNULL
    job_id = None
    try:
        try:
            argv = [*launcher, sys.executable, '-u', str(workflow/'local_runner.py'), str(workflow),
                    '--worker', str(ready_send), str(start_recv)]
            if foreground:
                argv.append('--foreground')
            proc = subprocess.Popen(argv, cwd=config.parent, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                    start_new_session=foreground, pass_fds=(ready_send, start_recv))
        finally:
            os.close(ready_send)
            os.close(start_recv)
        if not select.select([ready_recv], [], [], REGISTRATION_TIMEOUT)[0]:
            raise ValueError('Local worker did not register before deadline; no start acknowledgment sent')
        receipt = os.read(ready_recv, 128).decode('ascii')
        if not receipt:
            raise ValueError('Local worker exited without verified registration; check frozen site and lock paths')
        candidate = LocalBackend().parse_job_id(receipt)
        record = read_record(candidate, config.parent, scope)
        if record['pid'] != proc.pid or LocalBackend().job_state(candidate, {'project': config.parent}) != 'queued':
            raise ValueError('Could not verify registered local worker session')
        # The worker cannot emit its first log line before this ID has flushed.
        print(candidate, flush=True)
        job_id = candidate
        os.write(start_send, b'1')
        if not foreground:
            return 0
        code = proc.wait()
        return code if code >= 0 else 128 - code
    except KeyboardInterrupt:
        if job_id and foreground:
            LocalBackend().cancel_job(job_id, {'project': config.parent})
        return 130
    finally:
        os.close(ready_recv)
        os.close(start_send)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('--foreground', action='store_true')
    parser.add_argument('--worker', type=int, nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        workflow = args.workflow.resolve(strict=True)
        config = _project_config(workflow)
        if args.worker:
            return _worker(workflow, config, foreground=args.foreground, ready=args.worker[0], go=args.worker[1])
        return _launch(workflow, config, foreground=args.foreground)
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f'Local scheduler: {exc}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
