async function buildPrepareBody(requireDir){
  if(state.pendingCandidates.size)throw new Error('正在读取数据，请稍候');
  var chosen=selectedVariants();
  if(!chosen.length)throw new Error('请先加入主结构、枚举异构体或添加自定义候选');
  if(chosen.some(function(v){return !v.is_custom||v.is_reference})&&structure()!==state.structure){
    throw new Error('结构文本已修改，请重新渲染并枚举候选后再导出或建项');
  }
  if(!updateOptimizationFeedback())throw new Error('当前优化器不支持 CPCM，请修正溶剂设置。');
  var candidates=chosen.map(function(v){return {id:candidateId(v),pdb_text:v.pdb_text,sdf_text:v.sdf_text}});
  var nmrText=el('nmr').value;
  if(el('assignmentMode').value==='unassigned'&&nmrText.trim()&&!state.experimentRows){
    if(!await readNmr(nmrText))throw new Error(draftChangedMessage);
  }
  var typed=experimentPayload(chosen),rows=typed.experiment_rows;
  if(el('nmr').value!==nmrText)throw new Error('核磁文本已修改，请重新执行导出或建项');
  if(chosen.some(function(v){return !v.is_custom||v.is_reference})&&structure()!==state.structure){
    throw new Error('结构文本已修改，请重新渲染并枚举候选后再导出或建项');
  }
  var capRaw=document.getElementById('cap').value.trim(), winRaw=document.getElementById('gfn2_win').value.trim();
  var body={directory:requireDir?document.getElementById('dir').value:'',candidates:candidates,
    experiment_rows:rows,assignment_rows:typed.assignment_rows,
    solvent:document.getElementById('solvent').value,
    charge:document.getElementById('charge').value||'0',
    multiplicity:document.getElementById('multiplicity').value||'1',
    opt_engine:document.getElementById('opt_engine').value,
    opt_solvation:document.getElementById('opt_solvation').value,
    calibration:el('calibration')?.value||'orca7_stx150_schemeC',
    hbond_profile:el('polyolProfile')?.checked?'polyol':'off',
    budget_profile:document.getElementById('budget').value,
    clustering_profile:el('clustering_profile').value,
    sampling_engine:document.getElementById('sampling_engine').value,
    sampling_solvation:document.getElementById('sampling_solvation').value,
    openconf_enabled:document.getElementById('openconf_enabled').value==='true',
    mode:requireDir?document.getElementById('mode').value:'zip'};
  Object.assign(body,taskChoices());
  if(body.hbond_profile==='polyol'){
    if(el('hbondSlots').value!=='')body.hbond_reserve_slots=el('hbondSlots').value;
    if(el('hbondSpWindow').value!=='')body.sp_freq_window_kcal=el('hbondSpWindow').value;
  }
  if(capRaw!==''){body.cap=capRaw;}
  if(winRaw!==''){body.gfn2_energy_window_kcal=winRaw;}
  return body;
}
