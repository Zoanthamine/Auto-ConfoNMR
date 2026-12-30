"""B10/B11. All executable bytes and all subprocess replies here are synthetic."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import local_compute
import local_refine as api
import local_refine_archive as arch
import local_refine_mpi as mpi


ELF = b'\x7fELF\x02\x01\x01' + b'\0' * 9 + b'\x03\0>\0not a program'
TARGET = dict(distro='Example', user='sample', uid=1000, home='/home/sample',
              registration='test', release='22.04')
ORCA = {'orca': ELF, 'orca_leanscf_mpi': ELF,
        'lib/liborca_tools_7_0_0.so.7': ELF, 'lib/liborca_tools_7_0_0_mpi.so.7': ELF,
        'lib/fake': b'unused', 'payload': bytes(range(255)) * 16}
MPI = {'bin/mpirun': ELF, 'lib/libmpi.so.40': ELF, 'lib/libopen-rte.so.40': ELF,
       'lib/libopen-pal.so.40': ELF}
LINKS = {'lib/example': 'fake'}


def package(path, files=None, links=None, extra=(), prefix=''):
    with tarfile.open(path, 'w:xz', preset=0) as bundle:
        for name, body in (files if files is not None else ORCA).items():
            item = tarfile.TarInfo(prefix + name)
            item.size = len(body)
            item.mode = 0o755 if body == ELF else 0o644
            bundle.addfile(item, io.BytesIO(body))
        for name, dest in (links if links is not None else LINKS).items():
            item = tarfile.TarInfo(prefix + name)
            item.type, item.linkname = tarfile.SYMTYPE, dest
            bundle.addfile(item)
        for item in extra:
            bundle.addfile(item)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(files, links):
    rows = [[name, value == ELF, hashlib.sha256(value).hexdigest()] for name, value in files.items()]
    rows.extend([name, 'link', value] for name, value in links.items())
    return mpi.digest(sorted(rows, key=lambda row: Path(row[0])))


def populate(root, files, links=None):
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        path.chmod(0o755 if body == ELF else 0o644)
    for name, dest in (links or {}).items():
        (root / name).symlink_to(dest)


def staged_compute(root, source):
    """Fixture for the private compute profile's optional offline MPI image."""
    base = root.parent / 'compute'
    row = dict(mode='xyz-refine', external_xtb=False, confirmation='a' * 64,
               version='version-' + 'a' * 64, pin='b' * 64)
    (base / 'journal').mkdir(parents=True)
    for file in (base / 'active.json', base / 'journal' / (row['version'] + '.json')):
        local_compute._atomic(file, row)
    tools = base / row['version'] / 'tools'
    image = tools / 'openmpi-image'
    links = {}
    for item in source.rglob('*'):
        name = item.relative_to(source)
        out = image / name
        if item.is_symlink():
            links[name.as_posix()] = os.readlink(item)
            out.write_text(os.readlink(item))
        elif item.is_dir():
            out.mkdir(parents=True, exist_ok=True)
        else:
            shutil.copy2(item, out)
    (tools / 'openmpi-links.json').write_text(json.dumps(links))
    for path in [base, *base.rglob('*')]:
        path.chmod(0o700 if path.is_dir() or path.stat().st_mode & 0o111 else 0o600)
    return image


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.archive = self.home / '原包 with spaces.dat'
        self.pin = package(self.archive)
        self.enterContext(patch.object(mpi, 'PACKAGE', self.pin))
        self.enterContext(patch.object(mpi, 'ORCA_LINKS', LINKS))
        self.enterContext(patch.object(mpi, 'ORCA_TREE', tree(ORCA, LINKS)))
        self.enterContext(patch.object(mpi, 'MPI_TREE', tree(MPI, {})))
        self.enterContext(patch.object(mpi, 'MPI_PORTABLE_TREE', tree(MPI, {})))
        self.enterContext(patch.object(api, '_home', return_value=self.home))
        self.enterContext(patch.object(arch, 'CHUNK', 64))
        self.enterContext(patch.object(arch, 'UNPACK_LIMIT', 100_000))

    @contextmanager
    def error(self, code):
        with self.assertRaises(mpi.RefineError) as raised:
            yield
        self.assertEqual(raised.exception.code, code)
        self.assertNotIn(str(self.home), str(raised.exception))


class Archive(Base):
    def test_identity_not_filename_or_extension(self):
        plan = api.plan_refine(self.archive, target=TARGET)
        self.assertNotIn(str(self.archive), repr(plan) + str(plan.summary()))
        self.assertEqual(plan.summary()['sha256'], self.pin)
        self.assertFalse(plan.summary()['chemistry'])
        self.assertFalse(api._root().exists())
        wrong = self.home / mpi.ARCHIVE
        for body in (b'MZ', b'#!/bin/sh', b'PK\x03\x04', self.archive.read_bytes()[:-1],
                     self.archive.read_bytes() + b'\0'):
            wrong.write_bytes(body)
            with self.error('archive'):
                api.plan_refine(wrong, target=TARGET)

    def test_cancel_or_forged_plan_cannot_open_receiver(self):
        with patch('subprocess.Popen') as start:
            for yes, licensed in ((False, True), (True, False), (1, True)):
                plan = api.plan_refine(self.archive, target=TARGET)
                with self.error('permission'):
                    api.apply_refine(plan, confirmed=yes, licensed=licensed, open_receiver=start)
                with self.error('permission'):
                    api.apply_refine(plan, confirmed=True, licensed=True, open_receiver=start)
            with self.error('permission'):
                api.apply_refine(replace(plan, expires=float('inf')), confirmed=True, licensed=True)
            plan = api.plan_refine(self.archive, target=TARGET)
            with patch('time.monotonic', return_value=plan.expires), self.error('permission'):
                api.apply_refine(plan, confirmed=True, licensed=True, open_receiver=start)
            start.assert_not_called()
        self.assertFalse(api._root().exists())

    def test_replaced_source_even_with_identical_bytes(self):
        plan = api.plan_refine(self.archive, target=TARGET)
        other = self.home / 'replacement'
        other.write_bytes(self.archive.read_bytes())
        other.replace(self.archive)
        with patch('subprocess.Popen') as start, self.error('source_changed'):
            api.apply_refine(plan, confirmed=True, licensed=True, open_receiver=start)
        start.assert_not_called()

    def test_reject_traversal_hardlinks_devices_duplicates_and_foreign_links(self):
        for name, kind in (('../out', tarfile.REGTYPE), ('/opt/out', tarfile.REGTYPE),
                           ('C:/out', tarfile.REGTYPE), ('nested\\alias', tarfile.REGTYPE),
                           ('device', tarfile.CHRTYPE), ('fifo', tarfile.FIFOTYPE),
                           ('link', tarfile.LNKTYPE), ('unknown', tarfile.SYMTYPE),
                           ('orca', tarfile.REGTYPE)):
            with self.subTest(name=name), tempfile.TemporaryDirectory(dir=self.home) as scratch:
                item = tarfile.TarInfo(name)
                item.type, item.linkname = kind, '../escape'
                package(self.archive, extra=[item])
                with self.archive.open('rb') as src, self.error('archive'):
                    arch._unpack(src, Path(scratch))
        self.assertFalse((self.home / 'out').exists())

    def test_expansion_and_link_limits(self):
        for key, value in [('MEMBER_LIMIT', 10), ('PARTS_LIMIT', 2), ('UNPACK_LIMIT', 55)]:
            with patch.object(arch, key, value), tempfile.TemporaryDirectory() as scratch:
                with self.error('archive'), self.archive.open('rb') as src:
                    arch._unpack(src, Path(scratch))
        package(self.archive, links={'lib/example': '../orca'})
        with tempfile.TemporaryDirectory() as scratch, self.error('archive'), self.archive.open('rb') as src:
            arch._unpack(src, Path(scratch))

    def test_disallow_malformed_protocol(self):
        for body in (b'{}\n' * 0, b'[]\n', b'{}', b'"' + b'x' * api._FRAME + b'"\n'):
            with self.error('stream'):
                api._read(io.BytesIO(body))
        for size, parts in ((False, []), (-1, []), (1, ['g' * 64]), (1, []), (arch.ARCHIVE_LIMIT + 1, [])):
            with self.error('stream'):
                arch.verify_offer(size, parts)

    def test_bad_process_exit_is_not_a_receipt(self):
        with patch('subprocess.Popen') as spawn:
            process = spawn.return_value.__enter__.return_value
            process.communicate.return_value = (mpi.RECEIPT.encode(), None)
            process.returncode = 1
            with self.error('communication'):
                mpi._run(['fake'], {}, 'communication')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux CPU detection')
    def test_incompatible_processor(self):
        import pwd
        user = pwd.getpwuid(os.getuid())
        with patch('os.getuid', return_value=1000), patch('os.geteuid', return_value=1000), \
                patch('pwd.getpwuid', return_value=user), patch('pathlib.Path.home', return_value=Path(user.pw_dir)), \
                patch('os.uname') as uname:
            uname.return_value.machine = 'aarch64'
            with self.error('unsupported_cpu'):
                mpi.check_target()
            uname.return_value.machine = 'x86_64'
            with patch.object(Path, 'read_text', return_value='flags : sse4\n'), self.error('unsupported_cpu'):
                mpi.check_target()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux environment')
    def test_clean_runtime_environment(self):
        with patch.dict(os.environ, {'LD_PRELOAD': '/rogue', 'PATH': '/bad', 'OMPI_MCA_btl': 'bad',
                                     'OPAL_PREFIX': '/bad'}):
            sw = dict(orca=str(self.home / 'orca'), openmpi=str(self.home / 'mpi'))
            env = mpi.environment(sw)
            self.assertNotIn('LD_PRELOAD', env)
            self.assertEqual(env['OMPI_MCA_btl'], 'self,vader,tcp')
            self.assertEqual(env['OPAL_PREFIX'], sw['openmpi'])
            self.assertEqual(env['OMP_NUM_THREADS'], '1')
            self.assertEqual(env['LD_LIBRARY_PATH'], mpi.site_probes.orca_paths(sw)['LD_LIBRARY_PATH'])
            self.assertNotIn('/bad', env['PATH'])


@unittest.skipUnless(sys.platform == 'linux', 'Linux receiving end')
class Install(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(mpi, 'check_target'))
        self.launch = self.enterContext(patch.object(mpi, '_run', side_effect=self.command))
        self.openmpi = self.home / 'opt/openmpi-4.1.8'
        populate(self.openmpi, MPI)
        self.root = api._root()
        self.version = arch.version(self.root)
        self.marker = self.root / 'active.json'
        self.reply = mpi.RECEIPT
        self.version_reply = 'mpirun (Open MPI) 4.1.8'
        self.foreign = False
        self.started = []

    def command(self, args, env, code, **kwargs):
        self.started.append(args)
        self.assertNotIn('LD_PRELOAD', env)
        if args[1] == '--version':
            return self.version_reply
        if '--list' in args:
            name = Path(args[2]).name
            require = {'mpirun': ('libopen-rte.so.40', 'libopen-pal.so.40'),
                       'orca': ('liborca_tools_7_0_0.so.7',),
                       'orca_leanscf_mpi': ('libmpi.so.40', 'liborca_tools_7_0_0_mpi.so.7')}[name]
            rows = []
            for key in require:
                base = self.openmpi if name == 'mpirun' or key == 'libmpi.so.40' else Path(args[2]).parent
                if self.foreign and key == 'libmpi.so.40':
                    base = self.home / 'wrong'
                rows.append(f'{key} => {base}/lib/{key} (0x1234)')
            return '\n'.join(rows)
        self.assertEqual(Path(args[0]), self.openmpi / 'bin/mpirun')
        self.assertIn('localhost:4', args)
        self.assertEqual(args[args.index('-np') + 1], '4')
        self.assertTrue(Path(env['HOME']).is_dir())
        return self.reply

    def install(self, path=None, **kwargs):
        return api.apply_refine(api.plan_refine(path), confirmed=True, licensed=True, **kwargs)

    def test_private_install_reuse_inspect_no_execution_or_reinstall(self):
        result = self.install(self.archive)
        self.assertEqual(result['state'], 'configured')
        self.assertFalse(result['reused'])
        self.assertEqual(os.readlink(self.version / 'lib/example'), 'fake')
        self.assertEqual((self.version / 'orca').stat().st_mode & 0o777, 0o700)
        self.assertFalse(list(self.root.glob('*.part')))
        timestamp = self.marker.stat().st_mtime_ns
        self.assertEqual(api.inspect_refine()['fingerprint'], result['fingerprint'])
        self.assertEqual(self.marker.stat().st_mtime_ns, timestamp)
        self.assertEqual(len([c for c in self.started if '-np' in c]), 1)
        self.assertTrue(self.install()['reused'])
        self.assertNotIn('orca', [Path(c[0]).name for c in self.started])
        self.assertEqual(arch.review(self.archive).size, self.archive.stat().st_size)

    def test_pinned_existing_installation_has_priority(self):
        existing = self.home / 'opt/orca-7.0.0'
        populate(existing, ORCA, LINKS)
        result = self.install(self.archive)
        self.assertTrue(result['reused'])
        self.assertFalse(self.version.exists())
        self.assertEqual(result['software']['orca'], str(existing / 'orca'))
        self.assertFalse(list(self.root.glob('*.part')))
        populate(self.version, ORCA, LINKS)
        self.assertEqual(api.inspect_refine()['fingerprint'], result['fingerprint'])

    def test_unknown_partial_and_source_inside_managed_tree_preserved(self):
        self.root.mkdir(parents=True, mode=0o700)
        source = self.root / ('archive-' + self.pin + '.part')
        source.write_bytes(self.archive.read_bytes())
        source.chmod(0o600)
        with self.error('archive'):
            self.install(source)
        with self.error('store'):
            self.install(self.archive)
        self.assertEqual(source.read_bytes(), self.archive.read_bytes())

    def test_recovery_only_by_confirmed_revalidated_existing_pair(self):
        self.install(self.archive)
        broken = self.version / 'orca'
        broken.write_bytes(b'damaged')
        with self.error('private_orca'):
            self.install(self.archive)
        populate(self.home / 'opt/orca-7.0.0', ORCA, LINKS)
        private = self.root / 'openmpi-4.1.8'
        populate(private, MPI)
        bad = private / 'bin/mpirun'
        bad.write_bytes(b'damaged')
        self.openmpi.rename(self.home / 'backup')
        with self.error('private_mpi'):
            self.install()
        (self.home / 'backup').rename(self.openmpi)
        with self.error('wrong_orca'):
            api.inspect_refine()
        result = self.install()
        self.assertTrue(result['reused'])
        self.assertEqual(api.inspect_refine()['software'], result['software'])
        self.assertEqual(broken.read_bytes(), b'damaged')
        self.assertEqual(bad.read_bytes(), b'damaged')

    def test_target_stage_revalidate_prefix_after_interrupt(self):
        def stop(done, total):
            if done == 4 * arch.CHUNK:
                raise OSError('connection reset')
        with self.error('store'):
            self.install(self.archive, progress=stop)
        part, = self.root.glob('*.part')
        self.assertEqual(part.stat().st_size, 4 * arch.CHUNK)
        with part.open('r+b') as stream:
            stream.seek(2 * arch.CHUNK)
            stream.write(b'bad')
        result = self.install(self.archive)
        self.assertEqual(result['resumed_parts'], 2)
        self.assertFalse(part.exists())

    def test_corrupt_chunk_and_corrupt_whole_rejected(self):
        src = arch.review(self.archive)
        with api._lease(self.root):
            with self.error('stream'):
                arch.transfer(self.root, src.size, src.parts, lambda first: [b'x' * arch.CHUNK])
            with patch.object(mpi, 'PACKAGE', 'f' * 64), self.error('stream'):
                arch.transfer(self.root, src.size, src.parts, lambda first: src.blocks(first, None))
        self.assertFalse(self.marker.exists())

    def test_target_guard_missing_and_unsafe_permissions(self):
        with self.error('missing_orca'):
            api.inspect_refine()
        self.assertFalse(self.root.exists())
        with self.error('missing_orca'):
            self.install()
        self.openmpi.rename(self.home / 'renamed')
        with self.error('missing_mpi'):
            self.install(self.archive)
        self.assertEqual(self.started, [])
        self.root.chmod(0o755)
        with self.error('store'):
            self.install(self.archive)

    def test_matching_private_compute_mpi_only(self):
        self.root.mkdir(parents=True, mode=0o700)
        src = self.home / 'component'
        self.openmpi.rename(src)
        stage = staged_compute(self.root, src)
        self.openmpi = self.root / 'openmpi-4.1.8'
        self.assertEqual(self.install(self.archive)['software']['openmpi'], str(self.openmpi))
        self.assertTrue((stage / 'bin/mpirun').exists())

    def test_compute_component_cannot_import_external_link_or_changed_files(self):
        self.root.mkdir(parents=True, mode=0o700)
        src = self.home / 'component'
        self.openmpi.rename(src)
        stage = staged_compute(self.root, src)
        index = stage.parent / 'openmpi-links.json'
        index.write_text(json.dumps({'../escape': '/outside'}))
        with self.error('wrong_mpi'):
            self.install(self.archive)
        index.write_text('{}')
        (stage / 'lib/libmpi.so.40').write_bytes(b'wrong')
        with self.error('wrong_mpi'):
            self.install(self.archive)
        self.assertEqual(self.started, [])
        self.assertFalse((self.root / 'openmpi-4.1.8').exists())

    def test_corrupt_unknown_bundle_or_pinned_mpi_stops_before_process(self):
        (self.openmpi / 'lib/libmpi.so.40').write_bytes(b'shadowed')
        with self.error('wrong_mpi'):
            self.install(self.archive)
        self.assertEqual(self.started, [])
        self.assertFalse(self.marker.exists())

    def test_wrong_machine_rejected_even_with_pinned_content(self):
        files = dict(ORCA, orca=ELF[:18] + b'\xb7\0')
        populate(self.home / 'opt/orca-7.0.0', files, LINKS)
        with patch.object(mpi, 'ORCA_TREE', tree(files, LINKS)), self.error('wrong_orca'):
            self.install()
        self.assertEqual(self.started, [])

    def test_wrong_mpi_version_wrong_library_and_missing_receipts_preserve_active(self):
        self.install(self.archive)
        before = self.marker.read_bytes()
        self.version_reply = 'mpirun (Open MPI) 4.1.6'
        with self.error('wrong_mpi'):
            self.install()
        self.version_reply = 'mpirun (Open MPI) 4.1.8'
        populate(self.home / 'wrong', MPI)
        self.foreign = True
        with self.error('library'):
            self.install()
        self.foreign = False
        for reply in ('', mpi.RECEIPT + '\n' + mpi.RECEIPT, mpi.RECEIPT.replace('4/4', '3/4')):
            self.reply = reply
            with self.error('communication'):
                self.install()
        self.assertEqual(self.marker.read_bytes(), before)

    def test_unsafe_link_tamper_and_other_session(self):
        with api._lease(self.root), self.error('busy'):
            self.install(self.archive)
        self.install(self.archive)
        item = self.version / 'lib/example'
        item.unlink()
        item.symlink_to(self.archive)
        with self.error('wrong_orca'):
            api.inspect_refine()
        self.assertEqual(hashlib.sha256(self.archive.read_bytes()).hexdigest(), self.pin)

    def test_insufficient_space(self):
        with patch('shutil.disk_usage', return_value=shutil._ntuple_diskusage(1, 1, 0)), self.error('space'):
            self.install(self.archive)
        self.assertFalse(self.marker.exists())

    def test_wsl_stdio_receiver_frames_and_wrong_identity(self):
        import pwd
        user = pwd.getpwuid(os.getuid())
        src = arch.review(self.archive)
        dest = dict(TARGET, uid=user.pw_uid, user=user.pw_name, home=user.pw_dir)
        request = dict(schema=api._PROTOCOL, target=dest, size=src.size,
                       parts=src.parts, package=self.pin, confirmed=True, licensed=True)
        inp, out = io.BytesIO(), io.BytesIO()
        api._send(inp, request)
        inp.write(self.archive.read_bytes())
        api._send(inp, {'end': self.pin})
        inp.seek(0)
        with patch.dict(os.environ, WSL_DISTRO_NAME='Another'), self.error('target'):
            api._receive(inp, out)
        self.assertFalse(self.root.exists())
        inp.seek(0)
        with patch.dict(os.environ, WSL_DISTRO_NAME='Example'):
            api._receive(inp, out)
        out.seek(0)
        self.assertEqual(api._read(out), {'next': 0})
        self.assertEqual(api._read(out)['result']['fingerprint'], api.inspect_refine()['fingerprint'])


if __name__ == '__main__':
    unittest.main()
