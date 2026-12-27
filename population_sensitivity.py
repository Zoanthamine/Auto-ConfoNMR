"""Conditional population stress test for ORCA7 NMR_fast. No job submission."""
import csv, json, hashlib
from pathlib import Path
from collections import defaultdict
import numpy as np
from scipy.special import stdtr, softmax
import orca7
import stereocheck as sc

FAST = 'NMR_fast'
LEVELS = (.3,.5,1.)
R = .00198720425864

def require(ok,msg):
    if not ok:
        raise ValueError(msg)

def save_csv(path,rows):
    if not rows:
        return
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        w.writeheader()
        w.writerows(rows)

def interval(x):
    q=np.quantile(x[1:],[.05,.95])
    return dict(base=float(x[0]),p05=float(q[0]),p95=float(q[1]),sd=float(np.std(x[1:])))

def weights(w,noise,width,temp):
    z=-width*noise/(R*temp)
    z[:,w==0]=-np.inf
    return softmax(z+np.log(np.maximum(w,1e-300)),axis=1)

def tail(z,df):
    return np.log(np.maximum(stdtr(df,-np.abs(z)),1e-300))

def candidate(rows,raw,params,check,model,temp,draws,seed):
    cid=rows[0]['candidate']
    ids=sorted(raw)
    w=np.array([raw[i][0] for i in ids])
    require(len(w)>0 and np.all(w>=0) and abs(w.sum()-1)<1e-6,'invalid populations '+cid)
    atoms=[[int(v) for v in r['atoms'].split(';')] for r in rows]
    mat=np.array([[np.mean([raw[i][1][a] for a in group]) for group in atoms] for i in ids])
    require(np.allclose(w@mat,[float(r['sigma_ppm']) for r in rows],atol=1e-6,rtol=0),'baseline shielding mismatch '+cid)
    rng=np.random.default_rng(int.from_bytes(hashlib.sha256(f'{seed}:{cid}:{ids}'.encode()).digest()[:8],'little'))
    noise=rng.standard_normal((draws,len(w)))
    S=np.vstack([w]+[weights(w,noise,width,temp) for width in LEVELS])@mat
    obs=np.array([float(r['experimental_ppm']) for r in rows])
    ppm=np.full_like(S,np.nan)
    fitted=np.zeros_like(S)
    logdp=np.zeros(len(S))
    logsts=None
    features={'sts_mean':None}
    dp=params['dp4'][FAST]
    scales=model['scales']
    for n in 'CH':
        ix=[i for i,r in enumerate(rows) if r['nucleus']==n]
        if not ix:
            continue
        x=obs[ix]
        u=dp['TMS'][n]-S[:,ix]
        lin=dp['linear_fit'][n]
        ppm[:,ix]=(u-lin['intercept'])/lin['slope_delta_u_vs_exp']
        if len(ix)<3 or np.ptp(x)==0:
            continue
        xc=x-x.mean()
        uc=u-u.mean(axis=1,keepdims=True)
        slope=(uc@xc)/(xc@xc)
        require(np.all(slope>1e-12),'unstable slope '+cid+n)
        mu,scale,df=np.array([dp['unscaled'][n+'_'+rows[i]['hybridization']] for i in ix]).T
        s,d=dp['scaled'][n]
        logdp+=(tail((u-x-mu)/scale,df)+tail((uc/slope[:,None]-xc)/s,d)).sum(axis=1)
        err=np.abs(uc*((uc@xc)/(uc**2).sum(axis=1))[:,None]-xc)
        features[n+'_mae']=err.mean(axis=1)
        features[n+'_top2']=np.sort(err,axis=1)[:,-2:].mean(axis=1)
        fitted[:,ix]=err/scales[n]
        if n=='C' and all(rows[i].get('STS_ppm') not in ('',None) for i in ix):
            st=params['sts'][FAST]
            st_err=[]
            for i in ix:
                k=rows[i]['bucket']
                heavy=rows[i].get('STS_heavy_atom') or 'None'
                a,b=st['scale'][k]
                h,j=(1,0) if heavy=='None' else st['heavy'][k+'|'+heavy]
                pred=a*(S[:,i]*h+j)+b
                require(abs(pred[0]-float(rows[i]['STS_ppm']))<1e-5,'STS scheme mismatch '+cid)
                e=pred-obs[i]
                dist=st['buckets'][k]['error_dist']
                z=(e-dist['student_t_loc_ppm'])/dist['student_t_scale_ppm']
                lp=tail(z,dist['student_t_df'])
                logsts=lp if logsts is None else logsts+lp
                st_err.append(abs(e)/scales.get(k,scales['C']))
            features['sts_mean']=np.mean(st_err,axis=0)
    require(np.isfinite(ppm).all(),'invalid shift')
    anomaly=None
    if check and check.get('fold') and check.get('centers'):
        loc=[]
        for c in check['centers']:
            distances=c.get('population_distances')
            if distances:
                ww=np.array([distances.get(r['signal'],0.) for r in rows])
                loc.append((fitted@ww)/ww.sum())
        if loc:
            features['local']=np.max(loc,axis=0)
            anomaly=sc.score(features,model['models'][check['fold']])
            require(abs(anomaly[0]-check.get('shift_anomaly',check['anomaly']))<1e-5,'StereoCheck mismatch '+cid)
    return dict(dp=logdp,sts=logsts,sc=anomaly,ppm=ppm,n=len(ids),active=int((w>0).sum()),
                rows=rows,obs=obs,ids=ids,w=w,noise=noise)

def analyze(signals,raw,original,solvent,checks,temp=298.15,draws=1000,seed=20261227):
    require(0<temp<1000 and 10<=draws<=10000,'temperature or draws')
    params=orca7.parameters(dict(methods=[FAST],solvent=solvent))
    db=json.loads(sc.DEFAULT_MODEL.read_bytes())
    candidates=sorted(signals)
    require(set(candidates)==set(original) and candidates,'candidate set')
    data={c:candidate(signals[c],raw[c],params,checks.get(c),db,temp,draws,seed) for c in candidates}
    meta=dict(method=FAST,temperature_K=temp,draws=draws,seed=seed,levels=LEVELS,solvent=solvent,
              nconf={c:d['active'] for c,d in data.items()},summary=[],ranking=[])
    sites=[]
    any_active=any(d['active']>1 for d in data.values())
    for k,width in enumerate(LEVELS):
        sl=np.r_[0,k*draws+1:(k+1)*draws+1]
        for c,d in data.items():
            row=dict(candidate=c,width=width,n=d['active'])
            meta['summary'].append(row)
            if d['active']<=1:
                continue
            if d['sc'] is not None:
                score=d['sc'][sl]
                row['sc']=interval(score)
                if checks[c].get('upper') is not None:
                    row['review_rate']=float(np.mean(score[1:]>checks[c]['upper']))
            for i,r in enumerate(d['rows']):
                vals=d['ppm'][sl,i]
                lo,hi=np.quantile(vals[1:],[.05,.95])
                sites.append(dict(candidate=c,width=width,signal=r['signal'],atoms=r['atoms'],nucleus=r['nucleus'],
                    obs=d['obs'][i],base=vals[0],p05=lo,p95=hi,sd=np.std(vals[1:]),
                    outside_ppm=max(0,lo-d['obs'][i],d['obs'][i]-hi)))
            names={r['signal']:i for i,r in enumerate(d['rows'])}
            for pair in checks.get(c,{}).get('ch2',[]):
                a,b=[names[x] for x in pair['signals']]
                gap=abs(d['ppm'][sl,a]-d['ppm'][sl,b])
                lo,hi=np.quantile(gap[1:],[.05,.95])
                e=pair['exp_gap']
                sites.append(dict(candidate=c,width=width,signal='/'.join(pair['signals']),atoms=pair['carbon'],
                    nucleus='CH2_gap',obs=e,base=gap[0],p05=lo,p95=hi,sd=np.std(gap[1:]),outside_ppm=max(0,lo-e,e-hi)))
        if len(candidates)<2 or not any_active:
            continue
        for key,col in [('dp','DP4_CH_pct'),('sts','STS_Prel_pct')]:
            if any(d[key] is None or original[c].get(col) in ('',None) for c,d in data.items()):
                continue
            prob=100*softmax(np.array([data[c][key][sl] for c in candidates]),axis=0)
            target=[float(original[c][col]) for c in candidates]
            require(np.allclose(prob[:,0],target,atol=1e-4,rtol=0),key+' zero perturbation mismatch')
            tie=np.sum(prob>=prob.max(axis=0)-1e-8,axis=0)>1
            winner=prob.argmax(axis=0)
            for i,c in enumerate(candidates):
                meta['ranking'].append(dict(method=key,candidate=c,width=width,base=float(prob[i,0]),
                    leader=bool(not tie[0] and winner[0]==i),win=float(np.mean((winner[1:]==i)&~tie[1:])),
                    ties=float(tie[1:].mean())))
    return meta,sites,data

def export(folder,temp=298.15,draws=1000,output=None):
    folder=Path(folder)
    dest=Path(output) if output else folder/'module_exports/population'
    dest.mkdir(parents=True,exist_ok=True)
    read=lambda f:[r for r in sc.csvrows(folder/f) if r['method']==FAST]
    signals=defaultdict(list)
    for row in read('v5_signals.csv'):
        signals[row['candidate']].append(row)
    original={r['candidate']:r for r in read('v5_candidates.csv')}
    raw=defaultdict(dict)
    for r in read('per_conformer_shielding.csv'):
        w,values=raw[r['candidate']].setdefault(r['conformer'],(float(r['weight']),{}))
        a=int(r['atom'])
        require(a not in values and w==float(r['weight']),'duplicate atom or inconsistent weight')
        values[a]=float(r['shielding_ppm'])
    path=folder/'module_exports/stereocheck/stereocheck_results.json'
    ref=folder/'module_exports/population/fast_reference/stereocheck_results.json'
    if ref.exists(): path=ref
    checks=json.loads(path.read_bytes()) if path.exists() else {}
    meta,sites,data=analyze(signals,raw,original,next(iter(original.values()))['solvent'],checks,temp,draws)
    for row in meta['summary']:
        if row['n']>1:
            top=max((s for s in sites if s['candidate']==row['candidate'] and s['width']==row['width'] and s['nucleus']=='H'),key=lambda s:s['sd'],default=None)
            if top:
                row['sensitive_H']=top['signal']
                row['H_sd']=float(top['sd'])
    save_csv(dest/'signals.csv',sites)
    save_csv(dest/'ranking.csv',meta['ranking'])
    jp=folder/'module_exports/coupling/per_conformer_J.csv'
    if jp.exists():
        pairs=defaultdict(dict)
        for r in sc.csvrows(jp):
            pairs[r['candidate'],r['atom_a'],r['atom_b']][r['conformer']]=(float(r['fc_hz']),float(r['weight']))
        js=[]
        cached={(c,width):weights(d['w'],d['noise'],width,temp) for c,d in data.items() for width in LEVELS}
        for (c,a,b),vals in pairs.items():
            d=data.get(c)
            if not d or d['active']<2 or set(d['ids'])!=set(vals):
                continue
            fc,w=np.array([vals[i] for i in d['ids']]).T
            if not np.allclose(w,d['w'],atol=1e-7,rtol=0):
                continue
            for width in LEVELS:
                j=.91559*(cached[c,width]@fc)
                js.append(dict(candidate=c,a=a,b=b,width=width,base=.91559*(w@fc),
                               p05=np.quantile(j,.05),p95=np.quantile(j,.95),sd=j.std()))
        save_csv(dest/'signed_J_Hz.csv',js)
        meta['j_rows']=len(js)
    (dest/'summary.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return meta

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument('folder')
    p.add_argument('--out',required=True)
    p.add_argument('--temperature',type=float,default=298.15)
    p.add_argument('--draws',type=int,default=1000)
    a=p.parse_args()
    Path(a.out).mkdir(parents=True,exist_ok=False)
    print(export(a.folder,a.temperature,a.draws,a.out)['nconf'])

