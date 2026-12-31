"""Exercise the dedicated private PBS entry without a site, key, or workstation changes."""
import json
from pathlib import Path, PurePosixPath
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import build_desktop
import desktop_bootstrap as boot
import desktop_host
import local_port
import pbs_live
from pbs_ssh import Profile


class Launchers(unittest.TestCase):
    def test_fixed_actions_on_both_systems(self):
        for windows in (False, True):
            suffix = '.cmd' if windows else ''
            entries = build_desktop.launchers(windows)
            self.assertEqual(len(entries), 3)
            for name, action in [('Auto-ConfoNMR', ''), ('Auto-ConfoNMR-PBS', ' --pbs'),
                                 ('Create-Shortcut', ' --shortcut')]:
                with self.subTest(windows=windows, name=name):
                    script = entries[name + suffix].decode('ascii')
                    command, = [line for line in script.splitlines() if 'desktop_bootstrap.py' in line]
                    self.assertIn(' -ISB -X utf8 ', command)
                    self.assertTrue(command.endswith('desktop_bootstrap.py"' + action))
                    for forbidden in ['%*', '%1', '$@', '$1', '--registration', '--submit']:
                        self.assertNotIn(forbidden, script)

    def test_linux_desktop_action_keeps_default(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        # Exercise only the POSIX generator. A Windows drive path is not an Exec field.
        posix_image = PurePosixPath('/opt/desktop files')
        with patch.object(boot, 'ROOT', posix_image), patch.object(boot, 'os') as system:
            system.name = 'posix'
            text = boot.shortcut(root).read_text('utf8')
        main, action = text.split('[Desktop Action PBS]')
        self.assertIn('Exec="/opt/desktop files/Auto-ConfoNMR"\n', main)
        self.assertIn('Actions=PBS;', main)
        self.assertIn('Exec="/opt/desktop files/Auto-ConfoNMR-PBS"\n', action)
        self.assertNotIn('--registration', text)

    def test_picker_modes_do_not_mix(self):
        for flag in ('compute', 'ensemble'):
            with self.assertRaises(ValueError):
                local_port.choose_archive(registration=True, **{flag: True})


class RegisteredLaunch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.file = self.root / '个人 站点.json'
        data = dict(host='test.invalid', port=22, user='observer', pin='f'*64, python='bin/python',
                    installation='service', identity=str(self.root/'identity'),
                    known_hosts=str(self.root/'verified'))
        self.raw = json.dumps(data).encode()
        self.file.write_bytes(self.raw)
        self.enterContext(patch.object(boot, 'prepare'))
        self.studio = self.enterContext(patch.object(desktop_host, 'main'))
        self.owner = self.enterContext(patch.object(desktop_host, 'identity', return_value='observer'))
        self.pick = self.enterContext(patch.object(local_port, 'choose_archive', return_value=self.file))
        self.error = self.enterContext(patch.object(local_port, 'registration_error'))
        self.window = self.enterContext(patch.object(pbs_live, 'gui'))
        self.network = self.enterContext(patch.object(pbs_live, 'exchange', side_effect=AssertionError))

    def launch(self, *args):
        with patch.object(sys, 'argv', ['desktop_bootstrap.py', *args]):
            boot.launch()

    def tearDown(self):
        self.network.assert_not_called()

    def test_opt_in_then_default_launch(self):
        self.launch('--pbs')
        self.pick.assert_called_once_with(registration=True)
        self.window.assert_called_once_with(Profile.load(self.raw))
        self.studio.assert_not_called()
        self.launch()
        self.studio.assert_called_once_with()
        self.window.assert_called_once()
        self.launch('--pbs')
        self.assertEqual(self.pick.call_count, 2)
        self.error.assert_not_called()

    def test_cancel_does_not_open_any_window(self):
        self.pick.return_value = None
        self.launch('--pbs')
        self.window.assert_not_called()
        self.studio.assert_not_called()
        self.error.assert_not_called()

    def test_bad_registration_stays_private(self):
        for raw in [b'{}', b'{"bad":1,"bad":2}', self.raw.ljust(8193), b'\xff']:
            self.file.write_bytes(raw)
            with self.assertRaises(SystemExit) as error:
                self.launch('--pbs')
            self.assertEqual(error.exception.code, 1)
        self.assertEqual(self.error.call_count, 4)
        self.error.assert_called_with()
        self.window.assert_not_called()
        self.studio.assert_not_called()

    def test_reject_identity_change_and_non_registration(self):
        self.owner.side_effect = ['one', 'two']
        with self.assertRaises(SystemExit):
            self.launch('--pbs')
        self.owner.side_effect = None
        for target in [self.root, self.root/'absent.json', self.file.rename(self.root/'plan.zip')]:
            self.pick.return_value = target
            with self.assertRaises(SystemExit):
                self.launch('--pbs')
        self.window.assert_not_called()
        self.studio.assert_not_called()

    def test_no_additional_actions_or_inherited_paths(self):
        for args in [('--pbs', str(self.file)), ('--pbs', '--submit'), ('--pbs', '--registration', '-')]:
            with self.assertRaises(ValueError):
                self.launch(*args)
        self.pick.assert_not_called()
        self.studio.assert_not_called()
        self.window.assert_not_called()

    def test_image_check_precedes_the_picker(self):
        with patch.object(boot, 'prepare', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.launch('--pbs')
        self.pick.assert_not_called()
        self.window.assert_not_called()
