"""Stage 1 assignment support: symmetry-aware grouping, carbon classification, sorted matching.

Three cooperating pieces live here:

* ``detect_symmetry_groups`` finds nuclei that are chemically equivalent by fast
  bond rotation (methyls, tert-butyl / TMS methyls, aryl flip) or by molecular
  symmetry in achiral molecules.  It deliberately refuses to merge diastereotopic
  groups once a stereocentre is present (e.g. the two methyls of an isopropyl
  group next to a chiral carbon, the two hydrogens of a diastereotopic CH2, or
  the two methyls of a SiMe2 attached to a chiral centre).
* ``classify_atoms`` maps every C/H atom onto the exact ``calibration.json``
  STS carbon-type and heavy-atom keys used by the workbook.
* ``match_sorted_groups`` generalises ``ann_pra._match_sorted_carbons`` to
  equivalence groups, and ``build_auto_assignments`` assembles a complete
  assignment table from shifts alone (DP4+/STS without assignments.csv).

RDKit is optional: without it the module still merges methyl/tBu/TMS groups from
distance-based connectivity and every atom falls back to its own group.
"""
import io
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent

_COVALENT_RADII = {
    'H': 0.31, 'B': 0.84, 'C': 0.76, 'N': 0.71, 'O': 0.66, 'F': 0.57,
    'Si': 1.11, 'P': 1.07, 'S': 1.05, 'Cl': 1.02, 'Br': 1.20, 'I': 1.39,
}

_HEAVY_TAGS = {'Br': 'C-Br', 'Cl': 'C-Cl', 'S': 'C-S'}


# --------------------------------------------------------------------------- #
# Molecule / connectivity helpers
# --------------------------------------------------------------------------- #
def _elements(geometry):
    return [atom[0] for atom in geometry]


def read_rdkit_mol(path, *, sanitize=True):
    """Read a single molecule from .mol2/.sdf/.mol/.pdb via Python I/O so non-ASCII paths work on Windows."""
    from rdkit import Chem

    path = Path(path)
    if not path.is_file():
        return None
    suffix = path.suffix.lower()
    if suffix == '.sdf':
        supplier = Chem.ForwardSDMolSupplier(io.BytesIO(path.read_bytes()), removeHs=False, sanitize=sanitize)
        items = list(supplier)
        return items[0] if len(items) == 1 else None
    text = path.read_text(encoding='utf-8', errors='replace')
    if suffix == '.mol2':
        return Chem.MolFromMol2Block(text, removeHs=False, sanitize=sanitize)
    if suffix == '.mol':
        return Chem.MolFromMolBlock(text, removeHs=False, sanitize=sanitize)
    if suffix == '.pdb':
        return Chem.MolFromPDBBlock(text, removeHs=False, sanitize=sanitize)
    return None


def rdkit_mol(geometry, mol2_path=None, charge=0):
    """Explicit-H RDKit molecule from a mol2 file or from Cartesian coordinates.

    Returns ``None`` when RDKit is unavailable or bond perception fails, so the
    caller can fall back to distance-based connectivity.
    """
    try:
        from rdkit import Chem
        from rdkit.Chem import rdDetermineBonds
    except Exception:
        return None
    if mol2_path:
        path = Path(mol2_path)
        if path.is_file():
            try:
                mol = read_rdkit_mol(path, sanitize=True)
                if (mol is not None and [atom.GetSymbol() for atom in mol.GetAtoms()] == _elements(geometry)
                        and Chem.GetFormalCharge(mol) == charge):
                    return mol
            except Exception:
                pass
    block = '{}\n\n'.format(len(geometry)) + '\n'.join(
        '{} {:.6f} {:.6f} {:.6f}'.format(el, x, y, z) for el, x, y, z in geometry) + '\n'
    try:
        mol = Chem.MolFromXYZBlock(block)
    except Exception:
        mol = None
    if mol is None:
        return None
    try:
        perceived = Chem.Mol(mol)
        rdDetermineBonds.DetermineBonds(perceived, charge=charge)
        mol = perceived
    except Exception:
        try:
            rdDetermineBonds.DetermineConnectivity(mol)
        except Exception:
            return None
    try:
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    except Exception:
        pass
    return mol


def _neighbors(geometry, mol):
    if mol is not None:
        neighbors = {i: [] for i in range(1, len(geometry) + 1)}
        for bond in mol.GetBonds():
            i, j = bond.GetBeginAtomIdx() + 1, bond.GetEndAtomIdx() + 1
            neighbors[i].append(j)
            neighbors[j].append(i)
        return neighbors
    from sampling_chemistry import bonded_neighbors
    return bonded_neighbors(geometry)


def _canonical_ranks(mol):
    """Symmetry classes (equal rank == symmetry-equivalent) plus a chirality flag."""
    from rdkit import Chem
    ranks = list(Chem.CanonicalRankAtoms(mol, breakTies=False, includeChirality=True))
    has_chiral = bool(Chem.FindMolChiralCenters(mol, includeUnassigned=True))
    return ranks, has_chiral


def _is_methyl(atom, elements, neighbors):
    return (elements[atom - 1] == 'C'
            and sum(1 for n in neighbors[atom] if elements[n - 1] == 'H') == 3
            and len(neighbors[atom]) == 4)


def _distance(geometry, i, j):
    _, x1, y1, z1 = geometry[i - 1]
    _, x2, y2, z2 = geometry[j - 1]
    return math.sqrt((x1 - x2) ** 2 + (y1 - y2) ** 2 + (z1 - z2) ** 2)


def _bond_orders(geometry, mol, neighbors):
    """Double/triple bond key sets; distance heuristic when RDKit is unavailable."""
    doubles, triples = set(), set()
    if mol is not None:
        for bond in mol.GetBonds():
            i, j = bond.GetBeginAtomIdx() + 1, bond.GetEndAtomIdx() + 1
            order = bond.GetBondTypeAsDouble()
            if order >= 2.5:
                triples.add((min(i, j), max(i, j)))
            elif order >= 1.5:
                doubles.add((min(i, j), max(i, j)))
        return doubles, triples
    elements = _elements(geometry)
    for i, nbrs in neighbors.items():
        for j in nbrs:
            if j <= i:
                continue
            pair = (i, j)
            elements_pair = {elements[i - 1], elements[j - 1]}
            dist = _distance(geometry, i, j)
            if 'C' in elements_pair and 'O' in elements_pair and dist < 1.30:
                doubles.add(pair)
            elif elements_pair == {'C'} and dist < 1.25:
                triples.add(pair)
    return doubles, triples


# --------------------------------------------------------------------------- #
# SELF-02: symmetry equivalence groups
# --------------------------------------------------------------------------- #
def _bond_orders_up_to_aromatic(bond):
    try:
        return float(bond.GetBondTypeAsDouble())
    except Exception:
        return 1.0


def _aromatic_carbocycle(ring, mol, elements):
    """Six-membered all-carbon ring, aromatic or Kekule-alternating."""
    if len(ring) != 6 or any(elements[index] != 'C' for index in ring):
        return False
    bonds = []
    for first, second in zip(ring, list(ring[1:]) + [ring[0]]):
        bond = mol.GetBondBetweenAtoms(int(first), int(second))
        if bond is None:
            return False
        bonds.append(bond)
    if any(bond.GetIsAromatic() or _bond_orders_up_to_aromatic(bond) > 1.4 for bond in bonds):
        return True
    return sum(1 for bond in bonds if _bond_orders_up_to_aromatic(bond) > 1.9) == 3


def detect_symmetry_groups(geometry, mol2_path=None, charge=0):
    """Return equivalence groups as ``[{'atoms', 'element', 'multiplicity', 'reason'}]``.

    ``atoms`` are 1-based indices into ``geometry``; only groups with more than
    one atom are returned.  Merging rules, in order:

    * ``methyl_3H``  - the three hydrogens of any methyl group (always).
    * ``tbu_methyl`` - the three methyl carbons of a tert-butyl group and their
      nine hydrogens.
    * ``tms_methyl`` - the three methyl carbons of a trimethylsilyl group and
      their nine hydrogens (a SiMe2 attached to a chiral centre has only two
      methyls and is therefore never merged).
    * ``aryl_flip``  - ring-carbanion pairs of a six-membered aromatic ring that
      share a canonical rank and each carry one hydrogen (C2/C6, C3/C5).
    * ``achiral_symmetry`` - any remaining atoms that share a canonical rank,
      only when the molecule has no stereocentre.
    """
    elements = _elements(geometry)
    mol = rdkit_mol(geometry, mol2_path, charge)
    neighbors = _neighbors(geometry, mol)
    ranks, has_chiral = (_canonical_ranks(mol) if mol is not None else (None, True))
    groups, used = [], set()

    def add(atoms, element, reason):
        atoms = sorted({int(atom) for atom in atoms})
        if len(atoms) < 2 or set(atoms) & used:
            # A larger group (tBu/TMS nine hydrogens) already covers this set.
            return
        groups.append({'atoms': atoms, 'element': element,
                       'multiplicity': len(atoms), 'reason': reason})
        used.update(atoms)

    # 1/2. tert-butyl and TMS methyls: central atom with three methyl neighbours.
    for atom, element in enumerate(elements, 1):
        if element not in ('C', 'Si'):
            continue
        methyls = [n for n in neighbors[atom] if _is_methyl(n, elements, neighbors)]
        if len(methyls) != 3 or len(neighbors[atom]) != 4:
            continue
        if element == 'Si':
            add(methyls, 'C', 'tms_methyl')
            add([h for methyl in methyls for h in neighbors[methyl]
                 if elements[h - 1] == 'H'], 'H', 'tms_methyl')
        else:
            # Carbon with three methyls is a tert-butyl quaternary centre only
            # when the fourth neighbour is not itself one of those methyls.
            add(methyls, 'C', 'tbu_methyl')
            add([h for methyl in methyls for h in neighbors[methyl]
                 if elements[h - 1] == 'H'], 'H', 'tbu_methyl')

    # 3. Methyl hydrogens (fast C3 rotation); independent of chirality and
    #    skipped for methyls already folded into a tBu/TMS nine-proton group.
    for atom, element in enumerate(elements, 1):
        if element != 'C':
            continue
        hydrogens = [n for n in neighbors[atom] if elements[n - 1] == 'H']
        if len(hydrogens) == 3:
            add(hydrogens, 'H', 'methyl_3H')

    # 4. Aryl flip: six-membered aromatic carbocycle, equal-rank CH pairs.
    if mol is not None and ranks is not None:
        rings = [ring for ring in mol.GetRingInfo().AtomRings() if _aromatic_carbocycle(ring, mol, elements)]
        for ring in rings:
            by_rank = {}
            for idx in ring:
                atom = idx + 1
                hydrogens = [n for n in neighbors[atom] if elements[n - 1] == 'H']
                if len(hydrogens) != 1:
                    continue
                by_rank.setdefault(ranks[idx], []).append((atom, hydrogens[0]))
            for members in by_rank.values():
                if len(members) < 2:
                    continue
                add([atom for atom, _ in members], 'C', 'aryl_flip')
                add([hydrogen for _, hydrogen in members], 'H', 'aryl_flip')

    # 5. Remaining rank-equivalent atoms, achiral molecules only.
    if mol is not None and ranks is not None and not has_chiral:
        olefinic_exclusions = set()
        for carbon in mol.GetAtoms():
            if carbon.GetSymbol() != 'C' or len(carbon.GetNeighbors()) != 3:
                continue
            hydrogens = [a.GetIdx() + 1 for a in carbon.GetNeighbors() if a.GetSymbol() == 'H']
            if len(hydrogens) != 2:
                continue
            for bond in carbon.GetBonds():
                partner = bond.GetOtherAtom(carbon)
                if partner.GetSymbol() != 'C' or bond.GetIsAromatic() or bond.GetBondTypeAsDouble() != 2:
                    continue
                substituents = [ranks[a.GetIdx()] for a in partner.GetNeighbors()
                                if a.GetIdx() != carbon.GetIdx()]
                if len(substituents) != 2 or substituents[0] != substituents[1]:
                    olefinic_exclusions.update(hydrogens)
        by_rank = {}
        for idx, rank in enumerate(ranks):
            atom = idx + 1
            if elements[idx] not in ('C', 'H') or atom in used or atom in olefinic_exclusions:
                continue
            by_rank.setdefault(rank, []).append(atom)
        for members in by_rank.values():
            if len(members) < 2:
                continue
            kinds = {elements[atom - 1] for atom in members}
            if len(kinds) != 1:
                continue
            add(members, elements[members[0] - 1], 'achiral_symmetry')

    groups.sort(key=lambda group: (group['atoms'][0], group['element']))
    return groups


# --------------------------------------------------------------------------- #
# Carbon / proton classification against calibration.json STS keys
# --------------------------------------------------------------------------- #
def _sts_params():
    try:
        return json.loads((ROOT / 'calibration.json').read_text(encoding='utf-8')).get('sts', {})
    except Exception:
        return {}


def _heavy_supported(carbon_type, heavy):
    if not heavy:
        return False
    key = carbon_type + '|' + heavy
    return any(key in (params.get('heavy') or {}) for params in _sts_params().values())


def classify_atoms(geometry, mol2_path=None, charge=0):
    """Classify every C/H atom with the calibration carbon-type and heavy-atom keys.

    ``hybridization`` is restricted to ``sp3``/``sp2`` (the DP4+ switch);
    ``carbon_type`` uses the exact STS names from ``calibration.json`` and
    ``heavy_atom`` is ``C-Br``/``C-Cl``/``C-S`` only when that combination exists
    there, otherwise ``'None'``.
    """
    elements = _elements(geometry)
    mol = rdkit_mol(geometry, mol2_path, charge)
    neighbors = _neighbors(geometry, mol)
    doubles, triples = _bond_orders(geometry, mol, neighbors)
    result = {}
    for atom, element in enumerate(elements, 1):
        if element not in ('C', 'H'):
            continue
        hydrogens = [n for n in neighbors[atom] if elements[n - 1] == 'H']
        if element == 'H':
            parent = next((n for n in neighbors[atom] if elements[n - 1] != 'H'), None)
            hybrid = 'sp2' if parent and len(neighbors[parent]) < 4 else 'sp3'
            result[atom] = {'element': 'H', 'hybridization': hybrid,
                            'carbon_type': '', 'heavy_atom': 'None'}
            continue
        double_partners = [n for n in neighbors[atom] if (min(atom, n), max(atom, n)) in doubles]
        triple_partners = [n for n in neighbors[atom] if (min(atom, n), max(atom, n)) in triples]
        carbonyl_oxygen = [n for n in double_partners if elements[n - 1] == 'O']
        sp3 = len(neighbors[atom]) >= 4
        hybrid = 'sp3' if sp3 else 'sp2'
        if carbonyl_oxygen:
            hydroxyl = [n for n in neighbors[atom]
                        if elements[n - 1] == 'O' and n not in double_partners
                        and any(x for x in neighbors[n] if elements[x - 1] == 'H')]
            hetero = [n for n in neighbors[atom]
                      if elements[n - 1] in ('O', 'N') and n not in double_partners]
            if hydroxyl:
                carbon_type = 'COOH'
            elif hetero:
                carbon_type = 'X-C=O'
            else:
                carbon_type = 'C=O'
        elif triple_partners:
            carbon_type = 'sp-CH' if hydrogens else 'sp-C'
        elif sp3:
            carbon_type = 'sp3-CH3' if len(hydrogens) >= 3 else 'sp3-CH2/CH/C'
        else:
            if len(hydrogens) >= 2:
                carbon_type = 'sp2-CH2'
            elif len(hydrogens) == 1:
                carbon_type = 'sp2-CH'
            else:
                carbon_type = 'sp2-C'
        heavy = 'None'
        for n in neighbors[atom]:
            tag = _HEAVY_TAGS.get(elements[n - 1])
            if tag and _heavy_supported(carbon_type, tag):
                heavy = tag
                break
        result[atom] = {'element': 'C', 'hybridization': hybrid,
                        'carbon_type': carbon_type, 'heavy_atom': heavy}
    return result


# --------------------------------------------------------------------------- #
# Sorted matching generalised to equivalence groups
# --------------------------------------------------------------------------- #
def _shift_of(item):
    if isinstance(item, dict):
        return float(item['shift'])
    if isinstance(item, (tuple, list)):
        # ``(label, shift)`` pairs and ``(atom, sigma, shift, ...)`` records.
        return float(item[2] if len(item) > 2 else item[1])
    return float(item)


def match_sorted_groups(exp_items, calc_groups):
    """Monotonic order-preserving least-squares match of experiment onto groups.

    ``exp_items`` is ``[(signal, ppm), ...]`` and ``calc_groups`` a descending
    list of dicts carrying ``shift`` (or ``(label, shift)`` pairs).  Requires
    ``len(exp_items) <= len(calc_groups)``; returns the chosen indices.
    """
    k_len, n_len = len(exp_items), len(calc_groups)
    if k_len == 0:
        return []
    if n_len < k_len:
        raise ValueError('实验信号数 ({}) 多于计算等价组数 ({})，无法进行无归属匹配'.format(k_len, n_len))
    exp_ppm = [float(item[1]) for item in exp_items]
    calc_ppm = [_shift_of(group) for group in calc_groups]
    if n_len == k_len:
        return list(range(n_len))
    inf = float('inf')
    prev = [(calc_ppm[i] - exp_ppm[0]) ** 2 if i <= n_len - k_len else inf for i in range(n_len)]
    parents = [[-1] * n_len for _ in range(k_len)]
    for k in range(1, k_len):
        curr = [inf] * n_len
        best_val, best_idx = inf, -1
        for i in range(k, n_len - (k_len - 1 - k)):
            if prev[i - 1] < best_val:
                best_val, best_idx = prev[i - 1], i - 1
            if best_idx >= 0:
                diff = calc_ppm[i] - exp_ppm[k]
                curr[i] = best_val + diff * diff
                parents[k][i] = best_idx
        prev = curr
    end_idx = min(range(k_len - 1, n_len), key=lambda i: prev[i])
    indices = [0] * k_len
    idx = end_idx
    for k in range(k_len - 1, -1, -1):
        indices[k] = idx
        idx = parents[k][idx]
    return indices


# --------------------------------------------------------------------------- #
# Automatic assignment table
# --------------------------------------------------------------------------- #
def _shielding_map(per_candidate, method):
    if not per_candidate:
        return {}
    sample = next(iter(per_candidate.values()))
    if isinstance(sample, tuple) and len(sample) == 2 and isinstance(sample[0], str):
        return per_candidate
    if method in per_candidate:
        return per_candidate[method]
    for value in per_candidate.values():
        if isinstance(value, dict):
            return value
    return {}


def _native_tms(reference):
    if isinstance(reference, dict) and {'H', 'C'} <= set(reference):
        return {'H': float(reference['H']), 'C': float(reference['C'])}
    return None


def _scan_tms(parameters):
    """Fallback C/H TMS reference carried by any calibration entry."""
    for group in (parameters or {}).values():
        if not isinstance(group, dict):
            continue
        for entry in group.values():
            if not isinstance(entry, dict):
                continue
            found = _native_tms(entry.get('TMS')) or _native_tms((entry.get('reference') or {}).get('TMS'))
            if found:
                return found
    return None


def _tms_reference(cfg, parameters, method):
    direct = _native_tms((parameters or {}).get('TMS'))
    if direct:
        return direct
    try:
        from calibration_profiles import reference
        return reference(cfg, method)['TMS']
    except Exception:
        fallback = _scan_tms(parameters)
        if fallback:
            return fallback
        raise ValueError('自动归属需要带 TMS 参照的对比分支；请先在 project.ini 启用对应分支')


def build_auto_assignments(cfg, exp_rows, averaged_by_cid, geometries, mol2_by_cid, parameters, method=None):
    """Build a full assignment table from shifts alone.

    ``exp_rows`` are experiment rows (``signal``/``nucleus``/``ppm``);
    ``averaged_by_cid`` is either ``{cid: {atom: (element, shielding)}}`` or
    ``{cid: {method: {atom: (element, shielding)}}}``.  Returns a structured
    dict with the standard-column ``rows`` plus warnings and merge receipts.
    """
    method = method or ((cfg.get('methods') or ['01'])[0])
    tms = _tms_reference(cfg, parameters, method)
    mol2_by_cid = mol2_by_cid or {}
    exps = {'C': [], 'H': []}
    for row in exp_rows:
        nucleus = row['nucleus']
        if nucleus in exps:
            exps[nucleus].append((row['signal'], float(row['ppm'])))
    for nucleus in exps:
        exps[nucleus].sort(key=lambda item: item[1], reverse=True)
    rows, warnings, merged = [], [], []
    unmatched = {'C': [], 'H': []}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        geometry = geometries.get(cid)
        if not geometry:
            raise ValueError(cid + ': 缺少几何坐标，无法自动归属')
        shielding = _shielding_map(averaged_by_cid.get(cid) or {}, method)
        if not shielding:
            raise ValueError(cid + ': 缺少加权屏蔽数据，无法自动归属')
        mol2 = mol2_by_cid.get(cid)
        charge = candidate.get('charge', cfg.get('charge', 0))
        groups = detect_symmetry_groups(geometry, mol2, charge)
        classes = classify_atoms(geometry, mol2, charge)
        used, calc = set(), {'C': [], 'H': []}
        merged_start = len(merged)
        for group in groups:
            element = group['element']
            members = [atom for atom in group['atoms'] if atom in shielding]
            if not members:
                continue
            sigma = sum(shielding[atom][1] for atom in members) / len(members)
            calc[element].append({'atoms': members, 'sigma': sigma,
                                  'shift': tms[element] - sigma,
                                  'hybridization': classes[members[0]]['hybridization'],
                                  'carbon_type': classes[members[0]]['carbon_type'],
                                  'heavy_atom': classes[members[0]]['heavy_atom']})
            used.update(members)
            merged.append({'candidate': cid, 'element': element, 'atoms': members,
                           'reason': group['reason']})
        for atom, (element, sigma) in sorted(shielding.items()):
            if atom in used or element not in ('C', 'H'):
                continue
            info = classes.get(atom) or {'hybridization': '', 'carbon_type': '', 'heavy_atom': 'None'}
            calc[element].append({'atoms': [atom], 'sigma': sigma,
                                  'shift': tms[element] - sigma,
                                  'hybridization': info['hybridization'],
                                  'carbon_type': info['carbon_type'],
                                  'heavy_atom': info['heavy_atom']})
        for element in ('C', 'H'):
            calc[element].sort(key=lambda item: item['shift'], reverse=True)
            if len(exps[element]) > len(calc[element]):
                raise ValueError(
                    '{}: 实验 {} 信号数 ({}) 多于计算等价组数 ({})，无法自动归属'.format(
                        cid, element, len(exps[element]), len(calc[element])))
            chosen = match_sorted_groups(exps[element], calc[element])
            picked = set(chosen)
            for index, (signal, _) in zip(chosen, exps[element]):
                item = calc[element][index]
                rows.append({'candidate': cid, 'signal': signal,
                             'atoms': ';'.join(str(atom) for atom in item['atoms']),
                             'hybridization': item['hybridization'],
                             'carbon_type': item['carbon_type'],
                             'heavy_atom': item['heavy_atom']})
            for index, item in enumerate(calc[element]):
                if index in picked:
                    continue
                unmatched[element].append({'candidate': cid, 'atoms': item['atoms'],
                                           'shift': item['shift']})
            if len(calc[element]) > len(exps[element]):
                warnings.append(
                    'SELF-02 auto-assign: 候选 {} 有 {} 个计算 {} 等价组未匹配（原子：{}）'.format(
                        cid, len(calc[element]) - len(exps[element]), element,
                        ','.join('/'.join(str(atom) for atom in item['atoms'])
                                 for index, item in enumerate(calc[element]) if index not in picked)))
        for item in merged[merged_start:]:
            warnings.append('SELF-02 auto-assign: 候选 {} 合并等价 {} 组 {}（{}）'.format(
                    cid, item['element'], '/'.join(str(atom) for atom in item['atoms']),
                    item['reason']))
    return {'assignment_mode': 'auto_sorted_unassigned', 'rows': rows,
            'warnings': warnings, 'merged_groups': merged, 'unmatched': unmatched}
