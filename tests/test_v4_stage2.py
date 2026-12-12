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
        path = diagnostic_report.build(self.root, {'sample': 'example'})
        text = path.read_text(encoding='utf-8')
        self.assertTrue(path.is_file())
        for token in ('结果概览与预警', '2D 位点误差', '多候选排序', '展开逐峰残差', '[绝对红线预警]', 'candidate_A'):
            self.assertIn(token, text)
        self.assertNotIn('http://', text)
        self.assertNotIn('https://', text)
        self.assertNotIn('//cdn', text)
        self.assertIn('<svg', text)
        self.assertIn('可疑位置提示', text)
        self.assertIn('综合残差', text)
        self.assertIn('原子与氢标号', text)
        self.assertIn('legend-bar', text)
        self.assertIn('ch-strip', text)
        self.assertNotIn('<tbody></tbody><tr>', text)
        self.assertIn('</tr></tbody></table>', text)

    def test_heatmap_preserves_stereo_hydrogens_and_avoids_bond_squashing(self):
        from rdkit import Chem
        from rdkit.Chem import AllChem
        mol = Chem.AddHs(Chem.MolFromSmiles('CC12CCC(C1(C)C)[C@H](O)C2'))
        AllChem.EmbedMolecule(mol, AllChem.ETKDGv3())
        AllChem.MMFFOptimizeMolecule(mol)
        conf = mol.GetConformer()
        atoms = []
        for atom in mol.GetAtoms():
            pt = conf.GetAtomPosition(atom.GetIdx())
            atoms.append([atom.GetSymbol(), float(pt.x), float(pt.y), float(pt.z)])
        mol3d = diagnostic_report._mol_from_geometry(atoms)
        depict = diagnostic_report._compute_best_2d(diagnostic_report._depict_mol(mol3d))
        self.assertEqual(depict.GetNumAtoms(), 13)  # 11 heavy atoms + 2 stereochemical Hs
        c2d = depict.GetConformer()
        blens = [(c2d.GetAtomPosition(b.GetBeginAtomIdx())-c2d.GetAtomPosition(b.GetEndAtomIdx())).Length()
                 for b in depict.GetBonds()]
        mean_b = sum(blens)/len(blens)
        self.assertGreaterEqual(min(blens)/mean_b, 0.45)
        kept_h, target_map = diagnostic_report._depict_target_map(mol3d)
        self.assertEqual(len(kept_h), 2)
        h_orig = sorted(kept_h)[0]
        self.assertEqual(target_map[h_orig-1], h_orig)
        views = diagnostic_report._heat_views(mol3d, {9: 7.6}, {h_orig: -0.68}, kept_h_orig=kept_h)
        view_map = dict((k, svg) for k, _, svg in views)
        self.assertEqual(set(view_map), {'combined', 'c13', 'h1', 'idx'})
        # Both '9:+7.6' (6 glyphs) and '<h_orig>:-0.68' (8 glyphs for 2-digit h_orig) include exact atom IDs
        self.assertGreaterEqual(view_map['combined'].count("class='note'"), 13)
        heavy_info, _ = diagnostic_report._ch_correspondence(mol3d, kept_h)
        ch2_items = [v for v in heavy_info.values() if v['kind'] == 'CH₂']
        ch3_items = [v for v in heavy_info.values() if v['kind'] == 'CH₃']
        self.assertTrue(all(len(v['hs']) == 2 for v in ch2_items))
        self.assertTrue(all(v['merged'] and '兼并' in v['display_h'] for v in ch3_items))

    def test_report_degrades_without_geometry(self):
        (self.root/'geometries'/'candidate_A.xyz').unlink()
        import shutil
        shutil.rmtree(self.root/'geometries')
        path = diagnostic_report.build(self.root)
        body = path.read_text(encoding='utf-8')
        self.assertIn('仅显示残差表', body)

    def test_missing_ranking_stays_neutral_and_legacy_vote_table_ranks_every_candidate(self):
        path = self.root/'comparison_results.json'
        path.write_text(json.dumps({
            'statistics': {'dp4_01': {'probabilities': {
                'combined': {'A': 3, 'B': 30, 'C': 26, 'D': 22, 'E': 19},
            }}},
            'absolute_quality': {'branches': {'dp4_01': {'status': 'no_ranking_available'}}},
        }), encoding='utf-8')
        report = diagnostic_report.build(self.root).read_text(encoding='utf-8')
        self.assertIn('class="lamp neutral"', report)
        self.assertIn('尚未评估（无可用排名）', report)
        self.assertIn('<td>B</td><td>30.00</td><td>B:30.0 / C:26.0 / D:22.0 / E:19.0 / A:3.0</td>', report)

    def test_single_nucleus_and_threshold_boundary_with_real_module_output_names(self):
        modules = self.root/'module_exports'
        for name in ('ann_pra', 'coupling', 'ecd'):
            (modules/name).mkdir(parents=True)
        files = {
            'ann_pra/annpra_status.json': '{"status":"complete","method":"04"}',
            'ann_pra/annpra_summary.csv': 'candidate,MAE_ppm\ncandidate_A,1.25\n',
            'coupling/J_comparison_bally.csv': 'candidate,error_hz\ncandidate_A,0.0\n',
            'ecd/metadata.json': '{"status":"ecd_exports_complete","coverage":{"candidate_A":1},'
                                 '"experimental_sha256":"fixture"}',
        }
        for name, value in files.items():
            (modules/name).write_text(value, encoding='utf-8')
        residuals = [{'method': '01', 'candidate': 'candidate_A', 'signal': 'H1', 'nucleus': 'H',
                      'experimental_ppm': 3.0, 'fitted_ppm': 3.6, 'residual_ppm': diagnostic_report.HEAT_H}]
        report = diagnostic_report.build(self.root, residuals=residuals).read_text(encoding='utf-8')
        self.assertIn('¹H 残差', report)
        self.assertNotIn('¹³C MAE', report.split('<section id="step2">', 1)[1])
        self.assertIn('仅计算残差', report)
        self.assertIn('data-signal="H1"', report)
        self.assertIn('data-hot="true"', report)
        self.assertIn('1.25', report)
        self.assertIn('平均 |ΔJ| = 0.00 Hz（1 条）', report)
        self.assertIn('已配对实验（1 个候选）', report)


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
            case.cfg['modules'] = {'dp5': True}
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
            self.assertIn('2D 位点误差', body)
            self.assertIn('仅有 SELF-02 模型自动归属，缺少独立实验归属', body)
            self.assertEqual(body.count('id="dp5"'), 1)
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
        self.assertIn('id="reportFrame" sandbox="allow-scripts allow-downloads"', page)
        self.assertIn('id="reportFile"', page)
        self.assertIn('id="multiplicity"', page)
        self.assertIn('id="opt_engine"', page)
        self.assertIn('state.enumVariants=[]', page)

    def test_structure_input_reads_paths_only_with_explicit_opt_in(self):
        path = self.root/'structure.smi'
        path.write_text('CCO', encoding='utf-8')
        with self.assertRaises(ValueError):
            stereo_enum.load_structure(str(path), allow_file_path=False)
        self.assertEqual(stereo_enum.inspect_structure(str(path), allow_file_path=True)['formula'], 'C2H6O')
        for route in ('/api/inspect', '/api/custom-candidate'):
            self.assertFalse(self._post(route, {'structure': str(path)})['ok'])

    def test_write_routes_require_trusted_host_and_origin(self):
        from http.client import HTTPConnection
        for headers in ({'Host': 'dev.invalid:'+str(self.server.server_port)},
                        {'Origin': 'https://dev.invalid'}, {'Origin': 'null'},
                        {'Origin': 'http://localhost:'+str(self.server.server_port)}, {'Origin': self.url}):
            with self.subTest(headers=headers):
                conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
                try:
                    conn.request('POST', '/api/inspect', body=b'{"structure":"CCO"}',
                                 headers={'Content-Type': 'application/json', **headers})
                    response = conn.getresponse()
                    trusted = headers == {'Origin': self.url}
                    self.assertEqual(response.status, 200 if trusted else 403)
                    self.assertEqual(json.loads(response.read())['ok'], trusted)
                finally:
                    conn.close()
        with self.assertRaisesRegex(ValueError, '--allow-remote'):
            web_studio.create_server('0.0.0.0')

    def test_prepare_rejects_traversal_and_duplicate_candidate_ids(self):
        target = self.root/'export'
        candidate = {'id': 'A', 'pdb_text': ('ATOM      1  C1  MOL     1       0.000   0.000   0.000'
                                             '  1.00  0.00           C\nEND\n')}
        for directory, candidates in [
                (self.root/'folder'/'..'/'export', [candidate]),
                (target, [dict(candidate, id='../other')]),
                (target, [candidate, dict(candidate, id='  a  ')])]:
            with self.subTest(directory=directory, candidates=candidates):
                res = self._post('/api/prepare', {'directory': str(directory), 'candidates': candidates})
                self.assertFalse(res['ok'], res)
                self.assertFalse(target.exists())

    def test_report_root_limits_resolved_files_and_sets_nosniff(self):
        import urllib.request
        import urllib.parse
        reports = self.root/'reports'
        reports.mkdir()
        inside = reports/'sample.html'
        outside = self.root/'诊断报告.html'
        for path in (inside, outside):
            path.write_text('<p>Report fixture</p>', encoding='utf-8')
        server, thread, url = web_studio.start_server(report_root=reports)
        try:
            with urllib.request.urlopen(url+'/report?'+urllib.parse.urlencode({'path': str(inside)}), timeout=5) as resp:
                self.assertEqual(resp.headers['X-Content-Type-Options'], 'nosniff')
                self.assertIn('sandbox allow-scripts', resp.headers['Content-Security-Policy'])
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(url+'/report?'+urllib.parse.urlencode({'path': str(outside)}), timeout=5)
            self.assertEqual(caught.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)

    def test_cli_runs_one_server_loop(self):
        from unittest.mock import Mock
        server = Mock(url=self.url)
        server.serve_forever.side_effect = KeyboardInterrupt
        with patch.object(web_studio, 'create_server', return_value=server), patch.object(web_studio, 'start_server') as start:
            web_studio.main(['--no-browser'])
        start.assert_not_called()
        server.serve_forever.assert_called_once()
        server.server_close.assert_called_once()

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

    def test_heavy_atom_default_numbering_and_report_routes(self):
        heavy = stereo_enum.inspect_structure('C[C@H](O)[C@@H](C)CC', show_h_numbers=False)
        full = stereo_enum.inspect_structure('C[C@H](O)[C@@H](C)CC', show_h_numbers=True)
        self.assertLess(heavy['svg'].count("class='note'"), full['svg'].count("class='note'"))
        self.assertEqual([item['index'] for item in heavy['centers']], [2, 4])
        ch2 = [row for row in heavy['ch_table'] if row['kind'] == 'CH₂']
        ch3 = [row for row in heavy['ch_table'] if row['kind'] == 'CH₃']
        self.assertTrue(ch2 and all(len(row['hs']) == 2 for row in ch2))
        self.assertTrue(ch3 and all(row['merged'] and row['rep_h'] == row['hs'][0] for row in ch3))
        ch_svg = stereo_enum.inspect_structure('C[C@H](O)[C@@H](C)CC', show_ch_notes=True)
        self.assertIn('<svg', ch_svg['svg'])

        web_studio._DEMO_REPORT_CACHE = None
        demo = self._get('/demo-report')
        self.assertIn('2D 位点误差', demo)
        self.assertIn('<svg', demo)
        self.assertIn('ch-strip', demo)
        self.assertIn('展开逐峰残差', demo)
        self.assertIn('executive-summary', demo)
        self.assertIn('data-filter="hot"', demo)
        self.assertIn('data-model-atom', demo)
        self.assertIn('导出高清 PNG', demo)
        self.assertIn('@media print', demo)
        self.assertIn('position:sticky', demo)
        self.assertNotIn('http://', demo)
        self.assertNotIn('https://', demo)

        sample_html = self.root/'诊断报告.html'
        sample_html.write_text('<!DOCTYPE html><html><body>OK_REPORT<a href="model_experiment.csv">CSV</a></body></html>',
                               encoding='utf-8')
        (self.root/'model_experiment.csv').write_text('signal,nucleus,ppm\nH2,H,1.9\n', encoding='utf-8')
        import urllib.parse
        served = self._get('/report?path='+urllib.parse.quote(str(sample_html)))
        self.assertIn('OK_REPORT', served)
        self.assertIn('/report-artifact?', served)
        query = urllib.parse.urlencode({'path': str(sample_html), 'file': 'model_experiment.csv'})
        with urllib.request.urlopen(self.url+'/report-artifact?'+query, timeout=10) as response:
            self.assertIn('attachment', response.headers['Content-Disposition'])
            self.assertIn(b'H2,H,1.9', response.read())

        import urllib.request
        other_html = self.root/'sample.html'
        other_html.write_text('<p>Arbitrary name</p>', encoding='utf-8')
        for bad_path in (str(other_html), str(self.root/'not_html.txt')):
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(self.url+'/report?path='+urllib.parse.quote(bad_path), timeout=10)

    def test_linked_groups_and_custom_regioisomer_3d_candidate(self):
        example_smiles = 'C[C@H](O)[C@H](O)[C@H](O)CC'
        res = self._post('/api/enumerate', {
            'structure': example_smiles,
            'centers': [2],
            'linked_groups': [[4, 6]],
        })
        self.assertTrue(res['ok'], res)
        self.assertEqual(len(res['variants']), 4)

        with self.assertRaises(ValueError):
            stereo_enum.enumerate_diastereomers(example_smiles, [4], linked_groups=[[4, 6]])

        custom_smi = self._post('/api/custom-candidate', {
            'name': 'regio_iso',
            'structure': 'CC1=CC(O)CCC1',
        })
        self.assertTrue(custom_smi['ok'], custom_smi)
        self.assertEqual(custom_smi['variant']['id'], 'regio_iso')
        self.assertEqual(custom_smi['variant']['source_kind'], 'custom_2d_embedded')

        # Upload a real 3D PDB block (from variant 0) and confirm custom_3d preserves it
        pdb_3d = res['variants'][0]['pdb_text']
        custom_3d = self._post('/api/custom-candidate', {
            'name': 'ext_3d_model',
            'structure': pdb_3d,
        })
        self.assertTrue(custom_3d['ok'], custom_3d)
        self.assertEqual(custom_3d['variant']['source_kind'], 'custom_3d')
        self.assertIn('CONECT', custom_3d['variant']['pdb_text'])

        target = self.root/'mixed_project'
        prepared = self._post('/api/prepare', {
            'directory': str(target),
            'mode': 'export',
            'solvent': 'chloroform',
            'charge': 0,
            'candidates': [
                {'id': 'v01_orig', 'pdb_text': res['variants'][0]['pdb_text']},
                {'id': custom_smi['variant']['id'], 'pdb_text': custom_smi['variant']['pdb_text']},
                {'id': custom_3d['variant']['id'], 'pdb_text': custom_3d['variant']['pdb_text']},
            ],
        })
        self.assertTrue(prepared['ok'], prepared)
        self.assertTrue((target/'inputs'/'regio_iso.pdb').is_file())
        self.assertTrue((target/'inputs'/'ext_3d_model.pdb').is_file())


if __name__ == '__main__':
    unittest.main()
