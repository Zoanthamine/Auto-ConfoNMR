"""ANN-PRA descriptor preparation and quality gate, with an explicit weights contract.

What the published method actually does
---------------------------------------
Sarotti's ANN-PRA (Org. Biomol. Chem. 2013, 11, 4847, doi 10.1039/c3ob40843d) does
not feed one value per nucleus into the network.  For every candidate it builds a
short vector of 13C shift-error statistics between the computed and the measured
carbon shifts, computed separately for each reference standard:

    delta_calc = sigma_reference - sigma_x + delta_reference

with TMS as one standard and the "multiple standard" (MSTD) pair, methanol for sp3
carbons (delta_reference 50.41) and benzene for sp-/sp2 carbons (128.37), as the
other.  The ESI networks take 18 inputs (nine TMS statistics plus nine MSTD
statistics), run them through one tanh hidden layer, and return two output nodes
read as "correct" / "incorrect" - not a probability.  Measured and computed shifts
are sorted in descending order and paired by position, so no assignment is needed.

What this module can and cannot do
----------------------------------
* It prepares the descriptor table from this workflow's own weighted shieldings,
  using the TMS reference of the chosen NMR branch.  MSTD descriptors are produced
  only when the methanol/benzene reference shieldings are supplied in
  ``annpra_standards.json``; they are never invented.
* The bundled 2013 networks consume the complete 18-descriptor vector, including
  corrected error statistics. Their published reference constants are retained.
* Network JSON is resolved in the project first, then resources/. Missing
  weights can fall back to descriptor/independent residual exports; strict mode
  rejects missing weights at preflight. Missing experiment tables are deferred.
* The default shielding source is method 04. The optional nmr mode instead uses
  annpra_method. Existing geometry, populations and scientific templates are not
  changed by this postprocessor.

Network file contract (JSON, UTF-8)
-----------------------------------
{"format":"annpra_network","version":1,
 "source":"citation or file the weights came from",
 "input":{"kind":"annpra_descriptors","standard":"tms|mstd",
          "names":["MAE","RMSE",...],
          "normalization":{"mean":[...],"scale":[...]}},
 "hidden":[{"weights":[[...],...],"bias":[...],"activation":"tanh"}],
 "output":{"weights":[[...],[...]],"bias":[...],"activation":"logistic"},
 "classes":["correct","incorrect"]}

Each layer is dense with weights[output][input] (one bias per output); the final
layer must have one node per declared class.  Every name in input.names must be a
descriptor this module produces, otherwise the run fails instead of reordering
columns silently.
"""
import json
import calibration_profiles
import math
import tempfile
import time
from pathlib import Path

ANN_PRA_SOURCE = 'https://doi.org/10.1039/c3ob40843d'
SECOND_GENERATION = 'https://doi.org/10.1021/acs.joc.5b01663'
TANDEM_SOURCE = 'https://doi.org/10.1021/acs.joc.4c00852'
LEVELS = {
    'original_2013': {'functional': 'mPW1PW91', 'basis': '6-31G(d)', 'solvent': 'gas phase',
                      'note': '2013 ANN-PRA 训练级别（气相 GIAO，13C 9 个统计量）'},
    'second_2015': {'functional': 'mPW1PW91', 'basis': '6-31G(d)', 'solvent': 'gas phase + IEFPCM',
                    'note': '2015 第二代（加入 1H 与 HSQC，气相/氯仿两条线）'},
}
STANDARDS = {'TMS': {'delta_reference': 0.0},
             'MSTD': {'delta_methanol_C': 50.41, 'delta_benzene_C': 128.37}}
DESCRIPTORS = ['MAE', 'RMSE', 'sigma', 'max_abs', 'slope', 'intercept', 'R2']
# The published calculators consume nine statistics of the 13C shift error, taken
# twice: once against the multi-standard (benzene sp2 / methanol sp3) references
# and once against TMS.  That is the 18-node input vector of the 2013 network.
DESCRIPTOR_STATISTICS = ['MAE', 's', 'MaxErr', 'R2', 'm', 'b', 'CMAE', 'Cs', 'CMaxErr']
DESCRIPTORS_ESI = [name+suffix for suffix in ('_MSTD', '_TMS') for name in DESCRIPTOR_STATISTICS]
MISSING_DESCRIPTORS = []
PRODUCIBLE_DESCRIPTORS = DESCRIPTORS+DESCRIPTORS_ESI
LIMITATIONS = [
    'ANN-PRA input is a vector of 13C shift-error statistics, not a per-nucleus delta',
    'the weights are published only inside the 2013/2015 calculator spreadsheets; '
    'resources/annpra_13_*_18.json carries them verbatim and tools/build_annpra_network.py '
    'rebuilds the file from a decoded workbook',
    'Network output is a two-node correct/incorrect code, not a probability and not a ranking',
    'the reference shieldings of the network belong to its own geometry level; reusing them '
    'with a geometry from another level leaves that offset in the descriptors',
    'MSTD descriptors use the benzene and methanol shieldings from the selected reference source; '
    'the protocol records the values used in the descriptors',
    'Training level is GIAO-mPW1PW91/6-31G(d) gas phase; a branch with another basis or solvent '
    'model is an extrapolation even when the functional matches',
    'ANN-PRA judges compatibility of one candidate; DP4+/STS does the ranking',
]


def read_table(path):
    import csv
    with Path(path).open(encoding='utf-8-sig', newline='') as handle:
        return list(csv.DictReader(handle))


def network_path(cfg, config_dir):
    """Where the network weights live: the project first, then the bundled copy."""
    from module_options import analysis
    name = analysis(cfg)['annpra_network']
    candidate = Path(config_dir)/name
    if candidate.is_file() or Path(name).is_absolute():
        return candidate
    from nmrflow import ROOT
    bundled = ROOT/'resources'/name
    return bundled if bundled.is_file() else candidate


def standards_path(cfg, config_dir):
    from module_options import analysis
    return Path(config_dir)/analysis(cfg)['annpra_standards']


def load_standards(path):
    """Optional methanol/benzene reference shieldings for the MSTD descriptors."""
    from nmrflow import require
    path = Path(path)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    require(data.get('format') == 'annpra_standards' and data.get('version') == 1,
            'Unsupported ANN-PRA standards format: '+str(path))
    require(bool(data.get('source')), 'ANN-PRA standards must record where the numbers came from')
    shieldings = ['sigma_methanol_C', 'sigma_benzene_C']
    if 'sigma_TMS_C' in data:
        shieldings.append('sigma_TMS_C')
    for name in shieldings:
        require(type(data.get(name)) in (int, float) and math.isfinite(data[name]),
                'ANN-PRA standards need a finite '+name)
    for name in ('delta_methanol_C', 'delta_benzene_C'):
        data.setdefault(name, STANDARDS['MSTD'][name])
        require(isinstance(data[name], (int, float)) and math.isfinite(data[name]),
                'ANN-PRA standards need a finite '+name)
    return data


def basis_family(basis):
    """Valence family of a Pople basis: 6-31G(d,p) and 6-31G(d) share '6-31G'."""
    return basis.replace(' ', '').split('(')[0].lower()


def level_status(cfg, method, level='nmr'):
    """Compare the chosen NMR branch with the levels quoted for ANN-PRA."""
    from protocol_options import method_map
    if level == 'training':
        return {'method': method, 'level': level, 'levels': LEVELS,
                'functional': LEVELS['original_2013']['functional'],
                'basis': LEVELS['original_2013']['basis'],
                'solvent': LEVELS['original_2013']['solvent'],
                'matches': ['original_2013', 'second_2015'],
                'family_matches': ['original_2013', 'second_2015'],
                'exact_matches': ['original_2013'], 'functional_matches': ['original_2013', 'second_2015'],
                'status': 'level_matches_original_2013',
                'note': 'separate gas-phase GIAO mPW1PW91/6-31G(d) single point at the training level'}
    functional, basis, _ = method_map(cfg)[method]
    report = {'method': method, 'functional': functional, 'basis': basis, 'levels': LEVELS,
              'matches': [], 'family_matches': [], 'exact_matches': [], 'functional_matches': []}
    for name, level in LEVELS.items():
        if functional.lower() != level['functional'].lower():
            continue
        report['functional_matches'].append(name)
        if basis_family(basis) != basis_family(level['basis']):
            continue
        report['family_matches'].append(name)
        if basis.replace(' ', '').lower() == level['basis'].replace(' ', '').lower():
            report['exact_matches'].append(name)
    report['matches'] = list(report['family_matches'])
    if report['exact_matches']:
        report['status'] = 'level_matches_'+','.join(report['exact_matches'])
    elif report['family_matches']:
        report['status'] = 'level_family_matches_'+','.join(report['family_matches'])+'_but_not_exact'
    elif report['functional_matches']:
        report['status'] = 'functional_matches_'+','.join(report['functional_matches'])+'_basis_differs'
    else:
        report['status'] = 'level_not_reported'
    return report


TRAINING_LEVEL = {'functional': 'mPW1PW91', 'solvent': 'Gas Phase', 'basis': '6-31G(d)'}


def training_reference(cfg=None):
    """TMS reference of the ANN-PRA training level, via the fourth-set module."""
    from annpra_nmr import reference
    entry = reference(cfg)
    return {'kind': 'training_level', 'parameter_key': entry['parameter_key'],
            'TMS': dict(entry['TMS'])}


def training_shielding(cfg, output):
    """Weighted shieldings of method 04, the set that comes with the ann_pra switch."""
    from annpra_nmr import shielding
    return shielding(cfg, output)


def input_rows(cfg, output, config_dir, method, standards=None, level='nmr'):
    """Per-candidate carbon shifts: calculated (TMS and optional MSTD) plus measured."""
    from nmrflow import require
    import spectrum
    experiment, assignment = Path(config_dir)/cfg['experiment'], Path(config_dir)/cfg['assignments']
    require(experiment.is_file() and assignment.is_file(),
            'ANN-PRA needs the experimental shift and assignment tables')
    measured, mapping = read_table(experiment), read_table(assignment)
    require(bool(measured) and bool(mapping), 'Empty experimental/assignment tables')
    carbon = [row for row in measured if row['nucleus'] == 'C']
    require(len(carbon) >= 4, 'ANN-PRA needs at least four assigned 13C signals')
    require(all(row['signal'] for row in measured) and len({row['signal'] for row in measured}) == len(measured),
            'Duplicate/empty experimental signal')
    require(len({(row['candidate'],row['signal']) for row in mapping}) == len(mapping),
            'Duplicate assignment row')
    if level == 'training':
        reference = training_reference(cfg)
        shifts = training_shielding(cfg, output)
    else:
        reference = spectrum.reference(cfg, method)
        shifts = spectrum.weighted_shielding(cfg, output, method)
    lookup = {(row['candidate'], row['signal']): row for row in mapping}
    rows = {}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        rows[cid] = []
        used_atoms = set()
        for signal in carbon:
            require((cid, signal['signal']) in lookup, 'Missing 13C assignment '+cid+':'+signal['signal'])
            assigned = lookup[(cid, signal['signal'])]
            atoms = [int(value) for value in assigned['atoms'].split(';')]
            require(bool(atoms) and len(set(atoms)) == len(atoms), 'Invalid 13C equivalence group')
            require(not used_atoms.intersection(atoms), 'Duplicate 13C atom assignment for '+cid)
            used_atoms.update(atoms)
            require(all(atom in shifts[cid] and shifts[cid][atom][0] == 'C' for atom in atoms),
                    'Assignment element/index mismatch for '+cid+':'+signal['signal'])
            sigma = sum(shifts[cid][atom][1] for atom in atoms)/len(atoms)
            experimental = float(signal['ppm'])
            require(math.isfinite(experimental), 'Nonfinite experimental 13C shift')
            hybrid = (assigned.get('hybridization') or '').strip()
            require(hybrid in ('sp2', 'sp3'), 'ANN-PRA needs sp2/sp3 classification for '+signal['signal'])
            row = {'signal': signal['signal'], 'atoms': atoms, 'hybridization': hybrid,
                   'shielding_ppm': sigma, 'delta_exp_ppm': experimental,
                   'delta_calc_ppm': reference['TMS']['C']-sigma,
                   'delta_calc_mstd_ppm': None}
            if standards is not None:
                if hybrid == 'sp3':
                    row['delta_calc_mstd_ppm'] = (standards['sigma_methanol_C']-sigma
                                                  +standards['delta_methanol_C'])
                else:
                    row['delta_calc_mstd_ppm'] = (standards['sigma_benzene_C']-sigma
                                                  +standards['delta_benzene_C'])
            rows[cid].append(row)
    return rows, reference


def infer_carbon_hybridizations(geometry):
    """Infer sp3 vs sp2/sp carbon hybridization from 3D covalent coordination numbers."""
    from postprocess import bonded_neighbors
    neighbors = bonded_neighbors(geometry)
    return {idx: ('sp3' if len(neighbors[idx]) >= 4 else 'sp2')
            for idx, (el, *_) in enumerate(geometry, 1) if el == 'C'}


def _candidate_carbon_hybridizations(output, cid, charge=0):
    from nmr_assignment import classify_atoms
    geometry = _candidate_geometry(output, cid)
    if not geometry:
        return {}
    mol2 = Path(output)/cid/'sampling/molecule.mol2'
    classes = classify_atoms(geometry, mol2, charge)
    return {i: classes[i]['hybridization'] for i, (element, *_) in enumerate(geometry, 1) if element == 'C'}


def _candidate_geometry(output, cid):
    manifest = Path(output)/cid/'conformers.json'
    if not manifest.is_file():
        return None
    try:
        records = json.loads(manifest.read_text(encoding='utf-8')).get('records') or []
    except (ValueError, OSError):
        return None
    if records and records[0].get('geometry'):
        return records[0]['geometry']
    return None


def _candidate_carbon_equivalents(output, cid, charge=0):
    """Symmetry-equivalent carbon groups (1-based atoms) for assignment-free matching."""
    geometry = _candidate_geometry(output, cid)
    if not geometry:
        return []
    from nmr_assignment import detect_symmetry_groups
    mol2 = Path(output)/cid/'sampling/molecule.mol2'
    return [list(group['atoms']) for group in detect_symmetry_groups(geometry, mol2, charge)
            if group.get('element') == 'C' and len(group.get('atoms') or []) > 1]


def _match_sorted_carbons(exp_carbon, calc_carbon):
    """Monotonic order-preserving assignment minimizing squared shift residuals when exp < calc."""
    from nmr_assignment import match_sorted_groups
    if len(exp_carbon) < len(calc_carbon):
        return match_sorted_groups(exp_carbon, calc_carbon)
    k_len, n_len = len(exp_carbon), len(calc_carbon)
    if n_len == k_len:
        return list(range(n_len))
    inf = float('inf')
    prev = [(calc_carbon[i][2] - exp_carbon[0][1]) ** 2 if i <= n_len - k_len else inf for i in range(n_len)]
    parents = [[-1] * n_len for _ in range(k_len)]
    for k in range(1, k_len):
        curr = [inf] * n_len
        best_val, best_idx = inf, -1
        for i in range(k, n_len - (k_len - 1 - k)):
            if prev[i - 1] < best_val:
                best_val, best_idx = prev[i - 1], i - 1
            if best_idx >= 0:
                diff = calc_carbon[i][2] - exp_carbon[k][1]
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


def assignment_free_input_rows(cfg, output, config_dir, method, standards=None, level='nmr'):
    """Build ranked 13C ANN-PRA inputs directly from experiment shifts without assignments.csv."""
    from nmrflow import require
    import spectrum
    experiment = Path(config_dir)/cfg['experiment']
    require(experiment.is_file(), 'ANN-PRA needs the experimental shift table')
    measured = read_table(experiment)
    require(bool(measured), 'Empty experimental table')
    carbon = [row for row in measured if row['nucleus'] == 'C']
    require(len(carbon) >= 4, 'ANN-PRA needs at least four 13C experimental signals')
    require(all(row['signal'] for row in measured) and len({row['signal'] for row in measured}) == len(measured),
            'Duplicate/empty experimental signal')
    exp_carbon = []
    for row in carbon:
        ppm = float(row['ppm'])
        require(math.isfinite(ppm), 'Nonfinite experimental 13C shift')
        exp_carbon.append((row['signal'], ppm))
    exp_carbon.sort(key=lambda item: item[1], reverse=True)
    if level == 'training':
        reference = training_reference(cfg)
        shifts = training_shielding(cfg, output)
    else:
        reference = spectrum.reference(cfg, method)
        shifts = spectrum.weighted_shielding(cfg, output, method)
    rows, warnings, merged = {}, [], []
    for candidate in cfg['candidates']:
        cid = candidate['id']
        charge = candidate.get('charge', cfg.get('charge', 0))
        hybrids = _candidate_carbon_hybridizations(output, cid, charge)
        equivalents = _candidate_carbon_equivalents(output, cid, charge)
        group_of = {atom: index for index, atoms in enumerate(equivalents) for atom in atoms}
        seen = set()
        if equivalents:
            merged.append(f'assignment-free: 候选 {cid} 已合并等价碳组 '
                          + '; '.join('{' + ','.join(map(str, atoms)) + '}'
                                      for atoms in equivalents))
        calc_carbon = []
        for atom_idx, (el, sigma) in sorted(shifts[cid].items()):
            if el != 'C':
                continue
            group = group_of.get(atom_idx)
            if group is None:
                members = [atom_idx]
            else:
                if group in seen:
                    continue
                seen.add(group)
                members = [atom for atom in equivalents[group] if atom in shifts[cid]]
            sigma = sum(shifts[cid][atom][1] for atom in members)/len(members)
            delta_tms = reference['TMS']['C'] - sigma
            hybrid = hybrids.get(atom_idx) or ('sp2' if delta_tms >= 95.0 else 'sp3')
            calc_carbon.append((atom_idx, sigma, delta_tms, hybrid, members))
        require(len(calc_carbon) >= len(exp_carbon),
                f'实验 13C 信号数 ({len(exp_carbon)}) 多于候选 {cid} 计算碳数 ({len(calc_carbon)})，无法进行无归属匹配')
        calc_carbon.sort(key=lambda item: item[2], reverse=True)
        chosen_indices = _match_sorted_carbons(exp_carbon, calc_carbon)
        if len(calc_carbon) > len(exp_carbon):
            taken = set(chosen_indices)
            unmatched = [f'{calc_carbon[i][4]}' for i in range(len(calc_carbon)) if i not in taken]
            warnings.append(
                f'assignment-free: 实验 13C 信号数 ({len(exp_carbon)}) 少于候选 {cid} 计算碳数 ({len(calc_carbon)})；'
                f'已按单调最小残差匹配（SELF-02 余下未匹配的碳分组：{", ".join(unmatched)}）'
            )
        rows[cid] = []
        for (sig, exp_ppm), idx in zip(exp_carbon, chosen_indices):
            atom_idx, sigma, delta_tms, hybrid, members = calc_carbon[idx]
            mstd = None
            if standards is not None:
                if hybrid == 'sp3':
                    mstd = standards['sigma_methanol_C'] - sigma + standards['delta_methanol_C']
                else:
                    mstd = standards['sigma_benzene_C'] - sigma + standards['delta_benzene_C']
            rows[cid].append({
                'signal': sig, 'atoms': list(members), 'hybridization': hybrid,
                'shielding_ppm': sigma, 'delta_exp_ppm': exp_ppm,
                'delta_calc_ppm': delta_tms, 'delta_calc_mstd_ppm': mstd,
            })
    warnings = merged + warnings
    return rows, reference, warnings


def _paired(rows, key):
    """ESI convention: sort measured and calculated shifts descending, pair by position."""
    measured = sorted((row['delta_exp_ppm'] for row in rows), reverse=True)
    computed = sorted((row[key] for row in rows), reverse=True)
    return computed, measured


def descriptors(rows, key='delta_calc_ppm'):
    """The shift-error statistics of the published descriptor set that are reproducible."""
    from nmrflow import require
    require(len(rows) >= 4, 'ANN-PRA descriptors need at least four carbons')
    computed, measured = _paired(rows, key)
    errors = [value-measure for value, measure in zip(computed, measured)]
    count = len(errors)
    mean_error = sum(errors)/count
    sigma = math.sqrt(sum((value-mean_error)**2 for value in errors)/count)
    mean_measured = sum(measured)/count
    mean_computed = sum(computed)/count
    covariance = sum((x-mean_measured)*(y-mean_computed) for x, y in zip(measured, computed))
    variance = sum((x-mean_measured)**2 for x in measured)
    slope = covariance/variance if variance > 1e-12 else float('nan')
    intercept = mean_computed-slope*mean_measured
    residuals = sum((y-(slope*x+intercept))**2 for x, y in zip(measured, computed))
    total = sum((y-mean_computed)**2 for y in computed)
    return {'n': count, 'MAE': sum(abs(value) for value in errors)/count,
            'RMSE': math.sqrt(sum(value*value for value in errors)/count),
            'sigma': sigma, 'max_abs': max(abs(value) for value in errors),
            'slope': slope, 'intercept': intercept,
            'R2': 1.0-residuals/total if total > 1e-12 else float('nan'),
            'mean_signed_error': mean_error}


def descriptor_table(rows, standards_available):
    """TMS descriptors for every candidate, plus MSTD descriptors when possible."""
    table = {}
    for cid, signal_rows in rows.items():
        item = {'TMS': descriptors(signal_rows, 'delta_calc_ppm')}
        if standards_available:
            item['MSTD'] = descriptors(signal_rows, 'delta_calc_mstd_ppm')
        table[cid] = item
    return table


def _error_statistics(errors):
    """MAE / sample standard deviation / largest absolute error of one half."""
    count = len(errors)
    absolute = [abs(value) for value in errors]
    mean = sum(absolute)/count
    variance = sum((value-mean)**2 for value in absolute)/(count-1) if count > 1 else 0.0
    return {'MAE': mean, 's': math.sqrt(variance), 'MaxErr': max(absolute)}


def _regression(measured, computed):
    """Least squares of computed on measured, as the calculator's own cells do."""
    count = len(measured)
    sum_x, sum_y = sum(measured), sum(computed)
    sum_xy = sum(x*y for x, y in zip(measured, computed))
    sum_xx = sum(x*x for x in measured)
    denominator = count*sum_xx-sum_x*sum_x
    if abs(denominator) <= 1e-12:
        return float('nan'), float('nan')
    slope = (count*sum_xy-sum_x*sum_y)/denominator
    return slope, (sum_y-slope*sum_x)/count


def _pearson_square(measured, computed):
    count = len(measured)
    mean_x, mean_y = sum(measured)/count, sum(computed)/count
    covariance = sum((x-mean_x)*(y-mean_y) for x, y in zip(measured, computed))
    variance_x = sum((x-mean_x)**2 for x in measured)
    variance_y = sum((y-mean_y)**2 for y in computed)
    if variance_x <= 1e-12 or variance_y <= 1e-12:
        return float('nan')
    return (covariance/math.sqrt(variance_x*variance_y))**2


def esi_descriptors(rows, references):
    """The 18 descriptors the published calculator feeds its network, in its order.

    Nine statistics of the 13C shift error against the multi-standard references
    (benzene for sp2, methanol for sp3 carbon), then the same nine against TMS.
    The pairing is by rank, not by atom: measured shifts are sorted descending and
    so are the calculated ones, which is what the calculator's LARGE/SMALL pair of
    columns does.
    """
    from nmrflow import require
    require(len(rows) >= 4, 'ANN-PRA descriptors need at least four carbons')
    needed = ('TMS', 'sp2', 'sp3', 'delta_benzene_C', 'delta_methanol_C')
    require(all(key in references for key in needed),
            'ANN-PRA references must carry '+', '.join(needed))
    measured = sorted((row['delta_exp_ppm'] for row in rows), reverse=True)
    values = {}
    for suffix, standard in (('_MSTD', 'MSTD'), ('_TMS', 'TMS')):
        computed = []
        for row in rows:
            shielding = row['shielding_ppm']
            if standard == 'TMS':
                computed.append(references['TMS']-shielding)
            else:
                sp2 = row['hybridization'] == 'sp2'
                reference = references['sp2'] if sp2 else references['sp3']
                delta_reference = references['delta_benzene_C'] if sp2 else references['delta_methanol_C']
                computed.append(reference-shielding+delta_reference)
        computed.sort(reverse=True)
        values.update({name+suffix: value for name, value in
                       _error_statistics([c-m for c, m in zip(computed, measured)]).items()})
        slope, intercept = _regression(measured, computed)
        require(math.isfinite(slope) and abs(slope) > 1e-9,
                'ANN-PRA regression slope is degenerate for '+suffix.lstrip('_'))
        corrected = [(value-intercept)/slope for value in computed]
        corrected_errors = [c-m for c, m in zip(corrected, measured)]
        values['R2'+suffix] = _pearson_square(measured, computed)
        values['m'+suffix] = slope
        values['b'+suffix] = intercept
        values['CMAE'+suffix] = _error_statistics(corrected_errors)['MAE']
        values['Cs'+suffix] = _error_statistics(corrected_errors)['s']
        values['CMaxErr'+suffix] = _error_statistics(corrected_errors)['MaxErr']
    return {name: values[name] for name in DESCRIPTORS_ESI}


def esi_table(rows, references):
    """The ESI descriptor vector of every candidate."""
    return {cid: esi_descriptors(signal_rows, references)
            for cid, signal_rows in rows.items()}


def residual_gate(rows, calibration):
    """C-only unscaled Gaussian/t score as a transparent stand-in for the ANN gate."""
    from postprocess import student_tail
    usable = 'unscaled' in calibration
    scores = {}
    for cid, signal_rows in rows.items():
        errors = [row['delta_calc_ppm']-row['delta_exp_ppm'] for row in signal_rows]
        item = {'signals': len(signal_rows),
                'MAE_ppm': sum(abs(value) for value in errors)/len(errors),
                'RMSE_ppm': math.sqrt(sum(value*value for value in errors)/len(errors)),
                'log_likelihood': None}
        if usable:
            logs = []
            for row, error in zip(signal_rows, errors):
                mu, sigma, df = calibration['unscaled']['C_'+row['hybridization']]
                tail = student_tail((error-mu)/sigma, df if calibration.get('use_fractional_df') else int(df))
                if tail <= 0:
                    logs = []
                    break
                logs.append(math.log(tail))
            item['log_likelihood'] = sum(logs) if logs else None
        scores[cid] = item
    valid = usable and all(item['log_likelihood'] is not None for item in scores.values())
    if valid and len(scores) >= 2:
        top = max(item['log_likelihood'] for item in scores.values())
        weights = {cid: math.exp(item['log_likelihood']-top) for cid, item in scores.items()}
        total = sum(weights.values())
        for cid, item in scores.items():
            item['C_unscaled_pattern_percent'] = 100*weights[cid]/total
    else:
        for item in scores.values():
            item['C_unscaled_pattern_percent'] = None
    return scores


def _activate(values, name):
    from nmrflow import require
    if name == 'tanh':
        return [math.tanh(value) for value in values]
    if name == 'logistic':
        return [1.0/(1.0+math.exp(-value)) for value in values]
    if name == 'linear':
        return list(values)
    require(False, 'Unsupported activation: '+str(name))


def load_network(path):
    from nmrflow import require
    path = Path(path)
    require(path.is_file(), 'ANN-PRA network weights missing: '+str(path))
    data = json.loads(path.read_text(encoding='utf-8'))
    require(data.get('format') == 'annpra_network' and data.get('version') == 1,
            'Unsupported ANN-PRA network format')
    require(bool(data.get('source')), 'ANN-PRA network must record where the weights came from')
    spec = data.get('input') or {}
    require(spec.get('kind') == 'annpra_descriptors',
            'ANN-PRA networks consume shift-error descriptors, not per-nucleus deltas')
    names = spec.get('names')
    require(isinstance(names, list) and names and len(set(names)) == len(names),
            'ANN-PRA network must declare the descriptor names it consumes, in order')
    unsupported = [name for name in names if name not in PRODUCIBLE_DESCRIPTORS]
    require(not unsupported,
            'These descriptors are not produced by this module: '+', '.join(unsupported)+
            ' (reproducible set: '+', '.join(DESCRIPTORS_ESI)+')')
    published = spec.get('standard')
    require(published in (None, 'tms', 'mstd'), 'ANN-PRA descriptors need a tms or mstd standard')
    normalization = data.get('normalization')
    if normalization:
        minimum, maximum = normalization.get('min'), normalization.get('max')
        require(isinstance(minimum, list) and isinstance(maximum, list)
                and len(minimum) == len(names) and len(maximum) == len(names),
                'ANN-PRA normalization must carry one min/max per declared descriptor')
    layers = list(data.get('hidden') or [])+[data.get('output') or {}]
    require(len(layers) >= 2, 'ANN-PRA network needs at least one hidden layer and an output')
    normalized = []
    for layer in layers:
        weights, bias = layer.get('weights'), layer.get('bias')
        require(isinstance(weights, list) and weights and isinstance(bias, list),
                'Each ANN-PRA layer needs weights and bias')
        require(all(isinstance(row, list) and row and len(row) == len(weights[0]) for row in weights),
                'ANN-PRA layer weight matrix is ragged')
        require(len(weights) == len(bias), 'ANN-PRA layer bias must match its output count')
        normalized.append({'weights': [[float(value) for value in row] for row in weights],
                           'bias': [float(value) for value in bias],
                           'activation': layer.get('activation', 'linear')})
    classes = list(data.get('classes') or [])
    require(bool(classes) and len(classes) == len(normalized[-1]['weights']),
            'ANN-PRA class labels must match the output width')
    data['layers'] = normalized
    data['classes'] = classes
    return data


def forward(network, vector):
    from nmrflow import require
    values = [float(value) for value in vector]
    for index, layer in enumerate(network['layers']):
        require(len(layer['weights'][0]) == len(values),
                'ANN-PRA layer {} expects {} inputs, got {}'.format(
                    index, len(layer['weights'][0]), len(values)))
        values = _activate([sum(weight*value for weight, value in zip(row, values))+offset
                            for row, offset in zip(layer['weights'], layer['bias'])],
                           layer['activation'])
    return values


def _descriptor_vector(network, entry, cid):
    """Pull the declared descriptors out of one candidate's table, in order."""
    from nmrflow import require
    spec = network['input']
    names = spec['names']
    published = spec.get('standard')
    if published and not all(name in entry for name in names):
        key = 'TMS' if published == 'tms' else 'MSTD'
        require(key in entry, 'MSTD descriptors requested but the standards file is missing')
        entry = entry[key]
    vector = []
    for name in names:
        value = entry.get(name)
        require(value is not None and math.isfinite(value),
                'Descriptor '+name+' is undefined for '+cid)
        vector.append(value)
    normalization = network.get('normalization') or {}
    minimum, maximum = normalization.get('min'), normalization.get('max')
    if minimum and maximum:
        require(len(minimum) == len(vector) and len(maximum) == len(vector),
                'Normalization length mismatch')
        for index, (low, high) in enumerate(zip(minimum, maximum)):
            require(high-low > 1e-12, 'Normalization range is empty for descriptor '+names[index])
            vector[index] = 2.0*(vector[index]-low)/(high-low)-1.0
    else:
        mean, scale = normalization.get('mean'), normalization.get('scale')
        if mean and scale:
            require(len(mean) == len(vector) and len(scale) == len(vector),
                    'Normalization length mismatch')
            vector = [(value-mu)/sd for value, mu, sd in zip(vector, mean, scale)]
    return vector, entry


def network_scores(network, table):
    """Run the loaded network per candidate over its descriptor vector."""
    scores = {}
    for cid, entry in table.items():
        vector, used = _descriptor_vector(network, entry, cid)
        outputs = forward(network, vector)
        mapped = ([(value+1.0)/2.0 for value in outputs]
                  if network['layers'][-1]['activation'] == 'tanh' else list(outputs))
        class_scores = dict(zip(network['classes'], mapped))
        bounds = network.get('normalization') or {}
        scores[cid] = {'descriptors': {name: used.get(name) for name in network['input']['names']},
                       'outputs': {label: value for label, value in zip(network['classes'], outputs)},
                       'class_scores': class_scores,
                       'classification': network['classes'][max(range(len(outputs)), key=lambda i:outputs[i])],
                       'outside_training_range': [name for name,value in zip(network['input']['names'],vector)
                                                  if abs(value)>1] if bounds.get('min') else [],
                       'correct_class_score': class_scores.get('correct')}
    return scores


def _publish_export(pending, final):
    if final.exists():
        final.rename(final.parent/(final.name+'_previous_'+time.strftime('%Y%m%d_%H%M%S')+'_'+pending.name[-6:]))
    from project_views import publish_directory
    publish_directory(pending, final)


def _fallback_calibration(cfg, method, parameters):
    from protocol_options import method_map
    from solvent_options import sts_parameter_key
    if method == '04':
        import annpra_nmr
        return parameters.get('dp4', {}).get(annpra_nmr.parameter_key(), {})
    entry = method_map(cfg).get(method)
    if entry is None:
        return {}
    func, basis, kind = entry
    if kind == 'dp4plus':
        return parameters.get('dp4', {}).get(func + '|PCM|' + basis, {})
    if kind == 'sts':
        return parameters.get('sts', {}).get(sts_parameter_key(cfg.get('solvent', 'chloroform')), {})
    return {}


def descriptor_references(mode, network, standards, reference):
    from nmrflow import require
    embedded = (network or {}).get('references')
    if mode == 'network':
        require(embedded, 'ANN-PRA reference source network needs a network with references')
    if mode == 'standards':
        require(standards is not None, 'ANN-PRA reference source standards needs a standards file')
    if mode == 'standards' or (mode == 'auto' and standards is not None
                               and ('sigma_TMS_C' in standards or not embedded)):
        return 'standards', {'TMS': standards.get('sigma_TMS_C', reference['TMS']['C']),
                             'sp2': standards['sigma_benzene_C'], 'sp3': standards['sigma_methanol_C'],
                             'delta_benzene_C': standards['delta_benzene_C'],
                             'delta_methanol_C': standards['delta_methanol_C']}
    if embedded:
        return 'network', embedded
    return None, None


def export_all(cfg, output, config_dir, destination=None):
    """Write the descriptor table, the residual gate and (if present) network outputs."""
    from nmrflow import require, ROOT, save
    from module_options import analysis
    from postprocess import write_csv
    output, config_dir = Path(output), Path(config_dir)
    settings = analysis(cfg)
    reference_mode = settings['annpra_reference_source']
    network_file = network_path(cfg, config_dir)
    if reference_mode == 'network':
        network = load_network(network_file)
        require(network.get('references'), 'ANN-PRA reference source network needs a network with references')
    else:
        network = None
    standards = None
    if reference_mode == 'standards':
        standards = load_standards(standards_path(cfg, config_dir))
        require(standards is not None, 'ANN-PRA reference source standards needs a standards file')
    method, level = settings['annpra_method'], settings['annpra_level']
    if level == 'training':
        from annpra_nmr import NUMBER
        method = NUMBER
    final = Path(destination) if destination is not None else output/'module_exports/ann_pra'
    parent = final.parent
    parent.mkdir(parents=True, exist_ok=True)
    experiment, assignments = config_dir/cfg['experiment'], config_dir/cfg['assignments']
    if not experiment.is_file():
        status = {'status':'awaiting_experimental_data','method':method,
                  'needed':[str(experiment),str(assignments)],
                  'note':'Shielding calculations are retained. Supply experiment and assignments, then run 03.'}
    elif sum(row['nucleus'] == 'C' for row in read_table(experiment)) < 4:
        status = {'status': 'insufficient_signals', 'method': method,
                  'note': 'ANN-PRA needs at least four 13C experimental signals.'}
    else:
        status = None
    if status:
        pending = Path(tempfile.mkdtemp(prefix='.ann_pra_pending_', dir=str(parent)))
        save(pending/'annpra_status.json', status)
        from annpra_tables import write_bundle
        write_bundle(pending,cfg,output,method)
        _publish_export(pending,final)
        print('ANN-PRA: '+status['note'])
        return status
    parameters = calibration_profiles.parameters(cfg, ROOT)
    if reference_mode == 'auto':
        standards = parameters.get('annpra') if method == '04' else None
        if standards is None:
            standards = load_standards(standards_path(cfg, config_dir))
    assignment_warnings = []
    if assignments.is_file():
        assignment_mode = 'explicit_assignments'
        rows, reference = input_rows(cfg, output, config_dir, method, standards, level)
    else:
        assignment_mode = 'assignment_free_ranked'
        rows, reference, assignment_warnings = assignment_free_input_rows(cfg, output, config_dir, method, standards, level)
    branch = next((item for item in cfg['postprocessing'] if item['method'] == method), None)
    if branch is not None:
        group = {'dp4': 'dp4_classic', 'dp4plus': 'dp4', 'sts': 'sts'}[branch['kind']]
        calibration = parameters[group].get(branch['parameter_key'])
        require(calibration is not None, 'Unknown calibration key '+branch['parameter_key'])
    else:
        calibration = _fallback_calibration(cfg, method, parameters)
    gate = residual_gate(rows, calibration)
    gate_note = ('C-only unscaled Gaussian/t model; not ANN-PRA' if 'unscaled' in calibration
                 else 'branch carries no unscaled C parameters; gate reports MAE/RMSE only')
    if network is None and network_file.is_file():
        network = load_network(network_file)
    if network is None and settings['annpra_requires_network']:
        require(False, 'ANN-PRA strict mode needs the network weights: '+str(network_file))
    reference_source, references = descriptor_references(reference_mode, network, standards, reference)
    names = network['input']['names'] if network is not None else []
    published = bool(names) and all(name in DESCRIPTORS_ESI for name in names)
    if published:
        require(references is not None, 'The published descriptors need their reference shieldings')
        table = esi_table(rows, references)
    else:
        descriptor_rows = rows
        if reference_source == 'standards' and 'sigma_TMS_C' in standards:
            descriptor_rows = {cid: [dict(row, delta_calc_ppm=references['TMS']-row['shielding_ppm'])
                                     for row in signals] for cid, signals in rows.items()}
        table = descriptor_table(descriptor_rows, standards is not None)
    status, scores = ('network_weights_loaded' if network is not None else 'network_weights_missing'), {}
    if network is not None:
        scores = network_scores(network, table)
    pending = Path(tempfile.mkdtemp(prefix='.ann_pra_pending_', dir=str(parent)))
    shift_rows = []
    for cid, signal_rows in rows.items():
        for row in signal_rows:
            shift_rows.append({'candidate': cid, 'signal': row['signal'],
                               'atoms': ';'.join(str(atom) for atom in row['atoms']),
                               'hybridization': row['hybridization'],
                               'shielding_ppm': row['shielding_ppm'],
                               'delta_calc_ppm': row['delta_calc_ppm'],
                               'delta_calc_mstd_ppm': row['delta_calc_mstd_ppm'],
                               'delta_network_tms_ppm': references['TMS']-row['shielding_ppm'] if references else None,
                               'delta_network_mstd_ppm': (references['sp2' if row['hybridization']=='sp2' else 'sp3']
                                   -row['shielding_ppm']+references['delta_benzene_C' if row['hybridization']=='sp2' else 'delta_methanol_C']) if references else None,
                               'delta_exp_ppm': row['delta_exp_ppm'],
                               'delta_diff_ppm': row['delta_calc_ppm']-row['delta_exp_ppm']})
    # Preserve the trained network's additive MSTD descriptors. Two-point
    # scaling is a separate, directly inspectable shift for the same level.
    if standards and standards.get('scales'):
        for row in shift_rows:
            scale = standards['scales'][row['hybridization']]
            row['delta_two_point_ppm'] = (standards['sigma_TMS_C'] - row['shielding_ppm']) / scale
    write_csv(pending/'annpra_shifts.csv', list(shift_rows[0]), shift_rows)
    descriptor_rows = []
    if published:
        for cid, item in table.items():
            record = {'candidate': cid}
            record.update({name: item[name] for name in names})
            descriptor_rows.append(record)
    else:
        for cid, standards_table in table.items():
            for standard, item in standards_table.items():
                record = {'candidate': cid, 'standard': standard}
                record.update(item)
                descriptor_rows.append(record)
    write_csv(pending/'annpra_descriptors.csv', list(descriptor_rows[0]), descriptor_rows)
    summary = []
    for cid, item in gate.items():
        row = {'candidate': cid, 'C_signals': item['signals'], 'MAE_ppm': item['MAE_ppm'],
               'RMSE_ppm': item['RMSE_ppm'],
               'C_unscaled_pattern_percent': item['C_unscaled_pattern_percent'],
               'annpra_correct_class_score': scores.get(cid, {}).get('correct_class_score'),
               'annpra_incorrect_class_score': scores.get(cid, {}).get('class_scores',{}).get('incorrect'),
               'annpra_correct_raw': scores.get(cid, {}).get('outputs',{}).get('correct'),
               'annpra_incorrect_raw': scores.get(cid, {}).get('outputs',{}).get('incorrect'),
               'annpra_classification': scores.get(cid, {}).get('classification'),
               'outside_training_range': ';'.join(scores.get(cid, {}).get('outside_training_range',[]))}
        summary.append(row)
    write_csv(pending/'annpra_summary.csv', list(summary[0]), summary)
    protocol = {'protocol': 'ANN_PRA_quality_gate', 'method': method,
                'population_orca_solvation': cfg.get('orca_solvation',{'model':'gas'}),
                'population_solvent': cfg.get('solvent','chloroform') if cfg.get('orca_solvation') else None,
                'calibration': cfg.get('calibration', 'official'),
                'two_point_scales': (standards or {}).get('scales'),
                'reference': reference, 'level': level_status(cfg, method, level),
                'input_kind': ('the 18 published 13C shift-error statistics'
                               if published else 'C-only shift-error statistics (reproducible subset)'),
                'descriptors': {'produced': names if published else DESCRIPTORS,
                                'not_reproduced': MISSING_DESCRIPTORS,
                                'standards_available': references is not None,
                                'reference_source': reference_source,
                                'references': references,
                                'tables': ['annpra_shifts.csv', 'annpra_descriptors.csv']},
                'network': {'path': str(network_file), 'status': status,
                            'sha256': digest_file(network_file) if network else None,
                            'geometry_level': network.get('geometry_level') if network else None,
                            'output_mapping': network.get('output_mapping') if network else None,
                            'source': ANN_PRA_SOURCE, 'second_generation': SECOND_GENERATION,
                            'tandem_source': TANDEM_SOURCE},
                'shielding_source': ('dedicated training-level single point'
                                     if level == 'training' else 'NMR branch '+method),
                'residual_gate': gate_note,
                'assignment_mode': assignment_mode,
                'assignment_warnings': assignment_warnings,
                'inputs_sha256': {'experiment':digest_file(experiment),
                                  'assignments':digest_file(assignments) if assignments.is_file() else None},
                'scores': scores,
                'shift_columns': {'delta_calc_ppm':'TMS reference of the actual NMR calibration branch',
                                  'delta_network_tms_ppm':'TMS reference used for ANN-PRA descriptors',
                                  'delta_network_mstd_ppm':'MSTD references used for ANN-PRA descriptors'},
                'limitations': list(LIMITATIONS)}
    save(pending/'annpra_protocol.json', protocol)
    save(pending/'annpra_status.json', {'status':'complete','method':method,'network_status':status})
    from annpra_tables import write_bundle
    write_bundle(pending,cfg,output,method,summary,shift_rows,descriptor_rows,protocol)
    _publish_export(pending,final)
    if status != 'network_weights_loaded':
        print('ANN-PRA: network weights missing ('+str(network_file)+'); wrote the descriptor table '
              'and the residual gate only', flush=True)


def digest_file(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
