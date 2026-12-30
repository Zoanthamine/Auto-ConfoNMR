"""Ensemble NOE distances from saved geometries and full conformer populations."""

import json
import math
from itertools import combinations
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from project_files import read_table
try:
    from isomer_align import align_candidates, aligned_pairs, bond_distance, hydrogen_groups, load_candidate_mol
    _RDKIT_IMPORT_ERROR = None
except ModuleNotFoundError as exc:
    if 'rdkit' not in str(exc):
        raise
    _RDKIT_IMPORT_ERROR = exc
from module_options import analysis, experimental_evidence
from science_runtime import save
from postprocess import write_csv


EXPERIMENT = ['signal', 'intensity', 'is_reference', 'ref_distance_angstrom']
ASSIGNMENTS = ['candidate', 'signal', 'atoms_a', 'atoms_b']
DISTANCES = ['pair', 'atoms_a', 'atoms_b', 'carbon_a', 'carbon_b', 'bond_distance',
             'r_eff_angstrom', 'r_min_angstrom', 'r_max_angstrom', 'r_stddev_angstrom',
             'mean_r6', 'relative_intensity', 'strength']
CROSS_FIELDS = ['atoms_a', 'atoms_b', 'bond_distance', 'r_eff_angstrom', 'relative_intensity', 'strength']


def pair_distance(records, atoms_a, atoms_b):
    """Calculate the double-endpoint average of r^-6, followed by the population average."""
    if set(atoms_a) & set(atoms_b):
        return None
    pairs = [(a-1, b-1) for a in atoms_a for b in atoms_b]
    powers, frame_distances, weights = [], [], []
    for row in records:
        geometry = row['geometry']
        distances = [math.dist(geometry[a][1:], geometry[b][1:]) for a, b in pairs]
        if any(r <= 0.3 for r in distances):
            return None
        power = math.fsum(r**-6 for r in distances)/len(distances)
        powers.append(power)
        frame_distances.append(power**(-1/6))
        weights.append(row['weight'])
    mean_power = math.fsum(w*p for w, p in zip(weights, powers))
    mean_r = math.fsum(w*r for w, r in zip(weights, frame_distances))
    return {'mean_r6': mean_power, 'r_eff_angstrom': mean_power**(-1/6),
            'r_min_angstrom': min(frame_distances), 'r_max_angstrom': max(frame_distances),
            'r_stddev_angstrom': math.sqrt(math.fsum(w*(r-mean_r)**2 for w, r in zip(weights, frame_distances)))}


def _ensemble(path):
    if not path.is_file():
        return [], None
    state = json.loads(path.read_text(encoding='utf-8'))
    model = state.get('weight_model')
    if model is None and 'conformer_weight' in state.get('config', {}).get('modules', {}):
        model = {'gfn2_energy': 'gfn2_electronic_energy', 'free_energy': 'orca_shermo_free_energy'}.get(
            state['config']['modules']['conformer_weight'])
    rows = state.get('records') or []
    keys = [tuple(atom[0] for atom in (row.get('geometry') or [])) for row in rows]
    if (not keys or keys[0].count('H') < 2 or any(key != keys[0] for key in keys)
            or any(not isinstance(row.get('weight'), (int, float))
                   or not math.isfinite(row['weight']) or row['weight'] < 0 for row in rows)
            or not math.isclose(math.fsum(row['weight'] for row in rows), 1.0, abs_tol=1e-8)
            or any(len(atom) != 4 or not all(math.isfinite(x) for x in atom[1:])
                   for row in rows for atom in row['geometry'])):
        return [], model
    return rows, model or 'unknown'


def _atom_text(group):
    return ';'.join(map(str, group))


def _pair_key(a, b):
    return tuple(sorted((tuple(sorted(a)), tuple(sorted(b)))))


def _contacts(mol, frames):
    contacts = {}
    for a, b in combinations(hydrogen_groups(mol), 2):
        stats = pair_distance(frames, a['atoms'], b['atoms'])
        if stats is None:
            continue
        contacts[_pair_key(a['atoms'], b['atoms'])] = {
            'pair': a['label']+' ↔ '+b['label'], 'atoms_a': a['atoms'], 'atoms_b': b['atoms'],
            'carbon_a': a['carbon'], 'carbon_b': b['carbon'],
            'bond_distance': bond_distance(mol, a['atoms'], b['atoms']), **stats}
    return contacts


def _cross_pairs(alignment, contacts):
    for signal, mappings in aligned_pairs(alignment):
        found = {}
        for cid, row in mappings.items():
            contact = contacts[cid].get(_pair_key(row['atoms_a'], row['atoms_b']))
            if contact is None:
                break
            if row['atoms_a'] != contact['atoms_a']:
                contact = dict(contact, atoms_a=contact['atoms_b'], atoms_b=contact['atoms_a'],
                               carbon_a=contact['carbon_b'], carbon_b=contact['carbon_a'])
            found[cid] = contact
        if len(found) == len(mappings):
            yield signal, found


def _spread(values):
    return max(values)-min(values)


def _reference_priority(mol, row, frame_count):
    a, b = row['carbon_a'], row['carbon_b']
    if a and a == b and row['bond_distance'] == 2:
        carbon = mol.GetAtomWithIdx(a-1)
        if sum(n.GetAtomicNum() == 1 for n in carbon.GetNeighbors()) == 2:
            return 0
    if a and b and row['bond_distance'] == 3:
        bond = mol.GetBondBetweenAtoms(a-1, b-1)
        if bond is not None and bond.GetIsAromatic():
            return 1
    if frame_count > 1 and row['r_max_angstrom']-row['r_min_angstrom'] <= 0.15:
        return 1
    return 2


def _references(cross, mols, frames):
    candidates = []
    for signal, pairs in cross:
        if any(len(row['atoms_a']) != 1 or len(row['atoms_b']) != 1
               or row['r_eff_angstrom'] > 3.0 for row in pairs.values()):
            continue
        distances = [row['r_eff_angstrom'] for row in pairs.values()]
        delta = _spread(distances) if len(distances) > 1 else next(
            row['r_max_angstrom']-row['r_min_angstrom'] for row in pairs.values())
        strength = 'standard_reference' if delta <= 0.15 else 'provisional_reference'
        priority = max(_reference_priority(mols[cid], row, len(frames[cid])) for cid, row in pairs.items())
        distance = median(distances)
        order = (0, priority, delta, distance) if delta <= 0.15 else (1, 0, delta, distance)
        candidates.append((order, signal, pairs, delta, distance, strength))
    candidates.sort(key=lambda row: row[0])
    return [{'signal': signal, 'by_candidate': pairs, 'delta_r_angstrom': delta,
             'r_std_angstrom': distance, 'reference_status': strength, 'is_selected': i == 0}
            for i, (_, signal, pairs, delta, distance, strength) in enumerate(candidates[:5])]


def _rate(row, reference):
    distance = row['r_eff_angstrom']
    return {**row, 'relative_intensity': (reference/distance)**6 if reference is not None else None,
            'strength': ('强' if distance < 2.5 else '中' if distance < 3.2 else
                         '弱' if distance <= 4.2 else '极弱或无')}


def _diagnostics(cross, reference, limit, shift_labels=(), alignment=None, contacts=None):
    from isomer_align import ch2_pair_option_a_context

    rows = []
    for signal, pairs in cross:
        distances = [row['r_eff_angstrom'] for row in pairs.values()]
        if min(distances) > 4.5 or any((row['bond_distance'] or 0) < 3 for row in pairs.values()):
            continue
        ctx = ch2_pair_option_a_context(alignment, pairs, signal) if alignment else {
            'ch2_delta_ppm_min': '', 'ch2_order_confidence': '',
            'ch2_spatial_flipped': '', 'spatial_endpoints': None,
        }
        spatial_delta, spatial_summary = '', ''
        if ctx['spatial_endpoints'] is not None and contacts:
            sp_vals = {}
            for cid, ep in ctx['spatial_endpoints'].items():
                contact = (contacts.get(cid) or {}).get(_pair_key(ep['atoms_a'], ep['atoms_b']))
                if contact is not None:
                    sp_vals[cid] = contact['r_eff_angstrom']
            if len(sp_vals) == len(pairs):
                sp_diff = _spread(list(sp_vals.values()))
                spatial_delta = round(sp_diff, 4)
                spatial_summary = ' / '.join(
                    f'{cid}:{sp_vals[cid]:.2f}' for cid in pairs
                ) + f' Å (Δ{sp_diff:.2f})'
        rows.append({
            'signal': signal,
            'by_candidate': {cid: _rate(row, reference) for cid, row in pairs.items()},
            'delta_r_angstrom': _spread(distances),
            'shortest_angstrom': min(distances),
            'intensity_ratio': (max(distances)/min(distances))**6,
            'ch2_delta_ppm_min': ctx['ch2_delta_ppm_min'],
            'ch2_order_confidence': ctx['ch2_order_confidence'],
            'ch2_spatial_flipped': ctx['ch2_spatial_flipped'],
            'spatial_delta_r_angstrom': spatial_delta,
            'spatial_r_summary': spatial_summary,
        })
    rows.sort(key=lambda row: (
        row.get('ch2_order_confidence') == 'low',
        -row['delta_r_angstrom'],
        -row['intensity_ratio'],
        row['shortest_angstrom'],
    ))
    return [row for i, row in enumerate(rows) if i < limit or (
        all(label in shift_labels for label in row['signal'].split(' ↔ '))
        and all(pair['bond_distance'] == 3 for pair in row['by_candidate'].values()))]


def _cross_csv(path, rows, columns, cids):
    fields = [f'{cid}_{field}' for cid in cids for field in CROSS_FIELDS]
    flat = [{**{key: row.get(key) for key in columns}, **{
        f'{cid}_{key}': _atom_text(item[key]) if key.startswith('atoms') else item.get(key)
        for cid, item in row['by_candidate'].items() for key in CROSS_FIELDS}}
        for row in rows]
    write_csv(path, list(columns)+fields, flat)


def _fit(rows):
    xy = math.fsum(row['mean_r6']*row['experimental_intensity'] for row in rows)
    xx = math.fsum(row['mean_r6']**2 for row in rows)
    return xy/xx


def _experiment_points(evidence):
    points = {}
    for row in read_table(evidence['files']['noe_experiment'], EXPERIMENT):
        signal = row['signal']
        intensity = float(row['intensity'])
        marker = row['is_reference'].lower()
        reference = float(row['ref_distance_angstrom']) if row['ref_distance_angstrom'] else None
        if (not signal or signal in points or not math.isfinite(intensity) or intensity <= 0
                or marker not in ('', 'false', 'true', '0', '1')
                or (reference is not None and (not math.isfinite(reference) or reference <= 0.3))):
            raise ValueError(f'NOE 信号 {signal!r} 的名称、强度或内标设置无效')
        points[signal] = intensity, marker in ('true', '1'), reference
    if sum(point[1] for point in points.values()) > 1:
        raise ValueError('每张 NOE 实验表只指定一个内标信号')
    return points


def _compare(mols, frames, evidence):
    points = _experiment_points(evidence)
    mapped = align_candidates(mols, read_table(evidence['files']['noe_assignments'], ASSIGNMENTS))
    pairs = dict(aligned_pairs(mapped))
    if pairs.keys() != points.keys():
        raise ValueError('NOE 实验与归属表须按信号为每个候选指定完整的氢对')
    detail, metrics = [], {}
    for cid in mols:
        rows, reference = [], None
        for signal, (intensity, is_ref, known_distance) in points.items():
            a, b = (pairs[signal][cid][key] for key in ('atoms_a', 'atoms_b'))
            stats = pair_distance(frames[cid], a, b)
            if stats is None:
                raise ValueError(f'NOE {cid}/{signal} 的归属重叠或存在不大于 0.3 Å 的距离')
            calculated = stats['r_eff_angstrom']
            rows.append({'candidate': cid, 'signal': signal, 'atoms_a': _atom_text(a), 'atoms_b': _atom_text(b),
                         'is_reference': is_ref, 'experimental_intensity': intensity,
                         'mean_r6': stats['mean_r6'], 'r_calc_angstrom': calculated})
            if is_ref:
                reference = (known_distance if known_distance is not None else calculated, intensity)
        slope = _fit(rows)
        y2 = math.fsum(r['experimental_intensity']**2 for r in rows)
        errors, relative = [], []
        residuals = []
        for i, row in enumerate(rows):
            exp = row['experimental_intensity']
            predicted = slope*row['mean_r6']
            residuals.append((predicted-exp)**2)
            # Leave this signal out of its own distance estimate.
            fit_distance = (_fit(rows[:i]+rows[i+1:])/exp)**(1/6) if len(rows) > 1 else None
            ref_distance = reference[0]*(reference[1]/exp)**(1/6) if reference else None
            distance = ref_distance if reference else fit_distance
            calculated = row['r_calc_angstrom']
            error = calculated-distance if distance is not None and not row['is_reference'] else None
            fit_error = calculated-fit_distance if fit_distance is not None and not row['is_reference'] else None
            if error is not None:
                errors.append(error)
                relative.append(100*abs(error)/distance)
            row.update(predicted_intensity=predicted, r_exp_from_ref_angstrom=ref_distance,
                       r_exp_from_fit_angstrom=fit_distance, fit_distance_error_angstrom=fit_error,
                       distance_error_angstrom=error)
        stats = {'slope_c': slope, 'R2': 1-math.fsum(residuals)/y2,
                 'MAE_angstrom': math.fsum(map(abs, errors))/len(errors) if errors else None,
                 'RMSE_angstrom': math.sqrt(math.fsum(e*e for e in errors)/len(errors)) if errors else None,
                 'mean_rel_error_percent': math.fsum(relative)/len(relative) if errors else None,
                 'distance_error_count': len(errors)}
        metrics[cid] = stats
        detail.extend({**row, **stats} for row in rows)
    return detail, metrics


def _export(cfg, output, config_dir, destination, evidence, shift_data=None):
    if _RDKIT_IMPORT_ERROR is not None:
        summary = {'status': 'rdkit_unavailable', 'experiment_status': evidence['status'],
                   'experiment_origin': evidence.get('origin'),
                   'note': '未检测到 RDKit，已跳过 NOE 辅助导出，不影响既有流程结果。'}
        save(destination/'noe_summary.json', summary)
        return summary
    mols, frames, models, unavailable = {}, {}, {}, {}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        rows, models[cid] = _ensemble(output/cid/'conformers.json')
        if not rows:
            unavailable[cid] = '缺少完整构象、全集权重或两个可用氢原子'
            continue
        source = config_dir/candidate['input'] if candidate.get('input') else None
        try:
            mols[cid] = load_candidate_mol(output, cid, rows[0]['geometry'], source, cfg.get('charge', 0))
        except ValueError as exc:
            unavailable[cid] = str(exc)
            continue
        frames[cid] = rows
    contacts = {cid: _contacts(mol, frames[cid]) for cid, mol in mols.items()}
    cross = []
    alignment = None
    if not unavailable and mols:
        from isomer_align import with_shift_labels
        alignment = with_shift_labels(mols, align_candidates(mols), shift_data)
        cross = list(_cross_pairs(alignment, contacts))
    references = _references(cross, mols, frames)
    selected = references[0] if references else None
    distance = selected['r_std_angstrom'] if selected else None
    diagnostics = _diagnostics(cross, distance, analysis(cfg)['noe_top_pairs'],
                               alignment.get('shift_labels', {}) if alignment else {},
                               alignment=alignment, contacts=contacts)
    _cross_csv(destination/'noe_reference_candidates.csv', references,
               ('signal', 'reference_status', 'is_selected', 'r_std_angstrom', 'delta_r_angstrom'), mols)
    _cross_csv(destination/'noe_diagnostic_pairs.csv', diagnostics,
               ('signal', 'delta_r_angstrom', 'intensity_ratio',
                'ch2_delta_ppm_min', 'ch2_order_confidence', 'ch2_spatial_flipped',
                'spatial_delta_r_angstrom', 'spatial_r_summary'), mols)
    regio = bool(alignment and alignment['relation'].startswith('regioisomer_'))
    local = []
    for cid, pairs in contacts.items():
        unaligned = {tuple(g['atoms']) for g in alignment['unaligned_by_candidate'][cid]} if regio else set()
        short = []
        for row in sorted(pairs.values(), key=lambda row: row['r_eff_angstrom']):
            if row['r_eff_angstrom'] > 5.0:
                break
            rated = _rate(row, distance)
            rated.update({key: _atom_text(row[key]) for key in ('atoms_a', 'atoms_b')})
            short.append(rated)
            if row['r_eff_angstrom'] <= 3.8 and any(tuple(row[key]) in unaligned for key in ('atoms_a', 'atoms_b')):
                local.append(dict(rated, candidate=cid))
        write_csv(destination/f'noe_distances_{cid}.csv', DISTANCES, short)
    if regio:
        write_csv(destination/'noe_per_candidate_short_contacts.csv', ['candidate', *DISTANCES], local)
    status = evidence['status']
    metrics = {}
    if unavailable or not contacts or any(not rows for rows in contacts.values()):
        status = 'no_hh_pairs'
    elif status == 'paired_experiment':
        comparison, metrics = _compare(mols, frames, evidence)
        write_csv(destination/'noe_comparison.csv', list(comparison[0]), comparison)
        status = 'comparison_complete'
    summary = {'status': status, 'experiment_status': evidence['status'], 'experiment_origin': evidence.get('origin'),
               'experimental_alignment': 'explicit_signal_aligned' if metrics else None, 'weight_model': models,
               'normalization': '1/(n_A * n_B)', 'methyl_model': 'static_geometry_r6_approximation',
               'isomer_relation': alignment['relation'] if alignment else None,
               'shift_labels': alignment.get('shift_labels', {}) if alignment else {},
               'ch2_site_meta': alignment.get('ch2_site_meta', {}) if alignment else {},
               'model_hydrogen_labels': alignment.get('model_hydrogen_labels', {}) if alignment else {},
               'model_numbering': bool(alignment and alignment.get('model_numbering')),
               'unresolved_ch2': alignment.get('unresolved_ch2', []) if alignment else [],
               'alignment_note': alignment['note'] if alignment else '候选缺少可用构象，已保留可用的单候选数据。',
               'unavailable_candidates': unavailable, 'r_std_angstrom': distance,
               'reference': {k: v for k, v in selected.items() if k != 'by_candidate'} if selected else None,
               'diagnostic_pair_count': len(diagnostics), 'comparison': metrics,
               'fit_model': 'I = c S (uncentered R2)', 'distance_error_basis': 'reference_or_leave_one_out'}
    save(destination/'noe_summary.json', summary)
    return summary


def export_all(cfg, output, config_dir, destination=None, *, evidence=None, shift_data=None):
    """Publish NOE CSV and JSON outputs from the saved conformer ensembles."""
    output, config_dir = Path(output), Path(config_dir)
    final = Path(destination) if destination is not None else output/'module_exports'/'noe'
    final.parent.mkdir(parents=True, exist_ok=True)
    pairing = experimental_evidence(cfg, config_dir, 'noe', evidence)
    with TemporaryDirectory(dir=final.parent, prefix='.noe_') as scratch:
        stage, previous = Path(scratch)/'export', Path(scratch)/'previous'
        stage.mkdir()
        summary = _export(cfg, output, config_dir, stage, pairing, shift_data)
        if final.exists():
            final.rename(previous)
        try:
            from science_runtime import publish_directory
            publish_directory(stage, final)
        except OSError:
            if previous.exists():
                previous.rename(final)
            raise
    return summary
