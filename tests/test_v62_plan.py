"""Offline portable Studio to PBS hand-off. No server, scheduler or QM software."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import v62_request as q
import v62_setup

try:
    from rdkit import Chem
    from rdkit.Chem import AllChem
except ImportError:
    Chem = None


def structure():
    m = Chem.AddHs(Chem.MolFromSmiles('OCCO'))
    AllChem.EmbedMolecule(m, randomSeed=123)
    return Chem.MolToMolBlock(m)+'$$$$\n'


class PlanTests(unittest.TestCase):
    def test_payload_shape_and_ranges(self):
        data = dict(format=q.FORMAT, candidate='G1', mode='v62_polyol', solvent='dmso', n_dft=6,
                    sdf='x\nM  END\n$$$$\n')
        self.assertEqual(q.decode(json.dumps(data).encode())[2]['n_dft'],6)
        for diff in [dict(candidate='../up'),dict(candidate='x\n'),dict(n_dft=True),dict(n_dft=0),
                     dict(n_dft=2.5),dict(n_dft=10000),dict(solvent='pyridine'),dict(solvent={}),
                     dict(mode='quick'),dict(sdf=data['sdf']*2),dict(output='remote'),dict(software={})]:
            with self.subTest(diff=diff),self.assertRaises(ValueError):
                q.decode(json.dumps(dict(data,**diff)).encode())
        with self.assertRaises(ValueError):
            q.decode(json.dumps(data).replace('{','{"n_dft":2,').encode())

    @unittest.skipUnless(Chem,'RDKit not installed')
    def test_cli_plan_and_snapshot(self):
        import project_console
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            site=json.loads((v62_setup.ROOT/'config/cluster.example.json').read_bytes())
            site.update(resource_bundle=str(root),python=sys.executable)
            site['software'].update(xtb='/tools/xtb', mace_model='/tools/omol')
            (root/'isostat').write_text('dummy')
            for mode in q.MODES:
                raw=dict(format=q.FORMAT,candidate='Glc',mode=mode,solvent='dmso',n_dft=6,sdf=structure())
                path=root/'plan.json'
                path.write_text(json.dumps(raw))
                cmd=['new','--structure',str(path),'--project',str(root/mode)]
                real_run=v62_setup.subprocess.run
                def freeze(argv,**kwargs):
                    if 'prepare' in argv:
                        with patch.object(project_console,'load_site',return_value=site),patch.object(sys,'argv',argv[2:]):
                            project_console.main()
                    else:
                        return real_run(argv,**kwargs)
                with patch.object(v62_setup,'load_site',return_value=site),patch.object(v62_setup,'check_model'), \
                        patch.object(v62_setup.subprocess,'run',side_effect=freeze):
                    with self.assertRaisesRegex(ValueError,'重复'):
                        v62_setup.main(cmd+['--solvent','methanol'])
                    v62_setup.main(cmd)
                cfg=json.loads((root/mode/'job.json').read_bytes())
                self.assertEqual((cfg['cores'], cfg['v62']['N_sph'], cfg['v62']['N_dft']),
                                 (8, 40 if mode=='v62' else 60, 6))
                self.assertEqual(cfg.get('hbond_profile','off'),q.profile(mode))
                self.assertEqual((root/mode/'inputs/Glc.sdf').read_bytes(),raw['sdf'].encode())
                self.assertFalse((root/mode/'提交记录.json').exists())

    @unittest.skipUnless(Chem,'RDKit not installed')
    def test_workbench_exports_reviewed_choices(self):
        try:
            from playwright.sync_api import expect
        except ImportError:
            self.skipTest('Playwright not installed')
        import desktop_host
        root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with desktop_host.session(root,headless=True) as (page,windows,_):
            page.set_default_timeout(8000)
            page.click('[data-target="pbs"]')
            page.select_option('#pbsProtocol','v62_polyol')
            expect(page.locator('#legacyPlan')).to_be_hidden()
            expect(page.locator('#pbsPlanSave')).to_be_disabled()
            page.locator('#customFiles').set_input_files(dict(name='Diol.sdf',mimeType='chemical/x-mdl-sdfile',
                                                              buffer=structure().encode()))
            page.fill('#pbsCID','Diol')
            page.select_option('#pbsSolvent','dmso')
            expect(page.locator('#pbsPreview')).to_contain_text('SPH ≤ 60')
            with page.expect_download() as started:
                page.click('#pbsPlanSave')
            cid,data,plan=q.decode(started.value.path().read_bytes())
            self.assertEqual((cid,plan),('Diol',q.options('v62_polyol','dmso',6)))
            self.assertIn(b'M  END',data)
            page.select_option('#pbsProtocol','v62')
            expect(page.locator('#pbsPreview')).to_contain_text('SPH ≤ 40')
            page.click('[data-target="local"]')
            expect(page.locator('#pbsV62')).to_be_hidden()
            expect(page.locator('#legacyPlan')).to_be_visible()
            self.assertFalse(windows)
