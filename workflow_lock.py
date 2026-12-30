"""Common candidate, submission and publication gates with stale-owner verification."""
from contextlib import contextmanager, ExitStack
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid

import pbs_scheduler
from pbs_qstat import JobState, read_job_record, valid_job_id
from science_runtime import require, save


def _process_alive(pid):
    if os.name=='nt':
        # os.kill(pid,0) is NOT a probe on Windows: signal 0 is CTRL_C_EVENT and
        # GenerateConsoleCtrlEvent(0,pid) broadcasts Ctrl+C to that process group,
        # which kills the caller's own console session.
        import ctypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        handle=kernel.OpenProcess(0x1000,False,int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            error=ctypes.get_last_error()
            if error in (87,1168):   # ERROR_INVALID_PARAMETER / ERROR_NOT_FOUND
                return False
            return True if error==5 else None  # ERROR_ACCESS_DENIED: exists
        try:
            code=ctypes.c_uint()
            if not kernel.GetExitCodeProcess(handle,ctypes.byref(code)):
                return None
            return code.value==259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid,0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _pbs_job_state(pbs_job_id):
    """'running' / 'finished' for a reliable reply, None for an inconclusive query.

    A crashed PBS job leaves its atomic gate behind, and the next submission would
    be refused forever. Only a definite scheduler answer unblocks the project;
    "cannot connect" must never be read as "job finished".
    """
    if not valid_job_id(pbs_job_id):
        return None
    qstat = shutil.which('qstat')
    if not qstat:
        fallback = Path('/opt/gridview/pbs/dispatcher/bin/qstat')
        if fallback.is_file() and os.access(fallback, os.X_OK):
            qstat = str(fallback)
    if not qstat:
        return None
    job_str = str(pbs_job_id)
    env = os.environ.copy()
    if '.' in job_str and 'PBS_SERVER' not in env:
        env['PBS_SERVER'] = job_str.split('.', 1)[1].split('.', 1)[0]
    try:
        state, _ = pbs_scheduler.query_job(job_str, executable=qstat, env=env)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if state in (JobState.TERMINAL, JobState.MISSING):
        return 'finished'
    return 'running' if state == JobState.ACTIVE else None


def _guard_owner(path):
    try:
        owner=read_job_record(Path(path))
    except (OSError,ValueError,RecursionError):
        return None
    name = Path(path).parent.name
    return owner if isinstance(owner,dict) and owner.get('guard_name', name) == name else None


def guard_is_stale(owner):
    """True only when the recorded owner is provably gone.

    Unreadable owners stay authoritative: an unscheduled process may still be
    writing its record, so the gate is released only by evidence.
    """
    if (not isinstance(owner, dict) or type(owner.get('pid')) is not int
            or not 0 < owner['pid'] <= 2**31 - 1
            or any(not isinstance(owner.get(k), str) or not owner[k].strip()
                   or owner[k].strip() != owner[k] for k in ('host', 'token'))
            or (owner.get('pbs_job_id') is not None and not valid_job_id(owner['pbs_job_id']))):
        return False
    if owner.get('host')==socket.gethostname():
        return _process_alive(owner['pid']) is False
    return _pbs_job_state(owner.get('pbs_job_id'))=='finished'


def reclaim_stale_guard(guard):
    """Remove a provably abandoned gate atomically. Returns the stale owner record or None."""
    owner=_guard_owner(guard/'owner.json')
    if not guard_is_stale(owner):
        return None
    token = owner.get('token', '')
    claim = guard.parent/('.workflow.reclaim_'+hashlib.sha256(f'{guard.name}:{token}'.encode()).hexdigest())
    try:
        claim.mkdir()
    except FileExistsError:
        return None
    stale_tmp = guard.parent / (guard.name + '.stale_' + uuid.uuid4().hex)
    try:
        if _guard_owner(guard/'owner.json') != owner:
            return None
        guard.rename(stale_tmp)
    except (FileNotFoundError, OSError):
        return None
    finally:
        claim.rmdir()
    shutil.rmtree(stale_tmp, ignore_errors=True)
    return owner


class GateBusy(ValueError):
    """A gate is already held. Retrying acquisition never retries the protected work."""


@contextmanager
def output_lock(output, guard_name='.workflow.guard', *, reclaim=True, fresh=False):
    """One atomic shared gate on every node; kernel locks provide an extra check."""
    output.mkdir(parents=True, exist_ok=True)
    guard=output/guard_name
    try:
        guard.mkdir()
    except FileExistsError as exc:
        # A dead PID cannot establish that an entire managed unit exited.
        if fresh:
            raise ValueError('Managed candidate guard already exists: '+str(guard)) from exc
        if not reclaim:
            raise GateBusy('Existing workflow guard: '+str(guard)) from exc
        stale=reclaim_stale_guard(guard)
        if stale is None:
            raise GateBusy('Another workflow/postprocessor is using '+str(output)+'; inspect '
                             +str(guard/'owner.json')+' (a gate left by a crashed run can be removed '
                             'with: nmrflow.py unlock <job.json>)') from exc
        print('Workflow gate left by crashed run reclaimed: '+str(stale),file=sys.stderr)
        try:
            guard.mkdir()
        except FileExistsError as retry_exc:
            raise GateBusy('Another workflow/postprocessor is using '+str(output)+'; inspect '
                             +str(guard/'owner.json')) from retry_exc
    owner_path=guard/'owner.json'
    owner={'token':uuid.uuid4().hex,'pid':os.getpid(),'host':socket.gethostname(),
           'guard_name':guard_name,
           'pbs_job_id':os.environ.get('PBS_JOBID'),'started':time.strftime('%Y-%m-%d %H:%M:%S'),
           'mechanism':'atomic_directory_and_kernel','kernel_lock_errno':None}
    try:
        save(owner_path,owner)
        lock_file = output/(guard_name+'.lock' if guard_name != '.workflow.guard' else '.workflow.lock')
        if not reclaim and os.path.lexists(lock_file):
            from runtime_files import _checked
            require(_checked(lock_file, directory=False).st_nlink == 1, 'Linked workflow lock')
        # Managed first attempts never reuse a lock inode or follow an old link.
        with lock_file.open('x+b' if fresh else 'a+b') as handle:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b'0');handle.flush()
                handle.seek(0)
                lock,unlock=lambda:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1),lambda:msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                lock,unlock=lambda:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB),lambda:fcntl.flock(handle,fcntl.LOCK_UN)
            acquired=False
            try:
                try:
                    lock();acquired=True
                except OSError as exc:
                    if os.name!='nt' and exc.errno in (errno.ENOLCK,errno.ENOSYS,errno.EOPNOTSUPP):
                        # All V2 clients still hold the SAME atomic-directory gate.
                        # Never fall back to a separate per-node/local lock.
                        owner.update(mechanism='atomic_directory',kernel_lock_errno=exc.errno)
                        save(owner_path,owner)
                    elif exc.errno in (errno.EACCES,errno.EAGAIN):
                        raise ValueError('Another workflow/postprocessor is using '+str(output)) from exc
                    else:
                        raise ValueError('Workflow lock service failed for '+str(output)+': '+str(exc)) from exc
                yield handle
            finally:
                if acquired:
                    handle.seek(0)  # msvcrt unlocks relative to the current offset.
                    unlock()
    finally:
        if owner_path.is_file():
            require(json.loads(owner_path.read_text(encoding='utf-8'))['token']==owner['token'],'Workflow gate ownership changed; retained '+str(guard))
            owner_path.unlink()
        guard.rmdir()


def unlock_project(output, force=False, guard_name='.workflow.guard'):
    """Release a workflow gate by hand when the scheduler cannot prove it stale."""
    guard=Path(output)/guard_name
    if not guard.exists():
        print('No workflow gate to release: '+str(guard))
        return
    if not force:
        # Use the same evidence, atomic claim and ownership recheck as automatic recovery.
        if not guard.is_dir() or reclaim_stale_guard(guard) is None:
            raise ValueError('Workflow gate is still owned or ownership is unclear: ' + str(guard)
                             + '; rerun with --force only after confirming that run is gone')
    elif guard.is_dir():
        shutil.rmtree(guard)
    else:
        guard.unlink()
    print('Released workflow gate: '+str(guard))


@contextmanager
def candidate_locks(output, candidate_ids, *, reclaim=True, fresh=False):
    with ExitStack() as locks:
        handles = {}
        for cid in sorted(candidate_ids):
            require(re.fullmatch(r'[A-Za-z0-9_-]+', cid) is not None, 'Invalid candidate ID: '+cid)
            handles[cid] = locks.enter_context(output_lock(
                output, guard_name='.workflow.guard_cand_'+cid, reclaim=reclaim, fresh=fresh))
        yield handles


@contextmanager
def _project_post_guard(output, candidates, *, complete, reclaim=True):
    with output_lock(output, guard_name='.workflow.guard_post', reclaim=reclaim):
        incomplete = [c['id'] for c in candidates if not complete(output/c['id'])]
        require(not incomplete, 'All candidates must be complete before postprocessing. 计算未完成或产物校验失败：'
                + ', '.join(incomplete))
        yield


@contextmanager
def postprocess_lock(output, candidates, *, complete, reclaim=True):
    with candidate_locks(output, [candidate['id'] for candidate in candidates], reclaim=reclaim) as handles:
        with _project_post_guard(output, candidates, complete=complete, reclaim=reclaim):
            yield handles
