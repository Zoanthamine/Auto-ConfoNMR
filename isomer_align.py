"""Align candidate atom groups while preserving their own 1-based numbering."""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from collections.abc import Mapping
from itertools import combinations
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import rdFMCS

from nmr_assignment import _is_methyl, rdkit_mol, read_rdkit_mol
from science_config import CH2_SHIFT_CONFIDENCE_PPM, parse_locked_ch2_carbons, select_primary_method
from science_formats import xyz_read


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
            mol = read_rdkit_mol(path, sanitize=True)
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


def model_hydrogen_label(mol, atoms):
    parents = {n.GetIdx()+1 for index in atoms for n in mol.GetAtomWithIdx(index-1).GetNeighbors()
               if n.GetAtomicNum() == 6}
    if len(parents) == 1:
        carbon = next(iter(parents))
        if len(atoms) == 3:
            return f'C{carbon}-Me'
        if len(atoms) == 1:
            host = mol.GetAtomWithIdx(carbon-1)
            if sum(n.GetAtomicNum() == 1 for n in host.GetNeighbors()) == 1:
                return f'H{carbon}'
    return '/'.join(f'H{index}' for index in sorted(atoms))


def _locked_ch2_atoms(assignments, sites, mols, site_label):
    """Resolve locked Ha/Hb physical atoms from explicit H assignments when available."""
    rows_by_sig = defaultdict(dict)
    signal_order = []
    for row in assignments:
        if row.get('nucleus', 'H') != 'H':
            continue
        atoms_str = str(row.get('atoms', ''))
        if not atoms_str.isdecimal():
            continue
        cid = row.get('candidate')
        if cid not in mols:
            continue
        allowed = {g['atoms'][0] for g in sites[cid]}
        atom = int(atoms_str)
        if atom in allowed:
            sig = row['signal']
            if sig not in rows_by_sig:
                signal_order.append(sig)
            rows_by_sig[sig][cid] = atom
    matched = [sig for sig in signal_order if set(rows_by_sig[sig]) == set(mols)]
    if len(matched) != 2:
        return None
    s1, s2 = matched
    if not all({rows_by_sig[s1][cid], rows_by_sig[s2][cid]} == {g['atoms'][0] for g in sites[cid]} for cid in mols):
        return None
    if {s1, s2} == {f'{site_label}-Ha', f'{site_label}-Hb'}:
        ha_sig, hb_sig = f'{site_label}-Ha', f'{site_label}-Hb'
    else:
        ha_sig, hb_sig = s1, s2
    by_atom = {cid: {g['atoms'][0]: g for g in sites[cid]} for cid in mols}
    return {
        cid: (by_atom[cid][rows_by_sig[ha_sig][cid]], by_atom[cid][rows_by_sig[hb_sig][cid]])
        for cid in mols
    }


def with_shift_labels(mols, alignment, shift_data, *, min_gap_ppm=CH2_SHIFT_CONFIDENCE_PPM):
    """Match sites by assignment/rank and annotate CH2 shift confidence and spatial flips."""
    if shift_data is None:
        return alignment
    if len(shift_data) == 3:
        assignments, shieldings, meta = shift_data
    else:
        assignments, shieldings = shift_data
        meta = {}
    primary_method = meta.get('method', 'default')
    shieldings_by_method = meta.get('shieldings_by_method') or {primary_method: shieldings}
    slopes_by_method = meta.get('slopes_by_method') or {}
    ch2_pairing = meta.get('ch2_pairing', 'shift_rank')
    locked_carbons = parse_locked_ch2_carbons(meta.get('locked_carbons'))
    reference = alignment['reference_candidate']
    groups = {cid: hydrogen_groups(mol) for cid, mol in mols.items()}
    positions = {cid: defaultdict(list) for cid in mols}
    for cid, items in groups.items():
        for group in items:
            if group['carbon'] is not None:
                positions[cid][group['carbon']].append(group)
    carbon = {(row['candidate'], row['signal']): int(row['atoms'])
              for row in assignments if row['nucleus'] == 'C' and row['atoms'].isdecimal()}
    parent_maps = defaultdict(dict)
    for row in alignment['aligned_groups']:
        mapping = {cid: group['carbon'] for cid, group in row['by_candidate'].items()}
        if all(atom is not None for atom in mapping.values()):
            parent_maps[mapping[reference]].update(mapping)
    if alignment['same_atom_order']:
        for atom in positions[reference]:
            parent_maps[atom] = {cid: atom for cid in mols}
    for (cid, name), atom in carbon.items():
        if cid == reference and all((other, name) in carbon for other in mols):
            parent_maps[atom] = {other: carbon[other, name] for other in mols}

    spatial_row_by_atom = {}
    for row_idx, row in enumerate(alignment['aligned_groups']):
        mapping = row['by_candidate']
        if all(len(g['atoms']) == 1 for g in mapping.values()):
            for cid, g in mapping.items():
                spatial_row_by_atom[(cid, g['atoms'][0])] = row_idx

    by_name = defaultdict(dict)
    covered = defaultdict(set)
    unresolved = []
    ch2_site_meta = {}
    effective_locked = set(locked_carbons)
    for ref_atom, parent_map in sorted(parent_maps.items()):
        site_label = f'C{ref_atom}'
        sites = {cid: positions[cid].get(parent_map.get(cid), []) for cid in mols}
        if not all(len(items) == 2 and all(g['kind'] == 'H' for g in items)
                   for items in sites.values()):
            continue
        is_locked = (ch2_pairing == 'strict_assigned') or (ref_atom in locked_carbons)
        if is_locked:
            effective_locked.add(ref_atom)
            locked_pair = _locked_ch2_atoms(assignments, sites, mols, site_label)
            if locked_pair is None:
                ch2_site_meta[site_label] = {
                    'carbon': ref_atom, 'locked': True, 'confidence': 'locked',
                    'spatial_flipped': False, 'cross_method_disagreement': False,
                    'min_delta_ppm': None, 'delta_ppm_by_candidate': {},
                }
                continue
            for cid, items in sites.items():
                covered[cid].update(tuple(g['atoms']) for g in items)
            by_name[f'{site_label}-Ha'] = {cid: locked_pair[cid][0] for cid in mols}
            by_name[f'{site_label}-Hb'] = {cid: locked_pair[cid][1] for cid in mols}
            ha_spatial_rows = {spatial_row_by_atom.get((cid, locked_pair[cid][0]['atoms'][0])) for cid in mols}
            spatial_flipped = (None not in ha_spatial_rows) and (len(ha_spatial_rows) > 1)
            ch2_site_meta[site_label] = {
                'carbon': ref_atom, 'locked': True, 'confidence': 'locked',
                'spatial_flipped': spatial_flipped, 'cross_method_disagreement': False,
                'min_delta_ppm': None, 'delta_ppm_by_candidate': {},
            }
            continue

        ranked = {}
        delta_by_cid = {}
        slopes = slopes_by_method.get(primary_method, {})
        for cid, items in sites.items():
            values = [shieldings.get((cid, g['atoms'][0]), math.nan) for g in items]
            if all(map(math.isfinite, values)) and abs(values[0]-values[1]) > 1e-6:
                ordered = sorted(zip(values, items), key=lambda entry: entry[0])
                ranked[cid] = ordered
                slope = slopes.get(cid, -1.0)
                delta_by_cid[cid] = abs(float(slope) * (ordered[1][0] - ordered[0][0]))
        if len(ranked) != len(mols):
            unresolved.append(site_label)
            continue

        # Check whether other DFT methods reverse the Ha/Hb order for any candidate.
        method_orders = {}
        for m_name, m_shieldings in shieldings_by_method.items():
            m_top = {}
            for cid, items in sites.items():
                vals = [m_shieldings.get((cid, g['atoms'][0]), math.nan) for g in items]
                if all(map(math.isfinite, vals)) and abs(vals[0]-vals[1]) > 1e-6:
                    ordered_m = sorted(zip(vals, items), key=lambda entry: entry[0])
                    m_top[cid] = ordered_m[0][1]['atoms'][0]
            if len(m_top) == len(mols):
                method_orders[m_name] = m_top
        cross_method_disagreement = len({tuple(sorted(order.items())) for order in method_orders.values()}) > 1

        ha_spatial_rows = {spatial_row_by_atom.get((cid, ranked[cid][0][1]['atoms'][0])) for cid in mols}
        spatial_flipped = (None not in ha_spatial_rows) and (len(ha_spatial_rows) > 1)
        min_delta_ppm = min(delta_by_cid.values())
        confidence = 'low' if (min_delta_ppm < min_gap_ppm or cross_method_disagreement) else 'high'
        ch2_site_meta[site_label] = {
            'carbon': ref_atom,
            'locked': False,
            'confidence': confidence,
            'min_delta_ppm': round(min_delta_ppm, 4),
            'delta_ppm_by_candidate': {cid: round(val, 4) for cid, val in delta_by_cid.items()},
            'cross_method_disagreement': cross_method_disagreement,
            'spatial_flipped': spatial_flipped,
        }

        # 仅在整组解析成功后才标记 covered；未解析（平局/缺屏蔽）的 CH2 氢保留在通用对齐表，
        # 供 J/NOE 沿用原标号，不再被静默删除（A1）。
        for cid, items in sites.items():
            covered[cid].update(tuple(g['atoms']) for g in items)
        for i, suffix in enumerate(('a', 'b')):
            by_name[f'{site_label}-H{suffix}'] = {cid: items[i][1] for cid, items in ranked.items()}

    aligned = []
    for row in alignment['aligned_groups']:
        mapping = row['by_candidate']
        if any(tuple(g['atoms']) in covered[cid] for cid, g in mapping.items()):
            continue
        group = mapping[reference]
        signal = model_hydrogen_label(mols[reference], group['atoms'])
        aligned.append(dict(row, signal=signal))
    aligned.extend({'signal': name, 'kind': 'H', 'by_candidate': mapping}
                   for name, mapping in by_name.items())
    return dict(alignment, aligned_groups=aligned, unresolved_ch2=unresolved, model_numbering=True,
                spatial_aligned_groups=alignment['aligned_groups'],
                ch2_site_meta=ch2_site_meta,
                locked_ch2_carbons=sorted(effective_locked),
                ch2_pairing=ch2_pairing,
                model_hydrogen_labels={row['signal']: {cid: group['atoms'] for cid, group in row['by_candidate'].items()}
                                       for row in aligned},
                shift_labels={name: {cid: items['atoms'][0] for cid, items in mapping.items()}
                              for name, mapping in by_name.items()})


def read_shift_label_data(folder):
    """Read primary + per-method H shieldings, locked CH2 sites, slopes, and confirmed shift assignments."""
    folder = Path(folder)
    snapshot, weighted = folder/'assignment_snapshot.csv', folder/'weighted_shielding.csv'
    if not snapshot.is_file() or not weighted.is_file():
        return None
    with weighted.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    methods = sorted({r['method'] for r in rows})
    if not methods:
        return None
    method = select_primary_method(methods)
    shieldings_by_method = defaultdict(dict)
    for r in rows:
        if r['element'] == 'H':
            shieldings_by_method[r['method']][(r['candidate'], int(r['atom']))] = float(r['shielding_ppm'])
    with snapshot.open(encoding='utf-8-sig', newline='') as stream:
        assignments = [r for r in csv.DictReader(stream) if r.get('method', method) == method]
    locked_carbons = set()
    ch2_pairing = 'shift_rank'
    numbering_path = folder/'model_numbering.json'
    if numbering_path.is_file():
        try:
            numbering = json.loads(numbering_path.read_text(encoding='utf-8'))
            locked_carbons = parse_locked_ch2_carbons(numbering.get('locked_ch2_carbons'))
            ch2_pairing = numbering.get('ch2_pairing', 'shift_rank')
        except (OSError, ValueError):
            pass
    slopes_by_method = {}
    results_path = folder/'comparison_results.json'
    if results_path.is_file():
        try:
            results = json.loads(results_path.read_text(encoding='utf-8'))
            for m_name, cand_fits in (results.get('descriptive_fits') or {}).items():
                m_slopes = {}
                for cid, nucs in cand_fits.items():
                    h_fit = nucs.get('H') or {}
                    if isinstance(h_fit.get('slope'), (int, float)) and h_fit['slope'] < 0:
                        m_slopes[cid] = float(h_fit['slope'])
                if m_slopes:
                    slopes_by_method[m_name] = m_slopes
        except (OSError, ValueError):
            pass
    meta = {
        'method': method,
        'shieldings_by_method': dict(shieldings_by_method),
        'locked_carbons': sorted(locked_carbons),
        'ch2_pairing': ch2_pairing,
        'slopes_by_method': slopes_by_method,
    }
    return assignments, dict(shieldings_by_method.get(method, {})), meta


def audit_input_hydrogens(project, candidates, charge=0):
    """Record input hydrogen correspondence without rewriting structure files."""

    mols = {}
    for candidate in candidates:
        cid = candidate['id']
        path = Path(project) / candidate['input']
        try:
            if path.suffix.lower() == '.xyz':
                mol = rdkit_mol(xyz_read(path)[0][1], charge=charge)
            else:
                mol = read_rdkit_mol(path)
        except (OSError, RuntimeError, ValueError) as exc:
            return {'status': 'unavailable', 'candidate': cid, 'reason': str(exc)}
        if mol is None or not mol.GetNumConformers() or not mol.GetConformer().Is3D():
            return {'status': 'unavailable', 'candidate': cid, 'reason': '需要带键连的有效三维结构'}
        mols[cid] = mol
    audit = align_candidates(mols)
    ref = audit['reference_candidate']
    for row in audit['aligned_groups']:
        groups = row['by_candidate']
        row['different_atom_ids'] = any(groups[cid]['atoms'] != groups[ref]['atoms'] for cid in mols)
    return {'status': 'checked', **audit}


def ch2_pair_option_a_context(alignment, endpoints, signal):
    """Return Option-A CH2 shift-confidence metadata and spatial-topology endpoint mapping."""
    ch2_meta = (alignment or {}).get('ch2_site_meta') or {}
    shift_labels = (alignment or {}).get('shift_labels') or {}
    atom_to_site = {}
    for label, per_cid in shift_labels.items():
        site = label.rsplit('-', 1)[0] if '-' in label else label
        for cid, atom in per_cid.items():
            atom_to_site[(cid, atom)] = site

    touched_sites = []
    for part in str(signal or '').split(' ↔ '):
        if part in shift_labels:
            site = part.rsplit('-', 1)[0] if '-' in part else part
            if site in ch2_meta and site not in touched_sites:
                touched_sites.append(site)
    if not touched_sites:
        for cid, group in endpoints.items():
            for field in ('atoms_a', 'atoms_b'):
                atoms = group.get(field) or ()
                if len(atoms) == 1:
                    site = atom_to_site.get((cid, atoms[0]))
                    if site and site in ch2_meta and site not in touched_sites:
                        touched_sites.append(site)
    if not touched_sites:
        return {
            'ch2_delta_ppm_min': '',
            'ch2_order_confidence': '',
            'ch2_spatial_flipped': '',
            'spatial_endpoints': None,
        }
    metas = [ch2_meta[site] for site in touched_sites]
    deltas = [m['min_delta_ppm'] for m in metas if m.get('min_delta_ppm') is not None]
    min_delta = round(min(deltas), 4) if deltas else ''
    if any(m.get('confidence') == 'low' for m in metas):
        confidence = 'low'
    elif any(m.get('confidence') == 'high' for m in metas):
        confidence = 'high'
    else:
        confidence = 'locked'
    flipped = any(bool(m.get('spatial_flipped')) for m in metas)
    spatial_endpoints = None
    if flipped:
        spatial_rows = (alignment or {}).get('spatial_aligned_groups') or []
        ref = (alignment or {}).get('reference_candidate')
        if spatial_rows and ref in endpoints:
            by_atom = {}
            for row in spatial_rows:
                by_cid = row.get('by_candidate') or {}
                for cid, g in by_cid.items():
                    by_atom[(cid, tuple(sorted(g.get('atoms') or ())))] = by_cid
            ref_a = tuple(sorted(endpoints[ref].get('atoms_a') or ()))
            ref_b = tuple(sorted(endpoints[ref].get('atoms_b') or ()))
            row_a = by_atom.get((ref, ref_a))
            row_b = by_atom.get((ref, ref_b))
            if row_a and row_b and set(row_a) == set(endpoints) and set(row_b) == set(endpoints):
                spatial_endpoints = {
                    cid: {'atoms_a': row_a[cid]['atoms'], 'atoms_b': row_b[cid]['atoms']}
                    for cid in endpoints
                }
    return {
        'ch2_delta_ppm_min': min_delta,
        'ch2_order_confidence': confidence,
        'ch2_spatial_flipped': flipped,
        'spatial_endpoints': spatial_endpoints,
    }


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
