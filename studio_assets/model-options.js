function setPortableAnalysis(restored,omitted){
  state.restoredAnalysis=restored;
  state.omittedAnalysis=omitted;
  var entries=Object.entries(restored);
  el('restoredAnalysis').textContent=entries.map(([k,v])=>k+' = '+v).join(' · ');
  el('analysisNotice').hidden=!entries.length;
  el('omittedAnalysis').textContent=omitted.join(', ');
  el('analysisWarning').hidden=!omitted.length;
}
function resetPortableAnalysis(keys=Object.keys(state.restoredAnalysis)){
  if(!keys.length)return;
  var remaining={...state.restoredAnalysis};
  keys.forEach(key=>delete remaining[key]);
  setPortableAnalysis(remaining,state.omittedAnalysis.concat(keys).sort());
}
function taskChoices(){
  var methods=(state.methodOrder||nmrIds).filter(function(id){return el('nmr_'+id).checked});
  var modules={base:methods.length?'nmr':'conformers',conformer_weight:el('conformer_weight').value,
    ecd_states:Number(el('ecd_states').value),ecd_solvent:el('ecd_solvent').value,ecd_methods:el('ecd_tier').value.split(',')};
  moduleIds.forEach(function(id){modules[id]=el('mod_'+id).checked});
  return {task_preset:el('task_preset').value,nmr_methods:methods,modules:modules,
          module_analysis:state.restoredAnalysis};
}
function applyTaskPreset(preset){
  resetPortableAnalysis();
  state.methodOrder=null;
  nmrIds.forEach(function(id){el('nmr_'+id).checked=preset.methods.indexOf(id)>=0});
  moduleIds.forEach(function(id){el('mod_'+id).checked=preset.modules[id]});
  el('conformer_weight').value=preset.modules.conformer_weight;
  el('ecd_tier').value=preset.modules.ecd_methods.join(',');
}
function onTaskPresetChange(){
  var name=el('task_preset').value;
  if(name!=='custom')applyTaskPreset(taskPresets[name]);
  else{resetPortableAnalysis();el('conformer_weight').value='free_energy'}
  updateTaskControls();
}
function onTaskDetailChange(id){
  var spectra=state.restoredAnalysis.spectrum_method;
  if(spectra&&spectra.split(',').some(method=>!el('nmr_'+method).checked)){
    resetPortableAnalysis(['spectrum_method']);
  }
  if(el('conformer_weight').value==='gfn2_energy'){
    applyTaskPreset(taskPresets.conformers_only);
    el('conformer_weight').value='gfn2_energy';
    el('task_preset').value='conformers_only';
  }else{


    el('task_preset').value='custom';
  }
  updateTaskControls();
}
function updateTaskControls(){
  var dp5=el('mod_dp5');
  dp5.disabled=true;
  if(dp5.disabled)dp5.checked=false;
  var config=taskChoices(), modules=config.modules;
  var fast=modules.conformer_weight==='gfn2_energy';
  var components=[fast?'GFN2 快速构象':'DFT 构象精修'];
  var extraLabels={ann_pra:'ANN-PRA',coupling:'J 耦合',ecd:'ECD '+modules.ecd_methods.join('/'),
    spectra:'模拟核磁谱图',noe:'NOE 空间距离',dp5:'DP5'};
  nmrIds.map(function(id){return 'nmr_'+id}).concat(['mod_ann_pra','mod_coupling','mod_ecd'])
    .forEach(function(id){el(id).disabled=fast});
  el('ecd_states').disabled=el('ecd_solvent').disabled=el('ecd_tier').disabled=fast||!modules.ecd;
  el('mod_spectra').disabled=modules.base!=='nmr';
  if(el('mod_spectra').disabled)el('mod_spectra').checked=false;
  [['prepareSpectraStatus','模拟核磁谱图',modules.base==='nmr'&&modules.spectra],
   ['prepareEcdStatus','TDDFT ECD',!fast&&modules.ecd]].forEach(function(item){
    var badge=el(item[0]);
    badge.textContent=item[1]+'：'+(item[2]?'已启用':'未启用');
    badge.className='badge'+(item[2]?' low':'');
  });

  if(config.nmr_methods.length)components.push('NMR '+config.nmr_methods.join('/'));
  moduleIds.forEach(function(id){if(el('mod_'+id).checked)components.push(extraLabels[id])});
  var lines=['当前将运行 '+components.join(' · ')+
    '。已完成项目可在复用的底座支持下无损追加计算。'];
  if(config.nmr_methods.length)lines.push('每档屏蔽同时用于 DP4+ 和 STS C，分别报告。');




  if(config.task_preset==='conformers_only'&&!fast)lines.push('保留 DFT 精修时，可按需单独加选 J 或 ECD。');
  var count=selectedVariants().length;
  if(count===1)lines.push('单候选不进行相对排名。');
  if(count>=6)lines.push('可先用 NMR_fast 初筛，再追加 NMR_acc。');
  updatePrepareSummary();
  el('taskHint').textContent=lines.join('\n');
}
function onBudgetChange(){
  var defaults=budgetProfiles[el('budget').value];
  var capEl=el('cap'), winEl=el('gfn2_win');
  if(defaults){
    capEl.placeholder='按档位默认 ('+defaults.max_conformers+')';
    winEl.placeholder='按档位默认 ('+defaults.gfn2_energy_window_kcal.toFixed(1)+')';
  }else{
    capEl.placeholder='请输入最大 DFT 构象数（0=不限）';
    winEl.placeholder='请输入 GFN2 窗口 (kcal/mol)';
    if(!capEl.value){capEl.focus();}
  }
  updatePrepareSummary();
}
