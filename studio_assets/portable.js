function restoreBundleLabels(){
  for(const input of [el('practiceZip'),el('importExportFile')]){
    showFileSelection(input,state.loadedBundle?.input===input?state.loadedBundle.name:'');
  }
}
// Edits include dynamically rendered candidate, assignment and atom-map rows.
// Listen in capture so a file's own change handler starts on the new revision.
function changeStudioDraft(replacement){
  state.draftVersion++;
  if(!state.importing)return;
  if(state.importing!==replacement)state.importing.value='';
  state.importing=null;
  restoreBundleLabels();
  if(!replacement)showToast('输入已变更，请核对后重新导入。','warning');
  updatePrepareSummary();
}
for(const eventName of ['input','change']){
  el('pane1').addEventListener(eventName,event=>{
    const field=event.target;
    if(field.closest('#compareBundles')||field.matches('#practiceZip,#importExportFile'))return;
    if(field.type==='file'&&(eventName!=='change'||!field.files.length))return;
    changeStudioDraft();
  },true);
}
el('pane1').addEventListener('click',event=>{
  const button=event.target.closest('button');
  if(!button||button.matches('#prepareBtn,#exportZipBtn,#originalBundle,#downloadExperiment,#downloadAssignments,#subtabGrid,#subtabImport'))return;
  if(button.matches('[data-target],#skipSetup,#clearTarget,#variants button,#linkedList button,[onclick]')&&
     !['copyClusterCommands()','fillNmrExample()'].includes(button.getAttribute('onclick')))changeStudioDraft();
},true);
const draftChangedMessage='输入已变更，请核对后重新导出或建项。';
async function prepare(){
  if(state.preparing)return;
  const version=state.draftVersion;
  let sent=false;
  var out=el('prepareout');updatePrepareSummary();
  state.preparing=true;el('prepareBtn').disabled=true;el('exportZipBtn').disabled=true;updatePrepareSummary();
  out.textContent='正在检查输入并生成项目文件…';
  try{
    var body=await buildPrepareBody(true);
    if(version!==state.draftVersion)return;
    sent=true;
    var result=await post('/api/prepare',body);
    if(result.ok===false)throw new Error(result.error);
    out.textContent='完成：'+result.directory+'\n后续命令：'+result.command+'\n\n'+(result.inputs||[]).join('\n');
    if(result.cluster_commands){
      out.textContent+='\n\n本次生成包的完整集群执行清单：\n'+result.cluster_commands;
    }
    if(version===state.draftVersion)showToast('导出 / 建项配置已完成。','success');
  }catch(error){
    out.textContent='失败：'+error.message;
    if(version===state.draftVersion)showToast(friendlyError(error.message),'error');
  }finally{
    // A directory write already sent can still have completed. Keep its receipt.
    if(version!==state.draftVersion)
      out.textContent=sent?'以下结果对应更改前的输入，请先核对原目录。\n'+out.textContent:draftChangedMessage;
    state.preparing=false;el('prepareBtn').disabled=false;el('exportZipBtn').disabled=false;updatePrepareSummary();
  }
}
async function exportPortableZip(){
  if(state.preparing)return;
  const version=state.draftVersion;
  var out=el('prepareout');updatePrepareSummary();
  state.preparing=true;el('prepareBtn').disabled=true;el('exportZipBtn').disabled=true;updatePrepareSummary();
  out.textContent='正在打包跨机便携迁移包 (.zip)…';
  try{
    var body=await buildPrepareBody(false);
    if(version!==state.draftVersion)return;
    var dirVal=el('dir').value.trim();
    if(dirVal)body.package_name=dirVal.split(/[\\/]+/).filter(Boolean).pop()||'';
    var resp=await fetch('/api/export-zip',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!resp.ok){
      var err=await resp.json().catch(function(){return {error:'打包失败'}});
      throw new Error(err.error||'打包失败');
    }
    var disp=resp.headers.get('Content-Disposition')||'', m=disp.match(/filename="([^"]+)"/);
    var fname=(m&&m[1])||'confonmr_portable.zip';
    var blob=await resp.blob();
    if(version!==state.draftVersion)return;
    downloadBlob(fname,blob);
    out.textContent='已生成跨机便携迁移包：'+fname+'\n'+targetHints[el('studioTarget').value];
    showToast('已开始下载便携迁移包 '+fname,'success');
  }catch(error){
    if(version!==state.draftVersion)return;
    out.textContent='打包失败：'+error.message;showToast(friendlyError(error.message),'error');
  }finally{
    if(version!==state.draftVersion)out.textContent=draftChangedMessage;
    state.preparing=false;el('prepareBtn').disabled=false;el('exportZipBtn').disabled=false;updatePrepareSummary();
  }
}
function portableBody(buffer){
  var bytes=new Uint8Array(buffer), bin='';
  for(var i=0;i<bytes.length;i+=32768)bin+=String.fromCharCode(...bytes.subarray(i,i+32768));
  return {zip_base64:btoa(bin)};
}

(function(){
  const fields=[el('originalZip'),el('returnedZip')], labels=['原包','重导包'];
  const details=el('comparisonDetails'), status=el('comparisonStatus');
  const parts={candidates:'候选及顺序',structures:'结构文件',peaks:'峰表与耦合',
               assignments:'信号与原子组',locks:'CH₂ 锁定'};
  let revision=0;
  function message(text,kind=''){
    status.dataset.kind=kind;
    status.textContent=text;
  }
  function line(parent,label,value){
    const code=document.createElement('code');
    code.textContent=value;
    parent.append(label,' ',code,document.createElement('br'));
  }
  async function compare(){
    const current=++revision, files=fields.map(input=>input.files[0]);
    details.hidden=true;
    for(const id of ['comparisonCounts','comparisonHashes','comparisonDiff','comparisonOmitted'])el(id).replaceChildren();
    if(!files.every(Boolean))return message('请选择原包和重导包。');
    message('正在核对两份 ZIP…');
    const reviews=[];
    try{
      for(const file of files){
        if(file.size>8*1024*1024)throw new Error();
        const body=portableBody(await file.arrayBuffer());
        if(current!==revision)return;
        const data=await post('/api/portable-review',body);
        if(current!==revision)return;
        if(!data.ok)throw new Error();
        reviews.push(data);
      }
    }catch{
      if(current===revision)message(reviews.length?'重导包核对失败，请检查 ZIP 与大小限制。':'原包核对失败，请检查 ZIP 与大小限制。','warn');
      return;
    }
    reviews.forEach((item,index)=>{
      const row=el('comparisonCounts').insertRow();
      const header=document.createElement('th');
      header.scope='row';header.textContent=labels[index];row.append(header);
      item.counts.forEach(n=>row.insertCell().textContent=n);
      line(el('comparisonHashes'),labels[index],item.sha256);
      if(item.omitted.length)line(el('comparisonOmitted'),index?'重导包无法恢复的设置':'原包无法恢复的设置',item.omitted.join(', '));
    });
    const [a,b]=reviews;
    const keys=new Set([...Object.keys(a.checks),...Object.keys(b.checks)]);
    const diff=[...keys].filter(k=>a.checks[k]!==b.checks[k]);
    if(diff.length){
      message('核对项有差异，请保留两份文件。','warn');
      for(const key of diff)line(el('comparisonDiff'),parts[key]||'建项设置',key);
    }else if(a.sha256===b.sha256)message('两份 ZIP 字节一致。','ok');
    else message('核对项一致，ZIP 字节不同。','ok');
    details.hidden=false;
  }
  fields.forEach(input=>input.addEventListener('change',compare));
  el('clearComparison').addEventListener('click',()=>{
    fields.forEach(input=>{input.value='';input.dispatchEvent(new Event('change'))});
  });
})();

function applyProjectOptions(d,practice=false){
  const m=d.manifest;
  el('solvent').value=d.effective_solvent;
  el('clustering_profile').value=m.clustering_profile;
  if(m.opt_engine)el('opt_engine').value=m.opt_engine;
  if(m.opt_solvation)el('opt_solvation').value=m.opt_solvation;
  if(m.budget_profile){el('budget').value=m.budget_profile;onBudgetChange();}
  el('cap').value=m.cap!=null?m.cap:'';
  el('gfn2_win').value=m.gfn2_energy_window_kcal!=null?m.gfn2_energy_window_kcal:'';
  if(m.sampling_engine)el('sampling_engine').value=m.sampling_engine;
  if(m.sampling_solvation)el('sampling_solvation').value=m.sampling_solvation;
  if(m.openconf_enabled!==undefined)el('openconf_enabled').value=String(Boolean(m.openconf_enabled));
  if(el('calibration'))el('calibration').value=m.calibration||'orca7_stx150_schemeC';
  if(el('polyolProfile'))el('polyolProfile').checked=m.hbond_profile==='polyol';
  if(el('hbondSlots'))el('hbondSlots').value=m.hbond_reserve_slots!=null?m.hbond_reserve_slots:'';
  if(el('hbondSpWindow'))el('hbondSpWindow').value=m.sp_freq_window_kcal!=null?m.sp_freq_window_kcal:'';
  if(m.task_preset&&taskPresets[m.task_preset]){
    el('task_preset').value=m.task_preset;applyTaskPreset(taskPresets[m.task_preset]);
  }else{el('task_preset').value='custom'}
  setPortableAnalysis(d.restored_analysis,d.omitted_analysis);
  if(practice)resetPortableAnalysis();
  // Keep the sender's order. New selections follow it in normal UI order.
  state.methodOrder=Array.from(new Set(d.effective_methods.concat(nmrIds)));
  nmrIds.forEach(function(id){el('nmr_'+id).checked=d.effective_methods.includes(id)});
  var modules=d.effective_modules;
  moduleIds.forEach(function(id){el('mod_'+id).checked=modules[id]});
  el('conformer_weight').value=modules.conformer_weight;
  el('ecd_states').value=modules.ecd_states;
  // Valid solvents or method sets may have no matching shortcut in the form.
  function selectImported(field,value,label){
    field.querySelector('option[data-imported]')?.remove();
    if(!Array.from(field.options).some(option=>option.value===value)){
      const option=new Option(label,value);
      option.dataset.imported='true';
      field.add(option);
    }
    field.value=value;
  }
  selectImported(el('ecd_solvent'),modules.ecd_solvent,modules.ecd_solvent);
  selectImported(el('ecd_tier'),modules.ecd_methods.join(','),'M'+modules.ecd_methods.join(' + M'));
  updateTaskControls();
}

async function importStudioBundle(input,practice=false){
  var file=input.files&&input.files[0];if(!file)return;
  changeStudioDraft(input);
  if(practice&&!/\.zip$/i.test(file.name)){
    input.value='';showToast('请选择练习 ZIP。','warning');restoreBundleLabels();return;
  }
  var request=state.draftVersion;
  state.importing=input;updatePrepareSummary();
  try{
    var body={};
    if(/\.zip$/i.test(file.name)){
      var buf=await file.arrayBuffer();
      body=portableBody(buf);
    }else{
      if(!confirm('仅载入建项配置？当前结构、峰表与归属将保持不变。完整恢复请选择 ZIP。'))return;
      body.config_only=true;
      body.json_text=await file.text();
    }
    if(request!==state.draftVersion)return;
    var d=await post('/api/import-export',body);
    if(request!==state.draftVersion)return;
    if(d.ok===false)throw new Error(d.error);
    var m=d.manifest||{};
    if(d.effective_methods.some(function(id){return !nmrIds.includes(id)}))throw new Error('Unknown V5 NMR method.');
    // Inspect first so an invalid reference cannot replace a working experiment.
    if(!d.config_only){
      var variants=d.candidates.map(function(c){return c.variant}), first=variants[0];
      var source=first.sdf_text||first.pdb_text||first.smiles;
      var inspection=await post('/api/inspect',{structure:source,show_h_numbers:el('showh').checked,show_ch_notes:el('showch').checked});
      if(request!==state.draftVersion)return;
      if(inspection.ok===false)throw new Error(inspection.error);
    }
    if(m.charge!==undefined)el('charge').value=m.charge;
    if(m.multiplicity!==undefined)el('multiplicity').value=m.multiplicity;
    applyProjectOptions(d,practice);
    if(d.config_only){
      updatePrepareSummary();
      showToast('已仅载入建项配置，未恢复结构、峰表或归属。','success');
      return;
    }
    state.sourceVersion++;state.structureVersion++;state.inspectRequest++;state.enumRequest++;
    state.pendingCandidates=new Set();
    el('customName').value=el('customStruct').value='';
    // Clearing a file input programmatically does not refresh its visible label.
    for(const id of ['molfile','customFiles','nmrCsv']){
      el(id).value='';
      showFileSelection(el(id),'');
    }
    state.readingCsv=false;state.gridSource=null;state.observations=[];
    state.originalBundle=practice?null:new File([buf],file.name,{type:'application/zip'});
    state.loadedBundle={input,name:file.name};
    el('demoPeaks').hidden=true;
    state.enumVariants=[];state.customVariants=[];
    el('smiles').value=source;state.assignmentInput='';
    applyInspection(structure(),inspection,false);
    state.customVariants=variants.map(function(v,idx){v.selected=true;v.is_reference=idx===0;return v});
    el('charge').value=m.charge;renderVariants();
    el('assignmentMode').value='assigned';switchStep3Tab('grid');
    el('nmrout').textContent='';
    showInline('assignmentFeedback','');showInline('csvFeedback','');
    state.csvRows=null;state.experimentRows=null;el('nmr').value='';renderCsvPreview([]);
    el('nmrSummary').textContent='未提供实验峰';
    var expRows=(m.experiment&&m.experiment.rows)||[];
    el('practiceNotice').textContent=practice?'练习包已排除实验峰数 · '+expRows.length:'';
    if(practice)expRows=[];
    if(expRows.length){
      state.csvRows=expRows;state.experimentRows=expRows;renderCsvPreview(expRows);
      el('nmrSummary').textContent='已恢复 '+expRows.length+' 条实验峰'+(d.assignment_status==='pending'?'，待配对':'');
      if(d.assignment_rows.length){
        el('assignmentMode').value='assigned';
        state.gridSource=expRows;
        restoreAssignments(expRows,d.assignment_rows,variants);
      }else{
        el('assignmentMode').value='unassigned';
      }
    }
    updatePrepareSummary();
    state.importing=null;
    var result=experimentPreview(selectedVariants());
    if(!result.error)showToast('已从 '+(file.name||'导出包')+' 恢复建项配置。','success');
  }catch(error){
    if(request===state.draftVersion)showToast('导入恢复失败：'+error.message,'error');
  }finally{
    if(request===state.draftVersion){
      input.value='';state.importing=null;updatePrepareSummary();
      restoreBundleLabels();
    }
  }
}
