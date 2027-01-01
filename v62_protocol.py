"""Frozen CPU protocol and deterministic selections. Energies are Eh, gates kcal/mol."""
import math
import json
import re

from science_runtime import digest, require

PROTOCOL = 'AutoConfoNMR_V6.2'
RESCUE_POLICY = 'defgrid3-frequency-before-smd-v1'
CPU_DEFAULT = 8
ENGINE = 'crest_v4_gfn2_gfnff'
KCAL = 627.509474
MODEL_SHA256 = '9b64b4fd5153ca578c694abc57806d8111050de6ff652e695c9b525bc4d36469'
FIXED = dict(protocol=PROTOCOL, sampling_engine=ENGINE, sampling_solvation='alpb',
             sampling_ewin=6., sampling_crest_quick=False, sampling_auto_fallback=False,
             sampling_gfn2_max_frames=0, budget_profile='custom', gfn2_energy_window_kcal=6.,
             sp_before_freq=True, sp_freq_window_kcal=3.5, nmr_min_weight=.01,
             nmr_energy_window_kcal=3., population_coverage=.99, opt_engine='orca_b97_3c',
             opt_solvation='none')
THERMO = dict(T=298.15, P=1., ilowfreq=2, intpvib=100, sclZPE=1., sclheat=1.,
              sclS=1., sclCV=1., conc=0, imode=0, defmass=3)


def valid_cores(value):
    """Single-node parallel jobs use the same integer range as registered PBS options."""
    return type(value) is int and 2 <= value <= 10**6


def parse_cores(text):
    if not text.isascii() or not text.isdecimal() or not valid_cores(int(text)):
        raise ValueError('Expected a parallel CPU count of at least 2')
    return int(text)


def check_crest_threads(log, cores, *, receipt=None):
    """Require every CREST CPU report to agree, including after stage resume."""
    fields = re.findall(r'\bCPUs[ \t]*/[ \t]*threads[ \t]*:[ \t]*(\S*)', log, re.I)
    if not fields and cores == 8 and receipt is not None and receipt.is_file():
        # Only pre-check 8-core runs may omit this field. A new failed run must
        # stay rejected when its saved command receipt is read a second time.
        saved = json.loads(receipt.read_bytes())
        argv = saved['argv']
        if 'crest_thread_check' not in saved and any(
                a == '-T' and b == '8' for a, b in zip(argv, argv[1:])):
            return
    reported = sorted({s if re.fullmatch(r'[0-9]{1,7}', s) else 'invalid' for s in fields})
    require(reported == [str(cores)],
            f'CREST thread count: expected {cores}, reported {", ".join(reported) or "missing"}')


def validate_cached_threads(run, manifest):
    """Check a completed candidate before execution reuse, not historical viewing."""
    stage = run/'sampling/crest_v4'
    check_crest_threads((stage/'run.log').read_text(errors='replace'), manifest['config']['cores'],
                        receipt=stage/'receipt.json')


def enabled(cfg):
    return cfg.get('protocol') == PROTOCOL


def fixed(cfg):
    if cfg.get('hbond_profile') == 'polyol':
        return dict(FIXED, opt_solvation='cpcm', sp_freq_window_kcal=4.)
    return FIXED


def configure(cfg, *, N_dft=None, N_sph=None, loose_opt_window_kcal=4.5,
              lowE_imag_rescue_kcal=2.5, sp_solvation='smd'):
    layered = cfg.get('hbond_profile') == 'polyol'
    if N_dft is None:
        N_dft = 20 if layered else 15
    require(type(N_dft) is int and N_dft > 0, 'Invalid N_dft')
    if N_sph is None:
        N_sph = max(60, 3*N_dft) if layered else max(40, 2*N_dft)
    cfg.update(fixed(cfg), sp_solvation=sp_solvation, max_conformers=N_dft, openconf=dict(cfg['openconf'], enabled=False),
               v62=dict(N_dft=N_dft, N_sph=N_sph, loose_opt_window_kcal=loose_opt_window_kcal,
                        lowE_imag_rescue_kcal=lowE_imag_rescue_kcal))
    validate(cfg)
    return cfg


def validate(cfg):
    if not enabled(cfg):
        require('v62' not in cfg and 'sp_solvation' not in cfg and cfg.get('sampling_engine') != ENGINE, 'V6.2 protocol mismatch')
        return
    require('input_energy_model' not in cfg, 'V6.2 cannot use an external GFN2 ensemble')
    p = cfg.get('v62')
    require(isinstance(p, dict) and set(p) == {'N_dft', 'N_sph', 'loose_opt_window_kcal',
                                               'lowE_imag_rescue_kcal'}, 'Invalid V6.2 options')
    require(all(type(p[k]) is int for k in ('N_dft', 'N_sph')) and
            1 <= p['N_dft'] <= p['N_sph'] and p['N_dft'] == cfg['max_conformers'],
            'Require 1 <= max_conformers = N_dft <= N_sph')
    for key in ('loose_opt_window_kcal', 'lowE_imag_rescue_kcal'):
        require(type(p[key]) in (int, float) and math.isfinite(p[key]) and p[key] > 0, key)
    require(cfg.get('sp_solvation') in ('smd', 'cosmors'), 'Unknown SP solvation model')
    require(cfg['sp_solvation'] != 'cosmors' or cfg.get('hbond_profile') == 'polyol',
            'COSMO-RS reserved for polyol')
    for key, value in fixed(cfg).items():
        require(cfg.get(key) == value, 'Incompatible V6.2 setting: '+key)
    require(valid_cores(cfg.get('cores')), 'V6.2 requires at least 2 CPU cores')
    require(cfg['charge'] == 0 and cfg['multiplicity'] == 1 and
            all(str(c['input']).lower().endswith('.sdf') for c in cfg['candidates']),
            'V6.2 requires neutral singlets and explicit-H SDF files')
    require(cfg['methods'] == ['NMR_fast'] and cfg['calibration'] == 'orca7_stx150_schemeC'
            and cfg['shermo'] == THERMO and cfg['openconf']['enabled'] is False
            and cfg.get('hbond_profile', 'off') in ('off', 'polyol')
            and not any(cfg.get('modules', {}).get(k) for k in ('coupling', 'ecd')),
            'V6.2 requires NMR_fast, STX150, common100 and no auxiliary calculation')
    require(all(cfg.get('software', {}).get(k) for k in ('xtb', 'mace_model')),
            'V6.2 requires site software.xtb and software.mace_model')


def rank_proxy(pool, n):
    """Reserve the original E slots of imaginary modes. Never fabricate a correction."""
    ordered = sorted(pool, key=lambda r: (r['proxy_e'], r['id']))
    require(bool(ordered), 'Empty SPH pool')
    valid = []
    for i, r in enumerate(ordered, 1):
        r['e_rank'] = i
        corr = r['sph_kcal']
        r['proxy_g'] = None if corr is None else r['proxy_e'] + corr/KCAL
        if corr is not None:
            require(math.isfinite(r['proxy_g']), 'Nonfinite proxy energy')
            valid.append(r)
    ranked = iter(sorted(valid, key=lambda r: (r['proxy_g'], r['id'])))
    rows = [r if r['proxy_g'] is None else next(ranked) for r in ordered]
    for i, r in enumerate(rows, 1):
        r['proxy_rank'] = i
    gap, reason = None, None
    if len(rows) < n:
        reason = 'pool_smaller_than_N_dft'
    elif None in (rows[0]['proxy_g'], rows[n-1]['proxy_g']):
        reason = 'imaginary_reserved_slot'
    else:
        gap = (rows[n-1]['proxy_g']-rows[0]['proxy_g'])*KCAL
    return rows[:n], dict(deltaG_proxy_N=gap, gap_unavailable=reason,
                          funnel_saturated=gap is not None and gap < 2.0)


def endpoint_gate(rows, window=3.5):
    ordered = sorted(rows, key=lambda r: (r['sp_energy'], r['id']))
    good = [r['sp_energy'] + r['endpoint_sph_kcal']/KCAL for r in rows
            if r['endpoint_sph_kcal'] is not None]
    passed = []
    for rank, row in enumerate(ordered, 1):
        row['smd_rank'] = rank
        row['deltaE_smd'] = delta = (row['sp_energy']-ordered[0]['sp_energy'])*KCAL
        corr = row['endpoint_sph_kcal']
        row['deltaG_coarse'] = dg = None if corr is None else (row['sp_energy']-min(good))*KCAL+corr
        if (delta <= 4.+1e-8 if dg is None else dg <= window+1e-8):
            passed.append(row)
    return passed


def select(records):
    require(records and all(math.isfinite(r['gibbs_hartree']) and 0 <= r['weight'] <= 1
                            for r in records) and
            math.isclose(sum(r['weight'] for r in records), 1.), 'Invalid thermal populations')
    records.sort(key=lambda r: (r['gibbs_hartree'], r['id']))
    chosen, coverage = [], 0.
    for r in records:
        r['nmr_weight'] = 0.
    for r in records:
        delta = (r['gibbs_hartree']-records[0]['gibbs_hartree'])*KCAL
        if chosen and (coverage >= .99-1e-12 or delta > 3.+1e-8 or
                       (coverage >= .95-1e-12 and r['weight'] < .01)):
            break
        chosen.append(r)
        coverage += r['weight']
    require(coverage > 0, 'Empty NMR selection')
    for r in chosen:
        r['nmr_weight'] = r['weight']/coverage
    return chosen, coverage



def stratify(wide, n, slots=None):
    """Keep the leading two thirds and any protected E slots, then diversify within 6 kcal/mol."""
    ordered = sorted(wide, key=lambda r: r['proxy_rank'])
    baseline = ordered[:n]
    slots = n//3 if slots is None else slots
    selected = {}
    def add(row, role):
        selected.setdefault(row['id'], (row, role))

    for row in baseline:
        if row['proxy_g'] is None or row['proxy_rank'] <= n-slots:
            add(row, 'held' if row['proxy_g'] is None else 'energy')
    valid = [r for r in ordered if r['proxy_g'] is not None]
    eligible = [r for r in valid if (r['proxy_g']-valid[0]['proxy_g'])*KCAL <= 6.+1e-8]
    if len(ordered) > n:
        for row in eligible:
            if len(selected) >= n or any(not x['hb_pattern'] for x, _ in selected.values()):
                break
            if not row['hb_pattern']:
                add(row, 'open')
        for row in eligible:
            if len(selected) >= n:
                break
            if all(row['hb_pattern'] != x['hb_pattern'] for x, _ in selected.values()):
                add(row, 'topology')
    for row in baseline:
        if len(selected) >= n:
            break
        add(row, 'energy')
    kept = [r for r in ordered if r['id'] in selected]
    return kept, dict(status='stratified', selected=[dict(id=r['id'], role=selected[r['id']][1])
                                                    for r in kept],
                      pool_patterns=len({r['hb_pattern'] for r in ordered}),
                      selected_patterns=len({r['hb_pattern'] for r in kept}))


def loose_gate(ordered, window, layered):
    """Retain one open D endpoint up to 5.5 only when the normal window has none."""
    low = min(r['opt_energy'] for r in ordered)
    for r in ordered:
        r['deltaE_D'] = (r['opt_energy']-low)*KCAL
    kept = [r for r in ordered if r['deltaE_D'] <= window+1e-8]
    if layered and not any(r['D_hb'] == 0 for r in kept):
        extra = next((r for r in ordered if r['D_hb'] == 0 and r['deltaE_D'] <= 5.5+1e-8), None)
        if extra:
            extra['open_reserve'] = True
            kept.append(extra)
    return kept


def review_weights(review, statistics):
    """Distinguish a measurable unstable leader from an unevaluable comparison."""
    mc = review.get('perturbation')
    if mc and mc['usable_draws']:
        review['weight_sensitive'] = min(mc['dp4_win_rate'], mc['sts_win_rate']) < .8
    probs = statistics.get('dp4plus_NMR_fast', {}).get('result', {}).get('probabilities_percent', {})
    leaders = []
    for name in ('C_scaled', 'C_combined'):
        table = probs.get(name, {})
        order = sorted(table, key=table.get, reverse=True)
        if len(order) >= 2 and table[order[0]]-table[order[1]] > 1e-8:
            leaders.append(order[0])
    if len(leaders) == 2 and leaders[0] != leaders[1]:
        review.update(scaled_combined_conflict=True, carbon_scaled_top=leaders[0],
                      carbon_combined_top=leaders[1])
        if review['status'] == 'pass':
            review['status'] = 'warning'
        review.setdefault('flags', []).append('C_scaled / C_combined 头名冲突')


def evidence(run):
    # Snapshot only the inputs, outputs and receipts used by the calculation.
    for folder in ('sampling', 'conformers', 'shermo'):
        for path in sorted((run/folder).rglob('*')):
            if path.is_file() and (path.suffix in ('.json', '.inp', '.log', '.ini', '.xyz', '.energies')
                                   or path.name == 'vibspectrum'):
                require(not path.is_symlink() and path.resolve().is_relative_to(run.resolve()),
                        'Invalid V6.2 evidence path')
                yield path.relative_to(run).as_posix(), digest(path)


def verify(run, manifest):
    require(digest(run/'v62_audit.json') == manifest['v62_audit_sha256'], 'Changed V6.2 audit')
    audit = json.loads((run/'v62_audit.json').read_text(encoding='utf8'))
    require(audit['artifacts'] == dict(evidence(run)), 'Changed V6.2 stage evidence')
    require(audit['protocol'] == PROTOCOL and enabled(manifest['config'])
            and audit['settings'] == manifest['config']['v62'], 'V6.2 protocol evidence mismatch')
    records = [dict(r) for r in manifest['records']]
    require(records, 'Missing V6.2 thermal records')
    low = min(r['gibbs_hartree'] for r in records)
    factors = [math.exp(-(r['gibbs_hartree']-low)*KCAL/(.00198720425864083*THERMO['T'])) for r in records]
    total = sum(factors)
    require(total > 0 and all(math.isclose(factor/total, r['weight'], rel_tol=1e-10)
                              for factor, r in zip(factors, records)), 'Changed Gibbs populations')
    chosen, coverage = select(records)
    require([r['id'] for r in chosen] == manifest['nmr_ids'] and records == manifest['records']
            and coverage == manifest['actual_nmr_coverage'], 'Changed V6.2 selection')
    return audit


def require_reusable(run, manifest, audit):
    """A verified historical result need not qualify for a new calculation."""
    policy = audit.get('rescue_policy')
    attempted = (audit.get('rescue') or any(r.get('rescued') for r in manifest['records'])
                 or any('/opt3/' in key or '/rescue_' in key for key in audit['artifacts']))
    # Before the switch to DEFGRID3, rejected attempts also affected the final pool.
    require(policy == RESCUE_POLICY or ('rescue_policy' not in audit and not attempted),
            'Incompatible V6.2 rescue policy. Keep the original result for read-only review. '
            'Use a new run_id only after confirming a new calculation.')
    validate_cached_threads(run, manifest)
