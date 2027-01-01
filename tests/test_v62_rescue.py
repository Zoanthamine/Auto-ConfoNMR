"""Exercise the real gate and ORCA parser with tiny synthetic outputs and no external software."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import nmrflow
import science_runtime
import test_v62_pipeline as fixtures


class RescueGridTests(unittest.TestCase):
    template = fixtures.ROOT/'resources/04_orca_freq_tem.inp'
    geom = [['O', 0., 0., 0.], ['H', 1., 0., 0.], ['H', 0., 1., 0.]]

    def write_input(self, root, cfg, name):
        class Captured(Exception):
            pass
        with patch('nmrflow.run_orca', side_effect=Captured) as launch, self.assertRaises(Captured):
            nmrflow.orca_opt_freq(self.template, self.geom, cfg, root/name, 'freq')
        return launch.call_args.args[1].read_text(encoding='utf8')

    def test_only_rescue_changes_and_preserves_solvent_cores_and_geometry(self):
        for layer in (False, True):
            for cores in (8, 16):
                with self.subTest(layer=layer, cores=cores), tempfile.TemporaryDirectory() as tmp:
                    cfg = dict(fixtures.config(layer), cores=cores)
                    plain = self.write_input(Path(tmp), cfg, 'freq')
                    rescue = self.write_input(Path(tmp), cfg, 'rescue_freq')
                    self.assertIn('B97-3c Freq', plain)
                    self.assertNotIn('DEFGRID', plain)
                    self.assertEqual(rescue, plain.replace('B97-3c Freq', 'B97-3c DEFGRID3 Freq'))
                    self.assertEqual('CPCM(' in rescue, layer)
                    self.assertIn('nprocs '+str(cores), rescue)

    def test_legacy_and_wrong_template(self):
        cfg = fixtures.config()
        with self.assertRaises(ValueError):
            nmrflow.orca_opt_freq_input(fixtures.ROOT/'resources/03_orca_opt_tem1.inp', cfg, variant='rescue_freq')
        legacy = json.loads((fixtures.ROOT/'job.example.json').read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.write_input(Path(tmp), legacy, 'rescue_freq'),
                             self.write_input(Path(tmp), legacy, 'freq'))

    def test_old_default_grid_receipt_cannot_be_reused_as_new_rescue(self):
        cfg = fixtures.config()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = self.write_input(root, cfg, 'freq')
            directory = root/'rescue_freq'
            directory.mkdir()
            signature = hashlib.sha256(old.encode()).hexdigest()
            stem = nmrflow.artifact_stem(directory, cfg, 'Orca', 'freq')
            (directory/(stem+'.inp')).write_bytes(old.encode())
            (directory/(stem+'.log')).write_bytes(b'old-log')
            receipt = directory/'receipt.json'
            recorded = dict(input_sha256=signature, output_sha256=hashlib.sha256(b'old-log').hexdigest())
            receipt.write_text(json.dumps(recorded))
            with patch('nmrflow.run_orca') as launch, patch('nmrflow.orca_read') as read, \
                    self.assertRaisesRegex(ValueError, 'Changed ORCA'):
                nmrflow.orca_opt_freq(self.template, self.geom, cfg, directory, 'freq')
            launch.assert_not_called()
            read.assert_not_called()
            self.assertEqual(json.loads(receipt.read_bytes()), recorded)


@unittest.skipIf(fixtures.Chem is None, 'Requires the offline chemistry test environment')
class RescueTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = self.root/'A.sdf'
        mol = fixtures.Chem.AddHs(fixtures.Chem.MolFromSmiles('OC[C@H](O)C'))
        self.assertEqual(fixtures.AllChem.EmbedMolecule(mol, randomSeed=432), 0)
        with fixtures.Chem.SDWriter(str(source)) as writer:
            writer.write(mol)
        self.run_dir = self.root/'A'
        self.cfg = fixtures.config()
        self.cfg['candidates'][0]['input'] = str(source)
        _, geom = fixtures.proxy.reference(source)
        self.port = fixtures.SimulatedRuntime(geom)
        self.enterContext(science_runtime._bind(self.port))
        self.enterContext(patch.object(fixtures.proxy, 'preflight'))
        model = self.enterContext(patch.object(fixtures.proxy, 'Omol'))
        model.return_value.predict.return_value = -10.

    def replay(self, change):
        fake = self.port.run_orca

        def simulate(cfg, inp, directory, log):
            fake(cfg, inp, directory, log)
            log.write_text(change(directory.name, log.read_text()))

        with patch.object(self.port, 'run_orca', side_effect=simulate):
            nmrflow.run_candidate(self.cfg['candidates'][0], self.cfg, self.run_dir, self.root)

    def audit(self):
        return json.loads((self.run_dir/'v62_audit.json').read_bytes())

    def test_positive_first_frequency_does_not_trigger_rescue(self):
        self.replay(lambda stage, text: text.replace('-500 cm', '500 cm') if stage == 'freq' else text)
        self.assertFalse(set(self.port.calls) & {'opt3', 'rescue_freq', 'rescue_sp'})
        self.assertEqual(self.audit()['counts']['rescue_sp'], 0)

    def test_small_imaginary_mode_recovers_once_without_manual_input(self):
        def low_mode(stage, text):
            if stage not in ('freq', 'rescue_freq'):
                return text
            value = '-3.20' if stage == 'freq' else '7.60'
            return text.replace('-500 cm', '500 cm').replace('6: 500 cm', f'6: {value} cm', 1)

        self.replay(low_mode)
        attempt, = self.audit()['rescue']
        self.assertEqual((attempt['initial_min_cm1'], attempt['final_min_cm1']), (-3.2, 7.6))
        self.assertTrue(attempt['recovered'])
        self.assertNotIn('lowE_imag_dropped', self.audit()['flags'])
        steps = ('freq', 'opt3', 'rescue_freq', 'rescue_sp', 'shermo', 'nmrNMR_fast')
        self.assertEqual([name for name in self.port.calls if name in steps], list(steps))

    def test_high_energy_third_rank_recovers_but_fourth_does_not(self):
        def selected_endpoints(rows, window):
            # Two higher-ranked structures did not pass the earlier SPH window.
            rows[0].update(smd_rank=3, deltaE_smd=3.)
            return [rows[0], dict(rows[0], id='c0002', smd_rank=4, deltaE_smd=3.1)]

        with patch('v62_dft_funnel.endpoint_gate', side_effect=selected_endpoints):
            self.replay(lambda stage, text: text)
        audit = self.audit()
        self.assertEqual([item['initial_smd_rank'] for item in audit['rescue']], [3])
        self.assertEqual(self.port.calls.count('opt3'), 1)
        self.assertIn(dict(id='c0002', reason='highE_imag_dropped', initial_min_cm1=-500.,
                           initial_smd_rank=4), audit['exclusions'])

    def test_incomplete_initial_modes_must_not_trigger_rescue(self):
        with self.assertRaisesRegex(ValueError, 'Incomplete ORCA frequency'):
            self.replay(lambda stage, text: text.replace('6: -500 cm', '6: missing cm', 1)
                        if stage == 'freq' else text)
        self.assertFalse(set(self.port.calls) & {'opt3', 'rescue_freq', 'rescue_sp'})
        self.assertNotIn('rescue', self.audit())

    def test_recovered_structure_uses_new_smd_and_matching_frequency_in_shermo(self):
        self.replay(lambda stage, text: text.replace('ENERGY -10.0', 'ENERGY -11.25')
                    if stage == 'rescue_sp' else text)
        receipt, = (self.run_dir/'shermo').glob('*.receipt.json')
        inputs = json.loads(receipt.read_bytes())
        self.assertEqual(inputs['sp_energy'], -11.25)
        log, = self.run_dir.glob('conformers/*/rescue_freq/*.log')
        self.assertEqual(inputs['frequency_sha256'], nmrflow.digest(log))

    def test_zero_after_rescue_is_rejected(self):
        def zero(stage, text):
            return text.replace('6: 500 cm', '6: 0 cm', 1) if stage == 'rescue_freq' else text
        with self.assertRaisesRegex(ValueError, 'No valid'):
            self.replay(zero)
        attempt, = self.audit()['rescue']
        self.assertEqual(attempt['final_min_cm1'], 0.)
        self.assertNotIn('rescue_sp', self.port.calls)

    def test_bad_freq_log_never_becomes_scientific_exclusion(self):
        with self.assertRaisesRegex(ValueError, 'missing VIBRATIONAL'):
            self.replay(lambda stage, text: text.replace('VIBRATIONAL FREQUENCIES', 'truncated')
                        if stage == 'rescue_freq' else text)
        attempt, = self.audit()['rescue']
        self.assertEqual(attempt['gate'], 'frequency_unverified')
        self.assertIsNone(attempt['final_min_cm1'])
        self.assertNotIn('rescue_sp', self.port.calls)
        self.assertNotIn('lowE_imag_dropped', self.audit()['flags'])

    def test_unconverged_optimization_has_no_new_frequency_or_smd(self):
        with self.assertRaisesRegex(ValueError, 'No valid'):
            self.replay(lambda stage, text: text.replace('THE OPTIMIZATION HAS CONVERGED', 'unconverged')
                        if stage == 'opt3' else text)
        attempt, = self.audit()['rescue']
        self.assertEqual(attempt['gate'], 'rescue_not_converged')
        self.assertEqual((attempt['initial_smd_rank'], attempt['initial_min_cm1']), (1, -500.))
        self.assertIsNone(attempt['final_min_cm1'])
        self.assertFalse(set(self.port.calls) & {'rescue_freq', 'rescue_sp'})

    def test_failed_smd_cannot_mark_recovered_or_fall_back_to_original_energy(self):
        with self.assertRaisesRegex(ValueError, 'ORCA output invalid'):
            self.replay(lambda stage, text: text.replace('ORCA TERMINATED NORMALLY', 'failed')
                        if stage == 'rescue_sp' else text)
        attempt, = self.audit()['rescue']
        self.assertEqual((attempt['gate'], attempt['recovered']), ('smd_unverified', False))
        self.assertNotIn('shermo', self.port.calls)
        self.assertFalse((self.run_dir/'conformers.json').exists())
