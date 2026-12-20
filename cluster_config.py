"""Site-specific environment, separate from the scientific protocol."""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from scheduler_backend import get_backend

ROOT = Path(__file__).resolve().parent
EXTERNAL_RESOURCES = ('isostat',)
SOFTWARE = ('g16', 'formchk', 'orca', 'openmpi', 'crest', 'shermo', 'obabel')
OPTIONAL_SOFTWARE = ('xtb', 'multiwfn', 'vmd', 'gmx')
EXTERNAL_WORKBOOKS = ('DP4plus.xlsx', 'STS.xlsx')
SITE_OPTIONAL_FIELDS = {'module_init', 'module_use', 'module_purge', 'env_setup',
                        'extra_env', 'orca_mpi_env', 'defaults'}
JOB_DEFAULT_FIELDS = {'cores', 'memory_gb', 'orca_maxcore_mb'}


def missing_resources(site,workbooks=True):
    source = Path(site['resource_bundle'])
    names = list(EXTERNAL_RESOURCES) + (['upstream/'+n for n in EXTERNAL_WORKBOOKS] if workbooks else [])
    return [name for name in names if not (source/name).is_file()]


def _single_line(value):
    return isinstance(value, str) and not any(c in value for c in '\r\n\0')


def _absolute_path(value, key):
    if not _single_line(value) or not value or 'CHANGE_ME' in value:
        raise ValueError('请填写绝对路径：'+key)
    try:
        path = Path(value).expanduser()
    except RuntimeError as exc:
        raise ValueError('请填写绝对路径：'+key) from exc
    if not path.is_absolute() or 'CHANGE_ME' in str(path):
        raise ValueError('请填写绝对路径：'+key)
    return str(path)


def _validate_optional_fields(site):
    for key in ('module_init', 'gaussian_profile'):
        value = site.get(key, '')
        if value != '':
            site[key] = _absolute_path(value, key)
    for key in ('modules', 'module_use', 'env_setup', 'path_prepend', 'ld_library_path_prepend'):
        values = site.get(key, [])
        if not isinstance(values, list) or not all(_single_line(v) for v in values):
            raise ValueError('应为不含换行的字符串列表：'+key)
        if key == 'env_setup' and key in site:
            site[key] = [_absolute_path(v, key) for v in values]
    if not isinstance(site.get('module_purge', False), bool):
        raise ValueError('module_purge应为布尔值')
    for key in ('extra_env', 'orca_mpi_env'):
        values = site.get(key, {})
        if not isinstance(values, dict) or not all(
            re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) and _single_line(value)
            for name, value in values.items()
        ):
            raise ValueError('应为有效环境变量名及不含换行的字符串值：'+key)
    defaults = site.get('defaults', {})
    if not isinstance(defaults, dict) or defaults.keys() - (JOB_DEFAULT_FIELDS | {'mem_safety_margin_gb'}):
        raise ValueError('defaults 含不支持的字段或不是对象')
    for key in JOB_DEFAULT_FIELDS & defaults.keys():
        if type(defaults[key]) is not int or defaults[key] <= 0:
            raise ValueError(f'defaults.{key} 必须是正整数')
    margin = defaults.get('mem_safety_margin_gb', 4)
    if (type(margin) not in (int, float) or margin < 0
            or isinstance(margin, float) and not math.isfinite(margin)):
        raise ValueError('defaults.mem_safety_margin_gb 必须是非负有限数')


def load_site(path=None):
    """Read explicit local settings; never silently use the author's cluster."""
    path = Path(path or ROOT/'config/cluster.json')
    if not path.is_file():
        raise ValueError('缺少集群配置：复制 config/cluster.example.json 为 config/cluster.json，按迁移说明填写。')
    site = json.loads(path.read_text(encoding='utf-8-sig'))
    required = {'python', 'projects_root', 'scratch_root', 'resource_bundle',
                'software', 'modules', 'gaussian_profile', 'path_prepend',
                'ld_library_path_prepend', 'scheduler'}
    if not isinstance(site, dict) or not required <= site.keys() <= required | SITE_OPTIONAL_FIELDS:
        raise ValueError('集群配置字段有缺失或多余，请对照 cluster.example.json')
    software = site['software']
    if not isinstance(software, dict) or not set(SOFTWARE) <= software.keys() <= set(SOFTWARE) | set(OPTIONAL_SOFTWARE):
        raise ValueError('software 字段必须包含：'+', '.join(SOFTWARE)+'（可选 '+', '.join(OPTIONAL_SOFTWARE)+'）')
    for key in ['python', 'projects_root', 'scratch_root', 'resource_bundle']:
        site[key] = _absolute_path(site[key], key)
    for key, value in software.items():
        if not _single_line(value) or not value or 'CHANGE_ME' in value:
            raise ValueError('请填写软件路径或可执行命令：'+key)
        software[key] = os.path.expanduser(value)
    if software['openmpi'] != 'auto' and not Path(software['openmpi']).is_absolute():
        raise ValueError('openmpi必须是安装根目录的绝对路径或 auto')
    if not Path(software['orca']).is_absolute() and any(c in software['orca'] for c in '/\\'):
        raise ValueError('orca必须是绝对路径或 PATH 中的命令名')
    _validate_optional_fields(site)
    scheduler = site['scheduler']
    if not isinstance(scheduler, dict) or not _single_line(scheduler.get('type')) or not scheduler['type']:
        raise ValueError('scheduler.type 必须是后端名称')
    get_backend(site).validate_config(scheduler)
    return site


def install_resources(site, workflow,workbooks=True):
    """Copy licensed, locally installed helper resources into the fixed snapshot."""
    source = Path(site['resource_bundle'])
    missing = missing_resources(site,workbooks)
    if missing:
        raise ValueError('外部资源包缺少：'+', '.join(missing)+'；参见 docs/MIGRATION.md')
    target = Path(workflow)/'resources'
    target.mkdir(parents=True, exist_ok=True)
    for name in EXTERNAL_RESOURCES:
        shutil.copy2(source/name, target/name)
    upstream = Path(workflow)/'upstream'
    upstream.mkdir(exist_ok=True)
    for name in (EXTERNAL_WORKBOOKS if workbooks else []):
        shutil.copy2(source/'upstream'/name, upstream/name)


_NOUNSET_OFF = ['case $- in *u*) _confonmr_nounset=1;; *) _confonmr_nounset=0;; esac', 'set +u']
_NOUNSET_RESTORE = ['if [[ $_confonmr_nounset == 1 ]]; then set -u; else set +u; fi',
                    'unset _confonmr_nounset']


def _runtime_error(message, *, nounset=False, indent=''):
    return [indent+line for line in [
        "printf '%s\\n' "+shlex.quote(message)+' >&2',
        *(_NOUNSET_RESTORE if nounset else []), 'return 1',
    ]]


def _runtime_require(command, message, *, nounset=False):
    return [f'if ! {command}; then', *_runtime_error(message, nounset=nounset, indent='  '), 'fi']


def _runtime_modules(site):
    if not (site['modules'] or site.get('module_use') or site.get('module_purge')):
        return []
    lines = list(_NOUNSET_OFF)
    if site.get('module_init'):
        lines += _runtime_require('source '+shlex.quote(site['module_init']),
                                  'module_init 初始化失败。', nounset=True)
    lines += [
        'if ! type module >/dev/null 2>&1; then',
        '  for _confonmr_module_init in ${MODULESHOME:+"$MODULESHOME/init/bash"} \\',
        '      /etc/profile.d/modules.sh /etc/profile.d/lmod.sh \\',
        '      /usr/share/Modules/init/bash /usr/share/lmod/lmod/init/bash; do',
        '    [[ -r $_confonmr_module_init ]] || continue',
        '    # shellcheck disable=SC1090',
        '    if source "$_confonmr_module_init" && type module >/dev/null 2>&1; then break; fi',
        '    set +u',
        '  done',
        '  unset _confonmr_module_init',
        'fi',
    ]
    lines += _runtime_require('type module >/dev/null 2>&1',
                              'module命令不可用，请按迁移说明初始化Environment Modules/Lmod。', nounset=True)
    if site.get('module_purge'):
        lines += ['set +u']
        lines += _runtime_require('module purge', 'module purge 失败。', nounset=True)
    for action, values in [('use', site.get('module_use', [])), ('load', site['modules'])]:
        for value in values:
            lines += ['set +u']
            lines += _runtime_require(f'module {action} '+shlex.quote(value),
                                      f'module {action} 失败：{value}', nounset=True)
    return lines + _NOUNSET_RESTORE


def _runtime_gaussian(site):
    q = shlex.quote
    g16 = Path(site['software']['g16'])
    profile = site['gaussian_profile']
    # Resolve absolute paths while generating the frozen environment. A bare
    # command may only become available after the site environment is loaded.
    if g16.is_absolute():
        directory = g16.resolve().parent
        g16root = q(str(directory.parent))
        exedir = q(str(directory))
        resolve = []
    elif profile:
        python_lookup = ('import shutil, sys; from pathlib import Path; '
                         'p = shutil.which(sys.argv[1]); '
                         'sys.exit(1) if p is None else print(Path(p).resolve().parent.parent)')
        resolve = _runtime_require('_confonmr_g16root=$("$CONFONMR_PYTHON" -c '+q(python_lookup)
                                   +' '+q(str(g16))+')', '无法从 PATH 定位 Gaussian g16。')
        g16root = '"$_confonmr_g16root"'
    else:
        return []
    if profile:
        return [*resolve, 'export g16root='+g16root,
                *(['unset _confonmr_g16root'] if resolve else []), *_NOUNSET_OFF,
                *_runtime_require('source '+q(profile), 'Gaussian环境初始化失败。', nounset=True),
                *_NOUNSET_RESTORE,
                *_runtime_require('[[ -n ${GAUSS_EXEDIR:-} ]]',
                                  'Gaussian profile did not set GAUSS_EXEDIR')]
    return ['if [[ -z ${GAUSS_EXEDIR:-} ]]; then', '  export g16root='+g16root,
            '  export GAUSS_EXEDIR='+exedir, '  export PATH="$GAUSS_EXEDIR${PATH:+:$PATH}"', 'fi']


def runtime_text(site):
    """Generate quoted Bash statements to source in the calling shell."""
    q = shlex.quote
    lines = [
        '#!/usr/bin/env bash', '# Generated from config/cluster.json; no scientific settings are changed.',
        'export CONFONMR_PYTHON='+q(site['python']),
        'export PYTHONUTF8=1', 'export PYTHONIOENCODING=utf-8',
        '_confonmr_locale=${LC_ALL:-${LC_CTYPE:-${LANG:-}}}',
        'case ${_confonmr_locale,,} in',
        '  *utf-8*|*utf8*) ;;',
        '  *)',
        '    if command -v locale >/dev/null 2>&1; then',
        '      for _confonmr_locale in C.UTF-8 en_US.UTF-8; do',
        '        if [[ $(LC_ALL="$_confonmr_locale" locale charmap 2>/dev/null) == UTF-8 ]]; then',
        '          export LC_ALL="$_confonmr_locale"',
        '          break',
        '        fi',
        '      done',
        '    fi ;;',
        'esac',
        'unset _confonmr_locale',
        *_runtime_modules(site),
    ]
    if site.get('env_setup'):
        lines += _NOUNSET_OFF
        for path in site['env_setup']:
            lines += ['set +u']
            lines += _runtime_require('source '+q(path), f'env_setup 加载失败：{path}', nounset=True)
        lines += _NOUNSET_RESTORE
    if site['path_prepend']:
        lines += ['export PATH='+q(':'.join(site['path_prepend']))+'"${PATH:+:$PATH}"']
    if site['software'].get('xtb') and Path(site['software']['xtb']).is_absolute():
        lines += ['export PATH='+q(str(Path(site['software']['xtb']).parent))+'"${PATH:+:$PATH}"']
    if site['ld_library_path_prepend']:
        lines += ['export LD_LIBRARY_PATH='+q(':'.join(site['ld_library_path_prepend']))+'"${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"']
    lines += _runtime_gaussian(site)
    xtb_data = Path(site['resource_bundle'])/'share/xtb'
    if xtb_data.is_dir():
        lines += ['export XTBPATH='+q(str(xtb_data))+'"${XTBPATH:+:}${XTBPATH:-}"']
    lines += ['export OMP_STACKSIZE="${OMP_STACKSIZE:-4G}"']
    for key, value in site.get('extra_env', {}).items():
        lines += _runtime_require('export '+key+'='+q(value), f'无法导出 extra_env 变量：{key}')
    if 'mem_safety_margin_gb' in site.get('defaults', {}):
        lines += ['export CONFONMR_DEFAULT_MEM_MARGIN_GB='+q(str(site['defaults']['mem_safety_margin_gb']))]
    return '\n'.join([*lines, ''])


def scheduler_arguments(site, cfg):
    """Legacy one-argument-per-line PBS interface used by frozen submitters."""
    backend = get_backend(site)
    if backend.name != 'pbs':
        raise ValueError('scheduler-args 仅支持 PBS；请使用 submit-cmd')
    return backend.scheduler_arguments(site, cfg)


def _read_job(job):
    cfg = json.loads(Path(job).read_text(encoding='utf-8-sig'))
    if not isinstance(cfg, dict):
        raise ValueError('job.json 必须是 JSON 对象')
    return cfg


def submit_command(site, job, subset=None, *, foreground=False):
    """Build an argv list only; never invoke a scheduler here."""
    backend = get_backend(site)
    job = Path(job).resolve()
    env = {'JOB_CONFIG': str(job)}
    if subset is not None:
        subset = subset.replace(',', ':')
        if not re.fullmatch(r'[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)*', subset):
            raise ValueError('Candidate subset must contain comma- or colon-separated IDs (letters, digits, _ or -).')
        env.update(CANDIDATE_SUBSET=subset, BATCH_TAG='b_'+sha256(subset.encode('utf-8')).hexdigest()[:8])
    script = 'run_nmr.local.sh' if backend.name == 'local' else 'run_nmr.'+backend.name
    return backend.build_submit_command(site, _read_job(job), str(ROOT/script), env, foreground=foreground)


def _doctor_item(status, summary, detail='', hint=''):
    return {'status': status, 'summary': summary, 'detail': detail, 'hint': hint}


def _doctor_runtime(site):
    """Source the generated environment; do not expose script output or environment contents."""
    bash = shutil.which('bash')
    if not bash:
        return _doctor_item('fail', '无法启动 Bash', hint='在目标 Linux 节点运行 doctor，并确认 Bash 在 PATH 中。')
    try:
        with TemporaryDirectory() as directory:
            runtime = Path(directory)/'cluster_runtime.sh'
            runtime.write_bytes(runtime_text(site).encode('utf-8'))
            # No login profiles, no inherited BASH_ENV and no version probes in
            # this initial doctor: even site hook diagnostics may contain secrets.
            env = {k: v for k, v in os.environ.items() if k not in ('BASH_ENV', 'ENV')}
            result = subprocess.run([bash, '--noprofile', '--norc', '-eu', '-c', 'source "$1"; exit 31',
                                     'confonmr-doctor', runtime.as_posix()], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, timeout=20, check=False)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return _doctor_item('fail', '运行环境初始化失败或超时', hint='检查模块和站点环境脚本能否非交互执行。')
    if result.returncode != 31:
        return _doctor_item('fail', '生成的运行环境无法加载', hint='检查 module_init、env_setup 和 Gaussian profile。')
    return _doctor_item('pass', '已在非登录 Bash 加载生成的运行环境')


def doctor(site, job=None):
    """Phase 1 baseline: safe runtime sourcing and read-only configuration checks."""
    checks = {'runtime': _doctor_runtime(site)}
    python_exists = Path(site['python']).is_file() and os.access(site['python'], os.X_OK)
    checks['python'] = _doctor_item('pass' if python_exists else 'fail',
                                    '配置的 Python 可执行文件存在' if python_exists else '找不到可执行的 Python',
                                    hint='' if python_exists else '核对 cluster.json 的 python 字段。')
    missing = missing_resources(site)
    checks['resources'] = _doctor_item('fail' if missing else 'pass',
                                       '外部资源缺失' if missing else '外部资源文件齐全', ', '.join(missing),
                                       '按迁移说明补齐资源包。' if missing else '')
    get_backend(site).validate_config(site['scheduler'])
    checks['scheduler'] = _doctor_item('pass', '调度器配置格式有效',
                                        hint='基础体检不查询实际队列或提交作业。')
    if job is not None:
        try:
            submit_command(site, job)
        except (ValueError, OSError, KeyError, UnicodeError):
            checks['job'] = _doctor_item('fail', '无法生成该配置的提交参数',
                                         hint='检查 job.json 与调度器资源格式。')
        else:
            checks['job'] = _doctor_item('pass', '可生成该配置的提交参数')
    return {'scheduler': site['scheduler']['type'], 'checks': checks}


def _write_doctor_report(report, args):
    text = json.dumps(report, ensure_ascii=True, indent=2)
    if args.output:
        # Reports should never overwrite a site or job file supplied by mistake.
        with Path(args.output).open('x', encoding='utf-8') as handle:
            handle.write(text+'\n')
    if args.json:
        print(text)
    else:
        for key, item in report['checks'].items():
            print(f"{key}: {item['status']} — {item['summary']}")
            for field in ('detail', 'hint'):
                if item[field]:
                    print('  '+item[field])
    return int(any(item['status'] == 'fail' for item in report['checks'].values()))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest='action', required=True)
    commands.add_parser('check', help='校验站点和外部资源格式')
    commands.add_parser('scheduler-type', help='输出站点调度器名称')
    commands.add_parser('scheduler-args', help='逐行输出旧版 PBS 提交参数').add_argument('job')
    submit = commands.add_parser('submit-cmd', help='以 JSON argv 打印提交命令（不执行）')
    submit.add_argument('job')
    submit.add_argument('subset', nargs='?')
    submit.add_argument('--foreground', action='store_true')
    commands.add_parser('parse-job-id', help='从 stdin 读取调度器作业号')
    diagnose = commands.add_parser('doctor', help='加载并检查站点运行环境（不提交）')
    diagnose.add_argument('--json', action='store_true')
    diagnose.add_argument('--output', help='将 JSON 保存至新文件')
    diagnose.add_argument('--job', help='校验指定 job.json 能否生成提交命令')
    a = p.parse_args(argv)
    if a.action == 'doctor':
        try:
            site = load_site()
        except (ValueError, OSError, KeyError, UnicodeError):
            item = _doctor_item('fail', '无法读取或校验站点配置', hint='检查 config/cluster.json，或运行 check 查看具体问题。')
            report = {'scheduler': None, 'checks': {'configuration': item}}
        else:
            report = doctor(site, a.job)
        return _write_doctor_report(report, a)
    site = load_site()
    if a.action == 'scheduler-args':
        print('\n'.join(scheduler_arguments(site, _read_job(a.job))))
    elif a.action == 'scheduler-type':
        print(get_backend(site).name)
    elif a.action == 'submit-cmd':
        print(json.dumps(submit_command(site, a.job, a.subset, foreground=a.foreground)))
    elif a.action == 'parse-job-id':
        print(get_backend(site).parse_job_id(sys.stdin.read()))
    else:
        missing = missing_resources(site)
        if missing:raise ValueError('外部资源缺少：'+', '.join(missing))
        if not Path(site['python']).is_file():raise ValueError('python路径不存在')
        print('集群配置格式与资源包完整性通过；软件运行环境仍需在目标计算节点验证。')


if __name__ == '__main__':
    try:sys.exit(main())
    except (ValueError, OSError, KeyError) as exc:sys.exit('停止：'+str(exc))
