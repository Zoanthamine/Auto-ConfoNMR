"""Unit tests for V4 Step 0 sampling upgrades: xTB charges, MD merge, OpenConf, RDKit filter, and GROMACS flags."""
import copy
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

import cluster_config as cc
import nmrflow as nf
import sampling as sp


def _butan2ol_pdb(path):
    """Build a verified 3D (2R)-butan-2-ol PDB using RDKit if available."""
    rdkit = pytest.importorskip('rdkit')
    from rdkit import Chem
    from rdkit.Chem import AllChem
    mol = Chem.AddHs(Chem.MolFromSmiles('CC[C@H](O)C'))
    params = AllChem.ETKDGv3()
    params.randomSeed = 42
    assert AllChem.EmbedMolecule(mol, params) == 0
    AllChem.MMFFOptimizeMolecule(mol)
    Chem.MolToPDBFile(mol, str(path))
    return mol


def test_xtb_charges_writes_chg_and_rejects_mismatch(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg['sampling_charge'] = 'xtb'
    cfg['software']['xtb'] = '/opt/xtb'
    work = tmp_path / 'sampling'
    work.mkdir()
    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.0, 0.0, 0.0], ['H', 0.0, 1.0, 0.0], ['H', 0.0, 0.0, 1.0]]
    (work / 'input.xyz').write_text(nf.xyz_text(geom, 'start'), encoding='utf-8')
    mol2 = work / 'molecule.mol2'
    mol2.write_text('mock', encoding='utf-8')

    seen = []

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        seen.append(([str(x) for x in argv], dict(env or {})))
        Path(log).write_text('normal termination of xtb\n', encoding='utf-8')
        (Path(cwd) / 'charges').write_text(' -0.300000\n  0.100000\n  0.100000\n  0.100000\n', encoding='utf-8')

    monkeypatch.setattr(sp, 'command', fake_cmd)
    out_geom = sp.xtb_charges(mol2, cfg, work)
    assert len(out_geom) == 4
    assert seen[0][0][0] == '/opt/xtb'
    assert '--gfn' in seen[0][0] and '2' in seen[0][0]
    assert seen[0][1]['OMP_NUM_THREADS'] == '4'
    chg_lines = (work / 'molecule.chg').read_text(encoding='utf-8').splitlines()
    assert len(chg_lines) == 4
    meta = json.loads((work / 'xtb_charges.json').read_text(encoding='utf-8'))
    assert abs(meta['total_charge']) < 1e-6

    # Reject non-conserving charge output.
    work2 = tmp_path / 'sampling_bad'
    work2.mkdir()
    (work2 / 'input.xyz').write_text(nf.xyz_text(geom, 'start'), encoding='utf-8')

    def bad_cmd(argv, cwd, log, env=None, stdin=None):
        Path(log).write_text('ok\n', encoding='utf-8')
        (Path(cwd) / 'charges').write_text('0.5\n0.5\n0.5\n0.5\n', encoding='utf-8')

    monkeypatch.setattr(sp, 'command', bad_cmd)
    with pytest.raises(ValueError, match='total charge mismatch'):
        sp.xtb_charges(mol2, cfg, work2)


def test_rdkit_chemistry_filter_catches_bond_break_and_stereo_inversion(tmp_path):
    pdb = tmp_path / 'but2ol.pdb'
    mol = _butan2ol_pdb(pdb)
    conf = mol.GetConformer()
    geom = [[a.GetSymbol(), float(conf.GetAtomPosition(i).x), float(conf.GetAtomPosition(i).y), float(conf.GetAtomPosition(i).z)]
            for i, a in enumerate(mol.GetAtoms())]
    ref_info = sp._load_rdkit_ref_mol(pdb, None, geom)
    assert ref_info is not None

    mirrored = [[sym, -x, y, z] for sym, x, y, z in geom]
    broken = copy.deepcopy(geom)
    broken[-1][1] += 3.5

    kept, rejected = sp.filter_rdkit_chemistry([('good', geom), ('mirror', mirrored), ('broken', broken)], ref_info)
    assert [c for c, _ in kept] == ['good']
    assert len(rejected) == 2
    reasons = {r['block']: r['reason'] for r in rejected}
    assert reasons[2] == 'stereochemistry_changed'
    assert reasons[3] == 'connectivity_changed'


def test_rdkit_chemistry_filter_catches_ez_double_bond_flip(tmp_path):
    pytest.importorskip('rdkit')
    from rdkit import Chem
    from rdkit.Chem import AllChem

    def make_geom(smiles):
        m = Chem.AddHs(Chem.MolFromSmiles(smiles))
        params = AllChem.ETKDGv3()
        params.randomSeed = 11
        assert AllChem.EmbedMolecule(m, params) == 0
        AllChem.MMFFOptimizeMolecule(m)
        return m, [[a.GetSymbol(), float(m.GetConformer().GetAtomPosition(i).x),
                    float(m.GetConformer().GetAtomPosition(i).y),
                    float(m.GetConformer().GetAtomPosition(i).z)] for i, a in enumerate(m.GetAtoms())]

    e_mol, e_geom = make_geom('F/C=C/F')
    z_mol, z_geom = make_geom('F/C=C\\F')
    assert [a[0] for a in e_geom] == [a[0] for a in z_geom]
    pdb = tmp_path / 'e_difluoroethene.pdb'
    Chem.MolToPDBFile(e_mol, str(pdb))
    ref_info = sp._load_rdkit_ref_mol(pdb, None, e_geom)
    kept, rejected = sp.filter_rdkit_chemistry([('E', e_geom), ('Z', z_geom)], ref_info)
    assert [c for c, _ in kept] == ['E']
    assert rejected[0]['reason'] == 'stereochemistry_changed'


def test_openconf_candidates_graceful_fallback(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg['openconf'] = {'enabled': True, 'max_out': 10, 'random_seed': 123, 'preset': 'ensemble'}
    work = tmp_path / 'sampling'
    work.mkdir()
    source = tmp_path / 'missing_or_bad.mol2'
    source.write_text('not a molecule', encoding='utf-8')
    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.0, 0.0, 0.0]]

    # Force an import or runtime failure inside openconf_candidates to verify fallback.
    monkeypatch.setitem(sys.modules, 'openconf', None)
    blocks, report = sp.openconf_candidates(source, None, geom, cfg, work)
    assert blocks == []
    assert report['status'] == 'fallback_to_md'
    assert report['warning']
    saved = json.loads((work / 'openconf_report.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'fallback_to_md'


def test_openconf_real_generation_when_installed(tmp_path):
    pytest.importorskip('openconf')
    pdb = tmp_path / 'but2ol.pdb'
    mol = _butan2ol_pdb(pdb)
    conf = mol.GetConformer()
    geom = [[a.GetSymbol(), float(conf.GetAtomPosition(i).x), float(conf.GetAtomPosition(i).y), float(conf.GetAtomPosition(i).z)]
            for i, a in enumerate(mol.GetAtoms())]
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg['openconf'] = {'enabled': True, 'max_out': 10, 'random_seed': 64281, 'preset': 'ensemble'}
    work = tmp_path / 'sampling'
    work.mkdir()
    blocks, report = sp.openconf_candidates(pdb, None, geom, cfg, work)
    assert report['status'] == 'ok'
    assert report['generated'] > 0
    assert report['accepted'] > 0
    assert all(c.startswith('source=OpenConf ') for c, _ in blocks)
    assert (work / 'openconf_candidates.xyz').is_file()


def test_merge_md_trajectories_xtb_and_gmx_flags(tmp_path, monkeypatch):
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg['sampling_charge'] = 'xtb'
    cfg['merge_md_trajectories'] = True
    cfg['gmx_thread_mode'] = 'mpi'
    cfg['openconf'] = {'enabled': True, 'max_out': 5, 'random_seed': 7, 'preset': 'ensemble'}
    cfg['software']['xtb'] = '/opt/xtb'
    nf.validate_config(cfg)

    geom = [['C', 0.0, 0.0, 0.0], ['H', 1.0, 0.0, 0.0], ['H', 0.0, 1.0, 0.0], ['H', 0.0, 0.0, 1.0]]
    source = tmp_path / 'mol.mol2'
    source.write_text('mock', encoding='utf-8')
    work = tmp_path / 'sampling'
    mdrun_calls = []

    def fake_cmd(argv, cwd, log, env=None, stdin=None):
        argv = [str(x) for x in argv]
        cwd = Path(cwd)
        Path(log).write_text('ok\n', encoding='utf-8')
        if argv[0] == cfg['software']['obabel']:
            if str(argv[-1]).endswith('input.xyz'):
                (cwd / 'input.xyz').write_text(nf.xyz_text(geom, 'start'), encoding='utf-8')
            else:
                (cwd / 'molecule.mol2').write_text('mock', encoding='utf-8')
        elif argv[0] == '/opt/xtb':
            (cwd / 'charges').write_text('-0.3\n0.1\n0.1\n0.1\n', encoding='utf-8')
        elif argv[0].endswith('sobtop'):
            for name in ('molecule.top', 'molecule.itp', 'molecule.gro'):
                (cwd / name).write_text('mock', encoding='utf-8')
        elif argv[0] == 'gmx' and argv[1] == 'mdrun':
            mdrun_calls.append(argv)
            prefix = argv[argv.index('-deffnm') + 1]
            (cwd / (prefix + '.log')).write_text('Finished mdrun\n', encoding='utf-8')
            (cwd / (prefix + '.gro')).write_text('mock\n4\n' + '\n'.join(
                '    1MOL     {}{}    {}   0.000   0.000   0.000'.format(a[0], i, i) for i, a in enumerate(geom, 1)) + '\n1 1 1\n', encoding='utf-8')
        elif argv[0] == 'gmx' and argv[1] == 'check':
            Path(log).write_text('Last frame 2000 time 200.0\n', encoding='utf-8')
        elif argv[0] == cfg['software']['vmd']:
            tcl_name = argv[argv.index('-e') + 1]
            prefix = tcl_name.split('_')[0]
            (cwd / (prefix + '_trajectory.xyz')).write_text(nf.xyz_text(geom, '-30.0'), encoding='utf-8')
        elif argv[0] == cfg['software']['crest']:
            Path(log).write_text('CREST terminated normally.\n', encoding='utf-8')
            in_blocks = nf.xyz_read(cwd / argv[2])
            (cwd / 'crest_ensemble.xyz').write_text(
                ''.join(nf.xyz_text(g, '-40.0') for _, g in in_blocks), encoding='utf-8')
        elif argv[0].endswith('isostat'):
            (cwd / 'cluster.xyz').write_bytes((cwd / argv[1]).read_bytes())

    oc_geom = [['C', 0.01, 0.0, 0.0], ['H', 1.0, 0.0, 0.0], ['H', 0.0, 1.0, 0.0], ['H', 0.0, 0.0, 1.0]]
    with patch.object(sp, 'ROOT', nf.ROOT), \
         patch.object(sp, 'command', side_effect=fake_cmd), \
         patch.object(sp, 'openconf_candidates', return_value=([('source=OpenConf conf_id=0', oc_geom)], {'enabled': True, 'status': 'ok', 'generated': 1, 'accepted': 1})), \
         patch.dict(os.environ, {'PBS_JOBID': 'unit-test'}):
        final = sp.sample(source, cfg, work)
    assert final.is_file()
    assert len(mdrun_calls) == 3
    for argv in mdrun_calls:
        assert '-nt' not in argv
        assert '-ntmpi' not in argv
        assert '-ntomp' in argv
    summary = json.loads((work / 'sampling.json').read_text(encoding='utf-8'))
    assert summary['selected_trajectory'] == 'merged:md01,md02,md03'
    assert summary['source_summary']['sampling_charge'] == 'xtb'
    assert summary['source_summary']['initial_pool_sources'] == {'GROMACS': 3, 'OpenConf': 1}
    assert summary['source_summary']['gfn2_final_count'] == 4
    assert summary['source_summary']['gfn2_nearest_sources'] == {'GROMACS': 3, 'OpenConf': 1}


def test_cluster_config_allows_optional_xtb(tmp_path):
    site = json.loads((cc.ROOT / 'config/cluster.example.json').read_text())
    for key in ('projects_root', 'scratch_root', 'resource_bundle'):
        site[key] = str(tmp_path / key)
    site['python'] = sys.executable
    site['gaussian_profile'] = ''
    site['scheduler']['queue'] = 'q'
    site['software'] = {k: str(tmp_path / 'sw' / k) for k in cc.SOFTWARE}
    site['software']['xtb'] = str(tmp_path / 'sw' / 'xtb')
    path = tmp_path / 'site.json'
    path.write_text(json.dumps(site), encoding='utf-8')
    loaded = cc.load_site(path)
    assert loaded['software']['xtb'] == site['software']['xtb']
    assert str(Path(site['software']['xtb']).parent) in cc.runtime_text(loaded)


def test_openconf_skips_elements_freesasa_cannot_classify(tmp_path):
    """A silicon-bearing molecule must degrade to MD frames instead of segfaulting."""
    pytest.importorskip('rdkit')
    from rdkit import Chem
    from rdkit.Chem import AllChem
    mol = Chem.AddHs(Chem.MolFromSmiles('CC[Si](C)(C)C'))
    assert AllChem.EmbedMolecule(mol, randomSeed=7) == 0
    pdb = tmp_path / 'silane.pdb'
    Chem.MolToPDBFile(mol, str(pdb))
    conf = mol.GetConformer()
    geom = [[a.GetSymbol(), float(conf.GetAtomPosition(i).x),
             float(conf.GetAtomPosition(i).y), float(conf.GetAtomPosition(i).z)]
            for i, a in enumerate(mol.GetAtoms())]
    cfg = json.loads((nf.ROOT / 'job.example.json').read_text())
    cfg['openconf'] = {'enabled': True, 'max_out': 10, 'random_seed': 64281, 'preset': 'ensemble'}
    work = tmp_path / 'sampling'
    work.mkdir()

    blocks, report = sp.openconf_candidates(pdb, None, geom, cfg, work)

    assert blocks == []
    assert report['status'] == 'skipped_unclassifiable_elements'
    assert 'Si' in report['warning']
    saved = json.loads((work / 'openconf_report.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'skipped_unclassifiable_elements'
