"""Local diagnostics must work even without the scientific Python stack."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import venv
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import site_doctor

ROOT = Path(__file__).resolve().parents[1]


class DoctorCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, APPDATA=tmp.name, XDG_CONFIG_HOME=tmp.name)

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, '-B', '-S', ROOT/'site_doctor.py', *args],
                              cwd=self.root, env=self.env, capture_output=True, timeout=40)
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def test_default_is_export_only_without_cluster_or_wsl(self):
        before = list(self.root.iterdir())
        report = self.cli()
        self.assertEqual((report['task'], report['status']), ('model', 'ready'))
        self.assertEqual(report['items']['rdkit']['status'], 'ok')
        self.assertNotIn('orca', report['items'])
        self.assertEqual(before, list(self.root.iterdir()))

    def test_missing_rdkit_in_selected_python(self):
        env = self.root/'empty'
        venv.EnvBuilder(with_pip=False).create(env)
        python = env/('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        report = self.cli('--python', python, code=1)
        self.assertEqual(report['items']['python']['status'], 'ok')
        self.assertEqual(report['items']['rdkit']['status'], 'import_error')
        self.assertIn('rdkit', report['items']['rdkit']['detail'].lower())

    def test_invalid_pbs_cannot_become_local(self):
        path = self.root/'cluster.json'
        path.write_text('{}')
        report = self.cli('--pbs', path, code=1)
        self.assertEqual(report['task'], 'pbs')
        self.assertIn('cluster.example.json', report['error'])
        self.assertEqual(path.read_bytes(), b'{}')

    def test_preferences_are_explicit_and_do_not_authorize_computation(self):
        report = self.cli('--save', 'lab')
        self.assertTrue(Path(report['saved']).is_file())
        self.assertEqual(self.cli('--site', 'lab')['status'], 'ready')
        Path(report['saved']).write_text('{"allow_local_compute":true}')
        broken = self.cli('--site', 'lab', code=1)
        self.assertEqual(broken['fallback'], 'export_only')
        self.assertNotIn('items', broken)

    def test_invalid_selections_cannot_fall_back_to_defaults(self):
        for option in ('--python', '--site', '--orca', '--save', '--pbs'):
            with self.subTest(option=option):
                self.cli(option, '', code=1)
        self.cli('--save', 'bad', '--orca', 'orca --flag', code=1)
        for flag in ('--sa', '--confirm'):
            proc = subprocess.run([sys.executable, '-B', ROOT/'site_doctor.py', flag, 'example'],
                                  cwd=self.root, env=self.env, capture_output=True, timeout=10)
            self.assertEqual(proc.returncode, 2)
        self.assertEqual(list(self.root.rglob('*.json')), [])

    def test_only_explicit_water_confirmation_can_trigger_the_driver(self):
        dest = self.root/'evidence'
        settings = ['--orca', sys.executable, '--openmpi', str(self.root)]
        with patch('orca_smoke.run_water', return_value={}) as run, \
                patch('site_doctor.probes.orca_environment', return_value={}), \
                patch('site_doctor.diagnose') as check:
            def invoke(*args, status='unverified'):
                check.return_value = {'status': status, 'fingerprint': 'sample'}
                stream = StringIO()
                with patch.object(sys, 'argv', ['site_doctor.py', *args]), redirect_stdout(stream):
                    site_doctor.main()
                return json.loads(stream.getvalue())

            self.assertEqual(invoke('water', *settings)['status'], 'unverified')
            flag = ['--confirm-smoke', str(dest)]
            for task in ('quick', 'model', 'refine-xyz'):
                self.assertEqual(invoke(task, *flag)['status'], 'blocked')
            self.assertEqual(invoke('water', '--save', 'lab', *flag)['status'], 'blocked')
            self.assertEqual(invoke('water', *settings, *flag, status='blocked')['status'], 'blocked')
            run.assert_not_called()
            self.assertFalse(dest.exists())
            self.assertEqual(invoke('water', *settings, *flag)['status'], 'verified')
            run.assert_called_once_with(sys.executable, str(dest), env={}, confirmed=True)
