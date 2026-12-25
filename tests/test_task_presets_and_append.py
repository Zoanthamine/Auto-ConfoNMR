"""Batch D regressions through local projects, synthetic software logs and real receipts."""
import configparser
import csv
import json
from pathlib import Path
import sys

import pytest

import ann_pra
import diagnostic_report
import module_options as mo
import nmrflow as nf
import postprocess
import project_console as pc
import protocol_options as po
import sampling
import spectrum
from test_nmrflow import gaussian
from test_v4_rc3 import _orca_freq_log, _orca_opt_log


GEOM = [['C', 1.5*i, 0., 0.] for i in range(4)] + [['H', 0., 1., 0.], ['H', 3., 1., 0.]]
PRESETS = {
    'ann_check': (['04'], True, False, False),
    'dp5_check': (['02'], False, False, False),
    'economy_nmr': (['01', '03'], False, False, False),
    'standard_nmr': (['02', '03', '04'], True, False, False),
    'full_nmr': (['01', '02', '03', '04'], True, True, False),
    'full_evidence': (['01', '02', '03', '04'], True, True, True),
    'conformers_only': ([], False, False, False),
}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def configure_ini(project, section, **values):
    path = project/'project.ini'
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding='utf-8')
    for key, value in values.items():
        parser.set(section, key, str(value))
    with path.open('w', encoding='utf-8') as stream:
        parser.write(stream)


@pytest.fixture
def project_factory(tmp_path, monkeypatch):
    bundle = tmp_path/'bundle'
    (bundle/'upstream').mkdir(parents=True)
    (bundle/'isostat').write_text('fixture only', encoding='utf-8')
    for name in pc.EXTERNAL_WORKBOOKS:
        (bundle/'upstream'/name).write_bytes(b'unused for a single candidate')
    site = read_json(nf.ROOT/'config/cluster.example.json')
    site.update(python=sys.executable, resource_bundle=str(bundle))
    site['software'] = {name: name+'_fixture' for name in site['software']}
    monkeypatch.setattr(pc, 'load_site', lambda path=None: site)

    def prepare(preset, *, pdb=False, **options):
        source = tmp_path/('A.pdb' if pdb else 'A.xyz')
        if pdb:
            source.write_text(''.join(
                f'HETATM{i:5d} {el:>4s} MOL A   1    {x:8.3f}{y:8.3f}{z:8.3f}{1.:6.2f}{0.:6.2f}          {el:>2s}\n'
                for i, (el, x, y, z) in enumerate(GEOM, 1)), encoding='utf-8')
        else:
            source.write_text(nf.xyz_text(GEOM, '-100'), encoding='utf-8')
        path = tmp_path/preset
        pc.prepare(path, [source], task_preset=preset, **options)
        (path/'experiment.csv').write_text('signal,nucleus,ppm\nC1,C,27\nC2,C,55\nC3,C,89\nC4,C,126\n', encoding='utf-8')
        (path/'assignments.csv').write_text('candidate,signal,atoms,hybridization,carbon_type,heavy_atom\n'
                                         'A,C1,1,sp3,sp3-CH3,None\nA,C2,2,sp3,sp3-CH2/CH/C,None\n'
                                         'A,C3,3,sp2,sp2-CH,None\nA,C4,4,sp2,sp2-C,None\n', encoding='utf-8')
        return path

    return prepare


class FakeSoftware:
    def __init__(self, monkeypatch):
        self.calls = []
        self.rejected_opt = False
        self.interrupt_shermo = False
        self.inputs = {}
        self.geom = GEOM
        monkeypatch.setattr(nf, 'command', self.command)

    def command(self, argv, cwd, log, env=None, stdin=None):
        cwd, log = Path(cwd), Path(log)
        stage = cwd.name
        self.calls.append('isostat' if stage.startswith('cluster_') else stage)
        geom = self.geom
        if stage.startswith('opt') and stdin is None:
            inp = cwd/argv[1]
            self.inputs[stage] = inp.read_text(encoding='utf-8')
            text = _orca_opt_log(-100.)
            if stage == 'opt1' and self.rejected_opt:
                text = text.replace('THE OPTIMIZATION HAS CONVERGED', 'OPTIMIZATION DID NOT CONVERGE')
            inp.with_suffix('.xyz').write_text(nf.xyz_text(geom, '-100'), encoding='utf-8')
        elif stage.startswith('opt'):
            text = gaussian(geom, stage='opt')
            if stage == 'opt1' and self.rejected_opt:
                text = text.replace('Optimization completed.', '')
        elif stage == 'freq':
            text = (_orca_freq_log(geom, [100.]*(3*len(geom)-6), -100.) if stdin is None
                    else gaussian(geom, stage='freq'))
        elif stage == 'sp':
            text = 'FINAL SINGLE POINT ENERGY -100.2\nORCA TERMINATED NORMALLY\n'
        elif stage.startswith('cluster_'):
            (cwd/'cluster.xyz').write_bytes(Path(argv[1]).read_bytes())
            text = 'isostat completed\n'
        elif stage == 'shermo':
            if self.interrupt_shermo:
                raise InterruptedError('interrupted after opt2')
            text = 'Sum of electronic energy and thermal correction to G: -100.1\n'
        elif stage.startswith('coupling'):
            numbers = range(1, len(geom)+1)
            text = gaussian(geom, stage='') + 'Fermi Contact (FC) contribution to J (Hz):\n'
            text += ' '.join(map(str, numbers)) + '\n'
            text += ''.join(str(i) + ' 0.0' * i + '\n' for i in numbers)
        elif stage.startswith('ecd') and stdin is None:
            inp_text = (cwd/argv[1]).read_text(encoding='utf-8')
            nstates = int(inp_text.split('nroots ', 1)[1].split()[0])
            coords = '\n'.join(f'  {sym} {x:.8f} {y:.8f} {z:.8f}' for sym, x, y, z in geom)
            def _cd_rows():
                rows = []
                for idx in range(1, nstates + 1):
                    ev = 3.0 + idx * 0.05
                    nm = 1239.841984 / ev
                    rows.append(f'  0-1A -> {idx}-1A   {ev:.3f} {ev*8065.54:.1f} {nm:.1f}  1.50000  0.1  0.2  0.3')
                return '\n'.join(rows)
            text = (
                'CARTESIAN COORDINATES (ANGSTROEM)\n'
                '---------------------------------\n'
                f'{coords}\n\n'
                'ABSORPTION SPECTRUM VIA TRANSITION ELECTRIC DIPOLE MOMENTS\n'
                '----------------------------------------------------------\n'
                + '\n'.join(f'  0-1A -> {i}-1A   {3.0+i*0.05:.3f} 25000.0 {1239.841984/(3.0+i*0.05):.1f} 0.01000' for i in range(1, nstates + 1)) + '\n\n'
                'CD SPECTRUM VIA TRANSITION ELECTRIC DIPOLE MOMENTS\n'
                '--------------------------------------------------\n'
                f'{_cd_rows()}\n\n'
                'CD SPECTRUM VIA TRANSITION VELOCITY DIPOLE MOMENTS\n'
                '--------------------------------------------------\n'
                f'{_cd_rows()}\n\n'
                'ORCA TERMINATED NORMALLY\n'
            )
        elif stage.startswith('ecd'):
            text = gaussian(geom, stage='')
            nstates = int(stdin.split('nstates=', 1)[1].split(')', 1)[0].split(',', 1)[0])
            states = range(1, nstates+1)
            text += ''.join(f'Excited State {i}: Singlet 4.0 eV 309.96 nm f=0.1\n' for i in states)
            for gauge in ('length','velocity'):
                text += f' state X Y Z R({gauge})\n'
                text += ''.join(f'{i} 0.0 0.0 0.0 1.2\n' for i in states) + '\n'
        else:
            assert stage.startswith('nmr'), stage
            text = gaussian(geom)
        log.write_text(text, encoding='utf-8')


def compute(project):
    _, cfg, out = pc.load_config(project)
    cfg = nf.resolve_calculation_paths(cfg, project)
    candidate, = cfg['candidates']
    nf.run_candidate(candidate, cfg, out/candidate['id'])
    return cfg, out


@pytest.mark.parametrize('preset,choices', PRESETS.items())
def test_prepared_preset_round_trip_and_exports(preset, choices, project_factory, monkeypatch):
    assert list(po.TASK_PRESETS) == list(PRESETS)
    methods, ann, coupling, ecd = choices
    project = project_factory(preset)
    prepared = read_json(project/'job.json')
    assert prepared['task_preset'] == preset
    _, cfg, parser = pc.sync(project)
    assert parser['模块']['task_preset'] == preset
    assert parser['模块']['nmr_methods'] == ','.join(methods)
    assert cfg['task_preset'] == preset
    assert cfg['methods'] == methods
    assert {b['method'] for b in cfg['postprocessing']} == set(methods)
    assert [mo.options(cfg)[name] for name in ('ann_pra','coupling','ecd')] == [ann,coupling,ecd]
    assert parser.getboolean('模块', 'dp5') == cfg['modules']['dp5'] == (preset in ('dp5_check', 'full_nmr', 'full_evidence'))
    assert set(po.method_map(cfg)) == {'01','02','03','04'}
    assert preset in (project/'计算方案.md').read_text(encoding='utf-8')
    assert read_json(project/'模块选择.json')['nmr_methods'] == methods
    assert {p.name.split('_')[1] for p in (project/'参数预览').glob('NMR_*.gjf')} == set(methods)
    fake = FakeSoftware(monkeypatch)
    cfg, out = compute(project)
    nf._export_results(cfg, out, project)
    assert {stage[3:] for stage in fake.calls if stage.startswith('nmr')} == set(methods)
    if not methods:
        postprocess.export(cfg, out, project)
        spectrum.export_all(cfg, out, project)
        assert not (out/'exports').exists()
        assert not (out/'module_exports/spectra').exists()
        return
    result = read_json(out/'exports/comparison_results.json')
    assert result['methods'] == methods
    assert diagnostic_report.collect(out/'exports')['methods'] == methods
    assert {name.rsplit('_', 1)[1] for name in result['statistics']} == set(methods)
    spectra = out/'module_exports/spectra'
    assert {p.name.split('_')[1] for p in spectra.glob('A_*_simulated.svg')} == set(methods)
    if ann:
        assert result['statistics']['dp4plus_04']['status'] == 'single_candidate_relative_comparison_not_applicable'
        final = out/'module_exports/ann_pra'
        assert (final/'annpra_summary.csv').is_file()
        assert read_json(final/'annpra_status.json')['status'] == 'complete'
    if coupling:
        assert (out/'module_exports/coupling/comparison_status.json').is_file()
    if ecd:
        assert (out/'module_exports/ecd/metadata.json').is_file()


def test_append_reuses_all_base_and_existing_spectroscopy(project_factory, monkeypatch):
    project = project_factory('economy_nmr', pdb=True, modules={'ecd': True, 'ecd_methods': ['02']})
    fake = FakeSoftware(monkeypatch)
    sample = sampling.sample

    def fake_sample(source, cfg, work):
        if not (work/'receipt.json').exists():
            fake.calls.append('sampling')
            work.mkdir()
            final = work/'gfn2.xyz'
            final.write_text(nf.xyz_text(GEOM, '-100'), encoding='utf-8')
            nf.save(work/'receipt.json', {'source_sha256': nf.digest(source), 'output_sha256': nf.digest(final)})
        return sample(source, cfg, work)

    monkeypatch.setattr(sampling, 'sample', fake_sample)
    monkeypatch.setattr(sampling, '_load_rdkit_ref_mol', lambda *args: None)
    cfg, out = compute(project)
    run = out/'A'
    old_state = read_json(run/'state.json')
    paths = list(run.rglob('*receipt.json'))
    prior_receipts = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    assert {'sampling','opt1','freq','shermo','isostat','sp','nmr01','nmr03','ecd02'} <= set(fake.calls)
    assert pc._pending_candidates(project, cfg, out) == []

    configure_ini(project, '模块', nmr_methods='01,02,03', ann_pra=True, coupling=True, ecd_methods='01,02,03', dp5=True)
    _, updated, _ = pc.sync(project)
    assert updated['task_preset'] == 'full_evidence'
    new_identity = dict(old_state['identity'], config=nf.resolve_calculation_paths(updated, project))
    assert nf.candidate_complete(run)
    assert not nf.candidate_complete(run, new_identity)
    assert pc._pending_candidates(project, updated, out) == ['A']
    fake.calls.clear()
    cfg, _ = compute(project)
    assert set(fake.calls) == {'nmr02','nmr04','coupling','coupling_du4','ecd01','ecd03'}
    assert prior_receipts == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in prior_receipts}
    assert nf.candidate_complete(run, new_identity)
    assert pc._pending_candidates(project, updated, out) == []
    assert nf.manifest_matches_config(read_json(run/'conformers.json'), cfg)

    original_ini = (project/'project.ini').read_bytes()
    job = project/'job.json'
    original_job = job.read_bytes()
    for section, edit in [('方案', {'solvent':'methanol'}), ('计算', {'max_conformers':9}),
                          ('模块', {'nmr_methods':'02,03,04'}), ('模块', {'ecd_states':18}),
                          ('模块', {'ecd_methods':'02'})]:
        (project/'project.ini').write_bytes(original_ini)
        configure_ini(project, section, **edit)
        with pytest.raises(ValueError, match='已有计算记录，计算配置发生变化'):
            pc.sync(project)
        assert job.read_bytes() == original_job


def test_append_command_adds_only_method_02_and_dp5(project_factory, monkeypatch):
    project = project_factory('economy_nmr', nmr_methods=['01'])
    fake = FakeSoftware(monkeypatch)
    cfg, out = compute(project)
    assert cfg['methods'] == ['01']
    first = out/'A/conformers/c0001/nmr01/receipt.json'
    old_receipt = first.read_bytes()
    _, updated, _ = pc.sync(project, append_methods=('02',), dp5=True)
    assert updated['methods'] == ['01', '02'] and updated['modules']['dp5']
    assert pc._pending_candidates(project, updated, out) == ['A']
    fake.calls.clear()
    cfg, _ = compute(project)
    assert set(fake.calls) == {'nmr02'} and first.read_bytes() == old_receipt
    assert cfg['modules']['dp5'] and pc._pending_candidates(project, cfg, out) == []


def test_conformer_foundation_adopts_legacy_receipts_when_adding_nmr(project_factory, monkeypatch):
    project = project_factory('conformers_only', modules={'ecd': True, 'ecd_methods':['02']})
    fake = FakeSoftware(monkeypatch)
    cfg, out = compute(project)
    run = out/'A'
    assert cfg['methods'] == [] and 'ecd02' in fake.calls
    nf._export_results(cfg, out, project)
    assert (out/'module_exports/ecd/metadata.json').is_file()
    (run/'dft_dedup/receipt.json').unlink()
    next((run/'shermo').glob('*.receipt.json')).unlink()
    state_path = run/'state.json'
    state = read_json(state_path)
    del state['conformers_sha256']
    state['identity']['config']['methods'] = ['01','02','03']  # Historical conformer-only placeholder.
    nf.save(state_path, state)
    configure_ini(project, '模块', base='nmr', spectra=True, nmr_methods='01')
    with nf.candidate_locks(out, ['A']):
        with pytest.raises(ValueError, match='Another workflow'):
            pc.sync(project)
    pc.sync(project)
    assert all((project/'workflow/upstream'/name).is_file() for name in pc.EXTERNAL_WORKBOOKS)
    fake.calls.clear()
    cfg, _ = compute(project)
    assert fake.calls == ['nmr01']
    assert read_json(run/'conformers.json')['config']['methods'] == ['01']


def test_standard_custom_methods_keep_the_training_branch(project_factory):
    project = project_factory('standard_nmr', nmr_methods=['01', '02'])
    cfg = read_json(project/'job.json')
    assert cfg['task_preset'] == 'custom'
    assert cfg['methods'] == ['01', '02', '04']
    assert cfg['modules']['ann_pra'] is True


def test_custom_selection_and_older_ini_without_task_fields(project_factory):
    project = project_factory('economy_nmr', nmr_methods=['01','02'], modules={'spectra': False},
                              module_analysis={'spectrum_method':'03'})
    job = project/'job.json'
    cfg = read_json(job)
    assert cfg['task_preset'] == 'custom'
    assert cfg['methods'] == ['01','02']
    cfg.pop('task_preset')
    cfg['module_analysis'].pop('annpra_reference_source')
    nf.save(job, cfg)
    ini = project/'project.ini'
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(ini, encoding='utf-8')
    for option in ('task_preset','nmr_methods'):
        parser.remove_option('模块', option)
    parser.remove_option('模块后处理','annpra_reference_source')
    with ini.open('w', encoding='utf-8') as stream:
        parser.write(stream)
    _, cfg, _ = pc.sync(project)
    assert cfg['methods'] == ['01','02']
    assert cfg['module_analysis']['annpra_reference_source'] == 'auto'
    configure_ini(project, '模块', task_preset='ann_check', nmr_methods='04', ann_pra=True)
    _, cfg, _ = pc.sync(project)
    assert cfg['methods'] == ['04'] and cfg['module_analysis']['annpra_method'] == '02'
    assert cfg['task_preset'] == 'custom'  # The explicit spectra switch stays off.
    nf.module_preflight(cfg, project, mo.options(cfg))
    cfg['module_analysis']['annpra_level'] = 'nmr'
    with pytest.raises(ValueError, match='one of the enabled NMR methods'):
        nf.validate_config(cfg)


def test_append_rejects_active_queued_job(project_factory, monkeypatch):
    project = project_factory('economy_nmr')
    FakeSoftware(monkeypatch)
    compute(project)
    configure_ini(project, '模块', nmr_methods='01,02,03')
    nf.save(project/'SUBMISSION.json', {'job_id':'queued-fixture'})

    def active(_project):
        raise ValueError('已有作业活动中')

    monkeypatch.setattr(pc, 'queue_guard', active)
    with pytest.raises(ValueError, match='已有作业活动中'):
        pc.sync(project)
    assert read_json(project/'job.json')['methods'] == ['01','03']


def test_direct_job_append_reconciles_ini_and_keeps_comments(project_factory, monkeypatch):
    project = project_factory('economy_nmr')
    fake = FakeSoftware(monkeypatch)
    _, out = compute(project)
    path = project/'job.json'
    cfg = read_json(path)
    cfg['methods'].append('02')
    nf.save(path, cfg)
    ini = project/'project.ini'
    with ini.open('a', encoding='utf-8') as stream:
        stream.write('# preserve this comment\n')
    _, updated, parser = pc.sync(project)
    assert updated['methods'] == ['01','03','02']
    assert parser['模块']['nmr_methods'] == '01,03,02'
    assert '# preserve this comment' in ini.read_text(encoding='utf-8')
    assert pc.sync(project)[1]['methods'] == updated['methods']
    assert pc._pending_candidates(project, updated, out) == ['A']
    fake.calls.clear()
    compute(project)
    assert fake.calls == ['nmr02']


def test_additive_identity_distinguishes_configuration_and_display():
    base = read_json(nf.ROOT/'job.example.json')
    old = dict(base, methods=['03', '01'], modules={'spectra':True})
    assert nf.calculation_config(old) == nf.calculation_config(
        dict(base, methods=['01','03'], task_preset='economy_nmr', modules={'spectra':False}))
    assert not nf.is_additive_config_extension(old, dict(old, methods=['01','03']))
    fast = dict(base, methods=[], modules={'base':'conformers', 'conformer_weight':'gfn2_energy'})
    assert not nf.is_additive_config_extension(fast, old)
    assert not nf.is_additive_config_extension(old, dict(base, methods=['01','02','03'],
                                                           opt_engine='gaussian'))


@pytest.mark.parametrize('engine', ['orca_b97_3c', 'gaussian'])
def test_rejected_opt_receipt_allows_restart_and_preserves_fallback(project_factory, monkeypatch, engine):
    project = project_factory('economy_nmr', opt_engine=engine)
    fake = FakeSoftware(monkeypatch)
    fake.rejected_opt = True
    fake.interrupt_shermo = True
    fake.geom = [row.copy() for row in GEOM]
    if engine != 'gaussian':
        fake.geom[-1][2] = 1.2
    with pytest.raises(InterruptedError, match='after opt2'):
        compute(project)
    work = project/'过程文件/A/conformers/c0001'
    receipt = read_json(work/'opt1/receipt.json')
    assert receipt['status'] == 'rejected_opt'
    assert receipt['stage'] == 'opt' and 'not converged' in receipt['reason']
    if engine != 'gaussian':
        assert '1.200000' in fake.inputs['opt2']
        assert receipt['xyz_sha256'] == nf.digest(next((work/'opt1').glob('*.xyz')))
    fake.interrupt_shermo = False
    fake.calls.clear()
    _, out = compute(project)
    assert fake.calls == ['shermo','nmr01','nmr03']
    assert nf.candidate_complete(out/'A')
    (work/'opt1/receipt.json').unlink()
    with pytest.raises(ValueError, match='Unfinished (ORCA )?stage'):
        compute(project)


def test_orca_consumed_xyz_is_bound_to_receipt(project_factory, monkeypatch):
    project = project_factory('conformers_only')
    FakeSoftware(monkeypatch)
    _, out = compute(project)
    opt = out/'A/conformers/c0001/opt1'
    xyz = next(opt.glob('*.xyz'))
    assert read_json(opt/'receipt.json')['xyz_sha256'] == nf.digest(xyz)
    xyz.write_text(nf.xyz_text(GEOM, 'tampered'), encoding='utf-8')
    with pytest.raises(ValueError, match='Changed ORCA optimization XYZ'):
        compute(project)


def test_formal_charge_and_electron_count_are_checked_before_sampling(tmp_path, monkeypatch):
    from rdkit import Chem

    cfg = read_json(nf.ROOT/'job.example.json')
    source = tmp_path/'ion.sdf'
    with Chem.SDWriter(str(source)) as writer:
        writer.write(Chem.AddHs(Chem.MolFromSmiles('[NH4+]')))
    monkeypatch.setattr(sampling, 'sample', lambda *args: pytest.fail('sample must not run'))
    with pytest.raises(ValueError, match='formal charge 1 conflicts with configured charge 0'):
        nf.run_candidate({'id':'A','input':str(source)}, cfg, tmp_path/'run')
    with pytest.raises(ValueError, match='Electron count incompatible'):
        nf.run_candidate({'id':'A','input':str(source)}, dict(cfg, charge=1, multiplicity=2), tmp_path/'run')
    mol = tmp_path/'implicit.mol'
    Chem.MolToMolFile(Chem.MolFromSmiles('CC'), str(mol))
    with pytest.raises(ValueError, match='hydrogen atoms explicitly'):
        nf.run_candidate({'id':'A','input':str(mol)}, cfg, tmp_path/'run')
    pdb = tmp_path/'ion.pdb'
    pdb.write_text('HETATM    1  NA  NA  A   1       0.000   0.000   0.000  1.00  0.00          NA1+\n',
                   encoding='utf-8')
    with pytest.raises(ValueError, match='formal charge 1 conflicts with configured charge 0'):
        nf.run_candidate({'id':'A','input':str(pdb)}, cfg, tmp_path/'run')


@pytest.mark.parametrize('mode,has_tms', [('standards',True), ('standards',False), ('auto',True), ('network',True)])
def test_annpra_reference_source_controls_published_descriptors(project_factory, monkeypatch, mode, has_tms):
    project = project_factory('ann_check', calibration='official')
    FakeSoftware(monkeypatch)
    cfg, out = compute(project)
    standards = dict(format='annpra_standards', version=1, source='synthetic reference values',
                     sigma_benzene_C=111.2, sigma_methanol_C=167.4)
    if has_tms:
        standards['sigma_TMS_C'] = 212.3
    nf.save(project/'annpra_standards.json', standards)
    cfg['module_analysis']['annpra_reference_source'] = mode
    ann_pra.export_all(cfg, out, project)
    final = out/'module_exports/ann_pra'
    metadata = read_json(final/'annpra_protocol.json')['descriptors']
    if mode == 'network':
        expected = ann_pra.load_network(ann_pra.network_path(cfg, project))['references']
        assert metadata['reference_source'] == 'network'
    else:
        expected = {'TMS': 212.3 if has_tms else ann_pra.training_reference()['TMS']['C'],
                    'sp2': 111.2, 'sp3': 167.4, **ann_pra.STANDARDS['MSTD']}
        assert metadata['reference_source'] == 'standards'
    assert metadata['references'] == expected
    signals, _ = ann_pra.input_rows(cfg, out, project, '04', level='training')
    descriptors = ann_pra.esi_descriptors(signals['A'], expected)
    with (final/'annpra_descriptors.csv').open(encoding='utf-8-sig') as stream:
        row, = csv.DictReader(stream)
    assert {name: float(row[name]) for name in descriptors} == pytest.approx(descriptors)

    network = ann_pra.load_network(ann_pra.network_path(cfg, project))
    network.pop('references')
    nf.save(project/'no_references.json', network)
    cfg['module_analysis'].update(annpra_reference_source='network', annpra_network='no_references.json')
    with pytest.raises(ValueError, match='network with references'):
        ann_pra.export_all(cfg, out, project)


def test_calibration_roundtrip_and_annpra(project_factory, monkeypatch):
    project = project_factory('ann_check')
    _, initial, ini = pc.sync(project)
    assert ini.getboolean('对比', 'exclude_exchangeable_h')
    assert initial['calibration'] == 'b97_3c_stx150'
    configure_ini(project, '对比', calibration='official')
    _, initial, _ = pc.sync(project)
    assert initial['calibration'] == 'official'
    configure_ini(project, '对比', calibration='b97_3c_stx150', exclude_exchangeable_h='false')
    _, trial, _ = pc.sync(project)
    assert trial['exclude_exchangeable_h'] is False
    assert nf.calculation_config(initial) == nf.calculation_config(trial)
    FakeSoftware(monkeypatch)
    cfg, out = compute(project)
    ann_pra.export_all(cfg, out, project)
    final = out/'module_exports/ann_pra'
    protocol = read_json(final/'annpra_protocol.json')
    assert protocol['reference']['TMS']['C'] == 195.5464
    assert protocol['descriptors']['references']['sp2'] == 72.8696
    assert protocol['descriptors']['references']['sp3'] == 144.1481
    assert protocol['two_point_scales'] == {'sp2': 0.955274, 'sp3': 1.019607}
    assert 'delta_two_point_ppm' in (final/'annpra_shifts.csv').read_text(encoding='utf-8')
