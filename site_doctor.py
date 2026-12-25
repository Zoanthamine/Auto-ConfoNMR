"""Read-only site probes. Only normalized facts cross the report interface."""
import importlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from runtime_resources import available_cpu_count, available_memory_bytes, GIB
from scheduler_backend import _pbs_qstat, get_backend


def item(status, summary, detail='', hint=''):
    return {'status': status, 'summary': summary, 'detail': detail, 'hint': hint}


def _run(argv, env=None):
    try:
        proc = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, errors='replace', timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None, ''
    return proc.returncode, proc.stdout+'\n'+proc.stderr


def _version(text):
    # Never publish tool output or arbitrary module version strings.
    found = re.search(r'(?<![\w./])v?(\d{1,4}(?:\.\d{1,4}){1,3})(?![\w./])', str(text))
    return found[1] if found else '版本未识别'


def _lookup(command, env=None):
    env = os.environ if env is None else env
    path = shutil.which(command, path=env.get('PATH', '')) if command else None
    return str(Path(path).resolve()) if path else None


def _version_probe(command, flag, env=None):
    executable = _lookup(command, env)
    if not executable:
        return 'fail', '未找到可执行文件'
    code, text = _run([executable, flag], env)
    return ('pass', _version(text)) if code == 0 else ('warn', '版本命令未成功')


def _combine(entries):
    return next((status for status in ('fail', 'warn') if any(row[0] == status for row in entries)), 'pass')


def _python():
    required = ('numpy', 'openpyxl', 'rdkit')
    optional = {'openconf': '可回退到纯 CREST', 'matplotlib': '仅 ECD 需要'}
    versions = [f'Python={_version(platform.python_version())}']
    problems = []
    for name in (*required, *optional):
        try:
            module = importlib.import_module(name)
            versions.append(f'{name}={_version(getattr(module, "__version__", ""))}')
        except ModuleNotFoundError as exc:
            problem = '未安装' if exc.name == name else '导入失败（依赖模块缺失）'
        except Exception:
            problem = '导入失败'
        else:
            continue
        if name in optional:
            problems.append(('warn', f'{name}（可选，{optional[name]}）：{problem}'))
        else:
            problems.append(('fail', f'{name}（必需）：{problem}'))
    return item(_combine(problems), '目标 Python 依赖导入检查',
                '；'.join([*versions, *(detail for _, detail in problems)]),
                '请在目标 Python 环境核对所需依赖。' if problems else '')


def _gaussian(software):
    env = os.environ
    exedir = env.get('GAUSS_EXEDIR')
    found = {'g16': bool(_lookup(software['g16'])), 'formchk': bool(_lookup(software['formchk'])),
             'g16root': bool(env.get('g16root')), 'GAUSS_EXEDIR': bool(exedir),
             'l1.exe': bool(exedir and (Path(exedir)/'l1.exe').is_file())}
    missing = [name for name, present in found.items() if not present]
    return item('fail' if missing else 'pass', 'Gaussian 可执行与环境检查',
                '缺失：'+', '.join(missing) if missing else 'g16、formchk、环境及 l1.exe 已找到',
                '核对 Gaussian 安装、profile 或绝对路径。' if missing else '')


def _binary_check(path, env=None):
    """Check trusted configured ELF files for arch and dynamic linker issues."""
    if not path:
        return 'fail', '未找到可执行文件'
    try:
        with Path(path).open('rb') as source:
            header = source.read(20)
    except OSError:
        return 'fail', '可执行文件不可读'
    if len(header) < 20 or header[:4] != b'\x7fELF' or header[5] not in (1, 2):
        return 'warn', '非 ELF 文件，未做 ldd 检查'
    machine = int.from_bytes(header[18:20], 'little' if header[5] == 1 else 'big')
    expected = {'x86_64': 62, 'amd64': 62, 'aarch64': 183, 'arm64': 183,
                'armv7l': 40, 'ppc64le': 21, 'riscv64': 243}.get(platform.machine().lower())
    if expected is not None and machine != expected:
        return 'fail', 'ELF 架构与当前机器不匹配'
    ldd = _lookup('ldd', env)
    if not ldd:
        return 'warn', '未找到 ldd，未检查动态库'
    # Parse a stable diagnostic language without changing the target's library paths.
    code, text = _run([ldd, path], {**(os.environ if env is None else env), 'LC_ALL': 'C'})
    missing = sorted(set(re.findall(
        r'^[ \t]*([A-Za-z0-9_.+-]+\.so(?:\.[0-9]+)*)[ \t]+=>[ \t]+not found[ \t]*$', text, re.M)))
    glibc = sorted(set(re.findall(r'\bversion [\'`"](GLIBC_\d+(?:\.\d+)+)[\'`"] not found\b', text)))
    if glibc:
        return 'fail', '缺 GLIBC 版本：'+', '.join(glibc)[:160]
    if missing:
        return 'fail', '缺库：'+', '.join(missing)[:240]
    if code == 0 and text.strip() == 'statically linked':
        return 'pass', '静态 ELF，无动态库依赖'
    if 'not a dynamic executable' in text:
        return 'warn', 'ldd 无法判断是静态 ELF 还是动态加载器不可用'
    if code != 0 or not text.strip():
        return 'warn', 'ldd 未能验证'
    return 'pass', '架构和动态库检查通过'


def _orca(site):
    from runtime_environment import orca_runtime
    try:
        runtime = orca_runtime(site['software'], overrides=site.get('orca_mpi_env'))
    except (ValueError, OSError, KeyError):
        return item('fail', 'ORCA/OpenMPI 环境无法解析', hint='检查 orca、openmpi 和 PATH。')
    binary = _binary_check(runtime.executable, runtime.env)
    mpi_status, mpi_version = _version_probe(runtime.mpirun, '--version', runtime.env)
    statuses = [binary, (mpi_status, mpi_version)]
    dirs = sorted({Path(directory).name for directory in runtime.library_dirs} & {'lib', 'lib64'})
    return item(_combine(statuses), 'ORCA + OpenMPI 运行环境',
                f'ORCA：{binary[1]}；MPI：{mpi_version}；库目录：{", ".join(dirs) or "未探测到"}；'
                f'orca_mpi_env 已设置 {len(site.get("orca_mpi_env", {}))} 项',
                '请另核对 ORCA 发行包所需的 MPI 版本；本检查不运行量化作业。')


def _sampling(software):
    entries = []
    for name, command, flag in (
            ('CREST', software['crest'], '--version'), ('xTB', software.get('xtb', 'xtb'), '--version'),
            ('OpenBabel', software['obabel'], '-V')):
        path = _lookup(command)
        binary = _binary_check(path)
        entries.append((name+' 二进制', binary))
        if binary[0] != 'fail':
            entries.append((name+' 版本', _version_probe(path, flag)))
    entries.append(('XTBPATH', ('pass', '已设置') if os.environ.get('XTBPATH') else ('warn', '未设置')))
    return item(_combine([row for _, row in entries]), 'CREST、xTB、OpenBabel 运行环境',
                '；'.join(f'{name}：{detail}' for name, (_, detail) in entries),
                '检查软件是否在实际计算环境可执行，以及 xTB 参数目录。')


def _resources(site):
    bundle = Path(site['resource_bundle'])
    entries = [('isostat', _binary_check(_lookup(str(bundle/'isostat')))),
               ('Shermo', _binary_check(_lookup(site['software']['shermo'])))]
    for name in ('DP4plus.xlsx', 'STS.xlsx'):
        exists = (bundle/'upstream'/name).is_file()
        entries.append((name, ('pass', '存在') if exists else ('fail', '缺失')))
    return item(_combine([row for _, row in entries]), '辅助二进制与外部工作簿',
                '；'.join(f'{name}：{detail}' for name, (_, detail) in entries),
                '若是 ELF 架构、glibc 或 libgfortran 不兼容，请换匹配的本地构建。')


def _scheduler(site):
    backend = get_backend(site)
    commands = {'pbs': ('qsub', 'qstat'), 'slurm': ('sbatch', 'squeue', 'sacct', 'scancel'),
                'local': ('env', 'bash', 'flock')}.get(backend.name, ())
    # Check availability only. Unsupported flags on submit/cancel tools must not
    # be interpreted as arguments to a real scheduler operation.
    entries = []
    for name in commands:
        path = _pbs_qstat() if backend.name == 'pbs' and name == 'qstat' else _lookup(name)
        entries.append((name, ('pass', '已找到') if path else ('fail', '未找到可执行文件')))
    if backend.name in ('pbs', 'slurm') and all(row[0] != 'fail' for _, row in entries):
        okay = backend.verify_queue()
        entries.append(('队列', ('pass', '可查询') if okay else ('fail', '查询未确认')))
    elif not entries:
        entries.append(('站点扩展', ('warn', '未自动运行站点自定义模板')))
    code, charmap = _run(['locale', 'charmap'])
    utf8 = code == 0 and charmap.strip().upper() in ('UTF-8', 'UTF8')
    entries.append(('Locale', ('pass', 'UTF-8') if utf8 else ('warn', 'Shell UTF-8 未核实')))
    try:
        import resource
        stack = resource.getrlimit(resource.RLIMIT_STACK)[0]
        stack_text = 'unlimited' if stack == resource.RLIM_INFINITY else f'{stack//1024} KiB'
    except (ImportError, OSError, ValueError):
        stack_text = '未核实'
    mem = available_memory_bytes()
    resources = f'CPU ≤ {available_cpu_count()}；可用内存 '+(f'{mem/GIB:.1f} GiB' if mem is not None else '未核实')
    return item(_combine([row for _, row in entries]), '调度器与系统工具',
                '；'.join(f'{name}：{detail}' for name, (_, detail) in entries)
                + f'；stack={stack_text}；{resources}', '队列检查只读，不提交或取消作业。')


def _checks(site):
    probes = {'python': (_python, ()), 'gaussian': (_gaussian, (site['software'],)),
              'orca_mpi': (_orca, (site,)), 'sampling': (_sampling, (site['software'],)),
              'resources': (_resources, (site,)), 'scheduler': (_scheduler, (site,))}
    checks = {}
    for name, (probe, args) in probes.items():
        try:
            checks[name] = probe(*args)
        except (ImportError, OSError, ValueError, KeyError, subprocess.SubprocessError):
            checks[name] = item('fail', '诊断未执行完成', hint='核对目标软件是否可用，或在目标节点复查。')
    return checks


def run_doctor(site, generated_runtime):
    """Use the target interpreter after sourcing in a separate non-login shell."""
    bash = shutil.which('bash')
    if not bash:
        return {'runtime': item('fail', '无法启动 Bash', hint='请在目标 Linux 节点运行体检。')}
    env = {k: v for k, v in os.environ.items() if k not in ('BASH_ENV', 'ENV')}
    code = None
    try:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            runtime, spec, output = (root/name for name in ('runtime.sh', 'input.json', 'report.json'))
            runtime.write_bytes(generated_runtime.encode('utf-8'))
            spec.write_text(json.dumps(site), encoding='utf-8')
            code = subprocess.run(
                [bash, '--noprofile', '--norc', '-u', '-c',
                 'source "$1" || exit 80; [[ -n ${CONFONMR_PYTHON:-} ]] || exit 127; '
                 'exec "$CONFONMR_PYTHON" "$2" "$3" "$4"',
                 'confonmr-doctor', runtime.as_posix(), Path(__file__).resolve().as_posix(),
                 spec.as_posix(), output.as_posix()], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=False).returncode
            checks = json.loads(output.read_text(encoding='utf-8')) if not code else None
    except (OSError, ValueError, subprocess.SubprocessError):
        checks = None
    if checks is None:
        if code == 80:
            runtime_failure = item('fail', '生成的环境脚本（runtime.sh）加载失败',
                                   hint='核对 module_init、env_setup、Gaussian profile 与权限。')
        elif code in (126, 127):
            runtime_failure = item('fail', '无法启动目标 Python', hint='核对 CONFONMR_PYTHON 与执行权限。')
        else:
            runtime_failure = item('fail', '目标 Python 或诊断子进程未能完成',
                                   hint='核对解释器与诊断进程权限，或在目标节点复查。')
        return {'runtime': runtime_failure,
                **{key: item('warn', '运行环境未就绪，本项未验证') for key in
                   ('python', 'gaussian', 'orca_mpi', 'sampling', 'resources', 'scheduler')}}
    return {'runtime': item('pass', '已在非登录 Bash 加载生成环境并启动目标 Python'), **checks}


if __name__ == '__main__':
    site = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    Path(sys.argv[2]).write_text(json.dumps(_checks(site), ensure_ascii=False), encoding='utf-8')
