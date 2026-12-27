"""Stereochemistry inspection and diastereomer enumeration for the web studio.

Nothing in this module changes the calculation engine: it only reads a structure,
draws it with 1-based atom numbers, flips selected stereocentres and E/Z bonds, and
returns PDB and SDF geometries in the atom order used by the drawing.
"""

from __future__ import annotations

import csv
import io
import math
import json
import re
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

try:  # pragma: no cover - exercised through the callers
    from rdkit import Chem
    from rdkit.Chem import AllChem, rdCIPLabeler, rdDepictor, rdMolDescriptors
    from rdkit.Chem.Draw import rdMolDraw2D
    from rdkit.Chem import rdDetermineBonds
    RDKIT_ERROR = None
except Exception as exc:  # pragma: no cover
    Chem = AllChem = rdCIPLabeler = rdDepictor = rdMolDescriptors = rdMolDraw2D = rdDetermineBonds = None
    RDKIT_ERROR = str(exc)

MAX_STRUCTURE_BYTES = 256*1024
MAX_STRUCTURE_ATOMS = 512


def require_rdkit():
    if Chem is None:
        raise RuntimeError('stereo_enum 需要 RDKit：'+str(RDKIT_ERROR))


# --------------------------------------------------------------------------- input
def _looks_like_block(text):
    lines = text.splitlines()
    return (bool(_pdb_atoms(text)) or any(line.strip() == 'M  END' for line in lines)
            or (len(lines) > 3 and lines[3].rstrip().endswith(('V2000', 'V3000'))))


def _pdb_atoms(text):
    return [line for line in text.splitlines() if line.startswith(('ATOM  ', 'HETATM'))]


def _mol_from_block(text, fmt):
    fmt = (fmt or '').lower()
    if fmt == 'pdb' or _pdb_atoms(text):
        mol = Chem.MolFromPDBBlock(text, removeHs=False, sanitize=False)
        if mol is not None:
            try:
                rdDetermineBonds.DetermineBonds(mol, charge=Chem.GetFormalCharge(mol))
            except Exception:
                try:
                    rdDetermineBonds.DetermineConnectivity(mol)
                except Exception:
                    pass
            Chem.SanitizeMol(mol, Chem.SanitizeFlags.SANITIZE_ALL ^ Chem.SanitizeFlags.SANITIZE_PROPERTIES)
        return mol
    if fmt in ('sdf', 'mol') or 'M  END' in text:
        block = text.partition('\n$$$$')[0]
        return Chem.MolFromMolBlock(block, removeHs=False, sanitize=True)
    raise ValueError('无法识别的结构格式：'+fmt)


def load_structure(mol_input, fmt='smiles', *, allow_file_path=False):
    """Return an H-explicit RDKit molecule whose atom order defines 1-based indices."""
    require_rdkit()
    if not isinstance(mol_input, (str, Path)):
        raise ValueError('结构必须为文本')
    text = str(mol_input)
    if not text.strip():
        raise ValueError('结构输入为空')
    if allow_file_path and '\n' not in text:
        path = Path(text.strip()).expanduser()
        if path.is_file():
            if path.stat().st_size > MAX_STRUCTURE_BYTES:
                raise ValueError('结构输入过大')
            text = path.read_text(encoding='utf-8', errors='replace')
            suffix = path.suffix.lower().lstrip('.')
            fmt = {'smi': 'smiles', 'mol': 'mol', 'sdf': 'sdf', 'pdb': 'pdb'}.get(suffix, fmt)
    if len(text.encode('utf-8')) > MAX_STRUCTURE_BYTES:
        raise ValueError('结构输入过大')
    as_block = '\n' in text and ((fmt or '').lower() in ('mol', 'sdf', 'pdb') or _looks_like_block(text))
    if as_block:
        mol = _mol_from_block(text, fmt)
        if mol is None:
            raise ValueError('结构块无法解析')
    else:
        mol = Chem.MolFromSmiles(text.strip())
        if mol is None:
            raise ValueError('SMILES 无法解析：'+text[:60])
    if mol.GetNumAtoms() > MAX_STRUCTURE_ATOMS:
        raise ValueError('结构原子数超出上限')
    mol = Chem.AddHs(mol, addCoords=mol.GetNumConformers() > 0)
    if mol.GetNumAtoms() > MAX_STRUCTURE_ATOMS:
        raise ValueError('结构原子数超出上限')
    return mol


# ------------------------------------------------------------------------ drawing
def _ch_correspondence(mol):
    """Map heavy atoms to attached 1-based H indices (both for CH2, 1 representative for CH3)."""
    chiral_set = {atom for atom, _ in Chem.FindMolChiralCenters(
        mol, includeUnassigned=True, useLegacyImplementation=False)}
    table = []
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() <= 1:
            continue
        orig = atom.GetIdx()+1
        sym = atom.GetSymbol()
        hs = sorted(n.GetIdx()+1 for n in atom.GetNeighbors() if n.GetAtomicNum() == 1)
        merged = False
        if not hs:
            kind = '季碳/无氢' if sym == 'C' else sym
            display_h, rep_h = '–', None
        elif len(hs) == 1:
            kind = 'CH' if sym == 'C' else sym+'H'
            display_h, rep_h = 'H{}'.format(hs[0]), hs[0]
        elif len(hs) == 2:
            kind = 'CH₂' if sym == 'C' else sym+'H₂'
            display_h, rep_h = 'H{}, H{}'.format(hs[0], hs[1]), hs[0]
        else:
            kind = 'CH₃' if sym == 'C' else '{}H{}'.format(sym, len(hs))
            display_h, rep_h = 'H{} ({}H兼并)'.format(hs[0], len(hs)), hs[0]
            merged = True
        table.append({
            'orig': orig, 'symbol': sym, 'kind': kind, 'hs': hs,
            'display_h': display_h, 'rep_h': rep_h, 'merged': merged,
            'is_chiral': (orig-1) in chiral_set,
        })
    return table


def _strip_keeping_stereo_hs(work):
    stereo_parents = {idx for idx, _ in Chem.FindMolChiralCenters(
        work, includeUnassigned=True, useLegacyImplementation=False)}
    for bond in work.GetBonds():
        if bond.GetBondType() == Chem.BondType.DOUBLE and 'STEREO' in str(bond.GetStereo()).upper():
            stereo_parents.add(bond.GetBeginAtomIdx())
            stereo_parents.add(bond.GetEndAtomIdx())
    sentinel = 9999
    prev_maps = {}
    for atom in work.GetAtoms():
        if atom.GetAtomicNum() == 1:
            nbrs = [n.GetIdx() for n in atom.GetNeighbors()]
            if len(nbrs) == 1 and nbrs[0] in stereo_parents:
                prev_maps[atom.GetIntProp('_orig_idx')] = atom.GetAtomMapNum()
                atom.SetAtomMapNum(sentinel)
    params = Chem.RemoveHsParameters()
    params.removeMapped = False
    depict = Chem.RemoveHs(work, params)
    for atom in depict.GetAtoms():
        if atom.GetAtomMapNum() == sentinel:
            atom.SetAtomMapNum(prev_maps.get(atom.GetIntProp('_orig_idx'), 0))
    return depict


def _draw(mol, width=560, height=400, show_h_numbers=False, show_ch_notes=False, highlight_atoms=None,
          highlight_color=(0.23, 0.36, 0.86, 0.24), template_2d=None):
    require_rdkit()
    work = Chem.Mol(mol)
    for atom in work.GetAtoms():
        atom.SetIntProp('_orig_idx', atom.GetIdx() + 1)
    ch_map = {item['orig']: item for item in _ch_correspondence(work)} if show_ch_notes and not show_h_numbers else {}
    if show_h_numbers:
        depict = work
    elif show_ch_notes:
        depict = _strip_keeping_stereo_hs(work)
    else:
        depict = Chem.RemoveHs(work)
    depict.RemoveAllConformers()
    rdDepictor.SetPreferCoordGen(True)
    if template_2d is not None:
        try:
            rdDepictor.GenerateDepictionMatching2DStructure(depict, template_2d)
        except Exception:
            rdDepictor.Compute2DCoords(depict)
    else:
        rdDepictor.Compute2DCoords(depict)
    kept_h = {atom.GetIntProp('_orig_idx') for atom in depict.GetAtoms() if atom.GetAtomicNum() == 1}
    hl_set = set(highlight_atoms or [])
    hl_ids, hl_colors = [], {}
    for atom in depict.GetAtoms():
        orig = atom.GetIntProp('_orig_idx')
        if show_ch_notes and not show_h_numbers:
            if orig in kept_h:
                atom.SetProp('atomNote', 'H{}'.format(orig))
            else:
                hs = (ch_map.get(orig) or {}).get('hs') or []
                if len(hs) == 2:
                    atom.SetProp('atomNote', '{}/H{},{}'.format(orig, hs[0], hs[1]))
                elif len(hs) >= 3:
                    atom.SetProp('atomNote', '{}/H{}'.format(orig, hs[0]))
                elif len(hs) == 1 and hs[0] not in kept_h:
                    atom.SetProp('atomNote', '{}/H{}'.format(orig, hs[0]))
                else:
                    atom.SetProp('atomNote', str(orig))
        else:
            atom.SetProp('atomNote', str(orig))
        if orig in hl_set:
            idx = atom.GetIdx()
            hl_ids.append(idx)
            hl_colors[idx] = highlight_color
    drawer = rdMolDraw2D.MolDraw2DSVG(int(width), int(height))
    options = drawer.drawOptions()
    options.addAtomIndices = False
    if show_ch_notes and not show_h_numbers:
        options.annotationFontScale = 0.54
        options.padding = 0.14
    else:
        options.annotationFontScale = 0.68 if width >= 400 else 0.60
    options.bondLineWidth = 2.0
    if hasattr(options, 'fixedBondLength') and not (show_ch_notes and not show_h_numbers):
        options.fixedBondLength = 30.0 if width >= 400 else 22.0
    if hl_ids:
        rdMolDraw2D.PrepareAndDrawMolecule(drawer, depict, highlightAtoms=hl_ids, highlightAtomColors=hl_colors)
    else:
        rdMolDraw2D.PrepareAndDrawMolecule(drawer, depict)
    drawer.FinishDrawing()
    return drawer.GetDrawingText()


def _parse_svg(svg):
    match = re.search(r'width=[\'"](\d+)\s*px[\'"].*?height=[\'"](\d+)\s*px[\'"]', svg, re.S)
    if not match:
        return svg, 560, 400
    return svg, int(match.group(1)), int(match.group(2))


# ------------------------------------------------------------------ stereocentres
def _ring_membership(mol):
    rings = mol.GetRingInfo().AtomRings()
    return rings


def _is_bridgehead(mol, index, rings):
    own = [ring for ring in rings if index in ring]
    if len(own) < 2:
        return False
    shared = 0
    for i, first in enumerate(own):
        for second in own[i+1:]:
            if len(set(first) & set(second)) > 1:
                shared += 1
    return shared > 0


def stereocentres(mol):
    require_rdkit()
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    rings = _ring_membership(mol)
    centers = []
    for atom, tag in Chem.FindMolChiralCenters(mol, includeUnassigned=True, useLegacyImplementation=False):
        cip = tag if tag in ('R', 'S') else 'unassigned'
        in_ring = any(atom in ring for ring in rings)
        centers.append({'index': atom+1, 'rdkit_index': atom, 'cip': cip, 'in_ring': bool(in_ring),
                        'is_bridgehead': bool(_is_bridgehead(mol, atom, rings))})
    return centers


def _bond_ligands(bond):
    a, b = bond.GetBeginAtom(), bond.GetEndAtom()
    return tuple([n.GetIdx() for n in end.GetNeighbors() if n.GetIdx() != other.GetIdx()]
                 for end, other in ((a, b), (b, a)))


def _ez_labels(mol):
    bonds = [bond for bond in mol.GetBonds() if bond.GetBondType() == Chem.BondType.DOUBLE
             and len(bond.GetStereoAtoms()) == 2
             and bond.GetStereo() in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ,
                                      Chem.BondStereo.STEREOCIS, Chem.BondStereo.STEREOTRANS)]
    if not bonds:
        return {}
    for bond in bonds:
        if bond.HasProp('_CIPCode'):
            bond.ClearProp('_CIPCode')
    rdCIPLabeler.AssignCIPLabels(mol, atomsToLabel=[], bondsToLabel=[b.GetIdx() for b in bonds])
    return {bond.GetIdx(): bond.GetProp('_CIPCode') for bond in bonds
            if bond.HasProp('_CIPCode') and bond.GetProp('_CIPCode') in ('E', 'Z')}


def double_bonds(mol):
    """Describe each double bond and whether both E/Z geometries can be requested."""
    require_rdkit()
    work = Chem.AddHs(mol)
    rings = work.GetRingInfo()
    ranks = Chem.CanonicalRankAtoms(work, breakTies=False, includeAtomMaps=False)
    potential = {item.centeredOn for item in Chem.FindPotentialStereo(work)
                 if item.type == Chem.StereoType.Bond_Double}
    labels = _ez_labels(work)
    result = []
    for bond in work.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE:
            continue
        idx = bond.GetIdx()
        ring_size = rings.MinBondRingSize(idx) or None
        distinct_ligands = all(len(side) == 2 and ranks[side[0]] != ranks[side[1]]
                               for side in _bond_ligands(bond))
        result.append({'atoms': sorted((bond.GetBeginAtomIdx()+1, bond.GetEndAtomIdx()+1)),
                       'bond_idx': idx, 'stereo': labels.get(idx, 'unassigned'),
                       'in_ring': ring_size is not None, 'ring_size': ring_size,
                       'is_stereogenic': idx in potential and distinct_ligands
                       and (ring_size is None or ring_size >= 8)})
    return result


def _topology_smiles(mol):
    work = Chem.RemoveHs(mol)
    Chem.RemoveStereochemistry(work)
    for atom in work.GetAtoms():
        atom.SetAtomMapNum(0)
    return Chem.MolToSmiles(work)


def inspect_structure(mol_input, fmt='smiles', show_h_numbers=False, show_ch_notes=False, *, allow_file_path=False):
    """Describe a structure: formula, 2D numbered SVG, C/H mapping table, chiral centres and E/Z bonds."""
    require_rdkit()
    mol = load_structure(mol_input, fmt, allow_file_path=allow_file_path)
    centers = stereocentres(mol)
    svg, width, height = _parse_svg(_draw(
        mol, width=560, height=400, show_h_numbers=bool(show_h_numbers),
        show_ch_notes=bool(show_ch_notes),
        highlight_atoms=[item['index'] for item in centers]))
    return {'ok': True, 'format': fmt, 'formula': rdMolDescriptors.CalcMolFormula(mol),
            'formal_charge': int(Chem.GetFormalCharge(mol)),
            'heavy_atoms': sum(1 for atom in mol.GetAtoms() if atom.GetAtomicNum() > 1),
            'atoms': mol.GetNumAtoms(), 'show_h_numbers': bool(show_h_numbers),
            'show_ch_notes': bool(show_ch_notes),
            'canonical_smiles': Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=True),
            'svg': svg, 'width': width, 'height': height,
            'centers': centers, 'double_bonds': double_bonds(mol),
            'ch_table': _ch_correspondence(mol)}


# ------------------------------------------------------------------- enumeration
def _embed(mol, seed=0xf00d):
    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    params.useRandomCoords = True
    params.maxIterations = 800
    return AllChem.EmbedMolecule(mol, params)


def _optimize(mol):
    if AllChem.MMFFHasAllMoleculeParams(mol):
        props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant='MMFF94s')
        result = AllChem.MMFFOptimizeMoleculeConfs(mol, mmffVariant='MMFF94s', maxIters=800)
        energy = AllChem.MMFFGetMoleculeForceField(mol, props).CalcEnergy() if props else None
        return 'MMFF94s', energy
    result = AllChem.UFFOptimizeMoleculeConfs(mol, maxIters=800)
    return 'UFF', AllChem.UFFGetMoleculeForceField(mol).CalcEnergy()


def _flip(mol, indices):
    work = Chem.Mol(mol)
    for index in indices:
        work.GetAtomWithIdx(index).InvertChirality()
    Chem.AssignStereochemistry(work, cleanIt=True, force=True)
    return work


def _geometry_blocks(mol):
    block = Chem.MolToMolBlock(mol)
    return {'pdb_text': Chem.MolToPDBBlock(mol),
            'sdf_text': block + ('' if block.endswith('\n') else '\n') + '$$$$\n',
            'formal_charge': int(Chem.GetFormalCharge(mol))}


def validate_candidate_blocks(cid, pdb_text, sdf_text, charge):
    """Validate the exported atom order and use SDF as the charge authority."""
    require_rdkit()
    for fmt, content in [('PDB', pdb_text), ('SDF', sdf_text)]:
        if fmt == 'SDF' and content is None:
            continue
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f'{cid}: 缺少 {fmt} 文本')
        if len(content.encode('utf-8')) > MAX_STRUCTURE_BYTES:
            raise ValueError(f'{cid}: {fmt} 文本过大')
    records = _pdb_atoms(pdb_text)
    pdb = Chem.MolFromPDBBlock(pdb_text, removeHs=False, sanitize=False, proximityBonding=False)
    if not records or pdb is None or pdb.GetNumAtoms() != len(records) or len(records) > MAX_STRUCTURE_ATOMS:
        raise ValueError(f'{cid}: PDB 原子记录无效')
    pdb_elements = [atom.GetAtomicNum() for atom in pdb.GetAtoms()]
    if not all(pdb_elements):
        raise ValueError(f'{cid}: PDB 元素无效')

    actual_charge = None
    if sdf_text is not None:
        block, _, remainder = sdf_text.partition('\n$$$$')
        sdf = Chem.MolFromMolBlock(block, removeHs=False, sanitize=True)
        if sdf is None or remainder.strip():
            raise ValueError(f'{cid}: SDF 必须包含一个有效结构')
        if sdf.GetNumAtoms() != len(pdb_elements):
            raise ValueError(f'{cid}: SDF 与 PDB 原子数不一致')
        if [atom.GetAtomicNum() for atom in sdf.GetAtoms()] != pdb_elements:
            raise ValueError(f'{cid}: SDF 与 PDB 元素序列不一致')
        if any(atom.GetTotalNumHs() for atom in sdf.GetAtoms()):
            raise ValueError(f'{cid}: SDF 必须提供全部显式氢原子')
        actual_charge = int(Chem.GetFormalCharge(sdf))
    elif any(line[78:80].strip() for line in records):
        actual_charge = int(Chem.GetFormalCharge(pdb))
    if actual_charge is not None and actual_charge != charge:
        raise ValueError(f'{cid}: 形式电荷 {actual_charge} 与项目 charge {charge} 不一致')


def _label(mol):
    ez = _ez_labels(mol)
    parts = []
    for atom, tag in Chem.FindMolChiralCenters(mol, includeUnassigned=False, useLegacyImplementation=False):
        parts.append(str(atom+1)+tag)
    for idx, stereo in ez.items():
        bond = mol.GetBondWithIdx(idx)
        a, b = sorted((bond.GetBeginAtomIdx()+1, bond.GetEndAtomIdx()+1))
        parts.append(f'{a}-{b}{stereo}')
    return ','.join(parts) if parts else 'flat'


def _selected_double_bonds(mol, pairs):
    choices = {tuple(item['atoms']): item['bond_idx'] for item in double_bonds(mol) if item['is_stereogenic']}
    if not isinstance(pairs, (list, tuple)):
        raise ValueError('双键选择必须为 1-based 原子编号对的列表')
    selected = {}
    for raw in pairs:
        if (not isinstance(raw, (list, tuple)) or len(raw) != 2
                or any(type(atom) is not int for atom in raw)):
            raise ValueError('每条双键必须填写两个 1-based 整数原子编号')
        pair = tuple(sorted(raw))
        if pair not in choices:
            raise ValueError(f'原子 {pair[0]}–{pair[1]} 之间没有可翻转的 E/Z 双键')
        selected[choices[pair]] = pair
    return selected


def _set_ez(mol, idx, label):
    bond = mol.GetBondWithIdx(idx)
    a, b = _bond_ligands(bond)
    bond.SetStereoAtoms(a[0], b[0])
    bond.SetStereo(Chem.BondStereo.STEREOCIS)
    current = _ez_labels(mol).get(idx)
    if current is None:
        return False
    # The CIP labeler reports the high-priority neighbor at each end. Older
    # RDKit releases can still encode the same geometry as relative cis/trans.
    priority = bond.GetPropsAsDict().get('_CIPNeighborOrder')
    if priority is not None:
        bond.SetStereoAtoms(*priority)
        bond.SetStereo(Chem.BondStereo.STEREOE if label == 'E' else Chem.BondStereo.STEREOZ)
    elif current != label:
        bond.SetStereo(Chem.BondStereo.STEREOTRANS)
    return True


def enumerate_diastereomers(mol_input, suspect_centers=None, fmt='smiles', max_variants=32,
                            energy_filter_kcal=40.0, linked_groups=None, *, allow_file_path=False,
                            suspect_double_bonds=None):
    """Enumerate independent centres, coupled centre groups and selected E/Z bonds."""
    require_rdkit()
    base = load_structure(mol_input, fmt, allow_file_path=allow_file_path)
    known_centers = stereocentres(base)
    known = {item['index'] for item in known_centers}

    centers = []
    for value in (suspect_centers or []):
        idx = int(value)
        if idx not in centers:
            centers.append(idx)

    groups = []
    for raw_grp in (linked_groups or []):
        grp = []
        for value in raw_grp:
            idx = int(value)
            if idx not in grp:
                grp.append(idx)
        if grp:
            groups.append(grp)

    all_picked = list(centers) + [idx for grp in groups for idx in grp]
    unknown = [index for index in all_picked if index not in known]
    if unknown:
        raise ValueError('这些原子不是手性中心：'+', '.join(map(str, sorted(set(unknown)))))

    seen = set()
    overlaps = []
    for unit in ([[c] for c in centers] + groups):
        for idx in unit:
            if idx in seen and idx not in overlaps:
                overlaps.append(idx)
            seen.add(idx)
    if overlaps:
        raise ValueError('同一手性中心不能同时出现在独立勾选与多个联动组中：'+', '.join(map(str, overlaps)))

    centre_units = [[c] for c in centers] + groups
    selected_bonds = _selected_double_bonds(base, suspect_double_bonds) if suspect_double_bonds is not None else {}
    unit_count = len(centre_units) + len(selected_bonds)
    if not unit_count:
        raise ValueError('请至少选择一个存疑手性中心、联动翻转组或 E/Z 双键')
    if 2**unit_count > max_variants:
        raise ValueError('翻转组合数 {} 超过上限 {}，请减少存疑中心或双键，或合并为联动组'.format(
            2**unit_count, max_variants))

    unassigned = [item['index'] for item in known_centers if item['cip'] == 'unassigned']
    for index in unassigned:
        base.GetAtomWithIdx(index - 1).SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)

    base_2d = Chem.RemoveHs(Chem.Mol(base))
    base_2d.RemoveAllConformers()
    rdDepictor.SetPreferCoordGen(True)
    rdDepictor.Compute2DCoords(base_2d)

    topology = _topology_smiles(base)
    formula = rdMolDescriptors.CalcMolFormula(base)
    base_ez = _ez_labels(base)
    variants, filtered = [], []
    for mask in range(2**unit_count):
        active_groups = [unit for bit, unit in enumerate(centre_units) if (mask >> bit) & 1]
        flipped_1based = [idx for unit in active_groups for idx in unit]
        flipped_0based = [idx - 1 for idx in flipped_1based]
        work = _flip(base, flipped_0based)
        variant_id = 'v{:02d}'.format(mask + 1)
        metadata = {'id': variant_id, 'flipped': flipped_1based, 'flipped_groups': active_groups}
        requested_ez = {idx: ('Z' if (mask >> bit) & 1 else 'E')
                        for bit, idx in enumerate(selected_bonds, len(centre_units))}
        metadata['double_bonds'] = [{'atoms': list(selected_bonds[idx]), 'stereo': label}
                                    for idx, label in requested_ez.items()]
        if not all(_set_ez(work, idx, label) for idx, label in requested_ez.items()):
            filtered.append({**metadata, 'label': _label(work), 'reason': '无法指定目标双键 E/Z'})
            continue
        expected_ez = {**base_ez, **requested_ez}
        expected = {atom.GetIdx(): atom.GetChiralTag() for atom in work.GetAtoms()
                    if atom.GetChiralTag() in (Chem.ChiralType.CHI_TETRAHEDRAL_CW,
                                               Chem.ChiralType.CHI_TETRAHEDRAL_CCW)}
        if any(index - 1 not in expected for index in all_picked + unassigned):
            filtered.append({**metadata, 'label': _label(work), 'reason': '无法指定目标四面体手性'})
            continue
        frozen = Chem.Mol(work)
        if _embed(frozen) != 0:
            filtered.append({**metadata, 'label': _label(work), 'reason': '3D 嵌入失败'})
            continue
        try:
            method, energy = _optimize(frozen)
        except Exception as exc:
            filtered.append({**metadata, 'label': _label(work), 'reason': '力场优化失败：'+str(exc)})
            continue
        # Read stereochemistry from coordinates alone, without retaining the
        # requested tags or SMILES slash directions from the starting graph.
        Chem.RemoveStereochemistry(frozen)
        Chem.AssignStereochemistryFrom3D(frozen)
        mismatched = [idx + 1 for idx, tag in expected.items()
                      if frozen.GetAtomWithIdx(idx).GetChiralTag() != tag]
        if mismatched:
            filtered.append({**metadata, 'label': _label(work),
                             'reason': '3D 构型与预期不符，原子 '+', '.join(map(str, mismatched))})
            continue
        actual_ez = _ez_labels(frozen)
        wrong_bonds = [idx for idx, label in expected_ez.items() if actual_ez.get(idx) != label]
        if wrong_bonds:
            pairs = [f'{frozen.GetBondWithIdx(idx).GetBeginAtomIdx()+1}–'
                     f'{frozen.GetBondWithIdx(idx).GetEndAtomIdx()+1}' for idx in wrong_bonds]
            filtered.append({**metadata, 'label': _label(work),
                             'reason': '3D 构型与预期 E/Z 不符，双键 '+', '.join(pairs)})
            continue
        highlight = (flipped_1based or all_picked) + [atom for pair in selected_bonds.values() for atom in pair]
        svg, width, height = _parse_svg(_draw(
            frozen, width=280, height=210, show_h_numbers=False,
            highlight_atoms=highlight,
            highlight_color=(0.96, 0.56, 0.08, 0.30) if flipped_1based else (0.23, 0.36, 0.86, 0.18),
            template_2d=base_2d))
        can_smi = Chem.MolToSmiles(Chem.RemoveHs(frozen), isomericSmiles=True)
        variants.append({**metadata, **_geometry_blocks(frozen), 'label': _label(frozen),
                         'smiles': can_smi, 'formula': formula, 'topology_smiles': topology,
                         'svg': svg, 'width': width, 'height': height,
                         'forcefield': method, 'energy_kcal': float(energy),
                         'duplicate_of': None,
                         'strained': False})
    if not variants:
        return {'ok': True, 'variants': [], 'filtered_strained': filtered,
                'note': '所有翻转组合都未能得到可用三维结构'}
    lowest = min(item['energy_kcal'] for item in variants)
    kept = []
    seen_smiles = {}
    for item in variants:
        item['relative_kcal'] = item['energy_kcal']-lowest
        if item['relative_kcal'] > float(energy_filter_kcal):
            item['reason'] = '相对张力 {:.1f} kcal/mol 超过阈值 {:.1f}'.format(
                item['relative_kcal'], float(energy_filter_kcal))
            filtered.append(item)
        else:
            item['duplicate_of'] = seen_smiles.get(item['smiles'])
            seen_smiles.setdefault(item['smiles'], item['id'])
            kept.append(item)
    full_invert_note = ''
    if len(seen) == len(known) and known:
        full_invert_note = '；注意：若同时翻转全部手性中心会产生对映体（在非手性溶剂中核磁化学位移完全相同）'
    return {'ok': True, 'variants': kept, 'filtered_strained': filtered,
            'forcefield': kept[0]['forcefield'] if kept else None,
            'note': '相对能量为 {} 优化的单点能差，仅用于排除几何不可能体，不代表构象自由能{}'.format(
                kept[0]['forcefield'] if kept else 'MMFF', full_invert_note)}


def prepare_custom_candidate(name, mol_input, fmt='auto', *, allow_file_path=False):
    """Prepare a custom regioisomer / external 3D candidate for mixing into the studio pool."""
    require_rdkit()
    raw = mol_input or ''
    if not str(raw).strip():
        raise ValueError('自定义结构输入为空')
    fmt_low = (fmt or 'auto').strip().lower()
    if fmt_low == 'auto':
        if '\n' in str(raw) and _looks_like_block(raw):
            if _pdb_atoms(raw):
                fmt_low = 'pdb'
            elif 'M  END' in raw or 'V2000' in raw:
                fmt_low = 'sdf'
            else:
                fmt_low = 'pdb'
        else:
            fmt_low = 'smiles'
    mol = load_structure(raw, fmt=fmt_low, allow_file_path=allow_file_path)
    has_3d = False
    if mol.GetNumConformers() > 0:
        conf = mol.GetConformer()
        zs = [abs(conf.GetAtomPosition(i).z) for i in range(mol.GetNumAtoms())]
        has_3d = conf.Is3D() or max(zs, default=0.0) > 1e-3
    if not has_3d:
        if _embed(mol) != 0:
            raise ValueError('自定义结构 3D 嵌入失败，请检查骨架合理性或直接上传 3D PDB/SDF')
        _optimize(mol)
        source_kind = 'custom_2d_embedded'
    else:
        source_kind = 'custom_3d'
    Chem.AssignStereochemistryFrom3D(mol)
    cid = re.sub(r'[^A-Za-z0-9_-]+', '_', (name or '').strip()).strip('_-') or 'custom_01'
    centers = stereocentres(mol)
    svg, width, height = _parse_svg(_draw(
        mol, width=280, height=210, show_h_numbers=False,
        highlight_atoms=[c['index'] for c in centers],
        highlight_color=(0.45, 0.25, 0.85, 0.22)))
    return {
        'ok': True,
        'variant': {
            'id': cid,
            'label': _label(mol),
            'smiles': Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=True),
            'topology_smiles': _topology_smiles(mol),
            'formula': rdMolDescriptors.CalcMolFormula(mol),
            'heavy_atoms': sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() > 1),
            'atoms': mol.GetNumAtoms(),
            'svg': svg,
            'numbered_svg': _draw(mol, width=520, height=360, show_ch_notes=True,
                                  highlight_atoms=[c['index'] for c in centers]),
            'ch_table': _ch_correspondence(mol),
            'double_bonds': double_bonds(mol),
            'width': width,
            'height': height,
            **_geometry_blocks(mol),
            'source_kind': source_kind,
            'relative_kcal': None,
            'is_custom': True,
            'selected': True,
        },
    }


# --------------------------------------------------------------------- NMR parsing
_SHIFT = r'(?:[δΔ]|\bdelta\b|\bd\b)'
_NUCLEUS = re.compile(
    r'(?<!\w)(?:(?P<C>(?:13|¹³)\s*C)\s*(?:\{[^}\r\n]*\}\s*(?:NMR\b)?|NMR\b)'
    r'|(?P<H>(?:1|¹)\s*H)\s*NMR\b)', re.I)
_NUMBER = r'[-+−]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)'
_PEAK = re.compile(rf'(?P<first>{_NUMBER})(?:\s*[–—−-]\s*(?P<last>{_NUMBER}))?(?![\w+−-]|\.[\d.])')


def _annotation(segment):
    """Read one balanced parenthetical, including nested assignments."""
    depth = 0
    for token in re.finditer(r'[()]', segment):
        depth += 1 if token[0] == '(' else -1
        if depth == 0:
            return segment[1:token.start()], segment[token.end():]
    return None, ''


def _read_peaks(segment, nucleus, warnings):
    bounds = (-40, 320) if nucleus == 'C' else (-5, 20)
    segment = segment.lstrip(' \t\r\n:：=')
    while match := _PEAK.match(segment):
        tail = segment[match.end():].lstrip()
        details = []
        while tail.startswith('('):
            detail, tail = _annotation(tail)
            if detail is None:
                warnings.append(f'{nucleus} 峰 {match[0]} 的括号说明未闭合')
                break
            details.append(detail)
            tail = tail.lstrip()
        segment = tail.lstrip(' \t\r\n,，')

        endpoints = [value.replace('−', '-') for value in match.groups() if value is not None]
        values = [Decimal(value) for value in endpoints]
        if not all(bounds[0] <= value <= bounds[1] for value in values):
            warnings.append(f'{nucleus} 峰 {match[0]} 超出支持的位移范围，已跳过')
            continue
        ppm_text = endpoints[0]
        if len(values) == 2:
            with localcontext() as context:
                context.prec = max(map(len, endpoints)) + 6
                ppm_text = format((values[0] + values[1]) / 2, 'f')
            warnings.append(f'{nucleus} 范围峰 {match[0]} ppm 取中点 {ppm_text} ppm')
        detail = ', '.join(details)
        multiplicity = details[0].split(',')[0].strip() if nucleus == 'H' and details else None
        integration = re.search(r'(\d+)\s*H\b', detail) if nucleus == 'H' else None
        yield {'nucleus': nucleus, 'ppm': float(ppm_text), 'ppm_text': ppm_text,
               'multiplicity': multiplicity, 'integration': int(integration[1]) if integration else None,
               'source_shift': match[0], 'annotation': detail}


def parse_nmr_text(text):
    """Parse a pasted 13C / 1H peak list into the standard experiment rows."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('核磁文本为空')
    by_nucleus = {'C': [], 'H': []}
    warnings = []
    headers = list(_NUCLEUS.finditer(text))
    for i, header in enumerate(headers):
        end = headers[i+1].start() if i+1 < len(headers) else len(text)
        section = text[header.end():end]
        shift = re.search(_SHIFT, section, re.I)
        nucleus = header.lastgroup
        peaks = list(_read_peaks(section[shift.end():], nucleus, warnings)) if shift else []
        if not peaks:
            warnings.append(f'{header[0]} 区段未读到位移，请核对 δ 与峰值')
        by_nucleus[nucleus].extend(peaks)
    rows = [dict(peak, signal=f'{nucleus}{i}') for nucleus, peaks in by_nucleus.items()
            for i, peak in enumerate(peaks, 1)]
    if not rows:
        raise ValueError('未能从文本中解析出 13C/1H 位移；请保留 “13C NMR ... δ ...” 或 “1H NMR ... δ ...” 前缀')
    return {'ok': True, 'rows': rows, 'carbons': len(by_nucleus['C']),
            'protons': len(by_nucleus['H']), 'warnings': warnings}


def normalize_j_hz(raw, nucleus='H'):
    """Validate optional space-separated 1H J coupling values (Hz)."""
    if raw is None:
        return ''
    text = str(raw).strip()
    if not text:
        return ''
    if nucleus != 'H':
        raise ValueError('仅 ¹H 信号支持填写耦合常数 j_hz')
    tokens = text.split()
    cleaned = []
    for token in tokens:
        try:
            val = float(token)
        except ValueError as exc:
            raise ValueError('耦合常数 j_hz 须用空格分隔正数（Hz），例如 9.5 6.6') from exc
        if not math.isfinite(val) or not (0.0 < val <= 35.0):
            raise ValueError(f'耦合常数 j_hz 数值超出合理范围 (0–35 Hz)：{token}')
        cleaned.append(token)
    return ' '.join(cleaned)


def experiment_csv(rows):
    """Render rows as the experiment.csv expected by project_console / 03_compare."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator='\n')
    parsed = []
    has_j = False
    for row in rows:
        try:
            ppm = str(row.get('ppm_text', row['ppm'])).strip()
            if not Decimal(ppm).is_finite():
                raise ValueError
            nucleus = row['nucleus']
            j_hz = normalize_j_hz(row.get('j_hz'), nucleus)
            if j_hz:
                has_j = True
            parsed.append((row['signal'], nucleus, ppm, j_hz))
        except (InvalidOperation, TypeError, AttributeError, KeyError) as exc:
            raise ValueError('无效的实验峰表行') from exc
    if has_j:
        writer.writerow(('signal', 'nucleus', 'ppm', 'j_hz'))
        for item in parsed:
            writer.writerow(item)
    else:
        writer.writerow(('signal', 'nucleus', 'ppm'))
        for signal, nucleus, ppm, _ in parsed:
            writer.writerow((signal, nucleus, ppm))
    return buffer.getvalue()


def main(argv=None):  # pragma: no cover - convenience CLI for manual checks
    import argparse
    parser = argparse.ArgumentParser(description='结构手性检查与非对映体枚举')
    parser.add_argument('structure')
    parser.add_argument('--fmt', default='smiles')
    parser.add_argument('--flip', default='', help='逗号分隔的 1-based 手性中心编号')
    parser.add_argument('--out', default='')
    args = parser.parse_args(argv)
    if args.flip:
        data = enumerate_diastereomers(args.structure, [int(x) for x in args.flip.split(',')], fmt=args.fmt,
                                       allow_file_path=True)
    else:
        data = inspect_structure(args.structure, fmt=args.fmt, allow_file_path=True)
    payload = json.dumps({k: v for k, v in data.items() if k != 'svg'}, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding='utf-8')
    else:
        print(payload)


if __name__ == '__main__':  # pragma: no cover
    main()
