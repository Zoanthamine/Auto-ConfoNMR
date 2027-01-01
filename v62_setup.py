"""Optional V6.2 site setup. Never imported by a compute worker or a desktop page."""
import argparse
from contextlib import closing
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cluster_config import load_site, missing_resources
from v62_protocol import CPU_DEFAULT, MODEL_SHA256, parse_cores

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT/'config/cluster.v62.json'
FILENAME = 'MACE-omol-0-extra-large-1024.model'
SIZE = 422242640
RELEASE = 'https://github.com/ACEsuit/mace-foundations/releases/tag/mace_omol_0'
LICENSE = 'https://github.com/gabor1/asl'
URL = 'https://github.com/ACEsuit/mace-foundations/releases/download/mace_omol_0/'+FILENAME
BLOCK = 1024*1024


class ModelError(ValueError):
    """Pass a small failure code to the desktop without exposing paths or response text."""
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def check_model(path):
    path = Path(path).expanduser()
    if not path.is_file() or path.stat().st_size != SIZE:
        raise ValueError('需要完整的 '+FILENAME+'，文件大小不符或路径不可用')
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(BLOCK), b''):
            digest.update(chunk)
    if digest.hexdigest() != MODEL_SHA256:
        raise ModelError('digest', 'OMol SHA-256 校验失败，未启用该文件')
    return path.resolve(strict=True)


class _ReleaseRedirect(HTTPRedirectHandler):
    max_redirections = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != 'https' or target.netloc != 'release-assets.githubusercontent.com':
            raise ValueError('模型下载重定向不在允许的 GitHub 资产域名内')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download():
    request = Request(URL, headers={'User-Agent': 'AutoConfoNMR-V62-model-setup',
                                    'Accept-Encoding': 'identity'})
    try:
        stream = build_opener(_ReleaseRedirect()).open(request, timeout=60)
        if (stream.status != 200 or stream.headers.get('Content-Length') != str(SIZE)
                or stream.headers.get('Content-Encoding', 'identity') != 'identity'):
            stream.close()
            raise ModelError('transfer', '模型服务器返回的长度或格式不符')
        return stream
    except (OSError, HTTPException) as exc:
        raise ModelError('transfer', '官方模型下载失败。可在联网机获取后离线导入') from exc


def acquire(folder, *, source=None, download=False, accepted=False, progress=None, stopping=None):
    """Publish only exact bytes. A damaged cache or conflicting writer never gets overwritten."""
    if (source is not None) == download:
        raise ValueError('请选择离线导入或官方获取中的一种')
    folder = Path(folder).expanduser().absolute()
    dest = folder/FILENAME
    if folder.is_symlink() or dest.is_symlink():
        raise ValueError('模型缓存不能使用链接')
    if dest.exists():
        return check_model(dest)
    if download and not accepted:
        raise ValueError('请阅读模型许可后确认。'+LICENSE)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < SIZE + 32*BLOCK:
        raise ModelError('space', '模型目录空间不足')

    def check_active():
        if stopping and stopping():
            raise ModelError('transfer', '已停止准备模型')

    def read(reader, size):
        check_active()
        try:
            part = reader.read(size)
        except (OSError, HTTPException) as exc:
            raise ModelError('transfer', '模型传输中断，请重新确认后重试') from exc
        check_active()
        return part

    def link(src, target):
        try:
            os.link(src, target)
        except FileExistsError:
            raise
        except OSError as exc:
            raise ModelError('link', '模型缓存需要允许创建硬链接的目录') from exc

    # Check the filesystem before opening the network or copying a large file.
    check_active()
    with tempfile.TemporaryDirectory(prefix='.omol-', dir=folder) as temp:
        probe = Path(temp)/'probe'
        probe.touch(exist_ok=False)
        link(probe, Path(temp)/'probe-link')
        probe.unlink()
        check_active()
        with closing(_download() if download else Path(source).expanduser().open('rb')) as reader:
            stage = Path(temp)/'pending'
            with stage.open('xb') as out:
                remaining = SIZE
                while remaining:
                    part = read(reader, min(BLOCK, remaining))
                    if not part:
                        raise ModelError('transfer', '模型传输不完整')
                    out.write(part)
                    remaining -= len(part)
                    if progress:
                        progress(SIZE-remaining)
                if read(reader, 1):
                    raise ModelError('transfer', '模型长度超限')
                out.flush()
                os.fsync(out.fileno())
        check_active()
        check_model(stage)
        check_active()
        # A hard link in the same directory tree is atomic and refuses replacement.
        link(stage, dest)
    return check_model(dest)


def _new_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.v62-', dir=path.parent) as folder:
        stage = Path(folder)/'pending'
        with stage.open('xb') as f:
            f.write((json.dumps(data, indent=2, ensure_ascii=False)+'\n').encode('utf8'))
            f.flush()
            os.fsync(f.fileno())
        stage.chmod(0o600)
        os.link(stage, path)


def _probe(site):
    """Inspect site tools and imports. No job, geometry, model load or queue mutation."""
    if not sys.platform.startswith('linux'):
        raise ValueError('PBS 配置请在 Linux 登录节点运行。其他系统可使用 model 准备离线权重')
    for tool in ('qstat', 'qsub', 'bash'):
        if not shutil.which(tool):
            raise ValueError('当前终端未找到 '+tool+'，请加载 PBS 环境')
    for key in ('scratch_root', 'projects_root'):
        d = Path(site[key])
        if not d.is_dir() or not os.access(d, os.W_OK | os.X_OK):
            raise ValueError(key+' 目录不可用')
    import resource
    if resource.getrlimit(resource.RLIMIT_STACK)[1] != resource.RLIM_INFINITY:
        raise ValueError('请先核对站点的无限栈权限')
    if missing_resources(site):
        raise ValueError('请先提供现有站点的资源包，缺少 isostat')
    sw = site['software']
    for key in ('xtb', 'crest', 'obabel', 'shermo', 'orca', 'openmpi', 'python'):
        path = site['python'] if key == 'python' else sw.get(key)
        if key == 'openmpi':
            path = str(Path(path)/'bin/mpirun')
        if not path or not shutil.which(path):
            raise ValueError('未找到可执行项 '+key)
    import re
    for tool, version in [('xtb', '6.6.1'), ('crest', '3.1.0')]:
        output = subprocess.run([sw[tool], '--version'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=45, stdin=subprocess.DEVNULL, check=True).stdout.decode(errors='replace')
        if not re.search(r'(?i)\bversion\s+'+re.escape(version)+r'(?![.\d])', output):
            raise ValueError('需使用 '+tool+' '+version)
    print('已核对 PBS 命令、目录、CREST 3.1.0、xTB 6.6.1 和程序路径。正在检查科学环境…', flush=True)
    code = """
import sys
if sys.version_info < (3,10):
    raise SystemExit('Python 3.10+ required')
import numpy, scipy, rdkit, openpyxl, matplotlib, torch
from mace import modules
from importlib.metadata import version
from rdkit.Chem import rdDetermineBonds, rdMolTransforms
print('科学环境可导入，Python',sys.version.split()[0], 'PyTorch',torch.__version__, 'MACE', version('mace-torch'))
"""
    subprocess.run([site['python'], '-B', '-c', code], check=True, timeout=600,
                   env=dict(os.environ, CUDA_VISIBLE_DEVICES='', OPENBLAS_NUM_THREADS='1',
                            MKL_NUM_THREADS='1', OMP_NUM_THREADS='1', PYTHONUTF8='1'))
    print('ORCA 7.0.0、Shermo 2.4.1 的节点版本和运行结果将在实算回执中核实。')


def _cached_model():
    return Path.home()/'.local/share/Auto-ConfoNMR/models'/FILENAME


def _choose_model(args, existing):
    dest = Path(args.cache or _cached_model().parent)
    if args.download or args.import_model:
        return acquire(dest, source=args.import_model, download=args.download, accepted=args.accept_asl)
    if args.model:
        return check_model(args.model)
    if existing:
        return check_model(existing)
    if (dest/FILENAME).exists():
        return check_model(dest/FILENAME)
    if not sys.stdin.isatty():
        raise ValueError('请提供 --model 路径，或使用 model 子命令准备模型')
    print('本机没有已登记的 OMol 文件。直接输入已有模型路径可免复制。')
    print('可输入 IMPORT 导入离线文件，或输入 DOWNLOAD 从官方获取约 403 MiB。')
    print('来源', RELEASE, '\n许可', LICENSE)
    choice = input('模型路径或操作 > ').strip()
    if choice == 'DOWNLOAD':
        return acquire(dest, download=True, accepted=input('已阅读并同意许可时输入 ASL > ').strip() == 'ASL')
    if choice == 'IMPORT':
        return acquire(dest, source=input('离线模型路径 > ').strip())
    return check_model(choice)


def _ask(label, default=''):
    value = input(label+(' ['+str(default)+']' if default else '')+' > ').strip() or str(default)
    if not value or any(c in value for c in '\r\n\x00'):
        raise ValueError('请填写 '+label)
    return value


def _path(label, default=''):
    return str(Path(_ask(label, default)).expanduser().absolute())


def _manual_site():
    """Collect only execution settings. Authentication belongs to the site's login session."""
    if not sys.stdin.isatty():
        raise ValueError('请用 --site 指定已有、可信的本地 PBS 站点配置')
    print('新站点请准备 Linux 版程序及授权。ORCA 需 7.0.0，Shermo 需 2.4.1。')
    site = dict(python=_path('科学环境 Python', sys.executable),
                projects_root=_path('工程父目录', Path.home()),
                scratch_root=_path('节点可访问的临时目录', Path.home()),
                resource_bundle=_path('含 isostat 的站点资源目录'),
                modules=[], path_prepend=[], ld_library_path_prepend=[])
    software = {}
    for key, label, exe in [('crest','CREST 3.1.0','crest'), ('xtb','xTB 6.6.1','xtb'),
                            ('orca','ORCA 7 驱动或包装器','orca'), ('shermo','Shermo 2.4.1','Shermo'),
                            ('obabel','Open Babel','obabel')]:
        software[key] = _path(label, shutil.which(exe) or '')
    mpi = shutil.which('mpirun')
    software['openmpi'] = _path('Open MPI 根目录', Path(mpi).parent.parent if mpi else '')
    print('当前流程限定 pub_cpu，个人命令行单节点默认 8 核，支持自定义核数。Torque 路由站点需登记实际执行队列。')
    queues = input('执行队列，逗号分隔，无路由则留空 > ').strip()
    scheduler = dict(type='pbs', queue='pub_cpu', walltime='24:00:00',
                     node_resource='nodes=1:ppn={cores}', extra_qsub_args=[])
    if queues:
        scheduler['torque_execution_queues'] = [q.strip() for q in queues.split(',')]
    return dict(site, software=software, scheduler=scheduler)


def _load_template(args):
    if args.site:
        return load_site(Path(args.site).expanduser().resolve(strict=True))
    base = ROOT/'config/cluster.json'
    if base.is_file():
        return load_site(base)
    if sys.stdin.isatty():
        name = input('已有站点 cluster.json 路径，直接回车逐项填写 > ').strip()
        if name:
            return load_site(Path(name).expanduser())
    return _manual_site()


def _python_launch(site, args):
    """Keep the NMR base untouched. The optional ML overlay is local to this installation."""
    base = site['python']
    ml = getattr(args, 'ml_python', None)
    wheelhouse = getattr(args, 'wheelhouse', None)
    if not ml and not wheelhouse and sys.stdin.isatty():
        mode = _ask('Python 环境   1 已含 MACE   2 复用独立 MACE 环境   3 安装可信离线依赖', '1')
        if mode == '2':
            ml = Path(_path('MACE 环境 Python'))
        elif mode == '3':
            wheelhouse = Path(_path('站内已核验的离线 wheel 目录，需含 requirements-v62.lock'))
        elif mode != '1':
            raise ValueError('未知 Python 环境选择')
    if not ml and not wheelhouse:
        return
    config = PROFILE.parent
    config.mkdir(parents=True, exist_ok=True)
    if wheelhouse:
        wheels = Path(wheelhouse).expanduser().resolve(strict=True)
        lock = wheels/'requirements-v62.lock'
        if not lock.is_file():
            raise ValueError('离线安装需要含依赖哈希的 requirements-v62.lock')
        # A requirements file may otherwise contain package indexes or external links.
        import re
        entries = [s.strip() for s in lock.read_text(encoding='utf8').splitlines()
                   if s.strip() and not s.lstrip().startswith('#')]
        if not entries or not all(re.fullmatch(
                r'[a-zA-Z0-9][a-zA-Z0-9_.-]*==[a-zA-Z0-9_.+!-]+( --hash=sha256:[0-9a-f]{64})+', s)
                for s in entries):
            raise ValueError('离线锁文件每行仅允许 包名==版本 --hash=sha256:摘要')
        envdir = Path(tempfile.mkdtemp(dir=config, prefix='v62-venv-'))
        subprocess.run([base, '-I', '-m', 'venv', str(envdir)], check=True)
        ml = envdir/'bin/python'
        pinned = envdir/'requirements-v62.lock'
        pinned.write_text('\n'.join(entries)+'\n', encoding='ascii')
        subprocess.run([str(ml), '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check',
                        'install', '--no-index', '--only-binary=:all:', '--find-links', str(wheels),
                        '--require-hashes', '-r', str(pinned)], check=True)
    ml = str(Path(ml).expanduser().absolute())
    script = 'import sys,sysconfig,json;print(json.dumps([sys.implementation.cache_tag,sysconfig.get_path("purelib")]))'
    def info(exe):
        return json.loads(subprocess.check_output([exe, '-B', '-c', script], timeout=30))
    abi, library = info(ml)
    if abi != info(base)[0] or not Path(library).is_absolute() or not Path(library).is_dir():
        raise ValueError('MACE 与 NMR 的 Python 版本或依赖目录不匹配')
    with tempfile.NamedTemporaryFile(dir=config, prefix='v62-python-', delete=False, mode='w',
                                     encoding='utf8', newline='\n') as out:
        out.write('#!/usr/bin/env bash\nset -eu\nexport PYTHONPATH='+shlex.quote(library)+'\n')
        out.write("export CUDA_VISIBLE_DEVICES='' PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1\n")
        out.write('export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1\nexec '+shlex.quote(base)+' "$@"\n')
    Path(out.name).chmod(0o700)
    site['python'] = str(Path(out.name).resolve())


def setup(args):
    if os.path.lexists(PROFILE):
        raise ValueError('V6.2 配置已存在。请用 check 检查，升级可在新解压目录中进行')
    if not sys.platform.startswith('linux'):
        raise ValueError('请在 Linux PBS 登录环境配置。可以在此设备使用 model 准备离线模型')
    site = _load_template(args)
    sw = site['software']
    if args.python:
        site['python'] = str(Path(args.python).expanduser().absolute())
    for name in ('crest', 'xtb'):
        explicit = getattr(args, name)
        selected = str(explicit) if explicit else sw.get(name) or shutil.which(name)
        if not explicit and sys.stdin.isatty():
            selected = _ask(name+' 可执行程序', selected or '')
        if not selected:
            raise ValueError('请指定 --'+name)
        sw[name] = str(Path(shutil.which(selected) or selected).expanduser().absolute())
    sw['mace_model'] = str(_choose_model(args, sw.get('mace_model')))
    _python_launch(site, args)
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        staged = Path(folder)/'cluster.json'
        _new_json(staged, site)
        checked = load_site(staged)
        _probe(checked)
    _new_json(PROFILE, checked)
    print('已启用 V6.2 专用站点配置。原配置与旧项目保持不变，尚未提交任何任务。')


def new_project(site, args):
    check_model(site['software']['mace_model'])
    if not sys.stdin.isatty() and not (args.structure and args.project):
        raise ValueError('非交互模式需要 --structure 和 --project')
    source = Path(args.structure or _path('三维显式氢 SDF 或工作台 V6.2 JSON')).expanduser().absolute()
    if source.is_file() and source.suffix.lower() == '.json':
        from v62_request import decode, profile as requested_profile, LIMIT
        if any(x is not None for x in (args.solvent, args.profile, args.n_dft, args.n_sph)):
            raise ValueError('工作台方案已有模式、溶剂和预算，请移除重复选项')
        with source.open('rb') as stream:
            cid, data, plan = decode(stream.read(2*LIMIT+1))
        if 'cores' in plan and args.cores is not None and args.cores != plan['cores']:
            raise ValueError('核数与已导出方案不一致，请复核工作台设置')
        args.cores = plan.get('cores', args.cores)
        print('V6.2', cid, plan['mode'], plan['solvent'], args.cores or CPU_DEFAULT, 'CPU · DFT ≤', plan['n_dft'])
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            sdf = Path(temp)/(cid+'.sdf')
            sdf.write_bytes(data)
            return _prepare(site, argparse.Namespace(**dict(vars(args), solvent=plan['solvent'],
                            profile=requested_profile(plan['mode']), n_dft=plan['n_dft'])), sdf)
    return _prepare(site, args, source)


def _prepare(site, args, source):
    if not sys.stdin.isatty() and not all((args.structure, args.project, args.solvent, args.profile, args.n_dft)):
        raise ValueError('非交互模式需要 --structure --project --solvent --profile --n-dft')
    if not source.is_file() or source.suffix.lower() != '.sdf':
        raise ValueError('请提供 SDF 或 V6.2 工作台 JSON 文件')
    solvent = args.solvent or _ask('溶剂英文名', 'chloroform')
    from solvent_options import canonical_solvent, crest_alpb_solvent
    solvent = canonical_solvent(solvent)
    crest_alpb_solvent({'solvent': solvent})
    # Run the graph check inside the configured environment, independent of the launcher Python.
    probe = """import sys
from pathlib import Path
from v62_proxy import reference
from solvent_options import POLAR_HBOND_SOLVENTS
m, xyz = reference(Path(sys.argv[1]))
n = sum(a.GetAtomicNum() in (7,8) and any(h.GetAtomicNum()==1 for h in a.GetNeighbors()) for a in m.GetAtoms())
print('POLYOL' if n >= 2 and sys.argv[2] in POLAR_HBOND_SOLVENTS else 'PLAIN')
"""
    result = subprocess.run([site['python'], '-B', '-c', probe, str(source), solvent],
                            cwd=ROOT, check=True, stdout=subprocess.PIPE, timeout=180)
    suggest = result.stdout.strip().endswith(b'POLYOL')
    if suggest:
        print('检测到极性溶剂和至少两个 O/N 供体，建议使用多氢键模式。')
    profile = args.profile or _ask('模式 off 或 polyol', 'polyol' if suggest else 'off')
    if profile not in ('off', 'polyol'):
        raise ValueError('请选择 off 或 polyol')
    n = args.n_dft
    if n is None:
        n = int(_ask('DFT 起点上限', '20' if profile == 'polyol' else '15'))
    if n < 1:
        raise ValueError('DFT 起点数须大于零')
    project = args.project or _path('新项目目录', Path(site['projects_root'])/(source.stem+'_v62'))
    cmd = [site['python'], '-B', str(ROOT/'project_console.py'), 'prepare',
           str(Path(project).expanduser().absolute()), '--inputs', str(source), '--solvent', solvent,
           '--cores', str(args.cores or CPU_DEFAULT), '--protocol', 'v6.2', '--hbond-profile', profile, '--n-dft', str(n)]
    if args.n_sph is not None:
        cmd += ['--n-sph', str(args.n_sph)]
    subprocess.run(cmd, check=True)
    print('已建项。请先查看工程中的计算方案并检查资源，确认后再运行 01_submit.sh。')


def main(argv=None):
    parser = argparse.ArgumentParser(description='V6.2 个人站点向导，不提交任务', allow_abbrev=False)
    actions = parser.add_subparsers(dest='action')
    for name in ('model', 'setup'):
        p = actions.add_parser(name, allow_abbrev=False)
        sources = p.add_mutually_exclusive_group()
        sources.add_argument('--model', type=Path, help='直接核验已有文件，不复制')
        sources.add_argument('--import-model', type=Path, help='导入到个人缓存')
        sources.add_argument('--download', action='store_true', help='按需从官方发布页下载')
        p.add_argument('--accept-asl', action='store_true', help='已阅读并接受 '+LICENSE)
        p.add_argument('--cache', type=Path)
        if name == 'setup':
            env = p.add_mutually_exclusive_group()
            env.add_argument('--ml-python', type=Path, help='复用同一 Python 版本的 MACE 环境')
            env.add_argument('--wheelhouse', type=Path, help='从带 SHA-256 锁文件的本地 wheel 目录安装')
            for opt in ('site', 'python', 'xtb', 'crest'):
                p.add_argument('--'+opt, type=Path)
    actions.add_parser('check')
    new = actions.add_parser('new', allow_abbrev=False)
    for key in ('project', 'structure', 'solvent', 'profile'):
        new.add_argument('--'+key)
    new.add_argument('--cores', type=parse_cores, metavar='N', help='个人站点单节点核数，默认 8，至少 2')
    new.add_argument('--n-dft', type=int)
    new.add_argument('--n-sph', type=int)
    args = parser.parse_args(argv)
    if not args.action:
        if not sys.stdin.isatty():
            parser.print_help()
            return
        print('Auto-ConfoNMR V6.2 · PBS 站点向导')
        print('1  配置计算环境和模型    2  检查已有配置    3  新建工程    4  单独准备模型    0  退出')
        choice = _ask('选择', '3' if PROFILE.is_file() else '1')
        if choice == '0':
            return
        if choice not in ('1','2','3','4'):
            raise ValueError('请选择菜单中的数字')
        return main([{'1':'setup', '2':'check', '3':'new', '4':'model'}[choice]])
    if args.action == 'model':
        model = _choose_model(args, None)
        print('OMol 文件校验通过', model)
    elif args.action == 'setup':
        setup(args)
        if sys.stdin.isatty() and _ask('现在新建第一个工程吗？输入 y 或 n', 'y').lower() == 'y':
            return main(['new'])
    elif args.action == 'check':
        site = load_site(PROFILE)
        check_model(site['software']['mace_model'])
        _probe(site)
    else:
        new_project(load_site(PROFILE), args)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, EOFError) as exc:
        raise SystemExit('V6.2 未完成。'+str(exc)) from None
