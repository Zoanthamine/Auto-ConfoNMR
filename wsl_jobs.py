"""Trusted host API. Local records are replaceable observations, never dispatch authority."""
from contextlib import contextmanager
from dataclasses import asdict
import errno
import os

from project_views import atomic_text
from runtime_files import _checked
from site_probes import fingerprint
from wsl_control import check_progress, members, matches
from wsl_protocol import ChannelError, PROJECT, SHA, decode, encode, require


def check_parents(path):
    for parent in reversed(path.parents):
        _checked(parent, directory=True)


def directory(path):
    try:
        check_parents(path)
        path.mkdir(mode=0o700, exist_ok=True)
        _checked(path, directory=True)
    except (ValueError, OSError) as exc:
        if getattr(exc, "errno", None) == errno.ENOSPC:
            raise ChannelError("windows_space") from exc
        raise ChannelError("mirror_conflict") from exc
    return path


@contextmanager
def locked(path):
    """An OS lock survives neither process death nor a closed handle. Never unlink it."""
    check_parents(path)
    try:
        with path.open("xb"):
            pass
    except FileExistsError:
        pass
    meta = _checked(path, directory=False)
    require(meta.st_nlink == 1, "mirror_conflict")
    with path.open("r+b") as handle:
        fd = handle.fileno()
        require(os.path.samestat(meta, os.fstat(fd)), "mirror_conflict")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield


def record(path):
    check_parents(path)
    try:
        meta = _checked(path, directory=False)
    except FileNotFoundError:
        return None
    require(meta.st_nlink == 1, "mirror_conflict")
    return decode(path.read_bytes())


class WslProject:
    def __init__(self, channel, project, freeze_id):
        require(matches(PROJECT, project) and matches(SHA, freeze_id))
        self.channel = channel
        self.scope = dict(project=project, freeze_id=freeze_id)
        self.target = channel.target
        output = channel.output
        require(output.is_absolute() and ".." not in output.parts)
        namespace = fingerprint([asdict(self.target), self.scope])
        self.root = directory(output / ("wsl-" + namespace))
        self.index = directory(self.root / "jobs")

    def _call(self, action, **options):
        require(self.channel.target == self.target, "wrong_target")
        return self.channel._control(action, dict(self.scope, **options))

    def _path(self, key):
        require(isinstance(key, str) and key.isprintable() and key.strip() and len(key) <= 256)
        return self.index / (fingerprint(key) + ".json")

    def last(self, key):
        """Offline display only. The original confirmation time never changes here."""
        return (record(self._path(key)) or {}).get("view")

    def _update(self, action, key, **options):
        path = self._path(key)
        with locked(path.with_suffix(".lock")):
            prior = record(path)
            old = prior["view"] if prior else None
            subject = dict(key=key, after=old["cursor"] if old else 0,
                           run_id=old["run_id"] if old else None,
                           instance=old["instance"] if old else None)
            if action == "admit":
                names = options["candidates"]
                if prior:
                    require(prior["candidates"] == names, "conflict")
                    action, options = "query", {}
                else:
                    # A crash at any later point requires lookup, even if no reply arrived.
                    prior = dict(candidates=names, view=None)
                    atomic_text(path, encode(prior).decode())
            if action in ("cancel", "publish"):
                require(old and options.pop("run_id") == old["run_id"], "conflict")
            result = self._call(action, **subject, **options)
            if action == "publish":
                return result
            if old:
                check_progress(old, result, action)
            names = [a["candidate"] for a in result["attempts"]]
            require(not prior or prior["candidates"] == names, "conflict")
            events = result["events"]
            result["last_event"] = events[-1] if events else old["last_event"]
            try:
                check_parents(path)
                atomic_text(path, encode(dict(candidates=names, view=result)).decode())
            except OSError as exc:
                if action in ("cancel", "admit"):
                    raise ChannelError("operation_unknown") from exc
                raise
            return result

    def admit(self, key, candidates):
        require(isinstance(candidates, (list, tuple)) and all(isinstance(c, str) for c in candidates))
        names = sorted(candidates)
        members(names)
        return self._update("admit", key, candidates=names)

    def query(self, key):
        return self._update("query", key)

    def cancel(self, key, *, run_id, candidate, attempt_id, version):
        return self._update("cancel", key, run_id=run_id, candidate=candidate,
                            attempt_id=attempt_id, version=version)

    def publish(self, key, *, run_id, prediction, expected_version):
        return self._update("publish", key, run_id=run_id, prediction=prediction,
                            expected_version=expected_version)

    def manifest(self):
        return self._call("manifest")["manifest"]

    def transfer(self, version):
        from wsl_mirror import transfer
        return transfer(self, version)
