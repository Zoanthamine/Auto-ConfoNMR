"""Optional V5 STS sensitivity analysis. Never replace primary scores."""
from pathlib import Path
import argparse, csv, hashlib, json, math
from collections import defaultdict
import orca7
from postprocess import log_student_tail, normalize, linear_fit

def load(path):
    return json.loads(Path(path).read_bytes())

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def require(ok, msg):
    if not ok:
        raise ValueError(msg)

def score(rows, profile, hx=None):
    """Evaluate all candidates jointly for one method using a common experimental mask."""
    m,sol = rows[0]['method'],rows[0]['STS_source']
    table=orca7.ROOT/orca7.SHIELD[m]['sts_profile']
    sha=digest(table)
    require(profile['stage1_sha256']==sha,'Wrong first-stage STS calibration')
    if hx is not None:
        require(hx['base_sha256']==sha and hx['status']=='exploratory','Wrong heavy-atom profile')
    rules=load(table)['methods'][m]['solvents'][sol]['buckets']
    data=defaultdict(list)
    for r in rows:
        require((m,sol)==(r['method'],r['STS_source']),'Mixed model or solvent')
        data[r['candidate']].append(r)
    mask=None
    result=[];terms=[];scores=defaultdict(dict)
    for c,rs in data.items():
        labels={r['signal']:float(r['experimental_ppm']) for r in rs}
        if mask is None:
            mask=labels
        require(len(rs)==len(labels)>=3 and labels==mask,'Inconsistent peak mask or fewer than three peaks')
        x=[]; y=[];flags=set();adjusted=[]
        for r in rs:
            bk=r['bucket'];rule=rules[bk];sigma=float(r['sigma_ppm'])
            tag=r['tag']
            if tag:
                require(hx is not None,'Heavy atom detected. Supply a validated exploratory ORCA profile.')
                require(bk not in ('sp-CH','sp-C'),'Unsupported sp heavy-atom site')
                key=tag+'_'+('sp3' if bk.startswith('sp3') else 'sp2')
                cal=hx['methods'].get(m,{}).get(key)
                require(cal and cal['compounds']>=6 and cal['method']==m and cal['tag']==key and cal['scope']=='unique','Unsupported group '+key)
                flags.add(key)
                if sol not in cal['solvents'].split('|') or str(r.get('STS_transfer','')).lower() in ('true','1'):
                    flags.add('new_solvent')
                if not cal['sigma_min']<=sigma<=cal['sigma_max']:
                    flags.add('extrapolation')
                sigma=cal['slope']*sigma+cal['intercept']
            adjusted.append(sigma)
            x.append(rule['slope']*sigma+rule['intercept_ppm'])
            y.append(labels[r['signal']])
        for mode in ['native','direct','offset','SC']:
            fallback=len(rs)<profile['min_peaks'] and mode!='native'
            use='native' if fallback else mode
            a,b=1.,0.
            if use=='offset':
                b=(sum(y)-sum(x))/len(y)
            if use=='SC':
                a,b=linear_fit(x,y)
            ll=0.;err=[]
            for i,r in enumerate(rs):
                bk=r['bucket']
                dist=rules[bk]['error_dist'] if use=='native' else profile['methods'][m][use][sol][bk]
                e=a*x[i]+b-y[i]
                z=(e-dist['student_t_loc_ppm'])/dist['student_t_scale_ppm']
                lp=math.log(2)+log_student_tail(z,dist['student_t_df'])[0]
                require(math.isfinite(lp),'Nonfinite likelihood')
                ll+=lp;err.append(e)
                terms.append(dict(method=m,solvent=sol,candidate=c,mode=mode,used=use,signal=r['signal'],
                                  actual_solvent=r.get('cpcm',''),atoms=r['atoms'],bucket=bk,tag=r['tag'],raw_sigma=r['sigma_ppm'],sigma=adjusted[i],
                                  exp=y[i],pred=e+y[i],error=e,lnP=lp,pool=dist['source_pool']))
            scores[mode][c]=ll
            result.append(dict(method=m,solvent=sol,candidate=c,mode=mode,used=use,n=len(rs),
                               slope=a,intercept=b,MAE=sum(map(abs,err))/len(err),Pmean=math.exp(ll/len(err)),
                               flags='|'.join(sorted(flags)),status='sensitivity_only'))
    for r in result:
        r['Prel_pct']=normalize(scores[r['mode']])[r['candidate']] if len(data)>1 else None
    return result,terms

def site_tag(row,geom):
    atoms=[int(k) for k in row['atoms'].split(';')]
    neighbors=defaultdict(list)
    for a,b in geom['bonds']:
        neighbors[a].append(b);neighbors[b].append(a)
    elements=['']+[x[0] for x in geom['conformers'][0]['geometry']]
    tags=set()
    for i in atoms:
        require(0<i<len(elements) and elements[i]=='C' and neighbors[i],'Missing or mismatched topology')
        site=[]
        for j in neighbors[i]:
            if elements[j] in ('Cl','Br','S'):
                site.append(elements[j])
            if elements[j] in ('I','F'):
                raise ValueError('Unsupported atom '+elements[j])
            if elements[j]=='O' and any(elements[k]=='S' and sum(elements[l]=='O' for l in neighbors[k])>=3 for k in neighbors[j]):
                site.append('sp3-C-OSO2R')
        require(len(site)<=1,'Multiple heavy-atom substituents')
        tags.add(site[0] if site else '')
    require(len(tags)==1,'Inconsistent equivalent sites')
    return tags.pop()

def run(folder,out,profile,heavy=None):
    geom=load(folder/'structure_ensembles.json')['candidates']
    par=load(profile);hx=load(heavy) if heavy else None
    by_method=defaultdict(list)
    with (folder/'v5_signals.csv').open(encoding='utf-8-sig',newline='')as f:
        for row in csv.DictReader(f):
            if row['nucleus']=='C':
                row['tag']=site_tag(row,geom[row['candidate']])
                by_method[row['method']].append(row)
    result=[];terms=[]
    require(by_method,'No carbon data')
    for rows in by_method.values():
        require(set(geom)=={r['candidate']for r in rows},'Candidate missing from carbon data')
        a,b=score(rows,par,hx)
        result.extend(a);terms.extend(b)
    out.mkdir(parents=True,exist_ok=False)
    for name,table in [('candidates',result),('signals',terms)]:
        with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='')as f:
            w=csv.DictWriter(f,fieldnames=list(table[0]));w.writeheader();w.writerows(table)
    files=[profile,folder/'v5_signals.csv',folder/'structure_ensembles.json']+([heavy] if heavy else [])
    (out/'sources.json').write_text(json.dumps({p.name:digest(p) for p in files},indent=2),encoding='utf8')
    return result

if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    cli.add_argument('out',type=Path,help='New output directory')
    cli.add_argument('--profile',type=Path,default=orca7.ROOT/'sts_SC_offset.json')
    cli.add_argument('--heavy',type=Path,help='Optional method-matched ORCA profile')
    a=cli.parse_args()
    print(len(run(a.folder,a.out,a.profile,a.heavy)),'sensitivity rows')
