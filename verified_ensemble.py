"""A host-pinned, complete GFN2 source. No filenames, settings or permissions from the source."""
import hashlib
import json
from pathlib import Path
import re

import nmrflow
from nmrflow import require
from evidence_files import _checked, _read_member, fingerprint
from project_inputs import MAX_ZIP_BYTES, validate_relative_path
import sampling
from task_requirements import quick_conformers
import v62_protocol


MANIFEST = "inputs/ensemble.json"
_FIELDS = {"version", "kind", "energy_model", "energy_unit", "charge", "multiplicity", "candidates"}
_CANDIDATE = {"id", "xyz", "sdf_sha256", "xyz_sha256", "gfn2_final_count", "records", "atom_map"}
_RECORD = {"id", "geometry_sha256", "electronic_energy_hartree"}
_COMMENT = re.compile(r"\s*Energy\s*=\s*" + nmrflow.NUMBER +
                      r"\s+(?:a\.u\.|Eh|Hartree)\s+#Cluster:\s*(?P<index>[1-9][0-9]*)\s*", re.I)


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load(path, sha256):
    """Only the local operator supplies the path and independent digest."""
    path = Path(path).absolute()
    require(_checked(path, directory=False).st_size <= MAX_ZIP_BYTES, "Oversized ensemble")
    text = _read_member(path.parent, path.name).decode("utf-8")
    result = dict(text=text, sha256=sha256)
    _parse(result)
    return result


def _fields(row, fields):
    require(isinstance(row, dict) and row.keys() == fields, "Missing or unexpected ensemble field")


def _unique_fields(pairs):
    values = dict(pairs)
    require(len(values) == len(pairs), "Duplicate field in ensemble")
    return values


def _parse(ensemble):
    _fields(ensemble, {"text", "sha256"})
    text = ensemble["text"]
    require(isinstance(text, str) and len(text.encode()) <= MAX_ZIP_BYTES
            and _sha(text) == ensemble["sha256"], "Changed ensemble digest or invalid size")
    data = json.loads(text, object_pairs_hook=_unique_fields)
    _fields(data, _FIELDS)
    for key, expected in (("version", 1), ("kind", "complete_gfn2"),
                          ("energy_model", "gfn2"), ("energy_unit", "hartree")):
        require(type(data[key]) is type(expected) and data[key] == expected, "Invalid ensemble " + key)
    require(isinstance(data["candidates"], list) and data["candidates"], "Missing ensemble candidates")
    seen = set()
    for row in data["candidates"]:
        _fields(row, _CANDIDATE)
        cid = row["id"]
        require(isinstance(cid, str) and re.fullmatch(r"[A-Za-z0-9_-]+", cid) and cid.casefold() not in seen,
                "Invalid ensemble candidate")
        validate_relative_path(f"inputs/{cid}.xyz")
        seen.add(cid.casefold())
        require(isinstance(row["xyz"], str) and _sha(row["xyz"]) == row["xyz_sha256"],
                f"{cid}: changed XYZ")
    return data


def extra_files(ensemble):
    """Derive every additional filename locally after checking the host's pin."""
    data = _parse(ensemble)
    return {MANIFEST: ensemble["text"], **{f'inputs/{r["id"]}.xyz': r["xyz"] for r in data["candidates"]}}


def _frames(row, sdf, charge):
    cid = row["id"]
    name = f"inputs/{cid}.sdf"
    require(isinstance(sdf, str) and _sha(sdf) == row["sdf_sha256"], f"{cid}: missing or changed SDF")
    blocks = nmrflow.xyz_blocks(row["xyz"])
    count, records = row["gfn2_final_count"], row["records"]
    require(type(count) is int and isinstance(records, list) and len(blocks) == count == len(records),
            f"{cid}: incomplete XYZ or record count")
    mapping = [dict(input_serial=i, calculation_atom=i, element=atom[0])
               for i, atom in enumerate(blocks[0][1], 1)]
    require(fingerprint(mapping) == fingerprint(row["atom_map"]), f"{cid}: atom map mismatch")
    for i, ((comment, geom), record) in enumerate(zip(blocks, records, strict=True), 1):
        _fields(record, _RECORD)
        match = _COMMENT.fullmatch(comment)
        require(match, f"{cid} frame {i}: explicit Hartree energy and cluster required")
        require(match["index"] == str(i) and record["id"] == f"c{i:04d}", f"{cid}: frame order at {i}")
        energy = nmrflow.ensemble_energy(comment)
        # CREST uses this exact sentinel for a failed optimization. Check the
        # full set here, before any window or cap can hide a failed frame.
        require(energy != 1.0, f"{cid} frame {i}: CREST failed-optimization placeholder (1.0 Eh)")
        require(type(record["electronic_energy_hartree"]) in (float, int)
                and record["electronic_energy_hartree"] == energy, f"{cid} frame {i}: energy mismatch")
        require(fingerprint(geom) == record["geometry_sha256"], f"{cid} frame {i}: geometry mismatch")

    ref = sampling.xyz_reference(sdf.encode(), Path(name), blocks[0][1], charge)
    _, bad = sampling._rdkit_chemistry_split(blocks, ref)
    require(not bad, f"{cid}: SDF connectivity/stereochemistry mismatch: {bad[:1]}")
    return dict(id=cid, input=f"inputs/{cid}.xyz", frames=count, records=records,
                sdf_sha256=row["sdf_sha256"], xyz_sha256=row["xyz_sha256"],
                atom_map_sha256=fingerprint(mapping))


def verify(ensemble, files, cfg):
    """Rebuild the public summary from the exact bytes, including all unselected frames."""
    require(not v62_protocol.enabled(cfg), "V6.2 requires a new sampling run")
    data = _parse(ensemble)
    require(not quick_conformers(cfg["modules"]), "A verified ensemble requires refinement")
    require(cfg.get("input_energy_model") == "gfn2", "Expected GFN2 input_energy_model")
    for key in ("charge", "multiplicity"):
        require(type(data[key]) is int and data[key] == cfg[key], "Different ensemble " + key)
    expected = [dict(id=row["id"], input=f'inputs/{row["id"]}.xyz') for row in data["candidates"]]
    require(cfg["candidates"] == expected, "Different ensemble candidate set or order")
    rows = [_frames(row, files.get(f'inputs/{row["id"]}.sdf'), cfg["charge"]) for row in data["candidates"]]
    return dict(kind="verified_ensemble", sha256=ensemble["sha256"], energy_model="gfn2",
                energy_unit="hartree", candidates=rows)
