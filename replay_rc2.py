"""Read-only replay of existing NMR77 inputs. Write derived metrics in a new directory."""
import sys, csv, json, tempfile, shutil
from pathlib import Path
from collections import defaultdict
from sklearn.metrics import roc_auc_score
import stereocheck as sc
base=Path(sys.argv[1])
out=Path(sys.argv[2])
out.mkdir(exist_ok=False,parents=True)
sys.path.insert(0,str(base/'StereoCheck_v0.2'))
from build import fit
signals=defaultdict(list)
for r in sc.csvrows(base/'paper_si_calibration/paired_audit/nmr77/signals.csv'):
    if r['method']=='NMR_fast':
        signals[r['id'],r['candidate']].append(r)
def write(p,rs):
    with p.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rs[0]))
        w.writeheader()
        w.writerows(rs)
known={(r['id'],r['candidate']):r for r in sc.csvrows(base/'StereoCheck_v0.2/oof.csv')}
data=[]
checked=0
with tempfile.TemporaryDirectory() as td:
    folder=Path(td)
    path=folder/'v5_signals.csv'
    for row in sc.csvrows(base/'StereoCheck_v0.1/oof.csv'):
        sid,c=row['id'],row['candidate']
        sdf=base.parent/'AutoConfoNMR_77_PRB16_20261226/SI/SDF'/sid.split('__')[0]/(c+'.sdf')
        write(path,signals[sid,c])
        r=sc.evaluate(path,sdf,c)
        domain=r['domain']['in_domain']
        if not domain:
            assert r['lower'] is None and r['upper'] is None and '域外探索分' in sc.render(r)
        if (sid,c) in known:
            checked+=1
            assert domain and abs(r['anomaly']-float(known[sid,c]['anomaly']))<1e-6
        if sid.endswith('__pes_revised') and c=='pes_01':
            (out/'pes.html').write_text(sc.render(r),encoding='utf8')
        if sid.endswith('__fus_revised') and c=='fus_01':
            for order in [0,1]:
                items=[dict(id=c,sdf=str(sdf)),dict(id='missing')]
                z=sc.export_all(dict(candidates=items[::-1] if order else items),folder,folder,folder)
                assert z['missing']['status']=='skipped' and z[c]['status']=='ok'
                assert len(sc.csvrows(folder/'module_exports/stereocheck/stereocheck_summary.csv'))==2
            for order in [2,3]:
                j=dict(signal='a',bond_count=order,error_hz=3,pair_id='1-2')
                rr=sc.evaluate(path,sdf,c,j_rows=[j,dict(j,signal='b')])
                assert rr['j_check']['n_signals']==1 and rr['verdict']==(sc.MID if order==3 else sc.LOW)
            rr=sc.evaluate(path,sdf,c,j_rows=[dict(signal=x,matched_partners=y,max_abs_err_hz=4) for x,y in [('a','b'),('b','a')]])
            assert rr['j_check']['n_signals']==1 and rr['verdict']==sc.LOW
        data.append(dict(id=sid,candidate=c,truth=int(row['truth']),group=row['group'],domain=domain,
                         fold=r['fold'],score=r['anomaly'],verdict=r['verdict'],**r['features']))
assert checked==len(known)==70
names=['C_mae','C_top2','H_mae','H_top2','sts_mean','local']
for group in sorted({r['group'] for r in data}):
    train=[r for r in data if r['group']!=group]
    for key,cols in [('pooled',names),('global4',names[:4])]:
        m=fit(train,cols)
        for r in data:
            if r['group']==group:r[key]=sc.score(r,m)
write(out/'replay.csv',data)
def stats(rows):
    by=defaultdict(list)
    for r in rows:by[r['id']].append(r)
    cases=[z for z in by.values() if len(z)>1 and sum(t['truth'] for t in z)==1 and len(z)==sum(t['id']==z[0]['id'] for t in data)]
    return dict(n=len(rows),ref=sum(r['truth'] for r in rows),groups=len(set(r['group'] for r in rows)),cases=len(cases),
                **{k:dict(auc=round(float(roc_auc_score([1-r['truth'] for r in rows],[r[k] for r in rows])),4),
                hits=sum(min(z,key=lambda t:t[k])['truth'] for z in cases)) for k in ['score','pooled','global4']})
report={str(d):stats([r for r in data if r['domain']==d]) for d in (True,False)}
print(report)
(out/'metrics.json').write_text(json.dumps(report,indent=2))

