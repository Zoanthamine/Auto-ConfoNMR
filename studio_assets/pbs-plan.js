// Keep the legacy Studio v1 payload and its defaults independent of the PBS v6.2 plan.
el('pbsSolvent').querySelector('[value="pyridine"]')?.remove();
const pbsText = (zh,en) => window._studioLang==='en' ? en : zh;
let exportedPbsPlan = null;
function showPbsExport(plan) {
  exportedPbsPlan=plan;
  el('pbsFeedback').textContent=plan ?
    pbsText('方案已导出。请在 PBS 向导复核，尚未提交。','Exported. Review in the PBS wizard. No submission.') : '';
}
function pbsCoreCount() {
  const preset=el('pbsCores').value;
  const raw=preset==='custom' ? el('pbsCustomCores').value : preset;
  return /^[1-9][0-9]{0,6}$/.test(raw) && Number(raw)>=2 && Number(raw)<=1000000 ? Number(raw) : null;
}
function pbsPlan() {
  const cores=pbsCoreCount();
  if (!cores) throw Error(pbsText('手动核数须为 2 到 1000000 的整数。','Enter a whole number from 2 to 1000000 cores.'));
  const chosen=selectedVariants(), v=chosen[0];
  if (state.importing || state.pendingCandidates.size || chosen.length!==1 || !v.sdf_text)
    throw Error(pbsText('请在第 2 步只选择一个带显式氢的三维 SDF 候选。','Choose one explicit-H 3D SDF in step 2.'));
  if ((!v.is_custom || v.is_reference) && structure()!==state.structure)
    throw Error(pbsText('结构已修改，请重新生成候选。','Structure changed. Regenerate the candidate.'));
  if (Number(el('charge').value)!==0 || Number(el('multiplicity').value||1)!==1)
    throw Error(pbsText('V6.2 仅支持中性单重态。','V6.2 requires a neutral singlet.'));
  const mode=el('pbsProtocol').value, solvent=el('pbsSolvent').value;
  const n=el('pbsDft').valueAsNumber, candidate=el('pbsCID').value.trim()||candidateId(v);
  if (!/^[A-Za-z][A-Za-z0-9_]{0,23}$/.test(candidate))
    throw Error(pbsText('请填入以英文字母开头的编号，最多 24 位字母、数字或下划线。','Enter an ID starting with a letter, up to 24 letters, digits or underscores.'));
  if (/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(candidate))
    throw Error(pbsText('该编号是 Windows 保留名称，请更换候选编号。','Choose a candidate ID that is not a reserved Windows name.'));
  if (el('studioTarget').value!=='pbs' || !['v62','v62_polyol'].includes(mode) || !solvent ||
      !Number.isInteger(n) || n<1 || n>9999)
    throw Error(pbsText('请核对协议、溶剂和 DFT 上限。','Check the protocol, solvent and DFT budget.'));
  const sdf=v.sdf_text.replace(/\r\n/g,'\n');
  if (new TextEncoder().encode(sdf).length>131072 || !sdf.trimEnd().endsWith('M  END\n$$$$') ||
      sdf.split('$$$$').length!==2 || sdf.includes('\0'))
    throw Error(pbsText('请用单个无额外属性记录的 SDF，最大 128 KiB。','Use one plain SDF up to 128 KiB.'));
  const plan={format:'AutoConfoNMR-PBS-V6.2-1',candidate,mode,solvent,n_dft:n,sdf};
  if(cores!==8) Object.assign(plan,{format:'AutoConfoNMR-PBS-V6.2-2',cores});
  return plan;
}
function renderPbsPlan() {
  const pbs=el('studioTarget').value==='pbs';
  const visible=pbs && el('pbsProtocol').value!=='v5';
  el('pbsRoute').hidden=!pbs;
  el('pbsV62').hidden=!visible;
  el('legacyPlan').hidden=visible;
  const manual=visible && el('pbsCores').value==='custom';
  el('pbsCustomCoreField').hidden=el('pbsCustomCores').disabled=!manual;
  if(!visible){showPbsExport(null);return;}
  el('pbsCoreBadge').textContent='PBS · '+(pbsCoreCount()??'—')+' CPU';
  const label=el('pbsPreview');
  try {
    const q=pbsPlan(), poly=q.mode==='v62_polyol', n=q.n_dft;
    // A language change preserves the receipt. Any change to the exported data clears it.
    showPbsExport(exportedPbsPlan && JSON.stringify(q)===exportedPbsPlan ? exportedPbsPlan : null);
    const sph=Math.max(poly?60:40,n*(poly?3:2));
    const v=selectedVariants()[0];
    const hint=!poly && (v.hbond_donors??state.structureDescriptors?.hbond_donors)>=2 &&
      polarHbondSolvents.has(q.solvent) ? pbsText('建议复核多氢键模式。','Consider the multiple H bond mode.') : '';
    const parts=[candidateId(v)+' → '+q.candidate+' · '+q.solvent+' · 0 / 1 · '+(q.cores??8)+' CPU',
      'CREST V4 → GFN2/ALPB → OMol → SPH ≤ '+sph+' → DFT ≤ '+n,
      'B97-3c '+(poly?'CPCM':'gas')+' → SMD → Shermo → PBE0/pcSseg-1 · CPCM',hint];
    label.replaceChildren(...parts.filter(Boolean).map(text=>{const p=document.createElement('p');p.textContent=text;return p;}));
    el('pbsPlanSave').disabled=false;
  } catch(e) { showPbsExport(null);label.textContent=e.message;el('pbsPlanSave').disabled=true; }
}
el('pbsPlanOpen').onclick=()=>el('openEnvironment').click();
el('pbsPlanSave').onclick=()=>{
  try{
    const q=pbsPlan(), data=JSON.stringify(q);
    downloadBlob(q.candidate+'.v62.json', new Blob([data+'\n'],{type:'application/json'}));
    showPbsExport(data);
  }catch(e){showPbsExport(null);el('pbsFeedback').textContent=e.message;}
};
