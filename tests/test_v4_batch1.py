"""Unit tests for V4 Batch 1 upgrades: ORCA Opt/Freq, BUG-02, budgets, Bally/DU4 coupling, solvents, underflow."""
import copy
import csv
import json
import math
import os
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest

import coupling as jc
import coupling_methods as cm
import module_options as mo
import nmrflow as nf
import postprocess as pp
import project_console as pc
import protocol_options as po
import solvent_options as so
import spectrum as sp


def _orca_opt_log(energy=-76.427948):
    return (
        'FINAL SINGLE POINT ENERGY       {:.12f}\n'
        '                    ***********************HURRAY********************\n'
        '                    ***        THE OPTIMIZATION HAS CONVERGED     ***\n'
        'CARTESIAN COORDINATES (ANGSTROEM)\n'
        '---------------------------------\n'
        '  C      0.000000    0.000000    0.000000\n'
        '  H      1.090000    0.000000    0.000000\n'
        '\n'
        '                             ****ORCA TERMINATED NORMALLY****\n'
    ).format(energy)


def _orca_freq_log(geom, vib_freqs, energy=-76.427948):
    coords = '\n'.join('  {} {:.6f} {:.6f} {:.6f}'.format(el, x, y, z) for el, x, y, z in geom)
    modes = [0.0] * 6 + list(vib_freqs)
    freq_lines = '\n'.join('{:6d}:{:10.2f} cm**-1'.format(i, v) for i, v in enumerate(modes))
    return (
        'FINAL SINGLE POINT ENERGY       {:.12f}\n'
        'CARTESIAN COORDINATES (ANGSTROEM)\n'
        '---------------------------------\n'
        '{}\n\n'
        'VIBRATIONAL FREQUENCIES\n'
        '-----------------------\n\n'
        'Scaling factor for frequencies =  1.000000000  (already applied!)\n\n'
        '{}\n\n'
        'NORMAL MODES\n'
        '------------\n'
        '                             ****ORCA TERMINATED NORMALLY****\n'
    ).format(energy, coords, freq_lines)


def test_orca_read_opt_and_freq_and_imaginary_rejection(tmp_path):
    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.09, 0.0, 0.0], ['H', 0.0, 1.09, 0.0]]
    opt_log = tmp_path / 'opt.log'
    opt_log.write_text(_orca_opt_log(-40.5), encoding='utf-8')
    xyz = tmp_path / 'opt.xyz'
    xyz.write_text(nf.xyz_text(geom, 'Coordinates from ORCA-job'), encoding='utf-8')
    res = nf.orca_read(opt_log, 'opt', xyz_path=xyz)
    assert res['energy'] == pytest.approx(-40.5)
    assert len(res['geometry']) == 3

    freq_log = tmp_path / 'freq.log'
    freq_log.write_text(_orca_freq_log(geom, [1500.0, 3000.0, 3100.0]), encoding='utf-8')
    fres = nf.orca_read(freq_log, 'freq')
    assert fres['frequencies'] == [1500.0, 3000.0, 3100.0]

    bad_freq = tmp_path / 'bad_freq.log'
    bad_freq.write_text(_orca_freq_log(geom, [-25.0, 3000.0, 3100.0]), encoding='utf-8')
    with pytest.raises(ValueError, match='imaginary/zero frequencies'):
        nf.orca_read(bad_freq, 'freq')


def test_orca_opt_freq_and_bug02_partial_failure_does_not_abort_batch(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg.update(
        opt_engine='orca_r2scan3c',
        opt_solvation='cpcm',
        solvent='methanol',
        budget_profile='rigid',
        max_conformers=10,
        gfn2_energy_window_kcal=5.0,
        modules=dict(mo.DEFAULT_MODULES, base='conformers', conformer_weight='free_energy'),
    )
    po.apply_choices(cfg)
    nf.validate_config(cfg)

    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.09, 0.0, 0.0], ['H', 0.0, 1.09, 0.0]]
    source = tmp_path / 'cand.xyz'
    source.write_text(nf.xyz_text(geom, '-50.0') + nf.xyz_text(geom, '-49.999'), encoding='utf-8')

    seen_inps = []

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        if argv[0] == cfg['software']['orca']:
            inp_text = (cwd / argv[1]).read_text(encoding='utf-8')
            seen_inps.append((cwd.name, inp_text))
            if cwd.parent.name == 'c0002' and cwd.name.startswith('opt'):
                Path(log).write_text('ORCA SCF DID NOT CONVERGE\n', encoding='utf-8')
                raise ValueError('ORCA opt failed for c0002')
            if cwd.name.startswith('opt'):
                Path(log).write_text(_orca_opt_log(-40.2), encoding='utf-8')
                (cwd / (Path(argv[1]).stem + '.xyz')).write_text(nf.xyz_text(geom, 'E -40.2'), encoding='utf-8')
            elif cwd.name == 'freq':
                Path(log).write_text(_orca_freq_log(geom, [1200.0, 2900.0, 3000.0], -40.2), encoding='utf-8')
            elif cwd.name == 'sp':
                Path(log).write_text('FINAL SINGLE POINT ENERGY -40.5\nORCA TERMINATED NORMALLY\n', encoding='utf-8')
        elif argv[0].endswith('isostat'):
            (cwd / 'cluster.xyz').write_text(nf.xyz_text(geom, '-40.2'), encoding='utf-8')
            Path(log).write_text('isostat ok\n', encoding='utf-8')
        elif argv[0] == cfg['software']['shermo']:
            Path(log).write_text('Sum of electronic energy and thermal correction to G: -40.48\n', encoding='utf-8')

    with patch.object(nf, 'command', side_effect=fake_cmd), patch.dict(os.environ, {'PBS_JOBID': 'unit-test'}):
        nf.run_candidate({'id': 'A', 'input': str(source)}, cfg, tmp_path / 'out/A')

    manifest = json.loads((tmp_path / 'out/A/conformers.json').read_text(encoding='utf-8'))
    assert len(manifest['records']) == 1
    assert manifest['records'][0]['id'] == 'c0001'
    assert any(ex['id'] == 'c0002' for ex in manifest['exclusions'])
    assert any('r2SCAN-3c Opt' in txt and 'CPCM(methanol)' in txt for stage, txt in seen_inps if stage == 'opt1')
    assert any('r2SCAN-3c Freq' in txt and 'CPCM(methanol)' in txt for stage, txt in seen_inps if stage == 'freq')


def test_bug02_post_opt_stereo_inversion_skips_conformer_gracefully(tmp_path):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg.update(
        opt_engine='orca_r2scan3c',
        modules=dict(mo.DEFAULT_MODULES, base='conformers', conformer_weight='free_energy'),
    )
    po.apply_choices(cfg)
    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.0, 0.0, 0.0], ['F', 0.0, 2.0, 0.0], ['Cl', 0.0, 0.0, 3.0], ['Br', -1.0, -1.0, -1.0]]
    mirrored = [[el, -x, y, z] for el, x, y, z in geom]
    source = tmp_path / 'cand.xyz'
    source.write_text(nf.xyz_text(geom, '-50.0') + nf.xyz_text(geom, '-49.999'), encoding='utf-8')
    run = tmp_path / 'out/A'
    (run / 'sampling').mkdir(parents=True)
    # Create stereocenter record forcing c0001 to fail post-opt stereo check while c0002 passes.
    import sampling as sp
    sign = 1 if sp.stereo_volume(geom, [2, 3, 4, 5]) > 0 else -1
    (run / 'sampling/stereocenters.json').write_text(json.dumps([{'center': 1, 'neighbors': [2, 3, 4, 5], 'sign': sign}]))

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        if argv[0] == cfg['software']['orca']:
            if cwd.name.startswith('opt'):
                out_g = mirrored if cwd.parent.name == 'c0001' else geom
                Path(log).write_text(_orca_opt_log(-40.2), encoding='utf-8')
                (cwd / (Path(argv[1]).stem + '.xyz')).write_text(nf.xyz_text(out_g, 'E -40.2'), encoding='utf-8')
            elif cwd.name == 'freq':
                Path(log).write_text(_orca_freq_log(geom, [100.0] * 9, -40.2), encoding='utf-8')
            elif cwd.name == 'sp':
                Path(log).write_text('FINAL SINGLE POINT ENERGY -40.5\nORCA TERMINATED NORMALLY\n', encoding='utf-8')
        elif argv[0].endswith('isostat'):
            (cwd / 'cluster.xyz').write_text(nf.xyz_text(geom, '-40.2'), encoding='utf-8')
            Path(log).write_text('ok\n', encoding='utf-8')
        elif argv[0] == cfg['software']['shermo']:
            Path(log).write_text('Sum of electronic energy and thermal correction to G: -40.48\n', encoding='utf-8')

    with patch.object(nf, 'command', side_effect=fake_cmd), patch.dict(os.environ, {'PBS_JOBID': 'unit-test'}):
        nf.run_candidate({'id': 'A', 'input': str(source)}, cfg, run)

    manifest = json.loads((run / 'conformers.json').read_text(encoding='utf-8'))
    assert [r['id'] for r in manifest['records']] == ['c0002']
    assert any(ex['id'] == 'c0001' and 'stereochemistry' in ex['reason'] for ex in manifest['exclusions'])


def test_budget_window_and_rigid_flexible_profiles():
    geom = [['H', 0.0, 0.0, 0.0], ['H', 0.0, 0.0, 0.74]]
    # 0.01 Eh = 6.275 kcal/mol above minimum -> excluded by 5.0 kcal/mol window.
    blocks = [('-10.000', geom), ('-9.998', geom), ('-9.995', geom), ('-9.990', geom)]
    selected = nf.select_ensemble(blocks, limit=10, energy_window_kcal=5.0)
    assert [idx for idx, _, _ in selected] == [1, 2, 3]
    assert po.BUDGET_PROFILES['rigid'] == {'max_conformers': 10, 'gfn2_energy_window_kcal': 5.0}
    assert po.BUDGET_PROFILES['flexible'] == {'max_conformers': 15, 'gfn2_energy_window_kcal': 5.0}


def test_bug03_du4_terminal_sp2_ch2_detection():
    # Atom 1 (=CH2 carbon) double-bonded to atom 2 (=CH-), with H at 3 and 4.
    graph = {1: {2, 3, 4}, 2: {1, 5}, 3: {1}, 4: {1}, 5: {2}}
    order = {frozenset((1, 2)): '2', frozenset((1, 3)): '1', frozenset((1, 4)): '1', frozenset((2, 5)): '1'}
    geom = [['C', 0, 0, 0], ['C', 1.34, 0, 0], ['H', -0.5, 0.9, 0], ['H', -0.5, -0.9, 0], ['H', 1.9, 0.9, 0]]
    rows = cm.describe_ch2(graph, order, geom)
    assert len(rows) == 1
    assert rows[0]['suggested_class'] == 'sp2'


@pytest.mark.parametrize('with_geminal', [False, True])
def test_bally_du4_coupling_skips_shielding_and_computes_mae(tmp_path, with_geminal):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg.update(
        output='out',
        coupling_mode='bally_du4',
        candidates=[{'id': 'A', 'input': 'A.xyz'}, {'id': 'B', 'input': 'B.xyz'}],
        modules=dict(mo.DEFAULT_MODULES, coupling=True),
    )
    po.apply_choices(cfg)
    geom = [['C', 0, 0, 0], ['C', 1.5, 0, 0], ['H', 0, 1, 0], ['H', 0, -1, 0], ['H', 2, 1, 0]]
    out = tmp_path / 'out'
    for cid, fc_val in (('A', 10.0), ('B', 4.0)):
        cdir = out / cid / 'conformers/c0001'
        mol2 = out/cid/'sampling/molecule.mol2'
        mol2.parent.mkdir(parents=True)
        mol2.write_text('@<TRIPOS>BOND\n1 1 2 1\n2 1 3 1\n3 1 4 1\n4 2 5 1\n', encoding='utf-8')
        for stage in ('coupling', 'coupling_du4'):
            sdir = cdir / stage
            sdir.mkdir(parents=True)
            gjf = sdir / 'job.gjf'
            log = sdir / 'job.log'
            gjf.write_text('input\n', encoding='utf-8')
            log.write_text(
                'Standard orientation:\n'
                '---------------------------------------------------------------------\n'
                'Center     Atomic      Atomic             Coordinates (Angstroms)\n'
                '---------------------------------------------------------------------\n'
                '1 6 0 0.0 0.0 0.0\n2 6 0 1.5 0.0 0.0\n3 1 0 0.0 1.0 0.0\n'
                '4 1 0 0.0 -1.0 0.0\n5 1 0 2.0 1.0 0.0\n'
                '---------------------------------------------------------------------\n'
                'SCF Done:  E(RB3LYP) = -40.0\n'
                'Fermi Contact (FC) contribution to J (Hz):\n'
                '1 2 3 4 5\n'
                '1 0.0\n'
                '2 0.0 0.0\n'
                '3 0.0 0.0 0.0\n'
                '4 0.0 0.0 {:.6f} 0.0\n'
                '5 0.0 0.0 {:.6f} 0.0 0.0\n'
                'Normal termination of Gaussian\n'.format(
                    (-10.0 if cid == 'A' else -8.0) if stage == 'coupling_du4' else -3.0,
                    fc_val if stage == 'coupling' else 99.0),
                encoding='utf-8',
            )
            nf.save(sdir / 'receipt.json', {
                'stage': stage,
                'input_sha256': nf.digest(gjf),
                'output_sha256': nf.digest(log),
            })
        nf.save(out / cid / 'conformers.json', {
            'candidate': cid,
            'config': cfg,
            'records': [{
                'id': 'c0001',
                'geometry': geom,
                'weight': 1.0,
                'nmr_weight': 1.0,
                'coupling': {
                    'coupling': str(cdir / 'coupling/job.log'),
                    'coupling_du4': str(cdir / 'coupling_du4/job.log'),
                },
            }],
            'nmr_ids': ['c0001'],
        })
    exp = 'signal,j_hz,mode,bond_count,du4_class\nJ1,9.155,magnitude,3,\n'
    mapping = 'candidate,signal,atoms_a,atoms_b,class\nA,J1,3,5,\nB,J1,3,5,\n'
    if with_geminal:
        exp += 'J2,12,magnitude,2,\n'
        mapping += 'A,J2,3,4,\nB,J2,4,3,small_ring\n'
    (tmp_path/'experiment_j.csv').write_text(exp, encoding='utf-8')
    (tmp_path/'assignments_j.csv').write_text(mapping, encoding='utf-8')

    jc.export_all(cfg, out, tmp_path)
    exported = out/'module_exports/coupling'
    assert not (exported/'dJ_DP4_tables.xlsx').exists()
    metrics = json.loads((exported/'J_summary_metrics.json').read_text(encoding='utf-8'))
    assert metrics['A']['MAE_hz'] == pytest.approx(0.0, abs=1e-6)
    assert metrics['B']['MAE_hz'] == pytest.approx(abs(4.0 * 0.9155 - 9.155), abs=1e-6)
    book = openpyxl.load_workbook(out / 'module_exports/coupling/coupling_bally_du4.xlsx')
    assert '经验标度_A' not in book.sheetnames
    assert 'Bally参考_A' in book.sheetnames
    assert 'J_Metrics' in book.sheetnames
    assert {row['signal'] for row in pp.table(exported/'J_comparison_bally.csv')} == {'J1'}
    if with_geminal:
        rows = {row['candidate']: row for row in pp.table(exported/'DU4_comparison.csv')}
        for cid, fc, cls in [('A', -10.0, 'sp3_general'), ('B', -8.0, 'small_ring')]:
            row = rows[cid]
            predicted = abs(cm.j_from(fc, cls))
            assert row['signal'] == 'J2' and row['du4_class'] == cls
            assert row['suggested_class'] == 'sp3_general' and row['needs_class_review'] == 'True'
            assert row['class_source'] == ('suggested' if cid == 'A' else 'explicit')
            assert float(row['fc_raw_hz']) == pytest.approx(fc)
            assert float(row['du4_j_hz']) == pytest.approx(predicted)
            assert float(row['error_hz']) == pytest.approx(predicted-12)
            assert metrics[cid]['bally']['n_signals'] == metrics[cid]['du4']['n_signals'] == 1
            assert metrics[cid]['du4']['MAE_hz'] == metrics[cid]['du4']['RMSE_hz'] == pytest.approx(abs(predicted-12))
        assert 'DU4' in book.sheetnames
        worksheet = {r['candidate']: r for r in pp.table(exported/'CH2_scaling_worksheet.csv')}
        assert worksheet['B']['chosen_class'] == 'small_ring'
        assert float(worksheet['B']['chosen_J_hz']) == pytest.approx(cm.j_from(-8, 'small_ring'))
    else:
        assert metrics['A']['du4']['n_signals'] == 0
        assert not (exported/'DU4_comparison.csv').exists()


def test_legacy_dj_only_allowed_with_historical_method_numbering():
    cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
    cfg.pop('coupling_mode')
    nf.validate_config(cfg)
    assert po.coupling_mode(cfg) == 'bally_du4'
    cfg['coupling_mode'] = 'legacy_dj'
    with pytest.raises(ValueError, match='legacy_dj is only supported for historical'):
        nf.validate_config(cfg)
    cfg.pop('method_layout')
    cfg['postprocessing'] = []
    nf.validate_config(cfg)
    assert po.coupling_mode(cfg) == 'legacy_dj'


def test_sts_multisolvents_and_ecd_case():
    assert so.sts_parameter_key('dmso') == 'DMSO'
    assert so.sts_parameter_key('CD3OD') == 'CD3OD'
    assert so.sts_parameter_key('dichloromethane') == 'CDCl3'

    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg['solvent'] = 'CD3OD'
    po.apply_choices(cfg)
    nf.validate_config(cfg)
    sts_branch = next(b for b in cfg['postprocessing'] if b['kind'] == 'sts')
    assert sts_branch['parameter_key'] == 'CD3OD'

    cfg['modules'] = dict(mo.DEFAULT_MODULES, ecd=True, ecd_solvent='methanol')
    mo.validate(cfg)
    rendered = mo.ecd_text('#p PBE1PBE/TZVP TD(nstates=30) scrf(SMD,solvent=methanol)', cfg)
    assert 'solvent=methanol' in rendered


def test_bug04_underflow_asymptotic_prevents_crash():
    # Direct asymptotic underflow check for both Student-t and Normal tails.
    lp_t, t_clamped = pp.log_student_tail(1e160, 2)
    assert t_clamped is True and math.isfinite(lp_t) and lp_t < -700.0
    lp_n, n_clamped = pp.log_normal_two_tailed(50.0)
    assert n_clamped is True and math.isfinite(lp_n) and lp_n < -1200.0

    # End-to-end classic DP4 check where terrible candidate underflows erfc to 0.
    classic_params = next(iter(json.loads((nf.ROOT / 'calibration.json').read_text())['dp4_classic'].values()))
    data = {
        'good': [
            {'nucleus': 'C', 'hybridization': 'sp3', 'experimental_ppm': 20.0, 'shielding': 180.0},
            {'nucleus': 'C', 'hybridization': 'sp3', 'experimental_ppm': 40.0, 'shielding': 160.0},
            {'nucleus': 'C', 'hybridization': 'sp2', 'experimental_ppm': 130.0, 'shielding': 70.0},
            {'nucleus': 'C', 'hybridization': 'sp2', 'experimental_ppm': 131.0, 'shielding': 69.0},
        ],
        'terrible': [
            {'nucleus': 'C', 'hybridization': 'sp3', 'experimental_ppm': 20.0, 'shielding': 180.0},
            {'nucleus': 'C', 'hybridization': 'sp3', 'experimental_ppm': 40.0, 'shielding': 160.0},
            {'nucleus': 'C', 'hybridization': 'sp2', 'experimental_ppm': 130.0, 'shielding': 5070.0},
            {'nucleus': 'C', 'hybridization': 'sp2', 'experimental_ppm': 131.0, 'shielding': -4931.0},
        ],
    }
    res = pp.dp4(data, classic_params)
    assert res['underflow_asymptotic_count'] > 0
    assert res['probabilities_percent']['C']['good'] == pytest.approx(100.0)
    assert res['probabilities_percent']['C']['terrible'] == pytest.approx(0.0)


def test_bug05_sts_spectra_skips_unassigned_quaternary_carbon(tmp_path):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg.update(
        output='out',
        candidates=[{'id': 'A', 'input': 'A.xyz'}],
        assignments='assignments.csv',
    )
    po.apply_choices(cfg)
    out = tmp_path / 'out'
    geom = [['C', 0, 0, 0], ['C', 1.5, 0, 0], ['H', -0.5, 0.9, 0]]
    nmr_dir = out / 'A/conformers/c0001/nmr03'
    nmr_dir.mkdir(parents=True)
    gjf = nmr_dir / 'job.gjf'
    log = nmr_dir / 'job.log'
    gjf.write_text('input\n', encoding='utf-8')
    log.write_text(
        'Standard orientation:\n'
        '---------------------------------------------------------------------\n'
        'Center     Atomic      Atomic             Coordinates (Angstroms)\n'
        '---------------------------------------------------------------------\n'
        '1 6 0 0.0 0.0 0.0\n2 6 0 1.5 0.0 0.0\n3 1 0 -0.5 0.9 0.0\n'
        '---------------------------------------------------------------------\n'
        'SCF Done:  E(RwB97XD) = -78.0\n'
        '1 C Isotropic = 160.0\n'
        '2 C Isotropic = 50.0\n'
        '3 H Isotropic = 30.0\n'
        'Normal termination of Gaussian\n',
        encoding='utf-8',
    )
    nf.save(nmr_dir / 'receipt.json', {'stage': 'nmr', 'input_sha256': nf.digest(gjf), 'output_sha256': nf.digest(log)})
    nf.save(out / 'A/conformers.json', {
        'candidate': 'A',
        'config': cfg,
        'records': [{'id': 'c0001', 'geometry': geom, 'weight': 1.0, 'nmr_weight': 1.0, 'nmr': {'03': str(log)}}],
        'nmr_ids': ['c0001'],
    })
    # Only assign atom 1 (leave atom 2 unassigned as a missing quaternary carbon).
    (tmp_path / 'assignments.csv').write_text(
        'candidate,signal,atoms,hybridization,carbon_type,heavy_atom\n'
        'A,C1,1,sp3,sp3-CH3,None\n',
        encoding='utf-8',
    )
    carbon_types = sp._carbon_types(cfg, tmp_path)
    table_out, label, nuclei = sp._delta_table(cfg, out, '03', carbon_types)
    assert label == 'STS CDCl3'
    assert nuclei == ('13C',)
    assert list(table_out['A'].keys()) == [1]
