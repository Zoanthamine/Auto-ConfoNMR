"""Slurm submission and allocation evidence; absence alone never releases a lock."""
import getpass
import json
import math
import os
from pathlib import Path
import re
from string import Formatter

from runtime_resources import available_cpu_count, memory_safety_margin, positive_int, require_memory
from scheduler_common import SchedulerBackend, export_assignments, run_scheduler, scheduler_text


_CLUSTER = r'[A-Za-z0-9][A-Za-z0-9_.-]*'
_CLUSTER_HEADER = re.compile(rf'CLUSTER:[ \t]+({_CLUSTER})')
_JOB = re.compile(rf'(?P<job>[0-9]+)(?:;(?P<cluster>{_CLUSTER}))?')
_ABSENT = re.compile(r'(?:(?:squeue: (?:error: )?)?slurm_load_jobs error: |squeue: error: )'
                     r'Invalid job id specified')
# Other workloads on the same account can be arrays or heterogeneous jobs.
_QUEUE_JOB = re.compile(rf'[0-9]+(?:_[0-9]+|_\[[0-9,:%-]+\]|\+[0-9]+)?(?:;{_CLUSTER})?')
_STEP = re.compile(r'[0-9]+\.(?:batch|extern|interactive|[0-9]+)')
_TIME = re.compile(r'(?:[0-9]+-)?[0-9]+:[0-5][0-9]:[0-5][0-9]')
_MEMORY = re.compile(r'[0-9]+[KMGTkmgt]?')
_QUEUED = frozenset(('PENDING', 'CONFIGURING', 'REQUEUE_HOLD', 'REQUEUED', 'REQUEUE_FED',
                     'RESV_DEL_HOLD', 'SPECIAL_EXIT'))
_RUNNING = frozenset(('RUNNING', 'COMPLETING', 'SUSPENDED', 'STOPPED', 'RESIZING', 'STAGE_OUT',
                      'SIGNALING'))
_FINISHED = frozenset(('COMPLETED', 'FAILED', 'TIMEOUT', 'CANCELLED', 'NODE_FAIL', 'OUT_OF_MEMORY',
                       'PREEMPTED', 'BOOT_FAIL', 'DEADLINE'))
_REQUIRED = frozenset(('type', 'partition', 'time'))
_OPTIONS = ('account', 'qos', 'constraint', 'gres')
_OPTIONAL = frozenset((*_OPTIONS, 'mem_format', 'cpus_per_task_format', 'use_scheduler_tmpdir',
                       'extra_sbatch_args'))
_DEFAULT_MEMORY_FORMAT = '{allocation_memory_gb}G'
_MANAGED_EXTRA_FLAGS = frozenset((
    '--wrap', '--array', '--nodes', '--nodefile', '--ntasks', '--cpus-per-task', '--cpus-per-gpu',
    '--ntasks-per-core', '--ntasks-per-gpu', '--ntasks-per-node', '--ntasks-per-socket',
    '--ntasks-per-tres', '--tasks-per-node', '--tres-per-task', '--segment', '--het-group', '--pack-group',
    '--export', '--export-file', '--parsable', '--quiet', '--jobid', '--wait',
))
# Recognized options that can consume a separate argv word. Other long site
# options with values can use --name=value, which cannot become a script path.
_LONG_EXTRA_VALUES = frozenset((
    '--account', '--acctg-freq', '--batch', '--bb', '--bbf', '--begin', '--chdir', '--cluster',
    '--cluster-constraint', '--clusters', '--comment', '--constraint', '--container', '--container-id',
    '--core-spec', '--cores-per-socket', '--cpu-freq', '--deadline', '--delay-boot', '--dependency',
    '--distribution', '--error', '--exclude', '--extra', '--extra-node-info', '--gpu-bind', '--gpu-freq',
    '--gpus', '--gpus-per-node',
    '--gpus-per-socket', '--gpus-per-task', '--gres', '--gres-flags', '--hint', '--input',
    '--job-name', '--licenses', '--mail-type', '--mail-user', '--mcs-label', '--mem',
    '--mem-bind', '--mem-per-cpu', '--mem-per-gpu', '--mincpus', '--network', '--nodelist',
    '--open-mode', '--output', '--partition', '--prefer', '--priority', '--profile', '--qos',
    '--reservation', '--signal', '--sockets-per-node', '--switches', '--threads-per-core',
    '--thread-spec', '--time', '--time-min', '--tmp', '--wait-all-nodes', '--wckey',
))
_MANAGED_SHORT_FLAGS = frozenset('aNncQFW')
_SHORT_EXTRA_VALUES = frozenset('ABbCdDeGiJLMmopqStwx')
_SHORT_EXTRA_SWITCHES = frozenset('HkOsv')
_CLUSTER_OPTIONS = frozenset(('--cluster', '--clusters', '-M'))


def _validate_extra_value(option, value):
    if option in ('--nodelist', '-w') and not re.fullmatch(_CLUSTER, value):
        raise ValueError('extra_sbatch_args 只能用 --nodelist/-w 固定在一个明确节点')


def _extra_clusters(extra):
    """Reject positional jobs/overrides and return named submission targets."""
    if not isinstance(extra, list) or not all(scheduler_text(arg) and arg for arg in extra):
        raise ValueError('extra_sbatch_args 应为不含空参数、换行或 NUL 的参数列表')
    clusters, waiting = (), None

    def consume(option, value):
        nonlocal clusters
        _validate_extra_value(option, value)
        if option in _CLUSTER_OPTIONS:
            names = tuple(value.split(','))
            if (clusters or len(set(names)) != len(names)
                    or any(not re.fullmatch(_CLUSTER, name) or name.lower() == 'all' for name in names)):
                raise ValueError('extra_sbatch_args 集群路由须只指定一次，且使用明确集群名（可用逗号分隔）')
            clusters = names

    for arg in extra:
        if waiting is not None:
            if arg.startswith('-') or arg == ':':
                raise ValueError(f'extra_sbatch_args 中 {waiting} 值缺失；必要时使用选项=值')
            consume(waiting, arg)
            waiting = None
        elif arg.startswith('--'):
            option, equals, value = arg.partition('=')
            if (not re.fullmatch(r'--[A-Za-z][A-Za-z0-9-]*', option)
                    or any(flag.startswith(option) for flag in _MANAGED_EXTRA_FLAGS)):
                if option != '--' and '--wait'.startswith(option):
                    raise ValueError('extra_sbatch_args 不允许 --wait 阻塞获取提交回执')
                raise ValueError(f'extra_sbatch_args 不允许重定义作业结构或脚本：{option}')
            if option not in _CLUSTER_OPTIONS and any(flag.startswith(option) for flag in _CLUSTER_OPTIONS):
                raise ValueError('extra_sbatch_args 中集群选项请使用 --clusters 完整名称')
            if option != '--nodelist' and '--nodelist'.startswith(option):
                raise ValueError('extra_sbatch_args 中节点选项请使用 --nodelist 完整名称')
            if equals:
                consume(option, value)
            elif option in _LONG_EXTRA_VALUES:
                waiting = option
        elif arg.startswith('-') and len(arg) > 1:
            for i, option in enumerate(arg[1:], start=1):
                if option in _MANAGED_SHORT_FLAGS:
                    if option == 'W':
                        raise ValueError('extra_sbatch_args 不允许 -W 阻塞获取提交回执')
                    raise ValueError(f'extra_sbatch_args 不允许重定义作业结构：-{option}')
                if option in _SHORT_EXTRA_VALUES:
                    if i == len(arg)-1:
                        waiting = '-'+option
                    else:
                        consume('-'+option, arg[i+1:])
                    break  # Any remaining characters are this option's value.
                if option not in _SHORT_EXTRA_SWITCHES:
                    raise ValueError(f'extra_sbatch_args 无法核实选项：-{option}；请使用长选项')
        else:
            raise ValueError('extra_sbatch_args 不允许位置参数或异构作业分隔符；可使用 --选项=值')
    if waiting is not None:
        raise ValueError(f'extra_sbatch_args 中 {waiting} 值缺失')
    return clusters


def _expand_format(template, values, pattern, key):
    if not scheduler_text(template):
        raise ValueError(f'{key} 必须为不含换行或 NUL 的资源格式')
    try:
        parts = Formatter().parse(template)
        if any(field is not None and (field not in values or spec or conversion is not None)
               for _, field, spec, conversion in parts):
            raise ValueError
        value = template.format_map(values)
    except ValueError as exc:
        raise ValueError(f'{key} 只支持简单的资源占位符') from exc
    if not pattern.fullmatch(value):
        raise ValueError(f'{key} 未生成有效的 Slurm 资源值')
    return value


def _cluster_args(match):
    return ['--clusters='+match['cluster']] if match['cluster'] else []


def _match_job(job_id):
    match = _JOB.fullmatch(str(job_id))
    if (match is None or positive_int(match['job']) is None
            or (match['cluster'] or '').lower() == 'all'):
        return None
    return match


def _squeue_payload(text, cluster):
    """Strip one native header only if it names the queried cluster."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    first, _, body = text.partition('\n')
    header = _CLUSTER_HEADER.fullmatch(first.rstrip())
    if header is None:
        return text
    return body.strip() if header[1] == cluster else None


def _query(command, *, squeue_job=False, squeue_cluster=None):
    # Do not let inherited CLI filters (e.g. SQUEUE_STATES or SCANCEL_USER)
    # silently change the meaning of an exact query or cancellation.
    prefix = command[0].upper()+'_'
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(prefix) and key != 'SLURM_CLUSTERS'}
    result = run_scheduler(command, env=env)
    if result is None:
        return None
    stdout = result.stdout
    if command[0] == 'squeue':
        stdout = _squeue_payload(stdout, squeue_cluster)
    stderr = (result.stderr or '').strip()
    if squeue_job and result.returncode == 1 and stdout == '' and _ABSENT.fullmatch(stderr):
        # Older/completed records can be purged from the controller. This
        # only authorizes accounting lookup; it is not terminal evidence.
        return ''
    if result.returncode or stderr:
        return None
    return stdout.strip() if isinstance(stdout, str) else None


def _state(code):
    if code in _QUEUED:
        return 'queued'
    if code in _RUNNING:
        return 'running'
    if code in _FINISHED:
        return 'finished'
    return None


def _accounting_state(text, job_id):
    root_states = []
    for line in text.splitlines():
        fields = [part.strip() for part in line.split('|')]
        if len(fields) != 2 or not all(fields):
            return None
        reported_id, status = fields
        if reported_id != job_id:
            if _STEP.fullmatch(reported_id) and reported_id.startswith(job_id+'.'):
                continue
            return None
        # sacct can print `CANCELLED by 1234`. A trailing '+' indicates
        # truncation; never use an incomplete state as terminal evidence.
        if re.fullmatch(r'CANCELLED by [0-9]+', status):
            status = 'CANCELLED'
        root_states.append(_state(status))
    return root_states[0] if len(root_states) == 1 else None


class SlurmBackend(SchedulerBackend):
    name = 'slurm'
    script_name = 'run_nmr.slurm'

    def validate_config(self, scheduler_cfg):
        if (not isinstance(scheduler_cfg, dict) or not _REQUIRED <= scheduler_cfg.keys()
                or scheduler_cfg.keys()-_REQUIRED-_OPTIONAL or scheduler_cfg['type'] != self.name):
            raise ValueError('Slurm scheduler 字段有缺失或多余')
        partition = scheduler_cfg['partition']
        time = scheduler_cfg['time']
        if (not scheduler_text(partition) or not partition.strip() or 'CHANGE_ME' in partition
                or not scheduler_text(time) or not _TIME.fullmatch(time)):
            raise ValueError('请填写 Slurm 分区和 HH:MM:SS 或 D-HH:MM:SS 时限')
        if not all(scheduler_text(scheduler_cfg.get(key, '')) for key in _OPTIONS):
            raise ValueError('Slurm 可选字段必须为不含换行或 NUL 的字符串')
        _extra_clusters(scheduler_cfg.get('extra_sbatch_args', []))
        if type(scheduler_cfg.get('use_scheduler_tmpdir', False)) is not bool:
            raise ValueError('use_scheduler_tmpdir 必须是布尔值')
        values = {'cores': 16, 'memory_gb': 60, 'allocation_memory_gb': 65}
        _expand_format(scheduler_cfg.get('cpus_per_task_format', '{cores}'), values,
                       re.compile(r'[0-9]+'), 'cpus_per_task_format')
        template = scheduler_cfg.get('mem_format', _DEFAULT_MEMORY_FORMAT)
        if template is not None:
            _expand_format(template, values, _MEMORY, 'mem_format')

    def build_submit_command(self, site, cfg, script_path, env_vars, *, foreground=False):
        if foreground:
            raise ValueError('--foreground 仅支持 local 调度器')
        scheduler = site['scheduler']
        self.validate_config(scheduler)
        cores, memory = (positive_int(cfg[k]) for k in ('cores', 'memory_gb'))
        if cores is None or memory is None:
            raise ValueError('Slurm 需要正整数 cores 和 memory_gb')
        values = {'cores': cores, 'memory_gb': memory,
                  # Slurm/cgroup counts the runner and its children too. Leave
                  # room for that usage above the shared available-memory check.
                  'allocation_memory_gb': math.ceil(memory+memory_safety_margin(site, env={}))+1}
        cpus = _expand_format(scheduler.get('cpus_per_task_format', '{cores}'), values,
                              re.compile(r'[0-9]+'), 'cpus_per_task_format')
        if (positive_int(cpus) or 0) < cores:
            raise ValueError('Slurm --cpus-per-task 低于 job.json cores')
        extra = scheduler.get('extra_sbatch_args', [])
        routed = bool(_extra_clusters(extra))
        exports = {**env_vars, 'CONFONMR_SLURM_USE_TMPDIR': str(int(scheduler.get('use_scheduler_tmpdir', False))),
                   'CONFONMR_SLURM_KEEP_CLUSTER': str(int(routed))}
        request = ['--job-name=ConfoNMR', '--partition='+scheduler['partition'], '--time='+scheduler['time'],
                   '--nodes=1', '--ntasks=1', '--cpus-per-task='+cpus]
        template = scheduler.get('mem_format', _DEFAULT_MEMORY_FORMAT)
        if template is not None:
            request.append('--mem='+_expand_format(template, values, _MEMORY, 'mem_format'))
        request.extend(f'--{key}={scheduler[key]}' for key in _OPTIONS if scheduler.get(key))
        return ['sbatch', *extra, '--parsable', *request,
                '--export='+','.join(['ALL', *export_assignments(exports)]), str(script_path)]

    def parse_job_id(self, stdout):
        job_id = stdout.strip()
        if not _match_job(job_id):
            raise ValueError('Slurm 提交返回的作业号无法识别；请核查队列，不要直接重提')
        return job_id

    def job_state(self, job_id, meta=None):
        match = _match_job(job_id)
        if match is None:
            return None
        job = match['job']
        cluster_args = _cluster_args(match)
        text = _query(['squeue', *cluster_args, '-h', '-j', job, '-o', '%T', '--states=all'],
                      squeue_job=True, squeue_cluster=match['cluster'])
        if text is None:
            return None
        if text:
            return _state(text)
        # A clean empty queue response is not terminal evidence by itself.
        # Widen State so, e.g., `CANCELLED by <uid>` isn't clipped to `CANCELLED+`.
        text = _query(['sacct', *cluster_args, '-j', job, '--format=JobIDRaw,State%64', '--noheader', '-P'])
        return _accounting_state(text, job) if text is not None else None

    def _list_clusters(self, meta):
        project = (meta or {}).get('project')
        site = getattr(self, 'site', None)
        if project is not None:
            frozen = Path(project)/'workflow'/'config'/'cluster.json'
            site = json.loads(frozen.read_text(encoding='utf-8-sig'))
        elif site is None:
            return ()
        scheduler = site['scheduler']
        if scheduler['type'] != self.name:
            raise ValueError('项目未冻结 Slurm 路由')
        return _extra_clusters(scheduler.get('extra_sbatch_args', []))

    def active_user_jobs(self, meta=None):
        try:
            user = getpass.getuser()
            clusters = self._list_clusters(meta)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not user or not scheduler_text(user):
            return None
        jobs = set()
        for cluster in clusters or (None,):
            cluster_args = ['--clusters='+cluster] if cluster else []
            text = _query(['squeue', *cluster_args, '-h', '-u', user, '-o', '%i %T', '--states=all'],
                          squeue_cluster=cluster)
            if text is None:
                return None
            for line in text.splitlines():
                fields = line.split()
                if len(fields) != 2 or not _QUEUE_JOB.fullmatch(fields[0]):
                    return None
                job, _, reported_cluster = fields[0].partition(';')
                if cluster and reported_cluster and reported_cluster != cluster:
                    return None
                state = _state(fields[1])
                if state is None:
                    return None
                if state != 'finished':
                    target = cluster or reported_cluster
                    jobs.add(f'{job};{target}' if target else job)
        return jobs

    def cancel_job(self, job_id, meta=None):
        match = _match_job(job_id)
        if match is None:
            raise ValueError('无效 Slurm 作业号')
        if _query(['scancel', *_cluster_args(match), match['job']]) is None:
            raise ValueError('Slurm 取消结果无法确认，请先查队列')

    def current_runtime_context(self):
        context = super().current_runtime_context()
        native = os.environ.get('SLURM_JOB_ID', '')
        cluster = ''
        if os.environ.get('CONFONMR_SLURM_KEEP_CLUSTER') == '1':
            cluster = ';'+os.environ.get('SLURM_CLUSTER_NAME', '')
        match = _match_job(native+cluster) if re.fullmatch(r'[0-9]+', native) else None
        context['job_id'] = match.group() if match else None
        context['workdir'] = os.environ.get('SLURM_SUBMIT_DIR') or context['workdir']
        return context

    def check_allocation(self, cfg, site=None):
        env = os.environ
        node_counts = [positive_int(env[name]) for name in ('SLURM_JOB_NUM_NODES', 'SLURM_NNODES')
                       if name in env]
        tasks = positive_int(env.get('SLURM_NTASKS', '1'))
        if not node_counts or any(count != 1 for count in node_counts) or tasks != 1:
            raise ValueError('This workflow requires one allocated Slurm node and one task')
        cpus = positive_int(env.get('SLURM_CPUS_PER_TASK'))
        if cpus is None or cfg['cores'] > min(cpus, available_cpu_count()):
            raise ValueError('This workflow requires enough allocated Slurm CPUs per task')
        memory_per_cpu = positive_int(env.get('SLURM_MEM_PER_CPU'))
        if memory_per_cpu:
            node_memory = positive_int(env.get('SLURM_MEM_PER_NODE'))
            caps = [memory_per_cpu*cpus, *([node_memory] if node_memory else [])]
            env = {**env, 'SLURM_MEM_PER_NODE': str(min(caps))}
        require_memory(cfg, site, env=env)
