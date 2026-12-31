{{model-setup.js}}
  function clearSession() {
    resetModel();
    resetLocal();
    current = {token:null};
    $('controls').disabled = true;
    $('openTasks').disabled = true;
    $('environment').hidden = true;
    for (const id of ['site','checks','limits','inventory','journey','platform','recommendation','nextStep'])
      $(id).replaceChildren();
    $('ensembleOptions').hidden = true;
    $('ensemble').length = 1;
    $('task').value = 'quick';
    $('task').disabled = false;
    $('xyzTask').hidden = true;
    for (const id of ['bundle','projectId','cores','memory','maxcore','concurrent']) $(id).value = '';
    display(null);
  }
  function renderJourney() {
    if (!current?.token) return;
    const journey = $('journey'), record = current.record, view = tasks?.view;
    const ready = !!current.sites?.length, enabled = current.environment?.tasks !== false;
    const stages = [
      [t('环境准备','Setup'),ready ? t('已登记','Registered') : t('可跳过','Optional'),ready],
      [t('站点复检','Site check'),current.check === 'ready' ? t('已通过','Passed') :
        current.check ? t('待核实','Review required') : t('未检查','Unchecked'),current.check === 'ready'],
      [t('试算','Trial'),t('需单独授权','Separate approval')],
      [t('工程快照','Snapshot'),record?.project_id ? t('已核对','Confirmed') :
        record?.review_id ? t('待确认','Awaiting review') : t('待建项','Pending'),!!record?.project_id],
      [t('提交','Submission'),view?.receipt ? t('只读回执','Read-only receipt') : view && !tasks.offline ? t('已受理','Recorded') :
        tasks?.requested || tasks?.offline ? t('待核实','Unconfirmed') :
        enabled ? t('未提交','No submission here') : t('未开放','Disabled')],
      [t('报告','Reports'),view?.delivery?.local ? t('有本地版本','Local copy') :
        enabled ? t('待核对','Check history') : t('未开放','Disabled')]
    ];
    journey.replaceChildren();
    for (const [title,detail,done] of stages) {
      const li = add(journey,'li','');
      add(li,'b',title);
      add(li,'span',detail);
      if (done) li.className = 'done';
    }
  }
  function renderEnvironment() {
    if (!current?.token) return;
    const env = current.environment;
    const ready = !!current.sites?.length;
    const reviewOnly = !!env && !env.projects;
    $('heading').textContent = reviewOnly ? t('环境管理','Environments') : t('建项确认','Review your project');
    document.title = 'Auto-ConfoNMR · ' + $('heading').textContent;
    $('subheading').textContent = reviewOnly ?
      (modelAvailable() ? t('先检查环境，按需准备模型。建项与提交另行确认。','Check the environment and optionally prepare a model. Projects and submissions need separate confirmation.') :
      t('只读检查。不会安装软件、建项或提交作业。','Read-only review. No software installation, project creation or job submission.')) :
      t('仅创建工程快照，不预留资源，不提交作业。','Create a frozen snapshot. No resource reservation or job submission.');
    $('jobsHelp').hidden = reviewOnly;
    const remote = env?.target === 'pbs';
    modelVisible();
    $('localAssist').hidden = remote || !current.desktop || typeof window.localSetup !== 'function';
    const statusLabels = {available:t('可用','Available'),review:t('待复核','Review'),
      missing:t('缺失','Missing'),incompatible:t('不兼容','Incompatible')};
    const titles = {
      model:t('建模与便携导出','Model and export'), desktop:t('桌面应用','Desktop app'),
      installation:t('已安装版本','Installed version'), profile:t('个人站点配置','Personal site profile'),
      tool:t('常用目录中的工具','Tools in common folders'), wsl:t('WSL 发行版','WSL distribution'),
      site:t('已登记站点','Registered site')
    };
    const places = {local_bin:'~/.local/bin',bin:'~/bin',opt:'~/opt/orca',orca:'~/orca'};
    const platform = {windows:'Windows',ubuntu:'Linux',other:t('其他平台','Other platform')};
    $('platform').textContent = platform[env?.platform] || '';
    $('environment').hidden = false;
    $('refreshEnvironment').hidden = !current.desktop;
    $('refreshEnvironment').disabled = false;
    $('recommendation').textContent = remote
      ? t('远程 PBS · 跳过本机工具。在集群上核对便携包和配额。此处不启动连接或提交。',
          'Remote PBS · Skip local tools. Check the ZIP and quota on your cluster. No connection or submission here.')
      : env?.platform === 'windows'
      ? t('本机计算建议使用已登记的 WSL 2。这里只读取当前用户的登记信息，不启动发行版。',
          'For local work, choose a registered WSL 2 site. This review reads your registrations without starting distributions.')
      : t('请选择已登记的计算站点。检查记录不会运行新发现的工具。','Choose a registered site. Reviewing records never launches discovered tools.');
    const box = $('inventory');
    box.replaceChildren();
    const catalog = (current.sites || []).map(site=>({kind:'site',name:site.id,state:'review'}));
    for (const item of [...catalog,...(env?.rows || [])]) {
      const row = add(box,'div','');
      const title = add(row,'span',titles[item.kind]);
      add(title,'small',[item.name,places[item.location]].filter(Boolean).join(' · '));
      add(row,'strong',statusLabels[item.state] || statusLabels.review).className = 'inventory-' + item.state;
    }
    $('nextStep').textContent = ready
      ? t('如有多个版本，请在下方选择已登记的站点并复检。发现的副本不会替换站点，切换站点不修改便携包。',
          'Choose a registered site below and check it. Discovered copies never replace a site. Switching keeps the ZIP intact.')
      : t('未确认计算位置。可返回工作台导出 ZIP。由桌面宿主登记目标后重新打开此页，复检只读取登记信息。',
          'No confirmed compute site. Return to Studio to export a ZIP. Reopen after the host registers a site. Rechecking only reads registration records.');
    renderJourney();
  }
  async function refreshEnvironment() {
    const owner = current;
    if (!owner?.token || !owner.desktop || owner.busy) return;
    $('refreshEnvironment').disabled = true;
    await send('environment',null,env => {
      owner.environment = env;
      renderEnvironment();
      $('openTasks').parentElement.hidden = !env.tasks;
      $('openTasks').disabled = !env.tasks;
      if (!env.projects) status('没有已登记的站点。','No registered sites.',true);
      else status('已读取环境记录。','Environment records reviewed.');
    });
    if (owner === current) {
      if (!owner.environment) {
        renderEnvironment();
        status('暂时无法读取，请重新检查。','Environment unavailable. Check again.',true);
      }
      $('refreshEnvironment').disabled = false;
    }
  }
  $('refreshEnvironment').onclick = async () => {
    const owner = current;
    await refreshEnvironment();
    if (owner === current && owner.environment?.projects && !owner.sites) await loadSites(owner);
  };
  window.openProjectWizard = async (token,desktop=false) => {
    clearSession();
    if (!/^[a-f0-9]{64}$/.test(token)) return failure(403,{});
    const owner = current;
    owner.token = token;
    owner.desktop = desktop;
    $('controls').hidden = desktop;
    $('openTasks').parentElement.hidden = desktop;
    if (desktop) {
      await refreshEnvironment();
      if (current !== owner || !owner.environment?.projects) return;
    }
    await loadSites(owner);
  };
  async function loadSites(owner) {
    await send('sites',null,({sites,preference,preference_invalid}) => {
      owner.sites = sites;
      $('controls').hidden = !sites.length;
      $('openTasks').parentElement.hidden = owner.environment?.tasks === false;
      $('openTasks').disabled = owner.environment?.tasks === false;
      $('site').append(new Option('—',''));
      for (const site of sites) $('site').append(new Option(site.id + ' · ' + site.backend,site.id));
      if (preference && sites.some(site => site.id === preference.site)) {
        $('site').value = preference.site;
        siteDefaults(preference.request);
      } else siteDefaults();
      renderEnvironment();
      if (!sites.length) status('没有已登记的站点。','No registered sites.',true);
      else if (preference_invalid) status('已保存的偏好已失效，请重新选择或清除。','Saved preference unavailable. Choose again or clear it.',true);
      else status('已连接本机会话。','Local session connected.');
    });
  }
  window.addEventListener('pagehide',clearSession);
