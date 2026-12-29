"""Synthetic ordered XYZ data for provenance tests. The energies are invented."""
import hashlib
import json

from rdkit import Chem

import nmrflow
from portable_archive import read_zip
from site_probes import fingerprint
from studio_cases import case_zip


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def seal(data):
    text = json.dumps(data, allow_nan=False)
    return dict(text=text, sha256=digest(text))


def bundle():
    raw = case_zip("zero")
    files = read_zip(raw)
    candidates = []
    for cid in ("A", "B"):
        sdf = files[f"inputs/{cid}.sdf"]
        mol = Chem.MolFromMolBlock(sdf, removeHs=False)
        mapping = [dict(input_serial=i, calculation_atom=i, element=a.GetSymbol())
                   for i, a in enumerate(mol.GetAtoms(), 1)]
        records, xyz = [], ""
        for i in range(1, 9):
            energy = -17 + i / 10000
            geom = [[atom.GetSymbol(), *mol.GetConformer().GetAtomPosition(atom.GetIdx())]
                    for atom in mol.GetAtoms()]
            geom[0][1] = round(geom[0][1] + i / 1000, 5)
            xyz += nmrflow.xyz_text(geom, f"Energy = {energy:.8f} a.u. #Cluster: {i}")
            records.append(dict(id=f"c{i:04d}", geometry_sha256=fingerprint(geom),
                                electronic_energy_hartree=energy))
        candidates.append(dict(id=cid, sdf_sha256=digest(sdf), xyz_sha256=digest(xyz), xyz=xyz,
                               atom_map=mapping, gfn2_final_count=8, records=records))
    return raw, seal(dict(version=1, kind="complete_gfn2", energy_model="gfn2", energy_unit="hartree",
                          charge=0, multiplicity=1, candidates=candidates))
