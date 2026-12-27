"""Replay NMR77 using recorded inputs; no computation jobs."""
import json,hashlib,tarfile,sys
from pathlib import Path
from collections import defaultdict,Counter
import population_sensitivity as ps
from stereocheck import csvrows,readmol,evaluate
base=Path(sys.argv[1])
dest=Path(sys.argv[2])
dest.mkdir(exist_ok=False)
archive=base/'paper_si_calibration/paired_audit'
n=archive/'nmr77'
si=base.parent/'AutoConfoNMR_77_PRB16_20261226/SI'
raw=defaultdict(dict)
rec={r['receipt_sha256']:r for r in csvrows(n/'receipts.csv') if r['method']=='NMR_fast'}
with tarfile.open(archive/'main77_shielding.tar.gz') as tar:
    for item in tar:
        if '/M3/' not in item.name: continue
        b=tar.extractfile(item).read()
        r=rec.pop(hashlib.sha256(b).hexdigest())
        v=json.loads(b)['values']
        assert v['index_base']==0 and v['method']=='M3'
        raw[r['candidate']][r['conformer']]=(float(r['weight']),{x['atom_index']+1:x['sigma_ppm'] for x in v['shielding']})
assert not rec
metas={(x['id'],x['candidate']):x for x in csvrows(si/'S2_candidates.csv')}
scores={(x['id'],x['candidate']):x for x in csvrows(n/'scores.csv') if x['method']=='NMR_fast'}
signals=defaultdict(lambda:defaultdict(list))
for r in csvrows(n/'signals.csv'):
    if r['method']=='NMR_fast':
        signals[r['id']][r['candidate']].append(r)
ranking=[];summary=[];sites=[];issues=[]
for sid,group in signals.items():
    checks={};original={}
    try:
        for c,rows in group.items():
            m=metas[sid,c]
            sdf=si/'SDF'/m['project']/(c+'.sdf')
            assert hashlib.sha256(sdf.read_bytes()).hexdigest()==m['SDF_SHA256']
            mol=readmol(sdf)
            score=scores[sid,c]
            original[c]=dict(DP4_CH_pct=score['DP4_all'],STS_Prel_pct=score['Prel'])
            for r in rows:
                atom=mol.GetAtomWithIdx(int(r['atoms'].split(';')[0])-1)
                if atom.GetSymbol()=='H':atom=atom.GetNeighbors()[0]
                r.update(experimental_ppm=r['ppm'],sigma_ppm=r['sigma'],STS_ppm=r['sts_ppm'],
                         hybridization='sp3' if str(atom.GetHybridization())=='SP3' else 'sp2',cpcm=m['solvent'])
            ps.save_csv(dest/'input.csv',[{k:v for k,v in row.items() if k!='is_ref'} for row in rows])
            try: checks[c]=evaluate(dest/'input.csv',sdf,c)
            except ValueError as e: issues.append(dict(id=sid,candidate=c,reason=str(e)))
        meta,peaks,_=ps.analyze(group,raw,original,m['solvent'],checks)
        for x in meta['ranking']:
            ranking.append(dict(id=sid,truth=int(metas[sid,x['candidate']]['is_ref']),**x))
        for x in meta['summary']:
            sc=x.pop('sc',{})
            summary.append(dict(id=sid,**x,**sc))
        sites.extend(dict(id=sid,**x) for x in peaks)
    except Exception as e:
        print('FAIL',sid,repr(e))
        issues.append(dict(id=sid,candidate='ALL',reason=str(e)))
assert len(summary)==214*3
ps.save_csv(dest/'rank.csv',ranking)
ps.save_csv(dest/'candidates.csv',summary)
ps.save_csv(dest/'peaks.csv',sites)
ps.save_csv(dest/'issues.csv',issues)
for method in ('dp','sts'):
    for w in ps.LEVELS:
        rows=[r for r in ranking if r['leader'] and r['method']==method and r['width']==w]
        print(method,w,len(rows),sum(r['truth'] for r in rows),[(len(z),sum(1-r['truth'] for r in z)) for z in ([r for r in rows if r['win']<.8],[r for r in rows if r['win']>=.8])])
print('eligible candidates',len(summary)//3,'sc',sum('base' in r for r in summary)//3,'single',sum(r['n']==1 for r in summary)//3)

