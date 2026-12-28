"""Fixed-window ECD comparisons. Exploratory shifts never change exported spectra."""
import numpy as np
from ecd import spectrum, plot
from postprocess import write_csv

METHODS={'01':'CAM-B3LYP/ma-def2-TZVP','02':'PBE0/ma-def2-TZVP','03':'CAM-B3LYP/def2-SVPD'}


def pearson(x,y):
    if len(x)<5 or not np.ptp(x) or not np.ptp(y):
        return None
    r=float(np.corrcoef(x,y)[0,1])
    return r if np.isfinite(r) else None


def peaks(x,y,threshold):
    if len(y)<3 or not np.ptp(y):
        return []
    limit=max(abs(y))*threshold
    # One strongest extremum per sign lobe. Discard boundary maxima.
    edges=np.r_[0,np.flatnonzero(np.diff(np.sign(y)))+1,len(y)]
    candidates=[]
    for left,right in zip(edges,edges[1:]):
        i=left+int(np.argmax(abs(y[left:right])))
        if 0<i<len(y)-1 and abs(y[i])>=limit:
            candidates.append(i)
    result=[]
    for i in sorted(candidates,key=lambda i:-abs(y[i])):
        if all(abs(x[i]-x[j])>=8 for j in result):
            result.append(i)
    return sorted(result)


def evaluate(cid,methods,exp,a):
    """Pure comparison used by both the writer and the staged report audit."""
    lo,hi=a['ecd_min_nm'],a['ecd_max_nm']
    points=sorted((x,y) for x,y in exp or [] if lo<=x<=hi)
    x,y=np.array(points,float).reshape(-1,2).T
    grid=np.arange(lo,hi+a['ecd_step_nm']*.5,a['ecd_step_nm'])
    shifts=[s for s in range(-20,21) if len(x) and x[0]>s]
    keys=peaks(x,y,.20)
    rows=[];scan=[];bands=[];curves={};signs={i:{} for i in keys}
    shift,scale=a['ecd_shift_nm'],a['ecd_energy_scale']
    for mid,trans in methods.items():
        args=(a['ecd_fwhm_ev'],a['ecd_gauge'])
        ts=[dict(t,**{'r_'+args[1]:t['r_'+args[1]]*t['weight']}) for t in trans]
        limits={}
        for t in trans:
            limits[t['conformer']]=min(limits.get(t['conformer'],float('inf')),t['wavelength_nm'])
        edge=max(limits.values())
        curve=spectrum(ts,grid,*args,scale,shift)
        display=pearson(y,spectrum(ts,x,*args,scale,shift))
        scores={}
        for s in shifts:
            r=pearson(y,spectrum(ts,x,*args,1.,s))
            scan.append(dict(candidate=cid,method=mid,shift_nm=s,r=r,n=len(x),
                             shortwave_warning=bool(x[0]-s<edge)))
            if r is not None:
                scores[s]=r
        best=max(scores,key=lambda s:(scores[s],-abs(s)),default=None)
        rows.append(dict(candidate=cid,method=mid,model=METHODS[mid],n=len(x),min_nm=lo,max_nm=hi,
                         raw_r=scores.get(0),display_shift_nm=shift,energy_scale=scale,display_r=display,
                         scan_shift_nm=best,scan_r=scores.get(best),root_edge_nm=edge,
                         shortwave_warning=bool(edge>lo or edge/scale+shift>lo or
                                                (best is not None and edge+best>x[0]))))
        label='M'+mid+' '+METHODS[mid]+'  Δλ=%+g nm'%shift
        if scale!=1: label+='  E×%g'%scale
        if display is not None: label+='  r=%+.3f'%display
        curves[label]=curve
        available=peaks(grid,curve,.05)
        for i in sorted(keys,key=lambda i:-abs(y[i])):
            # Select by magnitude within the experimental band's neighborhood,
            # without using the sign to choose a match.
            nearby=[j for j in available if abs(grid[j]-x[i])<=20 and
                    min(keys,key=lambda k:abs(grid[j]-x[k]))==i]
            j=max(nearby,key=lambda j:abs(curve[j]),default=None)
            if j is not None:
                available.remove(j)
                signs[i][mid]=int(np.sign(curve[j]))
            else:
                j=None
            bands.append(dict(candidate=cid,method=mid,exp_nm=x[i],exp_de=y[i],
                              display_nm=grid[j] if j is not None else None,
                              display_de=curve[j] if j is not None else None,
                              same_sign=bool(y[i]*curve[j]>0) if j is not None else None))
    if not exp: status='仅理论谱'
    elif len(x)<5 or not np.ptp(y): status='实验窗口数据不足或恒定'
    elif not all(k in methods for k in ('01','02')): status='缺少双泛函交叉核对'
    elif any(p.get('01',0)*p.get('02',0)<0 for p in signs.values()): status='构型证据不足，显示谱双泛函候选峰异号，需核查峰对应'
    elif not keys or any(len(p.keys() & {'01','02'})<2 for p in signs.values()): status='关键峰匹配不完整，需人工核对'
    elif any(p['01']*y[i]<0 for i,p in signs.items()): status='关键峰与实验异号，需复核'
    else: status='匹配峰同号，仍需核查谱形及覆盖'
    return (dict(status=status,metrics=rows,key_peaks=len(keys)),
            dict(metrics=rows,shift_scan=scan,cotton_effects=bands),grid,curves,points)


def compare(folder,cid,methods,exp,a):
    summary,tables,grid,curves,points = evaluate(cid,methods,exp,a)
    for name,data in tables.items():
        if data: write_csv(folder/('ecd_'+name+'.csv'),list(data[0]),data)
    plot(folder/'ecd_methods',grid,curves,points or None,normalize=a['ecd_normalize'],
         title=cid+' / %s / FWHM %g eV'%(a['ecd_gauge'],a['ecd_fwhm_ev']))
    return summary


def html(metadata,escape):
    def number(v):
        return '—' if v is None else f'{v:+.3f}'
    output=[]
    for cid,group in metadata.get('comparison',{}).items():
        output.append('<h4>'+escape(cid)+' · '+escape(group['status'])+'</h4>')
        output.append('<table><tr><th>方法</th><th>窗口 nm / 点数</th><th>原始 r</th><th>显示 Δλ / r</th><th>探索 Δλ / r</th><th>短波覆盖</th></tr>')
        for r in group['metrics']:
            cells=['M'+r['method']+' '+r['model'],f"{r['min_nm']:g}–{r['max_nm']:g} / {r['n']}",
                   number(r['raw_r']),f"{r['display_shift_nm']:+g} / "+number(r['display_r']),
                   ('—' if r['scan_shift_nm'] is None else f"{r['scan_shift_nm']:+g} / "+number(r['scan_r'])),
                   ('需复核 ' if r['shortwave_warning'] else '')+f"{r['root_edge_nm']:.1f} nm"]
            output.append('<tr>'+''.join('<td>'+escape(c)+'</td>' for c in cells)+'</tr>')
        output.append('</table>')
    if output:
        m=metadata['modules'];a=metadata['settings']
        output.insert(0,'<p>'+escape(f"全 TDDFT · SMD({m['ecd_solvent']}) · {m['ecd_states']} 态 · {a['ecd_gauge']} · FWHM {a['ecd_fwhm_ev']} eV · 显示能量倍率 {a['ecd_energy_scale']}")+'</p>')
        output.append('<p>Δλ 单位 nm，正值红移。探索扫描 ±20 nm，未应用到显示谱。关键峰按显示谱 ±20 nm 内最近实验峰分区，取最强极值，需人工确认峰对应，详见各候选 ecd_cotton_effects.csv（有峰时生成）。短波界限取各构象末态波长最大值。</p>')
    return ''.join(output)
