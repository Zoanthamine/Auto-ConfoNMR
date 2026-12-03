"""Align candidate atom groups while preserving their own 1-based numbering."""

from __future__ import annotations

import csv
from collections import defaultdict
from collections.abc import Mapping
from itertools import combinations
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import rdFMCS

from nmr_assignment import _is_methyl, rdkit_mol


_MAX_MATCHES = 4096
_NOTES = {
    'explicit_signal_aligned': '按实验信号名对齐各候选显式填写的原子组。缺少任一候选归属的信号不参与对齐。',
    'same_topology_same_order': '候选的连接和键级同序。同一母原子上需区分的氢按局部空间定向对齐，无法区分的留待显式归属。',
    'same_topology_reordered': '候选拓扑相同，按分子图映射各候选的编号。对称或非等价氢等无法唯一映射的原子组保留待核对。',
    'regioisomer_mcs_partial': '候选连接不同，仅对齐所有最大公共子结构中母碳位置及局部连接均唯一对应的氢组。',
    'regioisomer_unaligned': '候选连接不同，未找到可可靠对应的公共骨架氢组。请按各候选的编号提供显式归属。',
}


def load_candidate_mol(output, cid, geometry, input_path=None, charge=0):
    """Load the candidate topology against the calculation geometry's element order."""
    elements = [row[0] for row in geometry]
    paths = []
    if input_path is not None:
        source = Path(input_path)
        paths.append(source if source.suffix.lower() == '.sdf' else source.with_suffix('.sdf'))
    paths.append(Path(output) / cid / 'sampling' / 'molecule.mol2')
    if input_path is not None:
        paths.append(source if source.suffix.lower() == '.pdb' else source.with_suffix('.pdb'))
    mismatched = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            if path.suffix.lower() == '.sdf':
                supplier = Chem.SDMolSupplier(str(path), removeHs=False)
                mol = supplier[0] if len(supplier) == 1 else None
            elif path.suffix.lower() == '.pdb':
                mol = Chem.MolFromPDBFile(str(path), removeHs=False)
            else:
                mol = Chem.MolFromMol2File(str(path), removeHs=False)
        except (OSError, RuntimeError, ValueError):
            mol = None
        if mol is None:
            continue
        if [atom.GetSymbol() for atom in mol.GetAtoms()] != elements:
            mismatched.append(str(path))
            continue
        conf = mol.GetConformer()
        for i, (_, x, y, z) in enumerate(geometry):
            conf.SetAtomPosition(i, (x, y, z))
        conf.Set3D(True)
        return mol
    if mismatched:
        raise ValueError(f'{cid} 的结构文件与计算几何的原子数及元素序列不一致：'+', '.join(mismatched))
    mol = rdkit_mol(geometry, charge=charge)
    if mol is None or [atom.GetSymbol() for atom in mol.GetAtoms()] != elements:
        raise ValueError(f'{cid} 无法从计算几何构建分子图')
    mol.UpdatePropertyCache(strict=False)
    Chem.GetSymmSSSR(mol)
    return mol


def hydrogen_groups(mol):
    """Group equivalent methyl hydrogens and retain individual non-methyl H atoms."""
    elements = [a.GetSymbol() for a in mol.GetAtoms()]
    neighbors = {a.GetIdx()+1: [n.GetIdx()+1 for n in a.GetNeighbors()] for a in mol.GetAtoms()}
    groups, grouped = [], set()
    for atom in mol.GetAtoms():
        idx = atom.GetIdx()+1
        if atom.GetAtomicNum() != 1 or idx in grouped:
            continue
        parents = [i for i in neighbors[idx] if elements[i-1] != 'H']
        parent = parents[0] if len(parents) == 1 else None
        carbon = parent if parent is not None and elements[parent-1] == 'C' else None
        if carbon is not None and _is_methyl(carbon, elements, neighbors):
            hs = sorted(i for i in neighbors[carbon] if elements[i-1] == 'H')
            if len({mol.GetAtomWithIdx(i-1).GetIsotope() for i in hs}) == 1:
                groups.append({'atoms': hs, 'carbon': carbon, 'parent': parent, 'kind': 'methyl_3H',
                               'label': f'C{carbon}_Me(H{",".join(map(str, hs))})'})
                grouped.update(hs)
                continue
        host = f'({elements[parent-1]}{parent})' if parent is not None else ''
        groups.append({'atoms': [idx], 'carbon': carbon, 'parent': parent, 'kind': 'H', 'label': f'H{idx}{host}'})
    return groups


def bond_distance(mol, atoms_a, atoms_b):
    """Return the smallest number of bonds between two 1-based atom groups."""
    a, b = set(atoms_a), set(atoms_b)
    if any(type(i) is not int or not 1 <= i <= mol.GetNumAtoms() for i in a | b):
        raise ValueError('拓扑键距需要有效的 1-based 原子编号')
    if a & b:
        return 0
    paths = (Chem.GetShortestPath(mol, i-1, j-1) for i in a for j in b)
    return min((len(path)-1 for path in paths if path), default=None)


def _atom_key(atom):
    return (atom.GetAtomicNum(), atom.GetIsotope(), atom.GetFormalCharge(), atom.GetNumRadicalElectrons())


def _site_key(atom):
    hydrogens = [(_atom_key(b.GetOtherAtom(atom)), str(b.GetBondType()))
                 for b in atom.GetBonds() if b.GetOtherAtom(atom).GetAtomicNum() == 1]
    hydrogens.extend([((1, 0, 0, 0), 'SINGLE')] * atom.GetTotalNumHs())
    return _atom_key(atom), tuple(sorted(hydrogens))


def _ordered_graph(mol):
    sites = [_site_key(a) for a in mol.GetAtoms()]
    bonds = {(min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()), max(b.GetBeginAtomIdx(), b.GetEndAtomIdx())):
             b.GetBondType() for b in mol.GetBonds()}
    return sites, bonds


def _heavy_graph(mol):
    # Remove terminal H vertices to avoid enumerating all permutations of every
    # methyl group. Their attachment is carried in the parent's site key. Keep
    # unusual H vertices (e.g. H2 or bridging hydrides) in the exact graph.
    graph = Chem.RWMol(mol)
    keep, keys = [], []
    for atom in mol.GetAtoms():
        if (atom.GetAtomicNum() == 1 and atom.GetDegree() == 1
                and atom.GetNeighbors()[0].GetAtomicNum() > 1):
            continue
        keep.append(atom.GetIdx()+1)
        keys.append(_site_key(atom))
        graph.GetAtomWithIdx(atom.GetIdx()).SetProp('_alignmentSite', repr(keys[-1]))
    for idx in sorted(set(range(1, mol.GetNumAtoms()+1)) - set(keep), reverse=True):
        graph.RemoveAtom(idx-1)
    Chem.RemoveStereochemistry(graph)
    graph.UpdatePropertyCache(strict=False)
    Chem.GetSymmSSSR(graph)
    return graph, keep, keys


def _isomorphisms(ref, target):
    ref_graph, _, ref_keys = ref
    graph, _, keys = target
    if (ref_graph.GetNumAtoms() != graph.GetNumAtoms() or ref_graph.GetNumBonds() != graph.GetNumBonds()
            or sorted(ref_keys) != sorted(keys)):
        return False, ()
    settings = Chem.SubstructMatchParameters()
    settings.uniquify = False
    settings.maxMatches = _MAX_MATCHES
    settings.atomProperties = ['_alignmentSite']
    matches = graph.GetSubstructMatches(ref_graph, settings)
    # A truncated match list cannot establish uniqueness. Crystallographic or
    # user-provided numbering still works through the same-order/explicit paths.
    return bool(matches), matches if len(matches) < _MAX_MATCHES else ()


def _mcs_positions(graph, query):
    matches = graph.GetSubstructMatches(query, uniquify=False, maxMatches=_MAX_MATCHES)
    if not matches or len(matches) == _MAX_MATCHES:
        return {}
    fixed = {}
    for i, atom in enumerate(query.GetAtoms()):
        j = matches[0][i]
        if all(match[i] == j for match in matches) and graph.GetAtomWithIdx(j).GetDegree() == atom.GetDegree():
            fixed[i] = j
    return fixed


def _local_bonds(atom):
    return sorted((str(b.GetBondType()), _atom_key(b.GetOtherAtom(atom))) for b in atom.GetBonds())


def _mcs_maps(heavy, cids):
    """Map only unchanged sites that agree across all maximum common subgraphs."""
    settings = rdFMCS.MCSParameters()
    settings.Timeout = 5
    settings.StoreAll = True
    settings.BondTyper = rdFMCS.BondCompare.CompareOrderExact
    settings.AtomCompareParameters.RingMatchesRingOnly = True
    settings.BondCompareParameters.RingMatchesRingOnly = True
    settings.BondCompareParameters.CompleteRingsOnly = True
    # The MCS is heavy-only even when a candidate has unusual H vertices that
    # must be represented in the exact topology comparison.
    graphs = {}
    for cid, (graph, ids, keys) in heavy.items():
        keep = [a.GetIdx() for a in graph.GetAtoms() if a.GetAtomicNum() > 1]
        scaffold = Chem.RemoveAllHs(graph, sanitize=False)
        Chem.GetSymmSSSR(scaffold)
        graphs[cid] = scaffold, [ids[i] for i in keep], [keys[i] for i in keep]
    mcs = rdFMCS.FindMCS([graphs[cid][0] for cid in cids], settings)
    if mcs.canceled or mcs.numAtoms < 3:
        return {}

    ref_graph, ref_ids, ref_keys = graphs[cids[0]]
    common = None
    for query in mcs.degenerateSmartsQueryMolDict.values():
        positions = {cid: _mcs_positions(graphs[cid][0], query) for cid in cids}
        mappings = set()
        for i in set.intersection(*(set(p) for p in positions.values())):
            ref = positions[cids[0]][i]
            if ref_graph.GetAtomWithIdx(ref).GetAtomicNum() != 6:
                continue
            local = _local_bonds(ref_graph.GetAtomWithIdx(ref))
            targets = []
            for cid in cids[1:]:
                graph, ids, keys = graphs[cid]
                j = positions[cid][i]
                if ref_keys[ref] != keys[j] or local != _local_bonds(graph.GetAtomWithIdx(j)):
                    break
                targets.append(ids[j])
            if len(targets) == len(cids)-1:
                mappings.add((ref_ids[ref], *targets))
        common = mappings if common is None else common & mappings
        if not common:
            break
    return {row[0]: dict(zip(cids, row)) for row in (common or ())}


def _group_key(mol, group):
    return group['kind'], tuple(mol.GetAtomWithIdx(a-1).GetIsotope() for a in group['atoms'])


def _local_hydrogen_sides(mol, parent, atoms):
    """Identify opposite sides of the ordered heavy-neighbour plane at a CH2."""
    heavy = sorted(n.GetIdx() for n in mol.GetAtomWithIdx(parent-1).GetNeighbors() if n.GetAtomicNum() > 1)
    if len(atoms) != 2 or len(heavy) != 2 or not mol.GetNumConformers():
        return {}
    conf = mol.GetConformer()
    origin = conf.GetAtomPosition(parent-1)
    first, second = (conf.GetAtomPosition(i)-origin for i in heavy)
    normal = first.CrossProduct(second)
    if normal.Length() <= .1*first.Length()*second.Length():
        return {}
    sides = {}
    for atom in atoms:
        vector = conf.GetAtomPosition(atom-1)-origin
        offset = normal.DotProduct(vector)
        if abs(offset) <= .1*normal.Length()*vector.Length():
            return {}
        sides[atom] = 1 if offset > 0 else -1
    return sides if len(set(sides.values())) == 2 else {}


def _same_order_keys(mol, groups):
    keys = {tuple(group['atoms']): tuple(group['atoms']) for group in groups}
    by_site = defaultdict(list)
    for group in groups:
        if group['kind'] == 'H' and group['parent'] is not None:
            by_site[group['parent'], _group_key(mol, group)].extend(group['atoms'])
    for (parent, signature), atoms in by_site.items():
        if len(atoms) > 1:
            sides = _local_hydrogen_sides(mol, parent, atoms)
            for atom in atoms:
                keys[atom,] = (parent, signature, sides.get(atom))
    return keys


def _automatic_groups(mols, groups, same_order, parent_maps):
    ref = next(iter(mols))
    numbered = {cid: (_same_order_keys(mol, groups[cid]) if len(mols) > 1 else
                      {tuple(g['atoms']): tuple(g['atoms']) for g in groups[cid]})
                for cid, mol in mols.items()} if same_order else {}
    lookup = {}
    for cid, mol in mols.items():
        by_site = defaultdict(list)
        for group in groups[cid]:
            key = numbered[cid][tuple(group['atoms'])] if same_order else (group['parent'], _group_key(mol, group))
            by_site[key].append(group)
        lookup[cid] = by_site

    aligned = []
    for group in groups[ref]:
        parents = parent_maps.get(group['parent'])
        if not same_order and parents is None:
            continue
        signature = _group_key(mols[ref], group)
        candidates = {cid: lookup[cid].get(numbered[ref][tuple(group['atoms'])] if same_order else (parents[cid], signature), ())
                      for cid in mols}
        if all(len(matches) == 1 for matches in candidates.values()):
            aligned.append({'signal': group['label'], 'kind': group['kind'],
                            'by_candidate': {cid: matches[0] for cid, matches in candidates.items()}})
    return aligned


def _assignment_rows(source):
    if isinstance(source, (str, Path)):
        with Path(source).open(encoding='utf-8-sig', newline='') as stream:
            return list(csv.DictReader(stream))
    if isinstance(source, Mapping):
        rows = []
        for key, value in source.items():
            assignments = {key[1]: value} if isinstance(key, tuple) else value
            cid = key[0] if isinstance(key, tuple) else key
            for signal, data in assignments.items():
                row = dict(data) if isinstance(data, Mapping) else {'atoms': data}
                rows.append(dict(row, candidate=cid, signal=signal))
        return rows
    return list(source) if source is not None else []


def _explicit_atoms(value, mol, cid, signal):
    atoms = value.split(';') if isinstance(value, str) else [value] if type(value) is int else value
    try:
        ids = [int(a) for a in atoms if type(a) is int or (isinstance(a, str) and a.strip().isdigit())]
        if (not ids or len(ids) != len(atoms) or len(ids) != len(set(ids))
                or any(not 1 <= a <= mol.GetNumAtoms() for a in ids)):
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{cid} 的信号 {signal} 包含无效或重复的 1-based 原子编号') from exc
    return ids


def _explicit_groups(mols, rows):
    aligned = defaultdict(dict)
    for row in rows:
        cid = row.get('candidate')
        if cid not in mols:
            continue
        signal = row.get('signal')
        if not signal:
            raise ValueError(f'{cid} 的实验归属缺少信号名')
        pair = 'atoms_a' in row or 'atoms_b' in row
        fields = ('atoms_a', 'atoms_b') if pair else ('atoms',)
        group = {field: _explicit_atoms(row.get(field), mols[cid], cid, signal) for field in fields}
        elements = {mols[cid].GetAtomWithIdx(a-1).GetSymbol() for ids in group.values() for a in ids}
        nucleus = row.get('nucleus') or ''.join(sorted(elements))
        if nucleus in ('C', 'H') and elements != {nucleus}:
            raise ValueError(f'{cid} 的信号 {signal} 的核种与归属原子元素不一致')
        kind = 'pair' if pair else 'atoms'
        key = signal, kind, nucleus
        if cid in aligned[key] and aligned[key][cid] != group:
            raise ValueError(f'{cid} 的信号 {signal} 存在冲突的显式归属')
        aligned[key][cid] = group
    return [{'signal': signal, 'kind': kind, 'nucleus': nucleus, 'by_candidate': by_candidate}
            for (signal, kind, nucleus), by_candidate in aligned.items() if by_candidate.keys() == mols.keys()]


def align_candidates(mols_by_cid, assignments=None, ch_assignments=None):
    """Return aligned groups and unmapped H groups for each candidate.

    Keys in each alignment row's `by_candidate` map refer to that candidate's
    own 1-based atom IDs. The optional assignment tables accept CSV paths,
    row dictionaries, or maps keyed by candidate then signal (or by a
    `(candidate, signal)` pair). J rows keep `atoms_a` and `atoms_b` separate.
    """
    mols = dict(mols_by_cid)
    if not mols or any(mol is None for mol in mols.values()):
        raise ValueError('对齐需要每个候选的有效分子图')
    cids = list(mols)
    ref = cids[0]
    groups = {cid: hydrogen_groups(mol) for cid, mol in mols.items()}
    ordered = {cid: _ordered_graph(mol) for cid, mol in mols.items()}
    same_order = all(graph == ordered[ref] for graph in ordered.values())
    heavy = {cid: _heavy_graph(mol) for cid, mol in mols.items()} if not same_order else {}
    matches = {cid: _isomorphisms(heavy[ref], heavy[cid]) for cid in cids[1:]} if heavy else {}
    isomorphic = same_order or all(found for found, _ in matches.values())

    rows = _assignment_rows(assignments) + _assignment_rows(ch_assignments)
    if rows:
        relation = 'explicit_signal_aligned'
        aligned = _explicit_groups(mols, rows)
    elif same_order:
        relation = 'same_topology_same_order'
        aligned = _automatic_groups(mols, groups, True, {})
    elif isomorphic:
        relation = 'same_topology_reordered'
        parent_maps = {}
        for i, atom in enumerate(heavy[ref][1]):
            targets = {cid: {match[i] for match in maps} for cid, (_, maps) in matches.items()}
            if all(len(indices) == 1 for indices in targets.values()):
                parent_maps[atom] = {ref: atom, **{cid: heavy[cid][1][next(iter(js))]
                                                  for cid, js in targets.items()}}
        aligned = _automatic_groups(mols, groups, False, parent_maps)
    else:
        aligned = _automatic_groups(mols, groups, False, _mcs_maps(heavy, cids))
        relation = 'regioisomer_mcs_partial' if aligned else 'regioisomer_unaligned'

    used = defaultdict(set)
    for row in aligned:
        for cid, group in row['by_candidate'].items():
            for field in ('atoms', 'atoms_a', 'atoms_b'):
                used[cid].update(group.get(field, ()))
    return {'relation': relation, 'note': _NOTES[relation], 'reference_candidate': ref,
            'isomorphic': isomorphic, 'same_atom_order': same_order, 'aligned_groups': aligned,
            'unaligned_by_candidate': {cid: [g for g in gs if not used[cid].issuperset(g['atoms'])]
                                       for cid, gs in groups.items()}}


def aligned_pairs(alignment):
    """Yield signal labels and candidate-local endpoints for automatic or explicit H pairs."""
    groups = alignment['aligned_groups']
    if alignment['relation'] == 'explicit_signal_aligned':
        for row in groups:
            if row['kind'] == 'pair' and row['nucleus'] == 'H':
                yield row['signal'], row['by_candidate']
        return
    for a, b in combinations(groups, 2):
        yield a['signal']+' ↔ '+b['signal'], {
            cid: {'atoms_a': group['atoms'], 'atoms_b': b['by_candidate'][cid]['atoms']}
            for cid, group in a['by_candidate'].items()}
