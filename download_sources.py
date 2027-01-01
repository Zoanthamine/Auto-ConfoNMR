"""Host-only source preferences. No release keys, package pins or launch arguments."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

from local_windows_native import Blocked, checked, require
import personal_site
import supply_verify


LIMIT = 16 * 1024


class _Invalid(Blocked):
    def __init__(self, code, field):
        self.field = field
        super().__init__(code)


def _pairs(items):
    data = {}
    for key, value in items:
        if key in data:
            # Never echo arbitrary input or path strings in the error details.
            names = {"schema_version", "wsl", "system", "distro", "components", "media", "compute"}
            raise _Invalid("sources_duplicate", key if key in names else "sources.json")
        data[key] = value
    return data


def _shape(value, keys, field):
    if type(value) is not dict or value.keys() != keys:
        code = "sources_unknown" if type(value) is dict and value.keys() - keys else "sources_format"
        raise _Invalid(code, field)


def _local_path(path):
    return (path.is_absolute() and ".." not in path.parts and not path.drive.startswith("\\")
            and not str(path).startswith("//") and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", str(path))
            and all(":" not in part and not part.endswith((" ", ".")) for part in path.parts[1:]))


def _medium(name):
    if not isinstance(name, str) or not name.endswith(".tar.gz") or not _local_path(Path(name)):
        raise _Invalid("sources_value", "media.compute")
    return Path(name)


def medium_identity(path):
    try:
        for parent in reversed(path.parents):
            checked(parent, folder=True)
        meta = checked(path)
        return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns
    except (OSError, ValueError) as exc:
        raise Blocked("media_unavailable") from exc


def check_medium(path, kit):
    """Trust only the digest bound to this installation, even for hand-edited paths."""
    require(kit, "missing_kit")
    identity = medium_identity(path)
    try:
        supply_verify.check_member(path, kit)
    except OSError as exc:
        raise Blocked("media_unavailable") from exc
    except ValueError as exc:
        raise Blocked("media_mismatch") from exc
    require(identity == medium_identity(path), "sources_changed")
    return identity


@dataclass(frozen=True)
class Snapshot:
    store: "Sources"
    revision: str
    exists: bool
    system: str = "default"
    distro: str = "default"
    components: str = "bundled"
    media: Path | None = None

    def summary(self):
        # A basename alone cannot distinguish two copies in different private folders.
        media_id = sha256(str(self.media).encode("utf-8")).hexdigest()[:12] if self.media else ""
        return dict(path=str(self.store.path), revision=self.revision, exists=self.exists,
                    valid=True, code="ready", field="", system=self.system, distro=self.distro,
                    components=self.components, media=self.media.name if self.media else "", media_id=media_id)

    def check(self):
        require(self.store.load() == self, "sources_changed")

    def encode(self):
        body = dict(schema_version=1, wsl=dict(system=self.system, distro=self.distro),
                    components=self.components, media=dict(compute=str(self.media or "")))
        raw = (json.dumps(body, indent=2, ensure_ascii=False) + "\n").encode()
        require(len(raw) <= LIMIT, "sources_format")
        return raw


def _parse(store, raw):
    if raw is None:
        return Snapshot(store, sha256(b"absent").hexdigest(), False)
    try:
        cfg = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    except _Invalid:
        raise
    except json.JSONDecodeError as exc:
        raise _Invalid("sources_format", f"{exc.lineno}:{exc.colno}") from exc
    except (RecursionError, ValueError) as exc:
        raise _Invalid("sources_format", "sources.json") from exc
    if type(cfg) is not dict:
        raise _Invalid("sources_format", "sources.json")
    if type(cfg.get("schema_version")) is not int or cfg["schema_version"] != 1:
        raise _Invalid("sources_version", "schema_version")
    _shape(cfg, {"schema_version", "wsl", "components", "media"}, "sources.json")
    _shape(cfg["wsl"], {"system", "distro"}, "wsl")
    _shape(cfg["media"], {"compute"}, "media")
    for field, value, options in (
        ("wsl.system", cfg["wsl"]["system"], ("default", "offline")),
        ("wsl.distro", cfg["wsl"]["distro"], ("default", "web", "offline")),
        ("components", cfg["components"], ("bundled", "local")),
    ):
        if value not in options:
            raise _Invalid("sources_value", field)
    name = cfg["media"]["compute"]
    if cfg["components"] == "bundled" and name != "":
        raise _Invalid("sources_value", "media.compute")
    return Snapshot(store, sha256(raw).hexdigest(), True, **cfg["wsl"], components=cfg["components"],
                    media=_medium(name) if cfg["components"] == "local" else None)


def _safe(path, *, directory):
    meta = checked(path, folder=directory)
    if os.name != "nt":
        require(meta.st_uid == os.getuid() and not meta.st_mode & 0o022, "sources_access")
    return meta


def _metadata(path):
    """Check the whole local path independently of file size and JSON validity."""
    try:
        require(_local_path(path), "sources_access")
        for parent in reversed(path.parents):
            try:
                checked(parent, folder=True)
            except FileNotFoundError:
                return None
        _safe(path.parent, directory=True)
        try:
            return _safe(path, directory=False)
        except FileNotFoundError:
            return None
    except (OSError, ValueError) as exc:
        raise Blocked("sources_access") from exc


def _read(path):
    """Read at most one small ordinary user file, including on reset of invalid JSON."""
    before = _metadata(path)
    if before is None:
        return None
    if before.st_size > LIMIT:
        raise _Invalid("sources_format", "sources.json")
    try:
        with path.open("rb") as stream:
            require(os.path.samestat(before, os.fstat(stream.fileno())), "sources_changed")
            raw = stream.read(LIMIT + 1)
        after = _safe(path, directory=False)
        require(len(raw) == before.st_size == after.st_size and os.path.samestat(before, after)
                and before.st_mtime_ns == after.st_mtime_ns, "sources_changed")
        return raw
    except (OSError, ValueError) as exc:
        if isinstance(exc, Blocked) and str(exc).startswith("sources_"):
            raise
        raise Blocked("sources_access") from exc


def _summary(store, raw):
    try:
        return _parse(store, raw).summary()
    except _Invalid as exc:
        return dict(Snapshot(store, sha256(raw).hexdigest(), True).summary(),
                    valid=False, code=str(exc), field=exc.field)


class Sources:
    """One user file on the host. Inspecting it never creates a directory or opens media."""
    def __init__(self, path=None):
        if path is None:
            if os.name == "nt":
                root = Path(os.getenv("APPDATA") or Path.home() / "AppData/Roaming")
            else:
                root = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
            path = root / "Auto-ConfoNMR" / "sources.json"
        self.path = Path(path)

    def load(self):
        return _parse(self, _read(self.path))

    def inspect(self):
        try:
            return _summary(self, _read(self.path))
        except Blocked as exc:
            # Oversized ordinary files can be located but have no reviewed revision to reset.
            return dict(Snapshot(self, "", isinstance(exc, _Invalid)).summary(), valid=False, code=str(exc),
                        field="sources.json")

    def open_folder(self):
        require(_metadata(self.path) is not None, "sources_missing")
        try:
            if os.name == "nt":
                os.startfile(str(self.path.parent), "explore")
            else:
                subprocess.Popen(["/usr/bin/xdg-open", str(self.path.parent)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise Blocked("sources_access") from exc

    def plan(self, action, *, media=None, kit=None):
        """Prepare a host closure. Never use values returned by the page as write instructions."""
        raw = _read(self.path)
        before = _summary(self, raw)
        identity = None
        if action in ("create", "reset"):
            if action == "create":
                require(raw is None, "sources_exists")
            else:
                require(raw is not None, "sources_missing")
            selection = Snapshot(self, "", True)
        else:
            old = _parse(self, raw)
            if action in ("default", "web", "offline"):
                selection = replace(old, distro=action)
            elif action in ("system_default", "system_offline"):
                selection = replace(old, system=action.removeprefix("system_"))
            elif action == "local":
                path = _medium(str(media))
                identity = check_medium(path, kit)
                selection = replace(old, components="local", media=path)
            elif action == "bundled":
                selection = replace(old, components="bundled", media=None)
            else:
                raise Blocked("sources_action")
        desired = selection.encode()
        after = _parse(self, desired).summary()

        def commit():
            if identity is not None:
                require(identity == check_medium(selection.media, kit), "sources_changed")
            try:
                require(_read(self.path) == raw, "sources_changed")
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _safe(self.path.parent, directory=True)
                with personal_site.locked(self.path.with_suffix(".lock")):
                    require(_read(self.path) == raw, "sources_changed")
                    if raw != desired:
                        if raw is not None:
                            backup = self.path.with_suffix(".json.bak" if before["valid"]
                                                           else ".json.invalid.bak")
                            _read(backup)
                            personal_site._replace(backup, raw)
                            require(_read(backup) == raw, "sources_changed")
                        require(_read(self.path) == raw, "sources_changed")
                        personal_site._replace(self.path, desired)
                    require(_read(self.path) == desired, "sources_changed")
            except Blocked:
                raise
            except (OSError, ValueError, RuntimeError) as exc:
                raise Blocked("sources_access") from exc
            return after

        return dict(before=before, after=after), commit
