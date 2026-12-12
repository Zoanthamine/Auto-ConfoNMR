"""V4.0 Stage 1: SELF-02 symmetry merging, assignment-free comparison, batches, LIT-02."""
import configparser
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import module_options as mo
import nmr_assignment as na
import nmrflow as nf
import postprocess as pp
import project_console as pc

from rdkit import Chem
from rdkit.Chem import AllChem


def geometry(smiles, seed=0xC0FFEE):
    """Explicit-hydrogen 3D geometry from a SMILES string."""
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(mol, randomSeed=seed) == 0
    AllChem.MMFFOptimizeMolecule(mol, maxIters=500)
    conf = mol.GetConformer()
    return [[atom.GetSymbol(), *(conf.GetAtomPosition(atom.GetIdx()))] for atom in mol.GetAtoms()]


def sym(geom, smiles=None):
    return na.detect_symmetry_groups(geom)


def groups_of(result, element, size):
    return [g['atoms'] for g in result if g['element'] == element and len(g['atoms']) == size]


class SymmetryGroupTests(unittest.TestCase):
    def test_tert_butyl_and_tms_merge_even_with_chirality(self):
        tbu = sym(geometry('CC(C)(C)OC(=O)[C@H](C)O'))
        self.assertEqual(len(groups_of(tbu, 'C', 3)), 1, 'tert-butyl methyl carbons were not merged')
        self.assertEqual([g['reason'] for g in tbu if g['element'] == 'C' and len(g['atoms']) == 3], ['tbu_methyl'])
        self.assertIn(9, [len(g['atoms']) for g in tbu if g['element'] == 'H' and g['reason'] == 'tbu_methyl'])

        tms = sym(geometry('C[Si](C)(C)O[C@H](C)CC'))
        merged = [g for g in tms if g['reason'] == 'tms_methyl' and g['element'] == 'C']
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]['atoms']), 3)
        self.assertEqual(merged[0]['element'], 'C')

    def test_chiral_neighbours_are_not_merged(self):
        result = sym(geometry('CC(C)[C@H](C)OC'))
        carbons = [g for g in result if g['element'] == 'C']
        self.assertTrue(all(g['reason'] == 'methyl_3H' for g in carbons))
        self.assertFalse([g for g in carbons if len(g['atoms']) == 2], 'isopropyl methyls merged next to a stereocentre')

        dimethyl_silyl = sym(geometry('C[Si](C)(C)O[C@H](C)CC'))
        self.assertFalse([g for g in dimethyl_silyl if g['reason'] in ('tms_methyl', 'achiral_symmetry') and g['element'] == 'C' and len(g['atoms']) == 2],
                         'SiMe2 carbons merged despite the stereocentre')

        alcohol = sym(geometry('CC[C@H](C)O'))
        self.assertFalse([g for g in alcohol if g['element'] == 'H' and len(g['atoms']) == 2],
                         'diastereotopic CH2 protons merged next to a stereocentre')
        self.assertTrue([g for g in alcohol if g['element'] == 'H' and len(g['atoms']) == 3])

    def test_achiral_ring_flip_and_methyl_merge(self):
        toluene = sym(geometry('Cc1ccccc1'))
        carbons = [g for g in toluene if g['element'] == 'C' and len(g['atoms']) == 2]
        self.assertEqual(len(carbons), 2, 'toluene ortho/meta CH pairs were not merged')
        self.assertTrue(all(g['reason'] == 'aryl_flip' for g in carbons))
        hydrogens = [g for g in toluene if g['element'] == 'H' and g['reason'] == 'aryl_flip']
        self.assertEqual(len(hydrogens), 2)
        self.assertEqual(len(groups_of(toluene, 'H', 3)), 1)

        xylene = sym(geometry('Cc1ccc(C)cc1'))
        self.assertEqual(sorted(len(g['atoms']) for g in xylene if g['element'] == 'H' and g['reason'] == 'aryl_flip'),
                         [4], 'para-xylene carries four equivalent aromatic protons')
        self.assertEqual(len(groups_of(xylene, 'H', 3)), 2)

    def test_classification_uses_calibration_vocabulary(self):
        classes = na.classify_atoms(geometry('C[Si](C)(C)OC(=O)c1ccccc1'))
        types = {row['carbon_type'] for row in classes.values() if row['element'] == 'C'}
        self.assertIn('sp3-CH3', types)
        self.assertIn('sp2-CH', types)
        self.assertTrue(types <= {'sp3-CH3', 'sp3-CH2/CH/C', 'sp2-CH2', 'sp2-CH', 'sp2-C', 'C=O',
                                  'X-C=O', 'COOH', 'sp-CH', 'sp-C'})
        params = json.loads((nf.ROOT/'calibration.json').read_text(encoding='utf-8'))
        self.assertIn('CDCl3', params['sts'])
        bromo = na.classify_atoms(geometry('CCBr'))
        heavy = {row['heavy_atom'] for row in bromo.values()}
        self.assertTrue(heavy <= {'C-Br', 'C-Cl', 'C-S', 'None'})

    def test_monotonic_match_accepts_fewer_experimental_signals(self):
        calc = [{'shift': 50.0}, {'shift': 40.0}, {'shift': 30.0}]
        self.assertEqual(na.match_sorted_groups([('C1', 49.0)], calc), [0])
        self.assertEqual(na.match_sorted_groups([('C1', 41.0), ('C2', 29.0)], calc), [1, 2])
        with self.assertRaisesRegex(ValueError, '多于计算等价组数'):
            na.match_sorted_groups([('C1', 50.0)]*4, calc)

    def test_ionic_perception_preserves_formal_charge_and_carbon_classes(self):
        for smiles, charge, atom, hybrid in [('CC(=O)[O-]', -1, 2, 'sp2'),
                                            ('C[n+]1ccccc1', 1, 3, 'sp2')]:
            with self.subTest(smiles=smiles):
                geom = geometry(smiles)
                mol = na.rdkit_mol(geom, charge=charge)
                self.assertIsNotNone(mol)
                self.assertEqual(Chem.GetFormalCharge(mol), charge)
                self.assertEqual(na.classify_atoms(geom, charge=charge)[atom]['hybridization'], hybrid)

    def test_auto_assignment_passes_candidate_mol2_to_classifier(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            cfg = {'candidates': [{'id': 'A', 'charge': -1}], 'methods': ['01']}
            geom = geometry('CC(=O)[O-]')
            path = out/'A/sampling/molecule.mol2'
            path.parent.mkdir(parents=True)
            path.write_text('test fixture', encoding='utf-8')
            exp = [{'signal': 'C1', 'nucleus': 'C', 'ppm': '180'}]
            with patch.object(na, 'classify_atoms', wraps=na.classify_atoms) as classify:
                result = pp._auto_assignment(cfg, {'A': {'01': {1: ('C', 165), 2: ('C', 10)}}},
                                             {'A': geom}, exp, out)
                classify.assert_called_once_with(geom, path, -1)
            self.assertEqual(result['rows'][0]['atoms'], '2')


class SelfTwoAnnpraTests(unittest.TestCase):
    def test_equivalent_carbons_collapse_before_sorted_matching(self):
        geom = geometry('CC(C)(C)OC(=O)C')
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            folder = out/'candidate_A'
            folder.mkdir()
            nf.save(folder/'conformers.json', {'records': [{'id': 'c0001', 'geometry': geom}]})
            groups = __import__('ann_pra')._candidate_carbon_equivalents(out, 'candidate_A')
            self.assertTrue(all(isinstance(group, list) for group in groups))
            merged = [sorted(group) for group in groups if len(group) == 3]
            self.assertEqual(len(merged), 1, 'tert-butyl carbons were not collapsed into one equivalent group')


class AutoAssignExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
        self.cfg['modules'] = dict(mo.DEFAULT_MODULES)
        self.cfg['module_analysis'] = dict(mo.DEFAULT_ANALYSIS)
        self.cfg.update(candidates=[{'id': 'candidate_A', 'input': 'A.xyz'},
                                    {'id': 'candidate_B', 'input': 'B.xyz'}],
                        output='raw', auto_assign_unassigned=True,
                        postprocessing=[{'kind': 'dp4plus', 'method': '01',
                                         'parameter_key': 'B3LYP|Gas Phase|6-31G(d)',
                                         'allow_exploratory': True, 'differences': []},
                                        {'kind': 'sts', 'method': '02',
                                         'parameter_key': 'CDCl3',
                                         'allow_exploratory': True, 'differences': []}],
                        methods=['01', '02'])
        self.geom = [['C', 0, 0, 0], ['C', 1.5, 0, 0], ['C', 3.0, 0, 0],
                     ['H', 0, 1, 0], ['H', 0, 0, 1], ['H', 0, -1, 0],
                     ['H', 1.5, 1, 0], ['H', 3, 1, 0]]
        self.out = self.root/'raw'
        self.completed_fixture()
        (self.root/'experiment.csv').write_text('signal,nucleus,ppm\nC1,C,15.2\nC2,C,2.3\nC3,C,-1.2\n'
                                                'H1,H,3.4\nH2,H,2.2\nH3,H,1.1\n', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def completed_fixture(self):
        from test_nmrflow import gaussian
        for candidate in self.cfg['candidates']:
            folder = self.out/candidate['id']
            sampling = folder/'sampling'
            sampling.mkdir(parents=True)
            nf.save(sampling/'atom_map.json', [{'calculation_atom': i, 'input_serial': 10+i, 'element': atom[0]}
                                               for i, atom in enumerate(self.geom, 1)])
            logs = {}
            for method in self.cfg['methods']:
                work = folder/'conformers/c0001'/('nmr'+method)
                work.mkdir(parents=True)
                text = gaussian(self.geom)
                if candidate['id'] == 'candidate_B':
                    text = text.replace('Isotropic = 180.0', 'Isotropic = 179.0')
                log = work/'job.log'
                log.write_text(text, encoding='utf-8')
                inp = log.with_suffix('.gjf')
                inp.write_text('# test NMR input\n', encoding='utf-8')
                nf.save(work/'receipt.json', {'output_sha256': nf.digest(log),
                                              'input_sha256': nf.digest(inp), 'stage': 'nmr'})
                logs[method] = str(log)
            nf.save(folder/'conformers.json', {'candidate': candidate['id'], 'config': self.cfg,
                                               'records': [dict(id='c0001', geometry=self.geom, weight=1,
                                                                gibbs_hartree=-40.0, nmr_weight=1, nmr=logs)],
                                               'nmr_ids': ['c0001'], 'coverage_within_computed_ensemble': 1,
                                               'ensemble_total': 1, 'dft_selected': 1})
            nf.save(folder/'state.json', {'status': 'complete',
                                          'identity': {'config': nf.calculation_config(self.cfg)}})

    def test_auto_assign_runs_comparison_and_marks_mode(self):
        fake = {'probabilities_percent': {'all_combined': {'candidate_A': 88.0, 'candidate_B': 12.0}},
                'details': {}, 'underflow_asymptotic_count': 0}
        with patch.object(pp, 'dp4plus', return_value=fake), \
                patch.object(pp, 'sts', return_value={'candidate_A': {'Prel_percent': 80.0, 'MAE': 1.0},
                                                      'candidate_B': {'Prel_percent': 20.0, 'MAE': 9.0}}), \
                patch.object(pp, 'workbook_exports'):
            pp.export(self.cfg, self.out, self.root, destination=self.root/'result')
        data = json.loads((self.root/'result'/'comparison_results.json').read_text(encoding='utf-8'))
        self.assertEqual(data['assignment_mode'], 'auto_sorted_unassigned')
        self.assertTrue((self.root/'result'/'auto_assignments.csv').is_file())
        self.assertIn('absolute_quality', data)
        self.assertEqual(set(data['statistics']), {'dp4plus_01', 'sts_02'})

    def test_default_off_keeps_raw_exports_status(self):
        self.cfg['auto_assign_unassigned'] = False
        pp.export(self.cfg, self.out, self.root, destination=self.root/'raw_result')
        status = json.loads((self.root/'raw_result'/'comparison_status.json').read_text(encoding='utf-8'))
        self.assertEqual(status['status'], 'raw_exports_complete_assignment_required')
        self.assertFalse((self.root/'raw_result'/'auto_assignments.csv').exists())


class AutoAssignBatchTests(unittest.TestCase):
    """run_batch must survive a project that carries no assignments.csv at all."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
        self.cfg['modules'] = dict(mo.DEFAULT_MODULES)
        self.cfg['module_analysis'] = dict(mo.DEFAULT_ANALYSIS)
        self.cfg.update(candidates=[{'id': 'candidate_A', 'input': 'A.xyz'},
                                    {'id': 'candidate_B', 'input': 'B.xyz'}],
                        output='raw', auto_assign_unassigned=True,
                        postprocessing=[{'kind': 'dp4plus', 'method': '01',
                                         'parameter_key': 'B3LYP|Gas Phase|6-31G(d)',
                                         'allow_exploratory': True, 'differences': []},
                                        {'kind': 'sts', 'method': '02',
                                         'parameter_key': 'CDCl3',
                                         'allow_exploratory': True, 'differences': []}],
                        methods=['01', '02'])
        self.geom = [['C', 0, 0, 0], ['C', 1.5, 0, 0], ['C', 3.0, 0, 0],
                     ['H', 0, 1, 0], ['H', 0, 0, 1], ['H', 0, -1, 0],
                     ['H', 1.5, 1, 0], ['H', 3, 1, 0]]
        self.out = self.root/'raw'
        self.completed_fixture()
        (self.root/'job.json').write_text(json.dumps(self.cfg), encoding='utf-8')
        (self.root/'project.ini').write_text(pc.settings_text(self.cfg), encoding='utf-8')
        (self.root/'experiment_example.csv').write_text(
            'signal,nucleus,ppm\nC1,C,15.2\nC2,C,2.3\nC3,C,-1.2\n'
            'H1,H,3.4\nH2,H,2.2\nH3,H,1.1\n', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def completed_fixture(self):
        from test_nmrflow import gaussian
        manifest = json.loads(json.dumps(self.cfg))
        manifest['output'] = str(self.out)
        for candidate in manifest['candidates']:
            candidate['input'] = str(self.root/candidate['input'])
        for candidate in self.cfg['candidates']:
            folder = self.out/candidate['id']
            sampling = folder/'sampling'
            sampling.mkdir(parents=True)
            nf.save(sampling/'atom_map.json', [{'calculation_atom': i, 'input_serial': 10+i, 'element': atom[0]}
                                               for i, atom in enumerate(self.geom, 1)])
            logs = {}
            for method in self.cfg['methods']:
                work = folder/'conformers/c0001'/('nmr'+method)
                work.mkdir(parents=True)
                text = gaussian(self.geom)
                if candidate['id'] == 'candidate_B':
                    text = text.replace('Isotropic = 180.0', 'Isotropic = 179.0')
                log = work/'job.log'
                log.write_text(text, encoding='utf-8')
                inp = log.with_suffix('.gjf')
                inp.write_text('# test NMR input\n', encoding='utf-8')
                nf.save(work/'receipt.json', {'output_sha256': nf.digest(log),
                                              'input_sha256': nf.digest(inp), 'stage': 'nmr'})
                logs[method] = str(log)
            nf.save(folder/'conformers.json', {'candidate': candidate['id'], 'config': manifest,
                                               'records': [dict(id='c0001', geometry=self.geom, weight=1,
                                                                gibbs_hartree=-40.0, nmr_weight=1, nmr=logs)],
                                               'nmr_ids': ['c0001'], 'coverage_within_computed_ensemble': 1,
                                               'ensemble_total': 1, 'dft_selected': 1})
            nf.save(folder/'state.json', {'status': 'complete',
                                          'identity': {'config': nf.calculation_config(manifest)}})

    def test_run_batch_without_assignments_csv(self):
        import experiment_batch as batch
        fake = {'probabilities_percent': {'all_combined': {'candidate_A': 88.0, 'candidate_B': 12.0}},
                'details': {}, 'underflow_asymptotic_count': 0}
        settings = configparser.ConfigParser(interpolation=None)
        settings.read_string(pc.settings_text(self.cfg))
        with patch.object(pp, 'dp4plus', return_value=fake), \
                patch.object(pp, 'sts', return_value={'candidate_A': {'Prel_percent': 80.0},
                                                      'candidate_B': {'Prel_percent': 20.0}}), \
                patch.object(pp, 'workbook_exports'):
            result = batch.run_batch(self.root, self.cfg, settings)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual([entry['status'] for entry in result['samples']], ['complete'])
        folder = self.root/result['samples'][0]['result']
        data = json.loads((folder/'comparison_results.json').read_text(encoding='utf-8'))
        self.assertEqual(data['assignment_mode'], 'auto_sorted_unassigned')
        self.assertTrue((folder/'auto_assignments.csv').is_file())
        inputs = self.root/result['samples'][0]['inputs']
        self.assertFalse((inputs/'assignments.csv').exists(), 'auto mode must not fabricate assignments.csv')
        self.assertTrue((inputs/'experiment.csv').is_file())


class CandidateSubsetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
        self.cfg['output'] = str(self.root/'raw')
        self.path = self.root/'job.json'
        self.path.write_text(json.dumps(self.cfg), encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, argv):
        with patch.object(sys, 'argv', ['nmrflow.py']+argv):
            nf.main()

    def test_candidate_and_candidates_are_mutually_exclusive(self):
        with self.assertRaisesRegex(ValueError, 'mutually exclusive'):
            self.call(['run', str(self.path), '--candidate', 'candidate_A',
                       '--candidates', 'candidate_A,candidate_B'])

    def test_unknown_and_duplicate_candidates_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Unknown candidate ID'):
            self.call(['run', str(self.path), '--candidates', 'candidate_A,ghost'])
        with self.assertRaisesRegex(ValueError, 'Duplicate candidate ID'):
            self.call(['run', str(self.path), '--candidates', 'candidate_A,candidate_A'])

    def test_batch_locks_are_acquired_in_candidate_id_order(self):
        self.cfg['allow_local_compute'] = True
        nf.save(self.path, self.cfg)
        with patch.object(nf, 'run_candidate') as run, patch.object(nf, 'output_lock') as lock:
            self.call(['run', str(self.path), '--candidates', 'candidate_B:candidate_A'])
        self.assertEqual([call.kwargs['guard_name'] for call in lock.call_args_list],
                         ['.workflow.guard_cand_candidate_A', '.workflow.guard_cand_candidate_B'])
        self.assertEqual({call.args[0]['id'] for call in run.call_args_list}, {'candidate_A', 'candidate_B'})


class SubmitBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
        self.cfg['candidates'] = [{'id': 'c{}'.format(i), 'input': 'c{}.pdb'.format(i)} for i in range(1, 7)]
        self.cfg['output'] = str(self.root/'raw')
        (self.root/'job.json').write_text(json.dumps(self.cfg), encoding='utf-8')
        (self.root/'project.ini').write_text(pc.settings_text(self.cfg), encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_six_candidates_split_into_four_and_two(self):
        calls = []
        def fake_run(command, cwd=None, capture_output=True, text=True):
            calls.append(command)
            class R:
                returncode = 0
                stdout = 'Submitted 1{}.node1.\n'.format(len(calls))
                stderr = ''
            return R()
        with patch.object(pc, 'queue_guard'), patch.object(pc.subprocess, 'run', side_effect=fake_run):
            submitted = pc.submit_once(self.root, batch_size=4)
        self.assertEqual(len(submitted), 2)
        self.assertEqual(submitted[0]['candidates'], ['c1', 'c2', 'c3', 'c4'])
        self.assertEqual(submitted[1]['candidates'], ['c5', 'c6'])
        self.assertEqual(calls[0][-1], 'c1:c2:c3:c4')
        self.assertEqual(calls[1][-1], 'c5:c6')
        rows = json.loads((self.root/'提交记录.json').read_text(encoding='utf-8'))
        self.assertEqual([row['job_id'] for row in rows], ['11.node1', '12.node1'])

    def test_small_project_keeps_single_job_command(self):
        self.cfg['candidates'] = [{'id': 'c1', 'input': 'c1.pdb'}, {'id': 'c2', 'input': 'c2.pdb'}]
        (self.root/'job.json').write_text(json.dumps(self.cfg), encoding='utf-8')
        calls = []
        def fake_run(command, cwd=None, capture_output=True, text=True):
            calls.append(command)
            class R:
                returncode = 0
                stdout = 'Submitted 99.node1.\n'
                stderr = ''
            return R()
        with patch.object(pc, 'queue_guard'), patch.object(pc.subprocess, 'run', side_effect=fake_run):
            pc.submit_once(self.root, batch_size=4)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0]), 3, 'single-batch submissions must not append a subset argument')

    def test_partial_completion_restricts_one_remaining_batch(self):
        for cid in ('c1', 'c2', 'c3', 'c4'):
            state = Path(self.cfg['output'])/cid/'state.json'
            nf.save(state, {'status': 'complete', 'identity': {}})
            nf.save(state.parent/'conformers.json', {})
        path = self.root/'job.json'
        with (patch.object(pc, 'queue_guard'),
              patch.object(pc, 'sync', return_value=(path, self.cfg, None)),
              patch.object(pc.subprocess, 'run', return_value=subprocess.CompletedProcess(
                  [], 0, stdout='Submitted 17.node1.\n', stderr='')) as run):
            submitted = pc.submit_once(self.root, batch_size=4)
        self.assertEqual(submitted, [{'job_id': '17.node1', 'candidates': ['c5', 'c6']}])
        self.assertEqual(run.call_args.args[0][-1], 'c5:c6')

    def test_submit_and_post_check_manifest_existence_and_hash(self):
        cfg = dict(self.cfg, candidates=self.cfg['candidates'][:4])
        out = Path(cfg['output'])
        for cid in ('c1', 'c2', 'c3', 'c4'):
            nf.save(out/cid/'conformers.json', {'records': []})
        for cid in ('c1', 'c2', 'c4'):
            nf.complete_candidate(out/cid, {})
        nf.save(out/'c3/state.json', {'status': 'complete', 'identity': {}})
        (out/'c1/conformers.json').unlink()
        nf.save(out/'c2/conformers.json', {'records': ['changed']})
        path = self.root/'job.json'
        with (patch.object(pc, 'queue_guard'), patch.object(pc, 'sync', return_value=(path, cfg, None)),
              patch.object(pc.subprocess, 'run', return_value=subprocess.CompletedProcess(
                  [], 0, stdout='Submitted 18.node1.\n', stderr='')) as submit):
            pc.submit_once(self.root)
        self.assertEqual(submit.call_args.args[0][-1], 'c1:c2')
        with patch.object(nf, '_export_results') as export:
            with self.assertRaisesRegex(ValueError, 'c1, c2'):
                nf.execute('post', cfg, out, self.root)
            export.assert_not_called()
            for cid in ('c1', 'c2'):
                nf.save(out/cid/'conformers.json', {'records': []})
            nf.execute('post', cfg, out, self.root)
            export.assert_called_once()

    def test_submit_shell_passes_qsub_a_single_variable_per_subset(self):
        shell = shutil.which('bash')
        if shell is None and os.name == 'nt' and (git := shutil.which('git')):
            git_sh = Path(git).parent.parent/'usr/bin/sh.exe'
            if git_sh.is_file():
                shell = str(git_sh)
        if shell is None:
            self.skipTest('Bash required to exercise submit.sh with a local qsub stub')
        script = self.root/'submit.sh'
        shutil.copyfile(nf.ROOT/'submit.sh', script)
        (self.root/'cluster_runtime.sh').write_text(
            """CONFONMR_PYTHON=stub_python
stub_python() {
    if [[ "$1" == */cluster_config.py ]]; then printf '%s\\n' -q test_only; fi
}
qsub() { printf '%s\\n' "$@" > qsub.argv; printf '123.local\\n'; }
if ! command -v sha256sum >/dev/null; then
    sha256sum() {
        "$TEST_PYTHON" -c 'import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())'
    }
fi
""", encoding='utf-8', newline='\n')
        env = dict(os.environ, PATH=os.pathsep.join([str(Path(shell).parent), os.environ['PATH']]),
                   TEST_PYTHON=Path(sys.executable).as_posix())
        for subset in ('c1,c2,c3,c4', 'c1:c2:c3:c4', 'c5:c6'):
            with self.subTest(subset=subset):
                normalized = subset.replace(',', ':')
                tag = 'b_'+hashlib.sha256(normalized.encode('ascii')).hexdigest()[:8]
                subprocess.run([shell, script.name, 'job.json', subset], cwd=self.root, env=env,
                               check=True, capture_output=True, text=True, encoding='utf-8')
                argv = (self.root/'qsub.argv').read_text(encoding='utf-8').splitlines()
                self.assertEqual(argv[argv.index('-v') + 1].split(',')[1:],
                                 ['CANDIDATE_SUBSET='+normalized, 'BATCH_TAG='+tag])
        for invalid in ('c1 c2', 'c1\nc2', 'c1,,c2', 'c1=c2'):
            result = subprocess.run([shell, '-c', 'source ./submit.sh job.json "$INVALID_CANDIDATES"'],
                                    cwd=self.root, env=dict(env, INVALID_CANDIDATES=invalid),
                                    capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('Candidate subset must contain', result.stderr)


class AbsoluteQualityTests(unittest.TestCase):
    def rows(self, offsets=(0.0, 0.0, 0.0), h_offsets=(0.0, 0.0, 0.0)):
        assembled = {'01': {}}
        for cid, bias in (('candidate_A', 0.0), ('candidate_B', 1.0)):
            rows = []
            for i, signal in enumerate(['C1', 'C2', 'C3'], 1):
                exp = 100.0+i+bias+(offsets[i-1] if cid == 'candidate_A' else 0.0)
                rows.append({'candidate': cid, 'signal': signal, 'nucleus': 'C',
                             'shielding': 100.0+i, 'experimental_ppm': exp})
            for i, signal in enumerate(['H1', 'H2', 'H3'], 1):
                exp = 30.0+i+bias+(h_offsets[i-1] if cid == 'candidate_A' else 0.0)
                rows.append({'candidate': cid, 'signal': signal, 'nucleus': 'H',
                             'shielding': 30.0+i, 'experimental_ppm': exp})
            assembled['01'][cid] = rows
        return assembled

    def statistics(self, sts_residuals=(0.0, 0.0, 0.0)):
        return {'dp4plus_01': {'status': 'exploratory_custom_protocol',
                               'result': {'probabilities_percent': {'all_combined': {'candidate_A': 99.0,
                                                                                    'candidate_B': 1.0}}}},
                'sts_01': {'status': 'exploratory_custom_protocol',
                           'result': {'candidate_A': {'Prel_percent': 97.0, 'calibrated_residuals': [
                               {'signal': 'C'+str(i), 'residual_ppm': residual}
                               for i, residual in enumerate(sts_residuals, 1)]},
                                      'candidate_B': {'Prel_percent': 3.0}}}}

    def cfg(self):
        return {'postprocessing': [{'kind': 'dp4plus', 'method': '01'}, {'kind': 'sts', 'method': '01'}]}

    def test_consistent_fit_does_not_trigger(self):
        quality = pp.evaluate_absolute_quality(self.cfg(), self.rows(), self.statistics(), {})
        self.assertFalse(quality['candidate_set_suspect'])
        self.assertFalse(quality['warnings'])
        self.assertEqual(quality['branches']['dp4plus_01']['winner'], 'candidate_A')

    def test_winner_bias_triggers_red_line(self):
        quality = pp.evaluate_absolute_quality(
            self.cfg(), self.rows(offsets=(0.0, -4.0, 8.0), h_offsets=(0.0, -0.5, 0.9)),
            self.statistics((0.0, -4.0, 8.0)), {})
        self.assertTrue(quality['candidate_set_suspect'])
        self.assertTrue(any(w.startswith('[绝对红线预警]') for w in quality['warnings']))
        self.assertTrue(quality['branches']['dp4plus_01']['red_line_triggered'])
        self.assertTrue(quality['branches']['sts_01']['suspicious_signals'])

    def test_review_report_lists_red_line(self):
        import experiment_batch as batch
        with tempfile.TemporaryDirectory() as d:
            destination = Path(d)
            result = {'statistics': {}, 'descriptive_fits': {},
                      'absolute_quality': {'candidate_set_suspect': True,
                                           'warnings': ['[绝对红线预警] 测试']}}
            (destination/'comparison_results.json').write_text(json.dumps(result), encoding='utf-8')
            report = {'sample': 'A', 'warnings': [], 'signals': 4}
            batch.review_results(destination, report)
            text = (destination/'数据与结果复核.md').read_text(encoding='utf-8')
            self.assertIn('[绝对红线预警]', text)


if __name__ == '__main__':
    unittest.main()
