// A slower folder scan or FileReader cannot replace a newer preview.
var reportSelection=0;
function beginReport(){
  var frame=el('reportFrame');
  frame.removeAttribute('src');frame.removeAttribute('srcdoc');frame.style.display='none';
  el('reportNotice').hidden=true;
  el('reportCheck').hidden=true;el('reportCheck').removeAttribute('data-state');
  el('reportFolderName').textContent='';el('reportTally').textContent='';el('reportPageDigest').textContent='';
  el('reportCheckList').replaceChildren();
  el('reportCheckDetails').hidden=true;el('reportCheckDetails').open=false;
  el('reportFolderPreview').hidden=true;el('reportFolderPreview').onclick=null;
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
function previewReportFileObject(file){
  if(!file)return;
  if(!/\.html$/i.test(file.name)||file.size>32*1024*1024){showToast('请选择 32 MiB 以内的 HTML 文件');return}
  var selection=beginReport(),reader=new FileReader();
  reader.onload=function(){
    if(selection!==reportSelection)return;
    showReportHtml(reader.result);
    showToast('已载入离线报告：'+file.name,'success');
  };
  reader.onerror=function(){if(selection===reportSelection)showToast('无法读取本机报告文件')};
  reader.readAsText(file,'UTF-8');
}
function previewLocalReport(input){
  previewReportFileObject(input.files&&input.files[0]);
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
function reportCheckRow(name,state,hex){
  var row=document.createElement('li'),label=document.createElement('b');
  row.dataset.state=state;
  label.textContent={ok:'已读取',missing:'未找到',conflict:'路径冲突',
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
async function checkReportFolder(input){
  var files=Array.from(input.files);
  if(!files.length)return;
  input.value=''; // Allow retry after repairing the same directory.
  var selection=beginReport(),box=el('reportCheck'),folder=reportFolderIndex(files);
  function status(state,message){
    el('reportCheckStatus').textContent=message;box.dataset.state=state;box.hidden=false;
  }
  var report=folder&&folder.find('诊断报告.html');
  if(!report||report.state==='missing'||report.state==='conflict'){
    status('error','请重新选择含有唯一 诊断报告.html 的样品目录。');return;
  }
  el('reportFolderName').textContent=folder.root;
  status('checking','正在核对目录…');
  try{
    if(!report.file)throw Error();
    var bytes=await report.file.arrayBuffer();
    var html=new TextDecoder('utf-8',{fatal:true}).decode(bytes),pageDigest=await reportDigest(bytes);
    if(selection!==reportSelection)return;
    var names=reportLinkNames(html),list=document.createDocumentFragment(),read=0;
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
    }
    el('reportPageDigest').textContent=pageDigest;
    el('reportCheckList').replaceChildren(list);
    el('reportCheckDetails').hidden=false;el('reportCheckDetails').open=read!==names.size;
    if(names.size)el('reportTally').textContent=read+' / '+names.size;
    var button=el('reportFolderPreview');
    button.onclick=()=>{if(selection===reportSelection)showReportHtml(html)};
    button.hidden=false;
    if(read!==names.size)status('partial','部分附件需复核');
    else status('ready',names.size?'附件均已读取':'未发现附件链接');
  }catch{
    if(selection===reportSelection)status('error','报告不可读取。请检查文件与 32 MiB 大小限制。');
  }
}
var reportDrop=el('reportDropzone');
if(reportDrop){
  ['dragenter','dragover'].forEach(function(ev){reportDrop.addEventListener(ev,function(e){e.preventDefault();reportDrop.classList.add('dragover')})});
  ['dragleave','drop'].forEach(function(ev){reportDrop.addEventListener(ev,function(e){e.preventDefault();reportDrop.classList.remove('dragover')})});
  reportDrop.addEventListener('drop',function(e){
    var file=e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files[0];
    previewReportFileObject(file);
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
