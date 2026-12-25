"""Site-trusted argv adapters for LSF, SGE and custom schedulers."""
import getpass
import json
import os
from pathlib import Path
import re
import shlex
import xml.etree.ElementTree as ET

from runtime_resources import positive_int, require_memory
from scheduler_common import SchedulerBackend, export_assignments, run_scheduler, scheduler_text


ROOT = Path(__file__).resolve().parent
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*')
_NUMERIC_ID = re.compile(r'[0-9]+')
_ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_PLACEHOLDER = re.compile(r'\{([a-z_]+)\}')
_PLACEHOLDERS = {
    'submit_cmd': frozenset(('script', 'env', 'cores', 'memory_gb')),
    'status_cmd': frozenset(('job_id',)),
    'list_cmd': frozenset(('user',)),
    'cancel_cmd': frozenset(('job_id',)),
}
_REQUIRED = {'submit_cmd': {'script', 'env'}, 'status_cmd': {'job_id'},
             'list_cmd': set(), 'cancel_cmd': {'job_id'}}
_STATES = ('queued', 'running', 'finished')


class _TemplateBackend(SchedulerBackend):
    """A configured command is a trusted executable and fixed argv template.

    Values substituted from the project or queue are data, not evaluated code.
    Site wrappers must preserve that boundary and provide authoritative output.
    """
    commands = {}
    states = {}
    id_pattern = _NUMERIC_ID
    submission_pattern = None
    extra_keys = frozenset()
    runtime_job_env = ''
    runtime_workdir_env = ''

    def _scheduler(self, meta=None):
        site = getattr(self, 'site', None)
        project = (meta or {}).get('project')
        candidates = ([Path(project)/'workflow/config/cluster.json'] if project is not None else [])
        fallback = ROOT/'config/cluster.json'
        if site is None:
            candidates.append(fallback)
        for path in candidates:
            try:
                loaded = json.loads(path.read_text(encoding='utf-8-sig'))
            except FileNotFoundError:
                continue
            if not isinstance(loaded, dict) or 'scheduler' not in loaded:
                raise ValueError(f'{path} 未配置 scheduler')
            scheduler = loaded['scheduler']
            if path == fallback and isinstance(scheduler, dict) and scheduler.get('type') != self.name:
                # A module installed for several sites may have a different
                # default scheduler; it cannot supply overrides for this one.
                break
            self.validate_config(scheduler)
            return scheduler
        scheduler = site.get('scheduler') if site is not None else {'type': self.name}
        self.validate_config(scheduler)
        return scheduler

    def validate_config(self, scheduler_cfg):
        known = {'type', 'job_id_regex', *_PLACEHOLDERS, *(f'{s}_states' for s in _STATES)} | self.extra_keys
        if (not isinstance(scheduler_cfg, dict) or scheduler_cfg.get('type') != self.name
                or set(scheduler_cfg) - known):
            raise ValueError(f'{self.name} scheduler 字段错误或含未识别字段')
        for field, allowed in _PLACEHOLDERS.items():
            if field not in scheduler_cfg:
                continue
            argv = scheduler_cfg[field]
            if (not isinstance(argv, list) or not argv
                    or not all(scheduler_text(arg) and arg.strip() for arg in argv)
                    or argv[0].startswith('-') or '{' in argv[0] or '}' in argv[0]):
                raise ValueError(f'{field} 必须为非空 argv 列表，且可执行文件不能是占位符')
            used = set()
            for arg in argv[1:]:
                used.update(_PLACEHOLDER.findall(arg))
                literal = _PLACEHOLDER.sub('', arg)
                if '{' in literal or '}' in literal:
                    raise ValueError(f'{field} 含无效占位符')
            if used - allowed or _REQUIRED[field] - used:
                raise ValueError(f'{field} 含不支持的占位符或缺少必需占位符')
        self._submit_pattern(scheduler_cfg)
        self._state_map(scheduler_cfg)

    def _submit_pattern(self, scheduler):
        if 'job_id_regex' not in scheduler:
            if self.submission_pattern is not None:
                return self.submission_pattern
            raise ValueError('custom 需要 job_id_regex')
        regex = scheduler['job_id_regex']
        if not scheduler_text(regex) or not regex:
            raise ValueError('job_id_regex 应为单行正则')
        try:
            pattern = re.compile(regex)
        except re.error as exc:
            raise ValueError('job_id_regex 无效') from exc
        if pattern.groups != 1:
            raise ValueError('job_id_regex 必须恰好包含一个作业号捕获组')
        return pattern

    def _state_map(self, scheduler):
        states = {}
        for state in _STATES:
            codes = scheduler.get(f'{state}_states', list(self.states.get(state, ())))
            if not isinstance(codes, list):
                raise ValueError(f'{state}_states 应为状态列表')
            for code in codes:
                if (not scheduler_text(code) or not code or any(c.isspace() for c in code)
                        or code in states):
                    raise ValueError(f'{state}_states 含无效或重复状态码')
                states[code] = state
        if not states:
            raise ValueError('scheduler 必须至少配置一个已知状态')
        return states

    def _command(self, scheduler, field, **values):
        argv = scheduler.get(field, self.commands.get(field))
        if argv is None:
            return None
        command = [_PLACEHOLDER.sub(lambda match: values[match[1]], arg) for arg in argv]
        if not all(scheduler_text(arg) and arg.strip() for arg in command):
            raise ValueError(f'{field} 含无效命令参数')
        return command

    def build_submit_command(self, site, cfg, script_path, env_vars, *, foreground=False):
        if foreground:
            raise ValueError('--foreground 仅支持 local 调度器')
        scheduler = site['scheduler']
        self.validate_config(scheduler)
        cores = positive_int(cfg.get('cores'))
        memory = positive_int(cfg.get('memory_gb'))
        if cores is None or memory is None:
            raise ValueError('调度器提交要求正整数 cores 和 memory_gb')
        script = str(script_path)
        if not scheduler_text(script) or not script.strip() or script.startswith('-'):
            raise ValueError('无效的调度器入口脚本路径')
        if self.name == 'lsf' and 'submit_cmd' not in scheduler:
            # bsub accepts a command and can reparse it in a job shell; quote
            # only that built-in command operand, not a site wrapper's argv.
            script = shlex.quote(script)
        exports = ','.join(export_assignments({**env_vars, 'CONFONMR_SCHEDULER': self.name}))
        return self._command(scheduler, 'submit_cmd', script=script, env=exports,
                             cores=str(cores), memory_gb=str(memory))

    def parse_job_id(self, stdout):
        scheduler = self._scheduler()
        text = stdout.strip()
        match = self._submit_pattern(scheduler).fullmatch(text) if scheduler_text(text) else None
        if not match or not self._valid_id(match[1]):
            raise ValueError(f'{self.name} 提交返回的作业号无法识别；请核查队列，不要直接重提')
        return match[1]

    def _valid_id(self, job_id):
        return isinstance(job_id, str) and self.id_pattern.fullmatch(job_id)

    def _rows(self, scheduler, field, **values):
        argv = scheduler.get(field, self.commands.get(field))
        if argv is None:
            return None
        if any('{user}' in arg for arg in argv):
            user = getpass.getuser()
            if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]*', user):
                return None
            values['user'] = user
        command = self._command(scheduler, field, **values)
        result = run_scheduler(command)
        if result is None or result.returncode:
            return None
        return self._rows_from_result(scheduler, field, result)

    def _rows_from_result(self, scheduler, field, result):
        if (result.stderr or '').strip():
            return None
        return self._decode_rows(scheduler, field, result.stdout or '')

    def _decode_rows(self, scheduler, field, stdout):
        records = [line.split() for line in stdout.splitlines() if line.strip()]
        if any(len(record) != 2 for record in records):
            return None
        return self._map_rows(scheduler, records)

    def _map_rows(self, scheduler, records):
        states = self._state_map(scheduler)
        rows = {}
        for job_id, code in records:
            if not self._valid_id(job_id) or code not in states or job_id in rows:
                return None
            rows[job_id] = states[code]
        return rows

    def job_state(self, job_id, meta=None):
        if not self._valid_id(job_id):
            return None
        try:
            scheduler = self._scheduler(meta)
            rows = self._rows(scheduler, 'status_cmd', job_id=job_id)
        except (OSError, ValueError, KeyError):
            return None
        # Only the built-in SGE query is an authoritative multi-job snapshot.
        if rows is None or (len(rows) != 1 and not self._uses_snapshot(scheduler, 'status_cmd')):
            return None
        return rows.get(job_id)

    def _uses_snapshot(self, scheduler, field):
        return False

    def active_user_jobs(self, meta=None):
        try:
            scheduler = self._scheduler(meta)
            rows = self._rows(scheduler, 'list_cmd')
        except (OSError, ValueError, KeyError):
            return None
        return None if rows is None else {job_id for job_id, state in rows.items() if state != 'finished'}

    def cancel_job(self, job_id, meta=None):
        if not self._valid_id(job_id):
            raise ValueError(f'无效 {self.name} 作业号')
        try:
            scheduler = self._scheduler(meta)
            command = self._command(scheduler, 'cancel_cmd', job_id=job_id)
        except (OSError, ValueError) as exc:
            raise ValueError(f'{self.name} 取消配置无法核实，未发出取消请求') from exc
        if command is None:
            raise ValueError(f'{self.name} 未配置 cancel_cmd，未发出取消请求')
        result = run_scheduler(command)
        if result is None or result.returncode or (result.stderr or '').strip():
            raise ValueError(f'{self.name} 取消结果无法确认，请先查队列')

    def _runtime_context(self, job_env, workdir_env):
        context = super().current_runtime_context()
        job_id = os.environ.get(job_env) or context['job_id']
        workdir = context['workdir'] or os.environ.get(workdir_env)
        context['job_id'] = job_id if self._valid_id(job_id) else None
        context['workdir'] = workdir if scheduler_text(workdir) and workdir.strip() else None
        return context

    def current_runtime_context(self):
        return self._runtime_context(self.runtime_job_env, self.runtime_workdir_env)

    def _allocation(self, site):
        raise NotImplementedError

    def check_allocation(self, cfg, site=None):
        site = site if site is not None else getattr(self, 'site', None)
        nodes, slots = self._allocation(site)
        cores = positive_int(cfg.get('cores'))
        if nodes != 1 or slots is None or cores is None or slots < cores:
            raise ValueError(f'{self.name} cannot verify sufficient slots in a single-node allocation')
        require_memory(cfg, site)


class LSFBackend(_TemplateBackend):
    name = 'lsf'
    commands = {
        'submit_cmd': ['bsub', '-n', '{cores}', '-R', 'span[hosts=1]', '-env', 'all,{env}', '{script}'],
        'status_cmd': ['bjobs', '-a', '-noheader', '-o', 'jobid stat', '{job_id}'],
        'list_cmd': ['bjobs', '-noheader', '-o', 'jobid stat', '-u', '{user}'],
        'cancel_cmd': ['bkill', '{job_id}'],
    }
    submission_pattern = re.compile(r'Job <([0-9]+)> is submitted(?: to (?:default )?queue <[^<>\s]+>)?\.')
    states = {'queued': ('PEND', 'PSUSP'), 'running': ('RUN', 'USUSP', 'SSUSP'), 'finished': ('DONE', 'EXIT')}
    runtime_job_env = 'LSB_JOBID'
    runtime_workdir_env = 'LS_SUBCWD'

    def _rows_from_result(self, scheduler, field, result):
        if (field == 'list_cmd' and field not in scheduler and isinstance(result.stdout, str)
                and not result.stdout.strip() and (result.stderr or '').strip() == 'No unfinished job found'):
            return {}  # Native empty-list diagnostic can also be emitted on stderr.
        return super()._rows_from_result(scheduler, field, result)

    def _decode_rows(self, scheduler, field, stdout):
        if field == 'list_cmd' and field not in scheduler and stdout.strip() == 'No unfinished job found':
            return {}  # Native empty-list response; only after a clean exit.
        return super()._decode_rows(scheduler, field, stdout)

    def _allocation(self, site):
        allocation = os.environ.get('LSB_MCPU_HOSTS')
        if allocation:
            fields = allocation.split()
            slots = [positive_int(value) for value in fields[1::2]]
            if len(fields) % 2 or not fields or None in slots:
                return None, None
            return len(set(fields[::2])), sum(slots)
        hosts = os.environ.get('LSB_HOSTS', '').split()
        return len(set(hosts)), len(hosts)


class SGEBackend(_TemplateBackend):
    name = 'sge'
    commands = {
        # Grid Engine can ignore the shebang depending on its shell_start_mode.
        'submit_cmd': ['qsub', '-terse', '-cwd', '-S', '/bin/bash', '-pe', 'smp', '{cores}',
                       '-v', '{env}', '{script}'],
        'status_cmd': ['qstat', '-xml', '-u', '{user}'],
        'list_cmd': ['qstat', '-xml', '-u', '{user}'],
        'cancel_cmd': ['qdel', '{job_id}'],
    }
    submission_pattern = re.compile(r'([0-9]+)')
    states = {'queued': ('qw', 'hqw'), 'running': ('r', 't')}
    runtime_job_env = 'JOB_ID'
    runtime_workdir_env = 'SGE_O_WORKDIR'

    def _allocation(self, site):
        return positive_int(os.environ.get('NHOSTS')), positive_int(os.environ.get('NSLOTS'))

    def _uses_snapshot(self, scheduler, field):
        return field not in scheduler

    def _decode_rows(self, scheduler, field, stdout):
        if not self._uses_snapshot(scheduler, field):
            return super()._decode_rows(scheduler, field, stdout)
        if '<!DOCTYPE' in stdout:
            return None
        try:
            root = ET.fromstring(stdout)
        except (ValueError, ET.ParseError):
            return None
        if (root.tag != 'job_info' or sorted(child.tag for child in root) != ['job_info', 'queue_info']
                or (root.text or '').strip()):
            return None
        records = []
        for section in root:
            if (section.text or '').strip() or (section.tail or '').strip():
                return None
            for job in section:
                if job.tag != 'job_list' or (job.text or '').strip() or (job.tail or '').strip():
                    return None
                ids, states = job.findall('JB_job_number'), job.findall('state')
                if len(ids) != 1 or len(states) != 1 or len(ids[0]) or len(states[0]):
                    return None
                records.append(((ids[0].text or '').strip(), (states[0].text or '').strip()))
        return self._map_rows(scheduler, records)


class CustomBackend(_TemplateBackend):
    name = 'custom'
    id_pattern = _ID
    extra_keys = frozenset(('job_id_env', 'workdir_env', 'slots_env', 'hosts_env'))

    def validate_config(self, scheduler_cfg):
        super().validate_config(scheduler_cfg)
        if not {'submit_cmd', 'status_cmd'} <= scheduler_cfg.keys():
            raise ValueError('custom 需要 submit_cmd 和 status_cmd')
        for field in self.extra_keys & scheduler_cfg.keys():
            value = scheduler_cfg[field]
            if not isinstance(value, str) or not _ENV_NAME.fullmatch(value):
                raise ValueError(f'{field} 应为环境变量名')

    def current_runtime_context(self):
        # A core worker may already have a normalized context exported; do not
        # require rereading the site file just to report that identity.
        if getattr(self, 'site', None) is None and os.environ.get('CONFONMR_JOB_ID'):
            return self._runtime_context('', '')
        try:
            scheduler = self._scheduler()
        except (ValueError, OSError):
            scheduler = {}
        return self._runtime_context(scheduler.get('job_id_env', ''), scheduler.get('workdir_env', ''))

    def _allocation(self, site):
        scheduler = site['scheduler'] if site is not None else self._scheduler()
        self.validate_config(scheduler)
        nodes = os.environ.get(scheduler.get('hosts_env', 'CONFONMR_ALLOCATED_NODES'))
        slots = os.environ.get(scheduler.get('slots_env', 'CONFONMR_ALLOCATED_CORES'))
        return positive_int(nodes), positive_int(slots)
