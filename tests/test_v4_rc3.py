"""V4.0-rc3 regression tests: lock hardening, OpenConf isolation, MD striding, scratch cleanup, fast engines, SP/NMR screening."""
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import diagnostic_report
import module_options as mo
import nmrflow as nf
import postprocess
import protocol_options as po
import sampling as sp


def _orca_opt_log(energy=-76.4):
    return (
        'FINAL SINGLE POINT ENERGY       {:.12f}\n'
        '                    ***        THE OPTIMIZATION HAS CONVERGED     ***\n'
        'CARTESIAN COORDINATES (ANGSTROEM)\n'
        '---------------------------------\n'
        '  C      0.000000    0.000000    0.000000\n'
        '  H      1.090000    0.000000    0.000000\n'
        '\n'
        '                             ****ORCA TERMINATED NORMALLY****\n'
    ).format(energy)


def _orca_freq_log(geom, vib_freqs, energy=-76.4):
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
        '{}\n\n'
        'NORMAL MODES\n'
        '------------\n'
        '                             ****ORCA TERMINATED NORMALLY****\n'
    ).format(energy, coords, freq_lines)


def test_pbs_completed_job_state_and_atomic_reclaim(tmp_path):
    completed_proc = SimpleNamespace(returncode=0, stdout='Job Id: 11595947.node1\n    job_state = C\n', stderr='')
    with patch.object(nf.shutil, 'which', return_value='/opt/gridview/pbs/dispatcher/bin/qstat'), \
         patch.object(nf.subprocess, 'run', return_value=completed_proc):
        assert nf._pbs_job_state('11595947.node1') == 'finished'

    running_proc = SimpleNamespace(returncode=0, stdout='Job Id: 11595294.node1\n    job_state = R\n', stderr='')
    with patch.object(nf.shutil, 'which', return_value='/opt/gridview/pbs/dispatcher/bin/qstat'), \
         patch.object(nf.subprocess, 'run', return_value=running_proc):
        assert nf._pbs_job_state('11595294.node1') == 'running'

    guard = tmp_path / '.workflow.guard'
    guard.mkdir()
    owner = {'token': 'abc', 'pid': 999999, 'host': 'other-node', 'pbs_job_id': '11595947.node1'}
    (guard / 'owner.json').write_text(json.dumps(owner), encoding='utf-8')
    with patch.object(nf, '_pbs_job_state', return_value='finished'):
        reclaimed = nf.reclaim_stale_guard(guard)
    assert reclaimed == owner
    assert not guard.exists()


def test_openconf_subprocess_crash_falls_back_cleanly(tmp_path, monkeypatch):
    rdkit = pytest.importorskip('rdkit')
    from rdkit import Chem
    from rdkit.Chem import AllChem
    mol = Chem.AddHs(Chem.MolFromSmiles('CCCC'))
    AllChem.EmbedMolecule(mol, randomSeed=7)
    pdb = tmp_path / 'butane.pdb'
    Chem.MolToPDBFile(mol, str(pdb))
    conf = mol.GetConformer()
    geom = [[a.GetSymbol(), float(conf.GetAtomPosition(i).x),
             float(conf.GetAtomPosition(i).y), float(conf.GetAtomPosition(i).z)]
            for i, a in enumerate(mol.GetAtoms())]

    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg['openconf'] = {'enabled': True, 'max_out': 10, 'random_seed': 42, 'preset': 'ensemble'}
    work = tmp_path / 'sampling'
    work.mkdir()

    fake_mod = SimpleNamespace(generate_conformers=object(), preset_config=object())
    monkeypatch.setitem(__import__('sys').modules, 'openconf', fake_mod)
    crash_proc = SimpleNamespace(returncode=-11, stdout='', stderr='Segmentation fault (core dumped)\n')
    with patch.object(sp.subprocess, 'run', return_value=crash_proc):
        blocks, report = sp.openconf_candidates(pdb, None, geom, cfg, work)
    assert blocks == []
    assert report['status'] == 'fallback_to_crest'
    assert '-11' in report['warning']


def test_orca_scratch_cleanup_keeps_essential_artifacts(tmp_path):
    keep = ['job.inp', 'job.log', 'job.xyz', 'job.hess', 'job.gbw', 'receipt.json']
    trash = ['job.tmp.0', 'job.tqf.1', 'job.densities', 'job.scfp', 'job.opt', 'job.engrad', 'job.cis']
    for name in keep + trash:
        (tmp_path / name).write_text('data', encoding='utf-8')
    nf._cleanup_orca_scratch(tmp_path)
    for name in keep:
        assert (tmp_path / name).is_file()
    for name in trash:
        assert not (tmp_path / name).exists()


def test_unfinished_opt1_raises_instead_of_silently_jumping_to_opt2(tmp_path):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg.update(opt_engine='orca_b97_3c', modules=dict(mo.DEFAULT_MODULES, base='conformers', conformer_weight='free_energy'))
    po.apply_choices(cfg)
    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.09, 0.0, 0.0], ['H', 0.0, 1.09, 0.0]]
    source = tmp_path / 'cand.xyz'
    source.write_text(nf.xyz_text(geom, '-50.0'), encoding='utf-8')
    run = tmp_path / 'out/A'
    opt1_dir = run / 'conformers/c0001/opt1'
    opt1_dir.mkdir(parents=True)
    # Unfinished log without receipt.json must stop immediately instead of falling through to opt2.
    stem = nf.artifact_stem(opt1_dir, cfg, 'Orca', 'opt')
    (opt1_dir / (stem + '.log')).write_text('partial crashed log', encoding='utf-8')

    with patch.dict(os.environ, {'PBS_JOBID': 'unit-test'}):
        with pytest.raises(ValueError, match='Unfinished ORCA stage'):
            nf.run_candidate({'id': 'A', 'input': str(source)}, cfg, run)


@pytest.mark.parametrize('lowest_sp_is_saddle', [False, True])
@pytest.mark.parametrize('polyol_profile', [False, True])
def test_fast_orca_engines_render_and_two_stage_sp_nmr_screening(tmp_path, lowest_sp_is_saddle, polyol_profile):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg.update(
        opt_engine='orca_b97_3c',
        opt_solvation='cpcm',
        solvent='dichloromethane',
        sp_before_freq=True,
        sp_freq_window_kcal=3.5,
        nmr_min_weight=0.10,
        nmr_energy_window_kcal=3.0,
        population_coverage=0.99,
        modules=dict(mo.DEFAULT_MODULES, base='nmr', conformer_weight='free_energy'),
    )
    po.apply_choices(cfg)
    nf.validate_config(cfg)

    rendered_b97 = nf.orca_opt_freq_input(nf.ROOT / 'resources/03_orca_opt_tem1.inp', cfg)
    assert '! B97-3c Opt SmartSCF miniprint nopop CPCM(dichloromethane)' in rendered_b97

    cfg_r2 = dict(cfg, opt_engine='orca_r2scan_svp')
    nf.validate_config(cfg_r2)
    rendered_r2 = nf.orca_opt_freq_input(nf.ROOT / 'resources/04_orca_freq_tem.inp', cfg_r2)
    assert '! r2SCAN def2-SVP def2/J D4 Freq miniprint nopop CPCM(dichloromethane)' in rendered_r2

    if polyol_profile:
        from polyol import configure
        configure(cfg)
        cfg.update(gfn2_energy_window_kcal=5.0, input_energy_model='gfn2')
        nf.validate_config(cfg)

    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.09, 0.0, 0.0], ['H', 0.0, 1.09, 0.0]]
    source = tmp_path / 'cand.xyz'
    source.write_text(
        ''.join(nf.xyz_text(geom, str(-50.0+i*0.001)) for i in range(4)),
        encoding='utf-8',
    )
    candidate = {'id': 'A', 'input': str(source)}
    cfg['candidates'] = [candidate]

    stage_log = []
    anchor = 'c0001'
    retained = 'c0003' if lowest_sp_is_saddle else 'c0002'
    sp_energies = {'c0001': -100.000, 'c0002': -99.997, 'c0003': -99.980, 'c0004': -99.975}
    if lowest_sp_is_saddle:
        # The first actual minimum lies outside the saddle's 3.5 kcal/mol window.
        sp_energies.update(c0002=-100.000, c0001=-99.992, c0003=-99.988)
    shermo_g = {anchor: -99.950, retained: -99.946}

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        if argv[0] == cfg['software']['orca']:
            cid = cwd.parent.name
            stage_log.append((cid, cwd.name))
            idx_num = int(cid[1:])
            distinct_g = [list(atom) for atom in geom]
            distinct_g[1][1] += idx_num * 0.05
            if cwd.name.startswith('opt'):
                Path(log).write_text(_orca_opt_log(-99.9), encoding='utf-8')
                (cwd / (Path(argv[1]).stem + '.xyz')).write_text(nf.xyz_text(distinct_g, 'opt'), encoding='utf-8')
            elif cwd.name == 'sp':
                Path(log).write_text(f'FINAL SINGLE POINT ENERGY {sp_energies[cid]:.6f}\nORCA TERMINATED NORMALLY\n', encoding='utf-8')
            elif cwd.name == 'freq':
                first = -1100.0 if lowest_sp_is_saddle and cid == 'c0002' else 1100.0
                Path(log).write_text(_orca_freq_log(distinct_g, [first, 2900.0, 3000.0], -99.9), encoding='utf-8')
        elif argv[0].endswith('isostat'):
            (cwd / 'cluster.xyz').write_bytes(Path(argv[1]).read_bytes())
            Path(log).write_text('ok\n', encoding='utf-8')
        elif argv[0] == cfg['software']['shermo']:
            cid = Path(argv[1]).parent.parent.name
            Path(log).write_text(f'Sum of electronic energy and thermal correction to G: {shermo_g[cid]:.6f}\n', encoding='utf-8')
        elif argv[0] == cfg['software']['g16']:
            cid = cwd.parent.name
            stage_log.append((cid, cwd.name))
            gjf_lines = [ln.split() for ln in stdin.splitlines() if len(ln.split()) == 4 and ln.split()[0] in ('C', 'H')]
            parsed_g = [[p[0], float(p[1]), float(p[2]), float(p[3])] for p in gjf_lines]
            from test_nmrflow import gaussian
            Path(log).write_text(gaussian(parsed_g, 'nmr'), encoding='utf-8')

    with patch.object(nf, 'command', side_effect=fake_cmd), patch.dict(os.environ, {'PBS_JOBID': 'unit-test'}):
        nf.run_candidate(candidate, cfg, tmp_path / 'out/A')

    manifest = json.loads((tmp_path / 'out/A/conformers.json').read_text(encoding='utf-8'))
    assert ('c0004', 'sp') in stage_log
    assert stage_log.index(('c0004', 'sp')) < stage_log.index((anchor, 'freq'))
    freq_order = [cid for cid, stage in stage_log if stage == 'freq']
    assert freq_order == (['c0002', anchor, retained] if lowest_sp_is_saddle else [anchor, retained])
    assert [row['id'] for row in manifest['records']] == [anchor, retained]
    assert manifest['nmr_ids'] == [anchor]
    chosen = [r for r in manifest['records'] if r['id'] in manifest['nmr_ids']]
    assert sum(r['nmr_weight'] for r in chosen) == pytest.approx(1.0)
    reasons = [ex['reason'] for ex in manifest['exclusions']]
    excluded = next(ex for ex in manifest['exclusions'] if ex['id'] == 'c0004')
    assert excluded['delta_sp_kcal'] == pytest.approx((sp_energies['c0004']-sp_energies[anchor])*627.509474)
    if polyol_profile:
        gate = manifest['hbond_selection']['sp_frequency_gate']
        assert gate['anchor'] == anchor and gate['frequency_attempted'] == len(freq_order)
        assert {row['id'] for row in gate['excluded_before_frequency']} == {
            cid for cid, stage in stage_log if stage == 'sp' and cid not in freq_order}
    if lowest_sp_is_saddle:
        assert any('imaginary/zero frequencies' in r for r in reasons)
    assert any('Excluded from NMR by min weight' in r for r in reasons)
    assert manifest['target_population_coverage'] == 0.99
    assert manifest['actual_nmr_coverage'] == pytest.approx(chosen[0]['weight'])
    assert manifest['coverage_within_computed_ensemble'] == manifest['actual_nmr_coverage'] < 0.99
    assert manifest['coverage_shortfall'] is True
    state = json.loads((tmp_path/'out/A/state.json').read_text(encoding='utf-8'))
    assert state['conformers_sha256'] == nf.digest(tmp_path/'out/A/conformers.json')
    out = tmp_path/'out'
    postprocess.export(cfg, out, tmp_path)
    report = diagnostic_report.build(out/'exports').read_text(encoding='utf-8')
    assert '[NMR 覆盖率不足] A 实际布居覆盖率 {:.2%}，目标 99.00%'.format(
        manifest['actual_nmr_coverage']) in report


def test_single_candidate_cli_isolation(tmp_path):
    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.0, 0.0, 0.0], ['H', 0.0, 1.0, 0.0]]
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg.update(
        candidates=[{'id': 'A', 'input': 'A.xyz'}, {'id': 'B', 'input': 'B.xyz'}],
        output='out',
        allow_local_compute=True,
    )
    (tmp_path / 'A.xyz').write_text(nf.xyz_text(geom, '-40.0'), encoding='utf-8')
    (tmp_path / 'B.xyz').write_text(nf.xyz_text(geom, '-40.0'), encoding='utf-8')
    out = tmp_path / 'out'
    ran = []

    def fake_run(candidate, _cfg, _run, _cdir=None):
        ran.append(candidate['id'])
        # Confirm per-candidate guard exists during execution
        assert (out / ('.workflow.guard_cand_' + candidate['id'])).is_dir()

    with patch.object(nf, 'run_candidate', side_effect=fake_run):
        nf.execute('run', cfg, out, tmp_path, candidate_id='A')
    assert ran == ['A']
    assert not (out / 'exports').exists()
