"""Build a new project privately, then publish exactly once on the same volume."""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import sys
import tempfile


from project_config_reader import LOCAL_RECEIPT, PBS_PENDING, local_project_at, require_pbs_project


def destination(path, source):
    """Never resolve through the leaf. Even an existing dangling link owns its name."""
    path = Path(path)
    if path.name in ("", ".", "..") or any(c in str(path) for c in "\r\n\0"):
        raise ValueError("Invalid project directory")
    if sys.platform == "win32" and (path.name.endswith((" ", ".")) or PureWindowsPath(path.name).is_reserved()):
        raise ValueError("Windows cannot preserve this project directory name")
    final = path.parent.resolve() / path.name
    if final == source.resolve() or source.resolve() in final.parents:
        raise ValueError("项目必须建在程序目录外，防止递归复制；建议建在个人主目录下")
    if os.path.lexists(final):
        raise FileExistsError("项目目录已经存在，请换一个新名字：" + str(final))
    return final


def _publish(stage, final):
    if os.name == "nt":
        # On Windows rename never replaces an existing target.
        from science_runtime import publish_directory
        try:
            publish_directory(stage, final)
        except PermissionError as exc:
            if os.path.lexists(final):
                raise FileExistsError(str(final)) from exc
            raise
        return
    # POSIX rename can silently replace an empty directory created by a
    # competitor. Fail closed when the filesystem lacks exclusive rename.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        error = libc.renamex_np(os.fsencode(stage), os.fsencode(final), 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        error = libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(final), 1)  # RENAME_NOREPLACE
    else:
        raise OSError("Exclusive directory rename unavailable on this host")
    if error:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(final))


def _publish_private_pbs(stage, final):
    """Opt-in for private Linux shares without exclusive directory rename."""
    parent = final.parent.lstat()
    if (not sys.platform.startswith("linux") or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or parent.st_mode & 0o077):
        raise PermissionError("PBS publication requires a private Linux parent directory")

    def transfer(src, dst):
        mode = src.lstat().st_mode
        if stat.S_ISDIR(mode):
            dst.mkdir(mode=0o700)
            for child in list(src.iterdir()):
                transfer(child, dst / child.name)
        elif stat.S_ISREG(mode):
            os.link(src, dst, follow_symlinks=False)
            src.unlink()
        else:
            raise ValueError("Unexpected file type in frozen PBS project")

    # mkdir and link never replace another writer's entry. A failed publication
    # stays blocked for inspection. Never clean up a contested destination.
    final.mkdir(mode=0o700)
    pending = final / PBS_PENDING
    pending.touch(exist_ok=False)
    for child in list(stage.iterdir()):
        transfer(child, final / child.name)
    shutil.rmtree(stage)
    pending.unlink()


@contextmanager
def staged_project(final, *, private_pbs=False):
    final.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".freeze-", dir=final.parent))
    try:
        yield stage
        if private_pbs:
            _publish_private_pbs(stage, final)
        else:
            _publish(stage, final)
    except BaseException:
        # Only this private sibling belongs to this attempt.
        if stage.exists():
            shutil.rmtree(stage)
        raise
