// This bridge is present only on the desktop workbench. No HTTP settings API.
(function(){
  if(typeof window.desktopSettings!=='function')return;
  const dialog=el('settingsDialog'), opener=el('openSettings'), GiB=2**30;
  const groupNames={interface:'界面语言与交付目标',project:'V5 建项参数',resources:'资源预算偏好',source:'下载渠道偏好'};
  const kinds={settings:'预览设置',legacy:'旧版建项参数',preferences:'旧版预算偏好',restore:'恢复全部备份设置'};
  const states={apply:'将应用',conflict:'有冲突',review:'待复核',same:'相同'};
  const fieldNames={
    language:'界面语言',target:'交付目标',cores:'每组核心数',memory_bytes:'每组内存',
    concurrent:'并发组数',orca_maxcore_mb:'MaxCore (MB)',channel:'渠道代号',
    task_preset:'任务预设',nmr_methods:'NMR 方法',solvent:'溶剂',budget_profile:'构象档位',
    calibration:'标定档',cap:'构象上限',clustering_profile:'聚类方案',opt_engine:'几何优化与频率'
  };
  const errors={
    invalid:'设置格式或参数无效。请核对输入，完整工程请用便携 ZIP。',
    method:'NMR 方法不可用，请在原设备复核 nmr_methods。',
    expired:'设置已变化或确认过期，请重新预览。',
    storage:'无法访问个人设置，请检查目录权限与可用空间。',
    unconfirmed:'设置已替换，复读失败。请重开核对当前值与备份，必要时恢复，勿直接重试。',
    no_backup:'未找到上次备份。',groups:'请至少选择一组设置。',version:'不支持此设置版本。',
    size:'请选择不超过 1 MiB 的 JSON 文件。',busy:'请等待当前工作台操作完成。'
  };
  const defaults=projectOptions();
  const defaultForm={manifest:defaults,effective_methods:defaults.nmr_methods,
    effective_modules:defaults.modules,effective_solvent:defaults.solvent,restored_analysis:{},omitted_analysis:[]};
  let busy=false, preview=null;
  function draftOpen(){
    return Boolean(state.draftVersion||state.structure||state.loadedBundle||allVariants().length);
  }
  function draftBusy(){
    return state.importing||state.preparing||state.readingCsv||state.pendingCandidates.size;
  }
  function selected(id){
    return [...el(id).querySelectorAll('input[type=checkbox]:checked')].map(box=>box.value);
  }
  // Preferences cover the legacy form only. V6.2 has its own reviewed JSON.
  function defaultGroup(name){
    return name!=='source'&&(name!=='project'||el('pbsV62').hidden);
  }
  function setExportControls(){
    const groups=selected('settingsExport');
    el('settingsBudgetFields').hidden=!groups.includes('resources');
    el('settingsChannelField').hidden=!groups.includes('source');
    el('settingsDownload').disabled=!groups.length;
  }
  function showStart(data){
    preview=null;
    el('settingsPbsScope').hidden=el('pbsV62').hidden;
    el('settingsPreview').hidden=true;
    el('settingsStart').hidden=false;
    el('settingsStatus').textContent='';
    el('settingsFile').value='';
    showFileSelection(el('settingsFile'),'');
    el('settingsRows').replaceChildren();
    el('settingsGroups').replaceChildren();
    if(!data)return;
    el('settingsRestore').disabled=!data.backup;
    const prefs=data.settings, budget=prefs.resources;
    el('settingsCores').value=budget?.cores??'';
    el('settingsMemory').value=budget?budget.memory_bytes/GiB:'';
    el('settingsConcurrent').value=budget?.concurrent??'';
    el('settingsMaxCore').value=budget?.orca_maxcore_mb??'';
    el('settingsChannel').value=prefs.source?.channel||'bundled';
    for(const box of el('settingsExport').querySelectorAll('input[type=checkbox]')){
      box.checked=box.value!=='resources'&&defaultGroup(box.value);
    }
    setExportControls();
  }
  async function request(payload){
    const result=await window.desktopSettings(payload);
    if(!result?.ok)throw new Error(result?.code||'storage');
    return result;
  }
  async function run(action){
    if(busy)return;
    busy=true;
    el('settingsStatus').textContent='';
    dialog.inert=true;
    try{await action()}
    catch(error){
      const message=errors[error.message]||errors.storage;
      if(dialog.open){
        showStart();
        el('settingsStatus').textContent=message;
      }else showToast(message);
    }finally{
      busy=false;
      dialog.inert=false;
    }
  }
  function applySaved(data,groups,applyForm){
    if(groups.includes('interface')){
      const ui=data.settings.interface;
      selectTarget(ui?.target||'model');
      updatePrepareSummary();
      applyStudioLang(ui?.language||'zh',{skipSave:true});
    }
    if(groups.includes('project')&&applyForm){
      if(draftOpen())changeStudioDraft();
      applyProjectOptions(data.form||defaultForm);
    }
  }
  function showGroupChoices(){
    const groups=selected('settingsGroups');
    const budget=groups.includes('resources')&&preview.budget;
    el('settingsDraft').hidden=!groups.includes('project')||!draftOpen();
    el('settingsSuggestion').hidden=!budget?.suggestion||preview.kind==='restore';
    el('settingsBudgetState').textContent=budget?{
      over:'预算超出当前上限。请复核建议值或跳过资源组。',
      pending:'需在目标机复核资源。',fits:'预算在当前上限内，使用前仍需复核。'
    }[budget.state]:'';
    el('settingsApply').disabled=!groups.length||
      (preview.kind!=='restore'&&budget?.state==='over'&&!(budget.suggestion&&el('settingsSuggested').checked));
    for(const tr of el('settingsRows').rows){
      const selected=groups.includes(tr.dataset.group);
      tr.classList.toggle('excluded',!selected);
      tr.lastElementChild.textContent=selected?states[tr.dataset.status]:'已跳过';
    }
  }
  function printValue(key,value){
    if(value===null)return '—';
    if(key==='memory_bytes')return value/GiB+' GiB';
    return Array.isArray(value)?value.join(', '):String(value);
  }
  function showPreview(data){
    preview=data;
    const restore=data.kind==='restore';
    el('settingsKind').textContent=kinds[data.kind];
    el('settingsApply').textContent=restore?'确认恢复':'确认导入';
    el('settingsApplyHere').checked=el('settingsSuggested').checked=false;
    el('settingsStart').hidden=true;
    el('settingsPreview').hidden=false;
    for(const name of data.groups){
      const label=document.createElement('label'), box=document.createElement('input');
      label.className='chk';box.type='checkbox';box.value=name;
      box.checked=restore||defaultGroup(name);box.disabled=restore;
      label.append(box,groupNames[name]);
      el('settingsGroups').append(label);
    }
    for(const row of data.rows){
      const tr=el('settingsRows').insertRow();
      tr.dataset.group=row.group;
      tr.dataset.status=row.state;
      tr.toggleAttribute('data-review',['review','conflict'].includes(row.state));
      const key=tr.insertCell();
      key.title=row.key;
      key.textContent=fieldNames[row.key]||row.key;
      for(const value of [printValue(row.key,row.before),printValue(row.key,row.after)]){
        const td=tr.insertCell();
        td.setAttribute('data-no-i18n','');
        td.textContent=value;
      }
      tr.insertCell();
    }
    el('settingsSkipped').hidden=!data.omitted.length;
    el('settingsOmitted').textContent=data.omitted.join(', ');
    if(data.missing?.length){
      el('settingsStatus').textContent=window._studioLang==='en'
        ?'Incomplete preferences. Choose these fields again on this device. '+data.missing.join(', ')
        :'偏好不完整，请在本机重新选择以下项目。'+data.missing.map(key=>fieldNames[key]).join('、');
    }
    const suggestion=data.budget?.suggestion;
    if(suggestion)el('settingsSuggestedValue').textContent=
      suggestion.cores+' CPU · '+(suggestion.memory_bytes/GiB)+' GiB × '+suggestion.concurrent+
      ' · MaxCore '+suggestion.orca_maxcore_mb+' MB';
    showGroupChoices();
    dialog.scrollTop=0;
  }

  el('settingsExport').onchange=setExportControls;
  el('settingsGroups').onchange=showGroupChoices;
  el('settingsSuggested').onchange=showGroupChoices;
  el('settingsDownload').onclick=()=>run(async()=>{
    const groups=selected('settingsExport'), settings={};
    if(groups.includes('interface'))settings.interface={language:window._studioLang,target:el('studioTarget').value};
    if(groups.includes('project'))settings.project=projectOptions();
    if(groups.includes('resources')){
      for(const field of el('settingsBudgetFields').querySelectorAll('input')){
        if(!field.checkValidity())throw new Error('invalid');
      }
      settings.resources={cores:el('settingsCores').valueAsNumber,memory_bytes:el('settingsMemory').valueAsNumber*GiB,
        concurrent:el('settingsConcurrent').valueAsNumber,orca_maxcore_mb:el('settingsMaxCore').valueAsNumber};
    }
    if(groups.includes('source'))settings.source={channel:el('settingsChannel').value};
    const data=await request({op:'export',groups,settings});
    downloadBlob('Auto-ConfoNMR-settings.json',new Blob([data.text],{type:'application/json;charset=utf-8'}));
    dialog.close();
  });
  el('settingsFile').onchange=()=>run(async()=>{
    const file=el('settingsFile').files[0];
    if(!file)return;
    if(!/\.json$/i.test(file.name)||file.size>1024*1024)throw new Error('size');
    const raw=await file.arrayBuffer();
    let text;
    try{text=new TextDecoder('utf-8',{fatal:true}).decode(raw)}catch{throw new Error('invalid')}
    showPreview(await request({op:'preview',text}));
  });
  el('settingsRestore').onclick=()=>run(async()=>showPreview(await request({op:'restore'})));
  el('settingsApply').onclick=()=>run(async()=>{
    if(draftBusy())throw new Error('busy');
    const groups=selected('settingsGroups'), revision=state.draftVersion;
    const applyForm=!draftOpen()||el('settingsApplyHere').checked;
    const body={op:'apply',token:preview.token,groups};
    if(!el('settingsSuggestion').hidden&&el('settingsSuggested').checked)body.use_suggestion=true;
    const saved=await request(body);
    const restored=preview.kind==='restore';
    showStart(saved);
    dialog.close();
    applySaved(saved,groups,applyForm&&revision===state.draftVersion&&!draftBusy());
    showToast(restored?'已恢复备份。':'已保存设置。','success');
  });
  function cancel(close){
    run(async()=>{
      if(preview)await request({op:'cancel'});
      showStart();
      if(close)dialog.close();
    });
  }
  el('settingsCancel').onclick=()=>cancel(false);
  el('settingsClose').onclick=()=>cancel(true);
  dialog.oncancel=event=>{event.preventDefault();cancel(true)};
  opener.onclick=()=>run(async()=>{
    if(draftBusy())throw new Error('busy');
    showStart(await request({op:'load'}));
    dialog.showModal();
  });
  // Do not replace a draft or a language choice made during an asynchronous load.
  const initialLang=window._studioLang;
  run(async()=>{
    const data=await request({op:'load'});
    if(!draftOpen()&&!draftBusy()&&window._studioLang===initialLang){
      applySaved(data,Object.keys(data.settings),true);
    }
  }).finally(()=>{opener.hidden=false});
})();
