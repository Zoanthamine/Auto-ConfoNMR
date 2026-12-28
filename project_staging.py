"""Build a new project privately, then publish exactly once on the same volume."""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path, PureWindowsPath
import shutil
import sys
import tempfile


LOCAL_RECEIPT = "local-freeze.json"


def local_project_at(project):
    # A missing or damaged receipt must not turn a frozen local job into PBS.
    root = Path(project)
    return os.path.lexists(root / LOCAL_RECEIPT) or (
        (root / "workflow/nmrflow.py").is_file() and not (root / "workflow/run_nmr.pbs").is_file()
    )


def require_pbs_project(project):
    if local_project_at(project):
        raise ValueError("Frozen local projects do not use the PBS execution or status entry points")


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
        from project_views import publish_directory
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


@contextmanager
def staged_project(final):
    final.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".freeze-", dir=final.parent))
    try:
        yield stage
        _publish(stage, final)
    except BaseException:
        # Only this private sibling belongs to this attempt.
        if stage.exists():
            shutil.rmtree(stage)
        raise
