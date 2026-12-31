  const localButtons = [...$('localAssist').querySelectorAll('[data-local]')];
  const localButton = id => localButtons.find(b=>b.dataset.local===id);
{{source-panel.js}}
  function resetLocal() {
    $('localAssist').hidden=true;
    $('localAssist').open=false;
    $('localSources').hidden=true;
    for(const id of ['sourcePath','sourceHint','sourceCurrent','webAvailability']) $(id).replaceChildren();
    for(const name of ['Host','Options','Installed','Grants','GrantState','Data','Review']) $('local'+name).hidden=true;
    for(const id of ['localStatus','localSummary','localDistro']) $(id).replaceChildren();
    $('localData').querySelector('pre').textContent='';
    for(const el of $('localAssist').querySelectorAll('input')) el.checked=false;
    $('grantSubmit').disabled=$('grantPublish').disabled=false;
    for(const b of localButtons) b.disabled=b.dataset.local==='confirm';
    $('localMode').selectedIndex=0;
    $('localAnalysis').hidden=true;
    for(const el of $('localOptions').querySelectorAll('input,select')) el.disabled=false;
    $('localXtb').disabled=false;
  }
  $('localMode').onchange=()=>{
    const xtb=$('localXtb');
    const mode=$('localMode').value;
    xtb.disabled=!mode.startsWith('sdf-');
    $('localAnalysis').hidden=!mode.endsWith('refine')&&mode!=='quick-upgrade';
    if($('localAnalysis').hidden) for(const el of $('localAnalysis').querySelectorAll('input')) el.checked=false;
    if(xtb.disabled) xtb.checked=false;
  };
  $('localConsent').onchange=()=>localButton('confirm').disabled=!$('localConsent').checked;
  function localPermissions(r){
    const grants=r.window_grants;
    const unknown=!grants&&(current.localGrants||!('window_grants' in r));
    $('localGrantState').hidden=!grants&&!unknown;
    if(!grants&&!unknown)return;
    current.localGrants=grants||{submit:false,publish:false};
    function label(id,zh,en,enabled){
      const node=$(id);
      node.dataset.zh=zh+(unknown?'待核实':enabled?'已授权':'已关闭');
      node.dataset.en=en+(unknown?'unconfirmed':enabled?'enabled':'disabled');
      node.textContent=t(node.dataset.zh,node.dataset.en);
    }
    label('localSubmitState','提交与重试','Submission and retry ',grants?.submit);
    label('localPublishState','报告写入与镜像','Report writing and mirroring ',grants?.publish);
    if(r.state!=='review'){
      $('grantSubmit').checked=!!grants?.submit;
      $('grantPublish').checked=!!grants?.publish;
    }
    if(!grants?.submit)$('runConfirm').checked=false;
    renderTasks();
  }
  function localResult(r){
    const review=r.state==='review', d=r.details || r, box=$('localSummary');
    localPermissions(r);
    $('grantSubmit').disabled=$('grantPublish').disabled=review&&r.action==='authorize';
    const mb=n=> (n/1048576).toFixed(1)+' MiB';
    const facts=(label,value)=>{
      const card=add(box,'div','');
      add(card,'b',label);
      add(card,'span',value);
    };
    box.replaceChildren();
    $('localReview').hidden=!review;
    for(const el of $('localOptions').querySelectorAll('input,select'))
      el.disabled=review||(el.id==='localXtb'&&!$('localMode').value.startsWith('sdf-'));
    $('localConsent').checked=false;
    current.localKey=review?r.key:null;
    const reactivating=r.action==='install'&&d.action==='reactivate';
    const prompts={
      sources:d.choice==='reload'
        ? t('已核对本次修改。仅在此窗口采用新来源，不开始安装。','Use these changes in this window. Do not install anything.')
        : t('确认保存所示来源。本步骤不下载或安装。','Save the reviewed sources. No download or installation.'),
      ensemble:t('核对候选和文件摘要，仅为本次会话登记已有构象来源。','Review candidates and digest. Register this source for this session only.'),
      prepare:t('仅进行所选 Windows 操作。新装可能下载 Ubuntu、申请系统权限并要求重启。已有实例可能启动。','Only the selected Windows step. Setup may download Ubuntu, request elevation or require a restart. Existing guests may start.'),
      stage:t('在所选目标解压并核验本地缓存，不启动作业。','Stage and verify the local kit on this target. No jobs.'),
      install:reactivating
        ?t('我已核对版本、组件和许可，同意重新激活保留的版本。提交与报告写入权限保持关闭。','I reviewed the version, components and terms. Reactivate this retained version with submission and report writing off.')
        :t('我已查看组件和许可，允许按清单安装、修复或切换私有版本，保留旧版本。','I reviewed the terms and approve this private version. Keep old versions.'),
      license:t('我拥有使用许可，允许核验并在需要时导入 ORCA 原包，执行四进程通信检查。','I am licensed to use ORCA. Verify or import the package and test four MPI ranks.'),
      configure:t('创建私有目录，保存个人站点，仅在无台账时初始化 v3。不提交作业。','Save the private site. Initialize v3 only when absent. No submission.'),
      water:t('仅运行一次水分子自检，按 1、2、4 进程进行。','Run only the water test at 1, 2 and 4 ranks.'),
      authorize:t('按下列设置更新当前窗口权限。任务操作需另行确认。','Update the displayed permissions for this window. Confirm each task separately.'),
      uninstall:t('仅移除当前激活登记，保留版本、缓存、工程、报告、台账、原包、许可和发行版。','Remove activation only. Keep versions, cache, projects, reports, ledger, archives, licenses and distributions.'),
      rollback:t('切换至已复检的旧版本，保留新版本及所有数据。','Activate the verified previous version. Keep all data.')
    };
    const labels={sources:r.accepted?t('来源已更新，安装前请重新检查本机。','Sources updated. Check the host again before installing.'):t('来源检查','Source review'),
      blocked:t('操作已暂停','Setup paused'),
      model:t('仅使用桌面组件，不安装计算工具','Desktop only. No compute tools installed.'),
      inspect:t('建模可用 · 计算待实测','Model ready · Compute unverified'),review:t('等待确认','Awaiting confirmation'),
      stopped:t('本窗口已停止提交、重试、报告写入和镜像。已有作业未取消，可按原权限查询或取消。请核对在途请求，勿重发。',
        'Submission, retry, report writing and mirroring are off in this window. Existing jobs remain. Check or cancel them with prior access. Verify pending requests before any retry.'),
      configured:t('已配置 · 计算待实测','Configured · Computation unverified'),unverified:t('已核验组件，仍需诊断','Components checked. Diagnose next.'),
      verified_water_only:t('仅水分子自检通过','Water test only passed'),rollback:t('已回退，请重新核对版本','Rolled back. Recheck versions.'),
      uninstall:t('已卸载激活登记，数据保留','Activation removed. Data kept.')};
    const blocked=r.state==='blocked'||r.host?.state==='blocked';
    const next=r.reactivated
      ?t('已重新激活。请重开已保存站点或诊断并预览站点。需要写入时请另行授权。','Reactivated. Recheck the saved site or diagnose and preview a site. Authorize writes separately.')
      :r.state==='confirm'&&t('点击“检查本机”复核下一步。','Click Check host to review the next step.');
    const extra=sourceIssue(r.code||r.host?.code);
    const step=code=>({
      restart:t('重启时间由你决定。重启后重新打开向导检查本机。','Restart Windows when ready. Reopen the wizard and check the host afterwards.'),
      register:t('将注册独立 Ubuntu 26.04 并创建普通用户。','Register a separate Ubuntu 26.04 distribution with a standard user.'),
      initialize:t('确认启动新实例以核实普通用户。','Confirm startup of the new instance to verify its standard user.'),
      system:t('启用 WSL 需要系统授权，可能要重启。','Enabling WSL requires elevation and may require a restart.'),
      empty:t('WSL 已安装，可另装独立 Ubuntu 26.04。','WSL is installed. You can add a separate Ubuntu 26.04 distribution.'),
      select:t('请选择可核实的 Ubuntu WSL2 实例。','Select a verified Ubuntu WSL2 instance.')
    })[code];
    $('localStatus').textContent=[labels[r.state]||r.state,r.code,extra||step(r.code||r.host?.code)||r.reason||r.host?.reason,next].filter(Boolean).join(' · ');
    $('localStatus').className=blocked?'error':'notice';
    $('localWhat').textContent=prompts[r.action]||'';
    current.localAction=review?r.action:null;
    if(r.host)current.webDownload=r.host.host?.web_download;
    if(r.sources){
      current.sourceView={...r.sources,suggested:r.suggested_channel};
      renderSources(current.sourceView);
      if(r.state==='sources'||!r.sources.valid||r.sources.changed||extra)$('localSources').hidden=false;
    }
    if(blocked&&extra&&current.sourceView)$('localSources').hidden=false;
    if(r.accepted||(blocked&&!r.host)){
      $('localDistro').replaceChildren();
      $('localHost').hidden=true;
      if(r.accepted)$('localOptions').hidden=true;
    }
    if(r.action==='sources'){
      facts(t('当前','Current'),sourceSummary(d.before));
      facts(t('变更后','Proposed'),sourceSummary(d.after));
      facts(t('配置文件','Configuration file'),d.after.path);
    }
    if(d.sources&&review)facts(t('获取方式','Selected sources'),sourceSummary(d.sources));
    if(d.preferred_budget)budgetComparison(d.preferred_budget,facts);
    if(r.host){
      const sel=$('localDistro');
      sel.replaceChildren();
      if(['select','confirm'].includes(r.host.state)){
        for(const opt of r.host.options||[]) {
          if(opt.name!=='new') sel.add(new Option(opt.name+' · WSL '+opt.version,opt.name));
        }
        if(r.host.can_install&&!r.host.options.some(opt=>opt.name==='new'))
          sel.add(new Option(t('独立 Ubuntu 26.04','Separate Ubuntu 26.04'),'new'));
        if(r.host.pending==='registering') sel.selectedIndex=-1;
      }
      $('localHost').hidden=!sel.length;
      $('localOptions').hidden=r.host.state!=='ready'||!r.kit;
      if(!r.kit) facts(t('计算包','Compute kit'),t('请使用含 compute.tar.gz 的离线包','Open a kit containing compute.tar.gz'));
    }
    if(r.state==='ready'||r.state==='confirm'||r.state==='restart'){
      $('localOptions').hidden=r.state!=='ready';
      $('localHost').hidden=true;
      $('localInstalled').hidden=$('localGrants').hidden=true;
    }
    if(r.mode && ['unverified','configured'].includes(r.state)){
      localButton('ensemble').hidden=!r.mode.startsWith('xyz-');
      $('localInstalled').hidden=false;
      $('localRefine').hidden=localButton('water').hidden=!r.mode.endsWith('refine');
      $('localGrants').hidden=!r.mounted;
    }
    if(['rollback','uninstall','history'].includes(r.state)) $('localInstalled').hidden=$('localGrants').hidden=true;
    if(d.file) facts(d.file,d.candidates.join(' · ')+' · '+d.sha256);
    if(d.distro) facts('WSL',d.distro+' · '+(step(d.step)||d.reason));
    if(d.target) facts(t('目标','Target'),d.target.distro||d.target);
    if(d.destination) facts(t('位置','Location'),d.destination.distro||d.destination);
    if(d.mode) facts(t('模式','Mode'),d.mode);
    if(d.needs_ensemble) facts(t('构象来源','Conformer source'),
      t('选择本机原目录中已完成快筛的 job.json，或完整 GFN2 JSON。确认后在私有目录保存转换结果。建项需配套 SDF，不重复采样。','Choose job.json in the original native quick project or a complete GFN2 JSON. Confirm to save converted data privately. Supply matching SDF files. No resampling.'));
    if(d.source) facts(t('来源','Source'),d.source);
    if(d.download_bytes!==undefined) facts(t('下载量','Download'),mb(d.download_bytes));
    if(d.cache_bytes) facts(t('原包缓存上限','Archive cache allowance'),mb(d.cache_bytes));
    if(d.reuse?.length) facts(t('已登记，复检后复用','Registered, recheck before reuse'),d.reuse.join(' · '));
    if(d.missing?.length) facts(t('待准备或从缓存核验','Prepare or verify in cache'),d.missing.join(' · '));
    if(d.user_supplied?.length) facts(t('另行确认已有许可或自备','Licensed installation or user import'),d.user_supplied.join(' · '));
    if(d.templates?.length) facts(t('所需模板','Required templates'),d.templates.join(' · '));
    const operations={
      install:t('安装新版本','Install a new version'),update:t('升级','Upgrade'),
      repair:t('修复','Repair'),reuse:t('复检当前版本','Recheck active version'),
      reactivate:t('重新激活保留的版本','Reactivate retained version'),
      rollback:t('回退','Roll back'),uninstall:t('移除激活登记','Remove registration')
    };
    const op=d.operation||d.action;
    if(op) facts(t('操作','Operation'),operations[op]||op);
    if(d.active?.version||r.reactivated) facts(t('当前版本','Active version'),r.reactivated||d.active.version);
    if(d.previous?.version) facts(d.operation==='rollback'?t('回退至','Roll back to'):t('切换前版本','Before switching'),d.previous.version);
    if(d.removed) facts(t('上次移除的登记','Last registration removed'),d.removed.record.version);
    if(d.resume_from&&!reactivating) facts(t('继续使用已核验副本','Resume from checked copy'),'version-'+d.resume_from);
    if(d.delete_user_files===false) facts(t('保留','Keep'),d.keep.join(' · '));
    if(d.components) facts(t('组件','Components'),d.components.join(' · '));
    if(d.terms) facts(t('许可与用途','Terms and uses'),d.terms.join(' · '));
    if(d.bytes) facts(t('本地包','Local archive'),mb(d.bytes));
    if(d.expanded||d.peak_extra_bytes) facts(t('额外空间','Extra space'),mb(d.expanded||d.peak_extra_bytes));
    if(d.accepted) facts('ORCA · MPI '+d.mpi,d.accepted);
    if(d.site) facts(t('站点','Site'),d.site.id||d.site);
    if(d.site?.work_root) facts(t('工作区','Work area'),d.site.work_root);
    if(d.site?.scratch_root||d.scratch) facts(t('临时目录','Scratch'),d.site?.scratch_root||d.scratch);
    if(d.output) facts(t('输出','Output'),d.output);
    if(d.pool) facts(t('台账','Ledger'),d.pool.state+' · '+d.pool.active+t(' 活动',' active'));
    if(d.request) facts(t('每组预算','Group budget'),d.request.cores+' CPU · '+mb(d.request.memory_bytes)+' · ×'+d.request.concurrent);
    if(d.limits) facts(t('系统保留','Reserve'),mb(d.limits.reserve_bytes));
    for(const v of [...Object.values(d.volumes||{}),...Object.values(d.host_volumes?.volumes||{})])
      facts(t('所需 / 可用','Required / free'),mb(v.required_bytes)+' / '+mb(v.free_bytes));
    if(r.action==='water') facts(d.host.distro||d.host,d.orca+' · '+mb(d.memory_bytes)+' · '+d.timeout_seconds+t(' 秒 / 档',' s per run'));
    if(review&&d.grants){
      const choice=enabled=>enabled?t('允许','Allow'):t('关闭','Off');
      facts(t('确认后 · 提交与重试','After confirmation · Submission and retry'),choice(d.grants.submit));
      facts(t('确认后 · 报告写入与镜像','After confirmation · Report writing and mirroring'),choice(d.grants.publish));
    }
    const probe=d.probe||d.diagnosis;
    if(probe){
      facts(probe.status,probe.checked);
      const fixes={directory:t('检查目录权限和空间后复检','Check permissions and space'),
        refine:t('复核 ORCA 与配套 MPI，仍可快筛','Review ORCA and MPI. Sampling remains available.'),
        kit:t('核对离线包，按当前模式修复并复检','Check the offline kit, repair this mode and recheck')};
      for(const [k,v] of Object.entries(probe.items)) facts(k,v==='ok'?t('可用','Available'):
        [v,probe.task,fixes[probe.remedies?.[k]]].join(' · '));
      if(probe.task.startsWith('quick')) facts('ORCA · MPI',t('不涉及','Not required'));
    }
    $('localData').hidden=false;
    const {key,...safe}=d;
    $('localData').querySelector('pre').textContent=json(safe);
  }
  $('localDistro').onchange=()=>localButton('prepare').disabled=!$('localDistro').value;
  for(const button of localButtons) button.onclick=async()=>{
    const owner=current;
    const choice=button.dataset.choice||(button.dataset.local==='cancel'&&owner?.localAction==='sources'?'status':null);
    const action=choice?'sources':button.dataset.local;
    if(!owner?.token||(owner.localBusy&&!owner.localBusy.refreshing)||
       ((owner.localBusy||owner.busy)&&action!=='stop')) return;
    const operation=owner.localBusy={};
    for(const el of $('localOptions').querySelectorAll('input,select')) el.disabled=true;
    for(const b of localButtons) b.disabled=true;
    $('localStatus').textContent=t('正在处理，请勿重复操作…','Working. Do not repeat this step…');
    const waiting=setTimeout(()=>{
      if(owner===current&&owner.localBusy===operation&&owner.localAction==='prepare')
        $('localStatus').textContent=t('Windows 仍在处理，进度未知。请勿重复安装，返回后先检查本机，再选择其他渠道。',
          'Windows is still working. Progress is unknown. Do not retry. Check the host before switching channels.');
    },15000);
    try{
      const result=await window.localSetup(owner.token,{action,choice,key:owner.localKey,confirmed:action==='confirm'&&$('localConsent').checked,
        distro:$('localDistro').value,mode:$('localMode').value,xtb:$('localXtb').checked,
        modules:Object.fromEntries([...$('localAnalysis').querySelectorAll('input:checked')].map(el=>[el.dataset.module,true])),
        submit:$('grantSubmit').checked,publish:$('grantPublish').checked});
      if(owner!==current) return;
      localResult(result);
      if(choice==='later')$('localSources').hidden=true;
      if(result.action==='sources')$('localReview').scrollIntoView({block:'nearest'});
      if(result.mounted){
        // Relinquish grants even while the site catalogue is unavailable.
        operation.refreshing=true;
        localButton('stop').disabled=false;
        $('site').replaceChildren();
        display(null);
        await refreshEnvironment();
        if(owner===current) await loadSites(owner);
      }
    }catch{
      if(owner===current&&owner.localBusy===operation)
        localResult({state:'blocked',reason:t('结果未知，请关闭本窗口并重开核对原记录，勿重复提交。',
          'Unknown result. Close this window and reopen it to check the original records. Do not resubmit.')});
    }finally{
      clearTimeout(waiting);
      if(owner===current&&owner.localBusy===operation){
        owner.localBusy=null;
        for(const b of localButtons)
          b.disabled=b.dataset.local==='confirm'||(b.dataset.local==='prepare'&&!$('localDistro').value)
            ||(b.dataset.choice==='web'&&owner.webDownload!==true);
      }
    }
  };
