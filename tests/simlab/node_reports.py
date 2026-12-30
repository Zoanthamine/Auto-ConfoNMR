"""S04 synthetic publication and local transfer fixtures.

The simulated version store deliberately uses a private schema, never a
production approval or report receipt. File bytes and digests are real.
"""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from report_store import inventory
from runtime_files import _read_member
from .node_environment import CARDS, PREFIX
from .node_task import member


FILES = ("report.html", "table.csv", "raw.bin")
SCOPE = {"full": FILES, "derived": FILES[:2], "none": ()}
CASES = ("ok", "missing", "partial", "missing-result", "stale", "damaged",
         "wrong-sample", "untagged")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def select(root, version):
    staged = member(root, "pending", optional=True)
    with staged.open("x", encoding="ascii") as stream:
        stream.write(version)
    staged.replace(root / "selected")


def selected(root):
    return _read_member(root, "selected").decode("ascii")


def seed(root):
    if tuple(member(root).iterdir()):
        raise ValueError("Expected a fresh simulated report root")
    previous = root / "v1"
    previous.mkdir()
    (previous / "report.html").write_bytes(b"<p>synthetic v1 S</p>")
    select(root, "v1")
    return inventory(previous)


def prepare(root, results, fault):
    stage = root / "v2"
    stage.mkdir()
    files = (b"<p>synthetic v2 S</p><a href='table.csv'>table</a>",
             b"source,version,sample,candidate\nsynthetic,v2,S,A\nsynthetic,v2,S,B\n",
             encode(dict(source="synthetic", version="v2", results=results)))
    for name, data in zip(FILES, files, strict=True):
        (stage / name).write_bytes(data)
    manifest = dict(version="v2", source="synthetic", sample="S", scientific=False,
                    files=inventory(stage))
    if fault == "stale":
        manifest["version"] = "v1"
    elif fault == "wrong-sample":
        manifest["sample"] = "X"
    elif fault == "untagged":
        del manifest["source"]
    elif fault == "missing":
        (stage / "report.html").unlink()
    elif fault == "damaged":
        (stage / "table.csv").write_bytes(files[1].replace(b",B", b",C"))
    data = encode(manifest)
    (root / "manifest").write_bytes(data)
    return digest(data)


def verify(root, pin):
    """Return an explicit diagnosis without redirecting to an unpinned version."""
    data = _read_member(root, "manifest")
    if digest(data) != pin:
        return "manifest-changed"
    manifest = json.loads(data)
    if manifest["version"] != "v2":
        return "stale"
    if manifest["sample"] != "S":
        return "wrong-sample"
    if manifest.get("source") != "synthetic" or manifest.get("scientific") is not False:
        return "untagged"
    actual = inventory(root / "v2")
    if set(actual) != set(FILES):
        return "missing"
    if actual != manifest["files"]:
        return "damaged"
    return None


def publish(root, execution, results, fault):
    if fault not in CASES:
        raise ValueError("Unrecognized publication fixture")
    trace = execution.get("trace", [])
    if (execution.get("source") != "synthetic" or execution.get("job_id") != "1.pbs.test"
            or execution.get("ran") != ["A", "B"]
            or [event.get("event") for event in trace] != ["check", "worker", "worker", "finish"]
            or any(event.get("source") != "synthetic" for event in trace)
            or [event.get("candidate") for event in trace[1:3]] != ["A", "B"]
            or [event.get("failed") for event in trace[1:3]] != [False, fault == "partial"]
            or execution.get("results") != results):
        raise ValueError("Missing simulated execution evidence")
    results = dict(results)
    if fault == "missing-result":
        results.pop("B")
    expected = {cid: dict(source="synthetic", sample="S", candidate=cid, job=execution["job_id"])
                for cid in ("A", "B")}
    verified = results == expected and execution["exit_code"] == 0
    prior = seed(root)
    pin = prepare(root, results, fault)
    if not execution["queue_ended"]:
        reason = "running"
    elif not verified:
        reason = "failed" if execution["exit_code"] else "missing-result"
    else:
        reason = verify(root, pin)
    if not reason:
        select(root, "v2")
    manifest = json.loads(_read_member(root, "manifest"))
    return dict(queue_ended=execution["queue_ended"], verified=verified, reason=reason,
                accepted=execution["accepted"], ran=execution["ran"], version=selected(root),
                source="synthetic", scientific=False, manifest_source=manifest.get("source"),
                manifest_version=manifest["version"], pin=pin, readable=False,
                previous_intact=inventory(root / "v1") == prior, trace=execution["trace"])


def transfer(source, pin, fault):
    """Resume only from the pinned simulated version into a fresh local store."""
    if fault not in (*SCOPE, "revoked", "before-register", "resume", "same-size", "changed"):
        raise ValueError("Unrecognized transfer fixture")
    if fault == "none" and CARDS["no-export"].policy("retrieve") != "disabled":
        raise ValueError("Missing no-export policy")
    with TemporaryDirectory(prefix=PREFIX) as tmp:
        local = Path(tmp)
        prior = seed(local)
        stage = local / "v2"
        stage.mkdir()
        scope = SCOPE.get(fault, FILES)
        events = []
        manifest = json.loads(_read_member(source, "manifest"))
        expected = manifest["files"]
        attempts = []
        interrupted = fault in ("resume", "same-size", "changed")
        for attempt in range(2 if interrupted else 1):
            sent = []
            attempts.append(sent)
            reason = verify(source, pin)
            if reason or selected(source) != "v2":
                reason = reason or "version-changed"
                break
            if not scope:
                reason = "on-site"
                break
            events.append(dict(event="check", attempt=attempt, pin=pin, policy=list(scope)))
            for name in FILES:
                if name not in scope:
                    continue
                if inventory(stage).get(name) == expected[name]:
                    events.append(dict(event="reuse", name=name))
                    continue
                data = _read_member(source / "v2", name)
                if digest(data) != expected[name]["sha256"]:
                    reason = "changed"
                    break
                sent.append(name)
                if interrupted and attempt == 0 and name == FILES[-1]:
                    reason = "interrupted"
                    data = data[:len(data) // 2]
                partial = stage / (name + ".part")
                partial.write_bytes(data)
                if reason != "interrupted":
                    partial.replace(stage / name)
                events.append(dict(event="receive", name=name, bytes=len(data), sha256=digest(data)))
                if fault == "revoked":
                    scope = ()
                    reason = "revoked"
                    events.append(dict(event="revoke", after=name))
                    break
            if reason == "interrupted":
                events.append(dict(event="interrupt", version=selected(local), files=inventory(stage)))
                if fault == "same-size":
                    path = stage / "table.csv"
                    path.write_bytes(path.read_bytes().replace(b",B", b",X"))
                    events.append(dict(event="damage", file=inventory(stage)["table.csv"]))
                if fault == "changed":
                    member(source, "manifest").write_bytes(encode(dict(manifest, version="v3")))
                continue
            if reason:
                break
            if fault == "before-register":
                scope = ()
                events.append(dict(event="revoke", after="transfer"))
            if not scope:
                reason = "revoked"
            elif (verify(source, pin) or selected(source) != "v2"
                  or inventory(stage) != {key: expected[key] for key in scope}):
                reason = "changed"
            else:
                select(local, "v2")
                events.append(dict(event="register", version=selected(local)))
        actual = inventory(stage)
        allowed = {"revoked": FILES[:1]}.get(fault, SCOPE.get(fault, FILES))
        version = selected(local)
        return dict(version=version, reason=reason, allowed=list(allowed),
                    received=[name for name in FILES if name in actual], files=actual,
                    retry=attempts[1] if len(attempts) > 1 else [], events=events,
                    readable=version == "v2" and actual == {key: expected[key] for key in allowed},
                    previous_intact=inventory(local / "v1") == prior,
                    source="synthetic", scientific=False, pin=pin)
