"""Read-only import of a finished native quick project as data, never as code or permission."""
import hashlib
import json
from pathlib import Path
import re

from candidate_evidence import inspect_candidate
from candidate_identity import load_json
from evidence_files import _checked, _read_member, fingerprint
import nmrflow
from nmrflow import require
import project_freeze
from project_inputs import MAX_ZIP_BYTES
import verified_ensemble


def _sha(body):
    return hashlib.sha256(body).hexdigest()


def _candidate(root, cfg, item, files):
    cid = item["id"]
    require(isinstance(cid, str) and re.fullmatch(r"[A-Za-z0-9_-]+", cid)
            and item["input"] == f"inputs/{cid}.sdf", "Expected frozen SDF input")
    evidence = inspect_candidate(root, cid)
    require(evidence["weight_model"] == "gfn2_electronic_energy", "Expected completed quick sampling")
    folder = root / cfg["output"] / cid / "sampling"
    sdf = _read_member(root, item["input"])
    require(_checked(folder / "gfn2.xyz", directory=False).st_size <= MAX_ZIP_BYTES, "Oversized XYZ")
    raw = _read_member(folder, "gfn2.xyz")
    receipt = load_json(_read_member(folder, "receipt.json"))
    require(files[item["input"]] == _sha(sdf) == receipt["source_sha256"]
            and _sha(raw) == receipt["output_sha256"], "Changed sampling inputs or outputs")
    blocks = nmrflow.xyz_blocks(raw.decode())
    require(len(blocks) == evidence["ensemble_total"] == load_json(
        _read_member(folder, "sampling.json"))["gfn2_final_count"], "Incomplete GFN2 source")
    records, frames = [], []
    for i, (comment, geom) in enumerate(blocks, 1):
        energy = nmrflow.ensemble_energy(comment)
        # Keep all coordinate values at round-trip precision, including frames
        # outside the subsequent refinement window.
        frames.append(f"{len(geom)}\nEnergy = {energy} a.u. #Cluster: {i}\n")
        frames.extend(" ".join(map(str, atom)) + "\n" for atom in geom)
        records.append(dict(id=f"c{i:04d}", electronic_energy_hartree=energy,
                            geometry_sha256=fingerprint(geom)))
    xyz = "".join(frames)
    row = dict(id=cid, sdf_sha256=_sha(sdf), xyz_sha256=_sha(xyz.encode()), xyz=xyz,
               atom_map=load_json(_read_member(folder, "atom_map.json")),
               gfn2_final_count=len(records), records=records)
    verified_ensemble._frames(row, sdf.decode(), cfg["charge"])
    return row


def read(path):
    """Rebuild the pinned set from original evidence on preview and again on consent."""
    path = Path(path).absolute()
    require(path.name == "job.json", "Select the original job.json")
    root = path.parent
    _checked(root, directory=True)
    receipt = project_freeze._read_record(root, "local-freeze.json", "freeze_id")
    plan = project_freeze._read_record(root, "plan.json", "plan_id")
    raw = _read_member(root, "job.json")
    cfg = load_json(raw)
    require(receipt["schema_version"] == 1 and receipt["backend"] == "local"
            and receipt["root"] == str(root.resolve(strict=True))
            and receipt["plan_id"] == plan["plan_id"]
            and receipt["files"]["job.json"] == _sha(raw)
            and receipt["files"] == project_freeze._inventory(root), "Changed quick freeze")
    require(cfg["output"] in ("过程文件", "work") and plan["source"]["kind"] == "new_sampling"
            and cfg["candidates"] == plan["config"]["candidates"], "Changed quick plan")
    rows = [_candidate(root, cfg, item, receipt["files"]) for item in cfg["candidates"]]
    data = dict(version=1, kind="complete_gfn2", energy_model="gfn2", energy_unit="hartree",
                charge=cfg["charge"], multiplicity=cfg["multiplicity"], candidates=rows)
    text = json.dumps(data, sort_keys=True, allow_nan=False)
    source = dict(text=text, sha256=_sha(text.encode()))
    verified_ensemble._parse(source)
    return source, receipt["freeze_id"]


def register(path, source, freeze, state):
    """Only materialize confirmed data in the host's private directory. No project writes."""
    require(read(path) == (source, freeze), "Changed quick source")
    dest = state / ("gfn2-" + source["sha256"] + ".json")
    try:
        with dest.open("xb") as stream:
            stream.write(source["text"].encode())
    except FileExistsError:
        pass
    verified_ensemble.load(dest, source["sha256"])
    return dest
