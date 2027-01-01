"""Host-only upload and freeze. A registered private workspace is the transfer boundary.

No endpoint or operation is selected by a Studio archive. The desktop confirms a
digest of the *projected* data and target. Only that projection crosses the boundary.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

import cluster_config
import nmrflow
import v62_request
import project_console as pc
from portable_archive import MANIFEST, TABLES, read_zip
from runtime_files import _checked, _read_member, runtime_paths
from studio_export import build_options, read_export
from task_requirements import quick_conformers


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _digest(data):
    return sha256(data).hexdigest()


def _require(condition):
    if not condition:
        raise ValueError("The reviewed PBS input, target or frozen project has changed")


def _members(folder):
    _checked(folder, directory=True)
    for path in folder.iterdir():
        if path.is_dir():
            yield from _members(path)
        else:
            _require(_checked(path, directory=False).st_nlink == 1)
            yield path


def _projection(raw, scope):
    _require(scope in ("structures", "paired"))
    files = read_zip(raw)
    data, _ = read_export(files)
    options = build_options(data)
    # Reconstruct v1 metadata, dropping arbitrary keys, instructions and unused paths.
    candidates = [{k: c[k] for k in ("id", "input", "sdf") if k in c}
                  for c in data["candidates"]]
    manifest = dict(format=data["format"], version=1, candidates=candidates,
                    experiment=None, **options)
    result = {k: v for k, v in files.items() if k.startswith("inputs/")}
    if scope == "paired" and data["experiment"]:
        rows = [{k: row[k] for k in ("signal", "nucleus", "ppm", "ppm_text", "j_hz") if k in row}
                for row in data["experiment"]["rows"]]
        manifest["experiment"] = dict(input="experiment.csv", rows=rows)
        result["experiment.csv"] = files["experiment.csv"]
        if "assignments" in data:
            manifest["assignments"] = "assignments.csv"
            result["assignments.csv"] = files["assignments.csv"]
    result[MANIFEST] = _json(manifest).decode("utf-8")
    read_export(result)
    return manifest, {name: content.encode("utf-8") for name, content in sorted(result.items())}


@dataclass(frozen=True)
class Reservation:
    """The host pins the site file and queue decision outside the imported data."""
    config: Path
    site: str
    owner: str
    cores: int
    memory_gb: int
    maxcore: int
    argv: tuple

    def settings(self):
        _checked(self.config, directory=False)
        config = cluster_config.load_site(self.config)
        _require(self.site and self.owner and all(type(v) is int and v > 0
                                                  for v in (self.cores, self.memory_gb, self.maxcore)))
        _require(self.cores * self.maxcore * 100 < self.memory_gb * 1024 * 85)
        _require(tuple(cluster_config.scheduler_arguments(config, self.budget())) == self.argv)
        root = Path(config["projects_root"])
        _checked(root, directory=True)
        _require(root == root.resolve())
        return config

    def budget(self):
        return dict(cores=self.cores, memory_gb=self.memory_gb, orca_maxcore_mb=self.maxcore)


@dataclass(frozen=True)
class _AuthorizedFreeze:
    upload: object
    authorize: object

    def configuration(self, final):
        self.authorize()
        return self.upload.configuration(final)

    def budget(self):
        return self.upload.budget()

    @property
    def v62_options(self):
        return dict(N_dft=self.upload.v62["n_dft"]) if self.upload.v62 else None

    @property
    def private_reserved(self):
        return self.upload.private_reserved

    def seal(self, folder, final):
        self.upload.seal(folder, final)
        self.authorize()


class Upload:
    """Controlled transfer by content, with immutable files shared only within a private import."""
    def __init__(self, target, raw, scope="structures", *, private_reserved=False, v62=None):
        self.target = target
        self.private_reserved = private_reserved is True
        self.scope = scope
        self.manifest, self._files = _projection(raw, scope)
        self._inventory = {name: dict(bytes=len(body), sha256=_digest(body))
                           for name, body in self._files.items()}
        self.input_sha256 = _digest(_json(self._inventory))
        self.settings = target.settings()
        self._pin = _digest(_json(self.settings))
        self._identity = dict(site=target.site, owner=target.owner, config=self._pin,
                              budget=target.budget(), input=self.input_sha256, scope=scope)
        self.v62 = v62_request.review(v62) if v62 is not None else None
        if self.v62 is not None:
            _require(self.target.cores == self.v62.get("cores", 8) and scope == "structures" and len(self.manifest["candidates"]) == 1
                     and "sdf" in self.manifest["candidates"][0] and self.manifest["solvent"] == self.v62["solvent"]
                     and not quick_conformers(self.manifest["modules"]))
            self._identity["v62"] = dict(self.v62)
        self.request = _digest(_json(self._identity))
        self.root = Path(self.settings["projects_root"])
        self.project = self.root / ("p-" + self.request[:24])
        self.parts = self.root / (".upload-" + self.request[:24])
        self.sent = self.reused = 0

    def preview(self):
        return dict(request=self.request, site=self.target.site, owner=self.target.owner,
                    project=self.project.name, scope=self.scope, retention="private-until-removed",
                    candidates=[c["id"] for c in self.manifest["candidates"]],
                    source="studio-v1", files=json.loads(_json(self._inventory)),
                    bytes=sum(len(b) for b in self._files.values()), budget=self.budget(),
                    argv=list(self.target.argv))

    def budget(self):
        return self.target.budget()

    def configuration(self, final):
        current = self.target.settings()
        identity = dict(site=self.target.site, owner=self.target.owner, config=_digest(_json(current)),
                        budget=self.target.budget(), input=_digest(_json(self._inventory)), scope=self.scope)
        if self.v62 is not None:
            identity["v62"] = dict(self.v62)
        _require(_digest(_json(identity)) == self.request and identity == self._identity)
        _require(final == self.project == Path(current["projects_root"]) / ("p-" + self.request[:24]))
        _require(self.parts == self.project.parent / (".upload-" + self.request[:24]))
        return current

    def _transfer(self, name, body, send):
        _checked(self.parts, directory=True)
        digest = self._inventory[name]["sha256"]
        _require(_digest(body) == digest)
        path = self.parts / digest
        if os.path.lexists(path):
            _require(path.lstat().st_nlink == 1 and _read_member(self.parts, digest) == body)
            self.reused += len(body)
            return
        # A failed write cannot leave a partial file with a verified name.
        with tempfile.TemporaryDirectory(dir=self.parts) as tmp:
            part = Path(tmp) / "file"
            send(name, body, part)
            _require(part.lstat().st_nlink == 1 and _read_member(Path(tmp), "file") == body)
            _checked(self.parts, directory=True)
            os.link(part, path)
        self.sent += len(body)

    def freeze(self, confirmation, *, send=lambda name, data, path: path.write_bytes(data),
               authorize=lambda: None):
        _require(confirmation == self.request)
        authorize()
        self.configuration(self.project)
        self.sent = self.reused = 0
        if not os.path.lexists(self.project):
            self.parts.mkdir(mode=0o700, exist_ok=True)
            for name, body in self._files.items():
                authorize()
                self._transfer(name, body, send)
            authorize()
            with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                folder = Path(tmp)
                (folder / "inputs").mkdir()
                for name, entry in self._inventory.items():
                    blob = _read_member(self.parts, entry["sha256"])
                    _require(_digest(blob) == entry["sha256"])
                    (folder / name).write_bytes(blob)
                try:
                    authorize()
                    permit = _AuthorizedFreeze(self, authorize)
                    if self.v62 is None:
                        pc.prepare_from_export(self.project, folder / MANIFEST, _pbs_target=permit)
                    else:
                        item, = self.manifest["candidates"]
                        pc.prepare(self.project, [folder / item["sdf"]], pdb_companions=[folder / item["input"]],
                                   solvent=self.v62["solvent"], hbond_profile=v62_request.profile(self.v62["mode"]),
                                   v62=permit.v62_options, _pbs_target=permit)
                except FileExistsError:
                    if not os.path.lexists(self.project):
                        raise
        return self.verify()

    def _inspect(self, folder):
        config = self.configuration(self.project)
        wf = folder / "workflow"
        def read(name):
            _require(_checked(folder / name, directory=False).st_nlink == 1)
            return _read_member(folder, name)
        job = json.loads(read("job.json"))
        nmrflow.validate_config(job)
        _require(not job.get("allow_local_compute") and job["software"] == config["software"])
        _require(all(job[k] == v for k, v in self.budget().items()))
        _require([(c["id"], Path(c["input"]).as_posix()) for c in job["candidates"]] ==
                 [(c["id"], c.get("sdf", c["input"])) for c in self.manifest["candidates"]])
        quick = quick_conformers(self.manifest["modules"])
        _require(quick == quick_conformers(job["modules"]))
        if quick:
            _require(job["sampling_engine"] == "crest_gfn2_quick" and not job["openconf"]["enabled"])
        if self.v62 is not None:
            v62_request.check_job(job, self.v62)
        else:
            _require(job["sampling_engine"] == self.manifest["sampling_engine"])
        for key in ("charge", "multiplicity", "solvent"):
            _require(job[key] == self.manifest[key])
        for name, body in self._files.items():
            if name != MANIFEST:
                _require(read(name) == body)
        for name in TABLES:
            _require(os.path.lexists(folder / name) == (name in self._files))
        text = lambda name: read(name).decode("utf-8").replace("\r\n", "\n")
        _require(text("project.ini") == pc.settings_text(job))
        for name, spec in pc.entry_scripts(config["python"]):
            _require(text(name) == spec)
        _require(json.loads(read("workflow/config/cluster.json")) == config)
        _require(text("workflow/cluster_runtime.sh") == cluster_config.runtime_text(config))
        expected = {}
        for name in runtime_paths(pbs=True):
            original = _read_member(pc.ROOT, name)
            if name == "run_nmr.pbs":
                script = pc.render_pbs(original.decode("utf-8").replace("\r\n", "\n"), self.project)
                _require(text("workflow/" + name) == script)
            else:
                _require(_read_member(wf, name) == original)
            expected[str(Path(name))] = _digest(_read_member(wf, name))
        for name in cluster_config.EXTERNAL_RESOURCES:
            resource = _read_member(Path(config["resource_bundle"]), name)
            _require(_read_member(wf, "resources/" + name) == resource)
            expected[str(Path("resources") / name)] = _digest(resource)
        for name in ("cluster_runtime.sh", "config/cluster.json"):
            expected[str(Path(name))] = _digest(_read_member(wf, name))
        _require(json.loads(read("程序版本SHA256.json")) == expected)
        _require({str(p.relative_to(wf)) for p in _members(wf)} - {"submissions.tsv"} == expected.keys())
        _require({p.relative_to(folder).as_posix() for p in _members(folder / "inputs")} ==
                 {name for name in self._files if name.startswith("inputs/")})
        return dict(self._identity, project=self.project.name, request=self.request,
                    workflow_sha256=_digest(_json(expected)), config_sha256=_digest(read("job.json")),
                    kind=self.v62["mode"] if self.v62 else ("quick" if quick else "refine"), candidates=len(job["candidates"]))

    def seal(self, folder, final):
        _require(final == self.project)
        receipt = self._inspect(folder)
        with (folder / "pbs-freeze.json").open("xb") as out:
            out.write(_json(receipt))

    def verify(self):
        _checked(self.project, directory=True)
        _require(_checked(self.project / "pbs-freeze.json", directory=False).st_nlink == 1)
        receipt = self._inspect(self.project)
        _require(_read_member(self.project, "pbs-freeze.json") == _json(receipt))
        return receipt
