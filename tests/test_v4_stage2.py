"""V4.0 Stage 2: stereochemistry enumeration, offline report and web studio."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import diagnostic_report
import protocol_options as po
import stereo_enum
import web_studio


class StereoEnumTests(unittest.TestCase):
    def test_inspect_reports_centres_and_bond_geometry(self):
        data = stereo_enum.inspect_structure('C[C@H](O)[C@@H](C)CC')
        self.assertTrue(data['ok'])
        self.assertEqual(data['formula'], 'C6H14O')
        self.assertEqual([item['index'] for item in data['centers']], [2, 4])
        self.assertEqual([item['cip'] for item in data['centers']], ['S', 'S'])
        self.assertIn('<svg', data['svg'])
        self.assertIn("class='note'", data['svg'])  # 1-based atom numbering notes

    def test_bridgehead_flagging(self):
        data = stereo_enum.inspect_structure('CC1CC2CCC1C2')
        self.assertTrue(any(item['is_bridgehead'] for item in data['centers']))

    def test_enumerate_only_flips_suspect_centres(self):
        data = stereo_enum.enumerate_diastereomers('C[C@H](O)[C@@H](C)CC', [2])
        self.assertEqual(len(data['variants']), 2)
        labels = sorted(item['label'] for item in data['variants'])
        self.assertEqual(labels, ['2R,4S', '2S,4S'])
        for item in data['variants']:
            self.assertIn('CONECT', item['pdb_text'])

    def test_pdb_round_trip_keeps_atom_order(self):
        data = stereo_enum.enumerate_diastereomers('C[C@H](O)[C@@H](C)CC', [2, 4])
        variant = data['variants'][0]
        back = stereo_enum.inspect_structure(variant['pdb_text'], fmt='pdb')
        records = [line for line in variant['pdb_text'].splitlines() if line.startswith(('ATOM', 'HETATM'))]
        self.assertEqual(back['atoms'], len(records))
        self.assertEqual(sorted(back['canonical_smiles']), sorted(variant['smiles']))

    def test_strain_filter_and_variant_cap(self):
        filtered = stereo_enum.enumerate_diastereomers('C[C@H](O)[C@@H](C)CC', [2, 4],
                                                       energy_filter_kcal=-1.0)
        self.assertEqual(filtered['variants'], [])
        self.assertTrue(filtered['filtered_strained'])
        with self.assertRaises(ValueError):
            stereo_enum.enumerate_diastereomers('C[C@H](O)[C@@H](C)CC', [2, 4, 5, 6, 7, 8], max_variants=8)

    def test_parse_nmr_text_does_not_read_cdcl3_as_shift(self):
        text = ('13C NMR (150 MHz, CDCl3) d 172.3, 145.1\n'
                '1H NMR (600 MHz, CDCl3) d 7.21 (d, J = 8.0 Hz, 1H), 1.02 (s, 9H)')
        data = stereo_enum.parse_nmr_text(text)
        self.assertEqual([row['ppm'] for row in data['rows'] if row['nucleus'] == 'C'], [172.3, 145.1])
        protons = [row for row in data['rows'] if row['nucleus'] == 'H']
        self.assertEqual([row['ppm'] for row in protons], [7.21, 1.02])
        self.assertEqual(protons[0]['multiplicity'], 'd')
        self.assertEqual(protons[1]['integration'], 9)
        self.assertTrue(stereo_enum.experiment_csv(data['rows']).startswith('signal,nucleus,ppm\n'))

    def test_parse_nmr_text_rejects_empty(self):
        with self.assertRaises(ValueError):
            stereo_enum.parse_nmr_text('   ')


def _ethanol_geometry():
    from rdkit import Chem
    from rdkit.Chem import AllChem
    mol = Chem.AddHs(Chem.MolFromSmiles('CCO'))
    AllChem.EmbedMolecule(mol, randomSeed=7)
    config = mol.GetConformer()
    lines = [str(mol.GetNumAtoms()), 'ethanol']
    for atom in mol.GetAtoms():
        point = config.GetAtomPosition(atom.GetIdx())
        lines.append('{} {:.6f} {:.6f} {:.6f}'.format(atom.GetSymbol(), point.x, point.y, point.z))
    return '\n'.join(lines)+'\n'


class DiagnosticReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root/'geometries').mkdir()
        (self.root/'geometries'/'candidate_A.xyz').write_text(_ethanol_geometry(), encoding='utf-8')
        (self.root/'comparison_results.json').write_text(json.dumps({
            'assignment_mode': 'auto_sorted_unassigned',
            'statistics': {'dp4plus_01': {'status': 'compatible',
                                          'probabilities_percent': {'all_combined': {'candidate_A': 71.5,
                                                                                     'candidate_B': 28.5}}},
                           'sts_02': {'status': 'compatible',
                                      'result': {'candidate_A': {'Prel_percent': 64.0},
                                                 'candidate_B': {'Prel_percent': 36.0}}}},
            'descriptive_fits': {'01': {'candidate_A': {'C': {'slope': -1.0, 'intercept': 180.0,
                                                              'fitted_MAE': 1.0, 'fitted_RMSE': 1.1},
                                                        'H': {'slope': -1.0, 'intercept': 32.0,
                                                              'fitted_MAE': 0.1, 'fitted_RMSE': 0.1}}}},
            'absolute_quality': {'candidate_set_suspect': True,
                                 'warnings': ['[绝对红线预警] dp4plus_01 的排序第一候选 candidate_A 绝对偏差过大（C_CMAE 9.90 > 2.50）'],
                                 'branches': {'dp4plus_01': {'winner': 'candidate_A', 'C_CMAE': 9.9,
                                                             'C_CMaxErr': 12.0, 'H_CMAE': 0.1,
                                                             'H_CMaxErr': 0.2, 'red_line_triggered': True}}},
            'hala_warnings': [], 'diastereotopic_swaps': {'warnings': [], 'swaps': []}}, ensure_ascii=False),
            encoding='utf-8')
        (self.root/'method01_comparison_input.csv').write_text(
            'signal,nucleus,experimental_ppm,candidate_A\n'
            'C1,C,20.0,165.0\nC2,C,40.0,145.0\nH1,H,3.5,30.5\n', encoding='utf-8')
        (self.root/'assignment_snapshot.csv').write_text(
            'candidate,signal,atoms,nucleus\ncandidate_A,C1,1,C\ncandidate_A,C2,2,C\ncandidate_A,H1,3,H\n',
            encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_report_is_offline_and_has_three_steps(self):
        path = diagnostic_report.build(self.root, {'sample': 'hjx'})
        text = path.read_text(encoding='utf-8')
        self.assertTrue(path.is_file())
        for token in ('第 1 步', '第 2 步', '第 3 步', '[绝对红线预警]', 'candidate_A'):
            self.assertIn(token, text)
        self.assertNotIn('http://', text)
        self.assertNotIn('https://', text)
        self.assertNotIn('//cdn', text)
        self.assertIn('<svg', text)
        self.assertIn('病灶提示', text)

    def test_report_degrades_without_geometry(self):
        (self.root/'geometries'/'candidate_A.xyz').unlink()
        import shutil
        shutil.rmtree(self.root/'geometries')
        path = diagnostic_report.build(self.root)
        body = path.read_text(encoding='utf-8')
        self.assertIn('仅显示残差表', body)


class ReportFromBatchTests(unittest.TestCase):
    def test_run_batch_writes_diagnostic_report(self):
        from test_v4_stage1 import AutoAssignBatchTests
        case = AutoAssignBatchTests('test_run_batch_without_assignments_csv')
        case.setUp()
        try:
            import experiment_batch as batch
            fake = {'probabilities_percent': {'all_combined': {'candidate_A': 88.0, 'candidate_B': 12.0}},
                    'details': {}, 'underflow_asymptotic_count': 0}
            import configparser
            import project_console
            settings = configparser.ConfigParser(interpolation=None)
            settings.read_string(project_console.settings_text(case.cfg))
            import postprocess as pp
            with patch.object(pp, 'dp4plus', return_value=fake), \
                    patch.object(pp, 'sts', return_value={'candidate_A': {'Prel_percent': 80.0},
                                                          'candidate_B': {'Prel_percent': 20.0}}), \
                    patch.object(pp, 'workbook_exports'):
                result = batch.run_batch(case.root, case.cfg, settings)
            folder = case.root/result['samples'][0]['result']
            self.assertTrue((folder/'诊断报告.html').is_file())
            body = (folder/'诊断报告.html').read_text(encoding='utf-8')
            self.assertIn('第 2 步', body)
            self.assertNotIn('https://', body)
        finally:
            case.tearDown()


class WebStudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.server, self.thread, self.url = web_studio.start_server(port=0)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.tmp.cleanup()

    def _post(self, path, payload):
        import urllib.request
        request = urllib.request.Request(self.url+path, data=json.dumps(payload).encode('utf-8'),
                                         headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            return json.loads(error.read())

    def _get(self, path):
        import urllib.request
        with urllib.request.urlopen(self.url+path, timeout=30) as response:
            return response.read().decode('utf-8')

    def test_page_is_self_contained(self):
        page = self._get('/')
        self.assertIn('建项工作台', page)
        self.assertIn('报告查看器', page)
        self.assertNotIn('http://', page)
        self.assertNotIn('https://', page)

    def test_api_chain(self):
        inspected = self._post('/api/inspect', {'structure': 'C[C@H](O)[C@@H](C)CC'})
        self.assertTrue(inspected['ok'])
        variant = self._post('/api/enumerate', {'structure': 'C[C@H](O)[C@@H](C)CC', 'centers': [2]})
        self.assertEqual(len(variant['variants']), 2)
        parsed = self._post('/api/parse-nmr', {'text': '13C NMR (150 MHz, CDCl3) d 20.1, 30.2'})
        self.assertEqual(parsed['carbons'], 2)
        target = self.root/'studio_project'
        prepared = self._post('/api/prepare', {
            'directory': str(target), 'mode': 'export', 'solvent': 'chloroform',
            'charge': 0, 'candidates': [{'id': 'candidate_A', 'pdb_text': variant['variants'][0]['pdb_text']},
                                        {'id': 'candidate_B', 'pdb_text': variant['variants'][1]['pdb_text']}],
            'experiment_rows': parsed['rows']})
        self.assertTrue(prepared['ok'], prepared)
        self.assertTrue((target/'inputs'/'candidate_A.pdb').is_file())
        self.assertEqual((target/'experiment.csv').read_text(encoding='utf-8').count('\n'), 3)

    def test_unknown_route_and_bad_payload(self):
        self.assertFalse(self._post('/api/nope', {})['ok'])
        bad = self._post('/api/inspect', {'structure': 'not-a-smiles@@'})
        self.assertFalse(bad['ok'])
        empty = self._post('/api/prepare', {'directory': str(self.root/'x'), 'candidates': []})
        self.assertFalse(empty['ok'])


if __name__ == '__main__':
    unittest.main()
