"""Pinned local ORCA 7 / Open MPI 4.1.8 pairing. Never launches chemistry."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile

import site_probes

# T41 and B03. These are identifiers of locally observed software, NOT signatures.
ORCA = '7.0.0'
MPI = '4.1.8'
ARCHIVE = 'orca_7_0_0_linux_x86-64_shared_openmpi418_avx2.tar.xz'
PACKAGE = 'e9b0d37b08662b37a185b6f3a3746783974eaebf480bdbfc9ea5c148c181eb94'
ORCA_TREE = 'd2c81080f636e8aa52b0ab8afd2ff301d9e079030fb895aed9b594c650615aa7'
MPI_TREE = '25e5d771995d26b58dc2fd83eddfd42c95d8526605ae8a2cecd7a4f3b4935069'
MPI_PORTABLE_TREE = '2e496530e1ab65e1f21574ecc0507d9e9c8761496cc2fa7d7ea997fe1f03656e'
ORCA_LINKS = {'lib/libgomp.so.1': 'libomp.so', 'lib/libgomp.so': 'libomp.so',
              'lib/libopenblas.so.0': 'libopenblas-r0.3.34.so',
              'lib/libstdc++.so.6': 'libstdc++.so.6.0.34',
              'lib/libgfortran.so.5': 'libgfortran.so.5.0.0'}
DRIVER = 'orca'
WORKER = 'orca_leanscf_mpi'
LAUNCHER = 'bin/mpirun'
RECEIPT = 'MPI ranks=4, Allreduce sum=6, ring verified=4/4'
REASONS = {
    'archive': f'请选择获准的 Linux 原包 {ARCHIVE}，可稍后重选。',
    'source_changed': '原包已改变，请重新选择并确认。',
    'target': '目标身份不符，请重新选择当前 Linux 用户和发行版。',
    'unsupported_cpu': '需要 Linux x86-64 和 AVX2。',
    'missing_mpi': '未找到已核准的 Open MPI 4.1.8 私有组件，请补齐后复查。',
    'missing_orca': f'未找到兼容安装。可稍后选择 {ARCHIVE}。',
    'wrong_mpi': 'Open MPI 4.1.8 的安装或版本不匹配。',
    'wrong_orca': '请复核 ORCA 7.0.0 shared AVX2 的程序、库和权限。',
    'private_mpi': '私有 MPI 损坏，已保留旧目录。请恢复获准的 ~/opt/openmpi-4.1.8 备份，再确认复用。',
    'private_orca': '私有 ORCA 损坏，已保留旧目录。请恢复获准的 ~/opt/orca-7.0.0 备份，再确认复用。',
    'library': '共享库缺失、损坏或来自未经核准的位置。',
    'communication': '四进程通信检查失败，精修尚未启用。',
    'permission': '请确认当前安装计划和本机软件使用许可。',
    'space': '私有目录空间不足，请释放空间后重试。',
    'busy': '正在处理另一份精修安装，请稍后复查。',
    'stream': '接收中断或校验失败，重新确认原包后可续传。',
    'store': '私有位置不可用或内容已变化，请检查目录权限和安装状态。',
}


class RefineError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(REASONS[code] + ' 建模与快筛可继续。')


def require(value, code):
    if not value:
        raise RefineError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def owned(path, code='store', *, directory=False):
    meta = path.lstat()
    kind = stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
    require(kind and meta.st_uid == os.getuid() and not meta.st_mode & 0o7022, code)
    return meta


def check_target():
    require(sys.platform == 'linux' and os.uname().machine == 'x86_64', 'unsupported_cpu')
    import pwd
    require(os.getuid() == os.geteuid() != 0 and
            Path(pwd.getpwuid(os.getuid()).pw_dir) == Path.home(), 'target')
    try:
        site_probes.processor('avx2')
    except (site_probes.Problem, OSError):
        raise RefineError('unsupported_cpu') from None


def _elf(path, code):
    require(os.access(path, os.X_OK), code)
    with path.open('rb') as binary:
        head = binary.read(20)
    require(head[:7] == b'\x7fELF\x02\x01\x01' and head[16:18] in (b'\x02\0', b'\x03\0')
            and head[18:] == b'>\0', code)


def verify_tree(root, *, mpi):
    """Match all runtime bytes, executable bits and links, including MPI plugins."""
    code = 'wrong_mpi' if mpi else 'wrong_orca'
    require(root.is_absolute() and root.resolve(strict=True) == root and
            not any(c in str(root) for c in ':;\r\n'), code)
    owned(root, code, directory=True)
    rows = []
    links = {}
    limit = 64 << 20 if mpi else 6 << 30
    count = 0
    for path in sorted(_members(root, mpi)):
        count += 1
        require(count <= 4096, code)
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            link = os.readlink(path)
            require(not Path(link).is_absolute() and '..' not in Path(link).parts
                    and path.resolve(strict=True).is_relative_to(root)
                    and path.is_file(), code)
            links[name] = link
            rows.append([name, 'link', link])
        else:
            meta = owned(path, code)
            limit -= meta.st_size
            require(limit >= 0, code)
            with path.open('rb') as stream:
                sha = hashlib.file_digest(stream, 'sha256').hexdigest()
            current = path.lstat()
            require(os.path.samestat(meta, current) and meta.st_ctime_ns == current.st_ctime_ns
                    and meta.st_mtime_ns == current.st_mtime_ns and meta.st_size == current.st_size, code)
            rows.append([name, bool(meta.st_mode & 0o111), sha])
    identity = digest(rows)
    require(identity in ((MPI_TREE, MPI_PORTABLE_TREE) if mpi else (ORCA_TREE,)), code)
    if mpi:
        _elf(root / LAUNCHER, code)
    else:
        require(links == ORCA_LINKS, code)
        for name in (DRIVER, WORKER):
            _elf(root / name, code)
    return identity


def _members(root, mpi):
    remaining = 4096
    todo = [root]
    while todo:
        directory = todo.pop()
        for path in directory.iterdir():
            remaining -= 1
            require(remaining >= 0, 'store')
            if not path.is_symlink() and path.is_dir():
                owned(path, directory=True)
                if mpi or directory != root or path.name not in ('Licenses', 'datasets'):
                    todo.append(path)
            else:
                yield path


def environment(software):
    """Same search order and threading as managed_v5 and site_doctor."""
    full = site_probes.orca_environment(software)
    launcher = Path(software['openmpi']) / LAUNCHER
    driver = Path(software['orca'])
    require(driver.is_absolute() and driver.name == DRIVER and launcher.is_absolute(), 'library')
    expected = dict(site_probes.orca_paths(software), LC_ALL='C', OMPI_MCA_btl='self,vader,tcp',
                    OPAL_PREFIX=str(launcher.parent.parent),
                    OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')
    require(all(full.get(k) == v for k, v in expected.items()), 'library')
    return expected


def _run(args, env, code, *, cwd=None):
    try:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env, cwd=cwd, start_new_session=True) as process:
            try:
                out, _ = process.communicate(timeout=45)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
                raise RefineError(code) from None
        require(process.returncode == 0 and len(out) <= 256 * 1024, code)
        return out.decode('utf-8').strip()
    except (OSError, UnicodeError):
        raise RefineError(code) from None


def _libraries(binary, software, env, required):
    """Use the system loader's list mode, never execute the ORCA entry point."""
    listing = _run(['/lib64/ld-linux-x86-64.so.2', '--list', binary], env, 'library')
    mpi = Path(software['openmpi']) / 'lib'
    bundle = Path(software['orca']).parent / 'lib'
    system = Path('/usr/lib/x86_64-linux-gnu')
    loaded = {}
    for line in listing.splitlines():
        if re.fullmatch(r'\s*linux-vdso\.so\.1 \(0x[\da-f]+\)', line):
            continue
        match = re.fullmatch(r'\s*(?:(\S+) => )?(/.+) \(0x[\da-f]+\)', line)
        require(match, 'library')
        soname, name = match.groups()
        lib = Path(name).resolve(strict=True)
        soname = soname or lib.name
        require(soname not in loaded and lib.is_file(), 'library')
        if soname.startswith(('libmpi', 'libopen-rte', 'libopen-pal', 'libpmix')):
            require(lib.parent == mpi, 'library')
        elif soname.startswith(('liborca', 'libmoist')) or (bundle / soname).exists():
            require(lib.parent == bundle, 'library')
        else:
            require(lib.parent == system and lib.stat().st_uid == 0
                    and not lib.stat().st_mode & 0o022, 'library')
        require(Path(name).name == soname, 'library')
        with lib.open('rb') as stream:
            loaded[soname] = [str(lib), hashlib.file_digest(stream, 'sha256').hexdigest()]
    require(required <= loaded.keys(), 'library')
    return loaded


def bindings(orca, mpi):
    software = dict(orca=str(orca / DRIVER), openmpi=str(mpi))
    env = environment(software)
    launcher = mpi / LAUNCHER
    listing = {
        DRIVER: _libraries(orca / DRIVER, software, env, {'liborca_tools_7_0_0.so.7'}),
        WORKER: _libraries(orca / WORKER, software, env, {'libmpi.so.40', 'liborca_tools_7_0_0_mpi.so.7'}),
        'mpirun': _libraries(launcher, software, env, {'libopen-rte.so.40', 'libopen-pal.so.40'}),
    }
    version = _run([launcher, '--version'], env, 'wrong_mpi')
    require(re.findall(r'^mpirun \(Open MPI\) (.+)$', version, re.M) == [MPI], 'wrong_mpi')
    identity = digest([PACKAGE, ORCA_TREE, MPI_TREE, MPI_PORTABLE_TREE, software, env, listing])
    return dict(software=software, fingerprint=identity, state='configured', mpi_version=MPI,
                orca_version=ORCA, cpu_flag='avx2', libraries=listing)


def communicate(software):
    """Four localhost ranks, with no user MCA settings, compiler, or input program."""
    mpi = Path(software['openmpi'])
    env = environment(software)
    with tempfile.TemporaryDirectory(prefix='confonmr-mpi-', dir='/tmp') as tmp:
        env.update(HOME=tmp, TMPDIR=tmp)
        out = _run([mpi / LAUNCHER, '--host', 'localhost:4', '--bind-to', 'none',
                    '--mca', 'oob_tcp_if_include', 'lo', '--mca', 'btl_tcp_if_include', 'lo',
                    '-np', '4', sys.executable, '-ISB', '-c', _RING], env, 'communication', cwd=tmp)
        require(out == RECEIPT, 'communication')
        return out


# Open MPI 4.1.8 exports these predefined handles as global objects. Run in
# isolated Python children so installation never depends on mpi4py or a compiler.
_RING = r"""
import ctypes as c
import os
from pathlib import Path
import sys
root = Path(os.environ['OPAL_PREFIX']) / 'lib'
mpi = c.CDLL(str(root / 'libmpi.so.40'))
def handle(name):
    return c.c_void_p(c.addressof(c.c_char.in_dll(mpi, 'ompi_' + name)))
def call(fn, *args):
    if fn(*args):
        sys.exit(1)
comm, dtype, op = (handle(name) for name in ('mpi_comm_world', 'mpi_int', 'mpi_op_sum'))
rank, size, received, total, valid = [c.c_int() for _ in range(5)]
call(mpi.MPI_Init, None, None)
mapped = [Path(row.split(None, 5)[5]) for row in Path('/proc/self/maps').read_text().splitlines()
          if len(row.split(None, 5)) == 6 and '/' in row.split(None, 5)[5]]
for soname in ('libmpi.so.40', 'libopen-rte.so.40', 'libopen-pal.so.40'):
    if {p for p in mapped if p.name.startswith(soname.split('.so')[0] + '.so.')} != {(root/soname).resolve()}:
        mpi.MPI_Abort(comm, 2)
if any(not p.is_relative_to(root) for p in mapped if p.name.startswith('mca_')):
    mpi.MPI_Abort(comm, 3)
call(mpi.MPI_Comm_rank, comm, c.byref(rank))
call(mpi.MPI_Comm_size, comm, c.byref(size))
n, r = size.value, rank.value
if n != 4:
    mpi.MPI_Abort(comm, 1)
call(mpi.MPI_Sendrecv, c.byref(rank), 1, dtype, (r+1)%n, 71,
     c.byref(received), 1, dtype, (r-1)%n, 71, comm, None)
ok = c.c_int(received.value == (r-1)%n)
for src, dest in ((ok, valid), (rank, total)):
    call(mpi.MPI_Allreduce, c.byref(src), c.byref(dest), 1, dtype, op, comm)
call(mpi.MPI_Finalize)
if r == 0:
    print(f'MPI ranks={n}, Allreduce sum={total.value}, ring verified={valid.value}/{n}')
"""
