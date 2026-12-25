"""Prepare and render a dependency-free, offline molecule viewer for reports."""

import json
import math


def weighted_geometries(candidate):
    """Yield positive finite weights and ordered, finite XYZ atom tuples."""
    records = candidate.get('conformers') if isinstance(candidate, dict) else None
    for record in records if isinstance(records, list) else ():
        if not isinstance(record, dict):
            continue
        geometry = record.get('geometry')
        if not isinstance(geometry, (list, tuple)) or not geometry:
            continue
        try:
            weight = float(record['weight'])
            if not 0 < weight <= 1 or isinstance(record['weight'], bool):
                continue
            atoms = []
            for row in geometry:
                if not isinstance(row, (list, tuple)) or len(row) != 4:
                    break
                element, x, y, z = row
                if not (isinstance(element, str) and element.isascii() and 1 <= len(element) <= 2
                        and element[0].isupper() and (len(element) == 1 or element[1].islower())):
                    break
                xyz = (float(x), float(y), float(z))
                if not all(map(math.isfinite, xyz)) or any(isinstance(n, bool) for n in (x, y, z)):
                    break
                atoms.append((element, *xyz))
            else:
                yield record, weight, atoms
        except (KeyError, TypeError, ValueError, OverflowError):
            continue


def collect(ensembles, geometries, labels, carbons, candidates, infer_bonds):
    import numpy as np

    entries = ensembles.get('candidates', {})
    available = [cid for cid in candidates if geometries.get(cid)]
    if not available:
        return []
    ref_id = next((cid for cid in entries if cid in available), available[0])
    ref = geometries[ref_id]
    ref_xyz = np.array([r[1:] for r in ref], dtype=float)
    ref_elements = [r[0] for r in ref]
    ref_sites = {name: atom-1 for (cid, atom), name in carbons.items() if cid == ref_id}
    output = []

    def register(coords, moving, target):
        center, fixed_center = moving.mean(axis=0), target.mean(axis=0)
        u, _, v = np.linalg.svd((moving-center).T @ (target-fixed_center))
        sign = np.eye(3)
        sign[-1, -1] = np.linalg.det(u @ v)
        return (coords-center) @ u @ sign @ v + fixed_center

    for cid in available:
        geometry = geometries[cid]
        elements = [r[0] for r in geometry]
        representative = np.array([r[1:] for r in geometry], dtype=float)
        heavy = [i for i, el in enumerate(elements) if el != 'H'] or list(range(len(elements)))
        candidate = entries.get(cid)
        if not isinstance(candidate, dict):
            candidate = {}
        registered = []
        for record, weight, atoms in weighted_geometries(candidate):
            if [r[0] for r in atoms] == elements:
                frame = np.array([r[1:] for r in atoms], dtype=float)
                frame = register(frame, frame[heavy], representative[heavy])
                registered.append((record, weight, frame))
        total = math.fsum(weight for _, weight, _ in registered)
        normalized = bool(registered) and math.isclose(total, 1, abs_tol=1e-8)
        coords, count = representative.copy(), 0
        if normalized:
            coords = sum((weight * frame for _, weight, frame in registered), np.zeros_like(representative))
            count = len(registered)
        pairs = [(atom-1, ref_sites[name]) for (owner, atom), name in carbons.items()
                 if owner == cid and name in ref_sites]
        # 仅当已有共享碳确为恒等对应时才用恒等兜底；编号置换的区域异构体不得静默叠合（A5）。
        identity_ok = bool(pairs) and all(atom-1 == ref_sites[name]
                                          for (owner, atom), name in carbons.items()
                                          if owner == cid and name in ref_sites)
        if len(pairs) < 3 and elements == ref_elements and identity_ok:
            pairs = [(i, i) for i in heavy]
        shared = len(pairs) >= 3
        if shared:
            moving, fixed = zip(*pairs)
            coords = register(coords, coords[list(moving)], ref_xyz[list(fixed)])-ref_xyz[list(fixed)].mean(axis=0)
            aligned_frames = [(record, weight, register(frame, frame[list(moving)], ref_xyz[list(fixed)])
                               -ref_xyz[list(fixed)].mean(axis=0)) for record, weight, frame in registered]
        else:
            coords -= coords[heavy].mean(axis=0)
            aligned_frames = [(record, weight, frame-frame[heavy].mean(axis=0))
                              for record, weight, frame in registered]
        names = {atom: name for (owner, atom), name in carbons.items() if owner == cid}
        highlight = set()
        for label, mapping in labels.items():
            atoms = mapping.get(cid, [])
            if len(atoms) == 1:
                names[atoms[0]] = label
                if label.endswith(('-Ha', '-Hb')):
                    highlight.add(atoms[0])
        # Keep the single hydrogens attached to the carbons next to CH2 sites in view.
        bonds = candidate.get('bonds') or infer_bonds(geometry, cid)
        neighbours = {i+1: set() for i in range(len(elements))}
        for a,b in bonds:
            if a in neighbours and b in neighbours:
                neighbours[a].add(b)
                neighbours[b].add(a)
        next_to = {adj for h in highlight for carbon in neighbours[h] for adj in neighbours[carbon]
                   if elements[adj-1] == 'C'}
        highlight.update(h for h in range(1,len(elements)+1) if elements[h-1] == 'H'
                         and names.get(h, '').startswith('H') and neighbours[h] & next_to)

        def atom_rows(frame):
            return [{'name': names.get(i+1,f'{el}{i+1}'), 'element': el,
                     'xyz': np.round(frame[i], 5).tolist(), 'focus': i+1 in highlight}
                    for i,el in enumerate(elements)]

        atoms = atom_rows(coords)
        top_conformers = [dict(
            id=str(record.get('id') or 'c{:04d}'.format(index+1)), weight=weight, atoms=atom_rows(frame))
            for index, (record, weight, frame) in enumerate(sorted(
                aligned_frames, key=lambda item: -item[1])[:5])]
        output.append(dict(candidate=cid, atoms=atoms, bonds=bonds, count=count, valid_count=len(registered),
                           conformers=top_conformers, shared=shared))
    return output


def render(items, escape, *, conformers_only=False):
    if not items:
        return ''
    data = json.dumps(items, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    options = ''.join(f'<option value="{i}">{escape(item["candidate"])}</option>' for i,item in enumerate(items))
    second = ('<label>右侧 <select id="mol-right">'+options+'</select></label>' if len(items)>1 else '')
    max_rank = max((len(item.get('conformers') or []) for item in items), default=0)
    conformer_options = '<option value="average">Boltzmann 加权平均</option>' + ''.join(
        '<option value="top-{}">Top-{} 真实构象</option>'.format(rank, rank)
        for rank in range(1, max_rank+1))
    distribution = []
    for item in items:
        bars = ''.join('<div class="conf-row"><span>Top-{} · {}</span><span class="conf-track">'
                       '<i style="width:{:.2f}%"></i></span><b class="numeric-cell">{:.1f}%</b></div>'.format(
                           rank, escape(conf['id']), min(100.0, max(0.0, float(conf['weight'])*100)),
                           float(conf['weight'])*100)
                       for rank, conf in enumerate(item.get('conformers') or [], 1))
        distribution.append('<div class="conf-candidate"><b>{}</b><span class="conf-count">有效构象数：{}</span>{}</div>'.format(
            escape(item['candidate']), int(item.get('valid_count', item.get('count')) or 0),
            (bars + ('<span class="hint">权重未归一化，不显示加权平均。</span>' if bars and not item.get('count') else ''))
            if bars else '<span class="hint">无有效 Boltzmann 权重</span>'))
    chart = ('<div class="conformer-distribution"><h3>构象系综分布</h3>'
             '<p>展示有效构象数量及按 Boltzmann 权重排序的 Top-5；权重沿用结构系综数据。</p>'
             '<div class="conf-grid">'+''.join(distribution)+'</div></div>')
    ch2_legend = ('' if conformers_only else
                  '<span><i class="mol-dot ha"></i>Ha</span><span><i class="mol-dot hb"></i>Hb</span>')
    selection_hint = '点击结构原子以高亮。' if conformers_only else '点击峰表或结构原子以联动高亮。'
    return ('<section id="structure3d"><h2>全分子 3D 结构</h2>'
            '<p>拖动旋转，滚轮缩放。可切换加权平均或真实主力构象；左右使用同一视角。</p>'
            +chart+'<div class="mol-controls"><label>左侧 <select id="mol-left">'+options+'</select></label>'+second+
            '<label>构象 <select id="mol-conformer">'+conformer_options+'</select></label>'
            '<label><input id="mol-hydrogens" type="checkbox">全部氢</label>'
            '<label><input id="mol-labels" type="checkbox" checked>标号</label>'
            '<button type="button" id="mol-reset">重置视角</button></div>'
            '<div class="mol-legend" aria-label="原子颜色图例">'+ch2_legend+
            '<span><i class="mol-dot hetero"></i>杂原子</span><span><i class="mol-dot carbon"></i>碳</span></div>'
            '<p id="mol-selection-status" class="mol-selection-status" aria-live="polite">'+selection_hint+'</p>'
            '<div class="mol-panels" id="mol-panels"></div>'
            '<script type="application/json" id="mol-data">'+data+'</script></section>')


STYLE = """
.mol-controls,.mol-panels{display:flex;flex-wrap:wrap;gap:12px;align-items:center}
.mol-controls{margin:12px 0}.mol-controls select,.mol-controls button{font:inherit}
.mol-legend{display:flex;gap:14px;flex-wrap:wrap;color:#475569;font-size:12px}
.mol-dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px;vertical-align:-1px;border:1px solid #fff;box-shadow:0 0 0 1px #94a3b8}
.mol-dot.ha{background:#2563eb}.mol-dot.hb{background:#d97706}.mol-dot.hetero{background:#b12d44}.mol-dot.carbon{background:#334155}
.mol-selection-status{font-size:12px;color:#475569;min-height:1.4em}
.conformer-distribution{border:1px solid var(--border);background:var(--surface-muted);border-radius:var(--radius-card);padding:var(--space-3);margin:var(--space-3) 0}
.conformer-distribution h3{font-size:14px;margin:0 0 4px}.conformer-distribution p{font-size:12px;color:#64748b;margin:0 0 10px}
.conf-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px}
.conf-candidate{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-sm);padding:var(--space-2);font-size:12px}
.conf-count{float:right;color:#64748b}.conf-row{display:grid;grid-template-columns:90px 1fr 45px;gap:7px;align-items:center;margin-top:6px;font-variant-numeric:tabular-nums}
.conf-track{height:8px;background:var(--border);border-radius:99px;overflow:hidden}
.conf-track i{height:100%;display:block;background:var(--accent);border-radius:inherit}
.mol-card{flex:1 1 342px;min-width:0;border:1px solid #e0e7ef;border-radius:8px;padding:8px;color:#334155}
.mol-card h3{margin:4px 8px;font-size:15px}.mol-card canvas{display:block;width:100%;height:330px;touch-action:none;cursor:grab}
.mol-card canvas:active{cursor:grabbing}.mol-card canvas:focus-visible{outline:2px solid #3b5bdb}
"""

SCRIPT = """
(() => {
  const data=document.getElementById('mol-data'); if (!data) return;
  const models=JSON.parse(data.textContent), holder=document.getElementById('mol-panels');
  const left=document.getElementById('mol-left'), right=document.getElementById('mol-right');
  const conformer=document.getElementById('mol-conformer');
  const hydrogens=document.getElementById('mol-hydrogens'), labels=document.getElementById('mol-labels');
  const status=document.getElementById('mol-selection-status');
  let highlighted=new Set(),highlightCandidate=null;
  if (right) right.selectedIndex=1;
  const views=[left,right].filter(Boolean).map(select=>{
    const card=document.createElement('div'); card.className='mol-card';
    const title=document.createElement('h3'), cv=document.createElement('canvas');
    title.setAttribute('data-no-i18n','1');
    cv.tabIndex=0; cv.setAttribute('aria-label','分子结构，方向键旋转；点击原子可联动');
    card.append(title,cv); holder.append(card); return {title,cv,select,points:[],model:null};
  });
  let yaw=-.43,pitch=.59,zoom=1,drag=null;
  const color=(a)=>a.name.endsWith('-Ha')?'#2563eb':a.name.endsWith('-Hb')?'#d97706':
    ({C:'#334155',O:'#b12d44',N:'#285bad',S:'#ae8206',H:a.focus?'#7845a5':'#93a1ad'})[a.element]||'#437066';
  window.highlightReportAtoms=function(atomNos,candidate){
    highlighted=new Set((atomNos||[]).map(Number).filter(Number.isFinite));highlightCandidate=candidate||null;
    if(candidate){
      const index=models.findIndex(item=>item.candidate===candidate);
      const visible=views.some(view=>models[Number(view.select.value)].candidate===candidate);
      if(index>=0&&!visible&&views.length)views[0].select.value=String(index);
    }
    const labelsFound=models.filter(model=>!candidate||model.candidate===candidate).flatMap(model=>model.atoms.filter((atom,index)=>
      highlighted.has(index+1)).map(atom=>atom.name));
    status.textContent=labelsFound.length?'联动高亮：'+Array.from(new Set(labelsFound)).join('、'):'点击峰表或结构原子以联动高亮。';
    draw();
  };
  window.clearReportAtomHighlight=function(){highlighted.clear();highlightCandidate=null;status.textContent='点击峰表或结构原子以联动高亮。';draw()};
  function draw() {
    const isEn=window._reportLang==='en';
    const frame=conformer?conformer.value:'average';
    const items=views.map(v=>{
      const base=models[Number(v.select.value)];
      if(frame==='average')return {...base,_frameLabel:base.count?(isEn?'Boltzmann Weighted Average':'Boltzmann 加权平均'):(isEn?'Representative Conformer (unweighted)':'代表构象（无加权平均）')};
      const rank=parseInt(frame.slice(4),10)-1, actual=(base.conformers||[])[rank];
      return actual?{...base,atoms:actual.atoms,_frameLabel:'Top-'+(rank+1)+' '+actual.id+' · '+(actual.weight*100).toFixed(1)+'%'}
        :{...base,_frameLabel:isEn?'Representative Conformer (not in candidate)':'代表构象（该候选无此构象）'};
    });
    const radius=Math.max(.7,...items.flatMap(m=>m.atoms.map(a=>Math.hypot(...a.xyz))));
    views.forEach((view,i)=>{
      const m=items[i], dpr=window.devicePixelRatio||1, cv=view.cv;
      view.model=m;
      const w=cv.clientWidth,h=cv.clientHeight; if (!w) return;
      cv.width=Math.round(w*dpr); cv.height=Math.round(h*dpr);
      const ctx=cv.getContext('2d'); ctx.scale(dpr,dpr);
      const note=m.count>1?(isEn?m.count+' valid conformers':m.count+' 个有效构象'):m.count===1?(isEn?'1 conformer':'单构象'):(isEn?'Representative Conformer':'代表构象');
      view.title.textContent=m.candidate+' · '+m._frameLabel+' · '+note+(m.shared?'':(isEn?' · Independent view':' · 独立视角'));
      const a=Math.cos(yaw),b=Math.sin(yaw),c=Math.cos(pitch),s=Math.sin(pitch);
      const scale=Math.min(w,h)*.39*zoom/radius;
      const points=m.atoms.map((atom,index)=>{
        const [x,y,z]=atom.xyz, yy=y*c-z*s, zz=y*s+z*c;
        const reportHighlight=highlighted.has(index+1)&&(!highlightCandidate||m.candidate===highlightCandidate);
        return {...atom,index,x:w/2+(x*a+zz*b)*scale,y:h/2-yy*scale,z:zz*a-x*b,
                reportHighlight,visible:atom.element!=='H'||atom.focus||hydrogens.checked||reportHighlight};
      });
      view.points=points;
      ctx.lineCap='round';
      for (const [i,j] of m.bonds) {
        const a=points[i-1],b=points[j-1]; if (!a?.visible||!b?.visible) continue;
        ctx.strokeStyle=a.element==='H'||b.element==='H'?'#aab6c5':'#74869a';ctx.lineWidth=2.5;
        ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();
      }
      const shown=points.filter(p=>p.visible).sort((a,b)=>a.z-b.z);
      for (const p of shown) {
        ctx.fillStyle=p.reportHighlight?'#dc2626':color(p);ctx.strokeStyle=p.reportHighlight?'#7f1d1d':'#fff';
        ctx.lineWidth=p.reportHighlight?2.4:1.15;
        ctx.beginPath();ctx.arc(p.x,p.y,p.element!=='H'?6.4:p.focus?5.5:3.8+(p.reportHighlight?2:0),0,6.284);ctx.fill();ctx.stroke();
      }
      if (labels.checked) {
        const placed=[];
        const ordered=shown.slice().sort((a,b)=>(b.focus?1:0)-(a.focus?1:0)||b.z-a.z);
        for (const p of ordered) {
          if (p.element==='H'&&!p.focus&&!p.reportHighlight) continue;
          const lx=p.x+8, ly=p.y-6, bw=p.name.length*7.2+4;
          const box={x0:lx-2,y0:ly-12,x1:lx+bw,y1:ly+4};
          if (placed.some(q=>box.x0<q.x1&&box.x1>q.x0&&box.y0<q.y1&&box.y1>q.y0)) continue;
          placed.push(box);
          ctx.font=(p.focus?'bold ':'')+'12px Segoe UI, sans-serif';ctx.lineWidth=3.4;
          ctx.strokeStyle='#fff';ctx.fillStyle=color(p);ctx.strokeText(p.name,lx,ly);ctx.fillText(p.name,lx,ly);
        }
      }
    });
  }
  for (const {cv,select} of views) {
    select.addEventListener('change',draw);
    cv.addEventListener('pointerdown',e=>{drag=[e.clientX,e.clientY];cv.setPointerCapture(e.pointerId)});
    cv.addEventListener('pointermove',e=>{if (!drag) return;
      yaw+=(e.clientX-drag[0])*.012;pitch+=(e.clientY-drag[1])*.012;drag=[e.clientX,e.clientY];draw()});
    for (const event of ['pointerup','pointercancel','lostpointercapture']) cv.addEventListener(event,()=>drag=null);
    cv.addEventListener('click',e=>{
      const rect=cv.getBoundingClientRect(),x=e.clientX-rect.left,y=e.clientY-rect.top;
      const point=cv.parentElement && views.find(view=>view.cv===cv);
      const nearest=(point?point.points:[]).filter(atom=>atom.visible).map(atom=>({atom,
        distance:Math.hypot(atom.x-x,atom.y-y)})).sort((a,b)=>a.distance-b.distance)[0];
      if(nearest&&nearest.distance<16)window.dispatchEvent(new CustomEvent('report-atom-selected',
        {detail:{atoms:[nearest.atom.index+1],candidate:point.model.candidate}}));
    });
    cv.addEventListener('wheel',e=>{e.preventDefault();zoom=Math.min(3.2,Math.max(.38,zoom*Math.exp(-e.deltaY*.001)));draw()},{passive:false});
    cv.addEventListener('keydown',e=>{
      if (!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)) return;
      e.preventDefault();yaw+=(e.key==='ArrowRight')*.15-(e.key==='ArrowLeft')*.15;
      pitch+=(e.key==='ArrowDown')*.15-(e.key==='ArrowUp')*.15;draw();
    });
  }
  for (const el of [hydrogens,labels,conformer]) el.addEventListener('change',draw);
  document.getElementById('mol-reset').addEventListener('click',()=>{yaw=-.43;pitch=.59;zoom=1;draw()});
  window.addEventListener('autoconfonmr-lang-changed',draw);
  new ResizeObserver(draw).observe(holder);
  draw();
})();
"""
