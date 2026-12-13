"""Unit tests for V4.2 CREST iMTD-GC sampling, OpenConf pool merge, auto-fallback, and 4-tier budgets."""
import copy
import json
import os
import shlex
import shutil
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

import nmrflow as nf
import protocol_options as po
import sampling as sp
import web_studio


def _pdb_from_smiles(smiles, path, seed=42):
    rdkit = pytest.importorskip('rdkit')
    from rdkit import Chem
    from rdkit.Chem import AllChem
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    assert AllChem.EmbedMolecule(mol, params) == 0
    AllChem.MMFFOptimizeMolecule(mol)
    Chem.MolToPDBFile(mol, str(path))
    conf = mol.GetConformer()
    geom = [[a.GetSymbol(), float(conf.GetAtomPosition(i).x),
             float(conf.GetAtomPosition(i).y), float(conf.GetAtomPosition(i).z)]
            for i, a in enumerate(mol.GetAtoms())]
    return mol, geom


def _minimal_geom():
    return [['C', 0.0, 0.0, 0.0], ['H', 1.0, 0.0, 0.0], ['H', 0.0, 1.0, 0.0], ['H', 0.0, 0.0, 1.0]]


def test_classify_molecule_rigid_vs_flexible_and_overrides(tmp_path):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))

    # Rigid: norbornane / bicyclo[2.2.1]heptane (0 rotatable bonds, 7 heavy atoms)
    rigid_pdb = tmp_path / 'rigid.pdb'
    _, rigid_geom = _pdb_from_smiles('C1CC2CCC1C2', rigid_pdb)
    rigid_ref = sp._load_rdkit_ref_mol(rigid_pdb, None, rigid_geom)
    p_rigid = sp.classify_molecule(rigid_ref, rigid_geom, cfg)
    assert p_rigid['tier'] == 'rigid'
    assert p_rigid['tier_source'] == 'rdkit'
    assert p_rigid['ewin'] == 6.0
    assert p_rigid['quick'] is False
    assert p_rigid['alpb_solvent'] == 'chcl3'

    # Flexible: octane (5 rotatable bonds > 4)
    flex_pdb = tmp_path / 'flex.pdb'
    _, flex_geom = _pdb_from_smiles('CCCCCCCC', flex_pdb)
    flex_ref = sp._load_rdkit_ref_mol(flex_pdb, None, flex_geom)
    p_flex = sp.classify_molecule(flex_ref, flex_geom, cfg)
    assert p_flex['tier'] == 'flexible'
    assert p_flex['rotatable_bonds'] > 4
    assert p_flex['ewin'] == 8.0
    assert p_flex['quick'] is True

    # Explicit overrides take precedence
    cfg_ov = copy.deepcopy(cfg)
    cfg_ov['sampling_tier'] = 'rigid'
    cfg_ov['sampling_ewin'] = 5.5
    cfg_ov['sampling_crest_quick'] = True
    cfg_ov['solvent'] = 'dmso'
    p_ov = sp.classify_molecule(flex_ref, flex_geom, cfg_ov)
    assert p_ov['tier'] == 'rigid'
    assert p_ov['tier_source'] == 'explicit'
    assert p_ov['ewin'] == 5.5
    assert p_ov['quick'] is True
    assert p_ov['alpb_solvent'] == 'dmso'


def test_rdkit_chemistry_filter_catches_bond_break_stereo_and_ez_flip(tmp_path):
    pdb = tmp_path / 'but2ol.pdb'
    _, geom = _pdb_from_smiles('CC[C@H](O)C', pdb)
    ref_info = sp._load_rdkit_ref_mol(pdb, None, geom)
    assert ref_info is not None

    mirrored = [[sym, -x, y, z] for sym, x, y, z in geom]
    broken = copy.deepcopy(geom)
    broken[-1][1] += 3.5

    kept, rejected = sp.filter_rdkit_chemistry([('good', geom), ('mirror', mirrored), ('broken', broken)], ref_info)
    assert [c for c, _ in kept] == ['good']
    reasons = {r['block']: r['reason'] for r in rejected}
    assert reasons == {2: 'stereochemistry_changed', 3: 'connectivity_changed'}

    # E/Z double-bond flip
    e_pdb = tmp_path / 'e_difluoroethene.pdb'
    _, e_geom = _pdb_from_smiles('F/C=C/F', e_pdb, seed=11)
    _, z_geom = _pdb_from_smiles('F/C=C\\F', tmp_path / 'z_difluoroethene.pdb', seed=11)
    e_ref = sp._load_rdkit_ref_mol(e_pdb, None, e_geom)
    kept_ez, rej_ez = sp.filter_rdkit_chemistry([('E', e_geom), ('Z', z_geom)], e_ref)
    assert [c for c, _ in kept_ez] == ['E']
    assert rej_ez[0]['reason'] == 'stereochemistry_changed'


def _alkene_mol2(mol, geometry):
    from rdkit import Chem
    atoms = []
    for i, (symbol, x, y, z) in enumerate(geometry, 1):
        atom = mol.GetAtomWithIdx(i-1)
        kind = 'H' if symbol == 'H' else 'C.2' if atom.GetHybridization() == Chem.HybridizationType.SP2 else 'C.3'
        atoms.append(f'{i} {symbol}{i} {x:.8f} {y:.8f} {z:.8f} {kind} 1 MOL 0.0')
    bonds = [f'{i} {bond.GetBeginAtomIdx()+1} {bond.GetEndAtomIdx()+1} {int(bond.GetBondTypeAsDouble())}'
             for i, bond in enumerate(mol.GetBonds(), 1)]
    return '\n'.join(['@<TRIPOS>MOLECULE', 'butene', f'{len(atoms)} {len(bonds)} 1 0 0', 'SMALL',
                      'NO_CHARGES', '', '@<TRIPOS>ATOM', *atoms, '@<TRIPOS>BOND', *bonds,
                      '@<TRIPOS>SUBSTRUCTURE', '1 MOL 1', ''])


def test_single_conect_pdb_uses_mol2_for_sampling_and_dft_ez_check(tmp_path, monkeypatch):
    from rdkit import Chem
    pdb = tmp_path/'trans.pdb'
    mol, trans = _pdb_from_smiles('C/C=C/C', pdb)
    _, cis = _pdb_from_smiles('C/C=C\\C', tmp_path/'cis.pdb')
    lines = pdb.read_text(encoding='utf-8').splitlines()
    for i, line in enumerate(lines):
        if line.startswith('CONECT'):
            targets = dict.fromkeys(line[j:j+5] for j in range(11, len(line), 5))
            lines[i] = line[:11]+''.join(targets)
    pdb.write_text('\n'.join(lines)+'\n', encoding='utf-8')
    pdb_graph = Chem.MolFromPDBFile(str(pdb), removeHs=False)
    assert all(b.GetBondTypeAsDouble() == 1 for b in pdb_graph.GetBonds())

    cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
    cfg.update(sampling_engine='crest_gfn2_quick', opt_engine='orca_b97_3c', allow_local_compute=True)
    cfg['openconf']['enabled'] = False
    run = tmp_path/'run'
    work = run/'sampling'
    mol2 = _alkene_mol2(mol, trans)

    def command(argv, cwd, log, **kwargs):
        if argv[0] == cfg['software']['obabel']:
            target = cwd/argv[argv.index('-O')+1]
            target.write_text(mol2 if target.suffix == '.mol2' else nf.xyz_text(trans, 'reference'), encoding='utf-8')
        else:
            (cwd/'cluster.xyz').write_bytes((cwd/'stereo_checked.xyz').read_bytes())

    monkeypatch.setattr(sp, 'command', command)
    monkeypatch.setattr(sp, '_run_crest_imtd', lambda *args, **kw: [('-10.0', trans), ('-9.9', cis)])
    monkeypatch.setattr(sp, '_run_crest_mdopt', lambda stage, pool, *args: nf.xyz_read(pool))
    final = sp.sample(pdb, cfg, work)
    report = json.loads((work/'sampling.json').read_text(encoding='utf-8'))
    assert report['rdkit_reference'] == 'molecule.mol2'
    assert [row['reason'] for row in report['stereochemistry_rejections']['CREST-GFN2']] == ['stereochemistry_changed']
    assert len(nf.xyz_read(final)) == 1

    monkeypatch.setattr(nf, 'orca_opt_freq', lambda *args: {'geometry': cis, 'energy': -10.})
    monkeypatch.setattr(nf, 'command', lambda *args: pytest.fail('DFT clustering must reject the flipped geometry'))
    with pytest.raises(ValueError, match='All optimization attempts failed'):
        nf.run_candidate({'id': 'A', 'input': str(pdb)}, cfg, run)


@pytest.mark.parametrize('engine', ['crest_gfn2_quick', 'crest_gff_gfn2'])
def test_failed_openconf_mdopt_keeps_verified_crest_pool(tmp_path, monkeypatch, engine):
    pdb = tmp_path/'butanol.pdb'
    _, geom = _pdb_from_smiles('CC[C@H](O)C', pdb)
    cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
    cfg['sampling_engine'] = engine
    cfg['allow_local_compute'] = True
    work = tmp_path/'sampling'
    attempts = []

    def command(argv, cwd, log, **kwargs):
        if argv[0] == cfg['software']['obabel']:
            target = cwd/argv[argv.index('-O')+1]
            target.write_text('mock' if target.suffix == '.mol2' else nf.xyz_text(geom, 'reference'), encoding='utf-8')
        else:
            (cwd/'cluster.xyz').write_bytes((cwd/'stereo_checked.xyz').read_bytes())

    def mdopt(stage, pool, *args):
        blocks = nf.xyz_read(pool)
        attempts.append((stage.name, len(blocks)))
        if stage.name == 'gfn2_openconf':
            raise subprocess.CalledProcessError(1, ['crest'])
        stage.mkdir()
        return [('-10.0', geom)]

    monkeypatch.setattr(sp, 'command', command)
    monkeypatch.setattr(sp, '_run_crest_imtd', lambda *args, **kw: [('-10.0', geom)])
    monkeypatch.setattr(sp, '_run_crest_mdopt', mdopt)
    monkeypatch.setattr(sp, 'openconf_candidates', lambda *args: (
        [('source=OpenConf', geom)], {'enabled': True, 'generated': 1, 'accepted': 1, 'status': 'ok'}))
    final = sp.sample(pdb, cfg, work)
    assert len(nf.xyz_read(final)) == 1
    assert attempts == [('gfn2_crest', 1), ('gfn2_openconf', 1)]
    payload = json.loads((work/'sampling.json').read_text(encoding='utf-8'))
    openconf = json.loads((work/'openconf_report.json').read_text(encoding='utf-8'))
    assert openconf['status'] == 'mdopt_fallback_to_crest'
    assert payload['openconf_mdopt_fallback'] is True and openconf['openconf_mdopt_fallback'] is True
    assert 'OpenConf' not in payload['source_summary']['initial_pool_sources']
    assert payload['source_summary']['gfn2_true_sources']['counts']['crest_only'] == 1


def test_crest_gff_gfn2_rigid_with_openconf_and_alpb(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg['solvent'] = 'dmso'
    pdb = tmp_path / 'rigid.pdb'
    _, geom = _pdb_from_smiles('CC[C@H](O)C', pdb)
    oc_geom = copy.deepcopy(geom)
    oc_geom[0][1] += 0.02
    work = tmp_path / 'sampling'
    calls = []

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        calls.append((cwd.name, argv, dict(env or {})))
        Path(log).write_text('ok\n', encoding='utf-8')
        if argv[0] == cfg['software']['obabel']:
            if str(argv[-1]).endswith('input.xyz'):
                (cwd / 'input.xyz').write_text(nf.xyz_text(geom, 'start'), encoding='utf-8')
            else:
                (cwd / 'molecule.mol2').write_text('mock', encoding='utf-8')
        elif argv[0] == cfg['software']['crest']:
            Path(log).write_text('CREST terminated normally.\n', encoding='utf-8')
            if '--gff' in argv:
                (cwd / 'crest_conformers.xyz').write_text(
                    nf.xyz_text(geom, '-10.0000') + nf.xyz_text(geom, '-9.9950'),
                    encoding='utf-8',
                )
            elif '-mdopt' in argv:
                in_blocks = nf.xyz_read(cwd / 'input.xyz')
                (cwd / 'crest_ensemble.xyz').write_text(
                    ''.join(nf.xyz_text(g, '{:.6f}'.format(-40.0 + 0.001 * idx)) for idx, (_, g) in enumerate(in_blocks)),
                    encoding='utf-8',
                )
        elif argv[0].endswith('isostat'):
            (cwd / 'cluster.xyz').write_bytes((cwd / 'stereo_checked.xyz').read_bytes())

    monkeypatch.setattr(sp, 'command', fake_cmd)
    monkeypatch.setattr(
        sp, 'openconf_candidates',
        lambda s, m, g, c, w: ([('source=OpenConf conf_id=0', oc_geom)], {'enabled': True, 'status': 'ok', 'generated': 1, 'accepted': 1}),
    )
    monkeypatch.setenv('PBS_JOBID', 'unit-test')

    final = sp.sample(pdb, cfg, work)
    assert final == work / 'gfn2.xyz'
    assert len(nf.xyz_read(final)) == 3

    crest_calls = [(stage, argv, env) for stage, argv, env in calls if argv[0] == cfg['software']['crest']]
    assert len(crest_calls) == 3
    gff_stage, gff_argv, gff_env = crest_calls[0]
    gfn2_stage, gfn2_argv, gfn2_env = crest_calls[1]
    assert gff_stage == 'crest_gff'
    assert '--gff' in gff_argv
    assert gff_argv[gff_argv.index('-ewin') + 1] == '6.0'
    assert '--quick' not in gff_argv
    assert gff_argv[gff_argv.index('--alpb') + 1] == 'dmso'
    assert gff_env['OMP_STACKSIZE'] == '4G'

    assert gfn2_stage == 'gfn2_crest'
    assert '-mdopt' in gfn2_argv
    assert '--screen' not in gfn2_argv
    assert gfn2_argv[gfn2_argv.index('--alpb') + 1] == 'dmso'
    oc_stage, oc_argv, oc_env = crest_calls[2]
    assert oc_stage == 'gfn2_openconf' and oc_argv == gfn2_argv and oc_env == gfn2_env
    assert len(nf.xyz_read(work / 'gfn2/stereo_checked.xyz')) == 3

    summary = json.loads((work / 'sampling.json').read_text(encoding='utf-8'))
    assert summary['protocol'] == 'Auto_ConfoNMR_V4.2_crest_imtd'
    assert summary['effective_engine'] == 'crest_gff_gfn2'
    assert summary['fallback_used'] is False
    assert summary['alpb_solvent'] == 'dmso'
    assert summary['gff_raw_count'] == 2
    assert summary['gff_filtered_count'] == 2
    assert summary['gff_preclustered'] is False
    assert summary['source_summary']['initial_pool_sources'] == {'CREST-GFF': 2, 'OpenConf': 1}
    assert summary['source_summary']['gfn2_true_sources']['representative_sources'] == {'CREST-GFF': 2, 'OpenConf': 1}


def test_crest_gff_gfn2_flexible_preclusters_over_200(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    po.apply_choices(cfg, clustering_profile='fine')
    cfg['openconf']['enabled'] = False
    flex_pdb = tmp_path / 'octane.pdb'
    _, geom = _pdb_from_smiles('CCCCCCCC', flex_pdb)
    work = tmp_path / 'sampling'
    isostat_stages = []

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        Path(log).write_text('ok\n', encoding='utf-8')
        if argv[0] == cfg['software']['obabel']:
            if str(argv[-1]).endswith('input.xyz'):
                (cwd / 'input.xyz').write_text(nf.xyz_text(geom, 'start'), encoding='utf-8')
            else:
                (cwd / 'molecule.mol2').write_text('mock', encoding='utf-8')
        elif argv[0] == cfg['software']['crest']:
            Path(log).write_text('CREST terminated normally.\n', encoding='utf-8')
            if '--gff' in argv:
                assert argv.index('--quick') < argv.index('-ewin')
                assert argv[argv.index('-ewin') + 1] == '8.0'
                chunks = [nf.xyz_text(geom, '{:.6f}'.format(-10.0 + 0.0001 * i)) for i in range(215)]
                (cwd / 'crest_conformers.xyz').write_text(''.join(chunks), encoding='utf-8')
            elif '-mdopt' in argv:
                in_blocks = nf.xyz_read(cwd / 'input.xyz')
                assert len(in_blocks) == 200
                (cwd / 'crest_ensemble.xyz').write_text(
                    ''.join(nf.xyz_text(g, '{:.6f}'.format(-40.0 + 0.0001 * i)) for i, (_, g) in enumerate(in_blocks)),
                    encoding='utf-8',
                )
        elif argv[0].endswith('isostat'):
            isostat_stages.append((cwd.name, argv))
            blocks = nf.xyz_read(cwd / 'stereo_checked.xyz')
            if cwd.name == 'crest_gff':
                assert argv[argv.index('-Nout') + 1] == '200'
                for field, value in po.PRE_GFN2_CLUSTER.items():
                    assert argv[argv.index('-'+field)+1] == str(value)
                kept = blocks[:200]
            else:
                assert argv[argv.index('-Edis')+1] == str(po.CLUSTERS['fine']['GFN2']['Edis'])
                kept = blocks[:5]
            (cwd / 'cluster.xyz').write_text(''.join(nf.xyz_text(g, c) for c, g in kept), encoding='utf-8')

    monkeypatch.setattr(sp, 'command', fake_cmd)
    monkeypatch.setenv('PBS_JOBID', 'unit-test')
    final = sp.sample(flex_pdb, cfg, work)
    assert len(nf.xyz_read(final)) == 5
    assert [name for name, _ in isostat_stages] == ['crest_gff', 'gfn2']
    summary = json.loads((work / 'sampling.json').read_text(encoding='utf-8'))
    assert summary['molecule_profile']['tier'] == 'flexible'
    assert summary['crest_imtd_options'] == {'crest_gff': {'ewin': 8.0, 'quick': True}}
    assert summary['gff_raw_count'] == 215
    assert summary['gff_preclustered'] is True
    assert summary['gff_sent_to_gfn2'] == 200


@pytest.mark.parametrize('failure_mode', ['low_ratio', 'gff_crash'])
def test_crest_gff_auto_fallbacks_to_gfn2_quick(tmp_path, monkeypatch, failure_mode):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg['openconf']['enabled'] = False
    pdb = tmp_path / 'but2ol.pdb'
    _, geom = _pdb_from_smiles('CC[C@H](O)C', pdb)
    broken = copy.deepcopy(geom)
    broken[-1][1] += 3.5
    work = tmp_path / 'sampling'
    calls = []

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        calls.append((cwd.name, argv))
        Path(log).write_text('ok\n', encoding='utf-8')
        if argv[0] == cfg['software']['obabel']:
            if str(argv[-1]).endswith('input.xyz'):
                (cwd / 'input.xyz').write_text(nf.xyz_text(geom, 'start'), encoding='utf-8')
            else:
                (cwd / 'molecule.mol2').write_text('mock', encoding='utf-8')
        elif argv[0] == cfg['software']['crest']:
            if '--gff' in argv:
                if failure_mode == 'gff_crash':
                    raise subprocess.CalledProcessError(1, argv)
                Path(log).write_text('CREST terminated normally.\n', encoding='utf-8')
                # 1 valid out of 10 -> 10% < 20% threshold
                blocks = [nf.xyz_text(geom, '-10.0')] + [nf.xyz_text(broken, '-9.9')] * 9
                (cwd / 'crest_conformers.xyz').write_text(''.join(blocks), encoding='utf-8')
            elif '--gfn2' in argv:
                assert argv.index('--quick') < argv.index('-ewin')
                assert argv[argv.index('-ewin') + 1] == '5.0'
                Path(log).write_text('CREST terminated normally.\n', encoding='utf-8')
                (cwd / 'crest_conformers.xyz').write_text(nf.xyz_text(geom, '-40.0'), encoding='utf-8')
            elif '-mdopt' in argv:
                Path(log).write_text('CREST terminated normally.\n', encoding='utf-8')
                (cwd / 'crest_ensemble.xyz').write_bytes((cwd / 'input.xyz').read_bytes())
        elif argv[0].endswith('isostat'):
            (cwd / 'cluster.xyz').write_bytes((cwd / 'stereo_checked.xyz').read_bytes())

    monkeypatch.setattr(sp, 'command', fake_cmd)
    monkeypatch.setenv('PBS_JOBID', 'unit-test')
    final = sp.sample(pdb, cfg, work)
    assert final.is_file()
    summary = json.loads((work / 'sampling.json').read_text(encoding='utf-8'))
    assert summary['sampling_engine'] == 'crest_gff_gfn2'
    assert summary['effective_engine'] == 'crest_gfn2_quick'
    assert summary['fallback_used'] is True
    assert summary['fallback_reason']
    assert summary['molecule_profile']['ewin'] == 5.0
    assert summary['molecule_profile']['quick'] is True
    assert summary['crest_imtd_options']['crest_gfn2'] == {'ewin': 5.0, 'quick': True}
    assert any(stage == 'crest_gfn2' for stage, _ in calls)


def test_direct_crest_gfn2_quick_with_and_without_openconf(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg['sampling_engine'] = 'crest_gfn2_quick'
    cfg['sampling_solvation'] = 'none'
    cfg['sampling_ewin'] = 7.25
    pdb = tmp_path / 'but2ol.pdb'
    _, geom = _pdb_from_smiles('CC[C@H](O)C', pdb)
    oc_geom = copy.deepcopy(geom)
    oc_geom[0][1] += 0.015

    # Case 1: OpenConf enabled -> OpenConf refined with GFN2 -mdopt and merged
    work1 = tmp_path / 's1'
    stages1 = []

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        stages1.append((cwd.name, argv))
        Path(log).write_text('ok\n', encoding='utf-8')
        if argv[0] == cfg['software']['obabel']:
            if str(argv[-1]).endswith('input.xyz'):
                (cwd / 'input.xyz').write_text(nf.xyz_text(geom, 'start'), encoding='utf-8')
            else:
                (cwd / 'molecule.mol2').write_text('mock', encoding='utf-8')
        elif argv[0] == cfg['software']['crest']:
            assert '--alpb' not in argv
            Path(log).write_text('CREST terminated normally.\n', encoding='utf-8')
            if '-mdopt' in argv:
                assert '--screen' not in argv
                (cwd / 'crest_ensemble.xyz').write_text(nf.xyz_text(oc_geom, '-39.999'), encoding='utf-8')
            else:
                assert argv.index('--quick') < argv.index('-ewin')
                assert argv[argv.index('-ewin') + 1] == '7.25'
                (cwd / 'crest_conformers.xyz').write_text(nf.xyz_text(geom, '-40.000'), encoding='utf-8')
        elif argv[0].endswith('isostat'):
            (cwd / 'cluster.xyz').write_bytes((cwd / 'stereo_checked.xyz').read_bytes())

    monkeypatch.setattr(sp, 'command', fake_cmd)
    monkeypatch.setattr(
        sp, 'openconf_candidates',
        lambda s, m, g, c, w: ([('source=OpenConf conf_id=0', oc_geom)], {'enabled': True, 'status': 'ok', 'generated': 1, 'accepted': 1}),
    )
    monkeypatch.setenv('PBS_JOBID', 'unit-test')
    final1 = sp.sample(pdb, cfg, work1)
    assert len(nf.xyz_read(final1)) == 2
    assert any(st == 'gfn2_openconf' for st, _ in stages1)
    summary1 = json.loads((work1 / 'sampling.json').read_text(encoding='utf-8'))
    assert summary1['alpb_solvent'] is None
    assert summary1['molecule_profile']['ewin'] == 7.25
    assert summary1['molecule_profile']['quick'] is True
    assert summary1['crest_imtd_options'] == {'crest_gfn2': {'ewin': 7.25, 'quick': True}}
    assert summary1['source_summary']['initial_pool_sources'] == {'CREST-GFN2': 1, 'OpenConf': 1}

    # Case 2: OpenConf disabled -> pure CREST
    real_openconf = sp.openconf_candidates
    monkeypatch.undo()
    monkeypatch.setattr(sp, 'command', fake_cmd)
    monkeypatch.setenv('PBS_JOBID', 'unit-test')
    assert sp.openconf_candidates is real_openconf or callable(sp.openconf_candidates)
    cfg_pure = copy.deepcopy(cfg)
    cfg_pure['openconf']['enabled'] = False
    work2 = tmp_path / 's2'
    stages1.clear()
    final2 = sp.sample(pdb, cfg_pure, work2)
    assert len(nf.xyz_read(final2)) == 1
    assert not any(st == 'gfn2_openconf' for st, _ in stages1)
    summary2 = json.loads((work2 / 'sampling.json').read_text(encoding='utf-8'))
    assert summary2['source_summary']['openconf']['status'] == 'disabled'


def test_openconf_candidates_graceful_fallback_and_si_skip(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg['openconf'] = {'enabled': True, 'max_out': 10, 'random_seed': 123, 'preset': 'ensemble'}
    work = tmp_path / 'sampling'
    work.mkdir()
    source = tmp_path / 'missing_or_bad.mol2'
    source.write_text('not a molecule', encoding='utf-8')
    geom = _minimal_geom()[:2]

    monkeypatch.setitem(sys.modules, 'openconf', None)
    blocks, report = sp.openconf_candidates(source, None, geom, cfg, work)
    assert blocks == []
    assert report['status'] == 'fallback_to_crest'
    assert report['warning']

    # Silicon-bearing molecule skips OpenConf safely instead of crashing FreeSASA
    si_pdb = tmp_path / 'silane.pdb'
    _, si_geom = _pdb_from_smiles('CC[Si](C)(C)C', si_pdb, seed=7)
    work_si = tmp_path / 'sampling_si'
    work_si.mkdir()
    blocks_si, report_si = sp.openconf_candidates(si_pdb, None, si_geom, cfg, work_si)
    assert blocks_si == []
    assert report_si['status'] == 'skipped_unclassifiable_elements'
    assert 'Si' in report_si['warning']


def test_openconf_real_generation_when_installed(tmp_path):
    pytest.importorskip('openconf')
    pdb = tmp_path / 'but2ol.pdb'
    _, geom = _pdb_from_smiles('CC[C@H](O)C', pdb)
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    cfg['openconf'] = {'enabled': True, 'max_out': 10, 'random_seed': 64281, 'preset': 'ensemble'}
    work = tmp_path / 'sampling'
    work.mkdir()
    blocks, report = sp.openconf_candidates(pdb, None, geom, cfg, work)
    assert report['status'] == 'ok'
    assert report['generated'] > 0
    assert report['accepted'] > 0
    assert all(c.startswith('source=OpenConf ') for c, _ in blocks)


def test_four_tier_budgets():
    assert po.BUDGET_PROFILES == {
        'ultra_rigid': {'max_conformers': 6, 'gfn2_energy_window_kcal': 4.0},
        'rigid': {'max_conformers': 10, 'gfn2_energy_window_kcal': 5.0},
        'flexible': {'max_conformers': 15, 'gfn2_energy_window_kcal': 5.0},
        'very_flexible': {'max_conformers': 25, 'gfn2_energy_window_kcal': 6.0},
    }
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text(encoding='utf-8'))
    for tier in (*po.BUDGET_PROFILES, 'custom'):
        nf.validate_config(dict(cfg, budget_profile=tier))


@pytest.fixture
def studio_workflow(tmp_path, monkeypatch):
    import cluster_config as cc
    import project_console as pc

    template = tmp_path / 'template'
    shutil.copytree(pc.ROOT, template, ignore=shutil.ignore_patterns(
        '.git', '__pycache__', '.pytest_cache', 'pytest-cache-files-*', 'scratch',
        'confonmr-resources', '*.tar.gz', 'upstream'))
    site = json.loads((template / 'config/cluster.example.json').read_text(encoding='utf-8'))
    bundle = tmp_path / 'bundle'
    site.update(python=sys.executable, projects_root=str(tmp_path), scratch_root=str(tmp_path / 'scratch'),
                resource_bundle=str(bundle), gaussian_profile='', path_prepend=[])
    site['software'] = {name: str(tmp_path / 'software' / name) for name in cc.SOFTWARE}
    site['scheduler']['queue'] = 'test_only'
    config = template / 'config/cluster.json'
    config.write_text(json.dumps(site), encoding='utf-8')
    for name in (*cc.EXTERNAL_RESOURCES, *('upstream/'+name for name in cc.EXTERNAL_WORKBOOKS)):
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'local preparation fixture')
    monkeypatch.setattr(pc, 'ROOT', template)
    monkeypatch.setattr(pc, 'load_site', lambda: cc.load_site(config))
    return template


STUDIO_PDB = 'ATOM      1  C1  MOL     1       0.000   0.000   0.000  1.00  0.00           C\nEND\n'


def test_studio_prepare_and_export_cli_restore_same_project(tmp_path, studio_workflow):
    rows = [{'signal': 'C1', 'nucleus': 'C', 'ppm': 47.5}]
    options = {
        'calibration': 'official',
        'solvent': 'dichloromethane', 'charge': -1, 'multiplicity': 2,
        'budget_profile': 'ultra_rigid', 'cap': 8, 'gfn2_energy_window_kcal': 4.5,
        'sampling_engine': 'crest_gfn2_quick', 'sampling_solvation': 'none',
        'openconf_enabled': False, 'opt_engine': 'orca_r2scan3c', 'opt_solvation': 'cpcm',
        'nmr_profile': 'pcm_g16', 'clustering_profile': 'gfn_coarse',
        'modules': {'coupling': True, 'ann_pra': True, 'spectra': False, 'ecd_states': 42, 'ecd_methods': ['02']},
        'module_analysis': {'top_n': 3, 'spectrum_field_mhz': 700.0},
    }
    payload = {
        **options, 'experiment_rows': rows,
        'candidates': [{'id': 'generated_A', 'pdb_text': STUDIO_PDB},
                       {'id': 'custom_B', 'pdb_text': STUDIO_PDB.replace('0.000', '1.000', 1)}],
    }
    direct = tmp_path / '实验直接建项'
    prepared = web_studio.api_prepare(dict(payload, directory=str(direct), mode='prepare'))
    assert Path(prepared['job_json']) == direct / 'job.json'
    assert all(Path(path).is_file() for path in prepared['inputs'])

    result = web_studio.api_prepare(dict(payload, directory=str(tmp_path / '导 出'), mode='export'))
    command = shlex.split(result['command'])
    assert command[:2] == ['bash', '00_new_project.sh'] and command[3] == '--from-export'
    imported = Path(command[2])
    exported = Path(command[4])
    export_data = json.loads(exported.read_text(encoding='utf-8'))
    assert (export_data['format'], export_data['version']) == ('confonmr_studio_export', 1)
    assert export_data['experiment'] == {'input': 'experiment.csv', 'rows': rows}
    for key, value in options.items():
        if isinstance(value, dict):
            assert {field: export_data[key][field] for field in value} == value
        else:
            assert export_data[key] == value

    subprocess.run([sys.executable, str(studio_workflow / 'project_console.py'),
                    'prepare', *command[2:]], check=True, capture_output=True, text=True, encoding='utf-8',
                   env=dict(os.environ, PYTHONUTF8='1'))
    cfg = json.loads((imported / 'job.json').read_text(encoding='utf-8'))
    assert cfg == json.loads((direct / 'job.json').read_text(encoding='utf-8'))
    assert cfg['candidates'] == export_data['candidates']
    assert cfg['budget_profile'] == 'custom' and cfg['max_conformers'] == 8
    assert cfg['gfn2_energy_window_kcal'] == 4.5
    assert cfg['openconf']['enabled'] is False
    for key in options.keys() & cfg.keys() - {'budget_profile', 'modules', 'module_analysis'}:
        assert cfg[key] == options[key]
    assert all(cfg['modules'][key] == value for key, value in options['modules'].items())
    assert all(cfg['module_analysis'][key] == value for key, value in options['module_analysis'].items())
    for name in ('project.ini', 'experiment.csv', *(item['input'] for item in cfg['candidates'])):
        assert (direct / name).read_bytes() == (imported / name).read_bytes()
    assert (direct / 'experiment.csv').read_text(encoding='utf-8').splitlines() == [
        'signal,nucleus,ppm', 'C1,C,47.5']


def test_studio_prepare_cleans_project_after_failure(tmp_path, studio_workflow):
    directory = tmp_path / 'incomplete'
    with pytest.raises(ValueError, match='无效构象预算档位'):
        web_studio.api_prepare({
            'directory': str(directory), 'mode': 'prepare', 'budget_profile': 'bad',
            'candidates': [{'id': 'A', 'pdb_text': STUDIO_PDB}],
        })
    assert not directory.exists()


@pytest.mark.parametrize('field,value', [
    ('calibration', 'typo'), ('cap', -1), ('cap', '1.5'), ('cap', 1.25), ('cap', True),
    ('gfn2_energy_window_kcal', '-1'), ('gfn2_energy_window_kcal', 0),
    ('gfn2_energy_window_kcal', 'NaN'), ('gfn2_energy_window_kcal', 'inf'),
    ('modules', {'ecd_states': True}), ('module_analysis', {'spectrum_field_mhz': '500'}),
])
def test_studio_rejects_invalid_budget_or_module_types(tmp_path, field, value):
    target = tmp_path/'export'
    with pytest.raises(ValueError):
        web_studio.api_prepare({
            'directory': str(target), 'candidates': [{'id': 'A', 'pdb_text': STUDIO_PDB}], field: value,
        })
    assert not target.exists()


def test_studio_preserves_unlimited_cap_and_typed_module_values(tmp_path):
    config = web_studio.api_prepare({
        'directory': str(tmp_path/'export'), 'candidates': [{'id': 'A', 'pdb_text': STUDIO_PDB}],
        'cap': '0', 'gfn2_energy_window_kcal': '4.25', 'opt_engine': 'gaussian', 'multiplicity': '2',
        'modules': {'base': 'conformers', 'conformer_weight': 'gfn2_energy', 'ecd_states': 41},
        'module_analysis': {'top_n': 5, 'spectrum_field_mhz': 700.0},
    })
    assert config['calibration'] == 'b97_3c_stx150'
    assert config['cap'] == 0 and config['gfn2_energy_window_kcal'] == 4.25 and config['multiplicity'] == 2
    assert config['modules']['base'] == 'conformers' and config['modules']['conformer_weight'] == 'gfn2_energy'
    assert config['modules']['ecd_states'] == 41
    assert config['module_analysis']['top_n'] == 5 and config['module_analysis']['spectrum_field_mhz'] == 700.0
