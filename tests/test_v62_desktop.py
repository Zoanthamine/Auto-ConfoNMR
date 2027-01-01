"""Desktop-only OMol workflow. All model and network data here are synthetic."""
from hashlib import sha256
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import v62_desktop
import v62_setup

try:
    from playwright.sync_api import expect
except ImportError:
    expect = None


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.data = b'fixture model'
        self.enterContext(patch.multiple(v62_setup, SIZE=len(self.data), MODEL_SHA256=sha256(self.data).hexdigest()))
        self.download = self.enterContext(patch.object(v62_setup, '_download',
                                                       side_effect=lambda: io.BytesIO(self.data)))
        self.host = v62_desktop.Models(self.root)
        self.host.source = self.root/'provided.model'
        self.call = self.host.session(lambda token: None)

    def test_confirm_is_scoped_and_single_use(self):
        for invalid in ({'action':'download','url':'foreign'}, {'action':'import','file':'other'}):
            with self.assertRaises(ValueError):
                self.call('A',invalid)
        reply = self.call('A',dict(action='download'))
        self.assertEqual(reply['state'],'review')
        req = dict(action='confirm',key=reply['key'],accepted=True,confirmed=True)
        with self.assertRaises(PermissionError):
            self.call('B',req)
        with self.assertRaises(PermissionError):
            self.call('A',req)
        key = self.call('A',dict(action='download'))['key']
        with self.assertRaises(PermissionError):
            self.call('A',dict(req,key=key,accepted=False))
        self.download.assert_not_called()

    def test_import_and_corrupt_cache(self):
        self.host.source.write_bytes(self.data)
        key = self.call('A',dict(action='import'))['key']
        self.call('A',dict(action='confirm',key=key,accepted=False,confirmed=True))
        self.host.worker.join(5)
        self.assertEqual(self.host.inspect()['state'],'ready')
        path = self.host.folder/v62_setup.FILENAME
        path.write_bytes(b'broken')
        self.assertEqual(self.call('A',dict(action='download'))['state'],'invalid')
        self.assertEqual(path.read_bytes(),b'broken')
        self.download.assert_not_called()

    def _confirm_download(self):
        review = self.call('A',dict(action='download'))
        self.assertEqual(review['state'], 'review')
        return self.call('A',dict(action='confirm', key=review['key'], accepted=True, confirmed=True))

    def test_interrupted_transfer_cleans_stage_and_requires_new_consent(self):
        class Interrupted(io.BytesIO):
            def read(self, n):
                if self.tell():
                    raise ConnectionResetError('private detail')
                return super().read(min(n, 3))

        stream = Interrupted(self.data)
        self.download.side_effect = [stream, io.BytesIO(self.data)]
        self.assertEqual(self.call('A',dict(action='check'))['state'], 'missing')
        self._confirm_download()
        self.host.worker.join(5)
        self.assertTrue(stream.closed)
        self.assertEqual(list(self.host.folder.iterdir()), [])
        # Reopening the wizard must neither restart a transfer nor reuse an old confirmation.
        self.call = self.host.session(lambda token: None)
        self.assertEqual(self.call('A',dict(action='check')),
                         dict(state='failed', reason='transfer', offline=False))
        key = self.call('A',dict(action='download'))['key']
        self.call('A',dict(action='check'))
        with self.assertRaises(PermissionError):
            self.call('A',dict(action='confirm', key=key, confirmed=True, accepted=True))
        self.download.assert_called_once()
        self._confirm_download()
        self.host.worker.join(5)
        self.assertEqual(self.host.inspect()['state'], 'ready')
        reopened = v62_desktop.Models(self.root)
        self.assertEqual(reopened.session(lambda token: None)('B',dict(action='download'))['state'],
                         'ready')
        self.assertEqual(self.download.call_count, 2)

    def test_quit_with_pending_data_does_not_publish(self):
        waiting = threading.Event()
        class Paused(io.BytesIO):
            def read(stream, n):
                waiting.set()
                self.host.stopping.wait(4)
                return super().read(n)

        self.download.side_effect = [Paused(self.data)]
        self._confirm_download()
        self.assertTrue(waiting.wait(5))
        self.host.close()
        self.assertFalse(self.host.busy())
        self.assertEqual(list(self.host.folder.iterdir()), [])
        self.assertEqual(v62_desktop.Models(self.root).inspect()['state'], 'missing')
        with self.assertRaises(PermissionError):
            self.call('A',dict(action='download'))
        self.download.assert_called_once()

    def test_reopen_ignores_old_partial_data_and_preserves_failed_import(self):
        # A process killed mid-write may leave an unowned staging directory.
        leftover = self.host.folder/'.omol-old'/'pending'
        leftover.parent.mkdir(parents=True)
        leftover.write_bytes(self.data[:3])
        self.host.source.write_bytes(b'z' * len(self.data))
        self.assertEqual(self.host.inspect(), dict(state='missing', offline=True))
        for expected in ('failed', 'ready'):
            key = self.call('A',dict(action='import'))['key']
            self.call('A',dict(action='confirm', key=key, accepted=False, confirmed=True))
            self.host.worker.join(5)
            result = self.host.inspect()
            self.assertEqual(result['state'], expected)
            if expected == 'failed':
                self.assertEqual(result['reason'], 'digest')
                self.assertEqual(self.host.source.read_bytes(), b'z' * len(self.data))
                self.assertFalse((self.host.folder/v62_setup.FILENAME).exists())
                self.host.source.write_bytes(self.data)
        self.assertEqual(leftover.read_bytes(), self.data[:3])
        self.download.assert_not_called()

    @unittest.skipUnless(expect,'Playwright not installed')
    def test_reopen_real_wizard_during_transfer_then_retry_offline(self):
        import desktop_host
        started, resume = threading.Event(), threading.Event()
        class Paused(io.BytesIO):
            def read(stream, n):
                if not stream.tell():
                    return super().read(3)
                started.set()
                if not resume.wait(25):
                    raise TimeoutError
                raise ConnectionResetError
        self.host.source.write_bytes(self.data)
        self.download.side_effect = [Paused(self.data)]
        with patch.object(v62_desktop, 'Models', return_value=self.host), \
                desktop_host.session(self.root,headless=True) as (bench,windows,_):
            def reopen():
                bench.click('#openEnvironment')
                expect(bench.locator('#openEnvironment')).to_be_enabled(timeout=8000)
                expect(bench.locator('#environmentHint')).to_contain_text('独立窗口')
                page, = windows
                page.set_default_timeout(8000)
                page.click('#omolCheck')
                return page
            bench.click('[data-target="pbs"]')
            page = reopen()
            page.click('#omolDownload')
            page.check('#omolAccept')
            self.download.assert_not_called()
            try:
                page.click('#omolConfirm')
                self.assertTrue(started.wait(5))
                page.close()
                page = reopen()
                expect(page.locator('#omolState')).to_contain_text(f'{300 // len(self.data)}%')
                expect(page.locator('#omolDownload')).to_be_hidden()
            finally:
                resume.set()
            expect(page.locator('#omolState')).to_contain_text('传输中断')
            page.click('#omolImport')
            expect(page.locator('#omolLicense')).to_be_hidden()
            page.click('#omolConfirm')
            expect(page.locator('#omolState')).to_contain_text('已通过')
            page.close()
            page = reopen()
            expect(page.locator('#omolState')).to_contain_text('已通过')
            self.download.assert_called_once()
            self.assertEqual(self.host.source.read_bytes(), self.data)
            self.assertEqual((self.host.folder/v62_setup.FILENAME).read_bytes(), self.data)
        self.assertTrue(self.host.stopping.is_set())

    @unittest.skipUnless(expect,'Playwright not installed')
    def test_real_wizard_never_downloads_implicitly(self):
        import desktop_host
        with desktop_host.session(self.root,headless=True) as (bench,windows,_):
            bench.click('[data-target="pbs"]')
            bench.click('#openEnvironment')
            expect(bench.locator('#environmentHint')).to_contain_text('独立窗口')
            page, = windows
            page.set_default_timeout(6000)
            self.assertEqual(bench.evaluate("typeof window.prepareOmol"),'undefined')
            page.click('#omolCheck')
            page.click('#omolDownload')
            expect(page.locator('#omolFacts')).to_contain_text('SHA-256')
            expect(page.locator('#omolConfirm')).to_be_disabled()
            page.click('#omolCancel')
            self.download.assert_not_called()
            page.click('#omolDownload')
            page.check('#omolAccept')
            page.click('#omolConfirm')
            expect(page.locator('#omolState')).to_contain_text('已通过')
            page.click('#omolCheck')
            expect(page.locator('#omolState')).to_contain_text('已通过')
            self.download.assert_called_once()
            expect(page.locator('#omolDownload')).to_be_hidden()
            self.assertEqual((self.root/'models'/v62_setup.FILENAME).read_bytes(),self.data)
