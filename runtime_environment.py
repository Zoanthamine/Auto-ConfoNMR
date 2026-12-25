"""Build the same ORCA and MPI environment for execution and diagnostics."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
from typing import Optional, Tuple


@dataclass(frozen=True)
class OrcaRuntime:
    executable: Optional[str]
    mpi_root: Optional[Path]
    mpirun: Optional[str]
    library_dirs: Tuple[Path, ...]
    env: dict


def orca_runtime(software, *, environ=None, overrides=None):
    """Resolve executable paths and prepend runtime paths without discarding the site environment."""
    env = dict(os.environ if environ is None else environ)
    env.update(overrides or {})
    env.update(NMR_DETAIL_LOG='0', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1')
    path = env.get('PATH', os.defpath)
    orca = software.get('orca')
    executable = None
    if orca:
        # Keep a configured absolute path if missing, so diagnostics can identify it.
        # `root` also recognizes POSIX absolute paths in frozen Linux jobs inspected on Windows.
        executable = orca if Path(orca).root else shutil.which(orca, path=path)
        if executable and Path(executable).is_file():
            executable = str(Path(executable).resolve())

    mpi = software.get('openmpi')
    if mpi == 'auto':
        mpirun = shutil.which('mpirun', path=path)
        mpi_root = Path(mpirun).resolve().parent.parent if mpirun else None
    else:
        mpi_root = Path(mpi) if mpi else None
        mpirun = shutil.which(str(mpi_root/'bin/mpirun'), path=path) if mpi_root else None

    orca_dir = Path(executable).parent if executable else None
    mpi_bin = mpi_root/'bin' if mpi_root else None
    # Preserve a PATH entry that names the launcher, even if it is an alternatives symlink.
    launch_dir = Path(mpirun).parent if mpirun and mpi == 'auto' else mpi_bin
    paths = dict.fromkeys(p.as_posix() for p in (launch_dir, mpi_bin, orca_dir) if p is not None)
    env['PATH'] = os.pathsep.join([*paths, path] if path else paths)
    # Distro MPI uses the system dynamic linker (including multiarch paths).
    # Prepending broad system directories can shadow ORCA/Conda libraries.
    system_mpi = mpi_root is not None and mpi_root.as_posix() in ('/', '/usr', '/usr/local')
    libraries = (tuple(path for path in (mpi_root/'lib', mpi_root/'lib64') if path.is_dir())
                 if mpi_root and not system_mpi else ())
    ld_path = env.get('LD_LIBRARY_PATH')
    ld_prepend = dict.fromkeys(p.as_posix() for p in (*libraries, orca_dir) if p is not None)
    if ld_prepend:
        env['LD_LIBRARY_PATH'] = os.pathsep.join([*ld_prepend, ld_path] if ld_path else ld_prepend)
    return OrcaRuntime(executable, mpi_root, mpirun, libraries, env)
