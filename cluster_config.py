"""Site-specific PBS environment, separate from the scientific protocol."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sys
from runtime_files import _read_member, require_runtime_path

ROOT = Path(__file__).resolve().parent
EXTERNAL_RESOURCES = ('isostat',)
SOFTWARE = ('orca', 'openmpi', 'crest', 'shermo', 'obabel')
OPTIONAL_SOFTWARE = ('xtb', 'multiwfn', 'vmd', 'gmx')
EXTERNAL_WORKBOOKS = ()


def missing_resources(site,workbooks=True):
    source = Path(site['resource_bundle'])
    names = list(EXTERNAL_RESOURCES) + (['upstream/'+n for n in EXTERNAL_WORKBOOKS] if workbooks else [])
    return [name for name in names if not (source/name).is_file()]


def load_site(path=None):
    """Read explicit local settings; never silently use the author's cluster."""
    path = Path(path or ROOT/'config/cluster.json')
    require_runtime_path(path)
    if not path.is_file():
        raise ValueError('缺少集群配置：复制 config/cluster.example.json 为 config/cluster.json，按迁移说明填写。')
    site = json.loads(path.read_text(encoding='utf-8-sig'))
    required = {'python', 'projects_root', 'scratch_root', 'resource_bundle',
                'software', 'modules', 'path_prepend',
                'ld_library_path_prepend', 'scheduler'}
    if set(site) - {'pbs_publication'} != required:
        raise ValueError('集群配置字段有缺失或多余，请对照 cluster.example.json')
    if site.get('pbs_publication', 'exclusive') not in ('exclusive', 'private_reserved'):
        raise ValueError('Invalid PBS publication mode')
    if not (set(SOFTWARE) <= set(site['software']) <= (set(SOFTWARE) | set(OPTIONAL_SOFTWARE))):
        raise ValueError('software 字段必须包含：'+', '.join(SOFTWARE)+'（可选 '+', '.join(OPTIONAL_SOFTWARE)+'）')
    for key in ['python', 'projects_root', 'scratch_root', 'resource_bundle']:
        site[key] = str(Path(site[key]).expanduser())
        if not Path(site[key]).is_absolute() or 'CHANGE_ME' in site[key]:
            raise ValueError('请填写绝对路径：'+key)
    for key, value in site['software'].items():
        if not isinstance(value, str) or not value or 'CHANGE_ME' in value:
            raise ValueError('请填写软件路径或可执行命令：'+key)
        site['software'][key] = os.path.expanduser(value)
    for key in ['modules', 'path_prepend', 'ld_library_path_prepend']:
        if not isinstance(site[key], list) or not all(isinstance(v, str) and '\n' not in v for v in site[key]):
            raise ValueError('应为不含换行的字符串列表：'+key)
    for value in (site['python'], site['projects_root'], site['scratch_root'], site['resource_bundle'],
                  *site['software'].values(), *site['path_prepend'], *site['ld_library_path_prepend'],
                  *site['modules']):
        for entry in value.split(os.pathsep):
            require_runtime_path(entry)
    scheduler = site['scheduler']
    if set(scheduler) - {'torque_execution_queues'} != {'type', 'queue', 'walltime', 'node_resource', 'extra_qsub_args'} or scheduler['type'] != 'pbs':
        raise ValueError('本版提供PBS提交器；Slurm/LSF需要独立适配，不能直接填写为pbs')
    if 'torque_execution_queues' in scheduler:
        queues = scheduler['torque_execution_queues']
        if (not isinstance(queues, list) or not queues or
                not all(isinstance(q, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', q)
                        for q in queues) or len(set(queues)) != len(queues) or scheduler['queue'] in queues):
            raise ValueError('Invalid Torque execution queue list')
    if (not scheduler['queue'] or 'CHANGE_ME' in scheduler['queue']
            or not re.fullmatch(r'\d+:\d{2}:\d{2}', scheduler['walltime'])
            or '{cores}' not in scheduler['node_resource']):
        raise ValueError('请填写PBS队列、时限和包含{cores}的节点资源格式')
    if any('\n' in str(v) or '\r' in str(v) for v in [scheduler['queue'], scheduler['walltime'], scheduler['node_resource']]):
        raise ValueError('PBS字段不能含换行')
    if not Path(site['software']['openmpi']).is_absolute():
        raise ValueError('openmpi必须是安装根目录的绝对路径')
    if not isinstance(scheduler['extra_qsub_args'], list) or not all(isinstance(v, str) and '\n' not in v for v in scheduler['extra_qsub_args']):
        raise ValueError('extra_qsub_args应为参数列表')
    if scheduler['queue']!='pub_cpu' or any('mem=' in x or x.startswith('-q') for x in [scheduler['node_resource'],*scheduler['extra_qsub_args']]):
        raise ValueError('Use pub_cpu without PBS memory or queue overrides')
    _check_account_args(scheduler['extra_qsub_args'])
    return site


def install_resources(site, workflow,workbooks=True):
    """Copy licensed, locally installed helper resources into the fixed snapshot."""
    source = Path(site['resource_bundle'])
    missing = missing_resources(site,workbooks)
    if missing:
        raise ValueError('外部资源包缺少：'+', '.join(missing)+'；参见 docs/MIGRATION.md')
    def install(name, target):
        content = _read_member(source, name)
        mode = (source / name).lstat().st_mode & 0o777
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content)
        target.chmod(mode)

    for name in EXTERNAL_RESOURCES:
        install(name, Path(workflow) / 'resources' / name)
    for name in (EXTERNAL_WORKBOOKS if workbooks else []):
        install('upstream/' + name, Path(workflow) / 'upstream' / name)


def runtime_text(site):
    """Generate quoted shell statements from trusted local configuration."""
    q = shlex.quote
    lines = ['#!/usr/bin/env bash', '# Generated from config/cluster.json; no scientific settings are changed.',
             'export CONFONMR_PYTHON='+q(site['python'])]
    if site['modules']:
        lines += ['if ! type module >/dev/null 2>&1; then',
                  "  printf 'module命令不可用，请按迁移说明初始化Environment Modules/Lmod。\\n' >&2", '  return 1', 'fi']
        lines += ['module load '+q(name) for name in site['modules']]
    if site['path_prepend']:
        lines += ['export PATH='+q(':'.join(site['path_prepend']))+':"$PATH"']
    if site['software'].get('xtb') and Path(site['software']['xtb']).is_absolute():
        lines += ['export PATH='+q(str(Path(site['software']['xtb']).parent))+':"$PATH"']
    if site['ld_library_path_prepend']:
        lines += ['export LD_LIBRARY_PATH='+q(':'.join(site['ld_library_path_prepend']))+':"${LD_LIBRARY_PATH:-}"']
    xtb_data=Path(site['resource_bundle'])/'share/xtb'
    if xtb_data.is_dir():lines+=['export XTBPATH='+q(str(xtb_data))+':"${XTBPATH:-}"']
    lines += ['export OMP_STACKSIZE="${OMP_STACKSIZE:-4G}"', '']
    return '\n'.join(lines)


def _check_account_args(args):
    """The compatibility profile permits account and group options only."""
    allowed = {'-A': r'[A-Za-z0-9][\w.-]*', '-W': r'group_list=[A-Za-z0-9][\w.-]*'}
    if (not isinstance(args, list) or not all(isinstance(arg, str) for arg in args)
            or len(args) % 2 or len(set(args[::2])) != len(args[::2])
            or any(k not in allowed or not re.fullmatch(allowed[k], v, re.ASCII)
                   for k, v in zip(args[::2], args[1::2]))):
        raise ValueError('Unregistered PBS account or group options')


# Only the compatibility profile ships. Synthetic queues belong to tests.
_PROFILES = {'pub_cpu': ('pub_cpu', ('nodes=1:ppn={cores}', 'select=1:ncpus={cores}'))}


def scheduler_arguments(site, cfg, *, profile='pub_cpu'):
    s = site['scheduler']
    if profile not in _PROFILES:
        raise ValueError('Unregistered PBS profile')
    queue, resources = _PROFILES[profile]
    if (s.get('type') != 'pbs' or s.get('queue') != queue
            or s.get('node_resource') not in resources
            or not re.fullmatch(r'[0-9]+:[0-5][0-9]:[0-5][0-9]', s['walltime'])
            or type(cfg['cores']) is not int or cfg['cores'] < 1):
        raise ValueError('PBS queue, time or resources differ from the registered profile')
    _check_account_args(s['extra_qsub_args'])
    if profile != 'pub_cpu' and s['extra_qsub_args']:
        raise ValueError('Unregistered PBS overrides')
    resource = s['node_resource'].format(cores=cfg['cores'], memory_gb=cfg['memory_gb'])
    args = ['-q', s['queue'], '-l', resource, '-l', 'walltime='+s['walltime'], *s['extra_qsub_args']]
    if any('\n' in a or '\r' in a for a in args):
        raise ValueError('PBS参数不能含换行')
    return args


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['check', 'scheduler-args'])
    p.add_argument('job', nargs='?')
    a = p.parse_args()
    site = load_site()
    if a.action == 'scheduler-args':
        if not a.job:p.error('需要 job.json')
        cfg = json.loads(Path(a.job).read_text())
        print('\n'.join(scheduler_arguments(site, cfg)))
    else:
        missing = missing_resources(site)
        if missing:raise ValueError('外部资源缺少：'+', '.join(missing))
        if not Path(site['python']).is_file():raise ValueError('python路径不存在')
        print('集群配置格式与资源包完整性通过；软件运行环境仍需在目标计算节点验证。')


if __name__ == '__main__':
    try:main()
    except (ValueError, OSError, KeyError) as exc:sys.exit('停止：'+str(exc))
