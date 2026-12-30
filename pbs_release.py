"""PBS publication at the trusted station. No job submission or chemistry here."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
import re

from personal_site import check_parents
from pbs_qstat import valid_job_id
from pbs_receipts import sync_directory
from report_origin import fingerprint, require_origin
import report_store
from runtime_files import _checked, _read_member


BLOCK = 256 * 1024


def require(test, message):
    if not test:
        raise ValueError(message)


def digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class Origin:
    """Expected identities from connection, freeze and project, never from the mirror."""
    site: str
    account: str
    project: str
    workflow_sha256: str
    input_sha256: str
    config_sha256: str
    candidates: tuple
    samples: tuple

    def __post_init__(self):
        for name in (self.site, self.account, self.project):
            require(isinstance(name, str) and name.strip() and name.isprintable(), "Missing PBS identity")
        require(all(map(digest, (self.workflow_sha256, self.input_sha256, self.config_sha256))),
                "Missing frozen digest")
        for names in (self.candidates, self.samples):
            require(isinstance(names, tuple) and names and
                    all(isinstance(v, str) and re.fullmatch(r"[\w-]+", v) for v in names) and
                    len({v.casefold() for v in names}) == len(names), "Ambiguous PBS members")

    @property
    def key(self):
        return fingerprint(asdict(self))


def completed(origin, snapshot):
    """Use the authenticated B34 projection, including its per-job exit evidence."""
    require(snapshot.get("offline") is False, "Need a current authenticated status")
    for name in ("site", "account", "project", "config_sha256"):
        require(snapshot.get(name) == getattr(origin, name), "Different PBS project or subject")
    jobs, requests, results = set(), set(), {}
    for batch in snapshot["batches"]:
        group = batch["candidates"]
        job = batch["job_id"]
        if batch["state"] in ("unsent", "rejected"):
            # A later confirmation may have covered this group. Never count it twice.
            require(job is None and not batch["results"] and not batch["artifacts"],
                    "Conflicting non-admission")
            continue
        request = batch["request"], batch["number"]
        terminal = batch["queue_state"], batch["exit_status"]
        require(batch["state"] == "accepted" and type(batch.get("exit_status")) is int and
                (terminal == ("finished", 0) or (terminal == ("cancelled", 271) and
                 "retryable" in batch["results"].values())) and
                digest(request[0]) and type(request[1]) is int and request[1] > 0 and
                request not in requests and valid_job_id(job) and job.lower() not in jobs,
                "Pending or conflicting PBS batch")
        require(group and len(group) == len(set(group)) and set(group) <= set(origin.candidates)
                and set(group) == batch["results"].keys()
                and batch["artifacts"].keys() == {cid for cid in group if batch["results"][cid] == "success"},
                "Incomplete candidate evidence")
        requests.add(request)
        jobs.add(job.lower())
        for candidate in group:
            if batch["results"][candidate] == "retryable" and candidate not in results:
                continue
            require(candidate not in results and batch["results"][candidate] == "success" and
                    digest(batch["artifacts"][candidate]), "Missing or conflicting candidate result")
            results[candidate] = dict(job=job, request=request, terminal=terminal,
                                      artifacts=batch["artifacts"][candidate])
    require(results.keys() == set(origin.candidates), "Incomplete PBS computation")
    return results


@dataclass(frozen=True)
class Release:
    origin: Origin
    execution: str
    version: str
    manifest_sha256: str
    input_sha256: str

    @property
    def pointer(self):
        return dict(version=self.version, manifest_sha256=self.manifest_sha256,
                    input_sha256=self.input_sha256)

    @property
    def key(self):
        return fingerprint(asdict(self))


def _pointer(results):
    check_parents(results)
    return json.loads(_read_member(results, "latest.json"))


def register(project, origin, snapshot, *, parameters_sha256, expected_inputs_sha256, callback):
    """Bind a verified P09 release to the expected request and current callback.

    parameters_sha256 pins the resolved configuration (distinct from job.json bytes).
    expected_inputs_sha256 is independently pinned before invoking the publisher.
    Callback and job evidence come from the trusted station, not a client archive.
    """
    evidence = completed(origin, snapshot)
    results = project / "results"
    pointer = _pointer(results)
    manifest = report_store.verified(results, pointer)
    release = Release(origin, fingerprint(evidence), **pointer)
    require(callback == dict(origin=origin.key, execution=release.execution, status="complete",
                             **pointer), "Missing or outdated publication callback")
    inputs = manifest["inputs"]
    require_origin(inputs, "pbs")
    require(fingerprint(inputs) == expected_inputs_sha256 and
            fingerprint(inputs["config"]) == parameters_sha256 and
            tuple(row["id"] for row in inputs["config"]["candidates"]) == origin.candidates and
            all(inputs["candidates"][cid]["artifacts"] == evidence[cid]["artifacts"]
                for cid in origin.candidates), "Different report inputs or parameters")
    require(tuple(row["sample"] for row in manifest["samples"]) == origin.samples and
            all(row["status"] == "complete" for row in manifest["samples"]), "Wrong PBS samples")
    batch = json.loads(_read_member(results / release.version, "batch.json"))
    require(batch == dict(run=release.version, status="complete", samples=manifest["samples"]),
            "Conflicting report index")
    require(_pointer(results) == pointer, "Concurrent publication")
    return release


@dataclass(frozen=True)
class Recovery:
    """The UI previews cost before creating an independent post-processing intent."""
    origin: str
    execution: str
    action: str
    location: str
    qsub: int
    revision: int


def recovery(origin, snapshot, action, location, *, revision=1):
    require(action in ("republish", "compare") and location in ("in-place", "queue"),
            "Post-processing not allowed")
    require(type(revision) is int and revision > 0, "Unverified revision")
    return Recovery(origin.key, fingerprint(completed(origin, snapshot)), action,
                    location, int(location == "queue"), revision)


def recover(plan, confirmed, station):
    """Claim once across windows. After a lost response only a station lookup is safe."""
    if confirmed != plan or not isinstance(plan, Recovery) or station.preview(plan.action) != plan:
        raise PermissionError("Review changed post-processing plan")
    intent = station.intents / ("post-" + fingerprint(asdict(plan)))
    check_parents(intent)
    with intent.open("xb") as stream:
        stream.write(json.dumps(asdict(plan), sort_keys=True).encode("utf8"))
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(intent.parent)
    if station.preview(plan.action) != plan:
        raise PermissionError("Post-processing authorization changed")
    return station.enqueue_postprocess(plan) if plan.qsub else station.publish_in_place(plan)


def safe_paths(names):
    """Same representation on both supported desktops; no aliases or alternate streams."""
    seen = {}
    for name in names:
        parts = name.split("/")
        for i, part in enumerate(parts):
            require(re.fullmatch(r"[\w.-]+", part) and not part.endswith(".") and
                    not re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", part),
                    "Unsupported report name")
            path = "/".join(parts[:i+1])
            key = path.casefold()
            kind = "file" if i == len(parts)-1 else "dir"
            require(key not in seen or (kind == "dir" and seen[key] == (path, kind)),
                    "Ambiguous report name")
            seen[key] = (path, kind)


def _open(root, name):
    path = root / name
    check_parents(path)
    stat = _checked(path, directory=False)
    require(stat.st_nlink == 1, "Linked report file")
    stream = path.open("rb")
    if not os.path.samestat(stat, os.fstat(stream.fileno())):
        stream.close()
        raise ValueError("Replaced report file")
    return stream


class Export:
    """Only a station can create a scoped, read-only export from a registered release."""
    def __init__(self, project, release, scope, *, authorize):
        self.release = release
        self.scope = scope
        self.authorize = authorize
        self.results = project / "results"
        self._approved = (release, scope, self.results)
        self.check()
        source = report_store.verified(self.results, release.pointer)
        require_origin(source["inputs"], "pbs")
        self.root = self.results / release.version
        pages = {s["sample"]: s["report"] for s in source["samples"]}
        private = {"model_experiment.csv", "model_assignments.csv", "ch2_experimental_peaks.csv",
                   "reproducibility_manifest.json"}
        links = sorted(name for name in source["attachments"].values()
                       if scope == "full" or name.split("/")[-1] not in private)
        names = set(pages.values()).union(links)
        if scope == "full":
            names = set(source["files"]) | {"manifest.json"}
        safe_paths(names)
        files = {}
        for name in sorted(names):
            self.check()
            total, checksum, blocks = 0, sha256(), []
            with _open(self.root, name) as stream:
                while part := stream.read(BLOCK):
                    checksum.update(part)
                    total += len(part)
                    blocks.append(sha256(part).hexdigest())
            item = dict(sha256=checksum.hexdigest(), size=total)
            if name == "manifest.json":
                require(item["sha256"] == release.manifest_sha256, "Changed source manifest")
            else:
                require(item == source["files"][name], "Changed report file")
            files[name] = dict(item, blocks=blocks)
        self.index = dict(schema=1, authority="pbs", release=release.key, version=release.version,
                          scope=scope, excluded=len(source["files"])+1-len(files),
                          pages=pages, attachments=links, files=files)
        self.pin = fingerprint(self.index)
        self._issued = self.pin
        self.check()

    def check(self, *, final=False):
        if (self._approved != (self.release, self.scope, self.results) or
                self.scope not in ("derived", "full") or self.authorize(self.release, self.scope) is not True):
            raise PermissionError("Report export not authorized")
        if hasattr(self, "_issued"):
            require(self._issued == self.pin == fingerprint(self.index) and
                    self.root == self.results / self.release.version and
                    self.index["release"] == self.release.key and self.index["scope"] == self.scope,
                    "Report authorization has changed")
        require(_pointer(self.results) == self.release.pointer, "Remote publication changed")
        if final:
            report_store.verified(self.results, self.release.pointer)
            require(_pointer(self.results) == self.release.pointer, "Remote publication changed")

    def read(self, name, number):
        self.check()
        require(fingerprint(self.index) == self.pin and name in self.index["files"],
                "Not in approved report")
        item = self.index["files"][name]
        require(type(number) is int and 0 <= number < len(item["blocks"]), "Invalid report range")
        with _open(self.root, name) as stream:
            stream.seek(number * BLOCK)
            data = stream.read(BLOCK)
        require(sha256(data).hexdigest() == item["blocks"][number], "Changed source block")
        return data
