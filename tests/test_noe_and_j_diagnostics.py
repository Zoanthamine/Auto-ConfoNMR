"""NOE population physics, sample isolation and signed J diagnostics."""

import configparser
import json
import math
import runpy
import sys
from itertools import combinations
from pathlib import Path

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

import coupling
import diagnostic_report
import experiment_batch
import module_options
import nmrflow
import noe
import project_console
import project_views
import isomer_align
from isomer_align import align_candidates
from postprocess import table
from protocol_options import LAYOUT, infer_task_preset
from test_task_presets_and_append import configure_ini, project_factory


def molecule(smiles):
    return Chem.AddHs(Chem.MolFromSmiles(smiles))


def save_candidate(project, output, mol, cid, records, model='orca_shermo_free_energy'):
    source = project/f'{cid}.sdf'
    source.write_text(Chem.MolToMolBlock(mol)+'$$$$\n', encoding='utf-8')
    nmrflow.save(output/cid/'conformers.json', {'records': records, 'weight_model': model})
    return {'id': cid, 'input': source.name}


def ethanol_records(mol, x_values, weights, oh=5.0):
    rows = []
    for index, (x, weight) in enumerate(zip(x_values, weights)):
        coordinates = [(-1., 0., 0.), (1.5, 0., 0.), (3.0, 0., 0.),
                       (0., 0., 0.), (0., 1., 0.), (0., 0., 1.),
                       (x, 0., 0.), (x, 1.78, 0.), (oh, 0., 0.)]
        geometry = [(atom.GetSymbol(), *xyz) for atom, xyz in zip(mol.GetAtoms(), coordinates)]
        rows.append({'id': f'c{index}', 'geometry': geometry, 'weight': weight})
    return rows


def test_noe_double_endpoint_normalization_and_full_population_r6(tmp_path):
    mol = molecule('CCO')
    rows = ethanol_records(mol, [2., 3.], [.8, .2])
    output = tmp_path/'output'
    candidate = save_candidate(tmp_path, output, mol, 'A', rows, 'gfn2_electronic_energy')
    state = output/'A/conformers.json'
    nmrflow.save(state, dict(json.loads(state.read_text()), nmr_ids=['c0']))
    cfg = {'candidates': [candidate], 'modules': {'base': 'conformers', 'conformer_weight': 'gfn2_energy'}}
    summary = noe.export_all(cfg, output, tmp_path)
    assert summary['weight_model'] == {'A': 'gfn2_electronic_energy'}
    assert summary['normalization'] == '1/(n_A * n_B)'
    assert summary['methyl_model'] == 'static_geometry_r6_approximation'
    assert summary['r_std_angstrom'] == pytest.approx(1.78)
    assert summary['reference']['signal'] == 'H7(C2) ↔ H8(C2)'
    assert summary['reference']['reference_status'] == 'standard_reference'

    first = (4**-3+2*5**-3)/3
    second = (9**-3+2*10**-3)/3
    effective = (.8*first+.2*second)**(-1/6)
    folder = output/'module_exports/noe'
    row = next(r for r in table(folder/'noe_distances_A.csv') if (r['atoms_a'], r['atoms_b']) == ('4;5;6', '7'))
    assert float(row['r_eff_angstrom']) == pytest.approx(effective)
    assert float(row['relative_intensity']) == pytest.approx((1.78/effective)**6)
    assert float(row['r_min_angstrom']) == pytest.approx(first**(-1/6))
    assert float(row['r_max_angstrom']) == pytest.approx(second**(-1/6))
    assert float(row['r_stddev_angstrom']) == pytest.approx(math.sqrt(.8*.2)*(second**(-1/6)-first**(-1/6)))
    diagnostic = table(folder/'noe_diagnostic_pairs.csv')
    assert [float(r['A_r_eff_angstrom']) for r in diagnostic] == sorted(float(r['A_r_eff_angstrom']) for r in diagnostic)
    assert any(r['A_atoms_a'] == '4;5;6' and r['A_atoms_b'] == '7' for r in diagnostic)

    geometry = [('H', x, y, 0.) for x in (0., 2.) for y in (0., 1., 2.)]
    mm = noe.pair_distance([{'geometry': geometry, 'weight': 1.}], [1, 2, 3], [4, 5, 6])
    assert mm['mean_r6'] == pytest.approx((3*4**-3+4*5**-3+2*8**-3)/9)
    geometry[3] = ('H', 0.3, 0., 0.)
    assert noe.pair_distance([{'geometry': geometry, 'weight': 1.}], [1, 2, 3], [4, 5, 6]) is None


@pytest.mark.parametrize('radii,status', [
    ((1.70, 2.15), 'provisional_reference'),
    ((3.50, 3.90), None),
])
def test_reference_relaxes_only_spread_and_keeps_distances_without_a_reference(tmp_path, radii, status):
    mol = molecule('ClCBr')
    output = tmp_path/'output'
    rows = [{'geometry': [('Cl', -1., 0., 0.), ('C', 0., 0., 0.), ('Br', 1., 0., 0.),
                          ('H', 0., -1., 0.), ('H', 0., r-1., 0.)], 'weight': 0.5}
            for r in radii]
    candidate = save_candidate(tmp_path, output, mol, 'A', rows)
    result = noe.export_all({'candidates': [candidate]}, output, tmp_path)
    refs = table(output/'module_exports/noe/noe_reference_candidates.csv')
    if status:
        selected, = refs
        assert selected['reference_status'] == status and selected['is_selected'] == 'True'
        assert result['r_std_angstrom'] == pytest.approx(sum(.5*r**-6 for r in radii)**(-1/6))
    else:
        assert refs == [] and result['r_std_angstrom'] is None
        row, = table(output/'module_exports/noe/noe_distances_A.csv')
        assert row['relative_intensity'] == '' and row['r_eff_angstrom']


@pytest.mark.parametrize('records', [[], [{'geometry': [('H', 0., 0., 0.)]}]])
def test_noe_handles_empty_and_legacy_incomplete_ensembles(tmp_path, records):
    output = tmp_path/'output'
    nmrflow.save(output/'A/conformers.json', {'records': records})
    result = noe.export_all({'candidates': [{'id': 'A'}]}, output, tmp_path)
    assert result['status'] == 'no_hh_pairs'
    assert 'A' in result['unavailable_candidates']


def test_noe_export_without_rdkit(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'rdkit', None)
    monkeypatch.delitem(sys.modules, 'isomer_align')
    export = runpy.run_path(noe.__file__)['export_all']
    summary = export({}, tmp_path/'out', tmp_path)
    assert summary['status'] == 'rdkit_unavailable'
    assert json.loads((tmp_path/'out/module_exports/noe/noe_summary.json').read_text(encoding='utf-8')) == summary


def test_discover_recognizes_module_headers_and_legacy_shift_names(tmp_path):
    settings = configparser.ConfigParser()
    settings.read_dict({'对比': {'assignments': 'assignments.csv'}})
    for name, header in {
        'noe_upper': 'signal,nucleus,ppm', 'j_alpha': 'signal,nucleus,ppm',
        'contacts': 'signal,intensity,is_reference,ref_distance_angstrom',
        'couplings': 'signal,j_hz,mode,bond_count', 'cd': 'wavelength_nm,delta_epsilon',
    }.items():
        (tmp_path/f'experiment_{name}.csv').write_text(header+'\n', encoding='utf-8-sig')
    assert [row['sample'] for row in experiment_batch.discover(
        tmp_path, settings, require_assignments=False)] == ['j_alpha', 'noe_upper']


def make_noesys(project, suffix, mols, records, scale):
    signals = {'ref': ([7], [8]), 'methyl': ([4, 5, 6], [7]), 'near': ([7], [9]), 'far': ([8], [9])}
    experiment = project/f'experiment_noe{suffix}.csv'
    assignments = project/f'assignments_noe{suffix}.csv'
    with experiment.open('w', encoding='utf-8') as stream:
        stream.write(','.join(noe.EXPERIMENT)+'\n')
        for signal, (a, b) in signals.items():
            s = noe.pair_distance(records, a, b)['mean_r6']
            stream.write(f'{signal},{scale*s:.17g},'+('true,1.78' if signal == 'ref' else 'false,')+'\n')
    with assignments.open('w', encoding='utf-8') as stream:
        stream.write(','.join(noe.ASSIGNMENTS)+'\n')
        for cid in mols:
            for signal, (a, b) in signals.items():
                stream.write(f'{cid},{signal},{";".join(map(str,a))},{";".join(map(str,b))}\n')


def test_noe_experimental_fits_and_per_sample_evidence_isolation(tmp_path):
    output = tmp_path/'output'
    mols = {'A': molecule('CCO'), 'B': molecule('CCO')}
    good = ethanol_records(mols['A'], [2.0], [1.0], oh=3.65)
    poor = ethanol_records(mols['B'], [2.0], [1.0], oh=5.0)
    candidates = [save_candidate(tmp_path, output, mols[cid], cid, frames)
                  for cid, frames in [('A', good), ('B', poor)]]
    cfg = {'candidates': candidates, 'modules': {'base': 'conformers'}}
    make_noesys(tmp_path, '_alpha', mols, good, 12.)
    make_noesys(tmp_path, '', mols, good, 100.)
    (tmp_path/'experiment_noe_beta.csv').write_bytes((tmp_path/'experiment_noe_alpha.csv').read_bytes())
    (tmp_path/'experiment_custom.csv').write_bytes((tmp_path/'experiment_noe_alpha.csv').read_bytes())
    settings = configparser.ConfigParser(interpolation=None)
    settings.read_dict({'对比': {'assignments': 'assignments.csv', 'experiment': 'experiment_noe.csv'},
                        '模块后处理': {'noe_experiment_alpha': 'experiment_custom.csv'}})
    for sample in ('alpha', 'beta'):
        (tmp_path/f'experiment_{sample}.csv').write_text('signal,nucleus,ppm\nH1,H,1\n', encoding='utf-8')
    (tmp_path/'assignments.csv').write_text('fixture', encoding='utf-8')
    assert [r['sample'] for r in experiment_batch.discover(tmp_path, settings)] == ['alpha', 'beta']

    for sample, expected in [('alpha', 'paired_experiment'), ('beta', 'unpaired_for_sample')]:
        evidence = experiment_batch.sample_module_evidence(tmp_path, cfg, settings, sample, True)
        assert evidence['noe']['status'] == expected
        source = tmp_path/f'inputs_{sample}'
        source.mkdir()
        snapshots = experiment_batch._snapshot_module_evidence(evidence, source)
        folder = tmp_path/sample
        experiment_batch._export_sample_modules(cfg, output, tmp_path, folder, snapshots)
        result = folder/'module_exports/noe'
        summary = json.loads((result/'noe_summary.json').read_text(encoding='utf-8'))
        if sample == 'beta':
            assert summary['status'] == 'unpaired_for_sample'
            assert not (result/'noe_comparison.csv').exists()
            continue
        assert summary['status'] == 'comparison_complete'
        right, wrong = (summary['comparison'][cid] for cid in ('A', 'B'))
        assert right['slope_c'] == pytest.approx(12.) and right['R2'] == pytest.approx(1.)
        assert right['MAE_angstrom'] == pytest.approx(0., abs=1e-10) and right['distance_error_count'] == 3
        assert wrong['R2'] < 0.99 and wrong['mean_rel_error_percent'] > 15
        rows = table(result/'noe_comparison.csv')
        assert all(row['distance_error_angstrom'] == '' for row in rows if row['is_reference'] == 'True')
        assert all(row['r_exp_from_fit_angstrom'] for row in rows)
        assert all(row['fit_distance_error_angstrom'] == '' for row in rows if row['is_reference'] == 'True')
        assert any(abs(float(row['fit_distance_error_angstrom'])) > .3 for row in rows
                   if row['candidate'] == 'B' and row['is_reference'] == 'False')
        report = diagnostic_report.build(folder).read_text(encoding='utf-8')
        assert '过零拟合 R²' in report and '距离平均相对误差' in report
    settings.set('对比', 'shared_noe_experiment', 'true')
    shared = experiment_batch.sample_module_evidence(tmp_path, cfg, settings, 'beta', True)['noe']
    assert shared['origin'] == 'shared' and shared['status'] == 'paired_experiment'


def embedded_records(mol):
    assert AllChem.EmbedMolecule(mol, randomSeed=12345) == 0
    geometry = [(atom.GetSymbol(), *mol.GetConformer().GetAtomPosition(atom.GetIdx()))
                for atom in mol.GetAtoms()]
    return [{'id': 'c0', 'geometry': geometry, 'weight': 1., 'nmr_weight': 1.}]


def coupling_fixture(project, output, mols, monkeypatch, *, xyz_only=False):
    cfg = {'candidates': [],
           'modules': {'coupling': True}, 'methods': ['01'], 'method_layout': LAYOUT, 'charge': 0,
           'experiment': 'experiment.csv', 'assignments': 'assignments.csv'}
    manifests, parsed = {}, {}
    for (cid, mol), fc in zip(mols.items(), (-2., 4.)):
        frames = embedded_records(mol)
        if xyz_only:
            source = project/f'{cid}.xyz'
            source.write_text(Chem.MolToXYZBlock(mol), encoding='utf-8')
            (output/cid).mkdir(parents=True)
            cfg['candidates'].append({'id': cid, 'input': source.name})
        else:
            cfg['candidates'].append(save_candidate(project, output, mol, cid, frames))
        geometry = frames[0]['geometry']
        hids = [a.GetIdx()+1 for a in mol.GetAtoms() if a.GetAtomicNum() == 1]
        bonds = output/cid/'sampling/molecule.mol2'
        if not xyz_only:
            bonds.parent.mkdir()
            bonds.write_text('@<TRIPOS>BOND\n'+''.join(
                f'{i} {b.GetBeginAtomIdx()+1} {b.GetEndAtomIdx()+1} '
                +(f'{int(b.GetBondTypeAsDouble())}\n' if not b.GetIsAromatic() else 'ar\n')
                for i, b in enumerate(mol.GetBonds(), 1)), encoding='utf-8')
        frames[0]['coupling'] = {}
        for stage in ('coupling', 'coupling_du4'):
            folder = output/cid/stage
            folder.mkdir()
            log = folder/'fixture.log'
            log.write_text('fixture log', encoding='utf-8')
            log.with_suffix('.gjf').write_text('fixture deck', encoding='utf-8')
            frames[0]['coupling'][stage] = str(log)
            nmrflow.save(folder/'receipt.json', {'stage': stage, 'output_sha256': nmrflow.digest(log),
                                                 'input_sha256': nmrflow.digest(log.with_suffix('.gjf'))})
            parsed[log] = {'geometry': geometry, 'fc_hz': {coupling.pair_key(a, b): fc for a, b in combinations(hids, 2)}}
        manifests[cid] = {'records': frames, 'nmr_ids': ['c0'], 'weight_model': 'orca_shermo_free_energy'}
    for cid, manifest in manifests.items():
        nmrflow.save(output/cid/'conformers.json', dict(manifest, config=cfg))
    monkeypatch.setattr(nmrflow, 'gaussian_read', lambda path, stage: parsed[Path(path)])
    return cfg


def test_du4_comparison_from_xyz_without_mol2(tmp_path, monkeypatch):
    output = tmp_path/'output'
    cfg = coupling_fixture(tmp_path, output, {'A': molecule('C=CC')}, monkeypatch, xyz_only=True)
    (tmp_path/'experiment_j.csv').write_text('signal,j_hz,mode,bond_count\nJ1,2,signed,2\n')
    (tmp_path/'assignments_j.csv').write_text('candidate,signal,atoms_a,atoms_b\nA,J1,4,5\n')
    coupling.export_all(cfg, output, tmp_path)
    folder = output/'module_exports/coupling'
    inventory, = table(folder/'CH2_scaling_worksheet.csv')
    assert (inventory['carbon_atom'], inventory['H_a'], inventory['H_b']) == ('1', '4', '5')
    row, = table(folder/'DU4_comparison.csv')
    assert row['du4_class'] == 'sp2'
    assert float(row['fc_raw_hz']) == -2.


def test_collect_archives_disabled_module_view(project_factory):
    project = project_factory('conformers_only')
    _, _, output = project_console.load_config(project)
    for module in ('noe', 'conformers'):
        path = output/'module_exports'/module/'summary.json'
        nmrflow.save(path, {'module': module})
    project_views.collect(project, copy_logs=True)
    current = project/'最终结果'/'附加模块'
    assert (current/'noe/summary.json').is_file()

    configure_ini(project, '模块', noe=False)
    project_console.sync(project)
    project_views.collect(project, copy_logs=True)
    assert not (current/'noe').exists()
    assert (current/'conformers/summary.json').is_file()
    assert (output/'module_exports/noe/summary.json').is_file()
    assert list(current.parent.glob('模块历史快照/*/noe/summary.json'))


@pytest.mark.parametrize('stereo', [Chem.BondStereo.STEREOCIS, Chem.BondStereo.STEREOTRANS])
def test_heatmap_keeps_alkene_hydrogens_with_cis_trans_labels(stereo):
    mol = molecule('CC=CC')
    bond = mol.GetBondBetweenAtoms(1, 2)
    bond.SetStereoAtoms(0, 3)
    bond.SetStereo(stereo)
    depicted = diagnostic_report._depict_mol(mol)
    assert {a.GetIntProp('_orig_idx') for a in depicted.GetAtoms() if a.GetAtomicNum() == 1} == {8, 9}


def test_heatmap_assignment_cell_lists_both_methyl_parents():
    mol = molecule('CC(C)C')
    heavy, parents = diagnostic_report._ch_correspondence(mol)
    label = diagnostic_report._format_atom_cell('5;6;7;9;10;11', 'H', heavy, parents)
    assert 'C1-' in label and 'C3-' in label and label.count('3H兼并') == 2


def test_regioisomer_noe_and_j_diagnostics_use_distinct_candidate_numbering(tmp_path, monkeypatch):
    a = molecule('COc1c(F)c(Cl)ccc1CC(O)C')
    b = molecule('COc1cc(F)c(Cl)cc1CC(O)C')
    b = Chem.RenumberAtoms(b, list(reversed(range(b.GetNumAtoms()))))
    mols = {'A': a, 'B': b}
    output = tmp_path/'output'
    cfg = coupling_fixture(tmp_path, output, mols, monkeypatch)
    summary = noe.export_all(cfg, output, tmp_path)
    coupling.export_all(cfg, output, tmp_path)
    modules = output/'module_exports'
    assert summary['isomer_relation'] == 'regioisomer_mcs_partial'
    j_pair, = table(modules/'coupling/J_diagnostic_pairs.csv')
    assert j_pair['track'] == '³J_HH' and j_pair['bond_distance'] == '3'
    assert [j_pair[f'{cid}_atoms_{side}'] for cid in ('A', 'B') for side in 'ab'] == ['22', '24;25;26', '5', '1;2;3']
    assert float(j_pair['A_J_hz']) == pytest.approx(-2*.9155)
    assert float(j_pair['B_J_hz']) == pytest.approx(4*.9155)
    assert float(j_pair['delta_j_max_hz']) == pytest.approx(6*.9155)
    metadata = json.loads((modules/'coupling/comparison_status.json').read_text(encoding='utf-8'))['j_diagnostic_pairs']
    assert metadata['isomer_relation'] == 'regioisomer_mcs_partial'
    assert metadata['pairs'][0]['signal'] == j_pair['signal']

    noe_pairs = table(modules/'noe/noe_diagnostic_pairs.csv')
    assert any(all(row[f'{cid}_atoms_{side}'] == j_pair[f'{cid}_atoms_{side}']
                   for cid in mols for side in 'ab') for row in noe_pairs)
    unaligned = {cid: {';'.join(map(str, g['atoms'])) for g in groups}
                 for cid, groups in align_candidates(mols)['unaligned_by_candidate'].items()}
    for row in noe_pairs:
        assert all(row[f'{cid}_atoms_{side}'] not in unaligned[cid] for cid in mols for side in 'ab')
    short = table(modules/'noe/noe_per_candidate_short_contacts.csv')
    assert {row['candidate'] for row in short} == {'A', 'B'}
    assert all(float(row['r_eff_angstrom']) <= 3.8 and (row['atoms_a'] in unaligned[row['candidate']]
               or row['atoms_b'] in unaligned[row['candidate']]) for row in short)
    html = diagnostic_report.build(output).read_text(encoding='utf-8')
    assert '不同连接方式异构体的原子对应' in html and 'r_eff (Å) / I_rel' in html
    assert 'J 耦合诊断对' in html and '³J_HH' in html and '5.49' in html


def test_du4_diagnostics_review_class_and_skip_different_bond_counts(tmp_path, monkeypatch):
    mols = {'A': molecule('CCCO'), 'B': molecule('CC=CCO')}
    output = tmp_path/'output'
    cfg = coupling_fixture(tmp_path, output, mols, monkeypatch)
    (tmp_path/'assignments_j.csv').write_text(
        'candidate,signal,atoms_a,atoms_b,du4_class\n'
        'A,geminal,10,11,\nB,geminal,11,12,\n'
        'A,mixed,8,9,\nB,mixed,9,10,\n', encoding='utf-8')
    coupling.export_all(cfg, output, tmp_path)
    rows = table(output/'module_exports/coupling/J_diagnostic_pairs.csv')
    geminal, = [row for row in rows if row['signal'] == 'geminal']
    assert geminal['track'] == '²J_HH' and geminal['alignment_source'] == 'explicit_signal'
    assert geminal['A_suggested_class'] == 'sp3_general' and geminal['B_suggested_class'] == 'sp3_adjacent_sp2'
    assert geminal['needs_class_review'] == 'True'
    assert float(geminal['A_J_hz']) < 0 < float(geminal['B_J_hz'])
    assert all(row['signal'] != 'mixed' for row in rows)


def test_noe_switch_preserves_finished_calculation_identity_and_old_ini(project_factory):
    project = project_factory('conformers_only')
    _, cfg, output = project_console.load_config(project)
    ini = project/'project.ini'
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(ini, encoding='utf-8')
    parser.remove_option('模块', 'noe')
    for key in ('noe_experiment', 'noe_assignments', 'noe_top_pairs'):
        parser.remove_option('模块后处理', key)
    with ini.open('w', encoding='utf-8') as stream:
        parser.write(stream)
    cfg['modules'].pop('noe')
    for key in ('noe_experiment', 'noe_assignments', 'noe_top_pairs'):
        cfg['module_analysis'].pop(key)
    nmrflow.save(project/'job.json', cfg)
    initial = nmrflow.resolve_calculation_paths(cfg, project)
    run = output/cfg['candidates'][0]['id']
    nmrflow.save(run/'conformers.json', {'config': initial, 'records': []})
    nmrflow.complete_candidate(run, {'config': nmrflow.calculation_config(initial)})

    for switch in (None, False, True):
        if switch is not None:
            configure_ini(project, '模块', noe=switch)
        _, current, _ = project_console.sync(project)
        assert current['modules']['noe'] is (True if switch is None else switch)
        assert module_options.analysis(current)['noe_top_pairs'] == 20
        assert infer_task_preset(current) == 'conformers_only'
        resolved = nmrflow.resolve_calculation_paths(current, project)
        assert nmrflow.candidate_complete(run, {'config': resolved})
        assert nmrflow.base_calculation_config(resolved) == nmrflow.base_calculation_config(initial)
    assert (project/'experiment_noe.template.csv').read_text().splitlines() == [','.join(noe.EXPERIMENT)]
    assert (project/'assignments_noe.template.csv').read_text().splitlines() == [','.join(noe.ASSIGNMENTS)]


def test_option_a_j_and_noe_demote_low_confidence_ch2_and_report_spatial_truth(tmp_path, monkeypatch):
    """Option A keeps Ha/Hb peak comparisons, demotes low-|Δδ| / discordant CH2 flips, and reports spatial Δ."""
    mol2 = molecule('CC[C@H](Cl)CC(F)C')
    assert AllChem.EmbedMolecule(mol2, randomSeed=2026) == 0
    mols2 = {'A': Chem.Mol(mol2), 'B': Chem.Mol(mol2)}
    output2 = tmp_path / 'out2'
    cfg2 = coupling_fixture(tmp_path, output2, mols2, monkeypatch)
    g2 = isomer_align.hydrogen_groups(mol2)
    ch2_list = sorted({g['carbon'] for g in g2 if g['carbon'] is not None
                       and sum(1 for x in g2 if x['carbon'] == g['carbon'] and x['kind'] == 'H') == 2})
    # Center methine CH(Cl) is 3 bonds away from protons on both C2 (CH2) and C4 (CH2).
    ch_single = next(g for g in g2 if g['kind'] == 'H' and g['carbon'] is not None
                     and sum(1 for x in g2 if x['carbon'] == g['carbon'] and x['kind'] == 'H') == 1
                     and isomer_align.bond_distance(mol2, g['atoms'], [next(x['atoms'][0] for x in g2 if x['carbon'] == ch2_list[0])]) == 3
                     and isomer_align.bond_distance(mol2, g['atoms'], [next(x['atoms'][0] for x in g2 if x['carbon'] == ch2_list[1])]) == 3)
    c_hi, c_lo = ch2_list[0], ch2_list[1]
    hi_1, hi_2 = [g['atoms'][0] for g in g2 if g['carbon'] == c_hi and g['kind'] == 'H']
    lo_1, lo_2 = [g['atoms'][0] for g in g2 if g['carbon'] == c_lo and g['kind'] == 'H']
    anchor_h = ch_single['atoms'][0]

    # Set identical spatial FC couplings in A and B so spatial ΔJ == 0 Hz!
    parsed_override = {}
    hids2 = [a.GetIdx() + 1 for a in mol2.GetAtoms() if a.GetAtomicNum() == 1]
    for cid in ('A', 'B'):
        fc_map = {coupling.pair_key(a, b): 4.0 for a, b in combinations(hids2, 2)}
        fc_map[coupling.pair_key(anchor_h, hi_1)] = 12.0
        fc_map[coupling.pair_key(anchor_h, hi_2)] = 2.0
        fc_map[coupling.pair_key(anchor_h, lo_1)] = 13.0
        fc_map[coupling.pair_key(anchor_h, lo_2)] = 1.0
        geom2 = json.loads((output2 / cid / 'conformers.json').read_text(encoding='utf-8'))['records'][0]['geometry']
        for stage in ('coupling', 'coupling_du4'):
            parsed_override[output2 / cid / stage / 'fixture.log'] = {'geometry': geom2, 'fc_hz': fc_map}
    monkeypatch.setattr(nmrflow, 'gaussian_read', lambda path, stage: parsed_override[Path(path)])

    assignments_meta = [
        {'candidate': 'A', 'signal': 'C_hi', 'nucleus': 'C', 'atoms': str(c_hi)},
        {'candidate': 'B', 'signal': 'C_hi', 'nucleus': 'C', 'atoms': str(c_hi)},
        {'candidate': 'A', 'signal': 'C_lo', 'nucleus': 'C', 'atoms': str(c_lo)},
        {'candidate': 'B', 'signal': 'C_lo', 'nucleus': 'C', 'atoms': str(c_lo)},
    ]
    # c_hi: Δσ = 0.80 ppm (high); c_lo: Δσ = 0.05 ppm (low); both flip between A and B.
    shield_m02 = {
        ('A', hi_1): 29.0, ('A', hi_2): 29.8,
        ('B', hi_1): 29.8, ('B', hi_2): 29.0,
        ('A', lo_1): 29.00, ('A', lo_2): 29.05,
        ('B', lo_1): 29.05, ('B', lo_2): 29.00,
    }
    shift_data = (assignments_meta, shield_m02, {'method': '02', 'shieldings_by_method': {'02': shield_m02}})

    noe.export_all(cfg2, output2, tmp_path, shift_data=shift_data)
    coupling.export_all(cfg2, output2, tmp_path, shift_data=shift_data)

    j_rows = table(output2 / 'module_exports/coupling/J_diagnostic_pairs.csv')
    j_3 = [r for r in j_rows if r['track'] == '³J_HH']
    hi_rows = [r for r in j_3 if f'C{c_hi}-H' in r['signal'] and f'H{ch_single["carbon"]}' in r['signal']]
    lo_rows = [r for r in j_3 if f'C{c_lo}-H' in r['signal'] and f'H{ch_single["carbon"]}' in r['signal']]
    assert hi_rows and lo_rows
    assert all(r['ch2_order_confidence'] == 'high' for r in hi_rows)
    assert all(r['ch2_order_confidence'] == 'low' for r in lo_rows)
    assert all(r['ch2_spatial_flipped'] == 'True' for r in hi_rows + lo_rows)
    assert all(float(r['spatial_delta_j_max_hz']) == pytest.approx(0.0, abs=1e-6) for r in hi_rows + lo_rows)
    # Even though c_lo has bigger peak ΔJ (~11 Hz > ~9 Hz), it must rank AFTER all high-confidence 3J pairs!
    first_low_idx = next(i for i, r in enumerate(j_3) if r['ch2_order_confidence'] == 'low')
    last_non_low_idx = max(i for i, r in enumerate(j_3) if r['ch2_order_confidence'] != 'low')
    assert last_non_low_idx < first_low_idx

    noe_rows = table(output2 / 'module_exports/noe/noe_diagnostic_pairs.csv')
    noe_low_indices = [i for i, r in enumerate(noe_rows) if r.get('ch2_order_confidence') == 'low']
    noe_non_low_indices = [i for i, r in enumerate(noe_rows) if r.get('ch2_order_confidence') != 'low']
    if noe_low_indices and noe_non_low_indices:
        assert max(noe_non_low_indices) < min(noe_low_indices)

    # Also verify cross-method disagreement demotes c_hi to 'low' even when |Δσ|=0.80 ppm!
    shield_m01 = {**shield_m02, ('A', hi_1): 29.8, ('A', hi_2): 29.0}
    aligned_discord = isomer_align.with_shift_labels(
        mols2, isomer_align.align_candidates(mols2),
        (assignments_meta, shield_m02, {'method': '02', 'shieldings_by_method': {'01': shield_m01, '02': shield_m02}}),
    )
    assert aligned_discord['ch2_site_meta'][f'C{c_hi}']['cross_method_disagreement'] is True
    assert aligned_discord['ch2_site_meta'][f'C{c_hi}']['confidence'] == 'low'

    # Check HTML rendering includes Option A columns and low-conf-row CSS class.
    (output2 / 'ch2_shift_audit.csv').write_text(
        'method,candidate,carbon_atom,exp_low_signal,exp_high_signal,exp_low_ppm,exp_high_ppm,'
        'assigned_low_atom,assigned_high_atom,ranked_low_atom,ranked_high_atom,ranked_low_ppm,ranked_high_ppm,'
        'assigned_mae_ppm,ranked_mae_ppm,center_error_ppm,gap_error_ppm,rank_tie\n'
        f'02,A,{c_hi},H2b,H2a,1.2,1.8,{hi_2},{hi_1},{hi_2},{hi_1},1.25,1.85,0.05,0.05,0.05,0.00,False\n',
        encoding='utf-8-sig',
    )
    html = diagnostic_report.build(output2).read_text(encoding='utf-8')
    assert 'CH₂ 交换不变审计' in html
    assert 'CH₂ 位移差置信度' in html and '空间物理对照' in html
    assert 'class="low-conf-row"' in html
