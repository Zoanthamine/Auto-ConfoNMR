"""V4 Batch 2 tests: GEN-01 cross-class, GEN-02 assignment-free ANN-PRA, ENG-03, GEN-03 diastereotopic CH2 swap, GEN-06 HALA."""
import configparser
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest

import ann_pra
import annpra_posthoc
import diagnostic_report
import experiment_batch as eb
import nmrflow
import postprocess


ROOT = Path(__file__).resolve().parent.parent


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_nmr_log(log_path: Path, geom, shieldings):
    """Write minimal Gaussian GIAO shielding log + matching .gjf + receipt.json."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    gjf = log_path.with_suffix('.gjf')
    gjf.write_text('%chk=nmr.chk\n# mPW1PW91/6-31G(d) nmr=giao\n\nfixture\n\n0 1\n' +
                   '\n'.join(f'{el} {x:.6f} {y:.6f} {z:.6f}' for el, x, y, z in geom) + '\n\n',
                   encoding='utf-8')
    lines = [' Symbolic Z-matrix:', ' Standard orientation:',
             ' ---------------------------------------------------------------------',
             ' Center     Atomic      Atomic             Coordinates (Angstroms)',
             ' Number     Number       Type             X           Y           Z',
             ' ---------------------------------------------------------------------']
    elems = {'H': 1, 'C': 6, 'N': 7, 'O': 8, 'F': 9, 'Cl': 17, 'Br': 35}
    for idx, (el, x, y, z) in enumerate(geom, 1):
        lines.append(f'{idx:7d}{elems[el]:11d}{0:12d}{x:16.6f}{y:12.6f}{z:12.6f}')
    lines += [' ---------------------------------------------------------------------',
              ' SCF Done:  E(RB3LYP) =  -100.00000000     A.U. after   10 cycles',
              ' SCF GIAO Magnetic shielding tensor (ppm):']
    for idx, (el, _x, _y, _z) in enumerate(geom, 1):
        iso = shieldings[idx]
        lines.append(f'{idx:4d}  {el:<2s}   Isotropic = {iso:10.4f}   Anisotropy =   10.0000')
    lines.append(' Normal termination of Gaussian 16')
    log_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    stage = 'annpra_nmr' if log_path.parent.name == 'nmr04' else 'nmr'
    receipt = log_path.parent / 'receipt.json'
    receipt.write_text(json.dumps({
        'stage': stage,
        'input_sha256': _sha256_bytes(gjf),
        'output_sha256': _sha256_bytes(log_path),
    }), encoding='utf-8')


def _clean_4c_geometry():
    """Valid 11-atom acyclic geometry: C1(sp3 CH2OH), C2(sp3 CHBr), C3(sp2 CH=), C4(sp2 =CH2) + 5H + 1O + 1Br."""
    return [
        ('C', 0.00, 0.00, 0.00),     # 1: C1 sp3 CH2 (bonded to C2=1.54, O11=1.43, H5=1.09, H6=1.09 -> 4 nbrs)
        ('C', 1.54, 0.00, 0.00),     # 2: C2 sp3 CHBr (bonded to C1=1.54, C3=1.48, H7=1.09, Br8=1.94 -> 4 nbrs)
        ('C', 2.25, 1.30, 0.00),     # 3: C3 sp2 CH= (bonded to C2=1.48, C4=1.34, H9=1.09 -> 3 nbrs)
        ('C', 3.59, 1.30, 0.00),     # 4: C4 sp2 =CH2 (bonded to C3=1.34, H10=1.09 -> 2/3 nbrs => sp2)
        ('H', -0.45, 0.55, 0.80),    # 5: H5 on C1
        ('H', -0.45, 0.55, -0.80),   # 6: H6 on C1
        ('H', 1.90, -0.55, 0.80),    # 7: H7 on C2
        ('Br', 2.25, -0.85, -1.60),  # 8: Br8 on C2 (d=1.95 A)
        ('H', 1.75, 2.26, 0.00),     # 9: H9 on C3
        ('H', 4.15, 2.23, 0.00),     # 10: H10 on C4
        ('O', -0.50, -1.34, 0.00),   # 11: O11 on C1 (d=1.43 A)
    ]


def _setup_two_candidate_project(tmp_path: Path, cfg_overrides=None):
    proj = tmp_path / 'proj'
    out = proj / '过程文件'
    geom_a = _clean_4c_geometry()
    # Second geometry without Br (C4 replaced/same coordinates for structural comparison)
    geom_b = list(geom_a)
    geom_b[7] = ('H', 2.00, -0.60, -0.78)
    for cid, geom in (('cand_A', geom_a), ('cand_B', geom_b)):
        xyz = proj / f'{cid}.xyz'
        xyz.parent.mkdir(parents=True, exist_ok=True)
        xyz.write_text(nmrflow.xyz_text(geom, '-100.0'), encoding='utf-8')
        smap = out / cid / 'sampling' / 'atom_map.json'
        smap.parent.mkdir(parents=True, exist_ok=True)
        smap.write_text(json.dumps([
            {'calculation_atom': i, 'element': el} for i, (el, *_c) in enumerate(geom, 1)
        ]), encoding='utf-8')

    cfg = {
        'protocol': 'test',
        'candidates': [{'id': 'cand_A', 'input': 'cand_A.xyz'}, {'id': 'cand_B', 'input': 'cand_B.xyz'}],
        'output': '过程文件',
        'methods': ['01', '03', '04'],
        'solvent': 'chloroform',
        'charge': 0,
        'multiplicity': 1,
        'cores': 4,
        'memory_gb': 8,
        'orca_maxcore_mb': 1000,
        'max_conformers': 5,
        'population_coverage': 0.99,
        'shermo': {'T': 298.15, 'P': 1.0},
        'clustering': {'gfn1_rmsd': 0.5, 'gfn1_energy': 0.5, 'gfn2_rmsd': 0.3, 'gfn2_energy': 0.2, 'dft_rmsd': 0.3, 'dft_energy': 0.2},
        'modules': {'base': 'nmr', 'conformer_weight': 'free_energy', 'ann_pra': True, 'coupling': False, 'ecd': False},
        'module_analysis': {'annpra_method': '04', 'annpra_level': 'training'},
        'postprocessing': [
            {'kind': 'dp4plus', 'method': '01', 'parameter_key': 'B3LYP|PCM|6-31G(d)', 'allow_exploratory': True, 'differences': []},
            {'kind': 'sts', 'method': '03', 'parameter_key': 'CDCl3', 'allow_exploratory': True, 'differences': []},
        ],
        'experiment': 'experiment.csv',
        'assignments': 'assignments.csv',
        'allow_cross_class_candidates': True,
        'auto_swap_diastereotopic': False,
    }
    if cfg_overrides:
        cfg.update(cfg_overrides)

    shield_a = {
        '01': {1: 150.0, 2: 140.0, 3: 60.0, 4: 55.0, 5: 29.0, 6: 27.5, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0},
        '03': {1: 148.0, 2: 138.0, 3: 58.0, 4: 53.0, 5: 29.0, 6: 27.5, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0},
        '04': {1: 152.0, 2: 142.0, 3: 62.0, 4: 57.0, 5: 29.0, 6: 27.5, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0},
    }
    shield_b = {
        '01': {1: 149.0, 2: 130.0, 3: 61.0, 4: 54.0, 5: 28.9, 6: 27.4, 7: 26.9, 8: 28.2, 9: 24.4, 10: 23.9, 11: 0.0},
        '03': {1: 147.0, 2: 128.0, 3: 59.0, 4: 52.0, 5: 28.9, 6: 27.4, 7: 26.9, 8: 28.2, 9: 24.4, 10: 23.9, 11: 0.0},
        '04': {1: 151.0, 2: 132.0, 3: 63.0, 4: 56.0, 5: 28.9, 6: 27.4, 7: 26.9, 8: 28.2, 9: 24.4, 10: 23.9, 11: 0.0},
    }
    for cid, geom, smap_m in (('cand_A', geom_a, shield_a), ('cand_B', geom_b, shield_b)):
        cdir = out / cid
        rec = {
            'id': 'c001',
            'geometry': [list(a) for a in geom],
            'nmr_weight': 1.0,
            'nmr': {},
        }
        for mid in ('01', '03', '04'):
            sub = 'nmr04' if mid == '04' else f'nmr{mid}'
            lpath = cdir / 'conformers' / 'c001' / sub / f'nmr_{mid}.log'
            _write_nmr_log(lpath, geom, smap_m[mid])
            rec['nmr'][mid] = str(lpath)
        manifest = {
            'candidate': cid,
            'config': nmrflow.calculation_config({
                **cfg,
                'output': str(out),
                'candidates': [{'id': c['id'], 'input': str(proj / c['input'])} for c in cfg['candidates']],
            }),
            'coverage_within_computed_ensemble': 1.0,
            'ensemble_total': 1,
            'dft_selected': 1,
            'records': [rec],
            'nmr_ids': ['c001'],
        }
        (cdir / 'conformers.json').write_text(json.dumps(manifest), encoding='utf-8')
        (cdir / 'state.json').write_text(json.dumps({'identity': {'config': manifest['config']}, 'status': 'complete'}), encoding='utf-8')

    exp_csv = (
        'signal,nucleus,ppm\n'
        'C1,C,40.0\n'
        'C2,C,52.0\n'
        'C3,C,128.0\n'
        'C4,C,134.0\n'
        'H5,H,2.6\n'
        'H6,H,4.1\n'
        'H7,H,4.8\n'
        'H9,H,7.1\n'
        'H10,H,7.6\n'
    )
    (proj / 'experiment.csv').write_text(exp_csv, encoding='utf-8')
    assign_csv = (
        'candidate,signal,atoms,hybridization,carbon_type,heavy_atom\n'
        'cand_A,C1,1,sp3,sp3-CH2/CH/C,\n'
        'cand_A,C2,2,sp3,sp3-CH2/CH/C,\n'
        'cand_A,C3,3,sp2,sp2-CH,\n'
        'cand_A,C4,4,sp2,sp2-CH,\n'
        'cand_A,H5,5,sp3,,\n'
        'cand_A,H6,6,sp3,,\n'
        'cand_A,H7,7,sp3,,\n'
        'cand_A,H9,9,sp2,,\n'
        'cand_A,H10,10,sp2,,\n'
        'cand_B,C1,1,sp2,sp2-CH,\n'
        'cand_B,C2,2,sp3,sp3-CH2/CH/C,\n'
        'cand_B,C3,3,sp2,sp2-CH,\n'
        'cand_B,C4,4,sp2,sp2-CH,\n'
        'cand_B,H5,5,sp3,,\n'
        'cand_B,H6,6,sp3,,\n'
        'cand_B,H7,7,sp3,,\n'
        'cand_B,H9,9,sp2,,\n'
        'cand_B,H10,10,sp2,,\n'
    )
    (proj / 'assignments.csv').write_text(assign_csv, encoding='utf-8')
    cfg_abs = json.loads(json.dumps(cfg))
    cfg_abs['output'] = str(out)
    cfg_abs['candidates'] = [{'id': c['id'], 'input': str(proj / c['input'])} for c in cfg['candidates']]
    return proj, out, cfg_abs


def test_gen01_cross_class_candidates_and_workbook_export(tmp_path):
    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path)
    item = {'sample': 'single', 'experiment': proj / 'experiment.csv', 'assignments': proj / 'assignments.csv'}

    # Default False in strict mode fails, True succeeds with cross-class warning
    strict_cfg = dict(cfg_abs, allow_cross_class_candidates=False)
    with pytest.raises(ValueError, match='分类不一致'):
        eb.validate_sample(item, strict_cfg, out)

    report = eb.validate_sample(item, cfg_abs, out)
    assert any('跨分类比较模式' in w for w in report['warnings'])

    dest = out / 'exports_cross'
    postprocess.export(cfg_abs, out, proj, destination=dest)
    res = json.loads((dest / 'comparison_results.json').read_text(encoding='utf-8'))
    assert 'dp4plus_01' in res['statistics']
    book = openpyxl.load_workbook(dest / 'dp4plus_method01_exploratory.xlsx')
    assert 'Cross_class_input' in book.sheetnames


@pytest.mark.parametrize('mode', ['ranked', 'single', 'skipped', 'no_branches'])
def test_formal_export_winners_sts_residuals_and_diagnostic_status(tmp_path, mode):
    proj, out, cfg = _setup_two_candidate_project(tmp_path)
    calibration = json.loads((ROOT/'calibration.json').read_text(encoding='utf-8'))
    sts = calibration['sts']['CDCl3']
    tms = calibration['dp4']['B3LYP|PCM|6-31G(d)']['TMS']
    if mode == 'single':
        cfg['candidates'] = cfg['candidates'][1:]
    if mode == 'no_branches':
        cfg['postprocessing'] = []
    if mode == 'skipped':
        for branch in cfg['postprocessing']:
            branch['allow_exploratory'] = False
    (proj/'assignments.csv').write_text(
        (proj/'assignments.csv').read_text(encoding='utf-8').replace(
            'cand_B,C2,2,sp3,sp3-CH2/CH/C,\n', 'cand_B,C2,2,sp3,sp3-CH2/CH/C,C-Br\n'),
        encoding='utf-8')
    b_carbon = {1: 120., 2: 142., 3: 66., 4: 15.}
    kinds = ['sp2-CH', 'sp3-CH2/CH/C', 'sp2-CH', 'sp2-CH']
    ppm_c = {}
    for (index, shielding), kind in zip(b_carbon.items(), kinds):
        if index == 2:
            a, b = sts['heavy'][kind+'|C-Br']
            shielding = a*shielding+b
        a, b = sts['scale'][kind]
        ppm_c[index] = a*shielding+b
    ppm_h = dict(zip((5, 6, 7, 9, 10), (1., 2., 3., 4., 5.)))
    (proj/'experiment.csv').write_text(
        'signal,nucleus,ppm\n'+''.join(f'{el}{i},{el},{val}\n'
            for el, values in [('C', ppm_c), ('H', ppm_h)] for i, val in values.items()), encoding='utf-8')
    match_dp4 = {i: tms[el]-val for el, values in [('C', ppm_c), ('H', ppm_h)] for i, val in values.items()}
    scatter_h = dict(zip(ppm_h, [30., 20., 29., 25., 24.]))
    for candidate in cfg['candidates']:
        cid = candidate['id']
        path = out/cid/'conformers.json'
        manifest = json.loads(path.read_text(encoding='utf-8'))
        manifest['config'] = nmrflow.calculation_config(cfg)
        record = manifest['records'][0]
        geometry = _clean_4c_geometry()
        record['geometry'] = geometry
        if cid == 'cand_B':
            manifest.update(coverage_within_computed_ensemble=0.91, actual_nmr_coverage=0.91,
                            target_population_coverage=0.99, coverage_shortfall=True)
            shields = {'01': match_dp4, '03': {**b_carbon, **scatter_h}, '04': match_dp4}
        else:
            perturbed = {i: match_dp4[i] + delta for i, delta in zip(match_dp4, [40, -35, 20, -10, 3, -3, 2, -2, 1])}
            shields = {'01': perturbed, '03': {**dict(zip(b_carbon, [80., 55., 100., 120.])), **scatter_h},
                       '04': perturbed}
        for method, values in shields.items():
            _write_nmr_log(Path(record['nmr'][method]), geometry, {8: 0., 11: 0., **values})
        nmrflow.save(path, manifest)

    destination = out/'diagnostic'
    postprocess.export(cfg, out, proj, destination)
    result = json.loads((destination/'comparison_results.json').read_text(encoding='utf-8'))
    absolute = result['absolute_quality']
    eb.review_results(destination, {'sample': 'Batch A', 'warnings': []})
    report = (destination/'诊断报告.html').read_text(encoding='utf-8')
    assert '[NMR 覆盖率不足] cand_B 实际布居覆盖率 91.00%，目标 99.00%' in report
    if mode != 'ranked':
        assert absolute['status'] == 'not_evaluated'
        assert all(branch['status'] == 'not_evaluated' for branch in absolute['branches'].values())
        assert '整体可靠性提示（LIT-02）：尚未评估' in report
        assert '赢家候选的绝对偏差均在阈值内' not in report
        return
    stats = result['statistics']
    assert '赢家候选的绝对偏差均在阈值内' in report
    dp4plus = stats['dp4plus_01']['result']['probabilities_percent']['all_combined']
    assert dp4plus['cand_B'] > dp4plus['cand_A']
    assert stats['sts_03']['result']['cand_B']['Prel_percent'] > stats['sts_03']['result']['cand_A']['Prel_percent']
    for branch in absolute['branches'].values():
        assert branch['winner'] == 'cand_B'
        assert not branch['red_line_triggered']
    assert absolute['branches']['sts_03']['C_CMAE'] == pytest.approx(0, abs=1e-12)
    assert 'H_CMAE' not in absolute['branches']['sts_03']
    raw_fit = result['descriptive_fits']['03']['cand_B']
    assert raw_fit['C']['fitted_MAE'] > 2.5 and raw_fit['H']['fitted_MAE'] > 0.25
    assert '<td>dp4plus_01</td><td>all_combined</td><td>cand_B</td>' in report
    assert '<td>sts_03</td><td>Prel_percent</td><td>cand_B</td>' in report
    assert 'cand_B:100.0 / cand_A:0.0' in report
    sts_panel = report.split('id="p_cand_B_sts_03"', 1)[1].split('</table>', 1)[0]
    assert '¹³C 残差' in sts_panel and '<td>H5</td>' not in sts_panel and '¹H MAE' not in sts_panel


@pytest.mark.parametrize('carbon_signals', [0, 2])
def test_sparse_carbon_preserves_proton_dp4_and_records_sts_skip(tmp_path, carbon_signals):
    proj, out, cfg = _setup_two_candidate_project(tmp_path)
    experiment, assignments = proj/'experiment.csv', proj/'assignments.csv'
    exp = [row for row in postprocess.table(experiment)
           if row['nucleus'] == 'H' or row['signal'] in ['C1', 'C2'][:carbon_signals]]
    signals = {row['signal'] for row in exp}
    mapping = [row for row in postprocess.table(assignments) if row['signal'] in signals]
    # Keep the fixture independent of the licensed shared-class workbook.
    next(row for row in mapping if (row['candidate'], row['signal']) == ('cand_B', 'H5'))['hybridization'] = 'sp2'
    postprocess.write_csv(experiment, list(exp[0]), exp)
    postprocess.write_csv(assignments, list(mapping[0]), mapping)
    check = eb.validate_sample({'sample': 'sparse', 'experiment': experiment, 'assignments': assignments}, cfg, out)
    assert any('STS 至少需要 3 条' in message for message in check['warnings'])
    destination = out/'sparse'
    postprocess.export(cfg, out, proj, destination)
    result = json.loads((destination/'comparison_results.json').read_text(encoding='utf-8'))
    assert result['statistics']['sts_03']['status'] == 'insufficient_signals'
    assert set(result['statistics']['dp4plus_01']['result']['probabilities_percent']) == {
        'H_scaled', 'H_unscaled', 'H_combined', 'all_combined'}
    assert (destination/'dp4plus_method01_exploratory.xlsx').is_file()
    assert not (destination/'sts_method03_exploratory.xlsx').exists()
    assert 'STS 至少需要 3 条' in diagnostic_report.build(destination).read_text(encoding='utf-8')


def test_comparison_report_uses_module_summaries_from_its_own_batch(tmp_path):
    import coupling
    import ecd
    proj, out, cfg = _setup_two_candidate_project(tmp_path, cfg_overrides={
        'modules': {'base': 'nmr', 'coupling': True, 'ecd': True, 'ann_pra': False, 'spectra': False},
    })
    settings = configparser.ConfigParser(interpolation=None)
    settings.read_dict({'对比': {'experiment': 'experiment.csv', 'assignments': 'assignments.csv'}})
    old = out/'module_exports/coupling/J_comparison_bally.csv'
    old.parent.mkdir(parents=True)
    old.write_text('candidate,error_hz\ncand_A,99\n', encoding='utf-8')

    def export_j(*args, destination, evidence, shift_data):
        assert (out/'.workflow.guard_post').is_dir()
        assert shift_data is not None
        destination.mkdir(parents=True)
        (destination/'J_comparison_bally.csv').write_text('candidate,error_hz\ncand_A,1.50\n', encoding='utf-8')
        (destination/'DU4_comparison.csv').write_text('candidate,error_hz\ncand_A,-0.25\n', encoding='utf-8')

    def export_ecd(*args, destination, evidence):
        destination.mkdir(parents=True)
        nmrflow.save(destination/'metadata.json', {
            'status': 'ecd_exports_complete', 'coverage': {'cand_A': 1, 'cand_B': 1},
            'experimental_sha256': 'current-ecd',
        })

    with patch.object(coupling, 'export_all', side_effect=export_j) as j, patch.object(
            ecd, 'export_all', side_effect=export_ecd) as circular:
        result = eb.run_batch(proj, cfg, settings)
    j.assert_called_once()
    circular.assert_called_once()
    destination = proj/result['samples'][0]['result']
    old.write_text('candidate,error_hz\ncand_A,17\n', encoding='utf-8')
    for path in (destination/'诊断报告.html', diagnostic_report.build(destination)):
        report = path.read_text(encoding='utf-8')
        assert '平均 |ΔJ| = 1.50 Hz' in report
        assert 'DU4 平均 |ΔJ| = 0.25 Hz' in report
        assert '已配对实验（2 个候选）' in report


def test_gen06_halogen_hala_warnings_and_dp4plus_sensitivity(tmp_path):
    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path)
    item = {'sample': 'single', 'experiment': proj / 'experiment.csv', 'assignments': proj / 'assignments.csv'}
    report = eb.validate_sample(item, cfg_abs, out)
    assert any('[HALA 预警]' in w and 'Br' in w for w in report['warnings'])

    dest = out / 'exports_hala'
    postprocess.export(cfg_abs, out, proj, destination=dest)
    res = json.loads((dest / 'comparison_results.json').read_text(encoding='utf-8'))
    assert any('[HALA 预警]' in w for w in res['hala_warnings'])
    sens = res['dp4plus_sensitivity_excluding_alpha_Br']
    assert 'dp4plus_01' in sens
    assert sens['dp4plus_01']['status'] == 'complete'
    assert sens['dp4plus_01']['excluded_signals'] == ['C2']
    assert set(sens['dp4plus_01']['probabilities_percent']['all_combined']) == {'cand_A', 'cand_B'}


def test_gen06_check_cli_emits_hala_warning(tmp_path):
    import shutil
    wf = tmp_path / 'wf'
    shutil.copytree(ROOT, wf, ignore=shutil.ignore_patterns('.git', '__pycache__', '.pytest_cache', '.venv', 'upstream'))
    for fname in ('isostat',):
        p = wf / 'resources' / fname
        p.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
        p.chmod(0o755)
    xyz = tmp_path / 'bromide.xyz'
    xyz.write_text(nmrflow.xyz_text(_clean_4c_geometry(), '-100.0'), encoding='utf-8')
    cfg = json.loads((ROOT / 'job.example.json').read_text(encoding='utf-8'))
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    for name in cfg['software']:
        p = bin_dir / name
        p.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
        p.chmod(0o755)
        cfg['software'][name] = str(p)
    cfg['candidates'] = [{'id': 'bromide', 'input': str(xyz.name)}]
    cfg['modules'] = {'base': 'conformers', 'conformer_weight': 'gfn2_energy'}
    cfg['input_energy_model'] = 'gfn2'
    cfg['opt_engine'] = 'orca_r2scan3c'
    cfg['coupling_mode'] = 'bally_du4'
    cfg['budget_profile'] = 'rigid'
    cfg['max_conformers'] = 10
    cfg['gfn2_energy_window_kcal'] = 5.0
    cfg_path = tmp_path / 'job.json'
    cfg_path.write_text(json.dumps(cfg), encoding='utf-8')
    proc = subprocess.run(
        [sys.executable, str(wf / 'nmrflow.py'), 'check', str(cfg_path)],
        capture_output=True, text=True, check=True,
    )
    assert '[HALA WARNING]' in proc.stdout and 'Br' in proc.stdout


def test_gen03_diastereotopic_ch2_autoswap(tmp_path):
    # Test swapping H5 <-> H6: intentionally reverse cand_A's H5/H6 shieldings so swap lowers 1H MAE
    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path, cfg_overrides={'auto_swap_diastereotopic': True})
    cdir = out / 'cand_A'
    geom_a = _clean_4c_geometry()
    # Swap H5 and H6 shieldings relative to exp (exp H5=2.6 expects ~29.2, exp H6=4.1 expects ~27.7)
    swapped_s01 = {1: 150.0, 2: 140.0, 3: 60.0, 4: 55.0, 5: 27.5, 6: 29.0, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0}
    lpath = cdir / 'conformers' / 'c001' / 'nmr01' / 'nmr_01.log'
    _write_nmr_log(lpath, geom_a, swapped_s01)

    dest = out / 'exports_swap'
    postprocess.export(cfg_abs, out, proj, destination=dest)
    res = json.loads((dest / 'comparison_results.json').read_text(encoding='utf-8'))
    swaps = res['diastereotopic_swaps']
    assert swaps['enabled'] is True
    assert any(s['candidate'] == 'cand_A' and {s['signal_a'], s['signal_b']} == {'H5', 'H6'} for s in swaps['swaps'])
    assert (dest / 'diastereotopic_swaps.json').is_file()


def test_gen02_and_eng03_assignment_free_annpra(tmp_path):
    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path)
    # Remove assignments.csv so ANN-PRA must run assignment-free!
    (proj / 'assignments.csv').unlink()

    # Check infer_carbon_hybridizations directly
    hybrids = ann_pra.infer_carbon_hybridizations(_clean_4c_geometry())
    assert hybrids == {1: 'sp3', 2: 'sp3', 3: 'sp2', 4: 'sp2'}

    dest_full = out / 'annpra_free_4c'
    ann_pra.export_all(cfg_abs, out, proj, destination=dest_full)
    proto = json.loads((dest_full / 'annpra_protocol.json').read_text(encoding='utf-8'))
    assert proto['assignment_mode'] == 'assignment_free_ranked'
    assert proto['inputs_sha256']['assignments'] is None
    assert (dest_full / 'annpra_report.xlsx').is_file()

    idx = ann_pra._match_sorted_carbons(
        [('s1', 150.0), ('s2', 130.0), ('s3', 40.0), ('s4', 20.0)],
        [(1, 30.0, 150.1, 'sp2'), (2, 50.0, 129.8, 'sp2'), (3, 110.0, 80.0, 'sp3'), (4, 140.0, 40.2, 'sp3'), (5, 160.0, 19.9, 'sp3')],
    )
    assert idx == [0, 1, 3, 4]  # skips the unobserved 80.0 ppm carbon at index 2!

    # Test annpra_posthoc.run without assignments.csv via project.ini
    ini = proj / 'project.ini'
    ini.write_text('[对比]\nassignments = assignments.csv\nexperiment = experiment.csv\nexperiment_pattern = experiment_*.csv\n', encoding='utf-8')
    settings = configparser.ConfigParser(interpolation=None)
    settings.read(ini, encoding='utf-8-sig')
    record = annpra_posthoc.run(proj, cfg_abs, settings, check_only=True, method='04')
    assert record['status'] == 'checked'
    assert record['samples'][0]['sample'] == 'single'


def test_self03_hala_skip_precedence_with_two_h_signals(tmp_path):
    """SELF-03: ensure 1..2 remaining 1H signals skip cleanly even when C signals > 0."""
    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path)
    geom = _clean_4c_geometry()
    geom_no_br = [list(a) for a in geom]
    # Keep 4C and only 2H (H7, H9) + alpha-Br on C2; drop C2 leaves 3C (>=3) and 2H (<3 -> invalid H regression).
    # Instead construct assembled directly to test evaluate_halogen_hala skip condition.
    assembled = {
        '01': {
            'cand_A': [
                {'signal': 'C1', 'nucleus': 'C', 'atoms': '1', 'hybridization': 'sp3', 'carbon_type': 'sp3-CH2/CH/C', 'heavy_atom': '', 'experimental_ppm': 40.0, 'shielding': 150.0},
                {'signal': 'C2', 'nucleus': 'C', 'atoms': '2', 'hybridization': 'sp3', 'carbon_type': 'sp3-CH2/CH/C', 'heavy_atom': '', 'experimental_ppm': 52.0, 'shielding': 140.0},
                {'signal': 'C3', 'nucleus': 'C', 'atoms': '3', 'hybridization': 'sp2', 'carbon_type': 'sp2-CH', 'heavy_atom': '', 'experimental_ppm': 128.0, 'shielding': 60.0},
                {'signal': 'C4', 'nucleus': 'C', 'atoms': '4', 'hybridization': 'sp2', 'carbon_type': 'sp2-CH', 'heavy_atom': '', 'experimental_ppm': 134.0, 'shielding': 55.0},
                {'signal': 'H5', 'nucleus': 'H', 'atoms': '5', 'hybridization': 'sp3', 'carbon_type': '', 'heavy_atom': '', 'experimental_ppm': 2.6, 'shielding': 29.0},
                {'signal': 'H6', 'nucleus': 'H', 'atoms': '6', 'hybridization': 'sp3', 'carbon_type': '', 'heavy_atom': '', 'experimental_ppm': 4.1, 'shielding': 27.5},
            ],
            'cand_B': [
                {'signal': 'C1', 'nucleus': 'C', 'atoms': '1', 'hybridization': 'sp3', 'carbon_type': 'sp3-CH2/CH/C', 'heavy_atom': '', 'experimental_ppm': 40.0, 'shielding': 149.0},
                {'signal': 'C2', 'nucleus': 'C', 'atoms': '2', 'hybridization': 'sp3', 'carbon_type': 'sp3-CH2/CH/C', 'heavy_atom': '', 'experimental_ppm': 52.0, 'shielding': 130.0},
                {'signal': 'C3', 'nucleus': 'C', 'atoms': '3', 'hybridization': 'sp2', 'carbon_type': 'sp2-CH', 'heavy_atom': '', 'experimental_ppm': 128.0, 'shielding': 61.0},
                {'signal': 'C4', 'nucleus': 'C', 'atoms': '4', 'hybridization': 'sp2', 'carbon_type': 'sp2-CH', 'heavy_atom': '', 'experimental_ppm': 134.0, 'shielding': 54.0},
                {'signal': 'H5', 'nucleus': 'H', 'atoms': '5', 'hybridization': 'sp3', 'carbon_type': '', 'heavy_atom': '', 'experimental_ppm': 2.6, 'shielding': 28.9},
                {'signal': 'H6', 'nucleus': 'H', 'atoms': '6', 'hybridization': 'sp3', 'carbon_type': '', 'heavy_atom': '', 'experimental_ppm': 4.1, 'shielding': 27.4},
            ],
        }
    }
    params = json.loads((ROOT / 'calibration.json').read_text(encoding='utf-8'))
    _w, sens = postprocess.evaluate_halogen_hala(cfg_abs, assembled, {'cand_A': geom, 'cand_B': geom_no_br}, params)
    assert sens['dp4plus_01']['status'] == 'complete'
    assert sens['dp4plus_01']['nuclei']['H']['status'] == 'insufficient_signals'
    assert set(sens['dp4plus_01']['probabilities_percent']) == {
        'C_scaled', 'C_unscaled', 'C_combined', 'all_combined'}


def test_self04_job_example_aligned_with_v4():
    example = json.loads((ROOT / 'job.example.json').read_text(encoding='utf-8'))
    assert example['protocol'] == 'Auto_ConfoNMR_V4.5'
    assert example['opt_engine'] == 'orca_b97_3c'
    assert example['opt_solvation'] == 'none'
    assert example['sampling_engine'] == 'crest_gff_gfn2'
    for branch in example['postprocessing']:
        assert any('ORCA B97-3c' in d for d in branch['differences'])
        assert not any('B3LYP-D3BJ/6-31G(d)' in d for d in branch['differences'])


def test_lit03_exchangeable_protons_warning_and_exclusion(tmp_path):
    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path)
    # Append exchangeable -OH proton (atom 12 bonded to O11 at (-0.50, -1.34, 0.00))
    geom_a = _clean_4c_geometry() + [('H', -1.05, -2.10, 0.00)]
    geom_b = list(geom_a)
    geom_b[7] = ('H', 2.00, -0.60, -0.78)
    shield_a = {
        '01': {1: 150.0, 2: 140.0, 3: 60.0, 4: 55.0, 5: 29.0, 6: 27.5, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0, 12: 22.0},
        '03': {1: 148.0, 2: 138.0, 3: 58.0, 4: 53.0, 5: 29.0, 6: 27.5, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0, 12: 22.0},
        '04': {1: 152.0, 2: 142.0, 3: 62.0, 4: 57.0, 5: 29.0, 6: 27.5, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0, 12: 22.0},
    }
    shield_b = {
        '01': {1: 149.0, 2: 130.0, 3: 61.0, 4: 54.0, 5: 28.9, 6: 27.4, 7: 26.9, 8: 28.2, 9: 24.4, 10: 23.9, 11: 0.0, 12: 22.5},
        '03': {1: 147.0, 2: 128.0, 3: 59.0, 4: 52.0, 5: 28.9, 6: 27.4, 7: 26.9, 8: 28.2, 9: 24.4, 10: 23.9, 11: 0.0, 12: 22.5},
        '04': {1: 151.0, 2: 132.0, 3: 63.0, 4: 56.0, 5: 28.9, 6: 27.4, 7: 26.9, 8: 28.2, 9: 24.4, 10: 23.9, 11: 0.0, 12: 22.5},
    }
    for cid, geom, smap_m in (('cand_A', geom_a, shield_a), ('cand_B', geom_b, shield_b)):
        cdir = out / cid
        (cdir / 'sampling' / 'atom_map.json').write_text(json.dumps([
            {'calculation_atom': i, 'element': el} for i, (el, *_c) in enumerate(geom, 1)
        ]), encoding='utf-8')
        manifest = json.loads((cdir / 'conformers.json').read_text(encoding='utf-8'))
        manifest['records'][0]['geometry'] = [list(a) for a in geom]
        for mid in ('01', '03', '04'):
            sub = 'nmr04' if mid == '04' else f'nmr{mid}'
            lpath = cdir / 'conformers' / 'c001' / sub / f'nmr_{mid}.log'
            _write_nmr_log(lpath, geom, smap_m[mid])
        (cdir / 'conformers.json').write_text(json.dumps(manifest), encoding='utf-8')

    with (proj / 'experiment.csv').open('a', encoding='utf-8') as f:
        f.write('H12,H,9.5\n')
    with (proj / 'assignments.csv').open('a', encoding='utf-8') as f:
        f.write('cand_A,H12,12,sp3,,\ncand_B,H12,12,sp3,,\n')

    item = {'sample': 'single', 'experiment': proj / 'experiment.csv', 'assignments': proj / 'assignments.csv'}
    report = eb.validate_sample(item, cfg_abs, out)
    assert any('[可交换质子预警]' in w and 'H12' in w for w in report['warnings'])

    dest_warn = out / 'exports_exch_warn'
    postprocess.export(dict(cfg_abs, exclude_exchangeable_h=False), out, proj, destination=dest_warn)
    res_warn = json.loads((dest_warn / 'comparison_results.json').read_text(encoding='utf-8'))
    assert res_warn['exchangeable_protons']['exclude_enabled'] is False
    assert res_warn['exchangeable_protons']['flagged_signals'] == ['H12']
    assert res_warn['exchangeable_protons']['excluded_signals'] == []

    cfg_excl = dict(cfg_abs)  # New default must exclude without an explicit option.
    dest_excl = out / 'exports_exch_excl'
    postprocess.export(cfg_excl, out, proj, destination=dest_excl)
    res_excl = json.loads((dest_excl / 'comparison_results.json').read_text(encoding='utf-8'))
    assert res_excl['exchangeable_protons']['exclude_enabled'] is True
    assert res_excl['exchangeable_protons']['excluded_signals'] == ['H12']
    csv_signals = {row['signal'] for row in postprocess.table(dest_excl / 'method01_comparison_input.csv')}
    assert 'H12' not in csv_signals


def test_self01_diastereotopic_swap_records_pre_swap_and_rank_change_warning(tmp_path):
    """SELF-01: report pre/post DP4+ probabilities and flag rank inversions after CH2 swap."""
    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path, cfg_overrides={'auto_swap_diastereotopic': True})
    geom_a = _clean_4c_geometry()
    geom_b = list(geom_a)
    geom_b[7] = ('H', 2.00, -0.60, -0.78)
    # Match C shieldings closely between candidates so H determines the winner; give cand_A swapped H5/H6
    # that loses heavily before swap and wins clearly after swap.
    s_a_01 = {1: 150.0, 2: 140.0, 3: 60.0, 4: 55.0, 5: 27.6, 6: 29.1, 7: 26.9, 8: 0.0, 9: 24.6, 10: 24.1, 11: 0.0}
    s_b_01 = {1: 150.0, 2: 140.0, 3: 60.0, 4: 55.0, 5: 28.8, 6: 28.0, 7: 26.8, 8: 28.2, 9: 24.5, 10: 24.0, 11: 0.0}
    _write_nmr_log(out / 'cand_A' / 'conformers' / 'c001' / 'nmr01' / 'nmr_01.log', geom_a, s_a_01)
    _write_nmr_log(out / 'cand_B' / 'conformers' / 'c001' / 'nmr01' / 'nmr_01.log', geom_b, s_b_01)

    dest = out / 'exports_bias'
    postprocess.export(cfg_abs, out, proj, destination=dest)
    res = json.loads((dest / 'comparison_results.json').read_text(encoding='utf-8'))
    swaps = res['diastereotopic_swaps']
    assert 'pre_swap_probabilities_percent' in swaps
    assert 'dp4plus_01' in swaps['pre_swap_probabilities_percent']
    assert swaps['rank_changed'] is True
    assert any('[选择偏倚警告]' in w and 'dp4plus_01' in w for w in swaps['warnings'])
    disk_swaps = json.loads((dest / 'diastereotopic_swaps.json').read_text(encoding='utf-8'))
    assert disk_swaps == swaps
    snapshot = {(row['method'], row['candidate'], row['signal']): row['atoms']
                for row in postprocess.table(dest/'assignment_snapshot.csv')}
    assert snapshot['01', 'cand_A', 'H5'] == '6'
    assert snapshot['03', 'cand_A', 'H5'] == '5'
    html = diagnostic_report.build(dest).read_text(encoding='utf-8')
    for method, atom in [('01', 'H6'), ('03', 'H5')]:
        panel = html.split(f'id="p_cand_A_{method}"', 1)[1].split('</section>', 1)[0]
        row = next(fragment.split('</tr>', 1)[0] for fragment in panel.split('<tr')
                   if 'data-signal="H5"' in fragment)
        assert '<td>'+atom+'</td>' in row


def test_ch2_pairing_per_method_and_ch2_lock_csv_end_to_end(tmp_path):
    """End-to-end verification of per-method CH2 ranking, ch2_lock CSV column, and config/cache invariants."""
    import project_console as pc

    proj, out, cfg_abs = _setup_two_candidate_project(tmp_path, cfg_overrides={
        'methods': ['01', '03'],
        'ch2_pairing': 'shift_rank',
    })
    # Make method 01 and 03 assign opposite H5/H6 ranks in cand_A so per-method ranking differs!
    geom_a = _clean_4c_geometry()
    s01_a = {1: 150.0, 2: 140.0, 3: 60.0, 4: 55.0, 5: 27.4, 6: 29.0, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0}
    s03_a = {1: 148.0, 2: 138.0, 3: 58.0, 4: 53.0, 5: 29.0, 6: 27.4, 7: 26.8, 8: 0.0, 9: 24.5, 10: 24.0, 11: 0.0}
    _write_nmr_log(out / 'cand_A' / 'conformers' / 'c001' / 'nmr01' / 'nmr_01.log', geom_a, s01_a)
    _write_nmr_log(out / 'cand_A' / 'conformers' / 'c001' / 'nmr03' / 'nmr_03.log', geom_a, s03_a)

    # First check validate_sample accepts optional ch2_lock column and rejects invalid values.
    assign_text = (proj / 'assignments.csv').read_text(encoding='utf-8').splitlines()
    locked_lines = [assign_text[0] + ',ch2_lock']
    for line in assign_text[1:]:
        locked_lines.append(line + (',true' if line.startswith('cand_A,H5,') else ','))
    (proj / 'assignments.csv').write_text('\n'.join(locked_lines) + '\n', encoding='utf-8')
    cfg_abs['methods'] = ['01', '03']
    item = {'sample': 's', 'experiment': proj / 'experiment.csv', 'assignments': proj / 'assignments.csv'}
    report = eb.validate_sample(item, cfg_abs, out)
    assert report['signals'] == 9

    dest_locked = out / 'exports_locked_csv'
    postprocess.export(cfg_abs, out, proj, destination=dest_locked)
    snap_locked = {(r['method'], r['candidate'], r['signal']): r['atoms']
                   for r in postprocess.table(dest_locked / 'assignment_snapshot.csv')}
    # C1 is locked via ch2_lock=true, so cand_A H6 (exp=4.1 -> Ha) stays atom 6 across both methods!
    assert snap_locked['01', 'cand_A', 'C1-Ha'] == '6'
    assert snap_locked['03', 'cand_A', 'C1-Ha'] == '6'

    # Now remove lock and test per-method shift_rank: 01 uses atom 5 (shield 27.4), 03 uses atom 6 (shield 27.4)!
    (proj / 'assignments.csv').write_text('\n'.join(assign_text) + '\n', encoding='utf-8')
    dest_per_method = out / 'exports_per_method'
    postprocess.export(cfg_abs, out, proj, destination=dest_per_method)
    snap = {(r['method'], r['candidate'], r['signal']): r['atoms']
            for r in postprocess.table(dest_per_method / 'assignment_snapshot.csv')}
    assert snap['01', 'cand_A', 'C1-Ha'] == '5'
    assert snap['03', 'cand_A', 'C1-Ha'] == '6'
    numbering = json.loads((dest_per_method / 'model_numbering.json').read_text(encoding='utf-8'))
    assert numbering['per_method_shift_rank'] is True
    assert numbering['ch2_site_meta']['C1']['cross_method_disagreement'] is True
    assert numbering['ch2_site_meta']['C1']['confidence'] == 'low'
    # Audit still preserves original physical assignment MAE != ranked MAE.
    audit_rows = [r for r in postprocess.table(dest_per_method / 'ch2_shift_audit.csv')
                  if r['method'] == '01' and r['candidate'] == 'cand_A']
    assert audit_rows and audit_rows[0]['assigned_high_atom'] == '6' and audit_rows[0]['ranked_high_atom'] == '5'

    # Invalid ch2_lock value must fail loudly.
    bad_lines = [assign_text[0] + ',ch2_lock'] + [line + ',maybe' for line in assign_text[1:]]
    (proj / 'assignments.csv').write_text('\n'.join(bad_lines) + '\n', encoding='utf-8')
    with pytest.raises(ValueError, match='ch2_lock'):
        eb.validate_sample(item, cfg_abs, out)

    # settings_text + base_calculation_config invariance for ch2_pairing / locked_ch2_sites.
    cfg_a = dict(cfg_abs, nmr_profile='legacy_pcm_g09', clustering_profile='coarse',
                 sampling_engine='crest_gff_gfn2', sampling_solvation='alpb',
                 ch2_pairing='shift_rank', locked_ch2_sites=[])
    cfg_b = dict(cfg_a, ch2_pairing='strict_assigned', locked_ch2_sites=['C1', 'C3'])
    assert nmrflow.base_calculation_config(cfg_a) == nmrflow.base_calculation_config(cfg_b)
    ini_text = pc.settings_text(cfg_b)
    assert 'ch2_pairing = strict_assigned' in ini_text
    assert 'locked_ch2_sites = C1, C3' in ini_text

