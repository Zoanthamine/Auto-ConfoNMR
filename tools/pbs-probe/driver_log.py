"""Bounded progress from a verified ORCA driver's regular stdout log.

Only read the current driver's log. Never open a path taken from log contents,
consume a pipe, share an output offset or retain a descriptor across samples.
"""
from contextlib import contextmanager
import os
from pathlib import PurePosixPath
import re
import stat

from orca_progress import Progress


_LIMIT = 16 * 1024


def _log_name(cwd, target):
    """Match the explicit ORCA artifact names of legacy and direct_v1 layouts."""
    folder = PurePosixPath(cwd)
    if (not folder.is_absolute() or ".." in folder.parts or len(folder.parts) < 5
            or folder.parents[1].name != "conformers"):
        raise ValueError
    candidate, conformer, stage = folder.parents[2].name, folder.parent.name, folder.name
    if not re.fullmatch(r"[A-Za-z0-9_-]+", candidate) or not re.fullmatch(r"c[0-9]{1,9}", conformer):
        raise ValueError
    if stage in ("nmrNMR_fast", "nmrNMR_acc"):
        names = ("nmr.log",)
    elif stage in ("opt1", "opt2", "opt3"):
        names = ("job.log", f"Orca_opt_{candidate}_{conformer.upper()}_A0{stage[-1]}.log")
    elif stage in ("freq", "rescue_freq", "sp", "rescue_sp"):
        phase = stage.removeprefix("rescue_")
        names = ("job.log", f"Orca_{phase}_{candidate}_{conformer.upper()}.log")
    else:
        raise ValueError
    for name in names:
        if target == str(folder / name):
            return name
    raise ValueError


@contextmanager
def _open_log(directory, cwd, uid):
    # O_PATH first: inspect the file without opening a possible FIFO or device.
    name = _log_name(cwd, os.readlink("fd/1", dir_fd=directory))
    pinned = os.open("cwd/" + name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
    try:
        info = os.fstat(pinned)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1
                or not os.path.samestat(info, os.stat("fd/1", dir_fd=directory))):
            raise PermissionError
        # Independent open on the exact inode checked above. No lookup of an
        # absolute project path and no effect on the driver's file position.
        fd = os.open(f"/proc/self/fd/{pinned}", os.O_RDONLY | os.O_NONBLOCK | os.O_NOATIME)
        with os.fdopen(fd, "rb", buffering=0) as stream:
            yield stream, info
    finally:
        os.close(pinned)


def _device(dev):
    """Host-wide block counters for this filesystem, not per-process I/O."""
    try:
        with open(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}/stat", "rb") as stream:
            fields = stream.read(1024).split()
        if len(fields) >= 11 and all(v.isdigit() and len(v) <= 20 for v in fields[:11]):
            return dict(read_ios=int(fields[0]), read_ms=int(fields[3]),
                        write_ios=int(fields[4]), write_ms=int(fields[7]))
    except (OSError, AttributeError, ValueError, OverflowError):
        pass
    return None


class DriverLog:
    def __init__(self):
        self._key = self._offset = self._progress = self._counts = None

    def sample(self, directory, cwd, seq, uid):
        """Sample after identity checks, with a pinned /proc/PID directory."""
        try:
            with _open_log(directory, cwd, uid) as (stream, info):
                key = (seq, info.st_dev, info.st_ino)
                size = info.st_size
                offset = 0
                status = "baseline"
                if self._key and self._key[0] == seq:
                    status = "gap"
                    if key == self._key and size >= self._offset:
                        offset = self._offset
                        if size - offset <= _LIMIT:
                            status = "append"
                start = max(offset, size - _LIMIT)
                stream.seek(start)
                raw = stream.read(size - start)
                if len(raw) != size - start:
                    raise OSError  # Truncated or a transient short read.
            counts = _device(info.st_dev)
            delta = None
            if status != "append":
                # The first line at a tail boundary may be an arbitrary suffix.
                self._progress = Progress(skip_partial=start > 0)
            elif counts and self._counts and all(v >= self._counts[k] for k, v in counts.items()):
                delta = {k: v - self._counts[k] for k, v in counts.items()}
            events = self._progress.feed(raw)
            self._key, self._offset, self._counts = key, size, counts
            return dict(process_seq=seq, status=status, bytes_read=len(raw), skipped_bytes=start - offset,
                        events=events, device_delta=delta)
        except (OSError, AttributeError, ValueError, TypeError, IndexError, OverflowError):
            self._key = self._offset = self._progress = self._counts = None
            return dict(process_seq=seq, status="unavailable", bytes_read=0, skipped_bytes=0,
                        events=[], device_delta=None)
