"""V3.0 checks: ANN-PRA gate, fourth NMR set, simulated spectra, preflight."""
import configparser
import contextlib
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nmrflow as nf
import module_options as mo
import ann_pra
import annpra_nmr
import spectrum

def cfg():
    value = json.loads((nf.ROOT/'job.example.json').read_text())
    value['modules'] = dict(mo.DEFAULT_MODULES)
    value['module_analysis'] = dict(mo.DEFAULT_ANALYSIS)
    return value


def ann_pra_cfg(candidates=None):
    """A job with the ANN-PRA switch on, including the branch it brings with it."""
    import protocol_options as po
    value = cfg()
    value['modules']['ann_pra'] = True
    po.add_ann_pra_branch(value)
    if candidates is not None:
        value['candidates'] = candidates
    return value


class AnnPraChecks(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def network(self, names=None, hidden=None, output=None):
        data = {'format': 'annpra_network', 'version': 1, 'source': 'unit test weights',
                'input': {'kind': 'annpra_descriptors', 'standard': 'tms',
                          'names': names if names is not None else ['MAE', 'sigma']},
                'hidden': hidden if hidden is not None else [{'weights': [[0.5, 0.5]], 'bias': [1.0],
                                                             'activation': 'linear'}],
                'output': output or {'weights': [[1.0], [2.0]], 'bias': [0.0, 0.0],
                                     'activation': 'linear'},
                'classes': ['correct', 'incorrect']}
        path = self.root/'annpra_network.json'
        path.write_text(json.dumps(data))
        return path

    def test_only_the_mwpw1pw91_branch_shares_the_training_functional(self):
        report = ann_pra.level_status(cfg(), '02')
        self.assertEqual(report['functional'], 'mPW1PW91')
        self.assertEqual(report['family_matches'], [])
        self.assertEqual(report['status'],
                         'functional_matches_original_2013,second_2015_basis_differs')
        self.assertEqual(ann_pra.level_status(cfg(), '01')['status'], 'level_not_reported')

    def test_training_level_shielding_points_at_the_single_point(self):
        value = cfg()
        value['candidates'] = [{'id': 'candidate_A', 'input': 'molecule.pdb'}]
        folder = self.root/'candidate_A'
        folder.mkdir(parents=True)
        (folder/'conformers.json').write_text(json.dumps(
            {'records': [{'id': 'c1', 'nmr_weight': 1.0, 'geometry': [[6, 0.0, 0.0, 0.0]]}],
             'nmr_ids': ['c1']}))
        with self.assertRaises(ValueError) as caught:
            ann_pra.training_shielding(value, self.root)
        self.assertIn('rerun with ann_pra on', str(caught.exception))

    def test_perfect_agreement_gives_textbook_descriptors(self):
        rows = [{'delta_calc_ppm': value, 'delta_exp_ppm': value} for value in (10.0, 20.0, 30.0, 40.0)]
        item = ann_pra.descriptors(rows)
        self.assertEqual(item['n'], 4)
        self.assertAlmostEqual(item['MAE'], 0.0)
        self.assertAlmostEqual(item['RMSE'], 0.0)
        self.assertAlmostEqual(item['sigma'], 0.0)
        self.assertAlmostEqual(item['max_abs'], 0.0)
        self.assertAlmostEqual(item['slope'], 1.0)
        self.assertAlmostEqual(item['intercept'], 0.0)
        self.assertAlmostEqual(item['R2'], 1.0)

    def test_descriptors_follow_the_sorted_pairing_of_the_paper(self):
        rows = [{'delta_calc_ppm': 1.0, 'delta_exp_ppm': 1.1},
                {'delta_calc_ppm': 2.0, 'delta_exp_ppm': 2.2},
                {'delta_calc_ppm': 3.0, 'delta_exp_ppm': 2.9},
                {'delta_calc_ppm': 4.0, 'delta_exp_ppm': 4.2}]
        item = ann_pra.descriptors(rows)
        self.assertAlmostEqual(item['MAE'], 0.15)
        self.assertAlmostEqual(item['max_abs'], 0.2)
        self.assertAlmostEqual(item['RMSE'], math.sqrt(0.025))
        self.assertAlmostEqual(item['sigma'], math.sqrt(0.015))
        self.assertLessEqual(item['R2'], 1.0)

    def test_descriptor_table_adds_mstd_only_when_standards_exist(self):
        rows = {'candidate_A': [{'delta_calc_ppm': value, 'delta_calc_mstd_ppm': value+1.0,
                                 'delta_exp_ppm': value} for value in (10.0, 20.0, 30.0, 40.0)]}
        tms_only = ann_pra.descriptor_table(rows, False)
        self.assertEqual(list(tms_only['candidate_A']), ['TMS'])
        both = ann_pra.descriptor_table(rows, True)
        self.assertEqual(sorted(both['candidate_A']), ['MSTD', 'TMS'])
        self.assertAlmostEqual(both['candidate_A']['MSTD']['MAE'], 1.0)

    def test_standards_file_needs_a_source_and_finite_shieldings(self):
        path = self.root/'annpra_standards.json'
        path.write_text(json.dumps({'format': 'annpra_standards', 'version': 1, 'source': 'test',
                                    'sigma_methanol_C': 150.0, 'sigma_benzene_C': 60.0}))
        standards = ann_pra.load_standards(path)
        self.assertAlmostEqual(standards['delta_methanol_C'], 50.41)
        self.assertAlmostEqual(standards['delta_benzene_C'], 128.37)
        self.assertIsNone(ann_pra.load_standards(self.root/'absent.json'))
        data = json.loads(path.read_text())
        data['sigma_benzene_C'] = float('nan')
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            ann_pra.load_standards(path)

    def test_network_needs_a_documented_source(self):
        path = self.network()
        data = json.loads(path.read_text())
        data['source'] = ''
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError) as caught:
            ann_pra.load_network(path)
        self.assertIn('where the weights came from', str(caught.exception))

    def test_network_must_consume_descriptors_not_per_nucleus_deltas(self):
        path = self.network()
        data = json.loads(path.read_text())
        data['input']['kind'] = 'delta_ppm'
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError) as caught:
            ann_pra.load_network(path)
        self.assertIn('descriptors', str(caught.exception))

    def test_esi_only_statistics_are_refused_by_name(self):
        path = self.network(names=['MAE', 'CMAE'])
        with self.assertRaises(ValueError) as caught:
            ann_pra.load_network(path)
        self.assertIn('CMAE', str(caught.exception))
        self.assertIn('reproducible set', str(caught.exception))

    def test_ragged_weight_matrix_is_rejected(self):
        path = self.network()
        data = json.loads(path.read_text())
        data['hidden'][0]['weights'] = [[0.5, 0.5], [0.25]]
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError) as caught:
            ann_pra.load_network(path)
        self.assertIn('ragged', str(caught.exception))

    def test_class_labels_must_match_output_width(self):
        path = self.network()
        data = json.loads(path.read_text())
        data['classes'] = ['correct']
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError) as caught:
            ann_pra.load_network(path)
        self.assertIn('class labels', str(caught.exception))

    def test_forward_propagates_both_output_nodes(self):
        network = ann_pra.load_network(self.network())
        self.assertEqual(ann_pra.forward(network, [2.0, 10.0]), [7.0, 14.0])

    def test_forward_rejects_wrong_input_width(self):
        network = ann_pra.load_network(self.network())
        with self.assertRaises(ValueError):
            ann_pra.forward(network, [2.0, 10.0, 1.0])

    def test_network_scores_expose_the_correct_class_node(self):
        network = ann_pra.load_network(self.network())
        table = {'candidate_A': {'TMS': {'MAE': 1.0, 'sigma': 3.0, 'R2': 0.99}}}
        scores = ann_pra.network_scores(network, table)
        self.assertEqual(scores['candidate_A']['outputs'],
                         {'correct': 3.0, 'incorrect': 6.0})
        self.assertAlmostEqual(scores['candidate_A']['correct_class_score'], 3.0)
        self.assertEqual(scores['candidate_A']['descriptors'], {'MAE': 1.0, 'sigma': 3.0})

    def test_network_scores_reject_undefined_descriptor(self):
        network = ann_pra.load_network(self.network(names=['MAE', 'R2']))
        table = {'candidate_A': {'TMS': {'MAE': 1.0, 'R2': float('nan')}}}
        with self.assertRaises(ValueError) as caught:
            ann_pra.network_scores(network, table)
        self.assertIn('R2', str(caught.exception))

    def test_residual_gate_ranks_two_candidates_and_needs_two(self):
        calibration = {'unscaled': {'C_sp2': [0.0, 1.0, 1000.0], 'C_sp3': [0.0, 1.0, 1000.0]}}
        rows = {'good': [{'signal': 'C1', 'hybridization': 'sp2', 'delta_calc_ppm': 100.2,
                          'delta_exp_ppm': 100.0}],
                'bad': [{'signal': 'C1', 'hybridization': 'sp2', 'delta_calc_ppm': 102.0,
                         'delta_exp_ppm': 100.0}]}
        scores = ann_pra.residual_gate(rows, calibration)
        self.assertGreater(scores['good']['C_unscaled_pattern_percent'],
                           scores['bad']['C_unscaled_pattern_percent'])
        self.assertAlmostEqual(sum(item['C_unscaled_pattern_percent'] for item in scores.values()), 100.0)
        self.assertAlmostEqual(scores['bad']['MAE_ppm'], 2.0)
        single = ann_pra.residual_gate({'good': rows['good']}, calibration)
        self.assertIsNone(single['good']['C_unscaled_pattern_percent'])

    def test_residual_gate_without_unscaled_parameters_reports_only_errors(self):
        rows = {'only': [{'signal': 'C1', 'hybridization': 'sp3', 'delta_calc_ppm': 21.5,
                          'delta_exp_ppm': 20.0}]}
        scores = ann_pra.residual_gate(rows, {'scale': {}, 'error': {}})
        self.assertEqual(scores['only']['signals'], 1)
        self.assertAlmostEqual(scores['only']['RMSE_ppm'], 1.5)
        self.assertIsNone(scores['only']['C_unscaled_pattern_percent'])


class SpectrumChecks(unittest.TestCase):
    def test_single_coupling_gives_two_equal_lines(self):
        positions, intensities = spectrum.multiplet(3.0, [7.0], 600.0, 0.3)
        self.assertEqual(len(positions), 2)
        self.assertAlmostEqual(sum(intensities), 1.0)
        self.assertAlmostEqual(intensities[0], 0.5)
        self.assertAlmostEqual(abs(positions[0]-positions[1]), 7.0/600.0)

    def test_two_equal_couplings_give_binomial_triplet(self):
        positions, intensities = spectrum.multiplet(3.0, [7.0, 7.0], 600.0, 0.3)
        self.assertEqual(len(positions), 3)
        self.assertAlmostEqual(sum(intensities), 1.0)
        self.assertAlmostEqual(min(intensities), 0.25)
        self.assertAlmostEqual(max(intensities), 0.5)

    def test_cutoff_drops_small_coupling(self):
        positions, intensities = spectrum.multiplet(3.0, [0.2], 600.0, 0.3)
        self.assertEqual(len(positions), 1)
        self.assertAlmostEqual(intensities[0], 1.0)

    def test_nowhere_is_the_field_allowed_to_be_zero(self):
        with self.assertRaises(ValueError):
            spectrum.multiplet(3.0, [7.0], 0.0, 0.3)

    def test_lorentzian_is_symmetric_around_its_center(self):
        grid = [1.0, 2.0, 3.0, 4.0, 5.0]
        values = spectrum.lorentzian(grid, [(3.0, 1.0)], 0.5)
        self.assertAlmostEqual(values[0], values[-1])
        self.assertEqual(max(values), values[2])

    def test_drawn_width_preserves_configured_hz(self):
        narrow = spectrum.drawn_width(200.0, 1.0, 600.0)
        self.assertAlmostEqual(narrow, 1.0/600.0)
        self.assertGreaterEqual(spectrum.drawn_width(1.0, 12.0, 600.0), 12.0/600.0)

    def test_every_13c_line_survives_the_sampling_grid(self):
        centres = [20.0+index*19.0 for index in range(11)]
        grid, values, low, high, lines = spectrum._trace(
            [(centre, []) for centre in centres], 600.0, 0.3, 1.0, '13C')
        self.assertEqual(len(lines), 11)
        self.assertLess(len(grid), 30000)
        for centre in centres:
            nearest = min(range(len(grid)), key=lambda index: abs(grid[index]-centre))
            self.assertGreater(values[nearest], 0.5)

    def test_render_writes_svg_with_reversed_ppm_axis(self):
        folder = tempfile.TemporaryDirectory()
        try:
            path = Path(folder.name)/'test.svg'
            xs = [1.0, 3.0, 6.0]
            ys = [0.0, 1.0, 0.0]
            spectrum.render(path, '1H', [('simulated', xs, ys, '#111111', 0.0)],
                            1.0, 6.0, 600.0, 'test')
            text = path.read_text()
            self.assertIn('<svg', text)
            self.assertIn('<polyline', text)
            self.assertIn('simulated', text)
            first = float(text.split('<polyline points="', 1)[1].split(',', 1)[0])
            last = float(text.split('<polyline points="', 1)[1].split('"', 1)[0].split()[-1].split(',')[0])
            self.assertGreater(first, last)
        finally:
            folder.cleanup()


class QcModuleOptionChecks(unittest.TestCase):
    def test_annpra_method_must_be_an_enabled_branch(self):
        value = cfg()
        value['module_analysis']['annpra_method'] = '09'
        with self.assertRaises(ValueError):
            mo.validate(value)

    def test_annpra_level_must_be_known(self):
        value = cfg()
        value['module_analysis']['annpra_level'] = 'exact'
        with self.assertRaises(ValueError) as caught:
            mo.validate(value)
        self.assertIn('ANN-PRA level', str(caught.exception))

    def test_annpra_defaults_to_the_mPW1PW91_branch_and_training_level(self):
        self.assertEqual(mo.DEFAULT_ANALYSIS['annpra_method'], '02')
        # The fourth set is computed whenever ann_pra is on, so the default is to use it.
        self.assertEqual(mo.DEFAULT_ANALYSIS['annpra_level'], 'training')

    def test_training_level_reference_comes_from_calibration(self):
        reference = ann_pra.training_reference()
        self.assertEqual(reference['parameter_key'], 'mPW1PW91|Gas Phase|6-31G(d)')
        self.assertEqual(reference['kind'], 'training_level')
        for element in ('H', 'C'):
            self.assertTrue(math.isfinite(reference['TMS'][element]))

    def test_training_level_status_reports_an_exact_match(self):
        report = ann_pra.level_status(cfg(), '02', 'training')
        self.assertEqual(report['status'], 'level_matches_original_2013')
        self.assertEqual(report['exact_matches'], ['original_2013'])

    def test_branch_level_status_still_reports_the_extrapolation(self):
        report = ann_pra.level_status(cfg(), '02')
        self.assertEqual(report['status'],
                         'functional_matches_original_2013,second_2015_basis_differs')

    def test_training_level_preflight_needs_its_template(self):
        value = ann_pra_cfg([{'id': 'candidate_A', 'input': 'molecule.pdb'}])
        value['modules']['spectra'] = False
        value['module_analysis']['annpra_level'] = 'training'
        with tempfile.TemporaryDirectory() as folder:
            nf.module_preflight(value, Path(folder), mo.options(value))
            with patch.object(nf, 'ROOT', Path(folder)):
                with self.assertRaises(ValueError) as caught:
                    nf.module_preflight(value, Path(folder), mo.options(value))
        self.assertIn('09_annpra_nmr.gjf', str(caught.exception))

    def test_spectrum_field_must_be_positive(self):
        value = cfg()
        value['module_analysis']['spectrum_field_mhz'] = 0.0
        with self.assertRaises(ValueError):
            mo.validate(value)

    def test_quality_control_modules_need_the_nmr_base(self):
        value = cfg()
        value['modules']['base'] = 'conformers'
        value['modules']['ann_pra'] = True
        with self.assertRaises(ValueError) as caught:
            mo.validate(value)
        self.assertIn('nmr base', str(caught.exception))

    def test_spectra_switch_is_quietly_off_for_a_conformers_only_project(self):
        value = cfg()
        value['modules']['base'] = 'conformers'
        self.assertFalse(mo.options(value)['spectra'])
        self.assertTrue(mo.options(cfg())['spectra'])

    def test_new_settings_survive_a_text_round_trip(self):
        value = ann_pra_cfg()
        value['modules']['spectra'] = True
        value['module_analysis'].update({'annpra_network': 'my_network.json',
                                         'annpra_level': 'training',
                                         'spectrum_field_mhz': 800.0,
                                         'spectrum_linewidth_hz': 0.5,
                                         'spectrum_j_cutoff_hz': 0.5})
        parser = configparser.ConfigParser()
        parser.read_string(mo.settings_text(value))
        mo.read_settings(parser, value)
        self.assertEqual(mo.options(value), value['modules'])
        self.assertEqual(mo.analysis(value), value['module_analysis'])

class AnnpraNmrModuleChecks(unittest.TestCase):
    """One switch: ann_pra brings the gas-phase fourth NMR set (method 04) with it."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.geometry = [[6, 0.0, 0.0, 0.0], [6, 1.5, 0.0, 0.0]]
        self.value = ann_pra_cfg([{'id': 'candidate_A', 'input': 'molecule.pdb'}])
        folder = self.root/'candidate_A'
        folder.mkdir(parents=True)
        (folder/'conformers.json').write_text(json.dumps({
            'records': [{'id': 'c1', 'nmr_weight': 0.75, 'geometry': self.geometry,
                         'nmr': {'04': 'c1.log'}},
                        {'id': 'c2', 'nmr_weight': 0.25, 'geometry': self.geometry,
                         'nmr': {'04': 'c2.log'}}],
            'nmr_ids': ['c1', 'c2']}))
        (folder/'c1.log').write_text('log')
        (folder/'c2.log').write_text('log')

    def tearDown(self):
        self.folder.cleanup()

    def reader(self, path, stage=None):
        first = 104.0 if Path(path).name == 'c2.log' else 100.0
        return {'geometry': self.geometry, 'shielding': {1: ('C', first), 2: ('C', 200.0-first)}}

    def test_the_fourth_set_is_not_a_separate_switch(self):
        self.assertNotIn('annpra_nmr', mo.DEFAULT_MODULES)

    def test_ann_pra_brings_method_04_and_a_dp4plus_branch(self):
        value = ann_pra_cfg()
        self.assertEqual(value['methods'], ['01', '02', '03', '04'])
        branch = [item for item in value['postprocessing'] if item['method'] == '04']
        self.assertEqual(len(branch), 1)
        self.assertEqual(branch[0]['kind'], 'dp4plus')
        self.assertEqual(branch[0]['parameter_key'], 'mPW1PW91|Gas Phase|6-31G(d)')
        mo.validate(value)

    def test_ann_pra_without_the_fourth_branch_is_refused(self):
        value = cfg()
        value['modules']['ann_pra'] = True
        value['candidates'] = [{'id': 'A', 'input': 'a.pdb'}]
        with self.assertRaises(ValueError) as caught:
            mo.validate(value)
        self.assertIn('method 04', str(caught.exception))

    def test_ini_cannot_enable_the_fourth_set_on_its_own(self):
        parser = configparser.ConfigParser()
        parser.read_string(mo.settings_text(ann_pra_cfg()))
        parser.set('模块', 'annpra_nmr', 'false')
        with self.assertRaises(ValueError) as caught:
            mo.read_settings(parser, cfg())
        self.assertIn('已并入 ann_pra', str(caught.exception))

    def test_reference_is_the_gas_phase_entry(self):
        reference = annpra_nmr.reference()
        self.assertEqual(reference['parameter_key'], 'mPW1PW91|Gas Phase|6-31G(d)')
        self.assertEqual(reference['kind'], 'annpra_nmr_level')
        self.assertAlmostEqual(reference['TMS']['C'], 193.86025, places=5)
        self.assertAlmostEqual(reference['TMS']['H'], 32.11586666666667, places=5)

    def test_weighted_shielding_follows_the_nmr_weights(self):
        with patch('nmrflow.gaussian_read', side_effect=self.reader), \
                patch('postprocess.verify_nmr_source'):
            result = annpra_nmr.shielding(self.value, self.root)
        self.assertEqual(result['candidate_A'][1], ('C', 101.0))
        self.assertEqual(result['candidate_A'][2], ('C', 99.0))

    def test_missing_fourth_set_log_is_reported(self):
        folder = self.root/'candidate_A'
        (folder/'conformers.json').write_text(json.dumps({
            'records': [{'id': 'c1', 'nmr_weight': 1.0, 'geometry': self.geometry}],
            'nmr_ids': ['c1']}))
        with self.assertRaises(ValueError) as caught:
            annpra_nmr.shielding(self.value, self.root)
        self.assertIn('rerun with ann_pra on', str(caught.exception))

    def test_several_candidates_are_allowed(self):
        value = ann_pra_cfg([{'id': 'A', 'input': 'a.pdb'}, {'id': 'B', 'input': 'b.pdb'}])
        annpra_nmr.checked(value)
        self.assertEqual(annpra_nmr.parameter_key(), 'mPW1PW91|Gas Phase|6-31G(d)')

    def test_check_accepts_method_04_only_with_ann_pra(self):
        value = ann_pra_cfg([{'id': 'A', 'input': 'a.pdb'}])
        nf.validate_config(value)
        plain = cfg()
        plain['methods'] = list(plain['methods'])+['04']
        plain['candidates'] = [{'id': 'A', 'input': 'a.pdb'}]
        with self.assertRaises(ValueError) as caught:
            nf.validate_config(plain)
        self.assertIn('Unknown method', str(caught.exception))

    def test_the_cluster_countdown_knows_about_method_04(self):
        value = ann_pra_cfg([{'id': 'A', 'input': 'a.pdb'}])
        self.assertIn('04', value['methods'])
        self.assertEqual(len(value['methods']), 4)


class ModulePreflightChecks(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def test_strict_ann_pra_mode_requires_the_network(self):
        value = ann_pra_cfg()
        value['module_analysis']['annpra_requires_network'] = True
        value['module_analysis']['annpra_network'] = 'missing_network.json'
        with self.assertRaises(ValueError) as caught:
            nf.module_preflight(value, self.root, value['modules'])
        self.assertIn('strict mode', str(caught.exception))

    def test_default_ann_pra_mode_warns_about_missing_weights(self):
        value = ann_pra_cfg()
        value['module_analysis']['annpra_network'] = 'missing_network.json'
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            nf.module_preflight(value, self.root, value['modules'])
        self.assertIn('no network weights', buffer.getvalue())

    def test_bundled_network_is_found_without_a_project_copy(self):
        value = ann_pra_cfg()
        nf.module_preflight(value, self.root, value['modules'])
        resolved = ann_pra.network_path(value, self.root)
        self.assertTrue(resolved.is_file())
        self.assertEqual(resolved.name, 'annpra_13_hf_18.json')
        self.assertEqual(resolved.parent.name, 'resources')

    def test_strictness_switch_must_be_boolean(self):
        value = cfg()
        value['module_analysis']['annpra_requires_network'] = 'yes'
        with self.assertRaises(ValueError) as caught:
            mo.validate(value)
        self.assertIn('strictness', str(caught.exception))


class SpectrumBranchChecks(unittest.TestCase):
    """One figure per NMR branch: which branches are drawn, and what delta means."""

    def test_every_enabled_branch_is_drawn_by_default(self):
        self.assertEqual(mo.DEFAULT_ANALYSIS['spectrum_method'], 'all')
        self.assertTrue(mo.DEFAULT_MODULES['spectra'])
        self.assertEqual(spectrum.selected_methods({'methods': ['01', '02', '03']}, 'all'),
                         ['01', '02', '03'])

    def test_a_named_subset_is_honoured_and_an_unknown_branch_is_rejected(self):
        self.assertEqual(spectrum.selected_methods({'methods': ['01', '02', '03']}, '01, 03'),
                         ['01', '03'])
        with self.assertRaises(ValueError) as caught:
            spectrum.selected_methods({'methods': ['01']}, '02')
        self.assertIn('not an enabled NMR method', str(caught.exception))
        with self.assertRaises(ValueError):
            spectrum.selected_methods({'methods': ['01']}, '')

    def test_tms_branch_gives_both_nuclei_and_plain_difference(self):
        value = {'methods': ['02'],
                 'postprocessing': [{'method': '02', 'kind': 'dp4plus',
                                     'parameter_key': 'mPW1PW91|PCM|6-311+G(d,p)'}]}
        shifts = {'A': {1: ('C', 100.0), 2: ('H', 30.0)}}
        with patch.object(spectrum, 'weighted_shielding', return_value=shifts):
            deltas, label, nuclei = spectrum._delta_table(value, Path('.'), '02')
        self.assertEqual(nuclei, ('1H', '13C'))
        self.assertEqual(label, 'mPW1PW91|PCM|6-311+G(d,p)')
        tms = json.loads((nf.ROOT/'calibration.json').read_text())['dp4'][label]['TMS']
        self.assertAlmostEqual(deltas['A'][1][1], tms['C']-100.0)
        self.assertAlmostEqual(deltas['A'][2][1], tms['H']-30.0)

    def test_sts_branch_needs_carbon_classes_and_defines_no_proton_shift(self):
        value = {'methods': ['03'],
                 'postprocessing': [{'method': '03', 'kind': 'sts', 'parameter_key': 'CDCl3'}]}
        shifts = {'A': {1: ('C', 100.0)}}
        with patch.object(spectrum, 'weighted_shielding', return_value=shifts):
            with self.assertRaises(ValueError) as caught:
                spectrum._delta_table(value, Path('.'), '03')
            self.assertIn('assignments table', str(caught.exception))
            deltas, label, nuclei = spectrum._delta_table(
                value, Path('.'), '03', carbon_types={('A', 1): ('sp3-CH2/CH/C', 'None')})
        self.assertEqual(nuclei, ('13C',))
        self.assertEqual(label, 'STS CDCl3')
        self.assertAlmostEqual(deltas['A'][1][1], -1.0266*100.0+199.81)


class AnmrTraceChecks(unittest.TestCase):
    """The anmr.dat reader: a sampled (ppm, intensity) spectrum, not a peak list."""

    def trace(self, folder, name='anmr.dat', rows=None):
        path = Path(folder)/name
        if rows is None:
            lines = ['# ANMR -plain output']
            for index in range(70):
                shift = -1.0+index*0.1
                height = math.exp(-((shift-3.0)/0.03)**2)
                lines.append('{:.4f} {:.5f}'.format(shift, height))
            path.write_text('\n'.join(lines)+'\n')
        else:
            path.write_text(rows)
        return path

    def test_banner_rows_are_skipped_and_the_trace_is_normalised(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.trace(folder)
            trace = spectrum.read_anmr(path)
        self.assertEqual(len(trace['ppm']), 70)
        self.assertEqual(trace['ppm'], sorted(trace['ppm']))
        self.assertAlmostEqual(max(trace['intensity']), 1.0)
        self.assertEqual(trace['path'], str(path))

    def test_neighbouring_columns_separated_by_commas_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = '\n'.join('{:.3f},{:.4f}'.format(index*0.1, 1.0/(1+index)) for index in range(10))
            trace = spectrum.read_anmr(self.trace(folder, rows=rows))
        self.assertEqual(len(trace['ppm']), 10)
        self.assertAlmostEqual(trace['intensity'][0], 1.0)

    def test_a_short_trace_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = '\n'.join('{:.3f} 0.1'.format(index) for index in range(5))
            path = self.trace(folder, rows=rows)
            with self.assertRaises(ValueError) as caught:
                spectrum.read_anmr(path)
        self.assertIn('fewer than 8', str(caught.exception))

    def test_peak_pick_keeps_the_local_maxima_above_the_threshold(self):
        trace = {'ppm': [5.0, 4.0, 3.0, 2.0, 1.0],
                 'intensity': [0.0, 1.0, 0.2, 0.6, 0.0]}
        found = spectrum.peak_pick(trace, 0.3, 0.0)
        self.assertEqual([round(shift, 3) for shift, _ in found], [4.0, 2.0])
        self.assertEqual(spectrum.peak_pick(trace, 0.75, 0.0)[0][0], 4.0)

    def test_peak_pick_merges_shifts_closer_than_the_separation(self):
        trace = {'ppm': [1.10, 1.05, 1.00, 0.95, 0.90],
                 'intensity': [0.2, 0.8, 0.1, 0.9, 0.2]}
        self.assertEqual(len(spectrum.peak_pick(trace, 0.1, 0.0)), 2)
        merged = spectrum.peak_pick(trace, 0.1, 0.2)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0][0], 0.95)

    def test_peak_pick_keeps_two_well_separated_peaks(self):
        trace = {'ppm': [3.02, 3.00, 2.98, 1.00, 0.98],
                 'intensity': [0.5, 1.0, 0.6, 0.9, 0.3]}
        self.assertEqual(len(spectrum.peak_pick(trace, 0.1, 0.05)), 2)

    def test_every_peak_pick_guard_rejects_impossible_settings(self):
        trace = {'ppm': [1.0, 2.0, 3.0], 'intensity': [0.0, 1.0, 0.0]}
        for threshold in (0.0, 1.5):
            with self.assertRaises(ValueError):
                spectrum.peak_pick(trace, threshold, 0.0)
        with self.assertRaises(ValueError):
            spectrum.peak_pick(trace, 0.1, -1.0)

    def test_nucleus_is_guessed_from_the_file_name(self):
        self.assertEqual(spectrum._anmr_nucleus('anmr_13C.dat'), '13C')
        self.assertEqual(spectrum._anmr_nucleus('carbon_trace.out'), '13C')
        self.assertEqual(spectrum._anmr_nucleus('anmr_1H.dat'), '1H')
        self.assertEqual(spectrum._anmr_nucleus('newanmr.dat'), '1H')

    def test_external_trace_is_drawn_beside_our_own(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.trace(folder)
            value = cfg()
            value['modules']['spectra'] = True
            value['module_analysis']['anmr_files'] = 'anmr.dat'
            peaks = [{'candidate': 'candidate_A', 'method': '02', 'nucleus': '1H', 'atom': '',
                      'delta_ppm': 0.0, 'source': 'computed', 'note': ''}]
            simulated = {'1H': ('candidate_A', [-1.0, 2.0, 5.0], [0.0, 1.0, 0.0], -1.2, 5.2, '02')}
            detail = spectrum._external_traces(value, root, root, peaks, simulated, 600.0)
            image = root/'anmr_anmr.svg'
            text = image.read_text()
        self.assertEqual(len(detail), 1)
        self.assertEqual(detail[0]['nucleus'], '1H')
        self.assertEqual(detail[0]['overlaid_with'], 'candidate_A / 02')
        self.assertEqual(detail[0]['peaks'], 1)
        self.assertIn('ANMR', text)
        self.assertIn('this workflow', text)
        self.assertEqual([row['source'] for row in peaks].count('anmr_peak'), 1)

    def test_preflight_requires_every_named_trace(self):
        value = cfg()
        value['modules']['spectra'] = True
        value['module_analysis']['anmr_files'] = 'anmr.dat'
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError) as caught:
                nf.module_preflight(value, Path(folder), mo.options(value))
        self.assertIn('Missing ANMR trace', str(caught.exception))

    def test_preflight_refuses_a_binary_trace(self):
        value = cfg()
        value['modules']['spectra'] = True
        value['module_analysis']['anmr_files'] = 'anmr.pdf'
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder)/'anmr.pdf').write_text('%PDF-1.4')
            with self.assertRaises(ValueError) as caught:
                nf.module_preflight(value, Path(folder), mo.options(value))
        self.assertIn('text table', str(caught.exception))

    def test_anmr_peak_threshold_must_be_inside_the_unit_interval(self):
        for threshold in (0.0, 1.4):
            value = cfg()
            value['module_analysis']['anmr_peak_threshold'] = threshold
            with self.assertRaises(ValueError) as caught:
                mo.validate(value)
            self.assertIn('ANMR peak threshold', str(caught.exception))

    def test_anmr_peak_separation_must_not_be_negative(self):
        value = cfg()
        value['module_analysis']['anmr_peak_separation_ppm'] = -0.1
        with self.assertRaises(ValueError) as caught:
            mo.validate(value)
        self.assertIn('ANMR peak separation', str(caught.exception))

    def test_anmr_files_round_trip_through_the_settings_text(self):
        value = cfg()
        value['modules']['spectra'] = True
        value['module_analysis']['anmr_files'] = 'a.dat, b/anmr_13C.dat'
        parser = configparser.ConfigParser()
        parser.read_string(mo.settings_text(value))
        mo.read_settings(parser, value)
        self.assertEqual(mo.analysis(value)['anmr_files'], 'a.dat,b/anmr_13C.dat')


REFERENCES = {'TMS': 200.0, 'sp2': 100.0, 'sp3': 150.0,
              'delta_benzene_C': 128.37, 'delta_methanol_C': 50.41}


def shift_rows(shifts, hybridization='sp2', references=REFERENCES):
    """Shieldings that give exactly those TMS shifts against the toy references."""
    return [{'signal': 'C{}'.format(index+1), 'atoms': [index+1],
             'hybridization': hybridization,
             'delta_exp_ppm': shift,
             'shielding_ppm': references['TMS']-shift,
             'delta_calc_ppm': shift} for index, shift in enumerate(shifts)]


class PublishedNetworkChecks(unittest.TestCase):
    """The 18 ESI statistics and the network files decoded from the calculator."""

    def bundled(self, name='annpra_13_hf_18.json'):
        return ann_pra.load_network(nf.ROOT/'resources'/name)

    def test_descriptor_order_is_mstd_then_tms(self):
        self.assertEqual(ann_pra.DESCRIPTORS_ESI[:3], ['MAE_MSTD', 's_MSTD', 'MaxErr_MSTD'])
        self.assertEqual(ann_pra.DESCRIPTORS_ESI[8], 'CMaxErr_MSTD')
        self.assertEqual(ann_pra.DESCRIPTORS_ESI[9:12], ['MAE_TMS', 's_TMS', 'MaxErr_TMS'])
        self.assertEqual(len(ann_pra.DESCRIPTORS_ESI), 18)

    def test_identical_shifts_give_the_textbook_statistics(self):
        values = ann_pra.esi_descriptors(shift_rows([100.0, 110.0, 120.0, 130.0]), REFERENCES)
        for name in ('MAE_TMS', 's_TMS', 'MaxErr_TMS', 'CMAE_TMS', 'Cs_TMS', 'CMaxErr_TMS'):
            self.assertAlmostEqual(values[name], 0.0)
        self.assertAlmostEqual(values['R2_TMS'], 1.0)
        self.assertAlmostEqual(values['m_TMS'], 1.0)
        self.assertAlmostEqual(values['b_TMS'], 0.0)

    def test_multi_standard_references_shift_sp2_and_sp3_differently(self):
        sp2 = ann_pra.esi_descriptors(shift_rows([100.0, 110.0, 120.0, 130.0]), REFERENCES)
        self.assertAlmostEqual(sp2['MAE_MSTD'], 28.37)
        self.assertAlmostEqual(sp2['MaxErr_MSTD'], 28.37)
        self.assertAlmostEqual(sp2['CMAE_MSTD'], 0.0)
        sp3 = ann_pra.esi_descriptors(shift_rows([100.0, 110.0, 120.0, 130.0], 'sp3'), REFERENCES)
        self.assertAlmostEqual(sp3['MAE_MSTD'], 0.41)

    def test_statistics_are_taken_over_the_absolute_errors(self):
        rows = shift_rows([100.0, 110.0, 120.0, 130.0])
        for row, offset in zip(rows, (0.0, 1.0, -2.0, 4.0)):
            row['shielding_ppm'] -= offset
        values = ann_pra.esi_descriptors(rows, REFERENCES)
        self.assertAlmostEqual(values['MAE_TMS'], (0.0+1.0+2.0+4.0)/4)
        self.assertAlmostEqual(values['MaxErr_TMS'], 4.0)
        errors = [0.0, 1.0, -2.0, 4.0]
        mean = sum(abs(value) for value in errors)/4
        sample = math.sqrt(sum((abs(value)-mean)**2 for value in errors)/3)
        self.assertAlmostEqual(values['s_TMS'], sample)

    def test_degenerate_regression_is_refused(self):
        rows = shift_rows([100.0, 110.0, 120.0, 130.0])
        for row in rows:
            row['shielding_ppm'] = 50.0
        with self.assertRaises(ValueError) as caught:
            ann_pra.esi_descriptors(rows, REFERENCES)
        self.assertIn('degenerate', str(caught.exception))

    def test_missing_reference_bucket_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            ann_pra.esi_descriptors(shift_rows([100.0, 110.0, 120.0, 130.0]), {'TMS': 200.0})
        self.assertIn('references', str(caught.exception))

    def test_bundled_network_carries_twenty_by_eighteen_weights(self):
        network = self.bundled()
        self.assertEqual(network['input']['names'], ann_pra.DESCRIPTORS_ESI)
        self.assertEqual(len(network['layers'][0]['weights']), 20)
        self.assertEqual(len(network['layers'][0]['weights'][0]), 18)
        self.assertEqual(len(network['layers'][1]['weights']), 2)
        self.assertEqual(network['classes'], ['correct', 'incorrect'])
        self.assertEqual(len(network['normalization']['min']), 18)
        for key in ('TMS', 'sp2', 'sp3', 'delta_benzene_C', 'delta_methanol_C'):
            self.assertIn(key, network['references'])

    def test_every_bundled_geometry_level_is_loadable(self):
        for geometry in ('mm', 'am1', 'hf'):
            network = self.bundled('annpra_13_'+geometry+'_18.json')
            self.assertEqual(len(network['layers'][0]['bias']), 20)
            self.assertEqual(network['geometry_level'], geometry)

    def test_minimum_bounds_map_to_minus_one_before_the_network(self):
        network = self.bundled()
        values = dict(zip(ann_pra.DESCRIPTORS_ESI, network['normalization']['min']))
        hidden = [math.tanh(sum(weight*value for weight, value in zip(row, [-1.0]*18))+offset)
                  for row, offset in zip(network['layers'][0]['weights'], network['layers'][0]['bias'])]
        outputs = [math.tanh(sum(weight*value for weight, value in zip(row, hidden))+offset)
                   for row, offset in zip(network['layers'][1]['weights'], network['layers'][1]['bias'])]
        scored = ann_pra.network_scores(network, {'candidate_A': values})
        for label, expected in zip(network['classes'], outputs):
            self.assertAlmostEqual(scored['candidate_A']['outputs'][label], expected)
        self.assertAlmostEqual(scored['candidate_A']['correct_class_score'], (outputs[0]+1)/2)

    def test_empty_normalization_range_is_refused(self):
        network = self.bundled()
        network['normalization']['max'][3] = network['normalization']['min'][3]
        values = dict(zip(ann_pra.DESCRIPTORS_ESI, network['normalization']['min']))
        with self.assertRaises(ValueError) as caught:
            ann_pra.network_scores(network, {'candidate_A': values})
        self.assertIn('Normalization range', str(caught.exception))

    def test_the_real_workbook_sheet_is_named_in_the_source(self):
        network = self.bundled()
        self.assertIn('ANN-HF-18', network['source'])
        self.assertIn('10.1039/c3ob40843d', network['source'])


if __name__ == '__main__':
    unittest.main()
