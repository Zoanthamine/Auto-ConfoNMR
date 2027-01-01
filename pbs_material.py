"""Single, explicitly hydrogenated structure in. No runnable project in."""
from hashlib import sha256
from io import BytesIO
import json
import math
import zipfile

from rdkit import Chem, rdBase

from pbs_live_contract import LIMIT, MODES, V62
import v62_request
from portable_archive import MANIFEST, read_zip
from studio_export import STUDIO_EXPORT_FORMAT, build_options, read_export


MAX_IMPORT = 2 * 1024 * 1024


def molecule(data):
    if type(data) is not bytes or not 1 <= len(data) <= LIMIT or b"\0" in data or b"\r" in data:
        raise ValueError("Expected a single LF structure")
    text = data.decode("utf8")
    if (text.count("$$$$") != 1 or text.count("M  END") != 1
            or not text.rstrip().endswith("M  END\n$$$$")):
        raise ValueError("Use one SDF without property records")
    with rdBase.BlockLogs():
        mol = Chem.MolFromMolBlock(text.split("\n$$$$")[0], removeHs=False, strictParsing=True)
    if (mol is None or not 2 <= mol.GetNumAtoms() <= 256 or not mol.GetConformer().Is3D()
            or len(Chem.GetMolFrags(mol)) != 1 or Chem.GetFormalCharge(mol) != 0
            or any(a.GetNumRadicalElectrons() or a.GetTotalNumHs() or a.GetIsotope()
                   or a.GetAtomicNum() not in (1, 6, 7, 8, 9, 15, 16, 17, 35)
                   for a in mol.GetAtoms())):
        raise ValueError("Expected one neutral closed-shell 3D structure with explicit H")
    if not all(math.isfinite(v) and abs(v) < 10000 for p in mol.GetConformer().GetPositions() for v in p):
        raise ValueError("Invalid atomic coordinates")
    stereo = Chem.FindMolChiralCenters(mol, includeUnassigned=True)
    if any(label == "?" for _, label in stereo):
        raise ValueError("Specify stereochemistry")
    return mol


def material(raw):
    """Normalize line endings and extract only a reviewed SDF from Studio."""
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_IMPORT:
        raise ValueError("Invalid file size")
    if raw.startswith(b"PK"):
        files = read_zip(raw)
        manifest, _ = read_export(files)
        if len(manifest["candidates"]) != 1 or "sdf" not in manifest["candidates"][0]:
            raise ValueError("A single Studio SDF is required")
        raw = files[manifest["candidates"][0]["sdf"]].encode("utf8")
    data = raw.replace(b"\r\n", b"\n")
    return data, molecule(data).GetNumAtoms()


def describe(raw, candidate, mode, preset, *, solvent=None, n_dft=None, cores=8):
    if type(raw) is bytes and raw.lstrip().startswith(b"{"):
        cid, raw, plan = v62_request.decode(raw)
        requested = plan.pop("cores", cores)
        if cid != candidate or requested != cores or plan != v62_request.options(mode, solvent, n_dft):
            raise ValueError("Review the original plan or provide an SDF to change it")
    data, atoms = material(raw)
    spec = dict(candidate=candidate, mode=mode, preset=preset, atoms=atoms,
                size=len(data), sha256=sha256(data).hexdigest())
    if mode in V62:
        spec.update(v62_request.options(mode, solvent, n_dft, cores))
    elif solvent is not None or n_dft is not None or cores != 8:
        raise ValueError("Unexpected V6.2 choices")
    return spec, data


def bundle(spec, data):
    """Rebuild v1 metadata on the station. Never import user software or paths."""
    mol = molecule(data)
    mode, cid = spec["mode"], spec["candidate"]
    if mode not in MODES or mol.GetNumAtoms() != spec["atoms"] or sha256(data).hexdigest() != spec["sha256"]:
        raise ValueError("Recheck reviewed structure")
    quick = mode == "quick"
    opts = build_options(dict(task_preset="conformers_only" if quick else "economy_nmr",
                              modules={"conformer_weight": "gfn2_energy"} if quick else {},
                              budget_profile="ultra_rigid", cap=4 if quick else 1,
                              sampling_engine="crest_gfn2_quick", sampling_solvation="alpb",
                              openconf_enabled=False, solvent=spec["solvent"] if mode in V62 else "chloroform"))
    candidate = dict(id=cid, input=f"inputs/{cid}.pdb", sdf=f"inputs/{cid}.sdf")
    manifest = dict(format=STUDIO_EXPORT_FORMAT, version=1, candidates=[candidate],
                    experiment=None, **opts)
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(MANIFEST, json.dumps(manifest))
        z.writestr(candidate["input"], Chem.MolToPDBBlock(mol))
        z.writestr(candidate["sdf"], data)
    return out.getvalue()
