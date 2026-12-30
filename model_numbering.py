"""Translate experimental signal names into reference-model labels."""

from collections import defaultdict
import math

from isomer_align import align_candidates, model_hydrogen_label, with_shift_labels
from science_config import (CH2_SHIFT_CONFIDENCE_PPM, is_truthy_ch2_lock,
                            parse_locked_ch2_carbons, select_primary_method)


def normalize_shifts(experiment, assignments, mols, weighting, *, mode='shift_rank',
                     locked_carbons=(), weighting_by_method=None, slopes_by_method=None):
    """Normalize signal names to reference-model labels and apply per-method CH2 pairing.

    - Signal names: CH2 pairs are renamed C{carbon}-Ha (higher exp ppm) / C{carbon}-Hb (lower exp ppm).
    - Atom scoring (`mode == 'shift_rank'`): unlocked complete CH2 pairs are mapped per NMR method
      using that method's own calculated 1H shieldings (Ha=lower shielding/higher shift, Hb=lower shift).
    - Locked CH2 carbons (`locked_carbons` or `ch2_lock` column in assignments) and `mode == 'strict_assigned'`
      preserve the original physical atom assignments without shift-rank reordering.
    - Original physical assignments are always preserved in `layout['original_assignments']` for audit.
    """
    reference = next(iter(mols))
    mol = mols[reference]
    mapping = {(row['candidate'], row['signal']): row for row in assignments}
    known = [dict(row, nucleus=peak['nucleus']) for peak in experiment for cid in mols
             if (row := mapping.get((cid, peak['signal']))) is not None]

    base_alignment = align_candidates(mols)
    effective_locked = set(parse_locked_ch2_carbons(locked_carbons))

    if weighting_by_method:
        methods = sorted(weighting_by_method)
        primary_method = select_primary_method(methods)
        method_weights = weighting_by_method
    else:
        primary_method = 'default'
        methods = ['default']
        method_weights = {'default': weighting}

    names, pairs = {}, defaultdict(list)
    for peak in experiment:
        signal = peak['signal']
        row = mapping.get((reference, signal))
        if row is None:
            continue
        atoms = [int(a) for a in row['atoms'].split(';')]
        if peak['nucleus'] == 'C':
            names[signal] = '/'.join(f'C{a}' for a in sorted(atoms))
        else:
            names[signal] = model_hydrogen_label(mol, atoms)
            if len(atoms) == 1:
                parents = [n.GetIdx()+1 for n in mol.GetAtomWithIdx(atoms[0]-1).GetNeighbors()
                           if n.GetAtomicNum() == 6]
                if len(parents) == 1:
                    carbon_id = parents[0]
                    c_nbr_hs = sum(n.GetAtomicNum() == 1 for n in mol.GetAtomWithIdx(carbon_id-1).GetNeighbors())
                    if c_nbr_hs == 2:
                        pairs[carbon_id].append(peak)
                        if any(is_truthy_ch2_lock(mapping.get((cid, signal), {}).get('ch2_lock', '')) for cid in mols):
                            effective_locked.add(carbon_id)

    layout = with_shift_labels(mols, base_alignment, (known, method_weights[primary_method], {
        'method': primary_method,
        'shieldings_by_method': method_weights,
        'locked_carbons': sorted(effective_locked),
        'ch2_pairing': mode,
        'slopes_by_method': slopes_by_method or {},
    }))

    # Also evaluate shift-rank per method independently so every NMR method uses its own shieldings.
    method_layouts = {}
    for m_name in methods:
        if m_name == primary_method:
            method_layouts[m_name] = layout
        else:
            method_layouts[m_name] = with_shift_labels(mols, base_alignment, (known, method_weights[m_name], {
                'method': m_name,
                'shieldings_by_method': method_weights,
                'locked_carbons': sorted(effective_locked),
                'ch2_pairing': mode,
                'slopes_by_method': slopes_by_method or {},
            }))

    ranks_primary = layout['shift_labels']
    crossings = []
    replacements_by_method = {m_name: {} for m_name in methods}
    rerank_pairs = {m_name: [] for m_name in methods}
    shift_labels_by_method = {m_name: dict(method_layouts[m_name].get('shift_labels', {})) for m_name in methods}

    for carbon, peaks in pairs.items():
        if len(peaks) != 2:
            continue
        high, low = sorted(peaks, key=lambda peak: -float(peak['ppm']))
        if abs(float(high['ppm']) - float(low['ppm'])) <= 1e-6:
            continue
        if any((cid, p['signal']) not in mapping for cid in mols for p in peaks):
            continue
        suffixes = {high['signal']: f'C{carbon}-Ha', low['signal']: f'C{carbon}-Hb'}
        site_label = f'C{carbon}'
        site_meta = (layout.get('ch2_site_meta') or {}).get(site_label, {})
        is_locked = (mode == 'strict_assigned') or (carbon in effective_locked)

        # Ensure peak sets are valid for all candidates in primary ranks (or when locked).
        if not is_locked:
            if f'C{carbon}-Ha' not in ranks_primary or f'C{carbon}-Hb' not in ranks_primary:
                # Only rename if primary resolved the pair; check matching atom set on primary.
                continue
            if not all({mapping[cid, p['signal']]['atoms'] for p in peaks} ==
                       {str(ranks_primary[label][cid]) for label in suffixes.values()} for cid in mols):
                continue
        else:
            # Verify both peaks are on the same carbon pair in each candidate before renaming to Ha/Hb.
            cand_pairs = {cid: {mapping[cid, p['signal']]['atoms'] for p in peaks} for cid in mols}
            if any(len(vals) != 2 for vals in cand_pairs.values()):
                continue

        names.update(suffixes)
        if is_locked:
            # Physical assignment is preserved across all methods; record Ha/Hb labels pointing to assigned atoms.
            for m_name in methods:
                for signal, label in suffixes.items():
                    shift_labels_by_method[m_name].setdefault(label, {})
                    for cid in mols:
                        shift_labels_by_method[m_name][label][cid] = int(mapping[cid, signal]['atoms'])
            continue

        # Shift-rank pairing: each method independently replaces CH2 atoms with its own ranked atoms.
        for m_name in methods:
            m_ranks = method_layouts[m_name].get('shift_labels', {})
            if f'C{carbon}-Ha' not in m_ranks or f'C{carbon}-Hb' not in m_ranks:
                continue
            if not all({mapping[cid, p['signal']]['atoms'] for p in peaks} ==
                       {str(m_ranks[label][cid]) for label in suffixes.values()} for cid in mols):
                continue
            rerank_pairs[m_name].append((suffixes[high['signal']], suffixes[low['signal']]))
            m_weights = method_weights[m_name]
            m_slopes = (slopes_by_method or {}).get(m_name, {})
            for cid in mols:
                ha_atom = m_ranks[f'C{carbon}-Ha'][cid]
                hb_atom = m_ranks[f'C{carbon}-Hb'][cid]
                s_ha = m_weights.get((cid, ha_atom), math.nan)
                s_hb = m_weights.get((cid, hb_atom), math.nan)
                delta_ppm = (abs(float(m_slopes.get(cid, -1.0)) * (s_hb - s_ha))
                             if math.isfinite(s_ha) and math.isfinite(s_hb) else None)
                for signal, label in suffixes.items():
                    assigned = mapping[cid, signal]['atoms']
                    ranked = str(m_ranks[label][cid])
                    replacements_by_method[m_name][(cid, signal)] = ranked
                    if assigned != ranked:
                        crossings.append({
                            'method': m_name,
                            'candidate': cid,
                            'carbon': carbon,
                            'signal': signal,
                            'label': label,
                            'assigned_atom': assigned,
                            'shift_ranked_atom': ranked,
                            'delta_shielding_ppm': '' if delta_ppm is None else round(delta_ppm, 4),
                            'low_confidence_order': bool(
                                site_meta.get('confidence') == 'low'
                                or (delta_ppm is not None and delta_ppm < CH2_SHIFT_CONFIDENCE_PPM)
                            ),
                            'cross_candidate_flip': bool(site_meta.get('spatial_flipped', False)),
                        })

    if len(set(names.values())) != len(names):
        seen, dup = {}, []
        for signal, label in names.items():
            if label in seen:
                dup.append(f'{seen[label]} 与 {signal} 都映射到 {label}')
            else:
                seen[label] = signal
        raise ValueError('不同实验信号映射到了同一个模型标签：' + '；'.join(dup))

    normalized = [dict(row, signal=names.get(row['signal'], row['signal'])) for row in experiment]
    original_assignments = [
        dict(row, signal=names.get(row['signal'], row['signal'])) for row in assignments]
    assignments_by_method = {}
    for m_name in methods:
        reps = replacements_by_method[m_name]
        assignments_by_method[m_name] = [
            dict(row, signal=names.get(row['signal'], row['signal']),
                 atoms=reps.get((row['candidate'], row['signal']), row['atoms']))
            for row in assignments
        ]

    mapped = assignments_by_method[primary_method]
    layout['ch2_crossings'] = crossings
    layout['scoring_basis'] = 'strict_assigned' if mode == 'strict_assigned' else 'shift_rank_high_low'
    layout['per_method_shift_rank'] = (mode == 'shift_rank')
    layout['ch2_pairing'] = mode
    layout['locked_ch2_carbons'] = sorted(effective_locked)
    layout['shift_labels_by_method'] = shift_labels_by_method
    layout['assignments_by_method'] = assignments_by_method
    layout['rerank_pairs'] = rerank_pairs
    layout['original_assignments'] = original_assignments
    return normalized, mapped, names, layout


def normalize_pairs(experiment, assignments, hydrogen_labels, candidates):
    """Rename paired evidence only when every model agrees on both endpoint labels."""
    model_atoms = {(cid, tuple(sorted(atoms))): label
                   for label, mapping in hydrogen_labels.items() for cid, atoms in mapping.items()}
    by_signal = defaultdict(dict)
    for row in assignments:
        endpoints = [tuple(sorted(map(int, row[field].split(';')))) for field in ('atoms_a', 'atoms_b')]
        labels = [model_atoms.get((row['candidate'], group)) for group in endpoints]
        if all(labels):
            by_signal[row['signal']][row['candidate']] = labels
    names = {}
    for peak in experiment:
        signal = peak['signal']
        rows = by_signal[signal]
        if set(rows) == set(candidates) and len({tuple(sorted(pair)) for pair in rows.values()}) == 1:
            names[signal] = ' ↔ '.join(rows[candidates[0]])
    effective = [names.get(row['signal'], row['signal']) for row in experiment]
    if len(set(effective)) != len(effective):
        return experiment, assignments
    return ([dict(row, signal=names.get(row['signal'], row['signal'])) for row in experiment],
            [dict(row, signal=names.get(row['signal'], row['signal'])) for row in assignments])
