"""Scoring and calibration statistics shared by NMR exports and weight sensitivity."""
import math

from science_runtime import require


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
