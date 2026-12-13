"""Cross-module regressions using synthetic logs, real receipts and public entries."""
import configparser
import contextlib
import io
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ann_pra
import annpra_nmr
import experiment_batch as batch
import module_options as mo
import nmrflow as nf
import postprocess as pp
import project_console as pc
import protocol_options as po
import spectrum
from test_nmrflow import gaussian


class IntegratedModuleChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
        self.cfg.update(output='raw',candidates=[{'id':'A','input':'A.xyz'}],
                        modules=dict(mo.DEFAULT_MODULES,ann_pra=True),
                        module_analysis=dict(mo.DEFAULT_ANALYSIS))
        po.apply_choices(self.cfg)
        self.geom = [['C',i*1.5,0.,0.] for i in range(4)]+[['H',0.,1.,0.],['H',1.,1.,0.],['H',2.,1.,0.]]
        (self.root/'A.xyz').write_text(nf.xyz_text(self.geom),encoding='utf-8')

    def completed(self, two_candidates=False):
        if two_candidates:
            self.cfg['candidates'].append({'id':'B','input':'B.xyz'})
            (self.root/'B.xyz').write_text(nf.xyz_text(self.geom),encoding='utf-8')
        cfg=json.loads(json.dumps(self.cfg));out=self.root/cfg['output'];cfg['output']=str(out)
        for candidate in cfg['candidates']:
            candidate['input']=str(self.root/candidate['input'])
        for candidate in cfg['candidates']:
            cid=candidate['id'];logs={}
            for method in cfg['methods']:
                folder=out/cid/'conformers/c0001'/('nmr'+method);folder.mkdir(parents=True)
                log=folder/'job.log';log.write_text(gaussian(self.geom),encoding='utf-8')
                log.with_suffix('.gjf').write_text('# synthetic receipt fixture\n',encoding='utf-8')
                nf.save(folder/'receipt.json',{'stage':'annpra_nmr' if method=='04' else 'nmr',
                      'input_sha256':nf.digest(log.with_suffix('.gjf')),'output_sha256':nf.digest(log)})
                logs[method]=str(log)
            nf.save(out/cid/'conformers.json',{'config':cfg,'candidate':cid,
                    'records':[{'id':'c0001','geometry':self.geom,'weight':1.,'nmr_weight':1.,
                                'gibbs_hartree':-40.,'nmr':logs}],
                    'nmr_ids':['c0001'],'coverage_within_computed_ensemble':1.,'ensemble_total':1,'dft_selected':1})
            nf.save(out/cid/'state.json',{'status':'complete','identity':{'config':nf.calculation_config(cfg)}})
        return cfg,out

    def experiment(self,name='experiment.csv',offset=0.):
        (self.root/name).write_text('signal,nucleus,ppm\n'+''.join(
            'C{},C,{}\n'.format(i,v+offset) for i,v in enumerate([20.,45.,90.,150.],1)),encoding='utf-8')
        (self.root/'assignments.csv').write_text('candidate,signal,atoms,hybridization,carbon_type,heavy_atom\n'+''.join(
            '{},C{},{},sp3,sp3-CH3,None\n'.format(c['id'],i,i)
            for c in self.cfg['candidates'] for i in range(1,5)),encoding='utf-8')

    def test_fourth_method_preview_uses_gas_template(self):
        pc.preview_inputs(self.root,self.cfg,nf.ROOT)
        route=(self.root/'参数预览/NMR_04_模板_含坐标占位符.gjf').read_text(encoding='utf-8')
        self.assertIn('mPW1PW91/6-31G(d)',route)
        self.assertNotIn('SCRF',route.upper())
        self.assertEqual(po.method_map(self.cfg)['04'],('mPW1PW91','6-31G(d)','dp4plus'))

    def test_ini_enable_disable_annpra_reconciles_method04(self):
        cfg=json.loads(json.dumps(self.cfg));cfg['modules']['ann_pra']=False;po.apply_choices(cfg)
        parser=configparser.ConfigParser();parser.read_string(mo.settings_text(cfg))
        parser.set('模块','ann_pra','true');mo.read_settings(parser,cfg)
        self.assertEqual(cfg['methods'].count('04'),1)
        self.assertEqual([b['method'] for b in cfg['postprocessing']].count('04'),1)
        parser.set('模块','ann_pra','false');mo.read_settings(parser,cfg)
        self.assertNotIn('04',cfg['methods'])
        self.assertNotIn('04',[b['method'] for b in cfg['postprocessing']])

    def test_real_sync_enables_ann_and_preserves_comparison_switch(self):
        cfg=json.loads(json.dumps(self.cfg));cfg['modules']['ann_pra']=False;po.apply_choices(cfg)
        (self.root/'job.json').write_text(json.dumps(cfg),encoding='utf-8')
        parser=configparser.ConfigParser(interpolation=None);parser.read_string(pc.settings_text(cfg))
        parser.set('模块','ann_pra','true');parser.set('对比','allow_exploratory','false')
        with (self.root/'project.ini').open('w',encoding='utf-8') as stream:parser.write(stream)
        _,synced,_=pc.sync(self.root)
        self.assertIn('04',synced['methods'])
        self.assertTrue(all(not branch['allow_exploratory'] for branch in synced['postprocessing']))

    def test_started_job_still_rejects_changed_ann_switch(self):
        self.completed()
        (self.root/'job.json').write_text(json.dumps(self.cfg),encoding='utf-8')
        parser=configparser.ConfigParser(interpolation=None);parser.read_string(pc.settings_text(self.cfg))
        parser.set('模块','ann_pra','false')
        with (self.root/'project.ini').open('w',encoding='utf-8') as stream:parser.write(stream)
        before=(self.root/'job.json').read_bytes()
        with self.assertRaisesRegex(ValueError,'已有计算记录'):
            pc.sync(self.root)
        self.assertEqual((self.root/'job.json').read_bytes(),before)

    def test_real_fourth_receipt_verified_and_tampering_rejected(self):
        cfg,out=self.completed()
        values=annpra_nmr.shielding(cfg,out)
        self.assertEqual(len(values['A']),len(self.geom))
        manifest=json.loads((out/'A/conformers.json').read_text(encoding='utf-8'))
        log=Path(manifest['records'][0]['nmr']['04'])
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            pp.verify_nmr_source(log,'01')
        log.with_suffix('.gjf').write_text('tampered',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            annpra_nmr.shielding(cfg,out)

    def test_quantum_fourth_stage_requires_complete_shieldings(self):
        folder=self.root/'A/conformers/c0001/nmr04'
        def incomplete(argv,cwd,log,**kwargs):
            Path(log).write_text(gaussian(self.geom,'freq'),encoding='utf-8')
        with patch.object(nf,'command',side_effect=incomplete):
            with self.assertRaisesRegex(ValueError,'incomplete shielding'):
                nf.quantum(nf.ROOT/annpra_nmr.TEMPLATE,self.geom,self.cfg,folder,'annpra_nmr')
        self.assertFalse((folder/'receipt.json').exists())

    def test_spectrum_does_not_silently_skip_a_corrupt_method04(self):
        cfg,out=self.completed()
        manifest=json.loads((out/'A/conformers.json').read_text(encoding='utf-8'))
        log=Path(manifest['records'][0]['nmr']['04'])
        log.with_suffix('.gjf').write_text('corrupted input',encoding='utf-8')
        final=out/'module_exports/spectra';final.mkdir(parents=True)
        (final/'previous.txt').write_text('retained',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            spectrum.export_all(cfg,out,self.root)
        self.assertEqual((final/'previous.txt').read_text(encoding='utf-8'),'retained')

    def test_simulated_coupling_rechecks_hashes_before_using_J(self):
        cfg,out=self.completed();cfg['modules']['coupling']=True
        manifest_path=out/'A/conformers.json';manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest['config']=cfg
        folder=out/'A/conformers/c0001/coupling';folder.mkdir()
        log=folder/'job.log';log.write_text('synthetic coupling output')
        log.with_suffix('.gjf').write_text('# synthetic coupling input')
        nf.save(folder/'receipt.json',{'stage':'coupling','input_sha256':nf.digest(log.with_suffix('.gjf')),'output_sha256':nf.digest(log)})
        manifest['records'][0]['coupling']={'coupling':str(log)};nf.save(manifest_path,manifest)
        with patch.object(spectrum,'gaussian_read',return_value={'geometry':self.geom,'fc_hz':{'5,6':7.,'5,7':7.,'6,7':7.}}):
            self.assertTrue(spectrum.weighted_coupling(cfg,out)['A'])
            log.write_text('changed')
            with self.assertRaisesRegex(ValueError,'J receipt'):
                spectrum.weighted_coupling(cfg,out)

    def test_raw_single_without_experiment_keeps_calculation_successful(self):
        cfg,out=self.completed()
        cfg['auto_assign_unassigned'] = True
        nf.execute('post',cfg,out,self.root)
        status=json.loads((out/'module_exports/ann_pra/annpra_status.json').read_text(encoding='utf-8'))
        self.assertEqual(status['status'],'awaiting_experimental_data')
        self.assertTrue((out/'exports/weighted_shielding.csv').exists())
        self.assertTrue((out/'module_exports/spectra/A_04_13C_simulated.svg').exists())
        from diagnostic_report import collect
        self.assertEqual([item['candidate'] for item in collect(out/'exports')['structures_3d']], ['A'])

    def test_single_candidate_with_experiment_outputs_ann_without_probabilities(self):
        cfg,out=self.completed();self.experiment()
        nf.execute('post',cfg,out,self.root)
        results=json.loads((out/'exports/comparison_results.json').read_text(encoding='utf-8'))
        self.assertEqual(len(results['statistics']),4)
        self.assertTrue(all(s['status']=='single_candidate_relative_comparison_not_applicable'
                            and 'result' not in s for s in results['statistics'].values()))
        summary=pp.table(out/'module_exports/ann_pra/annpra_summary.csv')[0]
        self.assertIn(summary['annpra_classification'],('correct','incorrect'))
        self.assertGreaterEqual(float(summary['annpra_correct_class_score']),0.)
        self.assertLessEqual(float(summary['annpra_correct_class_score']),1.)
        protocol=json.loads((out/'module_exports/ann_pra/annpra_protocol.json').read_text(encoding='utf-8'))
        self.assertEqual(protocol['method'],'04')
        self.assertEqual(len(protocol['network']['sha256']),64)
        import openpyxl
        book=openpyxl.load_workbook(out/'exports/dp4plus_method01_exploratory.xlsx')
        self.assertIn('Single_candidate_input', book.sheetnames)
        self.assertEqual(json.loads(dict(book['Protocol_metadata'].values)['TMS']),
                         {'C': 191.8565, 'H': 32.4212})
        book.close()
        book=openpyxl.load_workbook(out/'exports/dp4plus_method04_exploratory.xlsx')
        self.assertIn('Single_candidate_input',book.sheetnames)
        self.assertFalse(any(cell.data_type=='f' for sheet in book for row in sheet for cell in row))
        book.close()

    def test_two_candidates_four_workbooks(self):
        cfg,out=self.completed(two_candidates=True);self.experiment()
        assets=nf.ROOT/'confonmr-resources/upstream'
        if not assets.is_dir():
            assets=nf.ROOT/'upstream'
        self.assertTrue(all((assets/name).is_file() for name in ('DP4plus.xlsx','STS.xlsx')))
        resources=self.root/'workbook_resources';(resources/'upstream').mkdir(parents=True)
        for name in ('calibration.json', 'b97_3c_stx150.json'):
            shutil.copy2(nf.ROOT/name, resources/name)
        for name in ('DP4plus.xlsx','STS.xlsx'):
            shutil.copy2(assets/name,resources/'upstream'/name)
        with patch.object(pp,'ROOT',resources):
            pp.export(cfg,out,self.root)
        self.assertEqual(len(list((out/'exports').glob('*.xlsx'))),4)
        import openpyxl
        book=openpyxl.load_workbook(out/'exports/dp4plus_method01_exploratory.xlsx')
        self.assertIn('STX150_input', book.sheetnames)
        self.assertEqual(json.loads(dict(book['Protocol_metadata'].values)['TMS']),
                         {'C': 191.8565, 'H': 32.4212})
        book.close()
        book=openpyxl.load_workbook(out/'exports/dp4plus_method04_exploratory.xlsx')
        self.assertIn('STX150_input', book.sheetnames)
        self.assertIn('Gas Phase',str(list(book['Protocol_metadata'].values)))
        book.close()

    def test_formal_03_keeps_ann_and_spectra_separate_for_two_samples(self):
        cfg,out=self.completed()
        self.experiment('experiment_upper.csv');self.experiment('experiment_lower.csv',8.)
        (self.root/'job.json').write_text(json.dumps(self.cfg),encoding='utf-8')
        (self.root/'project.ini').write_text(pc.settings_text(self.cfg),encoding='utf-8')
        with patch.object(pc,'queue_guard'),contextlib.redirect_stdout(io.StringIO()):
            result=pc.compare(self.root)
        self.assertEqual(result['status'],'complete')
        hashes=[]
        for sample in result['samples']:
            folder=self.root/sample['result']
            protocol=json.loads((folder/'module_exports/ann_pra/annpra_protocol.json').read_text(encoding='utf-8'))
            hashes.append(protocol['inputs_sha256']['experiment'])
            self.assertTrue((folder/'module_exports/spectra/13C_experimental.svg').exists())
            self.assertTrue((folder/'module_exports/spectra/A_04_13C_simulated.svg').exists())
        self.assertNotEqual(*hashes)
        collected=batch.collect_comparisons(self.root)
        self.assertEqual(len(collected),2)
        self.assertEqual(len(list((self.root/'最终结果/实验比较').rglob('annpra_summary.csv'))),2)


class SpectrumPhysicsChecks(unittest.TestCase):
    def test_equivalent_A2_does_not_split_itself(self):
        atoms={1:('H',1.),2:('H',1.)}
        builders,pairs=spectrum.proton_builders(atoms,{'1,2':7.})
        self.assertEqual(builders,[(1.,[]),(1.,[])])

    def test_declared_methyl_gives_external_quartet(self):
        atoms={1:('H',1.),2:('H',1.01),3:('H',.99),4:('H',4.)}
        matrix={'1,2':-12.,'1,3':-12.,'2,3':-12.,'1,4':7.,'2,4':7.,'3,4':7.}
        builders,_=spectrum.proton_builders(atoms,matrix,[[1,2,3]])
        self.assertEqual(builders[-1],(4.,[7.,7.,7.]))
        x,y=spectrum.multiplet(*builders[-1],600.,.3)
        self.assertEqual(y,[.125,.375,.375,.125])
        self.assertEqual(len(builders[0][1]),1)

    def test_one_hz_peak_has_one_hz_width_even_on_full_carbon_axis(self):
        xs,ys,_,_,_=spectrum._trace([(20.,[]),(200.,[])],600.,.3,1.,'13C')
        width=1./spectrum.nucleus_field(600.,'13C')
        center=xs.index(20.);half=xs.index(20.+width/2)
        self.assertAlmostEqual(ys[half]/ys[center],.5,places=5)

    def test_CH_csv_generates_both_experimental_nuclei(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'experiment.csv').write_text('signal,nucleus,ppm\nH1,H,1.2\nC1,C,35\n')
            (root/'assignments.csv').write_text('candidate,signal,atoms\nA,H1,2\nA,C1,1\n')
            cfg={'experiment':'experiment.csv','assignments':'assignments.csv'}
            self.assertEqual(spectrum.experimental_lines(cfg,root,'A','1H'),[(1.2,[])])
            self.assertEqual(spectrum.experimental_lines(cfg,root,'A','13C'),[(35.,[])])

    def test_many_equal_couplings_merge_without_exponential_growth(self):
        x,y=spectrum.multiplet(3.,[7.]*30,600.,.3)
        self.assertLess(len(x),1000)
        self.assertAlmostEqual(sum(y),1.)
