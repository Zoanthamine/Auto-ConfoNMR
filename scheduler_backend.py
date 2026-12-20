"""Scheduler adapters; only confirmed scheduler evidence may release a lock."""
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from runtime_resources import positive_int, require_memory
from scheduler_common import SchedulerBackend, export_assignments, run_scheduler, scheduler_text
from scheduler_extensions import CustomBackend, LSFBackend, SGEBackend
from scheduler_local import LocalBackend
from scheduler_slurm import SlurmBackend


_PBS_QSTAT_FALLBACKS = ('/opt/pbs/bin/qstat', '/opt/gridview/pbs/dispatcher/bin/qstat')
_PBS_SERVER = r'[A-Za-z0-9][A-Za-z0-9_.-]*'
_PBS_JOB_ID = re.compile(rf'\d+(?:\[\d*\])?(?:\.(?P<server>{_PBS_SERVER}))?(?:@{_PBS_SERVER})?')
_PBS_STATES = dict.fromkeys('QHWTS', 'queued')
_PBS_STATES.update(dict.fromkeys('RE', 'running'))
_PBS_STATES.update(dict.fromkeys('CFX', 'finished'))
_PBS_ABSENT = re.compile(r'(?:qstat:\s*)?(?:Unknown|Invalid) Job(?: Id)?(?:\s+(\S+))?', re.I)
_PBS_NO_HISTORY = re.compile(
    r"(?:qstat:[ \t]*)?(?:(?:invalid|illegal|unknown) option[ \t]+--[ \t]*['\"]?x['\"]?"
    r"|(?:job )?history (?:is )?(?:not enabled|disabled)\.?)", re.I)
_TORQUE_EMPTY_XML = re.compile(
    r'(?:<\?xml[ \t][^<>]*\?>\s*)?<(?:Data\s*/\s*>|Data>\s*</Data>)')
ROOT = Path(__file__).resolve().parent


def _pbs_listing_header(line):
    return (not line or re.fullmatch(r'[A-Za-z0-9_.-]+:', line)
            or re.fullmatch(r'[\s-]+', line) or re.match(r"(?:job\s+id\b|Req'd\b)", line, re.I))


def _pbs_qstat():
    command = shutil.which('qstat')
    if command:
        return command
    for command in _PBS_QSTAT_FALLBACKS:
        if Path(command).is_file() and os.access(command, os.X_OK):
            return command
    return None


def _pbs_query(command, option, job_id, env):
    """Return normalized state and display rows; 'absent' is internal only."""
    result = run_scheduler([command, option, job_id], env=env)
    if result is None:
        return None, ()
    stdout, stderr = result.stdout or '', result.stderr or ''
    if result.returncode:
        # Accept only a standalone diagnostic about the requested job, not a
        # substring in mixed output such as connection/authorization failures.
        match = _PBS_ABSENT.fullmatch(f'{stdout}\n{stderr}'.strip())
        if match and match.group(1) in (None, job_id):
            return 'absent', ()
        if option == '-xf' and _PBS_NO_HISTORY.fullmatch(f'{stdout}\n{stderr}'.strip()):
            return 'history_unavailable', ()
        return None, ()
    if stderr.strip():
        return None, ()
    if option == '-xf' and _TORQUE_EMPTY_XML.fullmatch(stdout.strip()):
        return 'history_unavailable', ()
    # Count malformed fields too. Dropping a broken second record could
    # otherwise make a terminal state look unique and release a live lock.
    lines = [line.strip() for line in stdout.splitlines()]
    if any(line.lower().startswith('qstat:') for line in lines):
        return None, ()
    listed = [line for line in lines if re.match(r'Job\s+Id\b', line, re.I)]
    if listed:
        header = re.fullmatch(r'Job Id:\s*(\S+)', listed[0])
        if len(listed) != 1 or not header or not _PBS_JOB_ID.fullmatch(header[1]):
            return None, ()
        requested = job_id.split('@', 1)[0]
        returned = header[1].split('@', 1)[0]
        if (returned if '.' in requested else returned.split('.', 1)[0]) != requested:
            return None, ()
    states = [line for line in lines if re.match(r'job_state\b', line, re.I)]
    field = re.fullmatch(r'job_state\s*=\s*([A-Za-z])', states[0]) if len(states) == 1 else None
    state = _PBS_STATES.get(field[1].upper()) if field else None
    details = tuple(line.strip() for line in stdout.splitlines() if re.match(
        r'^[ \t]*(?:job_state|resources_used\.(?:walltime|cput)|exit_status)[ \t]*=', line, re.I))
    return state, details if state else ()


class PBSBackend(SchedulerBackend):
    name = 'pbs'
    script_name = 'run_nmr.pbs'

    def __init__(self):
        self._verified_qstat = None

    def validate_config(self, scheduler_cfg):
        keys = {'type', 'queue', 'walltime', 'node_resource', 'extra_qsub_args'}
        if not isinstance(scheduler_cfg, dict) or set(scheduler_cfg) != keys or scheduler_cfg['type'] != self.name:
            raise ValueError('PBS scheduler 字段有缺失或多余')
        queue, walltime, node_resource = (scheduler_cfg[k] for k in ('queue', 'walltime', 'node_resource'))
        if not all(map(scheduler_text, (queue, walltime, node_resource))):
            raise ValueError('PBS字段必须为不含换行的字符串')
        if (not queue or 'CHANGE_ME' in queue or not re.fullmatch(r'\d+:\d{2}:\d{2}', walltime)
                or '{cores}' not in node_resource):
            raise ValueError('请填写PBS队列、时限和包含{cores}的节点资源格式')
        extra = scheduler_cfg['extra_qsub_args']
        if not isinstance(extra, list) or not all(map(scheduler_text, extra)):
            raise ValueError('extra_qsub_args应为不含换行的参数列表')

    def scheduler_arguments(self, site, cfg):
        scheduler = site['scheduler']
        self.validate_config(scheduler)
        resource = scheduler['node_resource'].format(cores=cfg['cores'], memory_gb=cfg['memory_gb'])
        if not scheduler_text(resource):
            raise ValueError('PBS参数不能含换行')
        return ['-q', scheduler['queue'], '-l', resource, '-l', 'walltime='+scheduler['walltime'],
                *scheduler['extra_qsub_args']]

    def build_submit_command(self, site, cfg, script_path, env_vars, *, foreground=False):
        if foreground:
            raise ValueError('--foreground 仅支持 local 调度器')
        exports = ','.join(export_assignments(env_vars))
        return ['qsub', *self.scheduler_arguments(site, cfg),
                *(['-v', exports] if exports else []), str(script_path)]

    def parse_job_id(self, stdout):
        job_id = stdout.strip()
        if not _PBS_JOB_ID.fullmatch(job_id):
            raise ValueError('PBS 提交返回的作业号无法识别；请核查队列，不要直接重提')
        return job_id

    def current_runtime_context(self):
        context = super().current_runtime_context()
        context['job_id'] = os.environ.get('PBS_JOBID') or context['job_id']
        context['workdir'] = context['workdir'] or os.environ.get('PBS_O_WORKDIR')
        return context

    def job_state(self, job_id, meta=None):
        """Return queued/running/finished, or None if PBS cannot confirm the state."""
        return self._status(job_id)[0]

    def _status(self, job_id):
        match = _PBS_JOB_ID.fullmatch(str(job_id))
        if not match:
            return None, ()
        try:
            command = self._verified_qstat or _pbs_qstat()
        except OSError:
            return None, ()
        if not command:
            return None, ()
        job_id = match.group()
        env = os.environ.copy()
        if match['server']:
            env.setdefault('PBS_SERVER', match['server'])
        state, details = _pbs_query(command, '-f', job_id, env)
        if state != 'absent':
            return state, details
        state, details = _pbs_query(command, '-xf', job_id, env)
        # A known unsupported history option does not invalidate the active
        # query's absence evidence. Transport and unknown errors still do.
        return ('finished' if state in ('absent', 'history_unavailable') else state), details

    def _queue_listing(self):
        try:
            command = _pbs_qstat() or 'qstat'
            user = getpass.getuser()
        except (OSError, KeyError):
            return None
        result = run_scheduler([command, '-u', user])
        if result is None or result.returncode or (result.stderr or '').strip():
            return None
        self._verified_qstat = command
        return result.stdout or ''

    def verify_queue(self, meta=None):
        """PBS global health probe; callers check recorded job IDs separately."""
        text = self._queue_listing()
        if text is None:
            return False
        for line in map(str.strip, text.splitlines()):
            if _pbs_listing_header(line):
                continue
            columns = line.split()
            if len(columns) < 3 or not _PBS_JOB_ID.fullmatch(columns[0].rstrip('*')):
                return False
        return True

    def active_user_jobs(self, meta=None):
        text = self._queue_listing()
        if text is None:
            return None
        jobs = set()
        for line in text.splitlines():
            line = line.strip()
            if _pbs_listing_header(line):
                continue
            fields = line.split()
            if len(fields) < 3 or not _PBS_JOB_ID.fullmatch(fields[0]):
                return None
            code = fields[-2].upper()
            if code not in _PBS_STATES:
                return None
            if _PBS_STATES[code] != 'finished':
                jobs.add(fields[0])
        return jobs

    def cancel_job(self, job_id, meta=None):
        if not _PBS_JOB_ID.fullmatch(str(job_id)):
            raise ValueError('无效 PBS 作业号')
        qdel = shutil.which('qdel')
        if not qdel:
            qstat = _pbs_qstat()
            candidate = Path(qstat).with_name('qdel') if qstat else None
            if candidate and candidate.is_file() and os.access(candidate, os.X_OK):
                qdel = str(candidate)
        result = run_scheduler([qdel, str(job_id)]) if qdel else None
        if result is None or result.returncode:
            raise ValueError('PBS 取消结果无法确认，请先查队列')

    def check_allocation(self, cfg, site=None):
        path = os.environ.get('PBS_NODEFILE')
        if not path:
            raise ValueError('PBS_NODEFILE is required to verify the actual single-node allocation')
        try:
            slots = [line.strip() for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]
        except (OSError, UnicodeError) as exc:
            raise ValueError('PBS_NODEFILE is required to verify the actual single-node allocation') from exc
        count = max(len(slots), positive_int(os.environ.get('NCPUS')) or 0,
                    positive_int(os.environ.get('PBS_NCPUS')) or 0)
        if len(set(slots)) != 1 or cfg['cores'] > count:
            raise ValueError('This workflow requires enough allocated CPU slots on one node')
        require_memory(cfg, site)

    def describe_queue(self, job_id, meta=None):
        state, details = self._status(job_id)
        if not state:
            return f'PBS 作业 {job_id} 状态暂不可核实；未提交或修改计算。'
        if not details:
            return f'作业 {job_id} 已不在调度器记录中；请结合PBS结束日志核实退出状态。'
        return f'队列作业：{job_id}\n'+'\n'.join(details)


BACKEND_REGISTRY = {backend.name: backend for backend in (
    PBSBackend, SlurmBackend, LocalBackend, LSFBackend, SGEBackend, CustomBackend,
)}


def get_backend(name_or_site):
    """Instantiate a supported adapter; never silently route to the wrong scheduler."""
    site = name_or_site if isinstance(name_or_site, dict) else None
    if site is not None:
        scheduler = site.get('scheduler')
        name_or_site = scheduler.get('type') if isinstance(scheduler, dict) else None
    if not isinstance(name_or_site, str) or name_or_site not in BACKEND_REGISTRY:
        raise ValueError('不支持的调度器类型：'+str(name_or_site))
    backend = BACKEND_REGISTRY[name_or_site]()
    if site is not None:
        backend.site = site
    return backend


def resolve_scheduler_type(project=None, site=None):
    """Use the active allocation first, then site/frozen configuration, else PBS."""
    if os.environ.get('CONFONMR_SCHEDULER'):
        return os.environ['CONFONMR_SCHEDULER']
    if os.environ.get('PBS_JOBID'):
        return 'pbs'
    if os.environ.get('SLURM_JOB_ID'):
        return 'slurm'
    if site is not None:
        return site['scheduler']['type']
    paths = [ROOT/'config'/'cluster.json']
    if project is not None:
        paths.insert(0, Path(project)/'workflow'/'config'/'cluster.json')
    for path in dict.fromkeys(paths):
        try:
            text = path.read_text(encoding='utf-8-sig')
        except FileNotFoundError:
            continue
        return json.loads(text)['scheduler']['type']
    return 'pbs'


def has_compute_allocation(cfg):
    if cfg.get('allow_local_compute') is True:
        return True
    # No filesystem lookup: an installation's config is not proof of an allocation.
    name = os.environ.get('CONFONMR_SCHEDULER')
    if not name:
        name = 'pbs' if os.environ.get('PBS_JOBID') else 'slurm' if os.environ.get('SLURM_JOB_ID') else None
    return bool(name in BACKEND_REGISTRY and get_backend(name).current_runtime_context()['job_id'])
