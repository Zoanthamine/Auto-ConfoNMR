"""Personal profiles must never depend on a project, cluster or installed tools."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from personal_site import load_site, save_site, validate_site


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, APPDATA=str(self.root), XDG_CONFIG_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.site = dict(schema_version=1, id='lab-1', kind='local',
                         python=str(self.root / 'my python'), software={})

    def test_reads_and_unconfirmed_saves_have_no_side_effects(self):
        with self.assertRaises(ValueError):
            load_site('lab-1')
        for flag in (False, 1, 'yes'):
            with self.assertRaises(ValueError):
                save_site(self.site, confirmed=flag)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_two_sites_and_previous_version(self):
        original = save_site(self.site, confirmed=True)
        self.assertEqual(original, self.root / 'Auto-ConfoNMR/sites/lab-1.json')
        other = dict(self.site, id='other')
        save_site(other, confirmed=True)
        tool = str(self.root / '软件目录' / 'orca')
        updated = dict(self.site, software={'orca': tool}, work_root=str(self.root),
                       scratch_root=str(self.root), xtb_data=str(self.root),
                       mpi_version='4.1.8', cpu_flag='avx2', preferences={'memory_gb': 12})
        save_site(updated, confirmed=True)
        self.assertEqual(load_site('lab-1'), updated)
        self.assertEqual(load_site('other'), other)
        self.assertEqual(json.loads(original.with_suffix('.json.bak').read_bytes()), self.site)

    def test_rejected_ids_do_not_alias_other_files(self):
        for name in ('', '../lab', '..', 'lab/b', 'lab\\b', 'a:b', 'a.', 'abc ',
                     'ABC', 'con', 'COM1', 'nul', 'lpt9', 'x' * 65, None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                save_site(dict(self.site, id=name), confirmed=True)
            with self.subTest(name=name), self.assertRaises(ValueError):
                load_site(name)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_only_versioned_local_preferences_with_absolute_paths(self):
        for key in self.site:
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_site({k: v for k, v in self.site.items() if k != key})
        for values in ({'schema_version': True}, {'schema_version': 2}, {'kind': 'pbs'},
                       {'allow_local_compute': True}, {'python': 'python'}, {'work_root': None},
                       {'software': []}, {'software': {'orca': 'orca'}},
                       {'software': {'script': self.site['python']}},
                       {'cpu_flag': 'typo'}, {'mpi_version': '4.1'}, {'preferences': []},
                       {'preferences': {'max_parallel_candidates': 0}},
                       {'preferences': {'cores_per_candidate': True}},
                       {'preferences': {'modules': 1}}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                validate_site(dict(self.site, **values))

    def test_corrupt_or_wrong_record_is_not_loaded(self):
        path = save_site(self.site, confirmed=True)
        duplicate = b'{"kind":"pbs",' + json.dumps(self.site).encode()[1:]
        for data in (b'{', b'\xff', b'[]', duplicate, json.dumps(dict(self.site, id='other')).encode(),
                     json.dumps(dict(self.site, python='python')).encode()):
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                load_site('lab-1')
            self.assertEqual(path.read_bytes(), data)

    def test_failed_publication_preserves_last_save(self):
        path = save_site(self.site, confirmed=True)
        with patch('personal_site.os.replace', side_effect=OSError('busy')):
            with self.assertRaises(ValueError):
                save_site(dict(self.site, cpu_flag='avx'), confirmed=True)
        self.assertEqual(load_site('lab-1'), self.site)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_profile_link_does_not_read_or_replace_another_site(self):
        path = save_site(self.site, confirmed=True)
        link = path.with_name('copy.json')
        try:
            link.symlink_to(path)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:
                raise
            # Windows may require a privilege to create links. Exercise the same
            # rejection branch with a simulated link in that case.
            mock = patch.object(Path, 'is_symlink', autospec=True, side_effect=lambda p: p == link)
            mock.start()
            self.addCleanup(mock.stop)
        with self.assertRaisesRegex(ValueError, 'links'):
            load_site('copy')
        with self.assertRaises(ValueError):
            save_site(dict(self.site, id='copy'), confirmed=True)
        self.assertTrue(link.is_symlink())
        self.assertEqual(load_site('lab-1'), self.site)
