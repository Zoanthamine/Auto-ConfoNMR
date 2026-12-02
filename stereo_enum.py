"""Stereochemistry inspection and diastereomer enumeration for the web studio.

Nothing in this module changes the calculation engine: it only reads a structure,
draws it with 1-based atom numbers, flips the chiral centres the user suspects and
returns the resulting geometries as PDB text (atom order identical to the drawing).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

try:  # pragma: no cover - exercised through the callers
    from rdkit import Chem
    from rdkit.Chem import AllChem, rdDepictor, rdMolDescriptors
    from rdkit.Chem.Draw import rdMolDraw2D
    from rdkit.Chem import rdDetermineBonds
    RDKIT_ERROR = None
except Exception as exc:  # pragma: no cover
    Chem = AllChem = rdDepictor = rdMolDescriptors = rdMolDraw2D = rdDetermineBonds = None
    RDKIT_ERROR = str(exc)


def require_rdkit():
    if Chem is None:
        raise RuntimeError('stereo_enum 需要 RDKit：'+str(RDKIT_ERROR))


# --------------------------------------------------------------------------- input
def _looks_like_block(text):
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 3:
        return False
    return lines[0].strip().isdigit() or lines[-1].strip() in ('$$$$', 'END', 'M  END') \
        or lines[0].startswith(('ATOM', 'HETATM')) or lines[3].find('V2000') >= 0


def _mol_from_block(text, fmt):
    fmt = (fmt or '').lower()
    if fmt == 'pdb' or text.startswith(('ATOM', 'HETATM')):
        mol = Chem.MolFromPDBBlock(text, removeHs=False, sanitize=False)
        if mol is not None:
            try:
                rdDetermineBonds.DetermineBonds(mol, charge=0)
            except Exception:
                try:
                    rdDetermineBonds.DetermineConnectivity(mol)
                except Exception:
                    pass
            Chem.SanitizeMol(mol, Chem.SanitizeFlags.SANITIZE_ALL ^ Chem.SanitizeFlags.SANITIZE_PROPERTIES)
        return mol
    if fmt in ('sdf', 'mol') or 'M  END' in text:
        block = text if text.rstrip().endswith('M  END') else text+'\nM  END\n'
        return Chem.MolFromMolBlock(block, removeHs=False, sanitize=True)
    raise ValueError('无法识别的结构格式：'+fmt)


def load_structure(mol_input, fmt='smiles'):
    """Return an H-explicit RDKit molecule whose atom order defines 1-based indices."""
    require_rdkit()
    text = (mol_input or '').strip()
    if not text:
        raise ValueError('结构输入为空')
    path = Path(text)
    if '\n' not in text and path.is_file():
        text = path.read_text(encoding='utf-8', errors='replace')
        suffix = path.suffix.lower().lstrip('.')
        fmt = {'smi': 'smiles', 'mol': 'mol', 'sdf': 'sdf', 'pdb': 'pdb'}.get(suffix, fmt)
    if '\n' in text and _looks_like_block(text):
        mol = _mol_from_block(text, fmt)
        if mol is None:
            raise ValueError('结构块无法解析')
        if not any(atom.GetAtomicNum() == 1 for atom in mol.GetAtoms()):
            mol = Chem.AddHs(mol, addCoords=False)
        return mol
    mol = Chem.MolFromSmiles(text)
    if mol is None:
        raise ValueError('SMILES 无法解析：'+text[:60])
    mol = Chem.AddHs(mol)
    return mol


# ------------------------------------------------------------------------ drawing
def _draw(mol):
    require_rdkit()
    rdDepictor.SetPreferCoordGen(True)
    if mol.GetNumConformers() == 0:
        rdDepictor.Compute2DCoords(mol)
    drawer = rdMolDraw2D.MolDraw2DSVG(460, 360)
    options = drawer.drawOptions()
    options.addAtomIndices = False
    options.annotationFontScale = 0.62
    options.bondLineWidth = 2
    for atom in mol.GetAtoms():
        atom.SetProp('atomNote', str(atom.GetIdx()+1))
    rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol)
    drawer.FinishDrawing()
    return drawer.GetDrawingText()


def _parse_svg(svg):
    match = re.search(r'width=[\'"](\d+)\s*px[\'"].*?height=[\'"](\d+)\s*px[\'"]', svg, re.S)
    if not match:
        return svg, 460, 360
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


def double_bonds(mol):
    require_rdkit()
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    rings = _ring_membership(mol)
    result = []
    for bond in mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE:
            continue
        stereo = str(bond.GetStereo())
        label = 'unassigned'
        if 'E' in stereo.upper() and 'Z' not in stereo.upper():
            label = 'E'
        elif 'Z' in stereo.upper():
            label = 'Z'
        result.append({'atoms': [bond.GetBeginAtomIdx()+1, bond.GetEndAtomIdx()+1], 'stereo': label,
                       'in_ring': bool(any(bond.GetBeginAtomIdx() in ring and bond.GetEndAtomIdx() in ring
                                           for ring in rings))})
    return result


def inspect_structure(mol_input, fmt='smiles'):
    """Describe a structure: formula, 2D numbered SVG, tetrahedral centres and E/Z bonds."""
    require_rdkit()
    mol = load_structure(mol_input, fmt)
    svg, width, height = _parse_svg(_draw(mol))
    return {'ok': True, 'format': fmt, 'formula': rdMolDescriptors.CalcMolFormula(mol),
            'heavy_atoms': sum(1 for atom in mol.GetAtoms() if atom.GetAtomicNum() > 1),
            'atoms': mol.GetNumAtoms(),
            'canonical_smiles': Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=True),
            'svg': svg, 'width': width, 'height': height,
            'centers': stereocentres(mol), 'double_bonds': double_bonds(mol)}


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
    work = Chem.RWMol(mol)
    for index in indices:
        atom = work.GetAtomWithIdx(index)
        tag = atom.GetChiralTag()
        if tag == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
            atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
        elif tag == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
            atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
        else:
            atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
    Chem.AssignStereochemistry(work, cleanIt=True, force=True)
    return work.GetMol()


def _label(mol):
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    parts = []
    for atom, tag in Chem.FindMolChiralCenters(mol, includeUnassigned=False, useLegacyImplementation=False):
        parts.append(str(atom+1)+tag)
    return ','.join(parts) if parts else 'flat'


def enumerate_diastereomers(mol_input, suspect_centers, fmt='smiles', max_variants=32,
                            energy_filter_kcal=40.0):
    """Enumerate diastereomers obtained by flipping only the suspect centres."""
    require_rdkit()
    base = load_structure(mol_input, fmt)
    centers = [int(value) for value in (suspect_centers or [])]
    known = {item['index'] for item in stereocentres(base)}
    unknown = [index for index in centers if index not in known]
    if unknown:
        raise ValueError('这些原子不是手性中心：'+', '.join(map(str, unknown)))
    if not centers:
        raise ValueError('请至少选择一个存疑手性中心')
    if 2**len(centers) > max_variants:
        raise ValueError('翻转组合数 {} 超过上限 {}，请减少存疑中心'.format(2**len(centers), max_variants))
    variants, filtered = [], []
    for mask in range(2**len(centers)):
        flipped = [index-1 for bit, index in enumerate(centers) if mask >> bit & 1]
        work = _flip(base, flipped)
        variant_id = 'v{:02d}'.format(mask+1)
        frozen = Chem.Mol(work)
        if _embed(frozen) != 0:
            filtered.append({'id': variant_id, 'label': _label(work), 'reason': '3D 嵌入失败',
                             'flipped': [index for index in centers if index-1 in flipped]})
            continue
        try:
            variant_id_tmp = frozen
            method, energy = _optimize(variant_id_tmp)
        except Exception as exc:
            filtered.append({'id': variant_id, 'label': _label(work), 'reason': '力场优化失败：'+str(exc),
                             'flipped': [index for index in centers if index-1 in flipped]})
            continue
        svg, width, height = _parse_svg(_draw(frozen))
        variants.append({'id': variant_id, 'label': _label(frozen),
                         'smiles': Chem.MolToSmiles(Chem.RemoveHs(frozen), isomericSmiles=True),
                         'svg': svg, 'width': width, 'height': height,
                         'pdb_text': Chem.MolToPDBBlock(frozen),
                         'forcefield': method, 'energy_kcal': float(energy),
                         'flipped': [index for index in centers if index-1 in flipped],
                         'strained': False})
    if not variants:
        return {'ok': True, 'variants': [], 'filtered_strained': filtered,
                'note': '所有翻转组合都未能得到可用三维结构'}
    lowest = min(item['energy_kcal'] for item in variants)
    kept = []
    for item in variants:
        item['relative_kcal'] = item['energy_kcal']-lowest
        if item['relative_kcal'] > float(energy_filter_kcal):
            item['reason'] = '相对张力 {:.1f} kcal/mol 超过阈值 {:.1f}'.format(
                item['relative_kcal'], float(energy_filter_kcal))
            filtered.append(item)
        else:
            kept.append(item)
    return {'ok': True, 'variants': kept, 'filtered_strained': filtered,
            'forcefield': kept[0]['forcefield'] if kept else None,
            'note': '相对能量为 {} 优化的单点能差，仅用于排除几何不可能体，不代表构象自由能'.format(
                kept[0]['forcefield'] if kept else 'MMFF')}


# --------------------------------------------------------------------- NMR parsing
_SHIFT = r'(?:[δΔ]|\bdelta\b|\bd\b)'
_CARBON = re.compile(r'13\s*C\s*(?:NMR|\{[^}]*\})[^\n\r]*?'+_SHIFT+r'\s*([^\n\r;]*)', re.I)
_PROTON = re.compile(r'(?<!13)(?<!1)1\s*H\s*NMR[^\n\r]*?'+_SHIFT+r'\s*([^\n\r]*)', re.I)
_NUMBER = re.compile(r'-?\d+(?:\.\d+)?')


def _carbons(segment):
    results = []
    for value in _NUMBER.findall(segment):
        try:
            ppm = float(value)
        except ValueError:
            continue
        if -40.0 <= ppm <= 320.0:
            results.append(ppm)
    return results


def _protons(segment):
    results = []
    pattern = re.compile(r'(-?\d+(?:\.\d+)?)(?:\s*[–-]\s*(-?\d+(?:\.\d+)?))?\s*(?:\(([^)]*)\))?', re.S)
    for match in pattern.finditer(segment):
        ppm = float(match.group(1))
        if not -5.0 <= ppm <= 20.0:
            continue
        detail = (match.group(3) or '').strip()
        multiplicity = detail.split(',')[0].strip() if detail else None
        integration = None
        found = re.search(r'(\d+)\s*H\b', detail)
        if found:
            integration = int(found.group(1))
        results.append({'ppm': ppm, 'multiplicity': multiplicity, 'integration': integration})
    return results


def parse_nmr_text(text):
    """Parse a pasted 13C / 1H peak list into the standard experiment rows."""
    if not (text or '').strip():
        raise ValueError('核磁文本为空')
    rows = []
    carbons = _CARBON.search(text)
    if carbons:
        for ppm in _carbons(carbons.group(1)):
            rows.append({'signal': 'C{}'.format(sum(1 for r in rows if r['nucleus'] == 'C')+1),
                         'nucleus': 'C', 'ppm': ppm, 'multiplicity': None, 'integration': None})
    protons = _PROTON.search(text)
    if protons:
        for item in _protons(protons.group(1)):
            rows.append({'signal': 'H{}'.format(sum(1 for r in rows if r['nucleus'] == 'H')+1),
                         'nucleus': 'H', 'ppm': item['ppm'], 'multiplicity': item['multiplicity'],
                         'integration': item['integration']})
    if not rows:
        raise ValueError('未能从文本中解析出 13C/1H 位移；请保留 “13C NMR ... δ ...” 或 “1H NMR ... δ ...” 前缀')
    return {'ok': True, 'rows': rows, 'carbons': sum(1 for row in rows if row['nucleus'] == 'C'),
            'protons': sum(1 for row in rows if row['nucleus'] == 'H')}


def experiment_csv(rows):
    """Render rows as the experiment.csv expected by project_console / 03_compare."""
    lines = ['signal,nucleus,ppm']
    for row in rows:
        lines.append('{},{},{}'.format(row['signal'], row['nucleus'], format(float(row['ppm']), '.2f')))
    return '\n'.join(lines)+'\n'


def main(argv=None):  # pragma: no cover - convenience CLI for manual checks
    import argparse
    parser = argparse.ArgumentParser(description='结构手性检查与非对映体枚举')
    parser.add_argument('structure')
    parser.add_argument('--fmt', default='smiles')
    parser.add_argument('--flip', default='', help='逗号分隔的 1-based 手性中心编号')
    parser.add_argument('--out', default='')
    args = parser.parse_args(argv)
    if args.flip:
        data = enumerate_diastereomers(args.structure, [int(x) for x in args.flip.split(',')], fmt=args.fmt)
    else:
        data = inspect_structure(args.structure, fmt=args.fmt)
    payload = json.dumps({k: v for k, v in data.items() if k != 'svg'}, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding='utf-8')
    else:
        print(payload)


if __name__ == '__main__':  # pragma: no cover
    main()
