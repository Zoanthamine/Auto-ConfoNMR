"""Offline installer, fixed download, PBS packaging and event regressions."""
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import v62_setup as setup
from v62_protocol import PROTOCOL
import progress_status
import workflow_cli


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.payload = b'tiny offline model'
        self.source = self.dir/'private.model'
        self.source.write_bytes(self.payload)
        self.cache = self.dir/'cache'
        self.profile = self.dir/'config/cluster.v62.json'
        self.enterContext(patch.multiple(setup, SIZE=len(self.payload), PROFILE=self.profile,
                                         MODEL_SHA256=hashlib.sha256(self.payload).hexdigest()))
        self.opener = self.enterContext(patch.object(setup, 'build_opener'))
        self.enterContext(patch.object(sys.stdin, 'isatty', return_value=False))

    def test_no_network_until_explicit_confirmation(self):
        with self.assertRaisesRegex(ValueError, '许可'):
            setup.acquire(self.cache, download=True)
        self.assertEqual(setup.check_model(self.source), self.source.resolve())
        dest = setup.acquire(self.cache, source=self.source)
        self.assertEqual(dest, setup.acquire(self.cache, download=True, accepted=True))
        self.opener.assert_not_called()
        self.assertEqual(dest.read_bytes(), self.payload)
        dest.write_bytes(b'x'*len(self.payload))
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            setup.acquire(self.cache, source=self.source)
        self.assertNotEqual(dest.read_bytes(), self.payload)

    def test_mock_transfer_is_atomic(self):
        for bad in (self.payload[:-1], self.payload+b'!', b'x'*setup.SIZE):
            with self.subTest(bad=bad), patch.object(setup, '_download', return_value=io.BytesIO(bad)):
                with self.assertRaises(ValueError):
                    setup.acquire(self.cache, download=True, accepted=True)
                self.assertEqual(list(self.cache.iterdir()), [])
        stream = io.BytesIO(self.payload)
        stream.status = 200
        stream.headers = {'Content-Length':str(setup.SIZE)}
        self.opener.return_value.open.return_value = stream
        path = setup.acquire(self.cache, download=True, accepted=True)
        self.assertEqual(path.read_bytes(), self.payload)
        self.assertTrue(stream.closed)
        self.assertEqual(self.opener.return_value.open.call_args.args[0].full_url, setup.URL)

    def test_rejects_foreign_redirect_and_bad_content_length(self):
        handler = setup._ReleaseRedirect()
        for url in ('http://release-assets.githubusercontent.com/asset', 'https://example.org/f',
                    'https://release-assets.githubusercontent.com@invalid.example/f'):
            with self.assertRaises(ValueError):
                handler.redirect_request(Request(setup.URL), None, 302, '', {}, url)
        stream = io.BytesIO(self.payload)
        stream.status = 200
        stream.headers = {'Content-Length': '0'}
        self.opener.return_value.open.return_value = stream
        with self.assertRaises(ValueError):
            setup._download()
        self.assertTrue(stream.closed)

    def test_config_published_only_on_success(self):
        site = {'software':{'xtb':'X', 'crest':'C'}, 'python':'python'}
        args = ['setup','--model',str(self.source)]
        self.profile.parent.mkdir()
        legacy = self.profile.with_name('cluster.json')
        legacy.write_bytes(b'legacy')
        with patch.object(setup.sys,'platform','linux'), patch.object(setup,'ROOT',self.dir), \
                patch.object(setup,'_load_template',return_value=site), \
                patch.object(setup,'load_site',return_value=site), patch.object(setup,'_probe') as probe:
            probe.side_effect = ValueError('missing')
            with self.assertRaisesRegex(ValueError,'missing'):
                setup.main(args)
            self.assertFalse(self.profile.exists())
            probe.side_effect = None
            setup.main(args)
            self.assertEqual(json.loads(self.profile.read_bytes()), site)
            with self.assertRaisesRegex(ValueError, '已存在'):
                setup.main(args)
        self.assertEqual(legacy.read_bytes(), b'legacy')
        self.opener.assert_not_called()

    def test_locked_wheelhouse_and_python_wrapper(self):
        site = {'python':'/user/py'}
        info = json.dumps(['cpython-312',str(self.dir)])
        args = SimpleNamespace(wheelhouse=self.dir)
        lock = self.dir/'requirements-v62.lock'
        with patch.object(setup.subprocess,'run') as call, patch.object(setup.subprocess, 'check_output',return_value=info):
            lock.write_text('--index-url https://invalid.example',encoding='utf8')
            with self.assertRaises(ValueError):
                setup._python_launch(site, args)
            call.assert_not_called()
            line = 'mace-torch==0.3.17 --hash=sha256:'+'a'*64
            lock.write_text(line,encoding='utf8')
            setup._python_launch(site, args)
        cmd = call.call_args.args[0]
        self.assertTrue({'--no-index','--require-hashes','--only-binary=:all:'} <= set(cmd))
        self.assertEqual(Path(cmd[-1]).read_text(),line+'\n')
        script = Path(site['python']).read_bytes()
        self.assertTrue(script.startswith(b'#!/usr/bin/env bash\nset -eu\n'))
        self.assertIn(b'exec /user/py "$@"\n', script)

    def test_mismatched_python_aborts(self):
        replies = [json.dumps([v,str(self.dir)]) for v in ('cp312','cp311')]
        with patch.object(setup.subprocess,'check_output',side_effect=replies):
            with self.assertRaisesRegex(ValueError, '不匹配'):
                setup._python_launch({'python':'x'}, SimpleNamespace(ml_python=self.source))

    def test_menu_can_continue_directly_to_first_project(self):
        with patch.object(sys.stdin, 'isatty', return_value=True), \
                patch('builtins.input', side_effect=['1', '']), patch.object(setup, 'setup') as setup_site, \
                patch.object(setup, 'load_site', return_value={}), patch.object(setup, 'new_project') as prepare:
            setup.main([])
        setup_site.assert_called_once()
        prepare.assert_called_once()
        self.opener.assert_not_called()

    def test_guided_prepare_only(self):
        sdf = self.dir/'Glc.sdf'
        sdf.touch()
        site = dict(python='py',software={'mace_model':str(self.source)})
        with patch.object(setup,'load_site',return_value=site), patch.object(setup.subprocess,'run') as call:
            call.return_value.stdout = b'POLYOL\n'
            setup.main(['new','--project',str(self.dir/'proj'),'--structure',str(sdf),'--solvent','dmso',
                        '--profile','off','--n-dft','6'])
            self.assertEqual(call.call_count,2)
            cmd = call.call_args.args[0]
            self.assertIn('prepare',cmd)
            self.assertNotIn('submit',cmd)
            self.assertEqual(cmd[cmd.index('--cores')+1],'8')
            setup.main(['new','--project',str(self.dir/'proj16'),'--structure',str(sdf),'--solvent','dmso',
                        '--profile','polyol','--n-dft','6','--cores','16'])
            cmd16 = call.call_args.args[0]
            self.assertEqual(cmd16[cmd16.index('--cores')+1],'16')
            self.assertNotIn('submit',cmd16)
            self.assertEqual(cmd[-6:],['--protocol','v6.2','--hbond-profile','off','--n-dft','6'])

    def test_archive_reproducible_and_private_paths_excluded(self):
        build = runpy.run_path(str(ROOT/'packaging/pbs/build.py'))['build']
        first = self.dir/'first.tar.gz'
        self.assertEqual(build(first),build(self.dir/'second.tar.gz'))
        with self.assertRaises(FileExistsError):
            build(first)
        with tarfile.open(first) as archive:
            self.assertTrue(all(m.isfile() and m.mtime >= 946684800 for m in archive))
            files = {m.name.partition('/')[2]:archive.extractfile(m).read() for m in archive}
        self.assertTrue({'00_v62.sh','v62_setup.py','README.md','v62_proxy.py','project_console.py'}<=files.keys())
        from pbs_live_ssh import STATION, REPORT_MODULES
        self.assertTrue({k+'.py' for k in STATION | REPORT_MODULES} <= files.keys())
        self.assertEqual([k for k in files if k.startswith('config/')],['config/cluster.example.json'])
        self.assertFalse(any('.model' in n or 'tests/' in n or 'cluster_runtime' in n for n in files))
        hashes = dict(s.split('  ')[::-1] for s in files.pop('code.sha256').decode().splitlines())
        self.assertEqual(hashes,{k:hashlib.sha256(v).hexdigest() for k,v in files.items()})


class EventTests(unittest.TestCase):
    def test_v62_records_events_without_quadratic_rescans(self):
        def fake(*args,event,**kwargs):
            for _ in range(250):
                event('started',cwd='x')
                event('finished',cwd='x',returncode=0)
        opts = SimpleNamespace(action='run',candidate='Glc')
        with patch.dict(os.environ,NMR_PROJECT_DIR='test'), patch('project_views.event') as record, \
                patch('project_views.refresh_from_env') as refresh, patch.object(workflow_cli.execution,'run_pbs',fake):
            workflow_cli._entry(opts, 'job', {'protocol':PROTOCOL}, [], False)
            self.assertEqual(record.call_count,500)
            refresh.assert_not_called()
            workflow_cli._entry(opts, 'job', {}, [], False)
            self.assertEqual(refresh.call_count,500)

    def test_sampling_opt_is_not_dft(self):
        run = Path('data')
        self.assertIn('GFN2',progress_status.stage_label(run/'sampling/c0001/opt',run))
        self.assertIn('DFT',progress_status.stage_label(run/'conformers/c0001/opt1',run))
        self.assertIn('NMR_fast',progress_status.stage_label(run/'conformers/c0001/nmrNMR_fast',run))


if __name__ == '__main__':
    unittest.main()
