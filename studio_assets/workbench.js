{{model-state.js}}
{{pbs-plan.js}}
{{destination.js}}
{{requests.js}}
function structure(){return document.getElementById('smiles').value}
function allVariants(){return state.enumVariants.concat(state.customVariants)}
function selectedVariants(){return allVariants().filter(function(v){return v.selected!==false})}
function showToast(message,type){
  type=type||'error';var region=el('toastRegion'),toast=document.createElement('div');toast.className='toast '+type;toast.setAttribute('role',type==='error'?'alert':'status');
  toast.textContent=String(message||'操作失败');region.appendChild(toast);
  window.setTimeout(function(){toast.classList.add('leaving');window.setTimeout(function(){toast.remove()},250)},4500);
}
function showInline(id,message,type){var node=el(id);if(!node)return;node.textContent=message||'';node.className='inline-feedback'+(type?' '+type:'')}
function renderMethodsPlan(data){
  var d=state.structureDescriptors, config=taskChoices(), m=config.modules, chosen=selectedVariants();
  renderChemicalAdvice();
  var fast=m.conformer_weight==='gfn2_energy', solvent=el('solvent').value;
  var mode=el('mode').value;
  var assigned=data.assignment_rows.length>0;
  var filled=assigned?state.assignmentRows.filter(function(row){return row.enabled&&row.ppm.trim()}):[];
  var independent=!assigned&&data.experiment_rows.length>0;
  var budget=budgetProfiles[el('budget').value]||{gfn2_energy_window_kcal:5};
  var windowValue=el('gfn2_win').value||(el('polyolProfile')?.checked?5:budget.gfn2_energy_window_kcal);
  el('planSampling').textContent='构象采样：'+el('sampling_engine').value+' · '+(el('sampling_solvation').value==='alpb'?'ALPB('+solvent+')':'气相')+
    ' · GFN2 能量窗 '+windowValue+' kcal/mol · OpenConf '+(el('openconf_enabled').value==='true'?'开启（最多 50 个补充构象）':'关闭')+
    (el('polyolProfile')?.checked?' · 约 2/3 低能保底，其余按氢键拓扑和重原子 RMSD 补齐':'');
  var engine=el('opt_engine'),cap=currentConformerCeiling();
  var ceiling=Number.isNaN(cap)?'无效':cap===Infinity?'不限':String(cap), estimate=Number.isFinite(cap)?' = 最多 '+chosen.length*cap+' 个':'';
  el('planOpt').textContent=fast?'几何优化与频率：跳过 DFT；按 GFN2 电子能加权。':
    '几何优化与频率：'+engine.options[engine.selectedIndex].text+' · '+(el('opt_solvation').value==='cpcm'?'CPCM('+solvent+')':'气相')+
    ' · 单候选 DFT 上限 '+ceiling+'，估算 '+chosen.length+' × '+ceiling+estimate;
  if(!fast&&el('polyolProfile')?.checked){
    var slots=el('hbondSlots').value||Math.floor(cap/3), spCutoff=el('hbondSpWindow').value||'3.5';
    el('planOpt').textContent+=' · 补充名额 '+slots+' · 单点能超过 '+spCutoff+' kcal/mol 跳过频率和 NMR';
  }
  var nmr=config.nmr_methods.map(function(id){
    var details=nmrMethodDetails[id], model='ORCA7 CPCM('+solvent+')';
    var kind='DP4+ / STS C';
    return id+' '+details[0]+'/'+details[1]+' · '+model+' · '+kind;
  });
  el('planNmr').textContent='NMR 屏蔽张量：'+(nmr.length?'\n'+nmr.join('\n'):'未启用');
  var locks=[...new Set(filled.filter(function(row){return chosen.some(function(v){return isLocked(row,v)})}).map(function(row){return 'C'+row.parent}))];
  var extras=[m.coupling?'J：JHH_fast · pcJ-1':'J：关',m.noe?'NOE：空间距离辅助':'NOE：关',
    m.spectra?'模拟谱图：启用':'模拟谱图：关',m.ecd?'TDDFT ECD：'+m.ecd_methods.map(function(id){return {'01':'CAM-B3LYP/ma-def2-TZVP','02':'PBE0/ma-def2-TZVP','03':'CAM-B3LYP/def2-SVPD'}[id]||id}).join(' / ')+' · SMD('+(m.ecd_solvent||'methanol')+') / '+(m.ecd_states||50)+' 态':'TDDFT ECD：关',
    'CH₂：shift_rank；已锁定 '+(locks.join('、')||'无')];
  el('planExtras').textContent='附加谱学与后处理：\n'+extras.join(' · ');
  var names=chosen.flatMap(function(v){var path='inputs/'+candidateId(v);return v.sdf_text?[path+'.pdb',path+'.sdf']:[path+'.pdb']});
  if(assigned||independent)names.push('experiment.csv');
  if(assigned)names.push('assignments.csv');
  if(mode==='export')names.push('studio_export.json');else names.push('job.json','project.ini','计算方案.md','01_submit.sh / 02_status.sh / 03_compare.sh / 04_collect.sh');
  if(assigned||independent)names.push('studio_cluster_steps.txt');
  var reportHint=m.base==='conformers'?'作业完成后自动生成构象诊断报告，可查看 3D 结构、相对能量和布居。':
    (assigned||independent?'作业完成后自动生成离线诊断报告。':'实验数据未齐时，诊断报告先展示已完成的计算结果。');
  el('planFiles').textContent='集群迁移文件：'+names.join('、')+'。 '+reportHint;
  var commands=clusterSteps[mode].slice();
  commands.push(...clusterSteps.submit);
  commands.push('bash 03_compare.sh'+(independent&&m.base==='nmr'?' --auto-assign':''));
  el('clusterCommands').textContent=el('clusterCommands').dataset.zhCmd=commands.join('\n')+'\n';
}
async function copyClusterCommands(){
  var box=el('clusterCommands');
  try{await navigator.clipboard.writeText(box.textContent);showToast('已复制集群迁移命令。','success')}
  catch(error){var range=document.createRange(),selection=window.getSelection();range.selectNodeContents(box);selection.removeAllRanges();selection.addRange(range);showToast('命令已选中，请按 Ctrl+C 复制。','warning')}
}
function currentConformerCeiling(){
  var field=el('cap'),raw=field.value.trim();
  if(field.validity&&field.validity.badInput)return NaN;
  if(raw!==''){
    var explicit=Number(raw);
    if(!/^[+-]?[0-9]+$/.test(raw)||!Number.isSafeInteger(explicit)||explicit<0)return NaN;
    return explicit===0?Infinity:explicit;
  }
  return el('polyolProfile')?.checked?15:(budgetProfiles[el('budget').value]||{max_conformers:10}).max_conformers;
}
function updateSolvationRisk(){
  var selected=selectedVariants(),descriptors=selected.length?selected.map(function(v){
    return (v.hbond_donors!==undefined||v.rotatable_bonds!==undefined)?v:state.structureDescriptors;
  }).filter(Boolean):(state.structureDescriptors?[state.structureDescriptors]:[]);
  // The generated project switches to the custom budget when either value is overridden.
  var flexibleProfile=['flexible','very_flexible'].includes(el('budget').value)&&
    !el('cap').value.trim()&&!el('gfn2_win').value.trim();
  var riskDescriptor=descriptors.find(function(d){
    return Number(d.hbond_donors)>=2&&(flexibleProfile||Number(d.rotatable_bonds)>0);
  });
  var solvent=el('solvent').value,cap=currentConformerCeiling(),gas=el('opt_solvation').value==='none';
  var atRisk=Boolean(riskDescriptor)&&polarHbondSolvents.has(solvent)&&(gas||(cap>0&&cap<25&&!el('polyolProfile')?.checked));
  el('solvationRisk').hidden=!atRisk;
  if(atRisk){
    var capLabel=cap===Infinity?'不限':Number.isNaN(cap)?'无效':cap;
    el('solvationRiskText').textContent='N/O 供体 '+riskDescriptor.hbond_donors+' · 可旋转键 '+riskDescriptor.rotatable_bonds+
      (flexibleProfile?' · 柔性档位':'')+'；'+solvent+' 为极性溶剂，当前优化溶剂 '+el('opt_solvation').value.toUpperCase()+
      '，构象上限 '+capLabel+'。可用 ORCA CPCM 和分层选帧覆盖不同氢键拓扑。';
  }
  return atRisk;
}
function applySolvationRecommendation(){
  el('polyolProfile').checked=true;
  el('opt_engine').value='orca_b97_3c';el('opt_solvation').value='cpcm';
  if(!el('cap').value||el('cap').value==='0'){el('budget').value='flexible';el('cap').value='15';onBudgetChange();}
  el('conformer_weight').value='free_energy';
  if(el('task_preset').value!=='conformers_only'){
    el('task_preset').value='custom';el('conformer_weight').value='free_energy';
    applyTaskPreset(taskPresets.standard_nmr);
    updateTaskControls();
  }
  updateSolvationRisk();updatePrepareSummary();showToast('已启用 CPCM 和多氢键分层选帧。请核对构象上限及 NMR 方法。','success');
}
function updateOptimizationFeedback(){
  var polyol=el('polyolProfile')?.checked;
  var invalid=!polyol && taskChoices().nmr_methods.length>0 && (el('opt_engine').value!=='orca_b97_3c'||el('opt_solvation').value!=='none');
  var field=el('opt_solvation');field.setAttribute('aria-invalid',invalid?'true':'false');
  field.disabled=Boolean(polyol);el('opt_engine').disabled=Boolean(polyol);
  showInline('optFeedback',polyol?'多氢键方案采用 B97-3c / CPCM，标定属于外推。':invalid?'核磁标定需气相 B97-3c 优化。':'屏蔽使用实际溶剂 CPCM。',invalid?'error':'');
  return !invalid;
}
function experimentPayload(chosen){
  if(state.importing||state.readingCsv||state.pendingCandidates.size)throw new Error('正在读取数据，请稍候');
  var mode=el('assignmentMode').value;
  var empty={experiment_rows:[],assignment_rows:[]};
  if(mode==='structure')return empty;
  // Validate imported bindings even when switching to independent peaks.
  var text=el('nmr').value.trim(), source=state.experimentRows;
  var newSource=Boolean(text&&!source)||(source&&source!==state.gridSource);
  var typed=(mode==='assigned'||state.observations.length||!source)?assignedPayload(chosen):empty;
  if(mode==='unassigned'){
    if(text&&!source)return empty; // buildPrepareBody parses the draft before submission.
    var reuseGrid=typed.experiment_rows.length&&!newSource;
    var peaks=reuseGrid?typed.experiment_rows:source||[];
    return {experiment_rows:peaks,assignment_rows:[]};
  }
  if((!typed.experiment_rows.length||newSource)&&(source||text)){
    throw new Error('请先回填归属表，或选择独立峰表模式提交解析结果。');
  }
  return typed;
}
function experimentPreview(chosen){
  try{return experimentPayload(chosen)}
  catch(error){return {error:error.message,experiment_rows:[],assignment_rows:[]}}
}
function updatePrepareSummary(){
  renderPbsPlan();
  el('targetSummary').textContent=el('mode').value==='prepare'?
    '目录操作将按旧版 PBS 设置建项，不提交作业。':targetHints[el('studioTarget').value];
  var chosen=selectedVariants(),data=experimentPreview(chosen),rows=data.experiment_rows;
  var busy=state.preparing||Boolean(data.error);
  el('prepareBtn').disabled=el('exportZipBtn').disabled=busy;
  el('downloadExperiment').disabled=busy||!rows.length;
  el('downloadAssignments').disabled=busy||!chosen.length||!data.assignment_rows.length;
  var structureOnly=el('assignmentMode').value==='structure';
  showInline('assignmentStatus',data.error?data.error+'。请修正归属，或明确选择仅结构。':
    structureOnly?'仅导出结构，本次不包含实验数据。':'',data.error?'error':'');
  el('originalBundle').hidden=!state.originalBundle||Boolean(state.importing);
  renderMethodsPlan(data);
  var summary=['候选：'+(chosen.length?chosen.map(function(v){var d=(v.hbond_donors!==undefined||v.rotatable_bonds!==undefined)?v:(state.structureDescriptors||{});return v.id+'（HBD '+(d.hbond_donors||0)+' / 可旋转键 '+(d.rotatable_bonds||0)+'）'}).join('；'):'未选择'),
    '溶剂：'+el('solvent').value+' · 几何优化溶剂：'+el('opt_solvation').value.toUpperCase()+' · 引擎：'+el('opt_engine').value,
    '构象档位：'+el('budget').value+' · 构象上限：'+(el('cap').value||'按档位默认')+' · 采样：'+el('sampling_engine').value,
    '核磁峰表：'+rows.length+' 行 · 模式：'+el('mode').value];
  if(el('calibration')&&el('calibrationHint')){
    var sol=el('solvent').value;
    summary.push('ORCA 7 · STX150 / STS C');
    var proxy=({{v5solvents}})[sol];
    el('calibrationHint').textContent='CPCM '+sol+' · STS C '+proxy+' · DP4+ STX150 氯仿误差模型。跨溶剂项仅作探索。';


  }
  el('prepareSummary').querySelector('p').textContent=summary.join('\n');
  var validOptimization=updateOptimizationFeedback(),atRisk=updateSolvationRisk();
  var polyol=el('polyolProfile')?.checked, cap=currentConformerCeiling();
  if(el('polyolOptions'))el('polyolOptions').hidden=!polyol;
  var slots=el('hbondSlots'),spCutoff=el('hbondSpWindow');
  var invalidPolyol=polyol&&(cap===Infinity||(slots?.value!==undefined&&slots.value!==''&&
    (!/^[0-9]+$/.test(slots.value)||Number(slots.value)>=cap))||(spCutoff?.value!==undefined&&spCutoff.value!==''&&
    (!Number.isFinite(Number(spCutoff.value))||Number(spCutoff.value)<=0)));
  var invalidCap=Number.isNaN(cap)||invalidPolyol;
  var stale=chosen.some(function(v){return !v.is_custom||v.is_reference})&&structure()!==state.structure;
  var status=el('prepareStatus'),estimate=el('prepareEstimate');
  var badges=state.preparing?['正在建项','']:!chosen.length?['待选择候选','']:
    stale?['需重新枚举','warn']:data.error?['需核对实验数据','warn']:!validOptimization||invalidCap?['需修正设置','warn']:
    atRisk?['有构象风险','warn']:['可执行预检','low'];
  status.textContent=badges[0];status.className='badge'+(badges[1]?' '+badges[1]:'');
  estimate.textContent=!chosen.length||invalidCap?'—':cap===Infinity?chosen.length+' × 不限':
    chosen.length+' × '+cap+' = 最多 '+(chosen.length*cap).toLocaleString('zh-CN')+' 个构象';
  updateStudioProgress(data);
}
function updateStudioProgress(data){
  var structural=Boolean(state.inspected&&state.inspected===structure()),hasCandidates=selectedVariants().length>0;
  var hasNmr=!data.error&&(el('assignmentMode').value==='structure'||!el('nmr').value.trim()||data.experiment_rows.length>0);
  var current=!structural?1:!hasCandidates?2:!hasNmr?3:4;
  document.querySelectorAll('#studioProgress li').forEach(function(item){var step=Number(item.dataset.step);
    item.classList.toggle('done',step<current);if(step===current)item.setAttribute('aria-current','step');else item.removeAttribute('aria-current');});
}
function fillExample(){
  document.getElementById('smiles').value='C[C@H](O)[C@H](O)[C@H](O)CC';
  inspect();
}
function fillNmrExample(){
  el('demoPeaks').hidden=!el('demoPeaks').hidden;
}
function loadMolFile(el){
  var f=el.files&&el.files[0];if(!f)return;
  readCandidates(async current=>{
    var text=await f.text();
    if(current()){document.getElementById('smiles').value=text;await inspect()}
  });
}
function syncCenterCards(){
  var grouped={};
  state.linkedGroups.forEach(function(g){g.forEach(function(idx){grouped[idx]=true})});
  document.querySelectorAll('#centers .card').forEach(function(div){
    var idx=parseInt(div.dataset.idx,10);
    var inGrp=Boolean(grouped[idx]);
    if(inGrp){state.picked=state.picked.filter(function(x){return x!==idx})}
    var on=state.picked.indexOf(idx)>=0;
    div.className='card'+((on||inGrp)?' on':'');
    var cb=div.querySelector('input[type="checkbox"]');
    if(cb){cb.checked=on;cb.disabled=inGrp;}
  });
}
function renderLinkedGroups(){
  var box=document.getElementById('linkedList');box.innerHTML='';
  if(!state.linkedGroups.length){box.innerHTML='<span class="hint">（暂无联动组）</span>';return}
  state.linkedGroups.forEach(function(grp,i){
    var span=document.createElement('span');span.className='chip';
    span.innerHTML='联动组 ['+grp.join(',')+'] <button type="button" title="移除">×</button>';
    span.querySelector('button').onclick=function(){
      state.linkedGroups.splice(i,1);renderLinkedGroups();syncCenterCards();
    };
    box.appendChild(span);
  });
  syncCenterCards();
}
function addGroupIndices(nums){
  var known={};state.centers.forEach(function(c){known[c.index]=true});
  var clean=[];nums.forEach(function(n){if(!isNaN(n)&&known[n]&&clean.indexOf(n)<0)clean.push(n)});
  if(clean.length<2){showToast('联动组至少需要 2 个有效手性中心编号');return}
  var used={};state.linkedGroups.forEach(function(g){g.forEach(function(x){used[x]=true})});
  for(var i=0;i<clean.length;i++){
    if(used[clean[i]]){showToast('原子 '+clean[i]+' 已在现有联动组中');return}
  }
  state.linkedGroups.push(clean);
  renderLinkedGroups();
}
function addBridgeheadGroup(){
  if(!state.centers.length){showToast('请先渲染并识别结构');return}
  var bh=state.centers.filter(function(c){return c.is_bridgehead}).map(function(c){return c.index});
  if(bh.length<2){showToast('当前分子不足 2 个桥头手性中心，可使用右侧自定义联动组');return}
  addGroupIndices(bh);
}
function addCustomGroup(){
  var raw=document.getElementById('groupInput').value.trim();
  if(!raw){showToast('请输入原子编号，如 7,8,9,13');return}
  var nums=raw.replace(/，/g,',').split(',').map(function(s){return parseInt(s.trim(),10)});
  addGroupIndices(nums);
  document.getElementById('groupInput').value='';
}
function renderDoubleBonds(bonds){
  var box=el('doubleBonds');box.innerHTML='';
  var eligible=(bonds||[]).filter(function(bond){return bond.is_stereogenic});
  if(!eligible.length){box.innerHTML='<span class="hint">当前结构无可翻转双键</span>';return}
  eligible.forEach(function(bond){
    var label=document.createElement('label');label.className='card chk';
    var cb=document.createElement('input');cb.type='checkbox';
    cb.checked=state.pickedBonds.some(function(pair){return pair.join(',')===bond.atoms.join(',')});
    label.classList.toggle('on',cb.checked);
    cb.onchange=function(){
      if(cb.checked)state.pickedBonds.push(bond.atoms);
      else state.pickedBonds=state.pickedBonds.filter(function(pair){return pair.join(',')!==bond.atoms.join(',')});
      label.classList.toggle('on',cb.checked);
    };
    var stereo=bond.stereo==='unassigned'?'未指定':bond.stereo;
    label.append(cb,' '+bond.atoms.join('–')+' · '+stereo+(bond.ring_size?' · '+bond.ring_size+' 元环':''));
    box.appendChild(label);
  });
}
function renderChTable(box,list,full){
  var rows=(list||[]).filter(function(item){return full||(item.hs&&item.hs.length)});
  if(!rows.length){box.style.display='none';box.innerHTML='';return}
  var hasMerged=false;
  var tags=rows.map(function(item){
    if(item.merged)hasMerged=true;
    var hText=full?(item.hs.map(function(h){return 'H'+h}).join(', ')||'–')
      :(item.merged?('H'+item.rep_h+'*'):item.display_h);
    var cls='ch-tag'+(item.is_chiral?' chiral':'');
    return '<span class="'+cls+'"><b>'+item.symbol+item.orig+'</b>('+item.kind+'): '+hText+'</span>';
  }).join('');
  var foot=full?'':hasMerged?'<div class="hint" style="margin-top:6px">* 甲基 3H 等价兼并，仅列 1 个代表氢标号；亚甲基均列双氢；蓝色框为手性中心</div>'
    :'<div class="hint" style="margin-top:6px">亚甲基均列双氢标号，与导出 PDB 顺序严格 1-based 一致</div>';
  box.innerHTML='<div class="ch-box-title">C ↔ H 原子标号对照（与导出 PDB 一致）</div><div class="ch-grid">'+tags+'</div>'+foot;
  box.style.display='block';
}
function makeNode(tag,text){
  var node=document.createElement(tag);if(text!==undefined)node.textContent=text;return node;
}
function renderChemicalAdvice(){
  var d=state.structureDescriptors, box=el('chemicalAdvice');
  el('adviceActions').hidden=!d;box.replaceChildren();
  if(!d){box.textContent='请先渲染主结构。';return}
  var solvent=el('solvent').value,strong=d.heavy_atoms_hala.some(function(a){return a.strong});
  var advice=structureAdvice(d,selectedVariants().length,solvent);
  el('adviceCpcm').hidden=!advice.polyol||el('polyolProfile').checked;
  el('adviceTask').textContent=advice.button;
  var lead=makeNode('div',advice.task+(advice.polyol?' 检测到多氢键柔性体系，建议启用 '+solvent+' CPCM + 多氢键分层选帧。':''));
  lead.className='pill-lead'+(advice.polyol?' warn':'');
  box.append(lead);
  var grid=makeNode('div');grid.className='pill-grid';
  function card(status,title,text){
    var item=makeNode('div');item.className='pill-card';
    var head=makeNode('div');head.className='pill-card-head';
    var strongEl=makeNode('strong',title);
    var tag=makeNode('span',status==='stop'?'需复核':status==='warn'?'注意':'常规');
    tag.className='badge '+status;head.append(strongEl,tag);
    var body=makeNode('div',text);item.append(head,body);grid.append(item);
  }
  card(advice.polyol?'warn':'low','N/O 供体',d.hbond_donors+' 个'+(advice.polyol?'（建议 CPCM）':''));
  card(d.has_macrocycle?'warn':'low','刚柔性 · 构象档位',d.rotatable_bonds+' 可旋转键 · '+d.ring_count+' 环(最大'+d.max_ring_size+'元)'+
    (d.has_bridgehead?' · 桥头':'')+(d.has_spiro?' · 螺环':'')+(d.has_macrocycle?' · 大环':'')+' · 推荐 '+d.recommended_budget);
  card(strong?'stop':d.heavy_atoms_hala.length?'warn':'low','HALA / 杂原子',d.heavy_atoms_hala.map(function(a){
    return a.element+a.atom+(a.strong?'(强HALA)':'');}).join('、')||'未见 Br/I/Cl/S/P/Si');
  card(d.exchangeable_hs.length?'warn':'low','可交换质子',d.exchangeable_hs.map(function(a){return a.kind+' H'+a.atom+'(C/杂'+a.parent+')';}).join('、')||'无 OH/NH/SH');
  card(d.ch2_sites.length?'warn':'low','CH₂ 位点（'+d.ch2_sites.length+'）',d.ch2_sites.map(function(s){
    return 'C'+s.carbon+'('+s.hs.join(';')+')'+(s.diastereotopic?'*':'');}).join('、')||'无 CH₂');
  if(d.stereocheck_domain){
    card(d.stereocheck_domain.in_domain?'low':'warn','StereoCheck 适用域',
      d.stereocheck_domain.label+' · '+d.stereocheck_domain.reason);
  }
  box.append(grid);
}
function structureAdvice(d,candidateCount,solvent){
  var polyol=d.hbond_donors>=2&&(d.rotatable_bonds>0||d.has_macrocycle||polarHbondSolvents.has(solvent));
  return {polyol:polyol,preset:'standard_nmr',button:'采用双档核磁方案',
    task:candidateCount>1?'双档分别比较 DP4+ 和 STS C。':'单候选仅评估绝对误差。'};




}
function applyTaskAdvice(preset){
  var d=state.structureDescriptors;
  if(!d)return;
  var advice=structureAdvice(d,selectedVariants().length,el('solvent').value);
  var chosen=preset||advice.preset;
  el('task_preset').value=chosen;
  applyTaskPreset(taskPresets[chosen]);
  updateTaskControls();
  showToast('已应用推荐任务，可在第 4 步核对。','success');
}
function applyBudgetAdvice(){
  if(!state.structureDescriptors)return;
  el('budget').value=state.structureDescriptors.recommended_budget;
  el('cap').value='';el('gfn2_win').value='';onBudgetChange();
}
{{assignments.js}}
function applyInspection(input,d,sameStructure){
  state.structure=structure();state.centers=d.centers;
  state.structureDescriptors=d;
  if(!sameStructure){state.picked=[];state.linkedGroups=[];state.pickedBonds=[];}
  if(state.inspected!==input&&d.formal_charge!==undefined)el('charge').value=d.formal_charge;
  state.inspected=input;
  if(state.assignmentInput!==input)setupAssignments(d);
  document.getElementById('svgbox').innerHTML=d.svg;
  renderChTable(el('chbox'),d.ch_table);
  renderDoubleBonds(d.double_bonds);
  document.getElementById('info').className='hint';
  document.getElementById('info').innerText=d.formula+' · 重原子 '+d.heavy_atoms+'（总原子 '+d.atoms+'）· 手性中心 '+d.centers.length;
  var box=document.getElementById('centers');box.innerHTML='';
  d.centers.forEach(function(c){
    var div=document.createElement('div');div.className='card';div.dataset.idx=c.index;
    var ringTag=c.is_bridgehead?'<span class="badge warn">桥头</span>':'<span class="badge">'+(c.in_ring?'环内':'链上')+'</span>';
    div.innerHTML='<div class="card-head"><b>原子 '+c.index+' · '+c.cip+'</b>'+ringTag+'</div>'+
      '<div class="card-meta">环内：'+(c.in_ring?'是':'否')+' ｜ 桥头：'+(c.is_bridgehead?'是':'否')+'</div>'+
      '<label class="chk"><input type="checkbox"> 勾选为存疑中心</label>';
    div.querySelector('input').addEventListener('change',function(e){
      if(e.target.checked){if(state.picked.indexOf(c.index)<0)state.picked.push(c.index)}
      else{state.picked=state.picked.filter(function(x){return x!==c.index})}
      div.className='card'+(e.target.checked?' on':'');
    });
    box.appendChild(div);
  });
  renderLinkedGroups();updatePrepareSummary();
}
function inspect(){
  return readCandidates(inspectStructure);
}
function inspectStructure(){
  var input=structure();
  var request=++state.inspectRequest;
  var sameStructure=(input===state.structure);
  if(!sameStructure){
    state.structure=input;state.structureVersion++;state.enumVariants=[];state.inspected='';
    state.structureDescriptors=null;setupAssignments(null);
    state.customVariants=state.customVariants.filter(function(v){return !v.is_reference});
    state.centers=[];state.picked=[];state.linkedGroups=[];state.pickedBonds=[];
    renderVariants();renderLinkedGroups();renderDoubleBonds([]);
  }
  var version=state.structureVersion;
  var showH=document.getElementById('showh').checked;
  var showCH=document.getElementById('showch').checked;
  return post('/api/inspect',{structure:input,show_h_numbers:showH,show_ch_notes:showCH}).then(function(d){
    if(request!==state.inspectRequest||version!==state.structureVersion||input!==structure())return;
    if(d.ok===false){showToast(friendlyError(d.error));showInline('info',friendlyError(d.error),'error');return}
    applyInspection(input,d,sameStructure);
  }).catch(function(error){
    if(request===state.inspectRequest&&version===state.structureVersion&&input===structure()){
      el('info').textContent='结构检查失败：'+error.message;showToast(friendlyError(error.message),'error')
    }
  });
}
function pickNonBridgehead(){
  if(!state.centers.length){showToast('请先渲染并识别结构');return}
  var grouped={};state.linkedGroups.forEach(function(g){g.forEach(function(idx){grouped[idx]=true})});
  state.picked=state.centers.filter(function(c){return !c.is_bridgehead&&!grouped[c.index]}).map(function(c){return c.index});
  syncCenterCards();
}
function updateMixedTopology(){
  var selected=selectedVariants();
  var main=selected.filter(function(v){return !v.is_custom||v.is_reference});
  el('mixedTopology').hidden=!main.length||!selected.some(function(v){
    return v.is_custom&&(v.formula!==main[0].formula||v.topology_smiles!==main[0].topology_smiles);
  });
}
function renderVariants(){
  syncAlignmentPicker();
  var box=document.getElementById('variants');box.innerHTML='';
  allVariants().forEach(function(v){
    if(v.selected===undefined)v.selected=!v.duplicate_of;
    var div=document.createElement('div');div.className='card'+(v.selected?' on':'');
    var badge=v.is_custom
      ?'<span class="badge custom">'+(v.is_reference?'主结构原样':'手工/区域异构体')+'</span>'
      :'<span class="badge'+(v.relative_kcal<0.05?' low':'')+'">'+(v.forcefield==='UFF'?'UFF':'MMFF94s')+' 粗张力差 '+v.relative_kcal.toFixed(2)+' kcal/mol</span>';
    var sub=v.is_custom
      ?('<div class="card-meta">'+(v.formula||'')+' · '+v.source_kind+' · '+v.label+'</div>')
      :(v.duplicate_of?'<div class="card-meta"><span class="badge warn">与 '+v.duplicate_of+' 重复，默认未选</span></div>':'');
    var extra=v.is_custom?' <button class="ghost" type="button" style="padding:2px 8px;font-size:11px;margin-left:auto">移除</button>':'';
    div.innerHTML='<div class="thumb">'+v.svg+'</div>'+
      '<div class="card-head"><b>'+v.id+' · '+v.label+'</b>'+badge+'</div>'+sub+
      '<div class="card-head" style="margin-bottom:0"><label class="chk"><input type="checkbox"'+(v.selected?' checked':'')+'> 纳入计算候选</label>'+extra+'</div>';
    div.querySelector('input').addEventListener('change',function(e){
      v.selected=e.target.checked;div.className='card'+(v.selected?' on':'');
      updateMixedTopology();
      updateTaskControls();updatePrepareSummary();
    });
    if(v.is_custom){
      div.querySelector('button').onclick=function(){
        state.customVariants=state.customVariants.filter(function(item){return item!==v});
        renderVariants();
      };
      var details=document.createElement('details');details.className='candidate-numbering';
      details.innerHTML='<summary>查看原子编号与 C↔H 对照</summary><div class="svg-panel">'+v.numbered_svg+
        '</div><div class="ch-box"></div>';
      renderChTable(details.querySelector('.ch-box'),v.ch_table,true);
      div.appendChild(details);
    }
    box.appendChild(div);
  });
  updateMixedTopology();
  updateTaskControls();updatePrepareSummary();
}
function enumerate(){
  return readCandidates(enumerateCandidates);
}
function enumerateCandidates(){
  if(!state.picked.length&&!state.linkedGroups.length&&!state.pickedBonds.length){
    showToast('请勾选存疑手性中心或 E/Z 双键，或添加联动翻转组');return
  }
  var version=state.structureVersion;
  if(structure()!==state.structure){showToast('请先检查新结构');return}
  var request=++state.enumRequest;
  return post('/api/enumerate',{structure:state.structure,centers:state.picked,linked_groups:state.linkedGroups,
    double_bonds:state.pickedBonds}).then(function(d){
    if(request!==state.enumRequest||version!==state.structureVersion||structure()!==state.structure)return;
    if(d.ok===false){showToast(friendlyError(d.error));return}
    state.enumVariants=d.variants.map(function(v){v.selected=!v.duplicate_of;return v});
    renderVariants();
    var strained=(d.filtered_strained&&d.filtered_strained.length)?('；已过滤 '+d.filtered_strained.length+' 个高张力/不可能构型'):'';
    document.getElementById('enuminfo').innerText='生成 '+d.variants.length+' 个合理非对映异构体'+strained;
  }).catch(function(error){
    if(request===state.enumRequest&&version===state.structureVersion&&structure()===state.structure)
      el('enuminfo').textContent='候选生成失败：'+error.message;
  });
}
function addReferenceCandidate(){
  return readCandidates(readReferenceCandidate);
}
async function readReferenceCandidate(current){
  var source=structure(),version=state.structureVersion;
  if(!source||source!==state.inspected){showToast('请先渲染当前主结构');return}
  if(state.customVariants.some(function(v){return v.is_reference}))return;
  try{
    var id='reference',n=1;while(allVariants().some(function(v){return candidateId(v).toLowerCase()===id}))id='reference_'+(++n);
    var result=await post('/api/custom-candidate',{name:id,structure:source});
    if(result.ok===false)throw new Error(result.error);
    if(source!==structure()||version!==state.structureVersion||state.customVariants.some(function(v){return v.is_reference}))return;
    result.variant.is_reference=true;state.customVariants.unshift(result.variant);renderVariants();
  }catch(error){
    if(current()&&source===structure()&&version===state.structureVersion)showToast(friendlyError(error.message),'error')
  }
}
// A full ZIP replacement starts a new set. Old reads cannot append candidates
// to that set, clear its fields, or re-enable export during another upload.
async function readCandidates(read){
  var pending=state.pendingCandidates, key={};
  pending.add(key);updatePrepareSummary();
  var current=()=>state.pendingCandidates===pending;
  try{await read(current)}
  catch(error){if(current())showToast(friendlyError(error.message),'error')}
  finally{pending.delete(key);if(current())updatePrepareSummary()}
}
function addCustomCandidate(){
  var name=document.getElementById('customName').value.trim()||('custom_'+(state.customVariants.length+1));
  var text=document.getElementById('customStruct').value;
  if(!text.trim()){showToast('请填写自定义结构的 SMILES 或 PDB/MOL 文本');return}
  readCandidates(async current=>{
    var d=await post('/api/custom-candidate',{name:name,structure:text});
    if(!current())return;
    if(d.ok===false){showToast(friendlyError(d.error));return}
    state.customVariants.push(d.variant);
    renderVariants();
    document.getElementById('customName').value='';
    document.getElementById('customStruct').value='';
  });
}
function uploadCustomFiles(el){
  var files=Array.prototype.slice.call(el.files||[]);
  if(!files.length)return;
  el.value='';
  readCandidates(async current=>{
    var batch=[];
    for(var file of files){
      var stem=file.name.replace(/\.[^.]+$/,''), text=await file.text();
      if(!current())return;
      var d=await post('/api/custom-candidate',{name:stem,structure:text});
      if(!current())return;
      if(d.ok===false)throw new Error(file.name+'：'+d.error);
      batch.push(d.variant);
    }
    state.customVariants.push(...batch);renderVariants();
  });
}
function toggleAllVariants(flag){
  allVariants().forEach(function(v){v.selected=flag});
  renderVariants();
}
function parseCsvRows(text){
  var matrix=[],row=[],cell='',quoted=false;
  for(var i=0;i<text.length;i++){
    var ch=text[i];
    if(ch==='"'&&quoted&&text[i+1]==='"'){cell+='"';i++;continue}
    if(ch==='"'){quoted=!quoted;continue}
    if(ch===','&&!quoted){row.push(cell);cell='';continue}
    if((ch==='\n'||ch==='\r')&&!quoted){row.push(cell);matrix.push(row);row=[];cell='';if(ch==='\r'&&text[i+1]==='\n')i++;continue}
    cell+=ch;
  }
  if(cell.length||row.length){row.push(cell);matrix.push(row)}
  matrix=matrix.filter(function(line){return line.some(function(value){return value.trim()})});
  if(!matrix.length)throw new Error('CSV 文件为空');
  var headers=matrix[0].map(function(value){var header=value.trim().toLowerCase();return header.charCodeAt(0)===65279?header.slice(1):header});
  var signalCol=headers.indexOf('signal'),nucleusCol=headers.indexOf('nucleus'),ppmCol=headers.indexOf('ppm'),jCol=headers.indexOf('j_hz');
  if(signalCol<0||nucleusCol<0||ppmCol<0)throw new Error('CSV 必须包含 signal、nucleus、ppm 三列');
  var seen=new Set(),rows=[];
  matrix.slice(1).forEach(function(line,index){
    var signal=(line[signalCol]||'').trim(),nucleus=(line[nucleusCol]||'').trim().toUpperCase(),raw=(line[ppmCol]||'').trim();
    var jRaw=jCol>=0?(line[jCol]||'').trim():'';
    var ppm=Number(raw),key=signal;
    if(!signal||['C','H'].indexOf(nucleus)<0||!raw||!Number.isFinite(ppm))throw new Error('第 '+(index+2)+' 行需要有效信号名、C/H 核种和有限 ppm 数值');
    if(jRaw){var jErr=nucleus!=='H'?'仅 ¹H 信号支持填写 j_hz':jSanityWarning(jRaw);if(jErr)throw new Error('第 '+(index+2)+' 行 J 无效：'+jErr);}
    if(seen.has(key))throw new Error('信号编号重复：'+signal+' ('+nucleus+')');seen.add(key);
    var rec={signal:signal,nucleus:nucleus,ppm:raw};if(jRaw)rec.j_hz=jRaw.split(/\s+/).join(' ');
    rows.push(rec);
  });
  if(!rows.length)throw new Error('CSV 中没有峰表数据行');return rows;
}
function renderCsvPreview(rows){
  var box=el('csvPreview');box.textContent='';if(!rows||!rows.length)return;
  var table=document.createElement('table'),thead=document.createElement('thead'),head=document.createElement('tr');
  var hasJ=rows.some(function(item){return item.j_hz});
  (hasJ?['信号名/归属号','核种','ppm','J (Hz)']:['信号名/归属号','核种','ppm']).forEach(function(label){var th=document.createElement('th');th.textContent=label;head.appendChild(th)});
  thead.appendChild(head);table.appendChild(thead);var body=document.createElement('tbody');
  rows.slice(0,250).forEach(function(item){var tr=document.createElement('tr');
    var values=[item.signal,item.nucleus,item.ppm_text??item.ppm];
    if(hasJ)values.push(item.j_hz||'');
    tr.setAttribute('data-no-i18n','1');
    values.forEach(function(value){var td=document.createElement('td');td.textContent=value;tr.appendChild(td)});
    body.appendChild(tr);
  });
  table.appendChild(body);box.appendChild(table);
  if(rows.length>250){var note=document.createElement('p');note.className='hint';note.textContent='预览前 250 行；提交仍包含 '+rows.length+' 行。';box.appendChild(note)}
}
async function loadNmrCsv(input){
  var file=input.files&&input.files[0];if(!file)return;
  var request=++state.sourceVersion;
  state.readingCsv=true;updatePrepareSummary();
  try{
    var rows=parseCsvRows(await file.text());
    if(request!==state.sourceVersion)return;
    state.csvRows=rows;state.experimentRows=rows;el('nmr').value='';
    renderCsvPreview(rows);showInline('csvFeedback','校验通过：'+rows.length+' 条峰表记录。','success');
    el('nmrSummary').textContent='CSV 峰表 '+rows.filter(function(row){return row.nucleus==='C'}).length+' 个 ¹³C · '+rows.filter(function(row){return row.nucleus==='H'}).length+' 个 ¹H';
    el('nmrout').textContent=experimentCsv(rows);
    showToast('CSV 峰表已载入并通过结构校验。','success');
  }catch(error){
    if(request===state.sourceVersion){showInline('csvFeedback',error.message,'error');showToast(error.message,'error')}
  }finally{
    if(request===state.sourceVersion){input.value='';state.readingCsv=false;updatePrepareSummary()}
  }
}
async function readNmr(text){
  var request=++state.sourceVersion;state.readingCsv=false;
  const version=state.draftVersion;
  var out=el('nmrout');
  try{
    var d=await post('/api/parse-nmr',{text:text});
    if(request!==state.sourceVersion||version!==state.draftVersion)return null;
    if(d.ok===false)throw new Error(d.error);
    var warnings=d.warnings||[];
    var heading=warnings.length?'解析提示\n'+warnings.join('\n')+'\n\n':'';
    out.classList.toggle('attention',warnings.length>0);
    el('nmrSummary').textContent='¹³C '+d.carbons+' 条 · ¹H '+d.protons+' 条'+(warnings.length?' · '+warnings.length+' 条提示':'');
    out.textContent=heading+'13C '+d.carbons+' 条 · 1H '+d.protons+' 条\n\n'+d.csv;
    state.experimentRows=d.rows;state.csvRows=null;renderCsvPreview([]);showInline('csvFeedback','文本峰表解析通过。','success');
    updatePrepareSummary();return d.rows;
  }catch(error){
    if(request!==state.sourceVersion||version!==state.draftVersion)return null;
    out.classList.add('attention');state.experimentRows=null;
    el('nmrSummary').textContent='解析失败：'+error.message;
    out.textContent='解析失败，请修正核磁文本\n'+error.message;
    showInline('csvFeedback',friendlyError(error.message),'error');updatePrepareSummary();throw error;
  }
}
function parseNmr(){
  return readCandidates(parseDraftNmr);
}
async function parseDraftNmr(){
  try{await readNmr(el('nmr').value)}
  catch(error){showToast(friendlyError(error.message),'error')}
}
{{model-options.js}}
function downloadTextFile(filename,text){
  downloadBlob(filename,new Blob([text],{type:'text/csv;charset=utf-8'}));
}
function downloadBlob(filename,blob){
  var link=document.createElement('a');
  link.href=URL.createObjectURL(blob);link.download=filename;link.click();
  setTimeout(function(){URL.revokeObjectURL(link.href)},1000);
}
function csvEscape(v){
  var s=String(v==null?'':v);
  return /[",\r\n]/.test(s)?'"'+s.replace(/"/g,'""')+'"':s;
}
function experimentCsv(rows){
  var hasJ=rows.some(function(r){return r.j_hz});
  var lines=[hasJ?'signal,nucleus,ppm,j_hz':'signal,nucleus,ppm'].concat(rows.map(function(r){
    var cells=[r.signal,r.nucleus,r.ppm_text??r.ppm];
    if(hasJ)cells.push(r.j_hz||'');
    return cells.map(csvEscape).join(',');
  }));
  return lines.join('\n')+'\n';
}
function downloadCurrentCsv(kind){
  try{
    var chosen=selectedVariants(), payload=experimentPayload(chosen);
    if(kind==='assignments'){
      if(!chosen.length)throw new Error('请先枚举或至少选中一个候选后再导出 assignments.csv');
      if(!payload.assignment_rows.length)throw new Error('请先在可视化填表中至少填写一条实测 δ');
      var head='candidate,signal,atoms,hybridization,carbon_type,heavy_atom,ch2_lock';
      var lines=[head].concat(payload.assignment_rows.map(function(r){
        return [r.candidate,r.signal,r.atoms,r.hybridization,r.carbon_type,r.heavy_atom,r.ch2_lock?'true':''].map(csvEscape).join(',');
      }));
      downloadTextFile('assignments.csv',lines.join('\n')+'\n');
      showToast('已导出 assignments.csv（'+payload.assignment_rows.length+' 行）。','success');
    }else{
      var rows=payload.experiment_rows;
      if(!rows.length)throw new Error('当前没有可导出的实验峰表记录');
      downloadTextFile('experiment.csv',experimentCsv(rows));
      showToast('已导出 experiment.csv（'+rows.length+' 条）。','success');
    }
  }catch(error){showToast(error.message,'error')}
}
{{model-payload.js}}
{{portable.js}}
{{report-preview.js}}
['input','change'].forEach(function(eventName){document.querySelectorAll('#pane1 input,#pane1 select,#pane1 textarea').forEach(function(field){
  field.addEventListener(eventName,function(){
    if(field.id==='nmr'&&eventName==='input'){
      state.sourceVersion++;state.readingCsv=false;
      // A draft temporarily hides the last accepted CSV. Clearing it restores that source.
      state.experimentRows=field.value.trim()?null:state.csvRows;
      renderCsvPreview(state.experimentRows||[]);showInline('csvFeedback','');
    }
    updatePrepareSummary();
  });
})});
el('smiles').addEventListener('input',function(){renderAlignment();updatePrepareSummary()});
applyTaskPreset(taskPresets.custom);
updateTaskControls();updatePrepareSummary();
{{locale.js}}
{{settings.js}}
