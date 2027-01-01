"""Offline browser regressions for CPU selection across file and language changes."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

import test_v62_station as station
from test_v62_plan import Chem, structure

try:
    from playwright.sync_api import expect
except ImportError:
    expect = None


def plan(**changes):
    data = dict(json.loads(station.payload()), format=station.q.FORMAT_CORES, cores=16, n_dft=3)
    data.update(changes)
    return dict(name='G1.json', mimeType='application/json', buffer=json.dumps(data).encode())


def methanol():
    from rdkit.Chem import AllChem
    m = Chem.AddHs(Chem.MolFromSmiles('CO'))
    AllChem.EmbedMolecule(m, randomSeed=456)
    return dict(name='Methanol.sdf', mimeType='chemical/x-mdl-sdfile',
                buffer=(Chem.MolToMolBlock(m)+'$$$$\n').encode())


@unittest.skipUnless(Chem and expect, 'Requires RDKit and Playwright')
class CoreSwitch(unittest.TestCase):
    def setUp(self):
        import desktop_host
        from pbs_live import ProjectPanel
        from pbs_live_contract import ProjectSession

        self.events = []

        def call(action, **request):
            self.events.append((action, request))
            if action == 'connect':
                return station.expanded()
            self.assertEqual(action, 'preview')
            return dict(stage='review', proof='e'*64, files=0, attachments=0)

        self.panel = ProjectPanel(lambda: ProjectSession(station.live.REG, lambda: 0, call))
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.page, self.windows, _ = self.enterContext(
            desktop_host.session(home, remote_panel=self.panel.bind, headless=True))
        self.addCleanup(self.panel.close)
        self.page.set_default_timeout(8000)
        self.page.click('[data-target="pbs"]')
        self.page.select_option('#pbsProtocol', 'v62')

    def click(self, action):
        self.w.click(f'[data-action="{action}"]')
        self.panel.tick()
        return self.panel.model.view()['step']

    def wizard(self):
        self.page.click('#pbsPlanOpen')
        expect(self.page.locator('#environmentHint')).not_to_be_empty()
        self.w, = self.windows
        w = self.w
        w.set_default_timeout(6000)
        self.assertEqual(self.click('connect'), 'edit')
        self.fill_draft()
        return w

    def fill_draft(self):
        w = self.w
        w.fill('#candidate', 'New')
        w.select_option('#mode', 'v62')
        w.select_option('#v62Cores', 'custom')
        w.fill('#v62CustomCores', '12')
        w.select_option('#preset', '4')

    def check_draft(self):
        for key, value in dict(candidate='New', mode='v62', v62Solvent='chloroform', v62Dft='6',
                               v62Cores='custom', v62CustomCores='12', preset='4').items():
            expect(self.w.locator('#'+key)).to_have_value(value)

    def test_import_cannot_change_next_structure_or_allocation(self):
        from pbs_material import bundle
        w = self.wizard()
        sdf = methanol()
        raw = sdf['buffer']
        spec = dict(candidate='New', mode='v62', preset=4, atoms=6, size=len(raw),
                    sha256=sha256(raw).hexdigest(), solvent='chloroform', n_dft=6, cores=12)
        archive = dict(name='Methanol.zip', mimeType='application/zip', buffer=bundle(spec, raw))
        for i, replacement in enumerate([sdf, sdf, archive]):
            if i:
                self.assertEqual(self.click('back'), 'edit')
                self.fill_draft()
            w.set_input_files('#structure', plan())
            expect(w.locator('#v62Cores')).to_have_value('16')
            expect(w.locator('#preset')).to_have_value('2')
            if i == 1:
                w.set_input_files('#structure', [])
                self.check_draft()
            w.set_input_files('#structure', replacement)
            self.check_draft()
            self.assertEqual(self.click('preview'), 'review')
            self.assertEqual(self.events[-1][1]['spec'], spec)
        self.assertEqual([a for a, _ in self.events], ['connect', 'preview', 'preview', 'preview'])

    def test_cancel_failure_and_late_read(self):
        w = self.wizard()
        preview = w.locator('[data-action="preview"]')
        w.set_input_files('#structure', plan(cores=12))
        expect(w.locator('#candidate')).to_have_value('G1')
        w.dispatch_event('#structure', 'cancel')
        self.check_draft()
        self.assertEqual(w.locator('#structure').evaluate('el => el.files.length'), 0)
        for bad, warning in [(plan(n_dft=7), '#planError'), (plan(cores=24), '#coreWarning'),
                             (plan(candidate='lPt1'), '#planError'),
                             (dict(plan(), buffer=b'{'), '#planError')]:
            w.set_input_files('#structure', plan())
            expect(w.locator('#candidate')).to_have_value('G1')
            w.set_input_files('#structure', bad)
            self.check_draft()
            expect(preview).to_be_disabled()
            expect(w.locator(warning)).to_be_visible()
        w.evaluate("""() => {
            const read = File.prototype.text;
            File.prototype.text = function() {
                const content = read.call(this);
                return new Promise(resolve => {
                    window.finishRead = async () => resolve(await content);
                });
            };
        }""")
        w.set_input_files('#structure', plan())
        expect(preview).to_be_disabled()
        w.fill('#v62CustomCores', '12')
        expect(preview).to_be_disabled()
        w.set_input_files('#structure', methanol())
        w.evaluate('() => window.finishRead()')
        self.check_draft()
        expect(preview).to_be_enabled()
        self.assertEqual([a for a, _ in self.events], ['connect'])

    def test_core_counts_are_not_truncated(self):
        p = self.page
        p.set_input_files('#customFiles', methanol())
        expect(p.locator('#pbsPlanSave')).to_be_enabled()
        p.select_option('#pbsCores', 'custom')
        w = self.wizard()
        for page, field, button in [(p, '#pbsCustomCores', '#pbsPlanSave'),
                                    (w, '#v62CustomCores', '[data-action="preview"]')]:
            page.fill(field, '')
            page.locator(field).press_sequentially('10000001')
            expect(page.locator(field)).to_have_value('10000001')
            expect(page.locator(button)).to_be_disabled()
            for value in ('1000001', '10000001'):
                page.fill(field, '')
                page.keyboard.insert_text(value)
                expect(page.locator(field)).to_have_value(value)
                expect(page.locator(button)).to_be_disabled()
            page.fill(field, '1000000')
        expect(p.locator('#pbsPlanSave')).to_be_enabled()
        # One million is a syntactically valid request, but outside this site's grant.
        expect(w.locator('[data-action="preview"]')).to_be_disabled()
        self.assertEqual([a for a, _ in self.events], ['connect'])

    def test_export_receipt_tracks_data_across_locales(self):
        p = self.page
        p.set_input_files('#customFiles', methanol())
        p.fill('#pbsCID', 'New')
        receipt = p.locator('#pbsFeedback')
        for change in ('8', 'custom', 'structure'):
            p.select_option('#pbsCores', '16')
            with p.expect_download() as saved:
                p.click('#pbsPlanSave')
            expect(receipt).to_contain_text('已导出')
            p.click('#langToggle')
            expect(receipt).to_contain_text('Exported')
            p.click('#langToggle')
            expect(receipt).to_contain_text('已导出')
            if change == 'structure':
                p.set_input_files('#customFiles', dict(name='Diol.sdf', mimeType='chemical/x-mdl-sdfile',
                                                       buffer=structure().encode()))
                expect(p.locator('#variants .card')).to_have_count(2)
                p.locator('#variants input[type=checkbox]').first.uncheck()
                expect(p.locator('#pbsPlanSave')).to_be_enabled()
            else:
                p.select_option('#pbsCores', change)
                if change == 'custom':
                    p.fill('#pbsCustomCores', '12')
            expect(receipt).to_be_empty()
            self.assertEqual(json.loads(saved.value.path().read_bytes())['cores'], 16)
