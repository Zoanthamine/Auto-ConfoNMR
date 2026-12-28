"""Repeatable probes using only temporary files and synthetic dependency listings."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import site_doctor as doctor
import site_probes as probes


class ProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.site = dict(schema_version=1, id='example', kind='local', python=sys.executable,
                         software={})
        self.sw = self.site['software']

    def binary(self, name):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'1234')
        path.chmod(0o700)
        return str(path)

    def test_only_selected_tasks_need_crest(self):
        # The absence of a dependency must not mask the other independent results.
        with patch.object(probes, 'output', return_value='3.12.1'):
            quick = doctor.diagnose(self.site, 'quick')
            xyz = doctor.diagnose(self.site, 'refine-xyz')
            new = doctor.diagnose(self.site, 'refine')
        self.assertEqual(quick['items']['crest']['status'], 'missing')
        self.assertNotIn('orca', quick['items'])
        self.assertNotIn('crest', xyz['items'])
        self.assertEqual(new['items']['crest']['status'], 'missing')
        self.assertIn('shermo', new['items'])
        self.assertNotIn('matplotlib', new['items'])

    def test_timeout_is_bounded_and_reported_per_item(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            probes.output([sys.executable, '-c', 'import time;time.sleep(10)'], 0.1)
        with patch.object(probes, 'output', side_effect=subprocess.TimeoutExpired('python', 1)):
            result = doctor.diagnose(self.site, 'quick')
        self.assertEqual(result['items']['python']['status'], 'timeout')
        self.assertEqual(result['items']['crest']['status'], 'missing')
        self.assertEqual(result['status'], 'blocked')
        for bad in (float('inf'), 0, -1, float('nan'), True):
            with self.assertRaises(ValueError):
                doctor.diagnose(self.site, timeout=bad)

    def test_file_replacement_without_mtime_or_size_change(self):
        for name in ('python.exe', 'bin/mpirun', 'lib/libmpi.so.40', 'crest.exe', '05_tem.inp'):
            path = Path(self.binary(name))
            original = path.stat()
            info = probes.file_info(path)
            path.write_bytes(b'4321')
            os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
            self.assertNotEqual(info['sha256'], probes.file_info(path)['sha256'])
        with self.assertRaises(probes.Problem):
            probes.file_info(self.root, executable=True)
        path.chmod(0o600)
        with self.assertRaisesRegex(probes.Problem, '05_tem'):
            probes.file_info(path, executable=True)

    def test_matching_openmpi_and_library_origin(self):
        mpi = self.root/'mpi'
        mpirun = self.binary('mpi/bin/mpirun')
        self.binary('mpi/lib/libmpi.so.40')
        # Exercise a non-canonical input even on hosts without Windows 8.3 names.
        lib = str(mpi/'bin'/'..'/'lib'/'libmpi.so.40')
        fake = self.binary('other/libmpi.so.40')
        with patch.object(probes, 'output', return_value='mpirun (Open MPI) 4.1.8'):
            info = probes.mpi_info(mpirun, '4.1.8', {}, 1)
            self.assertEqual(info['version'], '4.1.8')
            with self.assertRaises(probes.Problem) as exc:
                probes.mpi_info(mpirun, '4.1.1', {}, 1)
            self.assertEqual(exc.exception.status, 'version_mismatch')
        listing = 'libmpi.so.40 => %s (0x1234)'
        result = probes.libraries(listing % lib, mpi, 1, parallel=True)
        self.assertEqual(result['libmpi.so.40']['path'], lib)
        self.assertEqual(result['libmpi.so.40']['target'], str(Path(lib).resolve(strict=True)))
        for text in ('', listing % fake, 'libmpi.so.40 => not found',
                     listing % lib + '\nother.so => not found'):
            with self.assertRaises(probes.Problem):
                probes.libraries(text, mpi, 1, parallel=True)

    def test_no_chemistry_and_content_bound_diagnostics(self):
        self.site.update(mpi_version='4.1.8', cpu_flag='avx2')
        for name in ('orca', 'obabel', 'crest', 'isostat', 'shermo'):
            self.sw[name] = self.binary(name + '.exe')
        self.sw['openmpi'] = str(self.root/'mpi')
        template = Path(self.binary('07_orca_tem02_ecd.inp'))
        def answer(argv, *args, **kwargs):
            self.assertIn(str(argv[0]), (sys.executable, '/usr/bin/ldd',
                                         str(self.root/'mpi/bin/mpirun')))
            return '3.12.1' if 'platform' in argv[-1] else '["1.0", "test"]'

        def inspect():
            with patch.object(probes, 'output', side_effect=answer), \
                    patch.object(doctor, 'RESOURCES', self.root):
                return doctor.diagnose(self.site, 'refine-xyz',
                                       modules={'ecd': True, 'ecd_methods': ['02']})

        a, b = inspect(), inspect()
        self.assertEqual(a['fingerprint'], b['fingerprint'])
        self.assertIn('matplotlib', a['items'])
        self.assertNotIn('07_orca_tem01_ecd.inp', a['items'])
        self.assertEqual(a['items'][template.name]['status'], 'ok')
        template.write_bytes(b'4321')
        self.assertNotEqual(a['fingerprint'], inspect()['fingerprint'])

    def test_malformed_module_choices_do_not_become_paths(self):
        for spec in ({'ecd': True, 'ecd_methods': ['../bad']}, {'unknown': True}):
            with self.assertRaises(ValueError):
                doctor.diagnose(self.site, 'refine', modules=spec)

    def test_optional_graph_and_free_energy_profiles(self):
        self.assertNotIn('rdkit', doctor.task_needs('quick-xyz', {})['packages'])
        report = doctor.task_needs('quick-xyz', {}, project_report=True)
        self.assertTrue(report['alignment'])
        self.assertCountEqual(report['packages'], ['rdkit', 'numpy'])
        self.assertIn('rdkit', doctor.task_needs('quick-xyz', {}, with_sdf=True)['packages'])
        req = doctor.task_needs('refine-xyz', {'base': 'conformers', 'ecd': True})
        self.assertIn('matplotlib', req['packages'])
        self.assertNotIn('openpyxl', req['packages'])
        self.assertNotIn('crest', req['tools'])

    def test_report_needs_alignment_but_not_studio_drawing(self):
        with patch.object(probes, 'output', return_value='["1.0", "test"]') as run:
            probes.package_info(sys.executable, 'rdkit', 1, alignment=True)
            self.assertIn('rdFMCS', run.call_args.args[0][-1])
            self.assertNotIn('rdMolDraw2D', run.call_args.args[0][-1])
            probes.package_info(sys.executable, 'rdkit', 1, studio=True)
            self.assertIn('rdMolDraw2D', run.call_args.args[0][-1])
            self.assertNotIn('rdFMCS', run.call_args.args[0][-1])

    def test_invalid_interpreters_and_ambiguous_launchers(self):
        for version in ('3.8.10', '3.x', '3.12.1\n3.9.1'):
            with patch.object(probes, 'output', return_value=version):
                with self.assertRaises(probes.Problem):
                    probes.python_info(sys.executable, 1)
        with patch.object(probes, 'output', return_value='mpirun (Open MPI) 4.1.8\nmpirun (Open MPI) 4.1.6'):
            with self.assertRaises(probes.Problem):
                probes.mpi_info('test', '4.1.8', {}, 1)

    def test_damaged_registry_disables_model_without_importing_workflow(self):
        with patch.object(doctor, 'REGISTRY', self.root/'bad.json'), \
                patch.object(probes, 'output', side_effect=['3.12.1', '["10","rdkit"]']):
            doctor.REGISTRY.write_text('{}')
            result = doctor.diagnose(self.site)
            self.assertEqual(result['status'], 'blocked')
            self.assertNotEqual(result['items']['registry']['status'], 'ok')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux ELF and MPI layout')
    def test_complete_light_probe_invalidates_changed_runtime_without_any_chemistry(self):
        mpi = self.root/'mpi'
        driver = self.binary('orca')
        worker = self.binary('orca_leanscf_mpi')
        launcher = self.binary('mpi/bin/mpirun')
        library = self.binary('mpi/lib/libmpi.so.40')
        self.site.update(cpu_flag='avx2', mpi_version='4.1.8', python=self.binary('python'))
        self.sw.update(openmpi=str(mpi), orca=driver)
        def fake(argv, *args, **kwargs):
            if argv[0] == self.site['python']:
                return '3.12.1'
            if argv == [launcher, '--version']:
                return 'mpirun (Open MPI) 4.1.8'
            self.assertEqual(argv[0], '/usr/bin/ldd')
            return f'libmpi.so.40 => {library} (0x10)'
        with patch.object(probes, 'output', side_effect=fake), \
                patch.object(probes, 'processor', return_value={'flag': 'avx2'}):
            last = doctor.diagnose(self.site, 'water')
            self.assertEqual(last['status'], 'unverified')
            for path in (self.site['python'], launcher, worker, driver, library):
                Path(path).write_bytes(b'4321')
                current = doctor.diagnose(self.site, 'water')
                self.assertEqual(current['status'], 'unverified')
                self.assertNotEqual(current['fingerprint'], last['fingerprint'])
                last = current
            self.site['mpi_version'] = '4.1.1'
            mismatch = doctor.diagnose(self.site, 'water')
            self.assertEqual(mismatch['items']['mpi_version']['status'], 'version_mismatch')
            self.assertEqual(mismatch['status'], 'blocked')
