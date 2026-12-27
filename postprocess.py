"""Identity-preserving exports and audited DP4+/STS formula implementations."""
import csv
import json
import calibration_profiles
import orca7
import math
from pathlib import Path
import tempfile
import time

from nmrflow import (ROOT, require, save, digest, rms, manifest_matches_config,
                     parse_locked_ch2_carbons, resolve_ch2_pairing, select_primary_method)


def table(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write_csv(path, columns, rows):
    with Path(path).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)


def verify_nmr_source(log, method=None):
    """Validate the actual generated input as well as the accepted output."""
    log=Path(log)
    receipt=log.parent/'receipt.json'
    require(receipt.is_file(), 'NMR stage receipt/hash mismatch')
    record=json.loads(receipt.read_text(encoding='utf-8'))
    expected_stage = method
    require(record.get('stage')==expected_stage and record.get('output_sha256')==digest(log)
            and log.with_suffix('.inp').is_file()
            and record.get('input_sha256')==digest(log.with_suffix('.inp')),
            'NMR stage receipt/input/output hash mismatch')


def beta_fraction(a, b, x):
    """Lentz continued fraction for the regularized incomplete beta."""
    qab, qap, qam = a+b, a+1, a-1
    c, d = 1.0, 1-qab*x/qap
    if abs(d) < 1e-300:
        d = 1e-300
    d, h = 1/d, 1/d
    for m in range(1, 10001):
        aa = m*(b-m)*x/((qam+2*m)*(a+2*m))
        d, c = 1+aa*d, 1+aa/c
        if abs(d) < 1e-300:
            d = 1e-300
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1/d
        h *= d*c
        aa = -(a+m)*(qab+m)*x/((a+2*m)*(qap+2*m))
        d, c = 1+aa*d, 1+aa/c
        if abs(d) < 1e-300:
            d = 1e-300
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1/d
        factor = d*c
        h *= factor
        if abs(factor-1) < 3e-14:
            return h
    raise ValueError('Incomplete beta did not converge')


def student_tail(x, df):
    """One-sided Student-t survival at abs(x), equivalent to Excel TDIST(x,df,1)."""
    require(df > 0 and math.isfinite(x), 'Invalid t distribution argument')
    x = abs(x)
    if x == 0:
        return .5
    z = df/(df+x*x)
    a, b = df/2, .5
    if z == 0:
        return 0.0
    if z == 1:
        return .5
    factor = math.exp(math.lgamma(a+b)-math.lgamma(a)-math.lgamma(b)+a*math.log(z)+b*math.log1p(-z))
    if z < (a+1)/(a+b+2):
        val = factor*beta_fraction(a,b,z)/a
    else:
        val = 1-factor*beta_fraction(b,a,1-z)/b
    return max(0.0, min(.5, val/2))


def log_student_tail(x, df):
    """Natural log of one-sided Student-t tail, falling back to asymptotic series on underflow."""
    require(df > 0 and math.isfinite(x), 'Invalid t distribution argument')
    val = student_tail(x, df)
    if val > 0.0:
        return math.log(val), False
    x = abs(x)
    log_z = math.log(df) - 2.0 * math.log(math.hypot(x, math.sqrt(df)))
    log_p = (math.lgamma((df + 1.0) / 2.0) - math.lgamma(df / 2.0)
             - 0.5 * math.log(math.pi) - math.log(df)
             + (df / 2.0) * log_z)
    return min(math.log(0.5), log_p), True


def log_normal_two_tailed(z):
    """Natural log of two-tailed standard normal tail, with asymptotic fallback on underflow."""
    require(math.isfinite(z) and z >= 0.0, 'Invalid normal tail argument')
    val = math.erfc(z / math.sqrt(2.0))
    if val > 0.0:
        return math.log(val), False
    log_p = -0.5 * z * z - math.log(z) - 0.5 * math.log(math.pi / 2.0)
    return min(0.0, log_p), True


class FitUnavailable(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def linear_fit(x, y):
    require(len(x) == len(y) and all(math.isfinite(v) for v in (*x, *y)), 'Invalid regression input')
    if len(x) < 3:
        raise FitUnavailable('insufficient_signals', 'At least three assigned signals per fitted nucleus required')
    mx, my = sum(x)/len(x), sum(y)/len(y)
    denominator = sum((v-mx)**2 for v in x)
    if denominator <= 1e-15 or all(v == y[0] for v in y):
        raise FitUnavailable('degenerate_zero_variance', 'Degenerate regression: zero variance')
    slope = sum((a-mx)*(b-my) for a,b in zip(x,y))/denominator
    if abs(slope) <= 1e-12:
        raise FitUnavailable('degenerate_zero_slope', 'Zero regression slope')
    return slope, my-slope*mx


def normalize(log_values):
    m = max(log_values.values())
    require(math.isfinite(m), 'All likelihoods underflow; parameter/data check required')
    factors = {k: math.exp(v-m) for k,v in log_values.items()}
    total = sum(factors.values())
    return {k:100*v/total for k,v in factors.items()}


def _sts_predictions(rows, params):
    predictions = []
    for row in rows:
        kind, heavy = row['carbon_type'], row['heavy_atom'] or 'None'
        require(kind in params['scale'], 'Unknown STS carbon type '+kind)
        value = row['shielding']
        if heavy != 'None':
            key = kind+'|'+heavy
            require(key in params['heavy'], 'Unsupported STS heavy-atom correction '+key)
            a,b = params['heavy'][key]
            value = a*value+b
        a,b = params['scale'][kind]
        predictions.append(a*value+b)
    return predictions


def _branch_fits(kind, data, params):
    """Keep a nucleus comparable only when it is scoreable for every candidate."""
    fits, status = {}, {}
    for nucleus in (('C',) if kind == 'sts' else ('C', 'H')):
        per_candidate = {}
        for cid, rows in data.items():
            subset = [row for row in rows if row['nucleus'] == nucleus]
            record = {'signal_count': len(subset)}
            per_candidate[cid] = record
            if len(subset) < 3:
                record['status'] = 'insufficient_signals'
                continue
            exp = [row['experimental_ppm'] for row in subset]
            shifts = [row['shielding'] for row in subset]
            if kind == 'dp4plus':
                require(all(row['hybridization'] in ('sp2', 'sp3') for row in subset),
                        'DP4+ requires sp2/sp3 classification for every C/H signal')
                shifts = [params['TMS'][nucleus] - value for value in shifts]
            try:
                if kind == 'sts':
                    shifts = _sts_predictions(subset, params)
                    slope, intercept = 1., 0.  # Scheme C is already calibrated
                else:
                    slope, intercept = linear_fit(exp, shifts)
            except FitUnavailable as exc:
                record.update(status=exc.status, reason=str(exc))
            else:
                record['status'] = 'scoreable'
                fits[cid, nucleus] = (subset, shifts, slope, intercept)
        failed = {record['status'] for record in per_candidate.values() if record['status'] != 'scoreable'}
        objective = 'scoreable' if per_candidate and not failed else (
            next(iter(failed)) if len(failed) == 1 else 'unscoreable')
        status[nucleus] = {'status': objective, 'candidates': per_candidate}
    return {key: value for key, value in fits.items() if status[key[1]]['status'] == 'scoreable'}, status


def dp4plus(data, params, *, assessment=None):
    """Workbook convention: regress calculated shifts on experimental, then invert."""
    eligible, status = assessment if assessment is not None else _branch_fits('dp4plus', data, params)
    log_scores, detail = {}, {}
    underflow_count = 0
    for cid in data:
        scores = {'H_scaled':0.0,'H_unscaled':0.0,'C_scaled':0.0,'C_unscaled':0.0}
        used = set()
        fit_info = {}
        for element in ('H','C'):
            if (cid, element) not in eligible:
                continue
            used.add(element)
            subset, unscaled, slope, intercept = eligible[cid, element]
            fit_info[element] = {'slope':slope,'intercept':intercept}
            for row, u in zip(subset, unscaled):
                hybrid = row['hybridization']
                require(hybrid in ('sp2','sp3'), 'DP4+ requires sp2/sp3 classification for every C/H signal')
                mu, sigma, df = params['unscaled'][element+'_'+hybrid]
                s_sigma, s_df = params['scaled'][element]
                error_u = u-row['experimental_ppm']
                error_s = (u-intercept)/slope-row['experimental_ppm']
                # Excel's legacy TDIST truncates degrees of freedom to integers.
                lpu, u_clamped = log_student_tail((error_u-mu)/sigma, df if params.get('use_fractional_df') else int(df))
                lps, s_clamped = log_student_tail(error_s/s_sigma,s_df)
                underflow_count += int(u_clamped) + int(s_clamped)
                scores[element+'_unscaled'] += lpu
                scores[element+'_scaled'] += lps
        scores = {k:v for k,v in scores.items() if k[0] in used}
        for element in used:
            scores[element+'_combined'] = scores[element+'_scaled']+scores[element+'_unscaled']
        if used:
            scores['all_combined'] = sum(scores[e+'_combined'] for e in used)
        log_scores[cid] = scores
        detail[cid] = {'fits':fit_info,'log_likelihoods':scores}
    keys = next(iter(log_scores.values()), {})
    return {'probabilities_percent':{k:normalize({c:v[k] for c,v in log_scores.items()}) for k in sorted(keys)},
            'details':detail,'underflow_asymptotic_count':underflow_count,'nuclei':status}


def dp4(data, params, *, assessment=None):
    """Classic Goodman DP4: internally scaled errors and Gaussian two-tailed probabilities.

    Fitting raw shieldings and inverting is algebraically equivalent to fitting
    TMS-referenced shifts and inverting; the reference cancels from this model.
    """
    eligible, status = assessment if assessment is not None else _branch_fits('dp4', data, params)
    scores, fits = {}, {}
    underflow_count = 0
    for cid in data:
        scores[cid],fits[cid] = {},{}
        for nucleus in ['C','H']:
            if (cid, nucleus) not in eligible:
                continue
            subset, _, slope, intercept = eligible[cid, nucleus]
            logs = []
            for row in subset:
                error = (row['shielding']-intercept)/slope-row['experimental_ppm']
                z = abs((error-params['mean'][nucleus])/params['sigma'][nucleus])
                log_p, clamped = log_normal_two_tailed(z)
                underflow_count += int(clamped)
                logs.append(log_p)
            scores[cid][nucleus] = sum(logs)
            fits[cid][nucleus] = {'slope':slope,'intercept':intercept}
        if scores[cid]:
            scores[cid]['combined'] = sum(scores[cid].values())
    keys = next(iter(scores.values()), {})
    return {'probabilities_percent':{k:normalize({c:v[k] for c,v in scores.items()}) for k in sorted(keys)},
            'fits':fits,'model':'Classic DP4, Goodman normal-error model',
            'underflow_asymptotic_count':underflow_count,'nuclei':status}


def sts(data, params, *, assessment=None):
    eligible, status = assessment if assessment is not None else _branch_fits('sts', data, params)
    if not eligible:
        return {cid: {'status': status['C']['status'], 'fit': detail}
                for cid, detail in status['C']['candidates'].items()}
    result, logp = {}, {}
    underflow_count = 0
    for cid in data:
        subset, predictions, slope, intercept = eligible[cid, 'C']
        exp = [r['experimental_ppm'] for r in subset]
        fitted = [slope*p+intercept for p in predictions]
        errors = [f-e for f,e in zip(fitted,exp)]
        logs = []
        for row,error in zip(subset,errors):
            dist = params['buckets'][row['carbon_type']]['error_dist']
            z = (error-dist['student_t_loc_ppm'])/dist['student_t_scale_ppm']
            log_tail, clamped = log_student_tail(z,dist['student_t_df'])
            underflow_count += int(clamped)
            logs.append(math.log(2.0) + log_tail)
        logp[cid] = sum(logs)
        result[cid] = {'MAE':sum(abs(e) for e in errors)/len(errors),
                       'RMSE':math.sqrt(sum(e*e for e in errors)/len(errors)),
                       'Pmean':math.exp(sum(logs)/len(logs)), 'slope':slope,'intercept':intercept,
                       'underflow_asymptotic_count':underflow_count,
                       'calibrated_residuals': [
                           {'signal': row.get('signal', 'C{}'.format(index)), 'nucleus': 'C', 'experimental_ppm': observed,
                            'fitted_ppm': predicted, 'residual_ppm': error, 'atoms':row['atoms'],
                            'bucket':row['carbon_type'], 'p_two_sided':math.exp(logs[index-1]),
                            'source_pool':params['buckets'][row['carbon_type']]['error_dist']['source_pool']}
                           for index, (row, observed, predicted, error) in enumerate(zip(subset, exp, fitted, errors), 1)
                       ]}
    relative = normalize(logp)
    for cid in result:
        result[cid]['Prel_percent'] = relative[cid]
    return result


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


def find_diastereotopic_h_pairs(geometry):
    """Identify sp3 CH2 geminal proton pairs [(c_idx, h1, h2), ...] (1-based)."""
    neighbors = bonded_neighbors(geometry)
    pairs = []
    for idx, (el, *_) in enumerate(geometry, 1):
        if el != 'C':
            continue
        nbrs = neighbors[idx]
        if len(nbrs) != 4:
            continue
        hs = sorted(n for n in nbrs if geometry[n - 1][0] == 'H')
        if len(hs) == 2:
            pairs.append((idx, hs[0], hs[1]))
    return pairs


def assemble_shifts(exp, mapping, averaged, cfg):
    """Pair each experimental signal with its assigned atom's averaged shielding per method."""
    assembled = {}
    for method in cfg['methods']:
        method_mapping = mapping[method] if isinstance(mapping, dict) else mapping
        lookup = {(r['candidate'], r['signal']): r for r in method_mapping}
        data = {}
        for candidate in cfg['candidates']:
            cid = candidate['id']
            data[cid], used = [], set()
            for e in exp:
                require((cid, e['signal']) in lookup, 'Missing experimental assignment '+cid+':'+e['signal'])
                row = lookup[(cid, e['signal'])]
                atoms = [int(x) for x in row['atoms'].split(';')]
                require(atoms and len(set(atoms)) == len(atoms), 'Invalid equivalence group')
                require(not (used & set(atoms)), 'Atom belongs to multiple experimental signals')
                used.update(atoms)
                require(all(a in averaged[cid][method] and averaged[cid][method][a][0] == e['nucleus'] for a in atoms), 'Assignment element/index mismatch')
                ppm = float(e['ppm'])
                require(math.isfinite(ppm), 'Nonfinite experimental shift')
                data[cid].append(dict(row, nucleus=e['nucleus'], experimental_ppm=ppm,
                                     shielding=sum(averaged[cid][method][a][1] for a in atoms)/len(atoms)))
        assembled[method] = data
    return assembled


def ch2_shift_audit(assembled, geometries):
    """Compare complete CH2 peak pairs as unordered shifts, using one fixed fit."""
    pairs = {cid: find_diastereotopic_h_pairs(geom) for cid, geom in geometries.items() if geom}
    audit = []
    for method, data in assembled.items():
        for cid, rows in data.items():
            hydrogens = [row for row in rows if row['nucleus'] == 'H']
            try:
                slope, intercept = linear_fit([row['shielding'] for row in hydrogens],
                                              [row['experimental_ppm'] for row in hydrogens])
            except FitUnavailable:
                continue
            if slope >= 0:
                continue
            single = {row['atoms']: row for row in hydrogens}
            for carbon, first, second in pairs.get(cid, []):
                if str(first) not in single or str(second) not in single:
                    continue
                pair = [single[str(first)], single[str(second)]]
                low, high = sorted(pair, key=lambda row: row['experimental_ppm'])
                exp_low, exp_high = low['experimental_ppm'], high['experimental_ppm']
                if abs(exp_low - exp_high) <= 1e-6:
                    continue
                predicted = [slope * row['shielding'] + intercept for row in (low, high)]
                calc_low, calc_high = sorted(predicted)
                rank_tie = abs(predicted[0] - predicted[1]) <= 1e-6
                audit.append(dict(
                    method=method, candidate=cid, carbon_atom=carbon,
                    exp_low_signal=low['signal'], exp_high_signal=high['signal'],
                    exp_low_ppm=exp_low, exp_high_ppm=exp_high,
                    assigned_low_atom=low['atoms'], assigned_high_atom=high['atoms'],
                    ranked_low_atom=high['atoms'] if predicted[0] > predicted[1] else low['atoms'],
                    ranked_high_atom=low['atoms'] if predicted[0] > predicted[1] else high['atoms'],
                    ranked_low_ppm=calc_low, ranked_high_ppm=calc_high,
                    assigned_mae_ppm=(abs(predicted[0]-exp_low)+abs(predicted[1]-exp_high))/2,
                    ranked_mae_ppm=(abs(calc_low-exp_low)+abs(calc_high-exp_high))/2,
                    center_error_ppm=(calc_low+calc_high-exp_low-exp_high)/2,
                    gap_error_ppm=(calc_high-calc_low)-(exp_high-exp_low),
                    rank_tie=rank_tie))
    return audit


def detect_halogen_alpha_carbons(geometry):
    """Return {carbon_1based_idx: sorted(['Br'|'Cl', ...])} for C-Br / C-Cl carbons."""
    neighbors = bonded_neighbors(geometry)
    result = {}
    for idx, (el, *_) in enumerate(geometry, 1):
        if el != 'C':
            continue
        halogens = sorted({geometry[n - 1][0] for n in neighbors[idx] if geometry[n - 1][0] in ('Br', 'Cl')})
        if halogens:
            result[idx] = halogens
    return result


def detect_exchangeable_protons(geometry):
    """Return {h_1based_idx: sorted(['O'|'N'|'S', ...])} for OH/NH/SH protons."""
    neighbors = bonded_neighbors(geometry)
    result = {}
    for idx, (el, *_) in enumerate(geometry, 1):
        if el != 'H':
            continue
        heteros = sorted({geometry[n - 1][0] for n in neighbors[idx] if geometry[n - 1][0] in ('O', 'N', 'S')})
        if heteros:
            result[idx] = heteros
    return result


def phenol_contacts(mol, frames):
    """Weighted occupancy of an ortho phenolic O-H...O=C six-membered contact."""
    if mol is None:
        return {}
    from rdkit import Chem
    query = Chem.MolFromSmarts('[#1]-[O]-[c]:[c]-[C,c]=[O]')
    result = {}
    for h, donor, _, _, _, acceptor in mol.GetSubstructMatches(query):
        occupancy = 0.0
        for frame in frames:
            xyz = frame['geometry']
            d, p, a = (xyz[i][1:] for i in (donor, h, acceptor))
            dh, ha, da = math.dist(d, p), math.dist(p, a), math.dist(d, a)
            if not (0.75 <= dh <= 1.25 and 1.2 <= ha <= 2.3 and da <= 3.1):
                continue
            cosine = (dh*dh + ha*ha - da*da) / (2*dh*ha)
            if cosine <= math.cos(math.radians(130)):
                occupancy += frame['weight']
        if h+1 not in result or occupancy > result[h+1]['occupancy']:
            result[h+1] = {'acceptor': acceptor+1, 'occupancy': occupancy}
    return result


def reconcile_sts_mapping(mapping, mols):
    """Derive legacy carbonyl classes from topology, preserving original assignments."""
    adjusted, audit = [], []
    for entry in mapping:
        row = dict(entry)
        adjusted.append(row)
        mol = mols.get(row['candidate'])
        if mol is None or not row.get('carbon_type'):
            continue
        atoms = [mol.GetAtomWithIdx(k-1) for k in _parse_atoms(row['atoms'])]
        if not atoms or any(at.GetSymbol() != 'C' for at in atoms):
            continue
        found = set()
        site_tags = set()
        for at in atoms:
            tags = []
            for nb in at.GetNeighbors():
                sym = nb.GetSymbol()
                if sym in ('Cl', 'Br', 'I', 'F', 'S'):
                    tags.append('C-' + sym)
                elif sym == 'O' and any(
                    z.GetSymbol() == 'S' and sum(w.GetSymbol() == 'O' for w in z.GetNeighbors()) >= 3
                    for z in nb.GetNeighbors()
                ):
                    tags.append('C-OSO2R')
            site_tags.add('multiple' if len(tags)>1 else tags[0] if tags else 'None')
            if not any(b.GetBondTypeAsDouble()==2 and b.GetOtherAtom(at).GetSymbol()=='O'
                       for b in at.GetBonds()):
                continue
            if any(x.GetSymbol()=='O' and x.GetTotalNumHs(includeNeighbors=True)
                   for x in at.GetNeighbors()):
                found.add('COOH')
            elif sum(x.GetSymbol() not in ('C','H') for x in at.GetNeighbors()) > 1:
                found.add('X-C=O')
            else:
                found.add('C=O')
        if row['carbon_type']=='X-C=O' and len(found)==1 and len(atoms)==1:
            row['carbon_type'] = next(iter(found))
        inferred = next(iter(site_tags)) if len(site_tags)==1 else 'mixed'
        supplied = row.get('heavy_atom') or 'None'
        aliases = {'Cl':'C-Cl','Br':'C-Br','S':'C-S','sp3-C-OSO2R':'C-OSO2R'}
        if supplied != 'None' and aliases.get(supplied,supplied) != inferred:
            row['heavy_atom'] = 'topology_conflict'
        elif inferred != 'None':
            row['heavy_atom'] = inferred
        for field in ('carbon_type','heavy_atom'):
            if row.get(field)!=entry.get(field):
                audit.append(dict(candidate=row['candidate'], signal=row['signal'], atoms=row['atoms'],
                                  field=field, original=entry.get(field), topology=row[field]))
    return adjusted, audit


def handle_exchangeable_protons(cfg, assembled, geometries, mols=None, ensembles=None):
    """Use a common experimental mask across candidates, methods and red lines."""
    flagged, audit = set(), {}
    for cid, geom in geometries.items():
        if not geom:
            continue
        mol = (mols or {}).get(cid)
        if mol is not None and mol.GetNumAtoms() == len(geom):
            exch = {}
            for atom in mol.GetAtoms():
                if atom.GetSymbol() == 'H':
                    attached = sorted({x.GetSymbol() for x in atom.GetNeighbors() if x.GetSymbol() in ('N','O','S')})
                    if attached:
                        exch[atom.GetIdx()+1] = attached
        else:
            exch = detect_exchangeable_protons(geom)
        frames = (ensembles or {}).get(cid) or [{'geometry': geom, 'weight': 1.0}]
        contacts = phenol_contacts((mols or {}).get(cid), frames) if exch else {}
        for data in assembled.values():
            for row in data.get(cid, []):
                if row['nucleus'] != 'H':
                    continue
                for atom in _parse_atoms(row['atoms']):
                    if atom not in exch:
                        continue
                    signal = row['signal']
                    flagged.add(signal)
                    contact = contacts.get(atom, {})
                    chelated = contact.get('occupancy', 0) >= 0.8
                    audit[cid, signal, atom] = dict(candidate=cid, signal=signal, atom=atom,
                        elements=exch[atom], chelated_phenol=chelated, **contact)
    exclude = cfg.get('exclude_exchangeable_h', True)
    removed = flagged if exclude else set()
    warnings = []
    for (cid, signal, atom), item in audit.items():
        reason = ('螯合酚羟基，接触布居 {:.1%}'.format(item['occupancy'])
                  if item['chelated_phenol'] else '未确认持续螯合的可交换质子')
        action = '所有候选同步排除' if signal in removed else '保留评分'
        warnings.append(f"[可交换质子预警] {cid}:{signal} (H{atom}) {reason}，{action}")
    if removed:
        for data in assembled.values():
            for cid, rows in data.items():
                kept = [r for r in rows if r['signal'] not in removed]
                require(bool(kept), cid + ': 排除可交换质子后无剩余比较信号')
                data[cid] = kept
    return {'exclude_enabled': exclude, 'flagged_signals': sorted(flagged),
            'excluded_signals': sorted(removed), 'audit': list(audit.values()), 'warnings': warnings}


def _compute_dp4_probabilities(cfg, assembled, parameters):
    """Compute exploratory DP4 / DP4+ probability tables across active branches."""
    probs = {}
    for branch in cfg['postprocessing']:
        method, kind = branch['method'], branch['kind']
        if kind not in ('dp4', 'dp4plus') or not branch.get('allow_exploratory', False):
            continue
        data = comparison_rows(kind, assembled.get(method) or {})
        if len(data) < 2:
            continue
        try:
            validate_branch_data(branch, data, parameters)
            params = parameters['dp4_classic' if kind == 'dp4' else 'dp4'][branch['parameter_key']]
            res = (dp4 if kind == 'dp4' else dp4plus)(data, params)
            probs[kind + '_' + method] = res['probabilities_percent']
        except (ValueError, KeyError):
            continue
    return probs


def _parse_atoms(field):
    return [int(x) for x in str(field).split(';') if x.strip()]


def _h_fit_mae(h_rows):
    a, b = linear_fit([r['shielding'] for r in h_rows], [r['experimental_ppm'] for r in h_rows])
    return sum(abs(a * r['shielding'] + b - r['experimental_ppm']) for r in h_rows) / len(h_rows)


def apply_diastereotopic_swaps(cfg, assembled, geometries):
    """Optimize geminal CH2 1H pairings per (method, candidate) when enabled, logging every swap."""
    if resolve_ch2_pairing(cfg) != 'min_mae_legacy':
        return {'enabled': False, 'swaps': []}
    swaps = []
    for method, data in assembled.items():
        for cid, rows in data.items():
            geom = geometries.get(cid)
            if not geom:
                continue
            h_rows = [r for r in rows if r['nucleus'] == 'H']
            if len(h_rows) < 3:
                continue
            by_atom = {}
            for r in h_rows:
                atoms = _parse_atoms(r['atoms'])
                if len(atoms) == 1:
                    by_atom[atoms[0]] = r
            matched = []
            for c_idx, h1, h2 in find_diastereotopic_h_pairs(geom):
                if h1 in by_atom and h2 in by_atom:
                    matched.append((c_idx, by_atom[h1], by_atom[h2]))
            if not matched:
                continue
            try:
                base_mae = _h_fit_mae(h_rows)
            except ValueError:
                continue
            orig_state = [(r1['atoms'], r1['shielding'], r2['atoms'], r2['shielding']) for _, r1, r2 in matched]
            chosen_mask = [False] * len(matched)
            best_mae = base_mae
            if len(matched) <= 8:
                for bits in range(1, 1 << len(matched)):
                    for idx, (_, r1, r2) in enumerate(matched):
                        a1, s1, a2, s2 = orig_state[idx]
                        if (bits >> idx) & 1:
                            r1['atoms'], r1['shielding'], r2['atoms'], r2['shielding'] = a2, s2, a1, s1
                        else:
                            r1['atoms'], r1['shielding'], r2['atoms'], r2['shielding'] = a1, s1, a2, s2
                    try:
                        mae = _h_fit_mae(h_rows)
                    except ValueError:
                        continue
                    cur_count = sum(chosen_mask)
                    bit_count = bin(bits).count('1')
                    if mae < best_mae - 1e-6 or (abs(mae - best_mae) <= 1e-6 and any(chosen_mask) and bit_count < cur_count):
                        best_mae = mae
                        chosen_mask = [bool((bits >> i) & 1) for i in range(len(matched))]
                for idx, (_, r1, r2) in enumerate(matched):
                    a1, s1, a2, s2 = orig_state[idx]
                    if chosen_mask[idx] and best_mae < base_mae - 1e-6:
                        r1['atoms'], r1['shielding'], r2['atoms'], r2['shielding'] = a2, s2, a1, s1
                    else:
                        r1['atoms'], r1['shielding'], r2['atoms'], r2['shielding'] = a1, s1, a2, s2
            else:
                for _ in range(3):
                    improved = False
                    for idx, (_, r1, r2) in enumerate(matched):
                        r1['atoms'], r2['atoms'] = r2['atoms'], r1['atoms']
                        r1['shielding'], r2['shielding'] = r2['shielding'], r1['shielding']
                        try:
                            mae = _h_fit_mae(h_rows)
                        except ValueError:
                            mae = best_mae + 1.0
                        if mae < best_mae - 1e-6:
                            best_mae = mae
                            chosen_mask[idx] = not chosen_mask[idx]
                            improved = True
                        else:
                            r1['atoms'], r2['atoms'] = r2['atoms'], r1['atoms']
                            r1['shielding'], r2['shielding'] = r2['shielding'], r1['shielding']
                    if not improved:
                        break
            if any(chosen_mask) and best_mae < base_mae - 1e-6:
                for idx, (c_idx, r1, r2) in enumerate(matched):
                    if chosen_mask[idx]:
                        a1, _, a2, _ = orig_state[idx]
                        swaps.append({
                            'method': method, 'candidate': cid, 'carbon_atom': c_idx,
                            'signal_a': r1['signal'], 'signal_b': r2['signal'],
                            'original_atoms': [a1, a2], 'swapped_atoms': [r1['atoms'], r2['atoms']],
                            'h_mae_before': base_mae, 'h_mae_after': best_mae,
                        })
    return {'enabled': True, 'swaps': swaps}


def evaluate_halogen_hala(cfg, assembled, geometries, parameters):
    """Detect alpha-Br/Cl HALA risks and run DP4+ sensitivity omitting alpha-Br carbons."""
    alpha_by_cid = {}
    alpha_br_signals = set()
    warnings = []
    seen_warnings = set()
    for cid, geom in geometries.items():
        if geom:
            alpha_by_cid[cid] = detect_halogen_alpha_carbons(geom)
    first_method = cfg['methods'][0] if cfg.get('methods') else None
    if first_method and first_method in assembled:
        for cid, rows in assembled[first_method].items():
            alpha_map = alpha_by_cid.get(cid, {})
            if not alpha_map:
                continue
            for row in rows:
                if row['nucleus'] != 'C':
                    continue
                atoms = _parse_atoms(row['atoms'])
                for atom in atoms:
                    halogens = alpha_map.get(atom)
                    if not halogens:
                        continue
                    if 'Br' in halogens:
                        alpha_br_signals.add(row['signal'])
                    heavy = (row.get('heavy_atom') or '').strip()
                    expected_heavy = {f'C-{h}' for h in halogens} | set(halogens)
                    if heavy not in expected_heavy:
                        msg = (f"[HALA 预警] {cid}:{row['signal']} (C{atom}) 与 {','.join(halogens)} 相连："
                               f"非相对论 GIAO 忽略自旋-轨道耦合(HALA)效应，C-Br α位碳偏差常达 5–30 ppm；"
                               f"当前 STS heavy_atom='{heavy or 'None'}'，请核实 C-Br/C-Cl 重原子校正及 DP4+ 敏感性")
                    else:
                        msg = (f"[HALA 提示] {cid}:{row['signal']} (C{atom}) 为 α-{','.join(halogens)} 碳"
                               f"（已标注 STS heavy_atom='{heavy}'；DP4+ 无重原子校正项，见敏感性分析）")
                    if msg not in seen_warnings:
                        seen_warnings.add(msg)
                        warnings.append(msg)
    sensitivity = {}
    if alpha_br_signals and len(cfg['candidates']) >= 2:
        for branch in cfg['postprocessing']:
            if branch['kind'] != 'dp4plus':
                continue
            method = branch['method']
            bid = 'dp4plus_' + method
            data = assembled.get(method) or {}
            if len(data) < 2:
                continue
            filtered = {cid: [r for r in rows if r['signal'] not in alpha_br_signals] for cid, rows in data.items()}
            if not any(filtered.values()):
                sensitivity[bid] = {'status': 'skipped_no_signals_remaining',
                                    'excluded_signals': sorted(alpha_br_signals)}
                continue
            try:
                res = dp4plus(filtered, parameters['dp4'][branch['parameter_key']])
                sensitivity[bid] = {
                    'status': 'complete' if res['probabilities_percent'] else 'skipped_insufficient_signals_after_exclusion',
                    'excluded_signals': sorted(alpha_br_signals),
                    'probabilities_percent': res['probabilities_percent'],
                    'nuclei': res['nuclei'],
                }
            except ValueError as exc:
                sensitivity[bid] = {'status': 'failed_' + str(exc), 'excluded_signals': sorted(alpha_br_signals)}
    return warnings, sensitivity


def _auto_assignment(cfg, averaged, geometries, exp, output):
    """SELF-02 sorted assignment used when a project carries no assignments.csv."""
    from nmr_assignment import build_auto_assignments
    parameters = calibration_profiles.parameters(cfg, ROOT)
    method = (cfg.get('methods') or ['01'])[0]
    selected = {}
    for cid, per_method in averaged.items():
        if method in per_method:
            selected[cid] = per_method[method]
        elif per_method:
            selected[cid] = next(iter(per_method.values()))
    mol2 = {cid: output/cid/'sampling/molecule.mol2' for cid in selected}
    result = build_auto_assignments(cfg, exp, selected, geometries, mol2, parameters, method)
    require(bool(result['rows']), 'Auto assignment produced no rows')
    return result


def _nucleus_errors(rows, nucleus):
    subset = [r for r in rows if r['nucleus'] == nucleus]
    try:
        a, b = linear_fit([float(r['shielding']) for r in subset],
                          [float(r['experimental_ppm']) for r in subset])
    except FitUnavailable:
        return None
    return {r['signal']: a*float(r['shielding'])+b-float(r['experimental_ppm']) for r in subset}


def evaluate_absolute_quality(cfg, assembled, statistics, parameters):
    """LIT-02: absolute-error red line on the leading candidate of every branch.

    Relative probabilities can be confident while every candidate is wrong; this
    checks the calibrated residuals of the branch winner against fixed limits.
    """
    branches, warnings = {}, []
    suspect = False
    limits = {'C': (2.5, 7.5, 6.0), 'H': (0.25, 0.80, 0.60)}
    for branch in cfg.get('postprocessing') or []:
        kind, method = branch.get('kind'), branch.get('method')
        key = '{}_{}'.format(kind, method)
        entry = statistics.get(key) or {}
        result = entry.get('result') or {}
        data = assembled.get(method) or {}
        if not result or not data:
            branches[key] = {'status': 'not_evaluated'}
            continue
        probabilities = result.get('probabilities_percent') or {}
        metric = 'all_combined' if kind == 'dp4plus' else (
            'combined' if kind == 'dp4' else 'Prel_percent')
        if kind == 'sts':
            ranking = {cid: (value or {}).get('Prel_percent')
                       for cid, value in result.items() if isinstance(value, dict)}
            ranking = {cid: pct for cid, pct in ranking.items() if pct is not None}
        else:
            ranking = probabilities.get(metric)
        if not isinstance(ranking, dict) or not ranking:
            branches[key] = {'status': 'no_ranking_available'}
            continue
        winner = max(ranking, key=lambda cid: float(ranking[cid] or 0.0))
        rows = data.get(winner) or []
        record = {'status': 'evaluated', 'winner': winner, 'metric': metric}
        suspicious = []
        if kind == 'sts':
            errors_by_nucleus = {'C': {row['signal']: row['residual_ppm']
                                       for row in result[winner].get('calibrated_residuals', [])}}
        else:
            assessed = entry.get('nuclei')
            errors_by_nucleus = {nucleus: _nucleus_errors(rows, nucleus) for nucleus in ('C', 'H')
                                 if assessed is None or assessed.get(nucleus, {}).get('status') == 'scoreable'}
        if not any(errors_by_nucleus.values()):
            branches[key] = {'status': 'not_evaluated', 'winner': winner, 'metric': metric}
            continue
        for nucleus, errors in errors_by_nucleus.items():
            if not errors:
                continue
            values = [abs(v) for v in errors.values()]
            record[nucleus+'_CMAE'] = sum(values)/len(values)
            record[nucleus+'_CMaxErr'] = max(values)
            for signal, error in sorted(errors.items()):
                if abs(error) >= limits[nucleus][2]:
                    suspicious.append({'candidate': winner, 'signal': signal, 'nucleus': nucleus,
                                       'error_ppm': error,
                                       'threshold_ppm': limits[nucleus][2]})
        record['suspicious_signals'] = suspicious
        suspected_swaps = []
        c_errors = errors_by_nucleus.get('C') or {}
        if c_errors:
            c_items = sorted(c_errors.items())
            for idx_a in range(len(c_items)):
                s1, e1 = c_items[idx_a]
                if abs(e1) < limits['C'][2]:
                    continue
                for idx_b in range(idx_a + 1, len(c_items)):
                    s2, e2 = c_items[idx_b]
                    if abs(e2) < limits['C'][2]:
                        continue
                    if e1 * e2 < 0 and abs(e1 + e2) <= 0.35 * max(abs(e1), abs(e2)):
                        suspected_swaps.append({'signals': [s1, s2], 'errors_ppm': [e1, e2]})
                        warnings.append(
                            '[疑似归属/映射互换] {} 候选 {} 存在成对反向大残差（{} {:+.2f} ppm 与 {} {:+.2f} ppm），'
                            '请优先核查 crosswalk 位号映射或偕二甲基/相邻碳标签是否互换'.format(key, winner, s1, e1, s2, e2))
        if suspected_swaps:
            record['suspected_swaps'] = suspected_swaps
        triggered = []
        for nucleus in ('C', 'H'):
            cmae = record.get(nucleus+'_CMAE')
            cmax = record.get(nucleus+'_CMaxErr')
            if cmae is not None and cmae > limits[nucleus][0]:
                triggered.append('{}_CMAE {:.2f} > {:.2f}'.format(nucleus, cmae, limits[nucleus][0]))
            if cmax is not None and cmax > limits[nucleus][1]:
                triggered.append('{}_CMaxErr {:.2f} > {:.2f}'.format(nucleus, cmax, limits[nucleus][1]))
        record['red_line_triggered'] = bool(triggered)
        if triggered:
            suspect = True
            warnings.append('[绝对红线预警] {} 的排序第一候选 {} 绝对偏差过大（{}）；'
                            '真实结构很可能不在当前候选集中，请勿把该分支概率当作结构确认依据'.format(
                                key, winner, '；'.join(triggered)))
        branches[key] = record
    evaluated = any(record['status'] == 'evaluated' for record in branches.values())
    return {'status': 'evaluated' if evaluated else 'not_evaluated', 'candidate_set_suspect': suspect,
            'warnings': warnings, 'branches': branches}


def export(cfg, output, config_dir, destination=None, *, run_dp5=True):
    from module_options import options
    from protocol_options import conformer_risk_warnings
    modules = options(cfg)
    if modules['base'] != 'nmr':
        return
    output.mkdir(parents=True, exist_ok=True)
    destination = Path(destination) if destination is not None else output/'exports'
    destination.parent.mkdir(parents=True, exist_ok=True)
    require(not destination.exists() or destination == output/'exports', 'Comparison destination already exists')
    exports = Path(tempfile.mkdtemp(prefix='.exports_pending_',dir=str(destination.parent)))
    averaged, raw, provenance, geometries, ensembles = {}, [], [], {}, {}
    manifest_states = {}
    coverage_warnings = []
    conformer_warnings = conformer_risk_warnings(cfg, config_dir)
    for candidate in cfg['candidates']:
        cid = candidate['id']
        manifest = output/cid/'conformers.json'
        state = json.loads(manifest.read_text(encoding='utf-8'))
        manifest_states[cid] = state
        require(manifest_matches_config(state, cfg),
                'Manifest/config mismatch for '+cid+'; finish pending calculations before exporting')
        ids = [r['id'] for r in state['records']]
        require(len(ids) == len(set(ids)) and len(state['nmr_ids']) == len(set(state['nmr_ids']))
                and set(state['nmr_ids']) <= set(ids), 'Missing/duplicate conformer ID')
        chosen = [r for r in state['records'] if r['id'] in state['nmr_ids']]
        require(all(math.isfinite(r['nmr_weight']) and r['nmr_weight'] >= 0 for r in chosen), 'Invalid NMR weights')
        require(chosen and abs(sum(r['nmr_weight'] for r in chosen)-1) < 1e-8, 'Invalid NMR weight sum')
        geometries[cid] = chosen[0].get('geometry')
        ensembles[cid] = [{'id': r['id'], 'weight': r['nmr_weight'], 'geometry': r['geometry']} for r in chosen]
        averaged[cid] = {}
        for method in cfg['methods']:
            sums, identity = {}, None
            for row in chosen:
                require((row.get('nmr') or {}).get(method),
                        'Missing NMR method '+method+' for '+cid+'/'+row['id']+'; finish pending calculations')
                parsed = orca7.read(row['nmr'][method],cfg,method,row['geometry'])
                current = {i:el for i,(el,_) in parsed['shielding'].items()}
                if identity is None:
                    identity = current
                require(current == identity, 'NMR atom set mismatch')
                source_hash = digest(row['nmr'][method])
                for atom,(element,shield) in parsed['shielding'].items():
                    sums[atom] = sums.get(atom,0.0)+row['nmr_weight']*shield
                    raw.append({'candidate':cid,'method':method,'conformer':row['id'],'atom':atom,'element':element,
                                'shielding_ppm':shield,'weight':row['nmr_weight'],'source_sha256':source_hash})
            averaged[cid][method] = {a:(identity[a],s) for a,s in sums.items()}
            # Same atom-number / element / weighted raw shielding layout used by upstream result files.
            contributions = '\n'.join('contribution of conformer {}: {:.10f}'.format(i,r['nmr_weight'])
                                      for i,r in enumerate(chosen,1))+'\n'
            (exports/(cid+'_nmr'+method+'_result.txt')).write_text(contributions+'\n'.join(
                '{}\t{}\t{:.10f}'.format(a,identity[a],sums[a]) for a in sorted(sums) if identity[a] in ('C','H'))+'\n',
                encoding='utf-8')
            (exports/(cid+'_nmr'+method+'_carbon_result.txt')).write_text(contributions+'\n'.join(
                '{}\tC\t{:.10f}'.format(a,sums[a]) for a in sorted(sums) if identity[a]=='C')+'\n', encoding='utf-8')
        provenance.append({'candidate':cid,'manifest_sha256':digest(manifest),
                           'coverage_within_computed_ensemble':state['coverage_within_computed_ensemble'],
                           'ensemble_total':state['ensemble_total'],'dft_selected':state['dft_selected']})
        if state.get('coverage_shortfall'):
            warning = '[NMR 覆盖率不足] {} 实际布居覆盖率 {:.2%}，目标 {:.2%}。'.format(
                cid, state['actual_nmr_coverage'], state['target_population_coverage'])
            coverage_warnings.append(warning)
            print(warning)
    write_csv(exports/'per_conformer_shielding.csv',list(raw[0]),raw)
    average_rows = [{'candidate':c,'method':m,'atom':a,'element':el,'shielding_ppm':s}
                    for c,methods in averaged.items() for m,atoms in methods.items() for a,(el,s) in atoms.items()]
    write_csv(exports/'weighted_shielding.csv',list(average_rows[0]),average_rows)
    policies={mid:orca7.provenance(cfg['solvent'],mid) for mid in cfg['methods']}
    save(exports/'solvent_provenance.json',policies)
    for mid,policy in policies.items():
        if any(policy[k] for k in ('TMS_transfer','DP4_transfer','STS_transfer')):
            coverage_warnings.append(f"{mid} · CPCM {policy['cpcm']} · TMS {policy['TMS_source']} · DP4+ STX150 (CDCl3) · STS C {policy['STS_source']}。跨溶剂项仅作探索性比较。")
    mols = {}
    try:
        from isomer_align import load_candidate_mol
    except ImportError:
        pass
    else:
        for candidate in cfg['candidates']:
            cid = candidate['id']
            source = config_dir/candidate['input'] if candidate.get('input') else None
            try:
                mols[cid] = load_candidate_mol(output, cid, geometries[cid], source, cfg.get('charge', 0))
            except ValueError:
                continue
    save(exports/'structure_ensembles.json', {
        'candidates': {cid: {'conformers': records,
                            'bonds': [[b.GetBeginAtomIdx()+1,b.GetEndAtomIdx()+1] for b in mols[cid].GetBonds()]
                            if cid in mols else []} for cid, records in ensembles.items()}})
    assignments = config_dir/cfg['assignments']
    experiments = config_dir/cfg['experiment']
    auto = None
    if experiments.exists() and not assignments.exists() and bool(cfg.get('auto_assign_unassigned', False)):
        experiments_table = table(experiments)
        require(bool(experiments_table), 'Empty experimental table')
        auto = _auto_assignment(cfg, averaged, geometries, experiments_table, output)
        write_csv(exports/'auto_assignments.csv', list(auto['rows'][0]), auto['rows'])
    if auto is None and (not assignments.exists() or not experiments.exists()):
        save(exports/'comparison_status.json', {'status':'raw_exports_complete_assignment_required',
             'needed':[str(assignments),str(experiments)],'provenance':provenance,'charge':cfg.get('charge', 0),
             'coverage_warnings':coverage_warnings, 'conformer_risk_warnings':conformer_warnings})
        print('Raw exports complete. Experimental assignments required for DP4+/STS.')
        if modules['dp5']:
            save(exports/'dp5_batch_status.json', {cid: {'status': 'ineligible',
                 'reason': '缺少实验峰表或独立原子归属'} for cid in manifest_states})
        publish(exports,output,destination)
        return
    exp = table(experiments)
    require(exp and len(set(r['signal'] for r in exp)) == len(exp), 'Empty/duplicate experimental signal ID')
    require(all(r['nucleus'] in ('C','H') for r in exp), 'Only C/H experimental signals supported')
    assignment_mode = 'explicit_assignments'
    if auto is None:
        mapping = table(assignments)
        assignments_source = assignments
    else:
        mapping = auto['rows']
        assignments_source = exports/'auto_assignments.csv'
        assignment_mode = auto['assignment_mode']
    require(len(set((r['candidate'],r['signal']) for r in mapping)) == len(mapping), 'Duplicate atom assignment')
    mapping, topology_changes = reconcile_sts_mapping(mapping, mols)
    if topology_changes:
        write_csv(exports/'sts_topology_audit.csv', list(topology_changes[0]), topology_changes)
        for change in topology_changes:
            coverage_warnings.append("STS " + change['candidate'] + " " + change['signal'] + " (" +
                change['field'] + ", SDF/geometry): " + str(change['original']) + " → " + change['topology'])
    else:
        (exports/'sts_topology_audit.csv').unlink(missing_ok=True)
    ch2_mode = resolve_ch2_pairing(cfg)
    locked_carbons = parse_locked_ch2_carbons(cfg.get('locked_ch2_sites'))
    scoring_basis = 'strict_assigned' if ch2_mode == 'strict_assigned' else 'original'
    layout = None
    if len(mols) == len(geometries) and mols and ch2_mode != 'min_mae_legacy':
        from model_numbering import normalize_shifts
        method = select_primary_method(cfg['methods'])
        weighting_by_method = {
            m: {(cid, atom): value for cid, methods in averaged.items()
                for atom, (element, value) in methods[m].items() if element == 'H'}
            for m in cfg['methods']
        }
        exp, mapping, labels, layout = normalize_shifts(
            exp, mapping, mols, weighting_by_method[method],
            mode=ch2_mode, locked_carbons=locked_carbons, weighting_by_method=weighting_by_method,
        )
        scoring_basis = layout.get('scoring_basis', 'shift_rank_high_low')
        write_csv(exports/'model_experiment.csv', list(exp[0]), exp)
        write_csv(exports/'model_assignments.csv', list(mapping[0]), mapping)
        crossings = layout.get('ch2_crossings', [])
        if crossings:
            write_csv(exports/'ch2_numbering_crossings.csv', list(crossings[0]), crossings)
        else:
            (exports/'ch2_numbering_crossings.csv').unlink(missing_ok=True)
        save(exports/'model_numbering.json', {
            'reference_candidate': layout['reference_candidate'], 'method': method,
            'normalized_snapshots': True, 'source_signals': labels,
            'ch2_pairing': ch2_mode,
            'per_method_shift_rank': layout.get('per_method_shift_rank', ch2_mode == 'shift_rank'),
            'locked_ch2_carbons': layout.get('locked_ch2_carbons', []),
            'ch2_site_meta': layout.get('ch2_site_meta', {}),
            'shift_labels': layout['shift_labels'],
            'shift_labels_by_method': layout.get('shift_labels_by_method', {}),
            'model_hydrogen_labels': layout['model_hydrogen_labels'],
            'ch2_crossings': crossings, 'scoring_assignment': scoring_basis})
    scoring_mapping = layout['assignments_by_method'] if (layout and layout.get('assignments_by_method')) else mapping
    assembled = assemble_shifts(exp, scoring_mapping, averaged, cfg)
    # 审计跑「原始物理归属」，保留 assigned_mae vs ranked_mae 的判别力；评分用上面各方法各自配对结果。
    if layout and layout.get('original_assignments'):
        assembled_for_audit = assemble_shifts(exp, layout['original_assignments'], averaged, cfg)
    else:
        assembled_for_audit = assembled
    exchangeable_report = handle_exchangeable_protons(cfg, assembled, geometries, mols, ensembles)
    ch2_audit = ch2_shift_audit(assembled_for_audit, geometries)
    if ch2_audit:
        write_csv(exports/'ch2_shift_audit.csv', list(ch2_audit[0]), ch2_audit)
    else:
        (exports/'ch2_shift_audit.csv').unlink(missing_ok=True)
    excluded_exch = set(exchangeable_report['excluded_signals'])
    exp_active = [e for e in exp if e['signal'] not in excluded_exch]
    parameters = calibration_profiles.parameters(cfg, ROOT)
    pre_swap_probs = _compute_dp4_probabilities(cfg, assembled, parameters) if ch2_mode == 'min_mae_legacy' else {}
    swap_report = apply_diastereotopic_swaps(cfg, assembled, geometries)
    for method, data in assembled.items():
        rows = [{'signal':e['signal'],'nucleus':e['nucleus'],'experimental_ppm':float(e['ppm']),
                 **{c:next(r['shielding'] for r in d if r['signal']==e['signal']) for c,d in data.items()}} for e in exp_active]
        write_csv(exports/('method'+method+'_comparison_input.csv'),list(rows[0]),rows)
    snapshot = [{'candidate': cid, 'signal': row['signal'], 'atoms': row['atoms'],
                 'nucleus': row['nucleus'], 'method': method}
                for method, data in assembled.items() for cid, rows in data.items() for row in rows]
    write_csv(exports/'assignment_snapshot.csv', list(snapshot[0]), snapshot)
    geometry_dir = exports/'geometries'
    geometry_dir.mkdir(exist_ok=True)
    for cid, geometry in geometries.items():
        if not geometry:
            continue
        geometry_lines = [str(len(geometry)), cid]
        geometry_lines += ['{} {:.6f} {:.6f} {:.6f}'.format(element, x, y, z)
                           for element, x, y, z in geometry]
        (geometry_dir/(cid+'.xyz')).write_text('\n'.join(geometry_lines)+'\n', encoding='utf-8')
    hala_warnings, dp4plus_sensitivity = evaluate_halogen_hala(cfg, assembled, geometries, parameters)
    descriptive = {}
    for method,data in assembled.items():
        descriptive[method] = {}
        for cid,rows in data.items():
            descriptive[method][cid] = {}
            for nucleus in ['C','H']:
                subset = [r for r in rows if r['nucleus']==nucleus]
                if not subset:
                    continue
                try:
                    a,b = linear_fit([r['shielding'] for r in subset],[r['experimental_ppm'] for r in subset])
                except FitUnavailable as exc:
                    descriptive[method][cid][nucleus] = {'status': exc.status, 'reason': str(exc),
                                                         'signal_count': len(subset)}
                    continue
                errors = [a*r['shielding']+b-r['experimental_ppm'] for r in subset]
                descriptive[method][cid][nucleus] = {'slope':a,'intercept':b,
                    'fitted_MAE':sum(abs(e) for e in errors)/len(errors),
                    'fitted_RMSE':math.sqrt(sum(e*e for e in errors)/len(errors)),
                    'note':'Fit to this experimental dataset; descriptive only, not an external validation.'}
    statistics = {}
    for branch in cfg['postprocessing']:
        method, kind = branch['method'], branch['kind']
        require(method in assembled, 'Postprocessing branch needs disabled method '+method)
        data = assembled[method]
        parameter_key = branch['parameter_key']
        family, score = {'dp4': ('dp4_classic', dp4), 'dp4plus': ('dp4', dp4plus), 'sts': ('sts', sts)}[kind]
        params = parameters[family][parameter_key]
        heavy_notes = []
        if kind == 'sts':
            heavy_map = params.get('heavy') or {}
            heavy_meta = params.get('heavy_meta') or {}
            unsupported = []
            used_tags = set()
            flags = set()
            sol_src = (policies.get(method) or {}).get('STS_source', '')
            for rows in data.values():
                for r in rows:
                    ha = r.get('heavy_atom')
                    if r['nucleus'] == 'C' and ha not in (None, '', 'None'):
                        key = f"{r['carbon_type']}|{ha}"
                        if key not in heavy_map:
                            unsupported.append(key)
                        else:
                            meta = heavy_meta.get(key)
                            if meta:
                                used_tags.add(meta['tag'])
                                if (policies.get(method) or {}).get('STS_transfer') or (sol_src and sol_src not in meta['solvents'].split('|')):
                                    flags.add('new_solvent')
                                sig_val = r.get('shielding')
                                if sig_val is not None and not (meta['sigma_min'] <= sig_val <= meta['sigma_max']):
                                    flags.add('extrapolation')
            if unsupported:
                statistics[kind + '_' + method] = dict(
                    status='unsupported_heavy_atom',
                    note='Unsupported Scheme C heavy-atom correction: ' + ', '.join(sorted(set(unsupported))),
                )
                continue
            if used_tags:
                note = 'ORCA 7 heavy-atom exploratory correction applied: ' + ', '.join(sorted(used_tags))
                if flags:
                    note += ' [' + ', '.join(sorted(flags)) + ']'
                heavy_notes.append(note)
        sized = comparison_rows(kind, data)
        if sized and len(data) > 1:
            validate_branch_data(branch, sized, parameters)
        eligible, states = _branch_fits(kind, data, params)
        record = {'parameter_key': parameter_key, 'differences': list(branch['differences']) + heavy_notes, 'nuclei': states}
        statistics[kind+'_'+method] = record
        if not eligible and (len(data) > 1 or kind == 'sts'):
            record.update(status='insufficient_signals', note=insufficient_signals_note(kind))
        elif len(data) < 2 and kind=='sts':
            result=score(data,params,assessment=(eligible,states))
            for item in result.values():
                item.pop('Prel_percent',None)
            record.update(status='single_candidate_absolute_only',result=result)
        elif len(data) < 2:
            record.update(status='single_candidate_relative_comparison_not_applicable',
                          note='Raw shieldings and descriptive errors exported; relative probabilities need at least two candidates.')
        elif not branch.get('allow_exploratory', False):
            record['status'] = 'input_exported_calibration_review_required'
        else:
            record.update(status='exploratory_custom_protocol',
                          result=score(data, params, assessment=(eligible, states)))
    if swap_report['enabled']:
        bias_warnings = []
        for bid, pre_tables in pre_swap_probs.items():
            post_tables = (statistics.get(bid) or {}).get('result', {}).get('probabilities_percent') or {}
            for metric in ('all_combined', 'H_combined'):
                if metric in pre_tables and metric in post_tables and pre_tables[metric] and post_tables[metric]:
                    before_top = max(pre_tables[metric], key=pre_tables[metric].get)
                    after_top = max(post_tables[metric], key=post_tables[metric].get)
                    if before_top != after_top:
                        bias_warnings.append(
                            f"[选择偏倚警告] {bid} ({metric}): 非对映异构 CH2 自动交换前后最优候选发生反转"
                            f"（交换前: {before_top} -> 交换后: {after_top}），可能存在多 CH2 自由度选择偏倚，请人工核对交换前概率与 2D NOESY/ROESY"
                        )
        swap_report['pre_swap_probabilities_percent'] = pre_swap_probs
        swap_report['rank_changed'] = bool(bias_warnings)
        swap_report['warnings'] = bias_warnings
        save(exports/'diastereotopic_swaps.json', swap_report)
    absolute = evaluate_absolute_quality(cfg, assembled, statistics, parameters)
    polyol_review = {}
    if cfg.get('hbond_profile') == 'polyol':
        from polyol import assess_weights
        if ch2_mode == 'min_mae_legacy':
            robustness = {'status': 'not_evaluated', 'reason': '旧版 CH₂ 最小误差交换与权重稳健性筛查不能同时使用'}
        else:
            robustness = assess_weights(assembled, manifest_states, raw, statistics, parameters,
                                        (layout or {}).get('rerank_pairs', {}),
                                        temperature=cfg['shermo']['T'], independent=auto is None)
        polyol_review = {'selection': {c: s.get('hbond_selection', {}) for c, s in manifest_states.items()},
                         'weight_robustness': robustness}
    save(exports/'comparison_results.json', {'protocol':cfg['protocol'],'statistics':statistics,
         'charge': cfg.get('charge', 0),
         'methods': cfg['methods'],
         'solvent_provenance':policies,'assignment_mode':assignment_mode,
         'ch2_pairing': ch2_mode,
         'locked_ch2_carbons': layout.get('locked_ch2_carbons', sorted(locked_carbons)) if layout else sorted(locked_carbons),
         'ch2_shift_audit_rows':len(ch2_audit),
         'absolute_quality':absolute,
         'coverage_warnings':coverage_warnings,
         'conformer_risk_warnings':conformer_warnings,
         **({'polyol': polyol_review} if polyol_review else {}),
         'solvent':cfg.get('solvent','chloroform'),'orca_solvation':cfg.get('orca_solvation',{'model':'gas'}),
         'method_layout':cfg.get('method_layout','historical_v2_v3'),
         'nmr_settings':cfg.get('nmr_settings',{'solvent_model':'SMD','gaussian_defaults':'G16'}),
         'nmr_profile':cfg.get('nmr_profile','historical_smd_g16'),
         'clustering_profile':cfg.get('clustering_profile','historical_fixed'),
         'clustering':cfg['clustering'],
         'diastereotopic_swaps':swap_report,
         'exchangeable_protons':exchangeable_report,
         'hala_warnings':hala_warnings,
         'dp4plus_sensitivity_excluding_alpha_Br':dp4plus_sensitivity,
         'descriptive_fits':descriptive,
         'provenance':provenance,'calibration_sha256':digest(calibration_profiles.profile_path(cfg,ROOT)),
         'profile_hashes':{p.name:digest(p) for p in orca7.ROOT.glob('*.json')},
         'calibration':cfg.get('calibration', 'official'),
         'calibration_profile_sha256':digest(calibration_profiles.profile_path(cfg, ROOT)),
         'assignments_sha256':digest(assignments_source),'experiment_sha256':digest(experiments),
         'interpretation':'Relative comparisons within the supplied candidates; custom protocol is not a validated standard probability.'})
    from v5_workbook import workbook_exports as export_v5
    export_v5(cfg,assembled,exports,statistics)
    if modules['dp5'] and run_dp5:
        from dp5_single import auto_score
        auto_score(exports, output, manifest_states, independent_assignments=auto is None)
    publish(exports,output,destination)
    print('NMR exports and comparisons complete: '+str(destination))


def publish(staging, output, destination=None):
    final = Path(destination) if destination is not None else output/'exports'
    if final.exists():
        final.rename(output/('exports_previous_'+time.strftime('%Y%m%d_%H%M%S')+'_'+staging.name[-6:]))
    from project_views import publish_directory
    publish_directory(staging, final)


def comparison_rows(kind, data):
    """Return only nuclei with enough signals for this branch's regression."""
    supported = ('C',) if kind == 'sts' else ('C', 'H')
    nuclei = {nucleus for nucleus in supported if data and all(
        sum(row['nucleus'] == nucleus for row in rows) >= 3 for rows in data.values())}
    return ({candidate: [row for row in rows if row['nucleus'] in nuclei]
             for candidate, rows in data.items()} if nuclei else {})


def insufficient_signals_note(kind):
    return ('STS 至少需要 3 条可拟合的 ¹³C 信号，本分支已跳过。' if kind == 'sts' else
            'DP4/DP4+ 至少需要一种核在所有候选中均有 3 条可拟合信号，本分支已跳过。')


def validate_branch_data(branch, data, parameters):
    """Validate classifications even when native exploratory scores are disabled."""
    kind = branch['kind']
    for rows in data.values():
        if kind == 'dp4plus':
            require(all(r['hybridization'] in ('sp2','sp3') for r in rows), 'DP4+ requires explicit sp2/sp3 classification')
            for nucleus in ('C','H'):
                subset = [r for r in rows if r['nucleus'] == nucleus]
                require(not subset or len(subset) >= 3, 'DP4+ requires at least three assigned signals per fitted nucleus')
        elif kind == 'sts':
            params = parameters['sts'][branch['parameter_key']]
            carbon = [r for r in rows if r['nucleus'] == 'C']
            require(len(carbon) >= 3, 'STS requires at least three carbon signals')
            for r in carbon:
                k,h = r['carbon_type'],r['heavy_atom'] or 'None'
                require(k in params['scale'], 'Unknown STS carbon type '+k)
                require(h == 'None' or k+'|'+h in params['heavy'], 'Unsupported STS heavy-atom correction '+k+'|'+h)


def _has_cross_class(data, kind, candidates):
    first = data[candidates[0]]
    rows_to_check = [r for r in first if r['nucleus'] == 'C'] if kind == 'sts' else first
    fields = ('carbon_type', 'heavy_atom') if kind == 'sts' else ('hybridization',)
    for row in rows_to_check:
        for c in candidates[1:]:
            other = next(x for x in data[c] if x['signal'] == row['signal'])
            if any(other[f] != row[f] for f in fields):
                return True
    return False


def workbook_exports(cfg, assembled, exports, statistics=None):
    import openpyxl
    allow_cross = bool(cfg.get('allow_cross_class_candidates', False))
    for branch in cfg['postprocessing']:
        data = assembled[branch['method']]
        if branch['kind'] == 'sts' or len(data) > 1:
            data = comparison_rows(branch['kind'], data)
            if not data:
                continue
            if statistics is not None:
                states = statistics[branch['kind']+'_'+branch['method']]['nuclei']
                scored = {nucleus for nucleus, state in states.items() if state['status'] == 'scoreable'}
                if not scored:
                    continue
                data = {cid: [row for row in rows if row['nucleus'] in scored] for cid, rows in data.items()}
        candidates = list(data)
        first = data[candidates[0]]
        custom = (branch['kind'] == 'dp4plus' and cfg.get('calibration', 'official') != 'official'
                  and calibration_profiles.parameters(cfg, ROOT)['dp4'][branch['parameter_key']].get('use_fractional_df'))
        if len(candidates) == 1:
            book = openpyxl.Workbook()
            sheet = book.active
            sheet.title = 'Single_candidate_input'
            sheet.append(['Signal','Nucleus','Experimental ppm','Weighted shielding ppm'])
            for row in first:
                sheet.append([row['signal'],row['nucleus'],row['experimental_ppm'],row['shielding']])
            sheet.cell(1,6,'Single candidate: no relative probability calculated')
        elif custom or (branch['kind'] in ('sts', 'dp4plus') and allow_cross and _has_cross_class(data, branch['kind'], candidates)):
            book = openpyxl.Workbook()
            sheet = book.active
            sheet.title = 'STX150_input' if custom else 'Cross_class_input'
            header = ['Signal', 'Nucleus', 'Experimental ppm']
            for c in candidates:
                header.extend([c + '_shielding_ppm', c + '_hybridization'])
                if branch['kind'] == 'sts':
                    header.extend([c + '_carbon_type', c + '_heavy_atom'])
            sheet.append(header)
            rows_iter = [r for r in first if r['nucleus'] == 'C'] if branch['kind'] == 'sts' else first
            for row in rows_iter:
                out_row = [row['signal'], row['nucleus'], row['experimental_ppm']]
                for c in candidates:
                    other = next(x for x in data[c] if x['signal'] == row['signal'])
                    out_row.extend([other['shielding'], other['hybridization']])
                    if branch['kind'] == 'sts':
                        out_row.extend([other['carbon_type'] or '', other['heavy_atom'] or 'None'])
                sheet.append(out_row)
            sheet.cell(1, len(header) + 2, 'STX150: see comparison_results.json' if custom else 'Cross-class candidates: upstream shared-class template bypassed; inspect comparison_results.json')
        elif branch['kind'] == 'sts':
            book = openpyxl.load_workbook(ROOT/'upstream/STS.xlsx')
            sheet = book[branch['parameter_key']]
            carbon = [r for r in first if r['nucleus'] == 'C']
            require(len(carbon) <= 91 and len(candidates) <= 12, 'STS workbook capacity exceeded')
            for n,row in enumerate(carbon,9):
                sheet.cell(n,3,row['heavy_atom'] or 'None')
                sheet.cell(n,4,row['carbon_type'])
                sheet.cell(n,5,row['signal'])
                sheet.cell(n,6,row['experimental_ppm'])
                for j,c in enumerate(candidates):
                    other = next(x for x in data[c] if x['signal']==row['signal'])
                    require(other['carbon_type']==row['carbon_type'] and other['heavy_atom']==row['heavy_atom'], 'STS workbook shares carbon classes across candidates; classify consistently')
                    sheet.cell(n,7+6*j,other['shielding'])
                    sheet.cell(7,7+6*j,c)
        elif branch['kind'] == 'dp4plus':
            book = openpyxl.load_workbook(ROOT/'upstream/DP4plus.xlsx')
            sheet = book['Main']
            params = calibration_profiles.parameters(cfg, ROOT)['dp4'][branch['parameter_key']]
            sheet['A6'],sheet['C6'],sheet['E6'] = params['functional'],params['solvation'],params['basis']
            sheet['A2'],sheet['D2'] = 'Default','Shielding tensors'
            # The source workbook contains one hardcoded J6; restore table-based value.
            sheet['J6'] = params['unscaled']['H_sp3'][1]
            require(len(first)<=300 and len(candidates)<=128,'DP4+ workbook capacity exceeded')
            for n,row in enumerate(first,14):
                sheet.cell(n,1,row['nucleus'])
                sheet.cell(n,2,'x' if row['hybridization']=='sp2' else None)
                sheet.cell(n,3,row['experimental_ppm'])
                for j,c in enumerate(candidates):
                    other = next(x for x in data[c] if x['signal']==row['signal'])
                    require(other['hybridization']==row['hybridization'],'DP4 workbook shares hybridization across candidates')
                    sheet.cell(n,4+j,other['shielding'])
            for j,c in enumerate(candidates):
                sheet.cell(9,4+j,c)
                sheet.cell(13,4+j,c)
                book['Detailed Results'].cell(2,3+j,c)
        else:
            require(branch['kind']=='dp4','Unknown workbook branch')
            book = openpyxl.Workbook()
            sheet = book.active
            sheet.title = 'DP4_input'
            sheet.append(['Signal','Nucleus','Experimental ppm']+candidates)
            for row in first:
                sheet.append([row['signal'],row['nucleus'],row['experimental_ppm']]+
                             [next(r['shielding'] for r in data[c] if r['signal']==row['signal']) for c in candidates])
            sheet.cell(1,len(candidates)+4,'Candidate columns contain weighted raw shieldings (ppm)')
        notes = book.create_sheet('Protocol_metadata')
        notes.append(['Status','exploratory_custom_protocol'])
        notes.append(['Method',branch['method']])
        notes.append(['Calibration profile', cfg.get('calibration', 'official')])
        if custom:
            params = calibration_profiles.parameters(cfg, ROOT)['dp4'][branch['parameter_key']]
            notes.append(['TMS', json.dumps(params['TMS'])])
            notes.append(['Unscaled mean, scale, df', json.dumps(params['unscaled'])])
        from protocol_options import method_map
        functional,basis,kind=method_map(cfg)[branch['method']]
        notes.append(['NMR level',functional+'/'+basis])
        notes.append(['Method layout',cfg.get('method_layout','historical_v2_v3')])
        settings = ({'solvent_model':'Gas Phase','template':'resources/09_annpra_nmr.gjf'}
                    if branch['method']=='04' else dict(cfg.get('nmr_settings',{'solvent_model':'SMD','gaussian_defaults':'G16'}),solvent=cfg.get('solvent','chloroform')))
        notes.append(['NMR settings',json.dumps(settings)])
        from solvent_options import metadata
        notes.append(['ORCA solvation',json.dumps(metadata(cfg))])
        notes.append(['Clustering',json.dumps(cfg['clustering'])])
        notes.append(['Differences','; '.join(branch['differences'])])
        notes.append(['Note','STX150 input only. See comparison_results.json for scores.' if custom else 'Open in Excel to recalculate workbook formulas; JSON results are computed independently.'])
        book.calculation.fullCalcOnLoad = True
        book.save(exports/(branch['kind']+'_method'+branch['method']+'_exploratory.xlsx'))
