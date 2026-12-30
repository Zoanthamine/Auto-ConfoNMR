"""Conformer limits, connectivity and stereochemistry checks shared with evidence readers."""
import math
from pathlib import Path

from science_runtime import require

DEFAULT_GFN2_MAX_FRAMES = 200


_COVALENT_RADII = {
    'H': 0.31, 'B': 0.84, 'C': 0.76, 'N': 0.71, 'O': 0.66, 'F': 0.57,
    'Si': 1.11, 'P': 1.07, 'S': 1.05, 'Cl': 1.02, 'Br': 1.20, 'I': 1.39,
}


def bonded_neighbors(geometry):
    """Return 1-based covalent adjacency map from a Cartesian geometry."""
    n = len(geometry)
    neighbors = {i: [] for i in range(1, n + 1)}
    for i in range(1, n + 1):
        el1, x1, y1, z1 = geometry[i - 1]
        r1 = _COVALENT_RADII.get(el1, 1.10)
        for j in range(i + 1, n + 1):
            el2, x2, y2, z2 = geometry[j - 1]
            r2 = _COVALENT_RADII.get(el2, 1.10)
            dist = math.sqrt((x1 - x2) ** 2 + (y1 - y2) ** 2 + (z1 - z2) ** 2)
            if 0.4 < dist <= (r1 + r2) * 1.25:
                neighbors[i].append(j)
                neighbors[j].append(i)
    return neighbors


def openconf_max_out(settings):
    value = settings.get('max_out', 50)
    require(type(value) is int and 1 <= value <= 50, 'openconf.max_out must be an integer in [1, 50]')
    return value


def sdf_reference(source):
    source = Path(source)
    if source.suffix.lower() == '.sdf':
        return source
    sibling = source.with_suffix('.sdf')
    return sibling if sibling.is_file() else None


def stereo_volume(geom, neighbors):
    a, b, c, d = [geom[i - 1][1:] for i in neighbors]
    x, y, z = [[p[j] - d[j] for j in range(3)] for p in (a, b, c)]
    return (
        x[0] * (y[1] * z[2] - y[2] * z[1])
        - x[1] * (y[0] * z[2] - y[2] * z[0])
        + x[2] * (y[0] * z[1] - y[1] * z[0])
    )


def pdb_stereocenters(source, geom):
    lines = source.read_text(encoding='utf-8', errors='replace').splitlines()
    atoms = [s for s in lines if s.startswith(('ATOM  ', 'HETATM'))]
    serial_map = {int(s[6:11]): i for i, s in enumerate(atoms, 1)}
    bonds = {i: set() for i in range(1, len(geom) + 1)}
    for line in lines:
        if line.startswith('CONECT'):
            ids = [int(line[i:i + 5]) for i in range(6, len(line), 5) if line[i:i + 5].strip()]
            for value in ids[1:]:
                a, b = serial_map[ids[0]], serial_map[value]
                bonds[a].add(b)
                bonds[b].add(a)
    reference = []
    for i, neighbors in bonds.items():
        # Conservative guard for tetrahedral carbon centers; identical-H centers
        # are excluded. This is not a full CIP assignment or graph-isomorphism test.
        if geom[i - 1][0] == 'C' and len(neighbors) == 4 and sum(geom[n - 1][0] == 'H' for n in neighbors) <= 1:
            colors = {j: geom[j - 1][0] for j in bonds if j != i}
            for _ in range(len(geom)):
                keys = {j: (colors[j], tuple(sorted(colors[k] for k in bonds[j] if k != i))) for j in colors}
                ranks = {k: str(n) for n, k in enumerate(sorted(set(keys.values())))}
                colors = {j: ranks[k] for j, k in keys.items()}
            if len({colors[j] for j in neighbors}) != 4:
                continue
            ns = sorted(neighbors)
            value = stereo_volume(geom, ns)
            require(abs(value) > .1, 'Nearly planar starting stereocenter ' + str(i))
            reference.append({'center': i, 'neighbors': ns, 'sign': 1 if value > 0 else -1})
    return reference


def _edges_from_geometry(geom, covalent_radii, bond_scale=1.25):
    """Infer covalent bond set from 3D coordinates using RDKit covalent radii."""
    edges = set()
    n = len(geom)
    coords = [item[1:] for item in geom]
    for i in range(n):
        xi, yi, zi = coords[i]
        ri = covalent_radii[i]
        for j in range(i + 1, n):
            dx = xi - coords[j][0]
            dy = yi - coords[j][1]
            dz = zi - coords[j][2]
            cutoff = (ri + covalent_radii[j]) * bond_scale
            if dx * dx + dy * dy + dz * dz <= cutoff * cutoff:
                edges.add((i, j))
    return edges


def _rdkit_chemistry_split(blocks, ref_info, bond_scale=1.25):
    """Split conformer blocks into chemistry-valid and rejected lists without raising."""
    from rdkit import Chem
    pt = Chem.GetPeriodicTable()
    ref_mol = ref_info['mol']
    ref_edges = ref_info['edges']
    ref_smiles = ref_info['smiles']
    radii = [pt.GetRcovalent(atom.GetAtomicNum()) for atom in ref_mol.GetAtoms()]
    symbols = [atom.GetSymbol() for atom in ref_mol.GetAtoms()]
    kept, rejected = [], []
    for index, (comment, geom) in enumerate(blocks, 1):
        if [item[0] for item in geom] != symbols:
            rejected.append({'block': index, 'reason': 'atom_order_or_element_changed'})
            continue
        actual_edges = _edges_from_geometry(geom, radii, bond_scale=bond_scale)
        if actual_edges != ref_edges:
            missing = sorted(ref_edges - actual_edges)
            extra = sorted(actual_edges - ref_edges)
            rejected.append({
                'block': index,
                'reason': 'connectivity_changed',
                'missing_bonds': len(missing),
                'extra_bonds': len(extra),
            })
            continue
        clone = Chem.Mol(ref_mol)
        clone.RemoveAllConformers()
        conf = Chem.Conformer(len(geom))
        for idx, (_, x, y, z) in enumerate(geom):
            conf.SetAtomPosition(idx, (float(x), float(y), float(z)))
        clone.AddConformer(conf, assignId=True)
        Chem.AssignStereochemistryFrom3D(clone, replaceExistingTags=True)
        Chem.AssignStereochemistry(clone, cleanIt=True, force=True)
        smiles = Chem.MolToSmiles(Chem.RemoveHs(clone), isomericSmiles=True)
        expected_tags = ref_info.get('atom_stereo', {})
        if smiles != ref_smiles or any(clone.GetAtomWithIdx(i).GetChiralTag() != tag
                                       for i, tag in expected_tags.items()):
            rejected.append({
                'block': index,
                'reason': 'stereochemistry_changed',
                'smiles': smiles,
            })
            continue
        kept.append((comment, geom))
    return kept, rejected


def filter_rdkit_chemistry(blocks, ref_info, bond_scale=1.25):
    """Enforce covalent connectivity and full stereochemical conservation via RDKit."""
    kept, rejected = _rdkit_chemistry_split(blocks, ref_info, bond_scale=bond_scale)
    require(kept, 'No conformers preserve the input connectivity and stereochemistry')
    return kept, rejected


def _stereochemistry_split(blocks, reference):
    """Split conformer blocks by tetrahedral stereo volume without raising."""
    kept, rejected = [], []
    for index, (comment, geom) in enumerate(blocks, 1):
        bad = [r['center'] for r in reference if stereo_volume(geom, r['neighbors']) * r['sign'] <= .1]
        if bad:
            rejected.append({'block': index, 'centers': bad})
        else:
            kept.append((comment, geom))
    return kept, rejected


def filter_stereochemistry(blocks, reference):
    kept, rejected = _stereochemistry_split(blocks, reference)
    require(kept, 'No conformers preserve the input stereochemistry')
    return kept, rejected
