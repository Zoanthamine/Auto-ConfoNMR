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
    def test_core_override_rejected_outside_direct_creation(self):
        from contextlib import redirect_stderr
        from io import StringIO
        import project_console
        for args in (['submit','existing','--cores','16'],
                     ['prepare','new','--from-export','plan.json','--cores','16'],
                     ['prepare','new','--inputs','A.sdf','--cores','1']):
            with patch.object(sys,'argv',['project_console.py',*args]), redirect_stderr(StringIO()), \
                    patch.object(project_console,'prepare') as prepare, self.assertRaises(SystemExit) as failure:
                project_console.main()
            self.assertEqual(failure.exception.code, 2)
            prepare.assert_not_called()

    def test_explicit_cpu_format(self):
        plan = dict(format=q.FORMAT_CORES, candidate='G1', mode='v62', solvent='dmso', n_dft=6,
                    sdf='x\nM  END\n$$$$\n')
        self.assertRaises(ValueError, q.decode, json.dumps(plan).encode())
        for n in [True, 1, 0, None, 16.0, '16', 1000001, -2]:
            self.assertRaises(ValueError,q.decode,json.dumps(dict(plan,cores=n)).encode())
        for n in (8,12,16,32):
            self.assertEqual(q.decode(json.dumps(dict(plan,cores=n)).encode())[2]['cores'],n)

    def test_payload_shape_and_ranges(self):
        data = dict(format=q.FORMAT, candidate='G1', mode='v62_polyol', solvent='dmso', n_dft=6,
                    sdf='x\nM  END\n$$$$\n')
        self.assertEqual(q.decode(json.dumps(data).encode())[2]['n_dft'],6)
        for diff in [dict(candidate='../up'),dict(candidate='x\n'),dict(n_dft=True),dict(n_dft=0),
                     dict(n_dft=2.5),dict(n_dft=10000),dict(solvent='pyridine'),dict(solvent={}),
                     dict(mode='quick'),dict(cores=16),dict(sdf=data['sdf']*2),dict(output='remote'),dict(software={})]:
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
            for mode, cores in ((m, k) for m in q.MODES for k in (8, 12, 16, 32)):
                project = root/(mode+str(cores))
                raw=dict(format=q.FORMAT,candidate='Glc',mode=mode,solvent='dmso',n_dft=6,sdf=structure())
                if cores in (12,32):
                    raw.update(format=q.FORMAT_CORES,cores=cores)
                path=root/'plan.json'
                path.write_text(json.dumps(raw))
                cmd=['new','--structure',str(path),'--project',str(project)]
                if cores == 16:
                    cmd += ['--cores', str(cores)]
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
                    if cores in (12,32):
                        with self.assertRaisesRegex(ValueError,'核数'):
                            v62_setup.main(cmd+['--cores','8'])
                    v62_setup.main(cmd)
                cfg=json.loads((project/'job.json').read_bytes())
                self.assertEqual((cfg['cores'], cfg['v62']['N_sph'], cfg['v62']['N_dft']),
                                 (cores, 40 if mode=='v62' else 60, 6))
                self.assertEqual(cfg.get('hbond_profile','off'),q.profile(mode))
                self.assertEqual((project/'inputs/Glc.sdf').read_bytes(),raw['sdf'].encode())
                self.assertFalse((project/'提交记录.json').exists())
                self.check_budget(site, project, cfg, cores)
                import pbs_preflight
                pbs_preflight._v62_decks(project, cfg)
                preview = project/'参数预览/ORCA_补救频率_模板_含坐标占位符.inp'
                original = preview.read_bytes()
                self.assertEqual(len(list(preview.parent.glob('*.inp'))), 7)
                self.assertIn(b'DEFGRID3 Freq', original)
                preview.write_bytes(original.replace(b'DEFGRID3 Freq', b'Freq'))
                with self.assertRaisesRegex(ValueError, 'preflight mismatch'):
                    pbs_preflight._v62_decks(project, cfg)
                preview.write_bytes(original)
                mol = Chem.MolFromMolBlock(raw['sdf'], removeHs=False)
                for reported in (cores, 8 if cores != 8 else 16):
                    slot = root/(project.name+'-dry-'+str(reported))
                    slot.mkdir()
                    msg = ('Version 3.1.0\nDry run was requested\n--v4 : iMTD-sMTD\n'
                           f'CREST terminated normally\nCPUs / threads : {reported}\nSolvent : dmso')
                    with patch.object(pbs_preflight, '_run', return_value=msg) as dry:
                        if reported != cores:
                            with self.assertRaises(ValueError):
                                pbs_preflight._dry(project, slot, cfg, mol)
                        else:
                            pbs_preflight._dry(project, slot, cfg, mol)
                        args = dry.call_args.args
                        self.assertIn(f'OMP_NUM_THREADS={cores}', args)
                        self.assertEqual(args[args.index('-T')+1], str(cores))

    def check_budget(self, site, project, cfg, cores):
        from cluster_config import scheduler_arguments
        import nmrflow
        import project_config_reader
        _, reviewed, _ = project_config_reader.read_project(project, rules=nmrflow.project_rules(), frozen=False)
        self.assertEqual(reviewed['cores'], cores)
        self.assertEqual(reviewed['memory_gb'], 60)
        self.assertEqual(reviewed['orca_maxcore_mb'], 1536 if cores==32 else 3000)
        self.assertEqual(cfg['cores'], cores)
        self.assertIn(f'cores = {cores}\n', (project/'project.ini').read_text(encoding='utf8'))
        for template in ('nodes=1:ppn={cores}', 'select=1:ncpus={cores}'):
            custom = dict(site, scheduler=dict(site['scheduler'], node_resource=template))
            self.assertIn(template.format(cores=cores), scheduler_arguments(custom, cfg))

    @unittest.skipUnless(Chem,'RDKit not installed')
    def test_legacy_cli_follows_explicit_budget(self):
        import project_console
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        site=json.loads((v62_setup.ROOT/'config/cluster.example.json').read_bytes())
        site.update(resource_bundle=str(root), python=sys.executable)
        (root/'isostat').write_text('dummy')
        source=root/'Diol.sdf'
        source.write_text(structure())
        for cores in (8,16):
            project=root/('legacy'+str(cores))
            args=['project_console.py','prepare',str(project),'--inputs',str(source),
                  '--task-preset','economy_nmr']
            if cores==16:
                args += ['--cores','16']
            with patch.object(project_console,'load_site',return_value=site),patch.object(sys,'argv',args):
                project_console.main()
            cfg=json.loads((project/'job.json').read_bytes())
            self.assertNotIn('v62',cfg)
            self.check_budget(site, project, cfg, cores)
            self.assertFalse((project/'提交记录.json').exists())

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
            expect(page.locator('#pbsCores')).to_have_value('8')
            expect(page.locator('#pbsCustomCores')).to_be_hidden()
            self.assertEqual(json.loads(started.value.path().read_bytes())['format'],q.FORMAT)
            for option, n in [('16',16),('custom',12)]:
                page.select_option('#pbsCores',option)
                if option=='custom':
                    expect(page.locator('#pbsCustomCores')).to_be_visible()
                    for bad in ('','0','1','2.5','-2','1e1','1000001'):
                        page.fill('#pbsCustomCores',bad)
                        expect(page.locator('#pbsPlanSave')).to_be_disabled()
                    page.fill('#pbsCustomCores',str(n))
                expect(page.locator('#pbsCoreBadge')).to_contain_text(f'{n} CPU')
                expect(page.locator('#pbsPreview')).to_contain_text(f'{n} CPU')
                with page.expect_download() as saved:
                    page.click('#pbsPlanSave')
                raw=saved.value.path().read_bytes()
                self.assertEqual(json.loads(raw)['format'],q.FORMAT_CORES)
                self.assertEqual(q.decode(raw)[2],q.options('v62_polyol','dmso',6,n))
            page.select_option('#pbsProtocol','v62')
            expect(page.locator('#pbsPreview')).to_contain_text('SPH ≤ 40')
            page.click('[data-target="local"]')
            expect(page.locator('#pbsV62')).to_be_hidden()
            expect(page.locator('#legacyPlan')).to_be_visible()
            self.assertFalse(windows)
