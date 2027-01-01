var targetHints={
  model:'仅建模与导出。无需 WSL、计算程序或实验峰。',
  pbs:'PBS · 导出后待在集群建项。请在登录节点核对下方命令。',
  portable:'选择候选后下载 ZIP。保存结构、峰表与设置，无需计算环境。',
  local:'下载 ZIP 后，在受信宿主打开的建项确认页选择站点、检查预算与计划。'
};
function selectTarget(target){
  el('studioTarget').value=Object.hasOwn(targetHints,target)?target:'model';
  el('mode').value='export';
  const value=el('studioTarget').value;
  document.querySelectorAll('[data-target]').forEach(button=>{
    button.setAttribute('aria-pressed',String(button.dataset.target===value));
  });
  const platform='{{platform}}';
  const local={
    windows:'建议选用已登记的 WSL 2。首次准备可能需要下载 Linux 和工具，占用磁盘；可跳过并导出 ZIP。',
    linux:'建议选用已登记的 Linux 站点。计算将占用 CPU、内存和磁盘；可跳过并导出 ZIP。',
    other:'本平台建议导出 ZIP，转到已登记的计算站点。'
  };
  const hints={local:local[platform],pbs:'跳过本机计算环境。导出 ZIP 后在集群建项，提交后使用集群配额。本页不连接站点。'};
  el('setupHint').textContent=hints[value]||targetHints[value];
  el('environmentHint').textContent='';
  renderPbsPlan();
}
document.querySelectorAll('[data-target]').forEach(button=>{
  button.onclick=()=>{selectTarget(button.dataset.target);updatePrepareSummary()};
});
el('openEnvironment').onclick=async function(){
  this.disabled=true;
  let opened=false;
  try{
    // The desktop may open a fresh isolated window. Never accept sessions or catalogues here.
    if(typeof window.requestEnvironment==='function'){
      opened=await window.requestEnvironment(el('studioTarget').value)===true;
    }
  }catch{}finally{this.disabled=false}
  el('environmentHint').textContent=opened?'请在独立窗口核对环境。':
    '请从本机桌面应用打开环境管理。此处可继续建模和导出 ZIP。';
  if(!opened)showSetup(true);
};
function showSetup(open){
  el('setupChoices').hidden=!open;
  el('openSetup').setAttribute('aria-expanded',String(open));
}
el('openSetup').onclick=function(){showSetup(el('setupChoices').hidden)};
el('skipSetup').onclick=function(){showSetup(false);selectTarget('model');updatePrepareSummary();el('smiles').focus()};
el('studioTarget').onchange=function(){selectTarget(this.value);updatePrepareSummary()};
var targetKey='autoconfonmr_delivery';
el('rememberTarget').onclick=function(){
  try{localStorage.setItem(targetKey,el('studioTarget').value);showToast('已记住此浏览器的交付目标。','success')}
  catch(e){showToast('浏览器未允许保存偏好。','warning')}
};
el('clearTarget').onclick=function(){
  try{localStorage.removeItem(targetKey)}catch(e){showToast('浏览器未允许保存偏好。','warning')}
  selectTarget('model');updatePrepareSummary();
};
try{selectTarget(localStorage.getItem(targetKey))}catch(e){selectTarget('model')}
