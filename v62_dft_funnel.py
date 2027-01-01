"""Two optimization levels, SMD energies and one automatic frequency recovery attempt."""
from contextlib import contextmanager
from pathlib import Path
import re
import time

import orca7
from science_formats import NonpositiveFrequency, artifact_stem
from science_runtime import digest, require, save
from v62_geometry import check_frame
from v62_protocol import PROTOCOL, RESCUE_POLICY, evidence, endpoint_gate, loose_gate, select
from v62_proxy import gated, hb_pattern, sample, sph


def _compact(rows):
    return [{k: v for k, v in row.items() if k not in ('geometry', 'frequency', 'shermo_log', 'nmr')}
            for row in rows]


def run_pipeline(cfg, candidate, run, resources, *, opt_freq, sp, populations, rejected_opt):
    p = cfg['v62']
    layered = cfg.get('hbond_profile') == 'polyol'
    surface = 'CPCM' if layered else 'gas'
    stages, exclusions, flags = {}, [], []
    audit = dict(protocol=PROTOCOL, rescue_policy=RESCUE_POLICY, settings=p,
                 stages=stages, flags=flags, exclusions=exclusions,
                 energy_unit='Eh', relative_energy_unit='kcal/mol',
                 solvation=dict(optimization=surface, frequency=surface, sp='SMD', nmr='CPCM'),
                 timing_scope='current invocation including cache checks')
    target = run/'v62_audit.json'

    @contextmanager
    def timing(name):
        start = time.monotonic()
        try:
            yield
        finally:
            dt = time.monotonic()-start
            stage = stages.setdefault(name, dict(wall_s=0., allocated_core_h=0.))
            stage['wall_s'] += dt
            stage['allocated_core_h'] += dt*cfg['cores']/3600
            save(target, audit)

    def folder(row):
        return run/'conformers'/row['id']

    def optimize(row, variant):
        directory = folder(row)/variant
        result = opt_freq(resources/'03_orca_opt_tem1.inp', row['geometry'], cfg, directory, 'opt')
        return dict(row, geometry=result['geometry'], opt_energy=result['energy'])

    def frequency(row, name):
        directory = folder(row)/name
        try:
            result = opt_freq(resources/'04_orca_freq_tem.inp', row['geometry'], cfg, directory, 'freq')
        except NonpositiveFrequency as exc:
            return exc.minimum_cm1
        minimum = min(result['frequencies'])
        require(minimum > 0, 'Unverified ORCA frequency minimum')
        row['frequency'] = str(directory/(artifact_stem(directory, cfg, 'Orca', 'freq')+'.log'))
        return minimum

    def rescue(row, initial_min):
        # Only a complete nonpositive frequency result can enter this path.
        attempt = dict(id=row['id'], gate='optimization_unverified', recovered=False,
                       initial_smd_rank=row['smd_rank'], initial_deltaE_smd=row['deltaE_smd'],
                       initial_min_cm1=initial_min, final_min_cm1=None, grid='DEFGRID3')
        audit.setdefault('rescue', []).append(attempt)
        counts['rescue_opt'] += 1
        try:
            updated = optimize(row, 'opt3')
        except rejected_opt as exc:
            if 'ORCA optimization not converged' not in str(exc):
                raise
            attempt['gate'] = 'rescue_not_converged'
            return None
        gate = check_frame(mol, updated['geometry'])
        if not gate['valid']:
            attempt['gate'] = gate['reason']
            return None

        attempt['gate'] = 'frequency_unverified'
        counts['rescue_freq'] += 1
        attempt['final_min_cm1'] = frequency(updated, 'rescue_freq')
        if attempt['final_min_cm1'] <= 0:
            attempt['gate'] = 'nonpositive_frequency'
            return None

        # The original SMD energy belongs to the geometry before opt3.
        attempt['gate'] = 'smd_unverified'
        counts['rescue_sp'] += 1
        updated['sp_energy'] = sp(updated['geometry'], cfg, folder(updated)/'rescue_sp')
        updated['rescued'] = True
        attempt.update(gate='accepted', recovered=True)
        return updated

    def exclude(row, reason):
        exclusions.append(dict(id=row['id'], reason=reason))

    source = Path(candidate['input'])
    mol, starts, proxy = sample(cfg, run/'sampling', source, timing)
    audit.update({k: proxy[k] for k in ('ensemble_total', 'deltaG_proxy_N', 'gap_unavailable', 'selected')})
    audit['gfn2_count'] = len(proxy['pool'])
    counts = dict(crest=proxy['ensemble_total'], gfn2_opt=len(proxy['GFN2']['gates']),
                  omol=len(proxy['pool']), sph=sum('sph_kcal' in r for r in proxy['pool']),
                  loose=len(starts), sp=0, freq=0, rescue_opt=0, rescue_freq=0, rescue_sp=0,
                  thermal=0, nmr=0)
    audit['counts'] = counts
    if proxy['funnel_saturated']:
        flags.append('funnel_saturated')
    save(run/'sampling/atom_map.json', [dict(input_serial=i, calculation_atom=i, element=a.GetSymbol())
                                       for i, a in enumerate(mol.GetAtoms(), 1)])
    save(run/'sampling/sampling.json', dict(protocol=PROTOCOL, atom_reference=str(source),
         input_frame_count=proxy['ensemble_total'], rdkit_topology_filter=True, audit='proxy_audit.json'))
    with timing('D_LooseOpt'):
        loose = [optimize(row, 'opt1') for row in starts]
        unique = gated(mol, loose, 'opt_energy', 'D', audit)
        for row in unique:
            row['D_hb'] = len(hb_pattern(cfg, mol, row['geometry']))
        retained = loose_gate(unique, p['loose_opt_window_kcal'], layered)
        audit['D']['endpoints'] = _compact(unique)
        for row in unique:
            if row not in retained:
                exclude(row, 'D_energy_window')
        audit['D']['retained'] = [r['id'] for r in retained]
        counts.update(loose_unique=len(unique), strict=len(retained))
    with timing('A_Opt'):
        strict = [optimize(row, 'opt2') for row in retained]
        endpoints = gated(mol, strict, 'opt_energy', 'A', audit)
        for row in endpoints:
            row['delta_n_HB'] = len(hb_pattern(cfg, mol, row['geometry']))-row['gfn2_hb']
        changes = [r['delta_n_HB'] for r in endpoints]
        audit['HB_rates'] = dict(increase=sum(x > 0 for x in changes)/len(changes),
                                 same=changes.count(0)/len(changes),
                                 decrease=sum(x < 0 for x in changes)/len(changes))
    for row in endpoints:
        with timing('SMD'):
            counts['sp'] += 1
            row['sp_energy'] = sp(row['geometry'], cfg, folder(row)/'sp')
        with timing('endpoint_SPH'):
            row['endpoint_sph_kcal'] = sph(cfg, folder(row)/'sph', row['geometry'], mol)
    passed = endpoint_gate(endpoints, cfg['sp_freq_window_kcal'])
    audit['endpoints'] = _compact(endpoints)
    for row in endpoints:
        if row not in passed:
            exclude(row, 'endpoint_SPH_window')
    valid = []
    for row in passed:
        with timing('Freq'):
            counts['freq'] += 1
            initial_min = frequency(row, 'freq')
        if initial_min <= 0:
            if row['deltaE_smd'] > p['lowE_imag_rescue_kcal']+1e-8 and row['smd_rank'] > 3:
                exclusions.append(dict(id=row['id'], reason='highE_imag_dropped',
                                       initial_min_cm1=initial_min, initial_smd_rank=row['smd_rank']))
                continue
            with timing('rescue'):
                recovered = rescue(row, initial_min)
                if recovered is None:
                    exclude(row, 'lowE_imag_dropped')
                    if row['smd_rank'] == 1:
                        flags.append('lowest_smd_dropped')
                    if 'lowE_imag_dropped' not in flags:
                        flags.append('lowE_imag_dropped')
                    continue
                row = recovered
        row['n_HB'] = len(hb_pattern(cfg, mol, row['geometry']))
        valid.append(row)
    if not valid:
        save(target, audit)
        raise ValueError('No valid V6.2 frequencies')
    if audit.get('rescue'):
        valid = gated(mol, valid, 'opt_energy', 'after_rescue', audit)
    with timing('Shermo'):
        counts['thermal'] = len(valid)
        records = populations(valid, cfg, run/'shermo')
        for r in records:
            require(re.search(r'\b2\.4\.1\b', Path(r['shermo_log']).read_text(errors='replace')),
                    'Shermo 2.4.1 required')
        chosen, coverage = select(records)
        counts['nmr'] = len(chosen)
        for r in records[len(chosen):]:
            exclude(r, 'dynamic_NMR_cutoff')
    with timing('NMR_fast'):
        for row in chosen:
            log = orca7.run(folder(row)/'nmrNMR_fast', cfg, 'NMR_fast', row['geometry'])
            row['nmr'] = dict(NMR_fast=log)
    buckets = {key: sum(r['weight'] for r in records if min(r['n_HB'], 2) == n)
               for n, key in enumerate(('0', '1', '2+'))}
    audit['HB_populations'] = buckets
    audit.update(thermal=_compact(records), K=len(chosen), coverage=coverage, artifacts=dict(evidence(run)))
    save(target, audit)
    summary = {k: audit[k] for k in ('flags', 'deltaG_proxy_N', 'gap_unavailable', 'HB_rates',
                                      'stages', 'K', 'coverage', 'ensemble_total', 'HB_populations')}
    summary.update(counts=counts, rescue=audit.get('rescue', []),
                   B2=len(set(proxy['B2']['representatives'].values())), GFN2=len(proxy['pool']),
                   D=len(starts), A=len(endpoints), freq=len(passed), valid=len(records))
    result = dict(candidate=candidate['id'], config=cfg, ensemble_total=proxy['ensemble_total'],
                  dft_selected=len(starts), coverage_within_computed_ensemble=coverage,
                  target_population_coverage=.99, actual_nmr_coverage=coverage,
                  coverage_shortfall=coverage < .99-1e-9, records=records, nmr_ids=[r['id'] for r in chosen],
                  exclusions=exclusions, weight_model='orca_shermo_free_energy',
                  v62_summary=summary, v62_audit_sha256=digest(target))
    if layered:
        result['hbond_selection'] = proxy['hbond_selection']
    save(run/'conformers.json', result)
