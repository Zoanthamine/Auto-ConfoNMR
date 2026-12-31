"""Desktop-only OMol workflow. All model and network data here are synthetic."""
from hashlib import sha256
import io
from pathlib import Path
import tempfile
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
