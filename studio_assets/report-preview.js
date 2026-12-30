function _reportUrl(){
  var path=document.getElementById('report').value.trim();
  if(!path){showToast('请填写诊断报告.html 的绝对路径');return null}
  return '/report?path='+encodeURIComponent(path);
}
function embedReport(){
  var url=_reportUrl();if(!url)return;
  el('reportNotice').hidden=true;
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src=url;f.style.display='block';
}
function openReport(){
  var url=_reportUrl();if(!url)return;
  window.open(url,'_blank','noopener');
}
function loadDemoReport(){
  el('reportNotice').hidden=true;
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src='/demo-report';f.style.display='block';
}
function previewReportFileObject(file){
  if(!file)return;
  if(!/\.html$/i.test(file.name)||file.size>32*1024*1024){showToast('请选择 32 MiB 以内的 HTML 文件');return}
  var reader=new FileReader();
  reader.onload=function(){
    var f=document.getElementById('reportFrame');
    el('reportNotice').hidden=false;
    f.removeAttribute('src');f.srcdoc={{report_prefix}}+reader.result;f.style.display='block';
    showToast('已载入离线报告：'+file.name,'success');
  };
  reader.onerror=function(){showToast('无法读取本机报告文件')};
  reader.readAsText(file,'UTF-8');
}
function previewLocalReport(input){
  previewReportFileObject(input.files&&input.files[0]);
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
