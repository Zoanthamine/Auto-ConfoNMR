"""S02. Offline policy primitives and launcher for the opt-in loopback layer."""
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


HOST = "127.0.0.1"
FIRST, LAST = b"SIM-06:A\n", b"SIM-06:B\n"
DAMAGED = b"SIM-06:C\n"
INPUT = FIRST + LAST
DIGEST = sha256(INPUT).hexdigest()


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


class Boundary:
    """One worker, one assigned destination. Install only in a disposable interpreter."""
    def __init__(self):
        self.port = None
        self.connects = 0
        self.probes = 0
        self.accepted = 0
        self.blocked = False
        self.counts = dict(external_connections=0, real_pbs=0, real_orca=0, processes=0)

    def __call__(self, event, args):
        if event == "transport.check" and args == (self,):
            self.probes += 1
        elif event == "site.stub.accept":
            self.accepted += 1
        elif event == "sqlite3.connect":
            self.blocked = True
            raise PermissionError("scheduler database disabled")
        elif event in ("socket.connect", "socket.bind", "socket.getaddrinfo",
                       "socket.gethostbyname", "socket.gethostbyaddr", "socket.sendto",
                       "socket.sendmsg"):
            if event == "socket.connect" and self.port and args[1] == (HOST, self.port):
                self.connects += 1
            elif event == "socket.bind" and args[1] == (HOST, 0) and self.port is None:
                return
            elif event == "socket.getaddrinfo" and args[:2] in ((HOST, self.port), (HOST, None), ("", None)):
                return
            else:
                self.counts["external_connections"] += 1
                raise PermissionError("non-fixture socket")
        elif event in ("subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.fork",
                       "os.forkpty", "os.posix_spawn", "_winapi.CreateProcess", "os.startfile"):
            self.counts["processes"] += 1
            cmd = str(args[:2]).lower()
            self.counts["real_orca"] += int("orca" in cmd)
            self.counts["real_pbs"] += int(any(x in cmd for x in ("qsub", "qstat", "qdel", "pbs")))
            raise PermissionError("transport worker cannot spawn processes")
        elif event == "open" and ".ssh" in str(args[0]).replace("\\", "/").split("/"):
            self.blocked = True
            raise PermissionError("SSH profile disabled")

    def report(self):
        require(self.probes == 2 and self.connects and not self.blocked and not self.accepted and
                self.counts == dict(external_connections=0, real_pbs=0, real_orca=0, processes=0),
                "missing or failed transport measurement")
        return dict(self.counts, loopback=self.connects)


def identity(path):
    st = path.lstat()
    return st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode)


class Workspace:
    """No recursive deletion. Track each original directory entry without following links."""
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="confonmr-sim-"))
        self._handles = ExitStack()
        self.entries = {}
        self.removed = False
        self._pin(self.root)

    def _pin(self, path):
        # Keep the inode allocated across unlink/recreate, including the symlink itself.
        if hasattr(os, "O_PATH"):
            fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
            self._handles.callback(os.close, fd)
            st = os.fstat(fd)
            self.entries[path] = st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode)
        else:
            # Portable offline tests only. The Linux wire worker requires O_PATH.
            self.entries[path] = identity(path)

    def remember(self, path):
        require(path not in self.entries and path.parent in self.entries, "unowned path")
        self._pin(path)
        return path

    def check(self):
        for path, expected in self.entries.items():
            require(identity(path) == expected, "workspace replaced")
            if stat.S_ISDIR(expected[2]):
                require(set(path.iterdir()) == {p for p in self.entries if p.parent == path},
                        "unregistered files")
            elif stat.S_ISREG(expected[2]):
                require(path.lstat().st_nlink == 1, "unexpected hard link")

    def cleanup(self):
        try:
            self.check()
        except (OSError, RuntimeError) as error:
            raise RuntimeError(f"retained for ownership review: {self.root.name}") from error
        for path, entry in reversed(self.entries.items()):
            require(identity(path) == entry, "entry changed during cleanup")
            if stat.S_ISDIR(entry[2]):
                path.rmdir()
            else:
                path.unlink()
        self._handles.close()
        self.removed = not os.path.lexists(self.root)
        require(self.removed, "workspace still exists")


@contextmanager
def workspace():
    lab = Workspace()
    try:
        yield lab
    finally:
        try:
            lab.cleanup()
        finally:
            lab._handles.close()


def dependency_dir():
    package = find_spec("asyncssh")
    require(package and package.origin, "S02 untested: install transport-requirements.txt")
    return str(Path(package.origin).resolve().parents[1])


def _worker(mode):
    require(mode in ("replay", "interrupted"), "unknown transport test mode")
    require(sys.platform == "linux", "S02 requires a disposable Ubuntu instance")
    program = Path(__file__).resolve().with_name("transport_endpoint.py")
    result = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", str(program),
                             dependency_dir(), mode], check=True, timeout=55, cwd="/",
                            env={"PATH": "", "HOME": "/nonexistent", "USER": "simulation",
                                 "LOGNAME": "simulation", "LC_ALL": "C.UTF-8"},
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def replay():
    """Run the Linux wire tests separately from the offline suite. No callers supply targets."""
    return _worker("replay")


def interrupted():
    """Exercise unwinding with a live SSH channel."""
    return _worker("interrupted")
