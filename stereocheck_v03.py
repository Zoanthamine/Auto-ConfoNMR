"""StereoCheck v0.3 independent offline scorer."""
import argparse,json,statistics as st,html
from pathlib import Path
from sc03_core import csvrows,readmol,check,extract,signatures,domain_check,score,classify,LOW,MID,HIGH,Chem
ROOT=Path(__file__).resolve().parent
FAST,ACC='NMR_fast','NMR_acc'
BASE=['C_mae','C_top2','H_mae','H_top2','sts_mean','local']
EXTRA=['signed','ring_gap','gem_C','gem_H']

def describe(rows,mol,scale):
    result=extract(rows,mol,scale)
    f=result['features']
    ps=result['signals']
    dist=Chem.GetDistanceMatrix(mol)
    for c in result['centers']:
        near=[p for p in ps if min(dist[c['atom']-1,i-1] for i in p['atoms'])<=2]
        c['signed']={n:st.mean([p['err'] for p in near if p['nucleus']==n] or [0.]) for n in 'CH'}
        c['signed_strength']=sum(abs(c['signed'][n])/scale[n] for n in 'CH')
    f['signed']=max((c['signed_strength'] for c in result['centers']),default=None)
    for pair in result['ch2']:
        atom=mol.GetAtomWithIdx(pair['carbon']-1)
        pair['ring_sp3']=atom.IsInRing() and str(atom.GetHybridization())=='SP3'
    f['ring_gap']=max((p['gap_error'] for p in result['ch2'] if p['ring_sp3']),default=None)
    index={frozenset(p['atoms']):p for p in ps}
    result['gem']=[]
    for a in mol.GetAtoms():
        if a.GetSymbol()!='C':continue
        me=[x for x in a.GetNeighbors() if x.GetSymbol()=='C' and x.GetTotalNumHs(includeNeighbors=True)==3]
        if len(me)!=2:continue
        for n in 'CH':
            keys=[frozenset([x.GetIdx()+1]) if n=='C' else frozenset(y.GetIdx()+1 for y in x.GetNeighbors() if y.GetSymbol()=='H') for x in me]
            if not all(k in index for k in keys):continue
            x,y=[index[k] for k in keys]
            e,p=[abs(x[k]-y[k]) for k in ['exp','pred']]
            result['gem'].append(dict(center=a.GetIdx()+1,nucleus=n,signals=[x['signal'],y['signal']],observed=e,predicted=p,error=abs(e-p)))
    for n in 'CH':
        f['gem_'+n]=max((x['error'] for x in result['gem'] if x['nucleus']==n),default=None)
    return result

def fusion(parts):
    def mapping(z):
        return {(x['nucleus'],x['signal']):x['exp'] for x in z['signals']}
    check(mapping(parts[FAST])==mapping(parts[ACC]),'双档实验信号或位移不同')
    def avg(k):
        v=[z['features'][k] for z in parts.values()]
        return st.mean(v) if None not in v else None
    return {k:avg(k) for k in BASE+EXTRA}

def infer(parts,db,fold,inside):
    fs={k:v['features'] for k,v in parts.items()}
    if len(parts)==2:fs['joint']=fusion(parts)
    scores={}
    for key,f in fs.items():
        model=db['models'][key][fold]
        s=score(f,model)
        scores[key]=dict(score=s,verdict=classify(s,model) if inside else '域外探索',lower=model['lower'] if inside else None,upper=model['upper'] if inside else None)
    return scores

def evaluate(csvfile,sdf,candidate=None,jfile=None,stability=None):
    db=json.loads((ROOT/'stereocheck_v03_model.json').read_text(encoding='utf8'))
    rows=[r for r in csvrows(csvfile) if r['method'] in (FAST,ACC) and (candidate is None or r['candidate']==candidate)]
    check(len({r['candidate'] for r in rows})==1 and len({r.get('id','') for r in rows})==1,'指定一份谱和一个候选')
    check(len({r.get('cpcm','') for r in rows})==1 and all(r.get('STS_scheme','C') in ('C','') for r in rows),'溶剂或方案不一致')
    c=rows[0]['candidate']
    mol=Chem.MolFromPDBFile(str(sdf),removeHs=False) if sdf.suffix.lower()=='.pdb' else readmol(sdf)
    check(mol is not None,'无法读取结构文件')
    check(c and (sdf.stem==c or sdf.parent.name==c or (mol.HasProp('_Name') and mol.GetProp('_Name').strip()==c)),'SDF 候选名不一致')
    groups={db['groups'][k] for k in signatures(mol) if k in db['groups']}
    check(len(groups)<=1,'骨架冲突')
    fold=next(iter(groups),'full')
    dom=domain_check(mol)
    parts={}
    for key in (FAST,ACC):
        sub=[r for r in rows if r['method']==key]
        if sub:parts[key]=describe(sub,mol,db['scales'][key])
    check(all(v['centers'] for v in parts.values()),'缺少可分析立体中心')
    scores=infer(parts,db,fold,dom['in_domain'])
    mode='joint' if len(parts)==2 else next(iter(parts))
    verdict=scores[mode]['verdict']
    flags=[]
    if mode=='joint' and scores[FAST]['verdict']!=scores[ACC]['verdict']:
        flags.append('两档分档不一致')
    if stability and FAST in parts:
        check(csvfile.resolve().parent==stability.resolve().parents[2],'需同一比较目录的布居报告')
        meta=json.loads(stability.read_text(encoding='utf8'))
        for x in meta.get('summary',[]):
            if x['candidate']==c and x['width']==.5 and 'sc' in x and dom['in_domain']:
                r=scores[FAST]
                check(abs(x['sc']['base']-r['score'])<1e-5,'布居基准不同')
                if any(x['sc']['p05']<=t<=x['sc']['p95'] for t in [r['lower'],r['upper']]):
                    flags.append('Fast 布居区间跨界')
    evidence={}
    if jfile:
        for r in csvrows(jfile):
            if r['candidate']==c and r.get('bond_count')=='3' and r.get('explicit_order','').lower()=='true' and r.get('pair_id'):
                k=r['pair_id']
                evidence[k]=max(evidence.get(k,0),abs(float(r['error_hz'])))
        if max(evidence.values(),default=0)>=2.5:
            flags.append('明确 ³J 偏差达到 2.5 Hz，请核对归属')
    if verdict==LOW and flags:verdict=MID
    return dict(candidate=c,mode=mode,fold=fold,domain=dom,scores=scores,verdict=verdict,flags=flags,J=evidence,details=parts)

def render(r):
    e=html.escape
    s=f"""<!doctype html><meta charset="utf-8"><title>StereoCheck 0.3</title><style>body{{font:16px/1.7 system-ui;color:#203c46;max-width:950px;margin:3em auto;padding:0 1em}}h1,h2{{color:#086859}}td,th{{padding:.4em 1em;border-bottom:1px solid #cadbd7;text-align:left}}table{{width:100%}}aside{{background:#fff3db;padding:1em}}</style>
    StereoCheck 0.3 · {e(r['mode'])} · {e(r['fold'])}<h1>{e(r['candidate'])} · {r['verdict']}</h1>
    <aside>{e('；'.join(r['flags']))}　各档独立标度，分数不代表正确概率。域外不分档。明确 ³J 核查 {len(r['J'])} 对。</aside>"""
    for k,z in r['scores'].items():
        s+=f"<h2>{k} · {z['verdict']} · {z['score']:.3f}</h2>"
        if z['lower'] is not None:s+=f"低界 {z['lower']:.3f}　高界 {z['upper']:.3f}"
        if k not in r['details']:continue
        d=r['details'][k]
        s+='<p>'+e('；'.join(d['warnings']))+'</p><table><tr><th>SDF 原子</th><th>局部异常</th><th>邻域 C / H 有符号均差 ppm</th><th>核查信号</th></tr>'
        for c in d['centers']:
            s+=f"<tr><td>C{c['atom']}</td><td>{c['anomaly']:.2f}</td><td>{c['signed']['C']:+.2f} / {c['signed']['H']:+.3f}</td><td>{e(', '.join(c['signals']))}</td></tr>"
        s+='</table>'
        for x in d['gem']+d['ch2']:
            s+=f"<p>{e(' / '.join(x['signals']))} · {'环内 CH₂' if x.get('ring_sp3') else '偕二甲基' if 'center' in x else 'CH₂'} · 分离度偏差 {x.get('error',x.get('gap_error')):.3f} ppm</p>"
    return s.replace('</aside>', '</aside>'+GUIDE,1)

GUIDE = """<p class="note"><strong>异常分越低，计算与实验越吻合。负数正常，0 不是分界，分数不是正确概率。</strong>
低于低界为「残差较低」，两界之间（含边界）为「证据不足」，高于高界为「优先复核」。按本行实际模型的未舍入数值判定，各档分值不可直接比较。双档以联合为主，单档看对应行。</p>
<p>full 为新骨架全量模型，G 编号为留组模型。最大环超过 8 元或可旋转键超过 4 个时仅显示域外探索分。两档分档冲突、Fast 布居区间跨界或明确归属的 ³J 偏差 ≥2.5 Hz，可将低残差降为证据不足。缺失不扣分。局部异常为标准化绝对偏差的邻域加权均值，1 约为参考误差尺度，仅用于复核排序，不套用分子阈值。</p>"""

def report_section(results,escape,table):
    rows=[]
    for c,r in results.items():
        if r.get('status')!='ok':
            rows.append([c,'—','—','—','—','跳过',r.get('reason','')])
            continue
        for k,z in r['scores'].items():
            main=k==r['mode']
            num=lambda x:'—' if x is None else f'{x:.4f}'
            final=r['verdict']+' '+ '；'.join(r['flags']) if main else '辅助'
            rows.append([c,('★ ' if main else '')+{'NMR_fast':'Fast','NMR_acc':'Acc','joint':'联合'}[k]+' / '+r['fold'],
                         num(z['score']),num(z['lower']),num(z['upper']),z['verdict'],final])
    return '<section id="stereocheck"><h2>StereoCheck v0.3 · 单候选复核</h2>'+GUIDE+table(
        ['候选','★ 主模型','异常分','低界','高界','原始分档','结论和提示'],rows,escape,limit=12)+'<p>局部异常、偕二甲基与 CH₂ 详见 module_exports/stereocheck/report_候选名.html。</p></section>'

def export_all(cfg,output,project,folder):
    import csv
    dest=folder/'module_exports/stereocheck'
    dest.mkdir(exist_ok=True,parents=True)
    j=dest.parent/'coupling/J_comparison_bally.csv'
    pop=dest.parent/'population/summary.json'
    results={}; summary=[]
    for item in cfg['candidates']:
        c=item['id']
        try:
            paths=[project/item['sdf']] if item.get('sdf') else []
            paths.extend([output/c/'normalized.sdf',project/'normalized'/(c+'.sdf')])
            if item.get('input'):paths.append(project/item['input'])
            path=next((x for x in paths if x.is_file()),None)
            check(path is not None,'缺少结构文件')
            r=evaluate(folder/'v5_signals.csv',path,c,j if j.exists() else None,pop if pop.exists() else None)
            r.update(status='ok',version='0.3')
            (dest/f'report_{c}.html').write_text(render(r),encoding='utf8')
            for mode,z in r['scores'].items():
                summary.append(dict(candidate=c,status='ok',mode=mode,fold=r['fold'],**z,final=r['verdict'] if mode==r['mode'] else '',notes='；'.join(r['flags'])))
        except (ValueError,TypeError,KeyError,OSError,RuntimeError) as exc:
            r=dict(version='0.3',status='skipped',candidate=c,reason=str(exc))
            summary.append(dict(candidate=c,status='skipped',notes=str(exc)))
        results[c]=r
    (dest/'stereocheck_results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    with (dest/'stereocheck_summary.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for row in summary for k in row)))
        w.writeheader();w.writerows(summary)
    return results


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('csv','sdf'):p.add_argument(k,type=Path)
    p.add_argument('--candidate')
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    mod=a.csv.parent/'module_exports'
    j=mod/'coupling/J_comparison_bally.csv'
    b=mod/'population/summary.json'
    r=evaluate(a.csv,a.sdf,a.candidate,j if j.exists() else None,b if b.exists() else None)
    a.out.mkdir(parents=True,exist_ok=False)
    (a.out/'report.html').write_text(render(r),encoding='utf8')
    (a.out/'report.json').write_text(json.dumps(r,indent=2,ensure_ascii=False,allow_nan=False),encoding='utf8')
    print(r['mode'],r['verdict'])

