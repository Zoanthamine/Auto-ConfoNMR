import json

import pytest

import nmrflow
from polyol import assess_weights, configure, contact_probes, fingerprint, stratified_selection, validate
from postprocess import dp4plus, sts


def test_finite_budget_reserves_slots_for_contact_topologies(monkeypatch):
    from rdkit import Chem
    import polyol

    mol = Chem.AddHs(Chem.MolFromSmiles('OCCCO'))
    assert contact_probes(mol) == [(0, 5, 4), (4, 12, 0)]
    geometry = [['O', 0, 0, 0], ['C', 0, 1, 0], ['C', 1, 1, 0], ['C', 2, 1, 0],
                ['O', 2.9, 0, 0], ['H', 1, 0, 0]]
    assert fingerprint(geometry, [(0, 5, 4)]) == ((1, 5),)
    geometry[5] = ['H', -1, 0, 0]
    assert fingerprint(geometry, [(0, 5, 4)]) == ()

    frames = [(str(-100+(i-1)*.0001), [[a.GetSymbol(), i, a.GetIdx(), 0] for a in mol.GetAtoms()])
              for i in range(1, 24)]
    monkeypatch.setattr(polyol, 'fingerprint', lambda geom, _: ((1, 5),) if geom[0][1] < 18 else ())
    pool = nmrflow.select_ensemble(frames, 0, 1.3)
    selected, audit = stratified_selection(pool, 15, mol, lambda p, q: abs(p[0][1]-q[0][1]))
    assert len(selected) == 15 and max(row[0] for row in pool) == 21
    assert [row[0] for row in selected[:11]] == [*range(1, 11), 18]
    assert audit['selected'][10]['role'] == 'contact_free_basin'
    more, audit = stratified_selection(pool, 17, mol, lambda p, q: abs(p[0][1]-q[0][1]), 7)
    assert len(more) == 17 and audit['energy_core_target'] == 10
    assert len(stratified_selection(pool, 4, None, nmrflow.rms)[0]) == 4


def test_profile_parameters_require_finite_budget_and_same_solvent_protocol():
    cfg = {'max_conformers': 15, 'gfn2_energy_window_kcal': 5, 'shermo': {'T': 294, 'P': 1}}
    configure(cfg)
    assert cfg['sp_freq_window_kcal'] == 4.5
    validate(cfg)
    with pytest.raises(ValueError, match='positive conformer cap'):
        validate(dict(cfg, max_conformers=0))
    with pytest.raises(ValueError, match='CPCM'):
        validate(dict(cfg, orca_solvation=None))


def test_weight_gate_counts_uncomputed_population(monkeypatch):
    parameters = json.loads((nmrflow.ROOT/'calibration.json').read_text())
    dp_key = 'mPW1PW91|PCM|6-311+G(d,p)'
    assembled, states, raw = {'02': {}, '03': {}}, {}, []
    for cid, offset in [('leading', [0, .1, -.1, 0]), ('other', [7, -5, 4, -6])]:
        states[cid] = {'nmr_ids': ['one'], 'records': [
            {'id': 'one', 'gibbs_hartree': -100, 'sp_energy': -100},
            {'id': 'unshielded', 'gibbs_hartree': -99.98, 'sp_energy': -100.01}]}
        for method in assembled:
            tms = parameters['dp4'][dp_key]['TMS']['C'] if method == '02' else 190
            assembled[method][cid] = [dict(signal=f'C{i}', atoms=str(i), nucleus='C',
                                           experimental_ppm=ppm, shielding=tms-ppm+err,
                                           hybridization='sp3', carbon_type='sp3-CH3', heavy_atom='None')
                                      for i, (ppm, err) in enumerate(zip([12, 20, 32, 45], offset), 1)]
            raw.extend(dict(candidate=cid, conformer='one', atom=int(row['atoms']), method=method,
                            shielding_ppm=row['shielding']) for row in assembled[method][cid])
    dp = dp4plus(assembled['02'], parameters['dp4'][dp_key])
    st = sts(assembled['03'], parameters['sts']['CDCl3'])
    stats = {'dp4plus_02': {'parameter_key': dp_key, 'result': dp, 'nuclei': dp['nuclei']},
             'sts_03': {'parameter_key': 'CDCl3', 'result': st}}
    result = assess_weights(assembled, states, raw, stats, parameters, {}, temperature=298.15, draws=8)
    assert result['status'] == 'warning'
    assert result['dp4_metric'] == 'C_combined'
    assert result['perturbation']['usable_draws'] == 8
    assert result['gibbs']['shielding_coverage']['leading'] > .99
    assert result['electronic']['shielding_coverage']['leading'] < .01


def test_weight_gate_uses_usable_draws_and_flags_scaled_conflict():
    parameters = json.loads((nmrflow.ROOT/'calibration.json').read_text())
    dp_key = 'mPW1PW91|PCM|6-311+G(d,p)'
    assembled, states, raw = {'02': {}, '03': {}}, {}, []
    for cid, offset in [('leading', [0, .1, -.1, 0]), ('other', [7, -5, 4, -6])]:
        states[cid] = {'nmr_ids': ['one'], 'records': [
            {'id': 'one', 'gibbs_hartree': -100, 'sp_energy': -100}]}
        for method in assembled:
            tms = parameters['dp4'][dp_key]['TMS']['C'] if method == '02' else 190
            assembled[method][cid] = [dict(signal=f'C{i}', atoms=str(i), nucleus='C',
                                           experimental_ppm=ppm, shielding=tms-ppm+err,
                                           hybridization='sp3', carbon_type='sp3-CH3', heavy_atom='None')
                                      for i, (ppm, err) in enumerate(zip([12, 20, 32, 45], offset), 1)]
            raw.extend(dict(candidate=cid, conformer='one', atom=int(row['atoms']), method=method,
                            shielding_ppm=row['shielding']) for row in assembled[method][cid])
    dp = dp4plus(assembled['02'], parameters['dp4'][dp_key])
    # Force a C_scaled vs C_combined conflict in the reported DP4+ table
    dp['probabilities_percent']['C_scaled'] = {'leading': 20.0, 'other': 80.0}
    dp['probabilities_percent']['C_combined'] = {'leading': 90.0, 'other': 10.0}
    st = sts(assembled['03'], parameters['sts']['CDCl3'])
    stats = {'dp4plus_02': {'parameter_key': dp_key, 'result': dp, 'nuclei': dp['nuclei']},
             'sts_03': {'parameter_key': 'CDCl3', 'result': st}}
    result = assess_weights(assembled, states, raw, stats, parameters, {}, temperature=298.15, draws=5)
    assert result['perturbation']['usable_draws'] == 5
    assert result['perturbation']['dp4_win_rate'] == 1.0
    assert result['scaled_combined_conflict'] is True
    assert any('C_scaled' in note for note in result['notes'])
