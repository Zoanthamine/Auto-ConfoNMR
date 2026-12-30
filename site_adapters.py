"""Trusted profile, project and private state adapters for the desktop host."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import tempfile

import local_project
import personal_site
import portable_archive
from runtime_files import _checked, _read_member
from science_config import is_truthy_ch2_lock
import site_doctor
from site_probes import fingerprint
from studio_export import read_export


def sources(entries):
    if entries == ():
        return {}
    if not isinstance(entries, dict):
        raise ValueError("Expected registered ensemble aliases")
    for alias, entry in entries.items():
        personal_site._check_id(alias)
        if (not isinstance(entry, dict) or entry.keys() != {"path", "sha256"}
                or not isinstance(entry["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", entry["sha256"])):
            raise ValueError("Expected an ensemble path and independent SHA-256")
        personal_site._check_path("ensemble", entry["path"])
    return entries


class DesktopFiles:
    check_id = staticmethod(personal_site._check_id)
    fingerprint = staticmethod(fingerprint)

    def __init__(self, state):
        self.root = Path(state).absolute()
        self.check()

    def check(self):
        info = _checked(self.root, directory=True)
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("Use an owner-only state directory")

    @staticmethod
    def decode(raw):
        return json.loads(raw.decode("utf8"), object_pairs_hook=personal_site._unique_fields,
                          parse_constant=personal_site._invalid, parse_float=personal_site._invalid)

    @staticmethod
    def inputs(archive, *, strict_transfer):
        """Summarize validated v1 inputs without copying signal names or values into receipts."""
        files = portable_archive.read_zip(archive, strict_transfer=strict_transfer)
        manifest, assignments = read_export(files)
        rows = (manifest["experiment"] or {}).get("rows", [])
        nuclei = {"C": 0, "H": 0}
        with_j = 0
        for row in rows:
            nuclei[row["nucleus"]] += 1
            if row.get("j_hz") is not None and str(row["j_hz"]).strip():
                with_j += 1
        candidates = {c["id"]: dict(id=c["id"], assigned=0, grouped=0, locked=0)
                      for c in manifest["candidates"]}
        for row in assignments:
            item = candidates[row["candidate"]]
            item["assigned"] += 1
            item["grouped"] += int(";" in row["atoms"])
            item["locked"] += int(is_truthy_ch2_lock(row.get("ch2_lock")))
        review = dict(status="assigned" if assignments else "pending" if rows else "no_peaks",
                      nuclei=nuclei, with_j=with_j, assignments=len(assignments),
                      candidates=list(candidates.values()))
        return files, review

    def exists(self, name):
        return os.path.lexists(self.root / name)

    def read(self, name):
        return _read_member(self.root, name)

    def write(self, name, data):
        self.check()
        personal_site.write_record(self.root / name, data)

    def run_names(self, prefix):
        self.check()
        return (p.name for p in self.root.glob(prefix + "run-*.json"))

    def lock_run(self, name):
        self.check()
        return personal_site.locked((self.root / name).with_suffix(".lock"))

    def clear(self, name):
        (self.root / name).unlink(missing_ok=True)


@dataclass(frozen=True)
class ProfileRepair:
    """An explicit trusted-host change to the software list of one saved personal site."""
    load: object
    software: dict

    def _proposal(self):
        current = personal_site.validate_site(self.load())
        if current != personal_site.load_site(current["id"]):
            raise ValueError("The registered profile differs from the saved site")
        updated = personal_site.validate_site(dict(current, software=deepcopy(self.software)))
        previous = current["software"]
        changed = sorted(k for k in previous.keys() | updated["software"].keys()
                         if previous.get(k) != updated["software"].get(k))
        if not changed:
            raise ValueError("No profile change")
        return updated, dict(site=current["id"], operation="update_personal_tools", changed=changed,
                             before=fingerprint(current), after=fingerprint(updated))

    def preview(self):
        return self._proposal()[1]

    def apply(self, expected, *, confirmed=False):
        if confirmed is not True:
            raise PermissionError("Explicit profile confirmation required")
        updated, change = self._proposal()
        if change != expected:
            raise ValueError("Stale repair review")
        personal_site.save_site(updated, confirmed=True)


def _identity(profile):
    root = Path(profile["work_root"]).resolve(strict=True)
    info = root.stat()
    return fingerprint([profile, str(root), info.st_dev, info.st_ino, info.st_uid,
                        os.geteuid() if os.name == "posix" else None])


@dataclass(frozen=True)
class NativeSnapshot:
    load: object
    profile: dict
    files: dict
    identity: str

    def preview(self, **options):
        return local_project.preview(self.files, site=self.profile, **options)

    def freeze(self, project, *, before_publish, **options):
        def recheck():
            if _identity(self.load()) != self.identity:
                raise ValueError("Changed profile, principal or work root")
            before_publish()

        root = Path(self.profile["work_root"])
        return local_project.create(root / project, self.files, site=self.profile,
                                    before_publish=recheck, **options)


@dataclass(frozen=True)
class Native:
    load: object
    backend = "local"

    def discover(self, task):
        return site_doctor.inspect_task(self.load(), task)

    @contextmanager
    def snapshot(self, files):
        profile = deepcopy(self.load())
        yield NativeSnapshot(self.load, profile, files, _identity(profile))


def _binding(channel):
    # Existing host-injected, in-memory P10 doubles have no target information.
    # Real clients carry the complete immutable receiver identity.
    from wsl_protocol import Target
    if isinstance(channel.target, Target):
        return fingerprint([asdict(channel.target), channel.storage, str(channel.output), channel.start])
    return fingerprint(["host-adapter", id(channel)])


@dataclass(frozen=True)
class WslSnapshot:
    channel: object
    source: Path
    identity: str

    def preview(self, **options):
        return self.channel.preview(self.source, **options)["plan"]

    def freeze(self, project, *, before_publish, **options):
        if _binding(self.channel) != self.identity:
            raise ValueError("Changed receiver")
        before_publish()
        return self.channel.create(self.source, project=project, **options)["receipt"]


@dataclass(frozen=True)
class Wsl:
    channel: object
    backend = "wsl"
    identity: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "identity", _binding(self.channel))

    def _check(self):
        if _binding(self.channel) != self.identity:
            raise ValueError("Changed receiver")

    def discover(self, task):
        self._check()
        evidence = self.channel.discover(task)["observation"]
        self._check()
        return dict(evidence, fingerprint=fingerprint([self.identity, evidence["fingerprint"]]))

    @contextmanager
    def snapshot(self, files):
        # P10 accepts a directory. Materialize only validated P01 data names.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "inputs").mkdir()
            for name, text in files.items():
                with (root / name).open("xb") as stream:
                    stream.write(text.encode("utf8"))
            self._check()
            yield WslSnapshot(self.channel, root / portable_archive.MANIFEST, self.identity)
