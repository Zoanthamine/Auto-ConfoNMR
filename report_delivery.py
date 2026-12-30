"""Desktop adapters for a private version repository and a separately bound transfer."""
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Callable, Protocol

from managed_contract import require
import report_index
from studio_reports import RegisteredReport


class Transfer(Protocol):
    def manifest(self) -> dict: ...
    def transfer(self, version, *, guard: Callable[[], None], expected: dict) -> dict: ...


@dataclass(frozen=True)
class Versions:
    """The host owns the root. The application can select only a release and sample."""
    root: Path
    check: Callable[[], None]

    def latest(self):
        self.check()
        if not os.path.lexists(self.root / "results/latest.json"):
            return None
        return report_index.latest(self.root)

    def open(self, sample, *, version, freeze_id, digest):
        self.check()
        return RegisteredReport(self.root, sample, version=version, authority="managed",
                                freeze_id=freeze_id, digest=digest)


@dataclass(frozen=True)
class Ports:
    versions: Versions
    transfer: Transfer | None = None


def native(load, project, freeze_id):
    from local_project import _read_record
    from project_config_reader import LOCAL_RECEIPT
    profile = load()
    root = Path(profile["work_root"]) / project

    def check():
        site = load()
        record = _read_record(root, LOCAL_RECEIPT, "freeze_id")
        require(record["schema_version"] == 1 and record["backend"] == "local"
                and record["site"] == site["id"] == profile["id"]
                and record["root"] == str(root) == str(Path(site["work_root"]) / project)
                and record["freeze_id"] == freeze_id, "conflict")

    return Ports(Versions(root, check))
