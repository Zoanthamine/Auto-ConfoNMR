"""Exercise the real gate and ORCA parser with tiny synthetic outputs and no external software."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import nmrflow
import science_formats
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

    def assert_unverified(self, target, edit, reason):
        """First invocation and legacy hash-matching stage cache must agree."""
        self.run_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))/'A'
        self.port.calls.clear()
        with self.assertRaisesRegex(ValueError, reason):
            self.replay(lambda stage, text: edit(text) if stage == target else text)
        self.assertEqual(self.port.calls[-1], target)
        self.assertFalse(nmrflow.candidate_complete(self.run_dir))
        self.assertFalse(set(self.port.calls) & {'shermo', 'nmrNMR_fast'})
        self.assertNotIn('lowE_imag_dropped', self.audit()['flags'])
        if target == 'freq':
            self.assertNotIn('rescue', self.audit())
        if target.startswith('rescue_') or target == 'opt3':
            attempt, = self.audit()['rescue']
            self.assertFalse(attempt['recovered'])
            if target != 'rescue_sp':
                self.assertIsNone(attempt['final_min_cm1'])

        log, = self.run_dir.glob('conformers/*/'+target+'/*.log')
        receipt = log.parent/'receipt.json'
        self.assertFalse(receipt.exists())
        old = dict(input_sha256=nmrflow.digest(log.with_suffix('.inp')), output_sha256=nmrflow.digest(log))
        if target == 'freq':
            old.update(stage='freq', status='rejected_frequency')
        science_runtime.save(receipt, old)
        with self.assertRaisesRegex(ValueError, reason):
            self.replay(lambda stage, text: text)
        self.assertEqual(self.port.calls.count(target), 1)
        self.assertFalse(set(self.port.calls) & {'shermo', 'nmrNMR_fast'})
        self.assertFalse(nmrflow.candidate_complete(self.run_dir))
        self.assertEqual(json.loads(receipt.read_bytes()), old)

    def test_mode_indices_must_be_complete_ordered_and_unique_before_stripping_zeros(self):
        for stage in ('freq', 'rescue_freq'):
            for before, after in (('0: 0 cm', '1: 0 cm'), ('6: ', '7: '), ('6: ', '999: '),
                                  ('1: 0 cm**-1\n2: 0 cm', '2: 0 cm**-1\n1: 0 cm')):
                with self.subTest(stage=stage, replacement=after):
                    self.assert_unverified(stage, lambda text: text.replace(before, after, 1),
                                           'Invalid ORCA frequency mode indices')
        self.assert_unverified('rescue_freq', lambda t: t.replace('6: 500 cm', '6: missing cm**-1\n6: 500 cm', 1),
                               'Incomplete ORCA frequency')

    def test_frequency_sign_and_smd_energy_never_override_wrong_geometry(self):
        def displace(text):
            lines = text.splitlines(keepends=True)
            atom = lines[4].split()
            atom[1] = str(float(atom[1]) + 2.)
            lines[4] = ' '.join(atom) + '\n'
            return ''.join(lines)

        for stage in ('freq', 'rescue_freq', 'sp', 'rescue_sp'):
            with self.subTest(stage=stage):
                self.assert_unverified(stage, displace, 'geometry changed')
        self.assert_unverified('rescue_freq', lambda t: displace(t.replace('6: 500 cm', '6: -500 cm', 1)),
                               'geometry changed')
        self.assert_unverified('rescue_sp', lambda t: t.replace('CARTESIAN COORDINATES', 'missing'),
                               'missing atomic geometry')
        self.assert_unverified('freq', lambda t: t.replace('----\nO ', '----\nN '), 'identity/order')

    def test_rigid_frame_change_and_round_off_are_allowed(self):
        def rotate(stage, text):
            if stage not in ('freq', 'rescue_freq', 'sp', 'rescue_sp'):
                return text
            lines = text.splitlines(keepends=True)
            for i in range(4, 4+len(self.port.geom)):
                atom, *xyz = lines[i].split()
                x, y, z = map(float, xyz)
                lines[i] = f'{atom} {-y+1:.6f} {x-2:.6f} {z:.6f}\n'
            return ''.join(lines)

        self.replay(rotate)
        self.assertTrue(nmrflow.candidate_complete(self.run_dir))

    def test_conflicting_scf_and_termination_evidence_blocks_all_follow_up(self):
        for stage in ('opt3', 'freq', 'rescue_freq', 'rescue_sp'):
            with self.subTest(stage=stage):
                self.assert_unverified(stage, lambda t: t.replace('ORCA TERMINATED NORMALLY',
                                       'SCF NOT CONVERGED\nORCA TERMINATED NORMALLY'), 'SCF not converged')
        for failure in ('aborting the run', 'Error termination', 'ORCA TERMINATED NORMALLY',
                        'CP-SCF response failed', 'SCF did not converge', 'SCF has not converged',
                        'SCF not fully converged', 'SCF convergence failure'):
            with self.subTest(failure=failure):
                self.assert_unverified('rescue_sp', lambda t: t+failure+'\n', 'ORCA output invalid')

    def test_explicit_scf_recovery_must_precede_final_energy(self):
        def retry(stage, text):
            if stage.startswith('nmr'):
                return text
            return text.replace('FINAL SINGLE POINT ENERGY',
                                'SCF NOT CONVERGED\n*** SCF CONVERGED AFTER 12 CYCLES ***\nFINAL SINGLE POINT ENERGY')
        self.replay(retry)
        self.assertTrue(nmrflow.candidate_complete(self.run_dir))
        for evidence in ('CP-SCF CONVERGED\nFINAL SINGLE POINT ENERGY -10',
                         'FINAL SINGLE POINT ENERGY -10\nSCF CONVERGED AFTER 2 CYCLES'):
            with self.subTest(evidence=evidence), self.assertRaisesRegex(ValueError, 'SCF not converged'):
                science_formats._orca_energy('SCF NOT CONVERGED\n'+evidence+'\nORCA TERMINATED NORMALLY', 'sp')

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

    def historical_result(self, *, rescue, invalid_modes=False):
        # Model the previous audit schema and its matching integrity chain.
        self.replay(lambda stage, text: text.replace('-500 cm', '500 cm')
                    if stage == 'freq' and not rescue else text)
        audit = self.audit()
        self.assertEqual(bool(audit.get('rescue')), rescue)
        audit.pop('rescue_policy')
        if invalid_modes:
            log, = self.run_dir.glob('conformers/*/freq/*.log')
            log.write_text(log.read_text().replace('6: 500 cm', '7: 500 cm', 1))
            receipt = log.parent/'receipt.json'
            nmrflow.save(receipt, dict(json.loads(receipt.read_bytes()), output_sha256=nmrflow.digest(log)))
            audit['artifacts'] = dict(nmrflow.v62_protocol.evidence(self.run_dir))
        audit_path = self.run_dir/'v62_audit.json'
        nmrflow.save(audit_path, audit)
        manifest = self.run_dir/'conformers.json'
        result = json.loads(manifest.read_bytes())
        result['v62_audit_sha256'] = nmrflow.digest(audit_path)
        nmrflow.save(manifest, result)
        state = self.run_dir/'state.json'
        nmrflow.save(state, dict(json.loads(state.read_bytes()), conformers_sha256=nmrflow.digest(manifest)))
        self.port.calls.clear()
        return result

    def snapshot(self):
        return {p: (nmrflow.digest(p), p.stat().st_mtime_ns)
                for p in self.run_dir.rglob('*') if p.is_file()}

    def test_historical_report_is_readable_without_upgrading_evidence(self):
        import diagnostic_report
        import html
        result = self.historical_result(rescue=True)
        before = self.snapshot()
        self.assertTrue(nmrflow.candidate_complete(self.run_dir))
        data = dict(v62=dict(A=result['v62_summary']))
        self.assertIn('V6.2', diagnostic_report._v62_section(data, html.escape))
        self.assertEqual(before, self.snapshot())

    def test_completed_old_rescue_stops_before_reuse_or_resubmission(self):
        import project_console
        self.cfg = nmrflow.resolve_calculation_paths(self.cfg, self.root)
        self.historical_result(rescue=True)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'Incompatible V6.2 rescue policy'):
            self.replay(lambda stage, text: text)
        with self.assertRaisesRegex(ValueError, 'Incompatible V6.2 rescue policy'):
            project_console._pending_candidates(self.root, self.cfg, self.root)
        with self.assertRaisesRegex(ValueError, 'Incompatible V6.2 rescue policy'):
            project_console.automatic_post(self.root, self.cfg, self.root)
        self.assertEqual(self.port.calls, [])
        self.assertEqual(before, self.snapshot())

    def test_completed_old_without_rescue_can_resume_unchanged(self):
        self.historical_result(rescue=False)
        before = self.snapshot()
        self.replay(lambda stage, text: text)
        self.assertEqual(self.port.calls, [])
        self.assertEqual(before, self.snapshot())

    def test_current_rescue_can_resume_unchanged(self):
        self.replay(lambda stage, text: text)
        self.assertEqual(self.audit()['rescue_policy'], 'defgrid3-frequency-before-smd-v1')
        self.port.calls.clear()
        before = self.snapshot()
        self.replay(lambda stage, text: text)
        self.assertEqual(self.port.calls, [])
        self.assertEqual(before, self.snapshot())

    def test_old_nonrescue_is_rechecked_even_with_matching_hashes(self):
        self.historical_result(rescue=False, invalid_modes=True)
        before = self.snapshot()
        self.assertTrue(nmrflow.candidate_complete(self.run_dir))
        with self.assertRaisesRegex(ValueError, 'frequency mode indices'):
            self.replay(lambda stage, text: text)
        self.assertEqual(self.port.calls, [])
        self.assertEqual(before, self.snapshot())
