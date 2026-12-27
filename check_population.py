"""Smoke-test the installed sensitivity path using a private copy of the V5A fus export."""
import sys, shutil, json, tempfile
from pathlib import Path
import population_sensitivity as ps, diagnostic_report as dr, stereocheck as sc
import experiment_batch
import numpy as np

def test(base,out):
    source=next(base.glob("V5A_fus_20261226/verified/results/*/fus_revised"))
    config=base/'V5A_fus_20261226/normalized'
    cfg=dict(candidates=[dict(id=c,sdf=c+'.sdf') for c in ['fus_01','fus_02']])
    shutil.copytree(source,out)
    sc.export_all(cfg,out,config,out)
    a=ps.export(out)
    assert len(a['ranking'])==12 and all('sc' in x for x in a['summary'])
    assert a['j_rows']>0
    dr.build(out)
    assert 'id="popcheck"' in (out/'诊断报告.html').read_text(encoding='utf8')
    with tempfile.TemporaryDirectory() as t:
        tmp=Path(t)
        for f in ['v5_signals.csv','v5_candidates.csv','per_conformer_shielding.csv']:
            ps.save_csv(tmp/f,[r for r in sc.csvrows(source/f) if r['candidate']=='fus_01'])
        sc.export_all(dict(candidates=cfg['candidates'][:1]),out,config,tmp)
        b=ps.export(tmp)
        assert not b['ranking'] and b['summary'][1]==a['summary'][2]
        rs=sc.csvrows(tmp/'per_conformer_shielding.csv')
        rs[0]['shielding_ppm']='999'
        ps.save_csv(tmp/'per_conformer_shielding.csv',rs)
        try:ps.export(tmp)
        except ValueError as exc:assert 'mismatch' in str(exc)
        else:raise AssertionError('accepted altered shielding')
    assert np.allclose(ps.weights(np.array([0.,1.]),np.ones((10,2)),.5,298.15),[0.,1.])
    print('passed',a['j_rows'])
if __name__=='__main__':test(Path(sys.argv[1]),Path(sys.argv[2]))

