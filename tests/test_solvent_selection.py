"""V3.1 solvent input/identity regressions; no real electronic calculation."""
import configparser
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import nmrflow as nf
import project_console as pc
import protocol_options as po
import solvent_options as so
import module_options as mo
import annpra_nmr
import web_studio
from test_nmrflow import gaussian


class SolventSelectionChecks(unittest.TestCase):
    def cfg(self):
        return json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))

    def test_default_is_cpcm_chloroform_without_basis_change(self):
        cfg=self.cfg();text=nf.orca_input(cfg)
        self.assertIn('CPCM(chloroform)',text)
        self.assertIn('wB97M-V def2-TZVP def2/J RIJCOSX',text)
        self.assertEqual(so.metadata(cfg),{'model':'CPCM','solvent':'chloroform'})

    def test_all_solvents_reach_orca_and_three_gaussian_inputs(self):
        for name,(_,gaussian_name,orca_name,_) in so.SOLVENTS.items():
            for profile in po.NMR_PROFILES:
                with self.subTest(solvent=name,profile=profile):
                    cfg=self.cfg();cfg['solvent']=name
                    if name not in so.CREST_ALPB_SOLVENTS:
                        cfg['sampling_solvation']='none'
                    po.apply_choices(cfg,profile)
                    nf.validate_config(cfg)
                    self.assertEqual(nf.orca_input(cfg).count('CPCM('+orca_name+')'),1)
                    for method in ('01','02','03'):
                        raw=(nf.ROOT/'resources'/('06_tem'+method+'_nmr.gjf')).read_text()
                        text=po.nmr_text(raw,cfg)
                        self.assertIn('Solvent='+gaussian_name,text)
                        self.assertEqual(text.count('G09Defaults'),1 if profile=='legacy_pcm_g09' else 0)
                    self.assertTrue(all(any('calibration solvent' in s for s in b['differences'])
                                        for b in cfg['postprocessing']) if name!='chloroform' else True)

    def test_deuterated_and_chinese_aliases_are_whitelisted(self):
        for alias,name in [('CDCl3','chloroform'),('DMSO-d6','dmso'),('MeOH','methanol'),
                           ('CD3OD','methanol'),('丙酮','acetone'),('D2O','water'),
                           ('CD3CN','acetonitrile'),('C6D6','benzene'),('THF-d8','thf'),('CD2Cl2','dichloromethane'),('','chloroform')]:
            self.assertEqual(so.canonical_solvent(alias),name)
        for value in ['dmso) opt','water\n! HF',None,'not-a-solvent']:
            with self.assertRaises(ValueError):so.canonical_solvent(value)

    def test_studio_solvents_and_crest_alpb_capability(self):
        expected = {'chloroform': 'chcl3', 'dmso': 'dmso', 'methanol': 'methanol',
                    'acetone': 'acetone', 'water': 'water', 'acetonitrile': 'acetonitrile',
                    'benzene': 'benzene', 'thf': 'thf', 'dichloromethane': 'ch2cl2', 'dmf': 'dmf'}
        self.assertEqual(set(so.SOLVENTS), set(expected) | {'pyridine'})
        self.assertEqual(so.CREST_ALPB_SOLVENTS, expected)
        dropdown = web_studio.PAGE.split('<select id="solvent">', 1)[1].split('</select>', 1)[0]
        self.assertEqual(set(re.findall(r'<option value="([^"]+)"', dropdown)), set(so.SOLVENTS))
        for value in ('pyridine', 'C5D5N', '吡啶'):
            with self.subTest(solvent=value):
                self.assertEqual(so.canonical_solvent(value), 'pyridine')
                with self.assertRaisesRegex(ValueError, 'sampling_solvation = none'):
                    nf.validate_config(dict(self.cfg(), solvent=value, sampling_solvation='alpb'))

    def test_legacy_config_without_marker_still_renders_gas_orca(self):
        cfg=self.cfg();cfg.pop('orca_solvation')
        text=nf.orca_input(cfg)
        self.assertNotIn('CPCM',text)
        self.assertTrue(text.startswith('! wB97M-V def2-TZVP def2/J RIJCOSX SCFConvForced NOTRAH noautostart miniprint nopop \n'))
        self.assertTrue(text.endswith('\n*'))
        self.assertEqual(so.metadata(cfg),{'model':'gas','solvent':None})
        po.apply_choices(cfg)
        self.assertNotIn('orca_solvation',cfg)
        self.assertTrue(any('gas ORCA' in d for d in cfg['postprocessing'][0]['differences']))

    def test_method04_actual_input_stays_gas_for_every_solvent(self):
        geom=[['C',0,0,0],['H',0,0,1]];rendered=[]
        for name in so.SOLVENTS:
            cfg=self.cfg();cfg['solvent']=name;cfg['modules']=dict(mo.DEFAULT_MODULES,ann_pra=True)
            po.apply_choices(cfg)
            with tempfile.TemporaryDirectory() as folder:
                def fake(argv,cwd,log,env=None,stdin=None):
                    self.assertNotIn('SCRF',stdin.upper());self.assertNotIn('CPCM',stdin.upper())
                    self.assertIn('mPW1PW91/6-31G(d)',stdin)
                    rendered.append(stdin)
                    Path(log).write_text(gaussian(geom),encoding='utf-8')
                work=Path(folder)/'A/conformers/c0001/nmr04'
                with patch.object(nf,'command',side_effect=fake):
                    nf.quantum(nf.ROOT/annpra_nmr.TEMPLATE,geom,cfg,work,'annpra_nmr')
        self.assertEqual(len(set(rendered)),1)

    def test_ini_before_start_updates_previews_and_started_project_rejects_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);cfg=self.cfg();cfg.update(output='raw',candidates=[{'id':'A','input':'A.xyz'}])
            cfg['modules']=dict(mo.DEFAULT_MODULES,ann_pra=True);po.apply_choices(cfg)
            (root/'A.xyz').write_text('1\nfixture\nC 0 0 0\n')
            (root/'job.json').write_text(json.dumps(cfg),encoding='utf-8')
            (root/'project.ini').write_text(pc.settings_text(cfg).replace('solvent = chloroform','solvent = DMSO'),encoding='utf-8')
            _,cfg,_=pc.sync(root)
            self.assertEqual(cfg['solvent'],'dmso')
            previews=root/'参数预览'
            self.assertIn('CPCM(dmso)',(previews/'ORCA_单点_模板_含坐标占位符.inp').read_text(encoding='utf-8'))
            for mid in ('01','02','03'):
                self.assertIn('Solvent=DiMethylSulfoxide',(previews/('NMR_'+mid+'_模板_含坐标占位符.gjf')).read_text(encoding='utf-8'))
            self.assertNotIn('SCRF',(previews/'NMR_04_模板_含坐标占位符.gjf').read_text(encoding='utf-8').upper())
            resolved=json.loads(json.dumps(cfg));resolved['output']=str(root/'raw');resolved['candidates'][0]['input']=str(root/'A.xyz')
            nf.save(root/'raw/A/state.json',{'identity':{'config':nf.calculation_config(resolved)}})
            ini=root/'project.ini';before=(root/'job.json').read_bytes()
            ini.write_text(ini.read_text(encoding='utf-8').replace('DMSO','water'),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'计算配置发生变化'):pc.sync(root)
            self.assertEqual((root/'job.json').read_bytes(),before)

    def test_existing_orca_receipt_cannot_be_reused_for_another_solvent(self):
        cfg=self.cfg();geom=[['H',0,0,0],['H',0,0,.74]]
        with tempfile.TemporaryDirectory() as folder:
            work=Path(folder)/'A/conformers/c0001/sp'
            def fake(argv,cwd,log,env=None,stdin=None):
                Path(log).write_text('FINAL SINGLE POINT ENERGY -1.0\nORCA TERMINATED NORMALLY\n')
            with patch.object(nf,'command',side_effect=fake) as command:
                nf.orca_sp(geom,cfg,work)
                cfg['solvent']='water'
                with self.assertRaisesRegex(ValueError,'ORCA stage changed'):nf.orca_sp(geom,cfg,work)
                self.assertEqual(command.call_count,1)
