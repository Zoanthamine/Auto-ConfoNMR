// A slow read must not replace a newer selection or its preview.
var reportSelection=0;
{{report-zip.js}}
function closeReportPreview(){
  var frame=el('reportFrame');
  frame.classList.remove('fullscreen-fallback');
  frame.removeAttribute('src');frame.removeAttribute('srcdoc');frame.style.display='none';
  el('reportNotice').hidden=true;
}
function beginReport(){
  closeReportPreview();
  el('reportCheck').hidden=true;el('reportCheck').removeAttribute('data-state');
  el('reportFolderName').textContent='';el('reportTally').textContent='';el('reportPageDigest').textContent='';
  el('reportZipReview').hidden=true;
  el('reportZipName').textContent=el('reportZipDigest').textContent=el('reportZipStatus').textContent='';
  el('reportZipStatus').removeAttribute('data-state');
  el('reportZipExpected').value='';el('reportZipExpected').oninput=null;
  el('reportCheckList').replaceChildren();
  el('reportCheckDetails').hidden=true;el('reportCheckDetails').open=false;
  el('reportFolderPreview').hidden=true;el('reportFolderPreview').onclick=null;
  el('reportFolderPreview').disabled=false;
  el('reportPageTitle').hidden=el('reportPageHint').hidden=true;
  el('reportFullTitle').hidden=el('reportFullName').hidden=el('reportFullHint').hidden=false;
  el('saveInventory').hidden=false;el('saveInventory').disabled=true;
  el('reportInventory').hidden=el('bundledInventory').hidden=true;
  el('saveInventory').onclick=el('sourceInventory').onchange=null;
  el('sourceInventory').value='';
  inventoryStatus('inventory','','');
  inventoryStatus('bundledInventory','','');
  return ++reportSelection;
}
function showReportHtml(html){
  var frame=el('reportFrame');
  el('reportNotice').hidden=false;
  frame.srcdoc={{report_prefix}}+html;frame.style.display='block';
}
function _reportUrl(){
  var path=document.getElementById('report').value.trim();
  if(!path){showToast('请填写诊断报告.html 的绝对路径');return null}
  return '/report?path='+encodeURIComponent(path);
}
function embedReport(){
  var url=_reportUrl();if(!url)return;
  beginReport();
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src=url;f.style.display='block';
}
function openReport(){
  var url=_reportUrl();if(!url)return;
  window.open(url,'_blank','noopener');
}
function loadDemoReport(){
  beginReport();
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src='/demo-report';f.style.display='block';
}
function offerReportPreview(selection,html){
  const button=el('reportFolderPreview');
  button.onclick=()=>{
    if(selection===reportSelection&&!button.disabled)showReportHtml(html);
  };
  button.hidden=false;
}
async function checkReportPage(files,input){
  if(!files.length)return;
  const selection=beginReport(),file=files.length===1?files[0]:null;
  if(input)input.value='';
  if(!file||!/\.html$/i.test(file.name)||!file.size||file.size>32*1024*1024){
    reportStatus('error','请选择一个非空的 HTML 文件，限 32 MiB。');return;
  }
  el('reportFolderName').textContent=file.name;
  reportStatus('checking','正在核对单页…');
  try{
    const bytes=await file.arrayBuffer();
    if(selection!==reportSelection)return;
    const html=new TextDecoder('utf-8',{fatal:true}).decode(bytes);
    const hex=await reportDigest(bytes);
    if(selection!==reportSelection)return;
    el('reportFullTitle').hidden=el('reportFullName').hidden=el('reportFullHint').hidden=true;
    el('reportPageTitle').hidden=el('reportPageHint').hidden=false;
    el('reportPageDigest').textContent=hex;
    el('reportCheckDetails').hidden=false;el('reportCheckDetails').open=true;
    el('saveInventory').hidden=true;
    reportStatus('page','已读取 HTML，未核对附件。');
    offerReportPreview(selection,html);
    // Compare only the original bytes. Never resolve links or use the
    // selected file name to choose another entry in a source inventory.
    const button=el('reportFolderPreview');
    offerSourceInventory(selection,expected=>{
      const reference=expected.get('诊断报告.html');
      if(hex===reference){
        inventoryStatus('inventory','page-match','单页与来源清单一致。附件未核对。');
        button.disabled=false;
      }else{
        inventoryStatus('inventory','different','单页与来源清单不一致，请向发送方核实。',
          [reportCheckRow('诊断报告.html','changed',reference)]);
      }
    },()=>{
      closeReportPreview();
      button.disabled=true;
    });
  }catch{
    if(selection===reportSelection)reportStatus('error','无法读取单页，请检查文件和 UTF-8 编码。');
  }
}
// Offline copies are not registered releases. Only check conventional paths
// from report_index._attachments. Do not serve files, load links or run HTML.
function reportAttachmentPath(name){
  return /^(?:model_(?:shift_results|experiment|assignments)|ch2_experimental_peaks)\.csv$/.test(name)||
    /^(?:comparison_evidence|reproducibility_manifest|dp5_single(?:_[A-Za-z0-9_-]+)?)\.json$/.test(name)||
    /^module_exports\/(?:spectra\/spectrum_peaks\.csv|ann_pra\/annpra_summary\.csv|conformers\/(?:summary\.json|[A-Za-z0-9_-]+\/(?:populations\.csv|top_conformers\.xyz)))$/.test(name)||
    /^report_plots\/(?:nmr|ecd)-[1-9][0-9]*\.svg$/.test(name);
}
function reportLinkNames(html){
  // A disconnected template keeps markup inert, including scripts and images.
  var template=document.createElement('template'),names=new Set();
  template.innerHTML=html;
  for(var link of template.content.querySelectorAll('a[href]')){
    var name=link.getAttribute('href');
    if(!name||name.startsWith('#'))continue;
    try{name=decodeURIComponent(name)}catch{/* Remains nonstandard. */}
    names.add(name);
  }
  return names;
}
function reportFolderIndex(files){
  var root=files[0].webkitRelativePath.split('/')[0],index=new Map();
  function segment(part){return '/'+part.replace(/[. ]+$/,'').toLowerCase()}
  for(var file of files){
    var parts=file.webkitRelativePath.split('/');
    if(!root||parts.shift()!==root||!parts.length||parts.some(p=>!p||p==='.'||p==='..'))return null;
    // Include directory prefixes. Two distinct Linux directories can merge
    // on Windows even when their individual leaf names are all different.
    var key='';
    for(var [i,part] of parts.entries()){
      key+=segment(part);
      var entry=index.get(key),leaf=i===parts.length-1;
      if(entry===undefined)index.set(key,{part,file:leaf?file:null});
      else if(!entry||entry.file||leaf||entry.part!==part)index.set(key,null);
    }
  }
  return {root,find(name){
    var parts=name.split('/'),key='';
    for(var [i,part] of parts.entries()){
      key+=segment(part);
      var entry=index.get(key);
      if(entry===undefined)return {state:'missing'};
      if(!entry||entry.part!==part||Boolean(entry.file)!==(i===parts.length-1)||
         /^(con|aux|prn|nul|com[1-9]|lpt[1-9])$/i.test(part))return {state:'conflict'};
    }
    var file=entry.file;
    if(!file.size||file.size>32*1024*1024)return {state:'unavailable'};
    return {state:'ok',file};
  }};
}
function reportCheckRow(name,state,hex,bundled=false){
  var row=document.createElement('li'),label=document.createElement('b');
  row.dataset.state=state;
  label.textContent={ok:'已读取',missing:'未找到',conflict:'路径冲突',
    unlinked:'本机报告缺少此链接',extra:bundled?'随包清单未列出':'来源清单未列出',
    changed:bundled?'内容已变，随包摘要如下':'内容已变，来源摘要如下',
    unavailable:'文件为空、超出 32 MiB 或无法读取',skipped:'非标准链接，已跳过'}[state];
  row.append(label);
  if(state!=='skipped'){
    var path=document.createElement('code');
    row.dataset.path=path.textContent=name;row.append(' ',path);
  }
  if(hex){
    var digest=document.createElement('code');
    digest.className='digest';digest.textContent=hex;row.append(digest);
  }
  return row;
}
async function reportDigest(bytes){
  var digest=await crypto.subtle.digest('SHA-256',bytes);
  return Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
}
// This is a snapshot of the selected report, never a list of files to open.
// Each line follows the two-space SHA256SUMS text format.
var reportInventoryLimit=2*1024*1024;
function parseReportInventory(bytes){
  var text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);
  var expected=new Map(),paths=[];
  for(var line of text.replace(/\r\n/g,'\n').replace(/\n$/,'').split('\n')){
    var match=/^([0-9a-f]{64})  (.+)$/.exec(line);
    if(!match)throw Error();
    var name=match[2];
    if(expected.has(name)||!(name==='诊断报告.html'||reportAttachmentPath(name)))throw Error();
    expected.set(name,match[1]);
    paths.push({webkitRelativePath:'sample/'+name,size:1});
  }
  if(!expected.has('诊断报告.html'))throw Error();
  var index=reportFolderIndex(paths);
  for(var path of expected.keys())if(index.find(path).state!=='ok')throw Error();
  return expected;
}
function inventoryStatus(target,state,message,issues=[],total=0){
  var status=el(target+'Status'),diff=el(target+'Diff');
  status.dataset.state=state;status.textContent=message;
  el(target+'Tally').textContent=total?(total-issues.length)+' / '+total:'';
  diff.hidden=!issues.length;
  diff.replaceChildren();
  for(var row of issues)diff.append(row);
}
function compareReportInventory(expected,observed,skipped,bundled=false){
  var issues=[],paths=new Set([...expected.keys(),...observed.keys()]);
  for(var path of paths){
    var local=observed.get(path),reference=expected.get(path);
    if(!local)issues.push(reportCheckRow(path,'unlinked'));
    else if(local.state!=='ok')issues.push(reportCheckRow(path,local.state));
    else if(!reference)issues.push(reportCheckRow(path,'extra',null,bundled));
    else if(reference!==local.hex)issues.push(reportCheckRow(path,'changed',reference,bundled));
  }
  for(var i=0;i<skipped;i++)issues.push(reportCheckRow(null,'skipped'));
  var same=!issues.length;
  var message=bundled ? (same?'报告和附件与随包清单一致':'与随包清单不一致，请保留原件并核实差异。')
                      : (same?'报告和附件与清单一致':'与来源清单不一致，请复核差异');
  inventoryStatus(bundled?'bundledInventory':'inventory',same?'match':'different',message,issues,paths.size+skipped);
  return same;
}
// An adjacent inventory can check this snapshot, but cannot add files to it
// or stand in for the sender's independently obtained source inventory.
async function checkBundledInventory(selection,entry,observed,skipped){
  el('bundledInventory').hidden=false;
  if(entry.state==='conflict'){
    inventoryStatus('bundledInventory','error','随包清单路径冲突，请核对 report.sha256 的名称。');
    return false;
  }
  inventoryStatus('bundledInventory','checking','正在核对随包清单…');
  try{
    if(!entry.file||entry.file.size>reportInventoryLimit)throw Error();
    var bytes=await entry.file.arrayBuffer();
    if(selection!==reportSelection)return false;
    return compareReportInventory(parseReportInventory(bytes),observed,skipped,true);
  }catch{
    if(selection===reportSelection)
      inventoryStatus('bundledInventory','error','随包清单无效或无法读取，请检查文件与 2 MiB 大小限制。');
    return false;
  }
}
function offerReportInventory(selection,observed,skipped,canSave){
  var save=el('saveInventory');
  if(canSave&&!skipped&&[...observed.values()].every(entry=>entry.state==='ok')){
    var lines=[...observed.keys()].sort().map(path=>observed.get(path).hex+'  '+path+'\n');
    var blob=new Blob(lines,{type:'text/plain;charset=utf-8'});
    if(blob.size<=reportInventoryLimit){
      save.disabled=false;
      save.onclick=()=>{
        if(selection===reportSelection)downloadBlob('report.sha256',blob);
      };
    }else inventoryStatus('inventory','error','清单超过 2 MiB，无法保存。');
  }
  offerSourceInventory(selection,expected=>compareReportInventory(expected,observed,skipped));
}
function offerSourceInventory(selection,compare,onStart){
  const picker=el('sourceInventory');
  let revision=0;
  el('reportInventory').hidden=false;
  picker.onchange=async()=>{
    var file=picker.files[0];
    if(!file||selection!==reportSelection)return;
    picker.value='';
    var request=++revision;
    if(onStart)onStart();
    inventoryStatus('inventory','checking','正在比对清单…');
    try{
      if(!file.size||file.size>reportInventoryLimit)throw Error();
      var bytes=await file.arrayBuffer();
      if(selection!==reportSelection||request!==revision)return;
      compare(parseReportInventory(bytes));
    }catch{
      if(selection===reportSelection&&request===revision)
        inventoryStatus('inventory','error','清单无效或无法读取，请使用不超过 2 MiB 的原始清单。');
    }
  };
}
async function checkReportFolder(input){
  var files=Array.from(input.files);
  if(!files.length)return;
  input.value=''; // Allow retry after repairing the same directory.
  await scanReport(beginReport(),reportFolderIndex(files));
}
function reportStatus(state,message){
  el('reportCheckStatus').textContent=message;
  el('reportCheck').dataset.state=state;el('reportCheck').hidden=false;
}
async function scanReport(selection,folder,archiveNames){
  var report=folder&&folder.find('诊断报告.html');
  if(!report||report.state==='missing'||report.state==='conflict'){
    reportStatus('error','请重新选择含有唯一 诊断报告.html 的样品目录。');return;
  }
  el('reportFolderName').textContent=folder.root;
  if(!archiveNames)reportStatus('checking','正在核对目录…');
  try{
    if(!report.file)throw Error();
    var bytes=await report.file.arrayBuffer();
    var html=new TextDecoder('utf-8',{fatal:true}).decode(bytes),pageDigest=await reportDigest(bytes);
    if(selection!==reportSelection)return;
    var names=reportLinkNames(html),list=document.createDocumentFragment(),read=0;
    // A folder may hold unrelated files. A Studio ZIP may only hold this
    // page, the files it actually links to and its one inventory.
    if(archiveNames&&archiveNames.some(name=>!names.has(name))){
      reportStatus('error','无法核对原包。请检查 ZIP 格式、文件是否齐全和路径冲突。');return;
    }
    var observed=new Map([['诊断报告.html',{state:'ok',hex:pageDigest}]]),skipped=0;
    for(var name of names){
      var entry=reportAttachmentPath(name)?folder.find(name):{state:'skipped'};
      var hex='';
      if(entry.file){
        try{
          hex=await reportDigest(await entry.file.arrayBuffer());
          read++;
        }catch{entry.state='unavailable'}
        if(selection!==reportSelection)return;
      }
      list.append(reportCheckRow(name,entry.state,hex));
      if(entry.state==='skipped')skipped++;
      else observed.set(name,{state:entry.state,hex});
    }
    el('reportPageDigest').textContent=pageDigest;
    el('reportCheckList').replaceChildren(list);
    el('reportCheckDetails').hidden=false;el('reportCheckDetails').open=read!==names.size;
    if(names.size)el('reportTally').textContent=read+' / '+names.size;
    var bundled=folder.find('report.sha256');
    var canSave=bundled.state==='missing'||await checkBundledInventory(selection,bundled,observed,skipped);
    if(selection!==reportSelection)return;
    if(!archiveNames)offerReportPreview(selection,html);
    offerReportInventory(selection,observed,skipped,canSave);
    if(archiveNames&&!canSave)reportStatus('partial','报告、附件或清单需复核');
    else if(read!==names.size)reportStatus('partial','部分附件需复核');
    else reportStatus('ready',names.size?'附件均已读取':'未发现附件链接');
  }catch{
    if(selection===reportSelection)reportStatus('error','报告不可读取。请检查文件与 32 MiB 大小限制。');
  }
}
var reportDrop=el('reportDropzone');
if(reportDrop){
  ['dragenter','dragover'].forEach(function(ev){reportDrop.addEventListener(ev,function(e){e.preventDefault();reportDrop.classList.add('dragover')})});
  ['dragleave','drop'].forEach(function(ev){reportDrop.addEventListener(ev,function(e){e.preventDefault();reportDrop.classList.remove('dragover')})});
  reportDrop.addEventListener('drop',function(e){
    if(e.dataTransfer)checkReportPage(e.dataTransfer.files);
  });
}
document.getElementById('tab1').onclick=function(){
  document.getElementById('pane1').style.display='block';
  document.getElementById('pane2').style.display='none';
  this.classList.add('on');document.getElementById('tab2').classList.remove('on');
};
document.getElementById('tab2').onclick=function(){
  document.getElementById('pane1').style.display='none';
  document.getElementById('pane2').style.display='block';
  this.classList.add('on');document.getElementById('tab1').classList.remove('on');
};
function toggleReportFullscreen(){
  var frame=el('reportFrame');if(!frame.src&&!frame.srcdoc){showToast('请先加载或选择一份诊断报告。','warning');return}
  if(document.fullscreenElement===frame){document.exitFullscreen();return}
  if(frame.classList.contains('fullscreen-fallback')){frame.classList.remove('fullscreen-fallback');return}
  if(frame.requestFullscreen){frame.requestFullscreen().catch(function(){frame.classList.add('fullscreen-fallback')})}
  else frame.classList.add('fullscreen-fallback');
}
document.addEventListener('fullscreenchange',function(){el('reportFullscreen').textContent=document.fullscreenElement===el('reportFrame')?'退出全屏':'全屏查看'});
document.addEventListener('keydown',function(event){if(event.key==='Escape')el('reportFrame').classList.remove('fullscreen-fallback')});
window.addEventListener('message',function(event){
  var frame=el('reportFrame'),message=event.data||{};
  if(event.source!==frame.contentWindow||message.type!=='autoconfonmr-report-height')return;
  var height=Number(message.height);if(Number.isFinite(height))frame.style.height=Math.max(420,Math.min(60000,height+12))+'px';
});
