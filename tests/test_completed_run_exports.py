"""Real export/rendering paths for heteroatom spectra and Gaussian terminators."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import nmrflow as nf
import module_options as mo
import protocol_options as po
import annpra_nmr
import spectrum
from test_nmrflow import gaussian


class CompletedRunExportChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
        self.cfg.update(candidates=[{'id':'A','input':'A.xyz'}],
                        modules=dict(mo.DEFAULT_MODULES,ann_pra=True),
                        module_analysis=dict(mo.DEFAULT_ANALYSIS))
        po.apply_choices(self.cfg)
        # Gaussian writes shielding for every element, including those not plotted.
        self.geom = [['C',0.,0.,0.],['H',1.,0.,0.],['O',0.,1.,0.],['N',0.,0.,1.]]

    def test_all_four_branches_export_with_heteroatoms_and_preserve_raw_shielding(self):
        out = self.root/'raw'
        logs = {}
        for mid in self.cfg['methods']:
            directory = out/'A/conformers/c0001'/('nmr'+mid)
            directory.mkdir(parents=True)
            log = directory/'job.log'
            log.write_text(gaussian(self.geom),encoding='utf-8')
            log.with_suffix('.gjf').write_text('# receipt fixture\n',encoding='utf-8')
            nf.save(directory/'receipt.json',{'stage':'annpra_nmr' if mid=='04' else 'nmr',
                    'input_sha256':nf.digest(log.with_suffix('.gjf')),'output_sha256':nf.digest(log)})
            logs[mid] = str(log)
        nf.save(out/'A/conformers.json',{'records':[{'id':'c0001','geometry':self.geom,
                'nmr_weight':1.,'nmr':logs}],'nmr_ids':['c0001']})
        (self.root/'assignments.csv').write_text(
            'candidate,signal,atoms,hybridization,carbon_type,heavy_atom\n'
            'A,C1,1,sp3,sp3-CH3,None\n',encoding='utf-8')
        before = {str(f):nf.digest(f) for f in out.rglob('*.log')}
        spectrum.export_all(self.cfg,out,self.root)
        final = out/'module_exports/spectra'
        meta = json.loads((final/'spectrum_protocol.json').read_text(encoding='utf-8'))
        self.assertEqual({(x['method'],x['nucleus']) for x in meta['drawn']},
                         {(m,n) for m in ['01','02','04'] for n in ['1H','13C']} | {('03','13C')})
        self.assertEqual(meta['skipped'],[])
        for item in meta['traces']:
            self.assertEqual(ET.parse(final/item['image']).getroot().tag,
                             '{http://www.w3.org/2000/svg}svg')
        for mid in self.cfg['methods']:
            raw = spectrum.weighted_shielding(self.cfg,out,mid)['A']
            self.assertEqual({row[0] for row in raw.values()},{'C','H','O','N'})
            delta,_,_ = spectrum._delta_table(self.cfg,out,mid,{('A',1):('sp3-CH3','None')})
            self.assertTrue(all(row[0] in {'H','C'} for row in delta['A'].values()))
        self.assertEqual(before,{str(f):nf.digest(f) for f in out.rglob('*.log')})

    def test_annpra_input_has_blank_coordinate_terminator_and_reuses_receipt(self):
        def fake_command(argv,cwd,log,env=None,stdin=None):
            self.assertTrue(stdin.endswith('\n\n'),repr(stdin[-80:]))
            self.assertNotIn('SCRF',stdin.upper())
            self.assertIn('mPW1PW91/6-31G(d)',stdin)
            Path(log).write_text(gaussian(self.geom),encoding='utf-8')
        for ending in ['', '\n', '\n\n']:
            with self.subTest(ending=repr(ending)):
                template=self.root/('template_'+str(len(ending))+'.gjf')
                template.write_text((nf.ROOT/annpra_nmr.TEMPLATE).read_text().rstrip()+ending,encoding='utf-8')
                directory=self.root/('nmr04_'+str(len(ending)))
                with patch.object(nf,'command',side_effect=fake_command) as command:
                    nf.quantum(template,self.geom,self.cfg,directory,'annpra_nmr')
                    nf.quantum(template,self.geom,self.cfg,directory,'annpra_nmr')
                self.assertEqual(command.call_count,1)
