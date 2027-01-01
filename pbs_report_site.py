"""Read-only delivery of individually approved, redacted PBS publications."""
from dataclasses import asdict
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time

from pbs_release import BLOCK, Export, Origin, Release, digest, require
from personal_site import check_parents
from report_origin import fingerprint
from runtime_files import (EXTERNAL_RESOURCES, _checked, _read_member, pbs_frozen_names,
                           report_resource_paths, runtime_paths)
import report_index
import v62_request


LIMIT = 32 * 1024 * 1024
ACTIONS = {"reports": set(), "review-report": {"pin"}, "check-report": {"pin"},
           "report-block": {"pin", "file", "number"}}


def private(path, *, directory):
    check_parents(path)
    st = _checked(path, directory=directory)
    require(st.st_uid == os.geteuid() and not st.st_mode & 0o077 and
            (directory or st.st_nlink == 1), "Expected a private site entry")


def _clean(data, html):
    text = data.decode("utf8")
    if html:
        text = re.sub(r"<p>结果目录：[^<]*</p>", "", text)
    require(not re.search(r"(?i)(?:file://|/(?:home|public|scratch|users|data|tmp|work|mnt)/|"
                          r"[a-z]:\\|BEGIN [A-Z ]*PRIVATE KEY|Job Id:|(?:\d{1,3}\.){3}\d{1,3}:\d+)", text),
            "Review private fields on site")
    return text.encode("utf8")


class Projection:
    """Regenerate a bounded public subset before a byte can leave the site."""
    def __init__(self, export):
        require(export.scope == "derived", "No raw packages")
        self.export = export
        self.release = export.release
        idx = export.index
        pages = set(idx["pages"].values())
        links = [n for n in idx["attachments"] if n.endswith((".csv", ".svg"))]
        names = sorted(pages.union(links))
        require(len(names) <= 64 and sum(idx["files"][n]["size"] for n in names) <= LIMIT,
                "Large report needs site review")
        self.content, files = {}, {}
        for name in names:
            raw = b"".join(export.read(name, i) for i in range(len(idx["files"][name]["blocks"])))
            data = _clean(raw, name in pages)
            self.content[name] = data
            files[name] = dict(size=len(data), sha256=sha256(data).hexdigest(),
                               blocks=[sha256(data[i:i+BLOCK]).hexdigest() for i in range(0, len(data), BLOCK)])
        self.index = dict(idx, files=files, attachments=links,
                          excluded=idx["excluded"] + len(idx["files"]) - len(names))
        self.pin = fingerprint(self.index)

    def respond(self, action, request):
        require(request.keys() == ACTIONS[action] and request["pin"] == self.pin, "Changed export")
        self.export.check(final=True)
        if action == "review-report":
            return dict(pin=self.pin, index=self.index, release=asdict(self.release))
        if action == "check-report":
            return dict(pin=self.pin)
        name, i = request["file"], request["number"]
        require(type(name) is str and name in self.content and type(i) is int and
                0 <= i < len(self.index["files"][name]["blocks"]), "Unapproved block")
        block = self.content[name][i*BLOCK:(i+1)*BLOCK]
        return dict(pin=self.pin, data=base64.b64encode(block).decode("ascii"))


def _unique_fields(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate frozen field")
    return obj


def _frozen_records(project, files):
    names = pbs_frozen_names(project)
    require(isinstance(files, dict) and files.keys() == names, "Frozen file inventory changed")
    records = {}
    for name in sorted(names):
        raw = _read_member(project, name)
        require(raw and sha256(raw).hexdigest() == files[name]
                and _checked(project / name, directory=False).st_nlink == 1, "Frozen file changed: " + name)
        if name in ("pbs-freeze.json", "job.json", "程序版本SHA256.json"):
            records[name] = json.loads(raw, object_pairs_hook=_unique_fields)
    return records


def _check_workflow(project, recorded, receipt, owner, resources):
    # The lightweight report installation need not contain the scientific
    # runtime. Verify the project's own snapshot without importing any of it.
    names = runtime_paths(pbs=True) | {"config/cluster.json", "cluster_runtime.sh",
                                      *("resources/" + name for name in EXTERNAL_RESOURCES)}
    # The pre-V6.2 snapshot on af311d5e has a distinct, pinned file enumerator.
    # Keep checking the complete signed inventory and every recorded file.
    legacy = '577e6dfaeafaf7e04ee4732a2b779a62030f912dfddb9ac0bb666614d50ae72f'
    if isinstance(recorded, dict) and recorded.get('runtime_files.py') == legacy:
        require(receipt["kind"] in ("quick", "refine"), "V6.2 requires a complete V6.2 workflow")
        names = names - {'v62_protocol.py', 'v62_geometry.py', 'v62_proxy.py', 'v62_dft_funnel.py'}
    require(isinstance(recorded, dict) and recorded.keys() == {str(Path(n)) for n in names}
            and fingerprint(recorded) == receipt["workflow_sha256"]
            and recorded[str(Path("config/cluster.json"))] == owner["site"], "Different frozen workflow")
    expected = {name: recorded[str(Path(name))] for name in report_resource_paths() if name in names}
    require(resources == expected, "Published resources differ from frozen workflow")
    for name in sorted(names):
        raw = _read_member(project, "workflow/" + name)
        require(sha256(raw).hexdigest() == recorded[str(Path(name))],
                "Frozen workflow file changed: " + name)


def _check_freeze(project, owner, record, inputs, kind, cid):
    """Bind the publication to the independent wizard freeze before issuing any pin."""
    files = record["files"]
    records = _frozen_records(project, files)
    receipt = records["pbs-freeze.json"]
    job = records["job.json"]
    plan = record["plan"]
    require(record["version"] == 1 and receipt == record["receipt"]
            and receipt["owner"] == owner and receipt["project"] == project.name
            and plan["owner"]["project"] == str(project)
            and receipt["config_sha256"] == files["job.json"] and plan["settings"] == fingerprint(job)
            and receipt["candidates"] == 1 and receipt["scope"] == "structures", "Different frozen project")
    require(receipt["kind"] == kind, "Callback mode differs from freeze")
    modules = job["modules"]
    if kind in v62_request.MODES:
        from v62_protocol import MODEL_SHA256
        selected = v62_request.review(receipt["v62"])
        require(selected == receipt["v62"] and selected["mode"] == kind, "Different V6.2 review")
        v62_request.check_job(job, selected)
        expected = dict(protocol=job["protocol"], model_sha256=MODEL_SHA256, solvent=job["solvent"],
                        charge=0, multiplicity=1, methods=job["methods"], **job["v62"])
        require(all(record["scientific"].get(k) == v for k, v in expected.items()),
                "Different V6.2 preflight")
    else:
        require("v62" not in receipt and "v62" not in job, "Unexpected V6.2 review")
        expected = ("conformers", "gfn2_energy", [], 4) if kind == "quick" else ("nmr", "free_energy", ["NMR_fast"], 1)
        require((modules["base"], modules["conformer_weight"], job["methods"], job["max_conformers"]) == expected
                and not any(modules[k] for k in ("coupling", "ecd", "ann_pra", "dp5"))
                and job["sampling_engine"] == "crest_gfn2_quick" and job["opt_engine"] == "orca_b97_3c"
                and job["solvent"] == "chloroform" and job["sampling_solvation"] == "alpb"
                and job["opt_solvation"] == "none" and not job["openconf"]["enabled"]
                and job["gfn2_energy_window_kcal"] == 4.0 and job["shermo"]["T"] == 298.15
                and not job.get("allow_local_compute") and job.get("hbond_profile", "off") == "off"
                and job["charge"] == 0 and job["multiplicity"] == 1, "Unsupported wizard protocol")
    candidate, = job["candidates"]
    require(candidate["id"] == cid and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,23}", cid)
            and job["output"] == "过程文件", "Different candidate or output")
    name = Path(candidate["input"]).as_posix()
    sdf = f"inputs/{cid}.sdf"
    require(name in (sdf, f"inputs/{cid}.pdb"), "Unexpected candidate path")
    evidence = inputs["candidates"][cid]
    require(evidence["input_sha256"] == files[name], "Different candidate input")
    if name != sdf:
        require(evidence.get("sdf_sha256") == files[sdf], "Different reference SDF")
    else:
        require("sdf_sha256" not in evidence, "Unexpected reference SDF")
    # The publisher resolves these two paths. Compare all remaining settings unchanged.
    resolved = dict(job, output=str(project / job["output"]),
                    candidates=[dict(candidate, input=str(project / name))])
    require(fingerprint(inputs["config"]) == fingerprint(resolved), "Published configuration differs from freeze")
    _check_workflow(project, records["程序版本SHA256.json"], receipt, plan["owner"], inputs["resources"])


def inspect_project(project, owner, authorize):
    """Site-side review helper. No job creation and no mutation of the grant."""
    private(project, directory=True)
    require(not os.path.lexists(project / ".pbs-publishing"), "Incomplete project publication")
    require(re.fullmatch(r"p-[a-f0-9]{24}", project.name), "Not a wizard project")
    record = json.loads(_read_member(project, "preflight.json"), object_pairs_hook=_unique_fields)
    plan = record["plan"]
    proof = sha256(json.dumps(record, sort_keys=True, allow_nan=False,
                              separators=(",", ":")).encode()).hexdigest()
    require(plan["owner"]["user"] == owner and len(plan["groups"]) == 1, "Wrong subject")
    cid, = plan["groups"][0]
    pointer = json.loads(_read_member(project / "results", "latest.json"))
    manifest = report_index.verified(project / "results", pointer)
    sample, = manifest["samples"]
    inputs = manifest["inputs"]
    auto = json.loads(_read_member(project, "过程文件/automatic_postprocess.json"))
    kind = {"conformers_only": "quick", "prediction": "refine"}.get(auto["result"].get("status"))
    if kind == "refine" and record.get("receipt",{}).get("kind") in v62_request.MODES:
        kind = record["receipt"]["kind"]
    require(kind is not None, "Missing or unsupported callback status")
    require(auto["status"] == "complete" and auto["result"]["version"] == pointer["version"]
            and auto["result"]["input_sha256"] == pointer["input_sha256"]
            and auto["result"]["samples"] == manifest["samples"]
            and sample["status"] == "complete" and sample.get("paired") is False
            and list(inputs["candidates"]) == [cid], "Incomplete or mixed publication")
    plan_sample, = inputs["samples"]
    require(plan_sample["sample"] == sample["sample"] and plan_sample.get("paired") is False,
            "Missing unpaired sample evidence")
    try:
        _check_freeze(project, owner, record, inputs, kind, cid)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Missing frozen input or protocol evidence") from exc
    # Admission and terminal evidence are reviewed on site before pinning a release.
    # Keep identities, execution receipts and the absolute path out of the reply.
    origin = Origin(fingerprint(str(project.parent)), fingerprint(owner), fingerprint(project.name),
                    fingerprint(inputs["resources"]), inputs["candidates"][cid]["input_sha256"],
                    fingerprint(inputs["config"]), (cid,), (sample["sample"],))
    release = Release(origin, fingerprint([proof, kind, pointer]), **pointer)
    return proof, kind, Projection(Export(project, release, "derived", authorize=authorize))


class ReportDesk:
    def __init__(self, source, owner):
        self.base, self.owner = source.parent, owner

    def grant(self):
        private(self.base, directory=True)
        private(self.base / "pbs-reports.json", directory=False)
        g = json.loads(_read_member(self.base, "pbs-reports.json"))
        require(g.keys() == {"expires", "root", "entries", "recipient"} and
                g["recipient"] == self.owner and type(g["expires"]) is int and time.time() < g["expires"]
                and type(g["entries"]) is list and 1 <= len(g["entries"]) <= 32, "No active grant")
        root = Path(g["root"])
        require(root.is_absolute() and root.resolve(strict=True) == root, "Invalid projects root")
        private(root, directory=True)
        for row in g["entries"]:
            require(row.keys() == {"project", "pin", "proof", "mode"} and digest(row["pin"])
                    and digest(row["proof"]) and row["mode"] in ("quick", "refine", *v62_request.MODES)
                    and re.fullmatch(r"p-[0-9a-f]{24}", row["project"]), "Unapproved report")
        return g

    def handle(self, action, request):
        require(action in ACTIONS and type(request) is dict and request.keys() == ACTIONS[action],
                "Unregistered request")
        approved = self.grant()
        if action == "reports":
            return {"items": [{k: r[k] for k in ("pin", "proof", "mode")} for r in approved["entries"]]}
        row, = [r for r in approved["entries"] if request["pin"] == r["pin"]]
        project = Path(approved["root"]) / row["project"]
        proof, mode, report = inspect_project(project, self.owner,
                                              lambda _r, scope: scope == "derived" and self.grant() == approved)
        require((proof, mode) == (row["proof"], row["mode"]), "Wrong project")
        result = report.respond(action, request)
        require(self.grant() == approved, "Grant changed")
        return result
