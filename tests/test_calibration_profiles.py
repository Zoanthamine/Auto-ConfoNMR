import math

import pytest

import calibration_profiles as cp
import postprocess as pp


def test_stx_profile_isolated():
    original = cp.parameters({})
    trial = cp.parameters({'calibration': 'b97_3c_stx150'})
    assert original == cp.parameters({'calibration': 'official'})
    assert original['sts'] == trial['sts']
    assert original['dp4_classic'] == trial['dp4_classic']
    m01 = 'B3LYP|PCM|6-31G(d)'
    m02 = 'mPW1PW91|PCM|6-311+G(d,p)'
    m04 = 'mPW1PW91|Gas Phase|6-31G(d)'
    assert {k for k, v in original['dp4'].items() if trial['dp4'][k] != v} == {m01, m02, m04}
    assert trial['dp4'][m04]['TMS'] == {'C': 195.5464, 'H': 32.3626}
    assert trial['dp4'][m02]['TMS'] == {'C': 189.8797, 'H': 32.0297}
    for key in (m01, m02, m04):
        assert original['dp4'][key]['scaled'] == trial['dp4'][key]['scaled']
    mean, scale, df = trial['dp4'][m02]['unscaled']['H_sp3']
    assert (mean, df) == (0.0491, 2.89114)
    assert scale == pytest.approx(0.1209 * math.sqrt((df-2)/df))
    with pytest.raises(ValueError, match='Unknown calibration'):
        cp.parameters({'calibration': 'typo'})


def test_method01_stx_reference_and_unscaled_distributions():
    import spectrum
    key = 'B3LYP|PCM|6-31G(d)'
    cfg = {'calibration': cp.DEFAULT, 'postprocessing': [
        {'method': '01', 'kind': 'dp4plus', 'parameter_key': key}]}
    trial = cp.parameters(cfg)['dp4'][key]
    assert trial['use_fractional_df']
    assert spectrum.reference(cfg, '01')['TMS'] == {'C': 191.8565, 'H': 32.4212}
    expected = {'C_sp2': (-5.582, 2.3245, 4.62479), 'C_sp3': (0.9933, 1.8351, 6.06483),
                'H_sp2': (0.0046, 0.2069, 10.3365), 'H_sp3': (0.004, 0.1465, 7.44085)}
    for group, (mean, sd, df) in expected.items():
        assert trial['unscaled'][group] == pytest.approx([mean, sd*math.sqrt((df-2)/df), df])
    cfg['calibration'] = 'official'
    assert spectrum.reference(cfg, '01')['TMS']['C'] == 190.0717


def test_nh_common_mask_preserves_carbon_when_h_is_sparse():
    geom = [('N', 0, 0, 0), ('H', 1, 0, 0)]
    other = [('C', 0, 0, 0), ('H', 1, 0, 0)]
    rows = [dict(signal='x', atoms='2', nucleus='H'), dict(signal='y', atoms='3', nucleus='H')]
    rows.extend(dict(signal=str(i), atoms=str(i), nucleus='C') for i in range(4, 7))
    data = {m: dict(A=rows, B=rows) for m in ('02', '04')}
    result = pp.handle_exchangeable_protons({}, data, dict(A=geom, B=other))
    assert result['excluded_signals'] == ['x']
    for branch in data.values():
        assert all(len(r) == 4 for r in branch.values())
        assert all(len(r) == 3 for r in pp.comparison_rows('dp4plus', branch).values())


def test_contact_uses_population_not_frame_order():
    chem = pytest.importorskip('rdkit.Chem')
    mol = chem.AddHs(chem.MolFromSmiles('Oc1ccccc1C=O'))
    h = next(a.GetIdx() for a in mol.GetAtomWithIdx(0).GetNeighbors() if a.GetSymbol() == 'H')
    geom = [[a.GetSymbol(), 5*i, 0, 0] for i,a in enumerate(mol.GetAtoms())]
    geom[h][1] = 1
    geom[8][1] = 2.8
    opened = list(geom)
    opened[h] = ['H', -1, 0, 0]
    for w, excluded in [(0.8, []), (0.79, ['OH'])]:
        frames = [dict(geometry=opened, weight=1-w), dict(geometry=geom, weight=w)]
        data = {'04': {'A': [dict(signal='OH', atoms=str(h+1), nucleus='H'),
                             dict(signal='C', atoms='2', nucleus='C')]}}
        result = pp.handle_exchangeable_protons({}, data, {'A': opened}, {'A': mol}, {'A': frames})
        assert result['excluded_signals'] == excluded
        assert result['audit'][0]['occupancy'] == w


def test_filtered_signal_does_not_trigger_red_line():
    cfg = {'postprocessing': [{'kind': 'dp4plus', 'method': '02'}]}
    stats = {'dp4plus_02': {'result': {'probabilities_percent': {'all_combined': {'A': 100}}}}}
    rows = [dict(signal=str(i), atoms=str(i), nucleus='H', shielding=32-i,
                 experimental_ppm=float(i) if i != 2 else 14.) for i in range(2, 7)]
    data = {'02': {'A': rows}}
    geom = [('O', 0, 0, 0), ('H', 1, 0, 0)]
    def suspect():
        return pp.evaluate_absolute_quality(cfg, data, stats, {})['candidate_set_suspect']
    assert suspect()
    pp.handle_exchangeable_protons(cfg, data, {'A': geom})
    assert not suspect()
