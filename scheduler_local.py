"""Local Linux scheduler: scoped allocation, durable status, and group cancellation."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import sys
import tempfile
import time
from typing import NamedTuple

from runtime_resources import GIB, available_cpu_count, available_memory_bytes, memory_safety_margin
from scheduler_common import SchedulerBackend, scheduler_text


ROOT = Path(__file__).resolve().parent
PROC = Path('/proc')
JOB_ID = re.compile(r'local_([1-9][0-9]*)_[0-9]{14}', re.ASCII)
BOOT_ID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
PID_NAMESPACE = re.compile(r'pid:\[[0-9]+\]')
SCHEDULER_DEFAULTS = {'max_concurrent_batches': 1, 'max_cores': 0,
                      'max_memory_gb': 0, 'lock_dir': ''}
CANCEL_GRACE_SECONDS = 5
CANCEL_CONFIRM_SECONDS = 2
_UNREADABLE = (OSError, ValueError, UnicodeError, RecursionError, TypeError)


class ProcStat(NamedTuple):
    state: str
    pgid: int
    sid: int
    start_ticks: int


def _job_pid(job_id):
    match = JOB_ID.fullmatch(job_id) if isinstance(job_id, str) else None
    if not match or len(match[1]) > 10 or not 2 <= int(match[1]) < 2**31:
        raise ValueError('Invalid local job ID')
    return int(match[1])


def parse_proc_stat(line, pid):
    """The final ')' ends comm, which itself can contain spaces or parentheses."""
    end = line.rfind(')')
    if end < 0 or not line.startswith(f'{pid} ('):
        raise ValueError('Invalid Linux process stat')
    tail = line[end+1:].split()
    if len(tail) < 20 or len(tail[0]) != 1 or tail[0] not in 'RSDZTtXxKWPI':
        raise ValueError('Invalid Linux process stat fields')
    result = ProcStat(tail[0], int(tail[2]), int(tail[3]), int(tail[19]))
    if min(result[1:]) < 0:
        raise ValueError('Invalid Linux process identifiers')
    return result


def read_proc_stat(pid):
    # Linux comm is an arbitrary byte string; only the numeric tail is parsed.
    return parse_proc_stat((PROC/str(pid)/'stat').read_bytes().decode('latin1'), pid)


def machine_scope():
    """Protect a shared filesystem from foreign host, boot, namespace or UID reuse."""
    if sys.platform != 'linux':
        raise ValueError('Local scheduler requires Linux /proc')
    boot_id = (PROC/'sys/kernel/random/boot_id').read_text(encoding='ascii').strip()
    pid_namespace = os.readlink(PROC/'self/ns/pid')
    if not BOOT_ID.fullmatch(boot_id) or not PID_NAMESPACE.fullmatch(pid_namespace):
        raise ValueError('Cannot verify local boot or PID namespace')
    read_proc_stat(os.getpid())  # An absent target is meaningful only with a usable procfs.
    return {'hostname': socket.gethostname(), 'boot_id': boot_id,
            'pid_namespace': pid_namespace, 'uid': os.geteuid()}


def private_directory(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError(f'Local scheduler directory must be owned by this UID and not shared-writable: {path}')
    return path


def _project(meta):
    if not isinstance(meta, dict) or not meta.get('project'):
        raise ValueError('Local job lookup requires project metadata')
    project = Path(meta['project']).resolve(strict=True)
    if not project.is_dir():
        raise ValueError('Local job lookup requires a project directory')
    return project


def _read_private(path, uid):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding='utf-8') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            raise ValueError('Unsafe local scheduler record or receipt')
        text = handle.read(65537)
        if len(text) > 65536:
            raise ValueError('Oversized local scheduler record or receipt')
        return text


def write_local_text(path, content, *, new):
    """Publish a complete local receipt; exclusive writes never replace prior evidence."""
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


def read_record(job_id, project, scope):
    pid = _job_pid(job_id)
    spool = private_directory(project/'.local_jobs')
    record = json.loads(_read_private(spool/f'{job_id}.json', scope['uid']))
    if (not isinstance(record, dict) or record.get('job_id') != job_id
            or type(record.get('uid')) is not int or record['uid'] != scope['uid']
            or not scheduler_text(record.get('hostname')) or not record['hostname']
            or not isinstance(record.get('boot_id'), str) or not BOOT_ID.fullmatch(record['boot_id'])
            or not isinstance(record.get('pid_namespace'), str) or not PID_NAMESPACE.fullmatch(record['pid_namespace'])
            or any(type(record.get(k)) is not int or record[k] != pid for k in ('pid', 'pgid'))
            or type(record.get('start_ticks')) is not int or record['start_ticks'] <= 0
            or record.get('phase') not in ('queued', 'running')
            or record.get('exit_code_path') != str(spool/f'{job_id}.exit')
            or record.get('log_path') != str(spool/f'{job_id}.log')):
        raise ValueError('Invalid or foreign local job metadata')
    config = Path(record['config_path']) if isinstance(record.get('config_path'), str) else None
    if config is None or not config.is_absolute() or config.parent != project:
        raise ValueError('Local job does not belong to this project')
    return record


def _cancellation_path(record):
    return Path(record['exit_code_path']).with_suffix('.cancelled')


def _cancellation_payload(record):
    keys = ('job_id', 'pid', 'pgid', 'start_ticks', 'hostname', 'boot_id', 'pid_namespace', 'uid', 'config_path')
    return {'type': 'sigkill_group_absent', **{key: record[key] for key in keys}}


def _has_cancellation_receipt(record):
    try:
        receipt = json.loads(_read_private(_cancellation_path(record), record['uid']))
    except FileNotFoundError:
        return False
    expected = _cancellation_payload(record)
    if (not isinstance(receipt, dict) or receipt.keys() != expected.keys() | {'observed_at'}
            or any(type(receipt[key]) is not type(value) or receipt[key] != value for key, value in expected.items())
            or not isinstance(receipt['observed_at'], str)
            or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00',
                                receipt['observed_at'])):
        raise ValueError('Invalid local cancellation receipt')
    return True


def _record_cancellation(record):
    receipt = {**_cancellation_payload(record), 'observed_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    try:
        write_local_text(_cancellation_path(record), json.dumps(receipt, ensure_ascii=False), new=True)
    except FileExistsError:
        if not _has_cancellation_receipt(record):
            raise


def _inspect(record, scope):
    """Return (state, signalable); only the exact live session leader may anchor a signal."""
    pid = record['pid']
    try:
        receipt = _read_private(Path(record['exit_code_path']), record['uid']).strip()
    except FileNotFoundError:
        pass
    else:
        if not re.fullmatch(r'[0-9]{1,3}', receipt) or int(receipt) > 255:
            raise ValueError('Invalid local exit receipt')
        return 'finished', False

    if _has_cancellation_receipt(record):
        return 'finished', False

    # Valid durable receipts survive reboots. Without one a record is actionable
    # only on its original host, boot, namespace and UID.
    if any(record[key] != value for key, value in scope.items()):
        return None, False

    try:
        proc = read_proc_stat(pid)
    except FileNotFoundError:
        # The process group may outlive its leader after an *external* kill.
        # Do not release a lock or target the numeric group without an anchor.
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return 'finished', False
        return None, False
    if proc.start_ticks != record['start_ticks']:
        # A new process with the same PID could not coexist with the old PGID.
        return 'finished', False
    if (proc.pgid != pid or proc.sid != pid
            or (PROC/str(pid)).stat().st_uid != record['uid']):
        return None, False
    # A zombie can still anchor our old group ID but must not be signalled.
    if proc.state in 'ZXx':
        return (None if next(live_group_members(pid), None) is not None else 'finished'), False
    return record['phase'], True


def live_group_members(pgid):
    for directory in PROC.iterdir():
        if not directory.name.isascii() or not directory.name.isdecimal():
            continue
        pid = int(directory.name)
        if pid == pgid:
            continue
        try:
            # Check group before opening proc/stat for unrelated or hidden processes.
            if os.getpgid(pid) != pgid:
                continue
            proc = read_proc_stat(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
        if proc.pgid == pgid and proc.sid == pgid and proc.state not in 'ZXx':
            yield pid


class LocalBackend(SchedulerBackend):
    name = 'local'
    script_name = 'run_nmr.local.sh'

    def validate_config(self, scheduler_cfg):
        if (not isinstance(scheduler_cfg, dict) or scheduler_cfg.get('type') != self.name
                or scheduler_cfg.keys() - SCHEDULER_DEFAULTS.keys() - {'type'}):
            raise ValueError('Invalid local scheduler fields')
        values = {**SCHEDULER_DEFAULTS, **scheduler_cfg}
        for key in ('max_concurrent_batches', 'max_cores', 'max_memory_gb'):
            if type(values[key]) is not int or values[key] < (1 if key == 'max_concurrent_batches' else 0):
                raise ValueError(f'scheduler.{key} must be a valid nonnegative limit (slots at least 1)')
        lock_dir = values['lock_dir']
        if not scheduler_text(lock_dir) or lock_dir and not Path(lock_dir).is_absolute():
            raise ValueError('scheduler.lock_dir must be empty or an absolute single-line path')

    def build_submit_command(self, site, cfg, script_path, env_vars, *, foreground=False):
        self.validate_config(site['scheduler'])
        assignments = {'CANDIDATE_SUBSET': '', 'BATCH_TAG': '', **env_vars, 'CONFONMR_PYTHON': site['python']}
        for key, value in assignments.items():
            if (not isinstance(key, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key)
                    or not scheduler_text(value)):
                raise ValueError('Invalid local scheduler environment assignment')
        return ['env', '-u', 'BASH_ENV', *(f'{k}={v}' for k, v in assignments.items()), 'bash', str(script_path),
                *(['--foreground'] if foreground else [])]

    def parse_job_id(self, stdout):
        line = next((line.strip() for line in stdout.splitlines() if line.strip()), '')
        _job_pid(line)
        return line

    def job_state(self, job_id, meta=None):
        try:
            scope = machine_scope()
            return _inspect(read_record(job_id, _project(meta), scope), scope)[0]
        except _UNREADABLE:
            return None

    def active_user_jobs(self, meta=None):
        try:
            scope = machine_scope()
            project = _project(meta)
            try:
                spool = private_directory(project/'.local_jobs')
            except FileNotFoundError:
                return set()
            jobs = set()
            for path in spool.iterdir():
                if path.suffix != '.json':  # Includes atomic-write temporary files.
                    continue
                state, _ = _inspect(read_record(path.stem, project, scope), scope)
                if state is None:
                    return None
                if state in ('queued', 'running'):
                    jobs.add(path.stem)
            return jobs
        except _UNREADABLE:
            return None

    def cancel_job(self, job_id, meta=None):
        try:
            scope = machine_scope()
            record = read_record(job_id, _project(meta), scope)
            if not _inspect(record, scope)[1]:
                raise ValueError('Cannot verify the exact live local process group; no signal sent')
            if not self._signal_group(record, scope, signal.SIGTERM):
                return
            deadline = time.monotonic() + CANCEL_GRACE_SECONDS
            while time.monotonic() < deadline:
                state, _ = _inspect(record, scope)
                if state == 'finished':
                    return
                time.sleep(0.1)
            state, verified = _inspect(record, scope)
            if verified:
                if self._signal_group(record, scope, signal.SIGKILL):
                    self._confirm_killed_group(record, scope)
            elif state != 'finished':
                raise ValueError('Exact process group no longer verifiable; refused SIGKILL')
        except (OSError, TypeError, UnicodeError, RecursionError) as exc:
            raise ValueError(f'Local cancellation could not verify or signal the group: {exc}') from exc

    @staticmethod
    def _signal_group(record, scope, sig):
        try:
            os.killpg(record['pgid'], sig)
        except ProcessLookupError:
            if _inspect(record, scope)[0] != 'finished':
                raise ValueError('Local process group changed before signaling; check status')
            return False
        return True

    @staticmethod
    def _confirm_killed_group(record, scope):
        # Do not synthesize a worker exit code. Record positive evidence only
        # after the kernel confirms the group is absent in this scope.
        deadline = time.monotonic() + CANCEL_CONFIRM_SECONDS
        while True:
            try:
                os.killpg(record['pgid'], 0)
            except ProcessLookupError:
                _record_cancellation(record)
                return
            if time.monotonic() >= deadline:
                # A zombie may retain the group ID until reaped. Existing status
                # evidence can be enough *locally*, but not for a durable receipt.
                if _inspect(record, scope)[0] == 'finished':
                    return
                raise ValueError('SIGKILL sent but local process group termination is not yet verified; check status')
            time.sleep(0.1)

    def current_runtime_context(self):
        context = super().current_runtime_context()
        job_id, workdir = context['job_id'], context['workdir']
        context.update(job_id=None, workdir=None)
        if os.environ.get('CONFONMR_SCHEDULER') != self.name or not job_id or not workdir:
            return context
        try:
            scope = machine_scope()
            record = read_record(job_id, _project({'project': workdir}), scope)
            state, verified = _inspect(record, scope)
            if (state == 'running' and verified and os.getpgrp() == record['pgid']
                    and os.getsid(0) == record['pgid']):
                context.update(job_id=job_id, workdir=workdir)
        except _UNREADABLE:
            pass
        return context

    def check_allocation(self, cfg, site=None):
        if site is None:
            from cluster_config import load_site
            site = load_site(ROOT/'config/cluster.json')
        self.validate_config(site['scheduler'])
        limits = {**SCHEDULER_DEFAULTS, **site['scheduler']}
        cores, memory = (cfg.get(key) for key in ('cores', 'memory_gb'))
        if type(cores) is not int or type(memory) is not int or min(cores, memory) < 1:
            raise ValueError('Local allocation requires positive integer cores and memory_gb')
        effective_cores = available_cpu_count()
        if cores > min(effective_cores, limits['max_cores'] or effective_cores):
            raise ValueError('Local requested cores exceed the effective CPU or site limit')
        if limits['max_memory_gb'] and memory > limits['max_memory_gb']:
            raise ValueError('Local requested memory exceeds the site limit')
        # Do not use unrelated Slurm variables inherited from a login shell.
        available = available_memory_bytes(env={})
        if available is None or available < (memory + memory_safety_margin(site, {}))*GIB:
            raise ValueError('Local effective memory could not be verified or is below request plus safety margin')
