"""Gate 1 provenance, sparse statistics and sample isolation regressions."""

import configparser
from itertools import combinations
import json
from pathlib import Path
import shutil

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

import diagnostic_report
import ecd
import experiment_batch
import nmr_assignment
import nmrflow
import postprocess
import progress_status
import project_console
import sampling
import spectrum
from test_v4_batch2 import _setup_two_candidate_project, _write_nmr_log


def load_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def embedded(smiles):
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(mol, randomSeed=97) == 0
    geom = [[atom.GetSymbol(), *mol.GetConformer().GetAtomPosition(atom.GetIdx())]
            for atom in mol.GetAtoms()]
    return mol, geom


@pytest.mark.parametrize('limit', [0, 51, True, 2.0])
def test_openconf_limit_rejected_before_sampling(tmp_path, limit):
    cfg = load_json(nmrflow.ROOT/'job.example.json')
    cfg['openconf']['max_out'] = limit
    with pytest.raises(ValueError, match=r'openconf.max_out.*\[1, 50\]'):
        nmrflow.validate_config(cfg)
    with pytest.raises(ValueError, match=r'openconf.max_out.*\[1, 50\]'):
        sampling.sample(tmp_path/'unused.pdb', cfg, tmp_path/'unused')
    assert not (tmp_path/'unused').exists()


@pytest.mark.parametrize('engine,crest_source', [('crest_gff_gfn2', 'CREST-GFF'), ('crest_gfn2_quick', 'CREST-GFN2')])
def test_gfn2_lineage_tracks_separate_refined_pools_and_clusters(tmp_path, monkeypatch, engine, crest_source):
    cfg = load_json(nmrflow.ROOT/'job.example.json')
    cfg.update(sampling_engine=engine, sampling_fallback_min_ratio=None, allow_local_compute=True)
    nmrflow.validate_config(cfg)
    mol, geom = embedded('CCO')
    pdb, sdf = tmp_path/'candidate.pdb', tmp_path/'candidate.sdf'
    Chem.MolToPDBFile(mol, str(pdb))
    Chem.MolToMolFile(mol, str(sdf))
    stages = []

    def command(argv, cwd, log, **kwargs):
        if argv[0] == cfg['software']['obabel']:
            target = cwd/argv[argv.index('-O')+1]
            if target.suffix == '.mol2':
                assert argv[1] == sdf
            target.write_text(nmrflow.xyz_text(geom) if target.suffix == '.xyz' else 'mock', encoding='utf-8')
        else:
            assert cwd.name == 'gfn2'
            merged = nmrflow.xyz_read(cwd/'stereo_checked.xyz')
            sequences = [0, 1, 3]
            (cwd/'cluster.xyz').write_text(''.join(nmrflow.xyz_text(merged[i][1], merged[i][0])
                                                    for i in sequences), encoding='utf-8')

    def refine(stage, pool, geometry, settings):
        stages.append((stage.name, len(nmrflow.xyz_read(pool)), settings))
        energies = {'gfn2_crest': ('-40.0', '-39.998'), 'gfn2_openconf': ('-40.0001', '-39.996')}
        return [(energy, geom) for energy in energies[stage.name]]

    monkeypatch.setattr(sampling, 'command', command)
    monkeypatch.setattr(sampling, '_run_crest_imtd', lambda *a, **k: [('-50.0', geom), ('-49.9', geom)])
    monkeypatch.setattr(sampling, '_run_crest_mdopt', refine)
    monkeypatch.setattr(sampling, 'openconf_candidates', lambda *a: (
        [('source=OpenConf', geom)]*2, {'enabled': True, 'status': 'ok', 'accepted': 2}))
    work = tmp_path/'sampling'
    assert sampling.sample(pdb, cfg, work).is_file()
    assert stages == [('gfn2_crest', 2, cfg), ('gfn2_openconf', 2, cfg)]
    assert progress_status.stage_label(work/'gfn2_crest', work) == 'CREST 池 GFN2 精修'
    record = load_json(work/'sampling.json')
    assert record['reference_graph']['authoritative'] and record['rdkit_reference'] == sdf.name
    sources = record['source_summary']['gfn2_true_sources']
    assert sources['counts'] == {'both_reached': 1, 'crest_only': 1, 'openconf_only': 1, 'unmatched': 0}
    assert [x['sources'] for x in sources['clusters']] == [
        {crest_source: 1, 'OpenConf': 1}, {crest_source: 1}, {'OpenConf': 1}]
    assert [x['source'] for x in sources['inputs']] == [crest_source, crest_source, 'OpenConf', 'OpenConf']
    assert len({x['xyz_sha256'] for x in sources['inputs']}) == 4
    sdf.write_text('changed', encoding='utf-8')
    with pytest.raises(ValueError, match='SDF reference changed'):
        sampling.sample(pdb, cfg, work)


def test_sdf_reference_checks_charge_order_stereo_and_direct_xyz(tmp_path):
    mol, geom = embedded('CC(=O)[O-]')
    source, sdf, mol2 = (tmp_path/'acetate').with_suffix('.xyz'), tmp_path/'acetate.sdf', tmp_path/'ignored.mol2'
    source.write_text(nmrflow.xyz_text(geom, '-40.0'), encoding='utf-8')
    Chem.MolToMolFile(mol, str(sdf))
    mol2.write_text('invalid fallback', encoding='utf-8')
    ref = sampling._load_rdkit_ref_mol(source, mol2, geom, -1)
    assert ref['formal_charge'] == -1 and ref['mol'].GetBondWithIdx(1).GetBondTypeAsDouble() == 2
    with pytest.raises(ValueError, match='formal charge'):
        sampling._load_rdkit_ref_mol(source, mol2, geom, 0)
    swapped = [geom[2], *geom[1:2], geom[0], *geom[3:]]
    with pytest.raises(ValueError, match='atom count and element order'):
        sampling._load_rdkit_ref_mol(source, mol2, swapped, -1)
    cfg = load_json(nmrflow.ROOT/'job.example.json')
    cfg.update(charge=-1, input_energy_model='gfn2',
               modules={'base': 'conformers', 'conformer_weight': 'gfn2_energy'})
    run = tmp_path/'run'
    nmrflow.run_candidate({'id': 'acetate', 'input': str(source)}, cfg, run)
    reference = load_json(run/'sampling/sampling.json')
    assert reference['protocol'] == 'external_xyz' and reference['reference_graph']['formal_charge'] == -1

    chiral, geometry = embedded('C[C@H](O)F')
    path = tmp_path/'chiral.sdf'
    Chem.MolToMolFile(chiral, str(path))
    mirror = [[el, -x, y, z] for el, x, y, z in geometry]
    with pytest.raises(ValueError, match='stereochemistry_changed'):
        sampling._load_rdkit_ref_mol(path, None, mirror)


def test_auto_assignment_does_not_group_heteroatoms():
    _, geom = embedded('COC(=O)OC')
    groups = nmr_assignment.detect_symmetry_groups(geom)
    assert {group['element'] for group in groups} == {'C', 'H'}
    assert any(group['reason'] == 'methyl_3H' for group in groups)
    averaged = {i: (atom[0], 80.0+i) for i, atom in enumerate(geom, 1)}
    rows = [{'signal': 'C1', 'nucleus': 'C', 'ppm': '155'},
            {'signal': 'C2', 'nucleus': 'C', 'ppm': '54'},
            {'signal': 'H1', 'nucleus': 'H', 'ppm': '3.7'}]
    result = nmr_assignment.build_auto_assignments(
        {'candidates': [{'id': 'A'}]}, rows, {'A': averaged}, {'A': geom}, {}, {'TMS': {'C': 190., 'H': 32.}})
    assert {row['signal'] for row in result['rows']} == {'C1', 'C2', 'H1'}


@pytest.mark.parametrize('smiles,combined', [('CC=C', False), ('C=C', True), ('C=C(C)C', True)])
def test_terminal_alkene_hydrogens_require_symmetric_partner(smiles, combined):
    mol, geom = embedded(smiles)
    atom = next(a for a in mol.GetAtoms() if a.GetSymbol() == 'C'
                and any(b.GetBondType() == Chem.BondType.DOUBLE for b in a.GetBonds())
                and sum(n.GetAtomicNum() == 1 for n in a.GetNeighbors()) == 2)
    hydrogens = {n.GetIdx()+1 for n in atom.GetNeighbors() if n.GetAtomicNum() == 1}
    groups = nmr_assignment.detect_symmetry_groups(geom)
    assert any(hydrogens <= set(g['atoms']) for g in groups) is combined
    if 'CC' in smiles:
        assert any(g['reason'] == 'methyl_3H' for g in groups)


@pytest.mark.parametrize('degenerate,scored', [('H', 'C'), ('C', 'H'), ('both', None)])
def test_postprocess_only_scores_nuclei_fittable_for_every_candidate(tmp_path, degenerate, scored):
    project, out, cfg = _setup_two_candidate_project(tmp_path)
    target = out/'cand_B/conformers/c001/nmr01/nmr_01.log'
    geom = load_json(out/'cand_B/conformers.json')['records'][0]['geometry']
    _write_nmr_log(target, geom, {i: (100.0 if el == degenerate or degenerate == 'both' else 100.0-i*i)
                                 for i, (el, *_) in enumerate(geom, 1)})
    assignments = project/'assignments.csv'
    rows = postprocess.table(assignments)
    next(row for row in rows if (row['candidate'], row['signal']) == ('cand_B','H5'))['hybridization'] = 'sp2'
    postprocess.write_csv(assignments, list(rows[0]), rows)
    destination = out/'sparse'
    postprocess.export(cfg, out, project, destination)
    result = load_json(destination/'comparison_results.json')
    branch = result['statistics']['dp4plus_01']
    for nucleus in {'C', 'H'} - {scored}:
        assert branch['nuclei'][nucleus]['candidates']['cand_B']['status'] == 'degenerate_zero_variance'
        assert branch['nuclei'][nucleus]['candidates']['cand_A']['status'] == 'scoreable'
        assert result['descriptive_fits']['01']['cand_B'][nucleus]['status'] == 'degenerate_zero_variance'
    if scored is None:
        assert branch['status'] == 'insufficient_signals'
        assert not (destination/'dp4plus_method01_exploratory.xlsx').exists()
    else:
        assert branch['status'] == 'exploratory_custom_protocol'
        assert set(branch['result']['probabilities_percent']) == {
            f'{scored}_scaled', f'{scored}_unscaled', f'{scored}_combined', 'all_combined'}
        assert 'slope' in result['descriptive_fits']['01']['cand_B'][scored]
    assert result['statistics']['sts_03']['status'] == 'exploratory_custom_protocol'
    assert '零方差' in diagnostic_report.build(destination).read_text(encoding='utf-8')


def test_classic_dp4_and_sts_report_degenerate_fits_without_hiding_bad_inputs():
    data = {'A': [dict(nucleus=element, shielding=(20.0 if element == 'C' else 31.0-i),
                       experimental_ppm=float(i), carbon_type='carbon', heavy_atom='None')
                  for element in ('C', 'H') for i in range(1, 4)]}
    classic = postprocess.dp4(data, {'mean': {'H': 0.0}, 'sigma': {'H': 1.0}})
    assert classic['nuclei']['C']['status'] == 'degenerate_zero_variance'
    assert set(classic['probabilities_percent']) == {'H', 'combined'}
    assert postprocess.sts(data, {'scale': {'carbon': (1, 0)}})['A']['status'] == 'degenerate_zero_variance'
    with pytest.raises(ValueError, match='Unknown STS carbon type'):
        postprocess.sts(data, {'scale': {}})
    with pytest.raises(ValueError, match='Invalid regression input'):
        postprocess.linear_fit([1.0, float('nan'), 3.0], [1.0, 2.0, 3.0])
    with pytest.raises(postprocess.FitUnavailable) as flat:
        postprocess.linear_fit([1.0, 2.0, 3.0], [1.0, 2.0, 1.0])
    assert flat.value.status == 'degenerate_zero_slope'


def test_module_evidence_default_sharing_and_named_settings(tmp_path):
    cfg = load_json(nmrflow.ROOT/'job.example.json')
    for name in ('experiment_j.csv', 'assignments_j.csv', 'experiment_ecd.csv', 'experiment_custom.csv'):
        (tmp_path/name).write_text('x\n1\n', encoding='utf-8')
    settings = configparser.ConfigParser(interpolation=None)
    settings.read_string(project_console.settings_text(cfg))
    settings.set('对比', 'shared_j_experiment', 'true')
    settings.set('模块后处理', 'ecd_experiment_alpha', 'experiment_custom.csv')
    (tmp_path/'experiment_j_alpha.csv').write_text('x\n', encoding='utf-8')
    (tmp_path/'assignments_j_alpha.csv').write_text('x\n1\n', encoding='utf-8')
    assert experiment_batch.discover(tmp_path, settings, allow_empty=True) == []
    evidence = experiment_batch.sample_module_evidence(tmp_path, cfg, settings, 'alpha', True)
    assert evidence['j']['origin'] == 'shared' and evidence['j']['status'] == 'paired_experiment'
    assert evidence['ecd']['files']['ecd_experiment']['path'].endswith('experiment_custom.csv')
    other = experiment_batch.sample_module_evidence(tmp_path, cfg, settings, 'beta', True)
    assert other['ecd']['status'] == 'unpaired_for_sample'
    single = experiment_batch.sample_module_evidence(tmp_path, cfg, settings, 'single', False)
    assert single['j']['origin'] == single['ecd']['origin'] == 'single_default'
    assert single['ecd']['status'] == 'paired_experiment'


def test_multi_sample_exports_use_only_their_own_j_and_ecd(tmp_path, monkeypatch):
    project, out, cfg = _setup_two_candidate_project(tmp_path, cfg_overrides={
        'coupling_mode': 'bally_du4',
        'methods': ['01', '03'],
        'modules': {'base': 'nmr', 'coupling': True, 'ecd': True, 'ecd_methods': ['02'], 'ecd_states': 1,
                    'ann_pra': False, 'spectra': True},
    })
    modules = {}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        manifest_path = out/cid/'conformers.json'
        state = load_json(manifest_path)
        row, = state['records']
        row['weight'] = 1.0
        row.update(coupling={}, ecd={})
        hydrogens = [i for i, (el, *_) in enumerate(row['geometry'], 1) if el == 'H']
        for stage, slot, key in [('coupling', 'coupling', 'coupling'), ('coupling_du4', 'coupling', 'coupling_du4'),
                                 ('ecd', 'ecd', '02')]:
            folder = out/cid/'conformers/c001'/stage
            folder.mkdir()
            log = folder/'test.log'
            log.write_text('mock result', encoding='utf-8')
            log.with_suffix('.gjf').write_text('mock input', encoding='utf-8')
            nmrflow.save(folder/'receipt.json', dict(stage=stage, output_sha256=nmrflow.digest(log),
                                                    input_sha256=nmrflow.digest(log.with_suffix('.gjf'))))
            row[slot][key] = str(log)
            modules[log] = {'geometry': row['geometry'],
                            'fc_hz': {f'{a},{b}': 10.0 for a, b in combinations(hydrogens, 2)},
                            'transitions': [{'energy_ev': 4.0, 'r_velocity': 15.0, 'r_length': 14.0}]}
        (out/cid/'sampling/molecule.mol2').write_text(
            '@<TRIPOS>BOND\n1 1 2 1\n2 1 5 1\n3 1 6 1\n4 2 7 1\n', encoding='utf-8')
        nmrflow.save(manifest_path, state)
    real_gaussian = nmrflow.gaussian_read

    def gaussian(path, stage):
        return real_gaussian(path, stage) if stage == 'nmr' else modules[Path(path)]

    monkeypatch.setattr(nmrflow, 'gaussian_read', gaussian)
    monkeypatch.setattr(spectrum, 'gaussian_read', gaussian)
    plot_inputs = {}
    monkeypatch.setattr(ecd, 'plot', lambda path, wave, theory, exp, **kw: plot_inputs.update({path: exp}))

    for sample in ('alpha', 'beta', 'unpaired'):
        shutil.copyfile(project/'experiment.csv', project/f'experiment_{sample}.csv')
    for suffix, j_hz, ecd_value in [('_alpha', 4.0, 1.0), ('_beta', 7.0, -1.0), ('', 99.0, 99.0)]:
        (project/f'experiment_j{suffix}.csv').write_text(
            f'signal,j_hz,mode,bond_count\nJ1,{j_hz},signed,3\n', encoding='utf-8')
        (project/f'assignments_j{suffix}.csv').write_text(
            'candidate,signal,atoms_a,atoms_b,du4_class\ncand_A,J1,5,7,\ncand_B,J1,5,7,\n', encoding='utf-8')
        (project/f'experiment_ecd{suffix}.csv').write_text(
            f'wavelength_nm,delta_epsilon\n250,{ecd_value}\n300,0\n', encoding='utf-8')
    old = out/'module_exports/coupling/J_comparison_bally.csv'
    old.parent.mkdir(parents=True)
    old.write_text('candidate,error_hz\ncand_A,99\n', encoding='utf-8')
    settings = configparser.ConfigParser(interpolation=None)
    settings.read_dict({'对比': {'experiment': '', 'assignments': 'assignments.csv'}})
    result = experiment_batch.run_batch(project, cfg, settings)
    assert [entry['sample'] for entry in result['samples']] == ['alpha', 'beta', 'unpaired']
    for entry in result['samples']:
        name = entry['sample']
        folder = project/entry['result']
        root = folder/'module_exports'
        j_status = load_json(root/'coupling/comparison_status.json')
        ecd_status = load_json(root/'ecd/metadata.json')
        spectra = load_json(root/'spectra/spectrum_protocol.json')
        assert (root/'coupling/coupling_bally_du4.xlsx').is_file()
        assert not (root/'coupling/dJ_DP4_tables.xlsx').exists()
        assert 'u+1s' in spectra['j_model'] and 'DU4' in spectra['j_model']
        assert (root/'ecd/cand_A/method02/curves.csv').is_file()
        assert (root/'spectra/cand_A_01_1H_simulated.svg').is_file()
        report = (folder/'诊断报告.html').read_text(encoding='utf-8')
        dp5_status = load_json(folder/'dp5_batch_status.json')
        assert entry['dp5'] == dp5_status and set(dp5_status) == {'cand_A', 'cand_B'}
        assert all(item['status'] == 'disabled' for item in dp5_status.values())
        assert report.count('id="dp5"') == 1 and '本项目未启用 DP5' in report
        assert not list(folder.glob('dp5_single_*.json'))
        if name == 'unpaired':
            assert j_status['status'] == ecd_status['status'] == spectra['status'] == 'unpaired_for_sample'
            assert postprocess.table(root/'coupling/DU4_comparison.csv') == [{'status': 'unpaired_for_sample'}]
            assert not (root/'coupling/J_comparison_bally.csv').exists()
            assert not (root/'ecd/experiment_original.csv').exists()
            assert spectra['experimental'] == []
            assert '多样品未配对实验' in report and '平均 |ΔJ|' not in report
        else:
            assert j_status['experiment_status'] == ecd_status['experiment_status'] == 'paired_experiment'
            assert spectra['j_experiment_status'] == 'paired_experiment' and spectra['experimental']
            observed = '4.0' if name == 'alpha' else '7.0'
            assert {row['experimental_hz'] for row in postprocess.table(root/'coupling/J_comparison_bally.csv')} == {observed}
            assert (root/'ecd/experiment_original.csv').read_bytes() == (project/f'experiment_ecd_{name}.csv').read_bytes()
            assert '已配对实验' in report
    points = {next(part for part in path.parts if part in {'alpha', 'beta', 'unpaired'}): exp
              for path, exp in plot_inputs.items()}
    assert points == {'alpha': [(250., 1.), (300., 0.)], 'beta': [(250., -1.), (300., 0.)], 'unpaired': None}
    resolved = nmrflow.resolve_calculation_paths(cfg, project)
    assert '5,6' not in spectrum.weighted_coupling(resolved, out)['cand_A']
    assert old.read_text(encoding='utf-8') == 'candidate,error_hz\ncand_A,99\n'


def test_diagnostic_charge_graph_and_distance_components(tmp_path):
    _, geom = embedded('CC(=O)[O-]')
    mol = diagnostic_report._mol_from_geometry(geom, charge=-1)
    assert Chem.GetFormalCharge(mol) == -1
    assert any(b.GetBondTypeAsDouble() == 2 for b in mol.GetBonds())
    folder = tmp_path/'geometries'
    folder.mkdir()
    (folder/'anion.xyz').write_text(nmrflow.xyz_text(geom), encoding='utf-8')
    nmrflow.save(tmp_path/'conformers.json', {'config': {'charge': -1}})
    assert diagnostic_report.collect(tmp_path)['charges'] == {'anion': -1}
    nmrflow.save(tmp_path/'comparison_results.json', {'charge': -1, 'hala_warnings': ['check onset']})
    assert '卤素相邻碳偏差（HALA 效应）' in diagnostic_report.build(tmp_path).read_text(encoding='utf-8')
    chain = {i: [j for j in (i-1, i+1) if 0 <= j <= 8] for i in range(9)}
    assert diagnostic_report._clusters([8, 4, 0, 2, 1, 4], chain) == [[0, 1, 2, 4], [8]]
