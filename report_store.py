"""A report is committed by one pointer replacement under the V5 publication lock."""
from contextlib import contextmanager, ExitStack
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from project_files import atomic_text, publish_directory
from report_origin import encoded, fingerprint
from evidence_files import _checked, _read_member
from report_index import _attachments, download_links, inventory, latest, verified


def check_historical_snapshot(project):
    """Positive PBS markers from the old snapshot. Never import its workflow."""
    recorded = json.loads(_read_member(project, "程序版本SHA256.json"))
    for name in ("nmrflow.py", "run_nmr.pbs"):
        data = _read_member(project / "workflow", name)
        if not data or not isinstance(recorded, dict) or recorded.get(name) != hashlib.sha256(data).hexdigest():
            raise ValueError("Missing or changed historical PBS snapshot")


@contextmanager
def publication_lock(output, candidates, *, complete, reclaim):
    """Only acquire gates on publication. Opening and transferring versions never reach a worker."""
    from workflow_lock import GateBusy, postprocess_lock
    deadline = time.monotonic() + 30
    with ExitStack() as locks:
        while True:
            try:
                handles = locks.enter_context(postprocess_lock(output, candidates, complete=complete, reclaim=reclaim))
                break
            except GateBusy:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.1)
        # Never retry renderer errors.
        yield handles


def _commit(results, snapshot, render):
    inputs = snapshot()
    key = fingerprint(inputs)
    try:
        prior = latest(results.parent)
    except (OSError, ValueError, TypeError, KeyError):
        prior = None
    if prior and prior["input_sha256"] == key:
        if fingerprint(snapshot()) != key:
            raise ValueError("Report inputs changed before reuse")
        if latest(results.parent) != prior:
            raise ValueError("Published report changed before reuse")
        return prior

    version = "release_" + uuid4().hex
    final = results / version
    with TemporaryDirectory(dir=results, prefix=".publishing-") as tmp:
        stage = Path(tmp) / version
        stage.mkdir()
        samples, reviewed = render(stage, final, inputs["samples"])
        files = inventory(stage)
        if files != {**reviewed, "batch.json": files["batch.json"]}:
            raise ValueError("Report changed after validation")
        attachments = _attachments(stage, samples, files, inputs["candidates"])
        manifest = dict(schema=1, version=version, input_sha256=key, inputs=inputs,
                        samples=samples, files=files, attachments=attachments)
        raw = (encoded(manifest) + "\n").encode("utf-8")
        (stage / "manifest.json").write_bytes(raw)
        pointer = dict(version=version, input_sha256=key, manifest_sha256=hashlib.sha256(raw).hexdigest())
        # A moved directory without a pointer is deliberately invisible to readers.
        if fingerprint(snapshot()) != key:
            raise ValueError("Report inputs changed during publication")
        publish_directory(stage, final)
        verified(results, pointer)
        atomic_text(results / "latest.json", encoded(pointer) + "\n")
    return manifest


def publish(project, snapshot, render):
    """Caller holds all candidate gates and the post gate. Status is advisory only."""
    results = project / "results"
    results.mkdir(exist_ok=True)
    _checked(results, directory=True)
    status = results / "publication_status.json"
    atomic_text(status, encoded(dict(state="exporting")) + "\n")
    try:
        manifest = _commit(results, snapshot, render)
    except Exception as exc:
        try:
            atomic_text(status, encoded(dict(state="retry_required", error=str(exc))) + "\n")
        except OSError:
            pass  # Preserve the original error, including a full destination volume.
        raise
    try:
        atomic_text(status, encoded(dict(state="published", version=manifest["version"])) + "\n")
    except OSError:
        pass  # The pointer has already committed.
    return manifest
