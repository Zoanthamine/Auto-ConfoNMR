"""Bounded, topology-aware conformer selection for hydrogen-bond-rich systems."""

import math


PROFILE = 'polyol'
DEFAULT_CAP = 15
DEFAULT_WINDOW = 5.0
DEFAULT_SP_WINDOW = 3.5
HEAVY_RMSD = 0.25


def configure(cfg):
    """Apply the explicit profile while respecting the project budget."""
    cfg.update(hbond_profile=PROFILE, opt_engine='orca_b97_3c', opt_solvation='cpcm',
               orca_solvation={'model': 'CPCM'}, nmr_profile='orca7', sp_before_freq=True)
    cfg.setdefault('sp_freq_window_kcal', DEFAULT_SP_WINDOW)
    cfg['shermo'].update(T=298.15, ilowfreq=2, intpvib=100)


def validate(cfg):
    profile = cfg.get('hbond_profile', 'off')
    if profile not in ('off', PROFILE):
        raise ValueError('hbond_profile must be off or polyol')
    if profile == 'off':
        return
    if (cfg.get('opt_engine') != 'orca_b97_3c' or cfg.get('opt_solvation') != 'cpcm'
            or cfg.get('orca_solvation') != {'model': 'CPCM'}
            or cfg.get('nmr_profile') != 'orca7'):
        raise ValueError('polyol requires ORCA B97-3c/CPCM and orca7 NMR')
    if cfg.get('max_conformers', 0) <= 0 or cfg.get('gfn2_energy_window_kcal') is None:
        raise ValueError('polyol requires a positive conformer cap and finite GFN2 energy window')
    slots = cfg.get('hbond_reserve_slots')
    if slots is not None and (type(slots) is not int or not 0 <= slots < cfg['max_conformers']):
        raise ValueError('补充构象数必须是小于 DFT 构象上限的非负整数')
    if not cfg.get('sp_before_freq') or cfg.get('sp_freq_window_kcal') is None:
        raise ValueError('polyol requires SP before frequency and a finite SP cutoff')
    if (cfg.get('modules') or {}).get('conformer_weight') == 'gfn2_energy':
        raise ValueError('polyol requires DFT free-energy weights')
    sher = cfg['shermo']
    if (sher.get('T'), sher.get('ilowfreq'), sher.get('intpvib')) != (298.15, 2, 100):
        raise ValueError('polyol requires Shermo 298.15 K, ilowfreq=2 and intpvib=100')


def contact_probes(mol):
    """Enumerate intramolecular O/N–H donors and chemically plausible acceptors."""
    from rdkit import Chem

    donors = [(a.GetIdx(), h.GetIdx()) for a in mol.GetAtoms()
              if a.GetAtomicNum() in (7, 8) for h in a.GetNeighbors() if h.GetAtomicNum() == 1]
    if len({d for d, _ in donors}) < 2:
        return []
    # The Lipinski acceptor SMARTS excludes, among others, protonated and amide nitrogens.
    from rdkit.Chem.Lipinski import HAcceptorSmarts
    acceptors = {m[0] for m in mol.GetSubstructMatches(HAcceptorSmarts)}
    topology = Chem.GetDistanceMatrix(mol)
    return [(d, h, a) for d, h in donors for a in sorted(acceptors)
            if 2 <= topology[d, a] < 1e7]


def fingerprint(geometry, probes):
    coordinates = [atom[1:] for atom in geometry]
    contacts = set()
    for donor, hydrogen, acceptor in probes:
        d, h, a = (coordinates[i] for i in (donor, hydrogen, acceptor))
        ha = math.dist(h, a)
        if not 0 < ha <= 2.4 or math.dist(d, a) > 3.2:
            continue
        dh = math.dist(d, h)
        cosine = sum((x-y)*(z-y) for x, y, z in zip(d, h, a)) / (dh*ha) if dh else 1.0
        if cosine <= math.cos(math.radians(110)):
            contacts.add((donor+1, acceptor+1))
    return tuple(sorted(contacts))


def stratified_selection(pool, cap, mol, rms, reserve_slots=None):
    """Keep two thirds of the cap energy-led and cover additional contact/RMSD basins."""
    core_size = cap - (cap//3 if reserve_slots is None else reserve_slots)
    if mol is None:
        return pool[:cap], {'status': 'energy_fallback', 'reason': 'missing atom-order-verified bond graph'}
    probes = contact_probes(mol)
    if not probes:
        return pool[:cap], {'status': 'energy_fallback', 'reason': 'no eligible multi-donor contact topology'}
    heavy = [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() > 1]
    frames = [(frame, fingerprint(frame[2], probes), [frame[2][i] for i in heavy]) for frame in pool]
    # Deduplicate within each topology so hydrogen-bond rotamers remain eligible.
    clusters = {}
    unique, duplicates = [], []
    for frame, pattern, geom in frames:
        cluster = clusters.setdefault(pattern, [])
        if any(rms(geom, representative) < HEAVY_RMSD for representative in cluster):
            duplicates.append(frame[0])
            continue
        cluster.append(geom)
        unique.append((frame, pattern, geom))
    selected = unique[:core_size]
    covered = {item[1] for item in selected}
    roles = {str(item[0][0]): 'energy' for item in selected}
    remaining = unique[core_size:]
    # Reserve at most one slot for a contact-free basin if it survived the energy window.
    if () not in covered and len(selected) < cap:
        open_frame = next((item for item in remaining if not item[1]), None)
        if open_frame is not None:
            selected.append(open_frame)
            covered.add(())
            roles[str(open_frame[0][0])] = 'contact_free_basin'
    for item in remaining:
        if len(selected) >= cap:
            break
        if item[1] not in covered:
            covered.add(item[1])
            selected.append(item)
            roles[str(item[0][0])] = 'new_hbond_pattern'
    for item in remaining:
        if len(selected) >= cap:
            break
        if str(item[0][0]) not in roles:
            selected.append(item)
            roles[str(item[0][0])] = 'new_geometry_cluster'
    return [item[0] for item in selected], {
        'status': 'stratified', 'cap': cap, 'energy_core_target': core_size,
        'pool_size': len(pool), 'rmsd_cutoff_angstrom': HEAVY_RMSD, 'duplicates': duplicates,
        'pool_patterns': len(clusters), 'selected_patterns': len(covered),
        'selected': [{'frame': frame[0], 'role': roles[str(frame[0])], 'hbond_pattern': pattern}
                     for frame, pattern, _ in selected],
    }


def assess_weights(assembled, states, raw, statistics, parameters, rerank_pairs, *, temperature,
                   independent=True, draws=200, sigma=0.5, seed=432):
    """Re-score existing shielding tables on a common per-candidate conformer set."""
    import numpy as np
    from shift_statistics import dp4plus, linear_fit, sts

    tier = next((m for m in ('NMR_acc','NMR_fast','NMR_ctrl') if m in assembled),None)
    dp = statistics.get('dp4plus_'+str(tier), {})
    st = statistics.get('sts_'+str(tier), {})
    probabilities = dp.get('result', {}).get('probabilities_percent', {})
    if not independent or len(states) < 2 or 'C_combined' not in probabilities or not st.get('result'):
        return {'status': 'not_evaluated', 'reason': '需要独立归属、至少两个候选及可评分的 同档 ORCA DP4+ 和 STS'}
    h_available = {'C', 'H'} <= {key for key, state in dp.get('nuclei', {}).items()
                                   if state['status'] == 'scoreable'}
    metric = 'all_combined' if h_available else 'C_combined'
    dp_params, st_params = parameters['dp4'][dp['parameter_key']], parameters['sts'][st['parameter_key']]
    by_atom = {(r['candidate'], r['conformer'], r['method'], r['atom']): r['shielding_ppm']
               for r in raw if r['method'] in (tier,)}
    everything = {}
    for cid, state in sorted(states.items()):
        records = state['records']
        chosen = set(state['nmr_ids'])
        mask = np.array([r['id'] in chosen for r in records], dtype=bool)
        energies = np.array([[r.get(key, math.nan) for r in records]
                             for key in ('gibbs_hartree', 'sp_energy')])
        if not np.isfinite(energies).all() or not mask.any():
            return {'status': 'not_evaluated', 'reason': f'{cid} 缺少可核对的 Gibbs／单点电子能'}
        matrices, pairs = {}, {}
        for method in (tier,):
            rows = assembled[method][cid]
            index = {row['signal']: i for i, row in enumerate(rows)}
            pairs[method] = [(index[a], index[b]) for a, b in rerank_pairs.get(method, ())
                             if a in index and b in index]
            groups = [[int(a) for a in row['atoms'].split(';')] for row in rows]
            matrices[method] = np.array([
                [sum(by_atom[cid, r['id'], method, a] for a in group)/len(group) for group in groups]
                for r, kept in zip(records, mask) if kept])
        everything[cid] = ((energies-energies.min(axis=1, keepdims=True))*627.509474,
                           mask, matrices, pairs)

    def score(weights):
        data = {tier: {}}
        coverage = {}
        for cid, (energies, mask, matrices, pairs) in everything.items():
            energy = weights(cid, energies)
            population = np.exp(-(energy-energy.min())/(0.00198720425864083*temperature))
            selected = population[mask]
            mass = float(selected.sum()/population.sum())
            coverage[cid] = mass
            if mass <= 0:
                continue
            for method, matrix in matrices.items():
                values = selected @ matrix / selected.sum()
                for a, b in pairs[method]:
                    values[a], values[b] = sorted((values[a], values[b]))
                data[method][cid] = [dict(row, shielding=float(value))
                                     for row, value in zip(assembled[method][cid], values)]
        if len(data[tier]) != len(everything):
            return {}, {}, coverage
        tables = dp4plus(data[tier], dp_params)['probabilities_percent']
        dp_scores = tables.get(metric, {}) if not h_available or 'H_combined' in tables else {}
        st_scores = {cid: row['Prel_percent'] for cid, row in sts(data[tier], st_params).items()
                     if 'Prel_percent' in row}
        return dp_scores, st_scores, coverage

    def leader(scores):
        ranking = sorted(scores, key=scores.get, reverse=True)
        return ranking[0] if len(ranking) >= 2 and scores[ranking[0]]-scores[ranking[1]] > 1e-8 else None

    rng = np.random.default_rng(seed)
    base_dp, base_st, base_mass = score(lambda _, energy: energy[0])
    elec_dp, elec_st, electronic_mass = score(lambda _, energy: energy[1])
    dp_top, st_top = leader(base_dp), leader(base_st)
    dp_wins = st_wins = assessable = 0
    for _ in range(draws):
        pd, ps, mass = score(lambda _, energy: energy[0]+rng.normal(0, sigma, energy.shape[1]))
        if min(mass.values()) >= .90 and pd and ps:
            assessable += 1
            dp_wins += dp_top is not None and leader(pd) == dp_top
            st_wins += st_top is not None and leader(ps) == st_top
    original_dp = leader(probabilities[metric])
    original_st = leader({cid: r['Prel_percent'] for cid, r in st['result'].items() if 'Prel_percent' in r})
    mae = {}
    for cid, rows in assembled[tier].items():
        carbon = [row for row in rows if row['nucleus'] == 'C']
        shieldings = [row['shielding'] for row in carbon]
        observed = [row['experimental_ppm'] for row in carbon]
        slope, intercept = linear_fit(shieldings, observed)
        mae[cid] = sum(abs(slope*x+intercept-y) for x, y in zip(shieldings, observed))/len(carbon)
    mae_order = sorted(mae, key=mae.get)
    relative_gap = ((mae[mae_order[1]]-mae[mae_order[0]])/max(mae[mae_order[0]], 1e-12)
                    if len(mae_order) >= 2 else None)
    flags, notes = [], []
    if not dp_top or dp_top != st_top or dp_top != original_dp or st_top != original_st or not mae_order or dp_top != mae_order[0]:
        flags.append('DP4+、STS、C MAE 或原比较头名不一致')
    if not dp_top or base_dp[dp_top] <= 90 or (not h_available and (not st_top or base_st[st_top] <= 80)):
        flags.append('候选相对概率未过筛查阈值')
    if leader(elec_dp) != dp_top or leader(elec_st) != st_top:
        flags.append('改用电子能布居后头名变化')
    if min(*base_mass.values(), *electronic_mass.values()) < .90 or assessable/draws < .80:
        flags.append('已算屏蔽的构象布居覆盖不足以验证权重稳健性')
    dp_win_rate = dp_wins / assessable if assessable else 0.0
    st_win_rate = st_wins / assessable if assessable else 0.0
    if assessable == 0 or min(dp_win_rate, st_win_rate) < .80:
        flags.append('至少一个评分分支的扰动胜率低于 80%')
    if relative_gap is not None and relative_gap < .25:
        notes.append(tier+' 线性拟合碳 MAE 的相对领先幅度低于 25%，可核对已归属 ¹H、J 与 NOE')
    c_scaled_top = leader(probabilities.get('C_scaled', {}))
    c_combined_top = leader(probabilities.get('C_combined', {}))
    scaled_combined_conflict = bool(c_scaled_top and c_combined_top and c_scaled_top != c_combined_top)
    if scaled_combined_conflict:
        notes.append(tier+' 碳谱标定项（C_scaled）与含未标定项（C_combined）头名不一致，强极性溶剂下系统偏移可能影响未标定分数，请结合线性拟合 MAE、STS 及 ¹H/J/NOE 复核')
    h_counts = dp['nuclei'].get('H', {}).get('candidates', {})
    return {'status': 'warning' if flags else 'pass', 'flags': flags, 'notes': notes,
            'dp4_metric': metric, 'h_signal_count': {c: row['signal_count'] for c, row in h_counts.items()},
            'carbon_scaled_top': c_scaled_top, 'carbon_combined_top': c_combined_top,
            'scaled_combined_conflict': scaled_combined_conflict,
            'gibbs': {'dp4_top': dp_top, 'sts_top': st_top, 'dp4_percent': base_dp, 'sts_percent': base_st,
                      'shielding_coverage': base_mass},
            'electronic': {'dp4_top': leader(elec_dp), 'sts_top': leader(elec_st), 'dp4_percent': elec_dp,
                           'sts_percent': elec_st, 'shielding_coverage': electronic_mass},
            'perturbation': {'draws': draws, 'usable_draws': assessable, 'sigma_kcal': sigma, 'seed': seed,
                             'dp4_win_rate': dp_win_rate, 'sts_win_rate': st_win_rate},
            'method': tier, 'fitted_carbon_mae_ppm': mae, 'relative_mae_gap': relative_gap}
