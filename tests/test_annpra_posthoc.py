"""Post-hoc single-candidate ANN-PRA; never starts a quantum program."""
import configparser
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_v30_integration_fixes as integration_fixture
import nmrflow as nf
import project_console as pc
import ann_pra
import annpra_posthoc


class AnnPraPosthocChecks(unittest.TestCase):
    def setUp(self):
        self.fixture = integration_fixture.IntegratedModuleChecks(methodName='test_fourth_method_preview_uses_gas_template')
        self.fixture.setUp()
        self.addCleanup(self.fixture.temp.cleanup)
        self.root=self.fixture.root
        self.cfg,self.out=self.fixture.completed()
        self.fixture.experiment()
        self.settings=configparser.ConfigParser(interpolation=None)
        self.settings.read_string(pc.settings_text(self.cfg))
        (self.root/'project.ini').write_text(pc.settings_text(self.cfg),encoding='utf-8')
        (self.root/'job.json').write_text(json.dumps(self.cfg),encoding='utf-8')

    def test_one_candidate_carbon_only_no_jobs_no_calculation_edits(self):
        before=(self.root/'job.json').read_bytes()
        with patch.object(nf,'command',side_effect=AssertionError('no computation')):
            result=annpra_posthoc.run(self.root,self.cfg,self.settings)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(len(result['samples']),1)
        folder=self.root/result['samples'][0]['result']
        status=json.loads((folder/'annpra_status.json').read_text())
        self.assertEqual(status['status'],'complete')
        self.assertTrue((folder/'annpra_report.xlsx').exists())
        self.assertEqual(before,(self.root/'job.json').read_bytes())
        self.assertFalse((self.root/'提交记录.json').exists())
        from openpyxl import load_workbook
        wb=load_workbook(folder/'annpra_report.xlsx',data_only=True)
        self.assertTrue({'结果','逐碳对照','描述符','填写实验','填写归属','说明'} <= set(wb.sheetnames))
        self.assertEqual(wb['结果'].max_row,2)
        wb.close()

    def test_late_second_experiment_is_separate_and_first_result_unchanged(self):
        first=annpra_posthoc.run(self.root,self.cfg,self.settings)
        folder=self.root/first['samples'][0]['result'];digest=nf.digest(folder/'annpra_summary.csv')
        self.fixture.experiment('experiment_second.csv',offset=1.)
        second=annpra_posthoc.run(self.root,self.cfg,self.settings)
        self.assertEqual(len(second['samples']),2)
        self.assertEqual(nf.digest(folder/'annpra_summary.csv'),digest)
        self.assertNotEqual(first['run'],second['run'])

    def test_missing_method04_reports_no_resubmission_no_silent_method_change(self):
        cfg=json.loads(json.dumps(self.cfg));cfg['methods'].remove('04')
        with self.assertRaisesRegex(ValueError,'04.*01_submit'):
            annpra_posthoc.run(self.root,cfg,self.settings)
        self.assertFalse((self.root/'results').exists())

    def test_check_only_validates_carbon_without_exporting(self):
        result=annpra_posthoc.run(self.root,self.cfg,self.settings,check_only=True)
        self.assertEqual(result['status'],'checked')
        self.assertFalse((self.root/'results').exists())

    def test_duplicate_carbon_assignment_is_refused(self):
        path=self.root/'assignments.csv'
        path.write_text(path.read_text()+'A,C1,1,sp3,sp3-CH3,None\n')
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            annpra_posthoc.run(self.root,self.cfg,self.settings)

    def test_no_experiment_pending_export_still_has_fillable_tables(self):
        (self.root/'experiment.csv').unlink()
        ann_pra.export_all(self.cfg,self.out,self.root)
        folder=self.out/'module_exports/ann_pra'
        self.assertTrue((folder/'experiment_annpra.template.csv').is_file())
        self.assertTrue((folder/'assignments_annpra.template.csv').is_file())
        self.assertTrue((folder/'annpra_report.xlsx').is_file())
        self.assertEqual(json.loads((folder/'annpra_status.json').read_text())['status'],'awaiting_experimental_data')
    def test_public_compare_entry_routes_single_candidate_without_syncing_calculation(self):
        with patch.object(pc,'queue_guard'),patch.object(pc,'sync',side_effect=AssertionError('must not change calculation')):
            result=pc.compare(self.root,annpra_only=True)
        self.assertEqual(result['status'],'complete')
        self.assertTrue((self.root/'最终结果/ANN-PRA后期比较索引.json').exists())

    def test_failed_export_preserves_input_and_records_failure(self):
        with patch.object(ann_pra,'export_all',side_effect=ValueError('test failure')):
            with self.assertRaisesRegex(ValueError,'test failure'):
                annpra_posthoc.run(self.root,self.cfg,self.settings)
        batches=list((self.root/'results').glob('annpra_*/batch.json'))
        self.assertEqual(len(batches),1)
        record=json.loads(batches[0].read_text())
        self.assertEqual(record['status'],'failed')
        self.assertEqual(record['samples'][0]['status'],'failed')
        self.assertTrue((self.root/record['samples'][0]['inputs']/'experiment.csv').exists())
