function defaultAssignmentRows(d){
  var rows=[];
  (d?d.ch_table:[]).forEach(function(item){
    var c=item.orig,hs=item.hs,site=d.atom_sites[c],kind=['Cq','CH','CH2','CH3'][hs.length]||'CH'+hs.length;
    function add(key,nucleus,atoms,label,detail,exchangeable){
      rows.push({key:key,nucleus:nucleus,atoms:atoms,parent:c,label:label,detail:detail,
        signal:'',ppm:'',j_hz:'',exchangeable:!!exchangeable,enabled:!exchangeable});
    }
    if(item.symbol==='C'){
      add('C'+c,'C',[c],kind,site.hetero.join('、')||'—');
      if(hs.length===2){
        add('H'+c+'a','H',[hs[0]],'CH2 Ha','原子 H'+hs[0]);
        add('H'+c+'b','H',[hs[1]],'CH2 Hb','原子 H'+hs[1]);
      }else if(hs.length){
        add('H'+c,'H',hs,kind,hs.length===3?'3H 等价兼并 · 原子 '+hs.join(';'):'原子 H'+hs.join(';'));
      }
    }else{
      hs.forEach(function(h,idx){
        var exch=d.atom_sites[h].exchangeable;
        var base=exch||item.symbol+'H';
        var key=hs.length>1?(base+'-'+c+String.fromCharCode(97+idx)):(base+'-'+c);
        add(key,'H',[h],base,exch?'可交换质子（默认不纳入打分）· 原子 H'+h:'母原子 '+item.symbol+c+' · 原子 H'+h,exch);
      });
    }
  });
  return rows;
}
function setupAssignments(d){
  state.assignmentRows=defaultAssignmentRows(d);
  state.ch2Locks.clear();state.assignmentInput=d?state.inspected:'';state.alignmentVersion++;
  renderAssignments();syncAlignmentPicker();
}
function studioTable(headers){
  var table=makeNode('table');table.className='r3-table';
  var head=table.createTHead().insertRow();headers.forEach(function(label){var th=makeNode('th',label);th.scope='col';head.append(th)});
  table.createTBody();return table;
}
function markAtoms(box,atoms){
  box.querySelectorAll('.studio-atom').forEach(function(hit){hit.classList.toggle('active',atoms.includes(Number(hit.dataset.atom)))});
}
function switchStep3Tab(tab){
  var grid=tab!=='import';
  el('assignPaneGrid').hidden=!grid;el('assignPaneImport').hidden=grid;
  el('subtabGrid').classList.toggle('on',grid);el('subtabImport').classList.toggle('on',!grid);
}
function shiftSanityWarning(nucleus,raw){
  if(!raw||!raw.trim())return '';
  var v=Number(raw);if(!Number.isFinite(v))return '';
  if(nucleus==='C'){
    if(v<-10||v>250)return '超出常规 ¹³C 范围 (-10~250)';
    if(v>=0&&v<=12)return '数值偏低，确认未误填 ¹H 位移';
  }else{
    if(v<-2||v>18)return '超出常规 ¹H 范围 (-2~18)';
  }
  return '';
}
function jSanityWarning(raw){
  if(!raw||!raw.trim())return '';
  var tokens=raw.trim().split(/\s+/);
  for(var i=0;i<tokens.length;i++){
    var v=Number(tokens[i]);
    if(!Number.isFinite(v)||v<=0||v>35)return '请用空格分隔正数(0–35 Hz)，如 9.5 6.6';
  }
  return '';
}
function isLocked(row,v){
  // Only the pair checkbox overrides per-candidate imports. A CH in the reference
  // can correspond to a locked CH2 hydrogen in another candidate.
  if((row.label==='CH2 Ha'||row.label==='CH2 Hb')&&state.ch2Locks.has(row.parent)){
    return state.ch2Locks.get(row.parent);
  }
  return Boolean(row.bindings?.get(v)?.locked);
}
function renderAssignments(){
  var box=el('assignmentTables'), figure=el('assignmentSvg');box.replaceChildren();
  figure.innerHTML=state.structureDescriptors?state.structureDescriptors.assignment_svg:'';
  if(!state.assignmentRows.length){if(!state.structureDescriptors)figure.textContent='请先渲染主结构。';return}
  ['C','H'].forEach(function(nucleus){
    box.append(makeNode('h4',nucleus==='C'?'¹³C 碳谱填表':'¹H 氢谱填表'));
    var wrap=makeNode('div'),cols=nucleus==='H'
      ?['模型信号','类型 / 编号或杂原子','文献信号名（可选）','δ (ppm)','J (Hz，空格分隔，可选)','选项']
      :['模型信号','类型 / 编号或杂原子','文献信号名（可选）','δ (ppm)','选项'];
    var table=studioTable(cols);
    wrap.className='r3-scroll';wrap.append(table);box.append(wrap);
    state.assignmentRows.filter(function(row){return row.nucleus===nucleus}).forEach(function(row){
      var tr=table.tBodies[0].insertRow();tr.dataset.site=row.key;tr.tabIndex=0;
      tr.insertCell().textContent=row.key;tr.insertCell().textContent=row.label+' · '+row.detail;
      function inputFor(key,type,label,placeholder){
        var td=tr.insertCell(),input=makeNode('input');input.type=type;input.setAttribute('aria-label',row.key+' '+label);
        if(placeholder)input.placeholder=placeholder;
        if(type==='number')input.step='any';input.value=row[key]||'';input.disabled=!row.enabled;
        var warnEl=(key==='ppm'||key==='j_hz')?makeNode('span'):null;
        if(warnEl)warnEl.className='shift-hint';
        function syncWarn(){
          if(!warnEl)return;
          var msg=row.enabled?(key==='ppm'?shiftSanityWarning(row.nucleus,input.value):jSanityWarning(input.value)):'';
          warnEl.textContent=msg;input.classList.toggle('shift-warn',Boolean(msg));
        }
        input.oninput=function(){row[key]=input.value;if(type==='number')row.badInput=input.validity.badInput;syncWarn();updatePrepareSummary()};
        td.append(input);if(warnEl){td.append(warnEl);syncWarn()}return input;
      }
      var signal=inputFor('signal','text','文献信号名'),ppm=inputFor('ppm','number','实测 δ');
      var jInput=nucleus==='H'?inputFor('j_hz','text','耦合常数 J (Hz)','如 9.5 6.6'):null;
      var cell=tr.insertCell();
      if(row.exchangeable||row.label==='CH2 Ha'){
        var check=makeNode('input'),label=makeNode('label');check.type='checkbox';label.className='chk';cell.append(label);
        if(row.exchangeable){
          check.checked=row.enabled;label.append(check,' 纳入');tr.classList.toggle('muted-row',!row.enabled);
          check.onchange=function(){row.enabled=check.checked;signal.disabled=ppm.disabled=!row.enabled;if(jInput)jInput.disabled=!row.enabled;tr.classList.toggle('muted-row',!row.enabled);updatePrepareSummary()};
        }else{
          var pair=state.assignmentRows.filter(function(r){return r.parent===row.parent&&r.nucleus==='H'});
          var locks=allVariants().flatMap(function(v){return pair.map(function(r){return isLocked(r,v)})});
          check.checked=state.ch2Locks.get(row.parent)??(locks.length>0&&locks.every(Boolean));
          check.indeterminate=!check.checked&&locks.some(Boolean);
          label.append(check,' ch2_lock（成对）');
          if(check.indeterminate)check.title='保留各候选原锁定状态，点击后统一设置';
          check.onchange=function(){state.ch2Locks.set(row.parent,check.checked);check.title='';updatePrepareSummary()};
        }
      }
      function highlight(){
        box.querySelectorAll('tr.active').forEach(function(other){other.classList.remove('active')});
        tr.classList.add('active');markAtoms(figure,row.nucleus==='H'?[row.parent]:row.atoms);
      }
      tr.addEventListener('focusin',highlight);tr.addEventListener('click',highlight);
    });
  });
  figure.onclick=function(event){
    var hit=event.target.closest('[data-atom]');if(!hit)return;
    var row=state.assignmentRows.find(function(row){return row.atoms.includes(Number(hit.dataset.atom))});
    var target=row&&Array.from(box.querySelectorAll('[data-site]')).find(function(tr){return tr.dataset.site===row.key});
    if(target){target.focus();target.scrollIntoView({block:'nearest'})}
  };
}
function candidateId(v){return v.is_custom?v.id:v.id+'_'+v.label.replace(/,/g,'_')}
function mapCandidates(){return state.customVariants.filter(function(v){return !v.is_reference})}
function syncAlignmentPicker(){
  var select=el('alignCandidate'), old=select.value;
  select.replaceChildren();mapCandidates().forEach(function(v,index){var opt=makeNode('option',v.id+(v.selected?'':'（未选）'));opt.value=index;select.append(opt)});
  if(Array.from(select.options).some(function(option){return option.value===old}))select.value=old;
  renderAlignment();
}
function alignedAtoms(row,v){
  if(!v.is_custom||v.is_reference)return row.atoms.slice();
  if(v.mappingVersion!==state.alignmentVersion)return [];
  var text=(v.atomMap||{})[row.key]||'';
  return /^[1-9][0-9]{0,5}(;[1-9][0-9]{0,5})*$/.test(text)?text.split(';').map(Number):[];
}
function mappingIssue(row,atoms,sites){
  if(atoms.length!==row.atoms.length||new Set(atoms).size!==atoms.length)return '数量不符或存在重复';
  if(atoms.some(function(id){return !sites[id]||sites[id].element!==row.nucleus}))return '编号越界或核种不符';
  if(row.nucleus==='H'){
    var h=sites[atoms[0]],c=sites[h.parent];
    if(Boolean(h.exchangeable)!==row.exchangeable)return '可交换质子与碳氢不能混配';
    if(row.label==='CH3'&&(!c||c.element!=='C'||c.hs.length!==3||atoms.some(function(id){return !c.hs.includes(id)})))return '甲基三氢须来自同一 CH3';
    if(row.label.startsWith('CH2')&&(!c||c.element!=='C'||c.hs.length!==2||atoms.some(function(id){return !c.hs.includes(id)})))return '须对应同一 CH2 的氢';
  }
  return '';
}
function alignmentIssues(v){
  var seen=new Map(),errors=new Map(),sites=v.atom_sites;
  state.assignmentRows.forEach(function(row){
    if(!v.atomMap[row.key])return;
    var atoms=alignedAtoms(row,v),problem=mappingIssue(row,atoms,sites);
    if(problem)errors.set(row.key,problem);
    atoms.forEach(function(atom){
      if(seen.has(atom)){errors.set(row.key,'编号被多个位点使用');errors.set(seen.get(atom),'编号被多个位点使用')}
      seen.set(atom,row.key);
    });
    if(row.label==='CH2 Hb'){
      var key='H'+row.parent+'a', pair=sites[Number(v.atomMap[key])],current=sites[atoms[0]];
      if(pair&&current&&current.parent!==pair.parent){errors.set(row.key,'Ha/Hb 须来自同一 CH2');errors.set(key,'Ha/Hb 须来自同一 CH2')}
    }
  });
  return errors;
}
function checkAlignment(v){
  var errors=alignmentIssues(v);
  el('alignRows').querySelectorAll('input').forEach(function(input){var issue=errors.get(input.dataset.site)||'';
    input.setCustomValidity(issue);input.setAttribute('aria-invalid',issue?'true':'false');input.title=issue});
  showInline('alignFeedback',errors.size?'对齐需修正：'+Array.from(errors).map(function(item){return item.join(' · ')}).join('；'):'已填编号通过检查；空白位点需在导出该信号前补齐。',errors.size?'error':'');
}
function renderAlignment(){
  var v=mapCandidates()[Number(el('alignCandidate').value)], box=el('alignRows');box.replaceChildren();
  el('alignmentEditor').hidden=!v||!state.assignmentRows.length||structure()!==state.assignmentInput;
  if(el('alignmentEditor').hidden)return;
  var ref=el('alignReferenceSvg'),candidate=el('alignCandidateSvg');
  ref.innerHTML=state.structureDescriptors.assignment_svg;candidate.innerHTML=v.assignment_svg;
  var table=studioTable(['主结构信号','主结构原子号','候选模型原子号']);box.append(table);
  if(!v.atomMap||v.mappingVersion!==state.alignmentVersion){v.atomMap={};v.mappingVersion=state.alignmentVersion}
  state.assignmentRows.forEach(function(row){
    var tr=table.tBodies[0].insertRow(),input=makeNode('input');
    tr.insertCell().textContent=row.key;tr.insertCell().textContent=row.atoms.join(';');tr.insertCell().append(input);
    input.dataset.site=row.key;input.value=v.atomMap[row.key]||'';input.placeholder=row.atoms.length>1?'例如 4;5;6':'1-based';
    input.setAttribute('aria-label',v.id+' '+row.key+' 的模型原子号');
    function highlight(){
      markAtoms(ref,row.nucleus==='H'?[row.parent]:row.atoms);
      var candAtoms=alignedAtoms(row,v).map(function(a){return (v.atom_sites&&v.atom_sites[a]&&v.atom_sites[a].parent)||a});
      markAtoms(candidate,candAtoms);
    }
    input.onfocus=highlight;input.oninput=function(){v.atomMap[row.key]=input.value.trim();highlight();checkAlignment(v);updatePrepareSummary()};
  });
  checkAlignment(v);
}
function suggestAtomMap(){
  return readCandidates(readAtomMap);
}
async function readAtomMap(current){
  var v=mapCandidates()[Number(el('alignCandidate').value)],source=state.assignmentInput, version=state.alignmentVersion;
  if(!v||source!==structure())return;
  showInline('alignFeedback','正在匹配最大公共子结构…');
  try{
    var d=await post('/api/suggest-atom-map',{structure:source,candidate_structure:v.sdf_text,candidate_fmt:'sdf'});
    if(d.ok===false)throw new Error(d.error);
    if(version!==state.alignmentVersion||source!==structure()||v!==mapCandidates()[Number(el('alignCandidate').value)])return;
    var filled=0;
    state.assignmentRows.forEach(function(row){
      var map=row.nucleus==='C'?d.heavy_atom_map:d.hydrogen_map,atoms=row.atoms.map(function(atom){return map[atom]});
      if(!v.atomMap[row.key]&&!mappingIssue(row,atoms,v.atom_sites)){v.atomMap[row.key]=atoms.join(';');filled++}
    });
    renderAlignment();updatePrepareSummary();
    showToast((d.timed_out?'MCS 超时 · ':'')+'匹配 '+d.matched_atoms+'/'+d.reference_heavy_atoms+' 个重原子，新增 '+filled+' 处建议；请人工复核。','warning');
  }catch(error){
    if(current()&&version===state.alignmentVersion&&source===structure()&&v===mapCandidates()[Number(el('alignCandidate').value)])
      showInline('alignFeedback',error.message,'error')
  }
}
function backfillNmr(sorted){
  return readCandidates(()=>fillNmrGrid(sorted));
}
async function fillNmrGrid(sorted){
  if(!state.assignmentRows.length||structure()!==state.assignmentInput){showToast('请先渲染当前主结构');return}
  var input=el('nmr').value,version=state.alignmentVersion;
  try{
    var peaks=input.trim()?await readNmr(input):(state.csvRows||[]);
    if(!peaks||input!==el('nmr').value||version!==state.alignmentVersion||structure()!==state.assignmentInput)return;
    if(!peaks.length)throw new Error('请先粘贴 SI 文本或上传 experiment.csv');
    if(peaks===state.gridSource&&state.observations.some(function(obs){return obs.bindings})&&
       state.observations.every(function(obs){return !obs.row||state.assignmentRows.includes(obs.row)})){
      switchStep3Tab('grid');return;
    }
    var fresh=defaultAssignmentRows(state.structureDescriptors);
    fresh.forEach(function(row){
      var old=state.assignmentRows.find(function(item){return item.key===row.key});
      if(row.exchangeable&&old)row.enabled=old.enabled;
    });
    var pairs=['C','H'].map(function(nucleus){
      var rows=fresh.filter(function(row){return row.nucleus===nucleus&&row.enabled});
      var selected=peaks.filter(function(peak){return peak.nucleus===nucleus});
      if(selected.length>rows.length)throw new Error(nucleus+' 峰数超过可填位点；请核对重叠/可交换峰，或使用独立峰表模式');
      if(sorted)selected.sort(function(a,b){return Number(b.ppm)-Number(a.ppm)});
      return [rows,selected];
    });
    var bound=new Map();
    pairs.forEach(function(pair){pair[1].forEach(function(peak,i){
      var row=pair[0][i];bound.set(peak,row);
      row.signal=peak.signal;row.ppm=String(peak.ppm_text??peak.ppm);
      row.j_hz=(row.nucleus==='H'&&peak.j_hz)?String(peak.j_hz):'';row.badInput=false;
    })});
    state.assignmentRows=fresh;state.ch2Locks.clear();state.gridSource=peaks;
    state.observations=peaks.map(function(peak){return {peak:peak,row:bound.get(peak)}});
    state.alignmentVersion++;
    mapCandidates().forEach(function(v){
      var old=v.mappingVersion===version?v.atomMap||{}:{};
      v.atomMap={};
      bound.forEach(function(row){if(old[row.key])v.atomMap[row.key]=old[row.key]});
      v.mappingVersion=state.alignmentVersion;
    });
    el('assignmentMode').value='assigned';renderAssignments();syncAlignmentPicker();switchStep3Tab('grid');updatePrepareSummary();
    showInline('assignmentFeedback','已回填 '+peaks.length+' 条峰；仅作录入起点，请逐一核对归属。','success');
  }catch(error){showInline('assignmentFeedback',error.message,'error')}
}
function atomSetKey(atoms){
  return atoms.slice().sort(function(a,b){return a-b}).join(';');
}
function restoreAssignments(peaks,assignments,variants){
  // Bind observations in file order. Site rows are editable views of those bindings.
  var observations=new Map(peaks.map(function(peak){
    return [peak.signal,{peak:peak,bindings:new Map()}];
  }));
  var candidates=new Map(variants.map(function(v){return [v.id,v]}));
  assignments.forEach(function(a,index){
    var binding={atoms:a.atoms,index:index,locked:/^(true|1|yes|locked)$/i.test(a.ch2_lock||'')};
    observations.get(a.signal).bindings.set(candidates.get(a.candidate),binding);
  });
  state.observations=Array.from(observations.values());
  var reference=variants[0], sites=reference.atom_sites;
  var byAtoms=new Map(state.assignmentRows.map(function(row){return [atomSetKey(row.atoms),row]}));
  variants.slice(1).forEach(function(v){v.atomMap={};v.mappingVersion=state.alignmentVersion});
  state.observations.forEach(function(observation){
    var peak=observation.peak, binding=observation.bindings.get(reference);
    var atoms=binding.atoms.split(';').map(Number), key=atomSetKey(atoms), row=byAtoms.get(key);
    if(!row&&peak.nucleus==='H'&&atoms.length===2){
      var parent=sites[atoms[0]].parent, carbon=sites[parent];
      if(carbon&&carbon.element==='C'&&atomSetKey(carbon.hs)===key){
        // Replace the two free sites with ONE observation. Do not change its atom order.
        var first=byAtoms.get(String(atoms[0])), second=byAtoms.get(String(atoms[1]));
        row={...first,key:'H'+parent,label:'CH2',detail:'2H · '+binding.atoms};
        state.assignmentRows=state.assignmentRows.filter(function(r){return r!==first&&r!==second});
        state.assignmentRows.push(row);
      }
    }
    if(!row)return;
    row.atoms=atoms;
    row.signal=peak.signal;row.enabled=true;
    row.ppm=String(peak.ppm_text??peak.ppm);row.j_hz=String(peak.j_hz??'');
    row.bindings=observation.bindings;
    observation.row=row;
    variants.slice(1).forEach(function(v){
      v.atomMap[row.key]=observation.bindings.get(v).atoms;
    });
  });
  renderAssignments();renderAlignment();
}
function observationRows(){
  var bound=state.observations.map(function(obs){
    if(!obs.row||!state.assignmentRows.includes(obs.row)||!obs.row.enabled||!obs.row.ppm.trim()){
      throw new Error(obs.peak.signal+' 的归属未能完整回填');
    }
    return obs.row;
  });
  var used=new Set(bound);
  return bound.concat(state.assignmentRows.filter(function(row){
    return !used.has(row)&&row.enabled&&(row.ppm.trim()||row.badInput);
  }));
}
function assignedPayload(chosen){
  var rows=observationRows();
  if(!rows.length)return {experiment_rows:[],assignment_rows:[]};
  if(structure()!==state.assignmentInput)throw new Error('结构文本已修改，请重新渲染，不可导出旧归属');
  var usedSignals=new Set(),candidateIds=new Set(),assignments=[];
  var peaks=rows.map(function(row,index){
    var signal=row.signal.trim()||row.key;
    if(usedSignals.has(signal))throw new Error('重复文献信号名：'+signal);usedSignals.add(signal);
    if(row.badInput||!Number.isFinite(Number(row.ppm)))throw new Error(row.key+' 的 δ 不是有限数字');
    var peak={...state.observations[index]?.peak,signal:signal,nucleus:row.nucleus,ppm:row.ppm,ppm_text:row.ppm};
    delete peak.j_hz;
    if(row.nucleus==='H'&&row.j_hz&&row.j_hz.trim()){
      var jErr=jSanityWarning(row.j_hz);
      if(jErr)throw new Error(row.key+' 的 J：'+jErr);
      peak.j_hz=row.j_hz.trim().split(/\s+/).join(' ');
    }
    return peak;
  });
  chosen.forEach(function(v){
    var cid=candidateId(v),sites=(v.is_custom&&!v.is_reference)?v.atom_sites:state.structureDescriptors.atom_sites;
    if(candidateIds.has(cid.toLowerCase()))throw new Error('候选 ID 重复：'+cid);
    candidateIds.add(cid.toLowerCase());
    if(v.is_custom&&!v.is_reference&&v.atomMap){
      var issues=alignmentIssues(v);
      if(issues.size)throw new Error(cid+' / '+Array.from(issues.entries())[0].join('：'));
    }
    var seen=new Set(),mapped=new Map();
    rows.forEach(function(row,index){
      var atoms=alignedAtoms(row,v),problem=mappingIssue(row,atoms,sites);
      if(problem||atoms.some(function(atom){return seen.has(atom)}))throw new Error(cid+' / '+row.key+'：'+(problem||'编号重复')+'，请检查候选对齐器');
      atoms.forEach(function(atom){seen.add(atom)});mapped.set(row.key,atoms);
      var site=sites[atoms[0]], locked=isLocked(row,v), carbon=sites[site.parent];
      if(locked&&(!carbon||carbon.element!=='C'||carbon.hs.length!==2||atoms.length!==1)){
        throw new Error(cid+' / '+row.key+'：锁定的氢须属于 CH2');
      }
      assignments.push({order:row.bindings?.get(v)?.index??Infinity,
        data:{candidate:cid,signal:peaks[index].signal,atoms:atoms.join(';'),
          hybridization:site.hybridization,carbon_type:site.carbon_type,heavy_atom:site.heavy_atom,ch2_lock:locked}});
    });
    rows.filter(function(row){return row.label==='CH2 Hb'}).forEach(function(row){
      var a=mapped.get('H'+row.parent+'a'),b=mapped.get(row.key);
      if(a&&sites[a[0]].parent!==sites[b[0]].parent)throw new Error(cid+' / C'+row.parent+'：Ha/Hb 须来自同一候选 CH2');
    });
  });
  // The assignment file can be interleaved independently of the peak table.
  assignments.sort(function(a,b){return a.order-b.order});
  return {experiment_rows:peaks,assignment_rows:assignments.map(function(a){return a.data})};
}
