  let modelTimer, modelRevision = 0;
  const modelAvailable = () => current?.desktop && current.token && typeof window.prepareOmol === 'function';
  function resetModel() {
    clearTimeout(modelTimer);
    ++modelRevision;
    $('omolAssist').hidden = true;
    $('omolReview').hidden = $('omolImport').hidden = $('omolDownload').hidden = true;
    $('omolState').replaceChildren();
    delete $('omolState').dataset.busy;
    $('omolFacts').replaceChildren();
    $('omolAccept').checked = false;
    $('omolCheck').disabled = false;
    $('omolConfirm').onclick = null;
  }
  function modelVisible() {
    $('omolAssist').hidden = !modelAvailable();
  }
  async function modelAction(message) {
    if (!modelAvailable()) return;
    clearTimeout(modelTimer);
    const owner = current, version = ++modelRevision;
    $('omolCheck').disabled = true;
    $('omolReview').hidden = $('omolImport').hidden = $('omolDownload').hidden = true;
    const state = $('omolState');
    if (!state.dataset.busy) state.textContent = t('正在核对模型文件…','Checking model file…');
    let reply;
    try { reply = await window.prepareOmol(owner.token,message); }
    catch { reply = {state:'blocked'}; }
    if (current !== owner || version !== modelRevision) return;
    delete state.dataset.busy;
    const ready = reply.state === 'ready';
    const missing = ['missing','failed'].includes(reply.state);
    $('omolImport').hidden = !missing || !reply.offline;
    $('omolDownload').hidden = !missing;
    $('omolCheck').disabled = reply.state === 'busy';
    if (reply.state === 'review') {
      const download = reply.source === 'download';
      $('omolReview').hidden = false;
      $('omolLicense').hidden = !download;
      $('omolAccept').checked = false;
      $('omolConfirm').disabled = download;
      $('omolFacts').replaceChildren();
      const facts = $('omolFacts');
      add(facts,'p',reply.release);
      add(facts,'p',t('许可条款（复制到浏览器阅读） ','License terms (copy into your browser) ')+reply.license);
      add(facts,'code','SHA-256 '+reply.digest);
      state.textContent = (download ? t('从官方发布页下载','Download from the official release') :
        t('从 Downloads 复制文件','Copy from Downloads'))+' · '+reply.size+' B → Downloads/Auto-ConfoNMR/models';
      $('omolConfirm').onclick = e => {
        if (e.isTrusted && !e.currentTarget.disabled && (!download || $('omolAccept').checked))
          modelAction({action:'confirm',key:reply.key,confirmed:true,accepted:download});
      };
    } else if (reply.state === 'busy') {
      state.dataset.busy='1';
      state.textContent = t('正在准备并核验，请保持窗口打开。','Keep this window open during verification. ')+reply.percent+'%';
      modelTimer=setTimeout(()=>modelAction({action:'check'}),700);
    } else {
      state.textContent = ready ? t('模型 SHA-256 已通过。可在 Downloads/Auto-ConfoNMR/models 找到。','SHA-256 verified. See Downloads/Auto-ConfoNMR/models.') :
        reply.state === 'missing' ? t('未找到本机副本。可下载，或按下方说明离线导入。','No local copy. Download or follow the offline instructions.') :
        reply.state === 'invalid' ? t('已有文件损坏或路径不安全。原件已保留，请先核对。','Invalid file or unsafe location. Inspect the preserved original.') :
        reply.state === 'failed' ? t('准备失败。请核对网络、磁盘空间和文件完整性，可改用离线导入。','Check network, disk space and file integrity, or import offline.') :
        t('请重新打开受信的桌面向导。','Reopen the trusted desktop wizard.');
    }
  }
  for (const [id,action] of Object.entries({omolCheck:'check',omolDownload:'download',omolImport:'import',omolCancel:'check'}))
    $(id).onclick = e => { if(e.isTrusted) modelAction({action}); };
  $('omolAccept').onchange = e => { $('omolConfirm').disabled = !e.isTrusted || !$('omolAccept').checked; };
