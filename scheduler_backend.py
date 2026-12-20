"""Scheduler adapters; only confirmed scheduler evidence may release a lock."""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess


_PBS_QSTAT_FALLBACKS = ('/opt/pbs/bin/qstat', '/opt/gridview/pbs/dispatcher/bin/qstat')
_PBS_SERVER = r'[A-Za-z0-9][A-Za-z0-9_.-]*'
_PBS_JOB_ID = re.compile(rf'\d+(?:\[\d*\])?(?:\.(?P<server>{_PBS_SERVER}))?(?:@{_PBS_SERVER})?')
_PBS_STATES = dict.fromkeys('QHWTS', 'queued')
_PBS_STATES.update(dict.fromkeys('RE', 'running'))
_PBS_STATES.update(dict.fromkeys('CFX', 'finished'))
_PBS_ABSENT = re.compile(r'(?:qstat:\s*)?(?:Unknown|Invalid) Job(?: Id)?(?:\s+(\S+))?', re.I)
ROOT = Path(__file__).resolve().parent


def _pbs_qstat():
    command = shutil.which('qstat')
    if command:
        return command
    for command in _PBS_QSTAT_FALLBACKS:
        if Path(command).is_file() and os.access(command, os.X_OK):
            return command
    return None


def _pbs_query(command, option, job_id, env):
    """Return a normalized state, explicit 'absent', or unknown evidence (None)."""
    try:
        result = subprocess.run([command, option, job_id], capture_output=True,
                                text=True, timeout=15, env=env)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    stdout, stderr = result.stdout or '', result.stderr or ''
    if result.returncode:
        # Accept only a standalone diagnostic about the requested job, not a
        # substring in mixed output such as connection/authorization failures.
        match = _PBS_ABSENT.fullmatch(f'{stdout}\n{stderr}'.strip())
        return 'absent' if match and match.group(1) in (None, job_id) else None
    if stderr.strip():
        return None
    listed = re.findall(r'^[ \t]*Job Id:[ \t]*(\S+)[ \t]*$', stdout, re.M)
    if listed:
        requested = job_id.split('@', 1)[0]
        returned = listed[0].split('@', 1)[0]
        if len(listed) != 1 or (returned if '.' in requested else returned.split('.', 1)[0]) != requested:
            return None
    states = re.findall(r'^[ \t]*job_state[ \t]*=[ \t]*(\w+)[ \t]*$', stdout, re.M)
    return _PBS_STATES.get(states[0].upper()) if len(states) == 1 else None


class SchedulerBackend:
    """Common interface for submission and status evidence."""
    name = ''

    def validate_config(self, scheduler_cfg):
        raise NotImplementedError

    def build_submit_command(self, site, cfg, script_path, env_vars, *, foreground=False):
        raise NotImplementedError

    def parse_job_id(self, stdout):
        raise NotImplementedError

    def job_state(self, job_id, meta=None):
        raise NotImplementedError

    def active_user_jobs(self):
        """Return known active IDs, or None if the listing cannot be verified."""
        raise NotImplementedError

    def cancel_job(self, job_id, meta=None):
        raise NotImplementedError

    def current_runtime_context(self):
        return {'scheduler': self.name, 'job_id': os.environ.get('CONFONMR_JOB_ID'),
                'workdir': os.environ.get('CONFONMR_WORKDIR'), 'host': socket.gethostname()}

    def check_allocation(self, cfg, site=None):
        raise NotImplementedError

    def describe_queue(self, job_id, meta=None):
        state = self.job_state(job_id, meta)
        return f'{self.name} 作业 {job_id}：{state or "状态暂不可核实"}'


def _scheduler_text(value):
    return isinstance(value, str) and not any(c in value for c in '\r\n\x00')


def _export_assignments(env_vars):
    for key, value in env_vars.items():
        if (not isinstance(key, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key)
                or not _scheduler_text(value) or ',' in value):
            raise ValueError('调度器导出变量名无效，或变量值含逗号/换行/NUL')
        yield f'{key}={value}'


class PBSBackend(SchedulerBackend):
    name = 'pbs'

    def validate_config(self, scheduler_cfg):
        keys = {'type', 'queue', 'walltime', 'node_resource', 'extra_qsub_args'}
        if not isinstance(scheduler_cfg, dict) or set(scheduler_cfg) != keys or scheduler_cfg['type'] != self.name:
            raise ValueError('PBS scheduler 字段有缺失或多余')
        queue, walltime, node_resource = (scheduler_cfg[k] for k in ('queue', 'walltime', 'node_resource'))
        if not all(map(_scheduler_text, (queue, walltime, node_resource))):
            raise ValueError('PBS字段必须为不含换行的字符串')
        if (not queue or 'CHANGE_ME' in queue or not re.fullmatch(r'\d+:\d{2}:\d{2}', walltime)
                or '{cores}' not in node_resource):
            raise ValueError('请填写PBS队列、时限和包含{cores}的节点资源格式')
        extra = scheduler_cfg['extra_qsub_args']
        if not isinstance(extra, list) or not all(map(_scheduler_text, extra)):
            raise ValueError('extra_qsub_args应为不含换行的参数列表')

    def scheduler_arguments(self, site, cfg):
        scheduler = site['scheduler']
        self.validate_config(scheduler)
        resource = scheduler['node_resource'].format(cores=cfg['cores'], memory_gb=cfg['memory_gb'])
        if not _scheduler_text(resource):
            raise ValueError('PBS参数不能含换行')
        return ['-q', scheduler['queue'], '-l', resource, '-l', 'walltime='+scheduler['walltime'],
                *scheduler['extra_qsub_args']]

    def build_submit_command(self, site, cfg, script_path, env_vars, *, foreground=False):
        if foreground:
            raise ValueError('--foreground 仅支持 local 调度器')
        exports = ','.join(_export_assignments(env_vars))
        return ['qsub', *self.scheduler_arguments(site, cfg),
                *(['-v', exports] if exports else []), str(script_path)]

    def parse_job_id(self, stdout):
        first = next((line.strip() for line in stdout.splitlines() if line.strip()), '')
        if not _PBS_JOB_ID.fullmatch(first):
            raise ValueError('PBS 提交返回的作业号无法识别；请核查队列，不要直接重提')
        return first

    def current_runtime_context(self):
        context = super().current_runtime_context()
        context['job_id'] = os.environ.get('PBS_JOBID') or context['job_id']
        context['workdir'] = context['workdir'] or os.environ.get('PBS_O_WORKDIR')
        return context

    def job_state(self, job_id, meta=None):
        """Return queued/running/finished, or None if PBS cannot confirm the state."""
        match = _PBS_JOB_ID.fullmatch(str(job_id))
        if not match:
            return None
        try:
            command = _pbs_qstat()
        except OSError:
            return None
        if not command:
            return None
        job_id = match.group()
        env = os.environ.copy()
        if match['server']:
            env.setdefault('PBS_SERVER', match['server'])
        state = _pbs_query(command, '-f', job_id, env)
        if state != 'absent':
            return state
        state = _pbs_query(command, '-xf', job_id, env)
        return 'finished' if state == 'absent' else state


BACKEND_REGISTRY = {'pbs': PBSBackend}


def get_backend(name_or_site):
    """Instantiate a supported adapter; never silently route to the wrong scheduler."""
    if isinstance(name_or_site, dict):
        scheduler = name_or_site.get('scheduler')
        name_or_site = scheduler.get('type') if isinstance(scheduler, dict) else None
    if not isinstance(name_or_site, str) or name_or_site not in BACKEND_REGISTRY:
        raise ValueError('不支持的调度器类型：'+str(name_or_site))
    return BACKEND_REGISTRY[name_or_site]()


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
