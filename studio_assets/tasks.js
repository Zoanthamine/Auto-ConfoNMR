  let tasks;
  function dismissRunAction() {
    $('runAction').close();
    $('runActionScope').textContent = '';
    $('runProceed').onclick = null;
  }
  $('runBack').onclick = $('runAction').oncancel = dismissRunAction;
  function confirmTask(button,scope,work) {
    if (!current.desktop) {
      if (confirm(scope)) runRequest(work);
      return;
    }
    // The desktop driver dismisses native browser dialogs. Bind a single
    // explicit choice to this exact detail response and discard it on redraw.
    const panel = tasks, view = panel.view;
    if ($('runAction').open || panel.busy) return;
    $('runActionScope').textContent = scope + '\n' + t('原请求号','Original request ID') + ' ' + view.key;
    $('runProceed').onclick = () => {
      if (!$('runAction').open) return;
      dismissRunAction();
      if (tasks === panel && panel.view === view && button.isConnected && !button.disabled) runRequest(work);
    };
    $('runAction').showModal();
  }
  function resetTasks() {
    dismissRunAction();
    clearTimeout(tasks?.timer);
    tasks = null;
    $('openTasks').disabled = !current?.token || current.environment?.tasks === false;
    $('tasks').hidden = $('tasks').disabled = true;
    $('runSubmission').hidden = true;
    $('runConfirm').checked = false;
    $('runSearch').value = '';
    $('runPendingOnly').checked = false;
    $('submitRun').disabled = true;
    renderDelivery(null);
    for (const id of ['runProject','runList','runRequestKey','runState','runId','runConfirmed','runSummary','batches','attempts','runEvents','runStatus'])
      $(id).replaceChildren();
  }
  function runMessage(zh,en,error=false) {
    tasks.message = [zh,en];
    $('runStatus').className = error ? 'error' : 'notice';
    $('runStatus').textContent = t(zh,en);
  }
  function blockedReason(reason) {
    const labels = {
      checking:t('操作待核实','Awaiting confirmation'), offline:t('请先重新查询','Refresh status first'),
      finished:t('尝试已结束','Attempt has ended'), read_only:t('只读权限','Read-only access'),
      not_retryable:t('当前记录不可重试','Retry unavailable for this attempt'),
      individual_only:t('仅可按候选操作','Individual attempts only')
    };
    return labels[reason] || t('请先核实状态','Check status first');
  }
  function renderBatches(view) {
    const box = $('batches');
    box.replaceChildren();
    const state = {recorded:t('已受理','Recorded'), unconfirmed:t('待核实','Unconfirmed'),
      unsent:t('未发送','Unsent'),rejected:t('已拒绝','Rejected')};
    for (const batch of view?.batches || []) {
      const line = add(box,'div','');
      line.className = 'batch';
      add(line,'strong',[t('批次','Batch'),batch.id,state[batch.status]].filter(Boolean).join(' · '));
      if (batch.scope === 'batch') {
        add(line,'p',t('整批取消将影响','Batch cancellation affects') + ' · ' +
          (batch.candidates.join(' / ') || t('候选范围未核实','Unknown candidate scope'))).className='warning';
      } else {
        add(line,'p',t('候选','Candidates') + ' · ' + batch.candidates.join(' / '));
      }
      for (const row of batch.attempts || []) {
        add(line,'code',[row.candidate,row.attempt_id,row.state].join(' · '));
      }
      add(line,'small',blockedReason(batch.cancel?.reason)).className = 'muted';
    }
  }
  function attemptLabel(row) {
    if (row.uncertain) return t('状态未知','Unknown');
    if (row.cancelling) return t('取消中，等待退出证据','Cancelling, awaiting exit evidence');
    if (row.verified) return t('核验通过','Verified');
    if (row.reason === 'invalid_evidence') return t('证据核验失败','Invalid evidence');
    if (row.reason === 'verification_unavailable') return t('暂时无法核验','Verification unavailable');
    return ({
      queued:t('排队中','Queued'), reserved:t('资源已预留','Reserved'),
      registered:t('已登记','Registered'), permitted:t('启动中','Starting'),
      consumed:t('运行中','Running'), verifying:t('核验中','Verifying'),
      failed:t('失败','Failed'), cancelled:t('已取消','Cancelled')
    })[row.outcome || row.state] || row.state;
  }
  function stageLabel(value) {
    if (!english || !value) return value;
    const labels = {
      '频率':'Frequency', 'ORCA单点':'ORCA single point', 'CREST GFN-FF搜索':'CREST GFN-FF search',
      'CREST GFN2搜索':'CREST GFN2 search', 'CREST 池 GFN2 精修':'GFN2 refinement of CREST pool',
      'OpenConf 池 GFN2 精修':'GFN2 refinement of OpenConf pool', 'GFN2聚类':'GFN2 clustering',
      'J耦合':'J coupling', 'CH2 DU4耦合':'CH2 DU4 coupling', 'J分支屏蔽':'J branch shielding',
      '阶段切换':'Stage transition'
    };
    return value.split(' / ').map(s => labels[s] || s.replace('DFT优化','DFT optimization ').trim()).join(' / ');
  }
  function attempt(row,expanded) {
    const view = tasks.view;
    const box = add($('attempts'),'div','');
    box.className = 'attempt';
    box.dataset.candidate = row.candidate;
    const title = add(box,'div','');
    title.className = 'row';
    add(title,'strong',row.candidate + ' · ' + attemptLabel(row));
    const connection = {pending:t('待连接','Pending'), connected:t('已连接','Connected'),
      closed:t('已结束','Closed'), stale:t('心跳过期','Stale heartbeat'), unknown:t('未知','Unknown')};
    add(title,'span',t('连接','Connection') + ' · ' + connection[row.connection]).className = 'muted';
    add(box,'code',t('尝试','Attempt') + ' ' + row.attempt_id + ' · v' + row.version);
    add(box,'p',[stageLabel(row.stage), t('软件启动 / 结束','Tool starts / finishes') + ' · ' +
      row.started + ' / ' + row.finished].filter(Boolean).join(' · '));
    if (row.reason === 'nonzero_exit') add(box,'p',t('程序异常退出','Nonzero exit') + ' · ' + row.reason).className = 'warning';
    if (row.uncertain) add(box,'p',t('退出证据不足，继续保留额度。','Unconfirmed exit. Capacity remains reserved.')).className = 'warning';
    if (row.coverage) {
      const c = row.coverage;
      const details = add(box,'details','');
      details.dataset.attempt = row.attempt_id;
      details.open = expanded.has(row.attempt_id);
      add(details,'summary',t('采样构象','Sampled frames') + ' · ' + c.ensemble_total +
        (c.dft_selected ? t('，入选 DFT ',' · DFT selected ') + c.dft_selected : t(' · GFN2 快筛',' · GFN2 screen')));
      const stages = {
        energy_window:t('能量窗','Energy window'), selection:t('DFT 选帧','DFT selection'),
        optimization:t('优化','Optimization'), dft_dedup:t('DFT 去重','DFT deduplication'),
        sp_gate:t('单点能筛选','Single-point energy filter'), positive_frequency:t('频率合格','Passed frequency check'),
        property_selection:t('性质计算选帧','Property selection')
      };
      for (const [key,label] of Object.entries(stages)) {
        const count = c.stages[key];
        if (count) add(details,'p',label + ' · ' + count.entering + ' → ' + count.retained);
      }
      if (c.dft_selected) add(details,'p',t('性质选帧覆盖率（按频率合格构象的玻尔兹曼权重计算）',
        'Selected share of Boltzmann weight within frequency-qualified frames') +
        ' · ' + (c.coverage_within_computed_ensemble * 100).toFixed(2) + '%');
    }
    const actions = view.actions?.attempts?.[row.attempt_id];
    const unavailable = [];
    function action(name,label) {
      const btn = add(box,'button',label);
      btn.dataset.action = name;
      const stopped = name === 'retry' && current.localGrants?.submit === false;
      btn.disabled = stopped || tasks.offline || actions?.[name]?.enabled !== true;
      if (btn.disabled) {
        btn.title = blockedReason(tasks.offline ? 'offline' : stopped ? 'read_only' : actions?.[name]?.reason);
        unavailable.push(label + ' · ' + btn.title);
      }
      btn.onclick = () => {
        if (btn.disabled || tasks?.view !== view) return;
        const body = {candidate:row.candidate, attempt_id:row.attempt_id, version:row.version, confirm:true};
        confirmTask(btn,label + ' · ' + row.candidate + ' · ' + row.attempt_id + '?',
          async get => applyView(await get('/' + view.run_id + '/' + name,body)));
      };
    }
    action('cancel',t('取消此尝试','Cancel attempt'));
    box.append(' ');
    action('retry',t('仅重试此候选','Retry this candidate'));
    if (unavailable.length) add(box,'p',unavailable.join(' / ')).className = 'muted';
  }
{{report_summary}}
  function renderDelivery(view) {
    const root = $('deliveryState'), choice = $('reportSample');
    const sample = choice.value;
    choice.onchange = null;
    root.replaceChildren();
    choice.replaceChildren();
    $('delivery').hidden = !view;
    $('publish').textContent = t('发布报告','Publish report');
    $('transfer').hidden = $('transfer').disabled = true;
    $('publish').disabled = $('prediction').disabled = $('openReport').disabled = choice.disabled = true;
    if (!view) {
      $('prediction').checked = false;
      return;
    }
    const d = view.delivery;
    if (!view.peaks) $('prediction').checked = true;
    if (view.assessment !== 'succeeded') {
      add(root,'p',t('全部候选核验通过后才能发布。','All candidates must be verified before publication.')).className = 'muted';
      return;
    }
    if (!d || d.state === 'unavailable') {
      add(root,'p',t('无法核对交付状态，请检查站点与版本。','Cannot verify delivery. Check site and version.')).className = 'warning';
      return;
    }
    const state = {
      pending:t('待发布','Unpublished'), published:t('已发布','Published'),
      transfer_required:t('待同步到本机','Local transfer required'), verified:t('本机镜像已核验','Local mirror verified')
    };
    add(root,'strong',state[d.state]);
    if (d.source) add(root,'code',t('发布版本','Published version') + ' · ' + d.source);
    if (d.remote && d.local) add(root,'code',t('本机版本','Local version') + ' · ' + d.local);
    const deliveryAllowed = d.enabled && current.localGrants?.publish !== false;
    if (!deliveryAllowed) add(root,'p',t('此宿主未开放发布与镜像传输。','Publication disabled on this host. Transfers disabled.')).className = 'muted';
    if (!view.peaks) add(root,'p',t('未提供实验峰，只能发布预测结果。','No experimental peaks. Prediction only.')).className = 'muted';
    const existing = /^release_[0-9a-f]{32}$/.test(d.source);
    if (existing) $('publish').textContent = t('重新发布','Republish');
    const writable = deliveryAllowed && !tasks.offline && view.actions?.publish?.enabled === true;
    $('publish').disabled = !writable || !(existing || (d.state === 'pending' && d.source === null));
    $('prediction').disabled = $('publish').disabled || !view.peaks;
    if (d.remote) {
      $('transfer').hidden = false;
      $('transfer').textContent = d.state === 'verified' ? t('重新传输','Transfer again') : t('传输镜像','Transfer mirror');
      $('transfer').disabled = !writable || view.actions?.transfer?.enabled !== true || !existing || !/^[0-9a-f]{32}$/.test(d.transfer_id);
    }
    if (existing) add(root,'p',t('重新发布或传输镜像均不重跑计算。','Republishing or transferring a mirror does not repeat calculations.')).className = 'muted';
    for (const name of d.samples) add(choice,'option',name).value = name;
    if (d.samples.includes(sample)) choice.value = sample;
    if (d.local && d.samples.length) {
      const summary = add(root,'p','');
      summary.id = 'localReportSummary';
      summary.setAttribute('aria-live','polite');
      choice.onchange = () => {
        const info = d.sample_contexts?.find(row => row.sample === choice.value && row.version === d.local);
        const label = tasks.offline ? t('上次核验的本机报告','Last verified local report') : t('本机报告','Local report');
        summary.textContent = label + ' / ' + reportSummary(info || {sample:choice.value,version:d.local});
      };
      choice.onchange();
    }
    $('openReport').disabled = choice.disabled = tasks.disconnected || view.actions?.open?.enabled !== true ||
      !d.local || !d.samples.length;
    if ($('openReport').disabled) add(root,'p',t('查看报告需要可核验的本地版本和有效会话。',
      'Opening a report requires a verified local copy and a live session.')).className = 'muted';
  }
  $('publish').onclick = () => {
    if ($('publish').disabled) return;
    const {run_id,peaks,delivery} = tasks.view;
    const prediction = !peaks || $('prediction').checked;
    const mode = prediction ? t('仅预测','Prediction only') : t('含实验对照','With experimental comparison');
    const previous = delivery.source || t('尚无已发布版本','No published version yet');
    const body = {confirm:true,prediction,expected_version:delivery.source};
    confirmTask($('publish'),$('publish').textContent + ' · ' + mode + '?\n' + run_id + '\n' + previous,
      async get => applyView(await get('/' + run_id + '/publish',body)));
  };
  $('transfer').onclick = () => {
    if ($('transfer').disabled) return;
    const {run_id,delivery} = tasks.view;
    const body = {confirm:true,expected_version:delivery.source};
    confirmTask($('transfer'),$('transfer').textContent + '?\n' + run_id + '\n' + delivery.source,
      async get => applyView(await get('/' + delivery.transfer_id + '/transfer',body,'reports')));
  };
  $('openReport').onclick = () => {
    if ($('openReport').disabled) return;
    const panel = tasks, {run_id,delivery} = panel.view;
    const body = {confirm:true,sample:$('reportSample').value,expected_version:delivery.local};
    // Detach before navigation. Never put a bearer in a URL, message or storage.
    const url = location.origin + '/viewer';
    const popup = window.open('about:blank','_blank');
    if (!popup) return runMessage('请允许打开报告窗口。','Allow a new window for the report.',true);
    popup.opener = null;
    popup.location.replace(url);
    runRequest(async get => {
      const {report_id} = await get('/' + run_id + '/open',body);
      for (let i = 0; i < 100 && tasks === panel && !popup.closed; i++) {
        try {
          if (popup.location.href === url && popup.top === popup && popup.opener === null &&
              typeof popup.openReport === 'function') {
            await popup.openReport(report_id,current.token,english);
            if (tasks === panel) runMessage('请在新窗口核对报告。','Check the report in the new window.');
            return;
          }
          if (popup.location.href !== 'about:blank' && popup.location.href !== url) break;
        } catch { break; }
        await new Promise(resolve => setTimeout(resolve,50));
      }
      if (tasks === panel) runMessage('无法连接报告窗口，请重新打开。','Viewer unavailable. Open it again.',true);
    });
  };
  function recordedState(state) {
    return {
      unconfirmed:t('受理未确认','Admission unconfirmed'),
      offline:t('离线，状态待核实','Offline, status unknown'),
      unknown:t('状态待核实','Status unknown'),
      cancelling:t('已请求取消，退出待核实','Cancellation requested, exit unconfirmed'),
      active:t('在途，尚有候选未退出','In flight, attempts outstanding'),
      exited:t('全部尝试已退出','All attempts exited')
    }[state];
  }
  function historyRows() {
    const {list,project,requested} = tasks;
    const rows = list.slice();
    // Even a lost first response must leave the original key available in this window.
    if (requested && project?.key === requested && !rows.some(r => r.key === requested))
      rows.unshift({key:requested,site:project.site,project_id:project.project_id,reconciliation:'unconfirmed'});
    const query = $('runSearch').value.trim().toLowerCase();
    const pending = $('runPendingOnly').checked;
    const priority = r => r.reconciliation === 'unconfirmed' ? 0 : r.reconciliation === 'exited' ? 2 : 1;
    return rows.filter(r => (!pending || r.reconciliation !== 'exited') &&
      [r.key,r.project_id,r.run_id].some(id => id?.toLowerCase().includes(query)))
      .sort((a,b) => priority(a) - priority(b));
  }
  function renderTasks() {
    if (!tasks) return;
    dismissRunAction();
    renderJourney();
    const {view,project,list,key,events,message} = tasks;
    if (message) $('runStatus').textContent = t(...message);
    $('runSubmission').hidden = !project;
    if (project) {
      const submitted = list.some(r => r.key === project.key) || tasks.requested === project.key;
      const enabled = current.localGrants?.submit !== false && project.enabled && project.submit && !submitted && !tasks.offline;
      $('runConfirm').disabled = !enabled;
      $('submitRun').disabled = !enabled || !$('runConfirm').checked;
      const root = $('runProject');
      root.replaceChildren();
      add(root,'strong',project.site + ' · ' + project.candidates.join(' / '));
      add(root,'code',t('工程','Project') + ' ' + project.project_id);
      add(root,'code',t('冻结 ID','Freeze ID') + ' ' + project.freeze_id);
      add(root,'code',t('原请求号','Original request ID') + ' ' + project.key);
      if (!enabled) add(root,'p',submitted ? t('已有请求，请查询原记录。','Check the existing request.') :
        t('此站点未开放提交，当前仅供查阅。','Submission disabled for this site. Read only.')).className = 'muted';
    }
    $('runFilters').hidden = current.environment?.projects === false;
    const history = $('runList');
    const rows = historyRows();
    history.replaceChildren();
    if (tasks.damaged) add(history,'p',t('有 ' + tasks.damaged + ' 条损坏记录，已隔离，请检查原台账。',
      tasks.damaged + ' damaged records isolated. Check the original ledger.')).className = 'warning';
    if (!rows.length) add(history,'p',list.length || tasks.requested ?
      t('没有匹配的记录','No matching records') : t('暂无记录','No records')).className = 'muted';
    for (const item of rows) {
      const btn = add(history,'button','');
      if (item.reconciliation) {
        const label = add(btn,'strong',recordedState(item.reconciliation));
        if (!['active','exited'].includes(item.reconciliation)) label.className = 'pending';
        add(btn,'code',t('原请求号','Request') + ' ' + item.key);
      }
      add(btn,'span',[item.site,item.project_id].filter(Boolean).join(' · '));
      if (item.run_id) add(btn,'code',t('作业号','Job') + ' ' + item.run_id);
      if (item.confirmed_utc) add(btn,'span',item.confirmed_utc).className = 'muted';
      btn.setAttribute('aria-current',String(key === item.key));
      btn.onclick = () => {
        if (tasks.key !== item.key) chooseRequest(item.key);
        checkRun();
      };
    }
    $('refreshRun').disabled = !key;
    $('refreshRun').textContent = view?.more ? t('读取后续事件','Load more events') : t('查询状态','Check status');
    $('runRequest').hidden = !key || current.environment?.projects === false;
    $('runRequestKey').textContent = key || '';
    const stateLabel = $('runState');
    stateLabel.hidden = $('runRequest').hidden;
    if (!stateLabel.hidden) {
      const state = tasks.disconnected ? 'unknown' : (view?.reconciliation || 'unconfirmed');
      stateLabel.className = ['active','exited'].includes(state) ? 'notice' : 'warning';
      stateLabel.textContent = view && !tasks.disconnected ?
        t('上次记录','Last record') + ' · ' + recordedState(state) :
        t('结果待核实，请查询原请求，勿重发。','Result unconfirmed. Check the original request. Do not resubmit.');
    }
    $('runNumber').hidden = !view?.run_id;
    $('runId').textContent = view?.run_id || '';
    $('runConfirmed').textContent = view ? t('最近确认','Last confirmed') + ' · ' +
      (view.confirmed_utc || (view.previousConfirmation
        ? view.previousConfirmation + t('（历史，本次待核实）',' (historical, current result unknown)')
        : t('暂无记录','Not recorded'))) : '';
    const state = {available:t('只读回执','Read-only receipt'),stale:t('历史回执 · 当前状态待核实','Historical receipt · Current state unknown'),
      missing:t('未找到记录','No matching record'),rejected:t('部分批次被拒绝','Rejected batch'),
      incomplete:t('尚未完成','Incomplete'),blocked:t('需核对','Review required'),
      partial_failure:t('部分失败','Partial failure'),failed:t('失败','Failed'),
      succeeded:t('全部核验通过','All verified'),cancelled:t('已取消','Cancelled')};
    $('runSummary').textContent = view ? [view.site,view.project_id,state[view.assessment] || t('待核实','Unknown'),
      view.receipt ? t('只读','Read only') : view.peaks ? t('实验峰','Peaks') + ' · ' + view.peaks :
      t('仅预测','Prediction only')].filter(Boolean).join(' · ') : '';
    renderBatches(view);
    if (view?.report_version) add($('runSummary'),'code',t('报告版本','Report version') + ' · ' + view.report_version);
    const expanded = new Set([...$('attempts').querySelectorAll('details[open]')].map(el => el.dataset.attempt));
    $('attempts').replaceChildren();
    if (view) view.attempts.forEach(row => attempt(row,expanded));
    renderDelivery(view?.receipt ? null : view);
    $('eventLog').hidden = !events.size;
    $('runEvents').replaceChildren();
    for (const e of events.values()) {
      const item = add($('runEvents'),'li','#' + e.seq + ' · ' + e.utc + ' · ' + e.kind + ' · ' + e.state);
      add(item,'code',e.candidate + ' · ' + e.attempt_id);
    }
  }
  function chooseRequest(key) {
    tasks.key = key;
    tasks.cursor = 0;
    tasks.events.clear();
    tasks.view = null;
    $('runConfirm').checked = false;
    renderTasks();
  }
  function applyView(view) {
    if (view.key !== tasks.key || (tasks.view && tasks.view.run_id !== view.run_id)) throw Error();
    const previous = tasks.view?.confirmed_utc || tasks.view?.previousConfirmation;
    if (previous && view.confirmed_utc && Date.parse(view.confirmed_utc) < Date.parse(previous)) throw 409;
    // Keep the time only. Stale batches and controls must never become current permissions.
    if (view.receipt && !view.confirmed_utc && previous) view = {...view, previousConfirmation:previous};
    tasks.disconnected = false;
    tasks.view = view;
    tasks.offline = !view.online;
    // Another window may have cached a later page. An offline snapshot can
    // describe the run, but it cannot acknowledge event delivery here.
    if (view.online) {
      for (const e of view.events) tasks.events.set(e.seq,e);
      tasks.cursor = Math.max(tasks.cursor, view.cursor);
    }
    const {key,project_id,run_id,site,confirmed_utc,reconciliation} = view;
    tasks.list = [{key,project_id,run_id,site,confirmed_utc,reconciliation}, ...tasks.list.filter(r => r.key !== key)];
    if (tasks.offline) runMessage('连接断开，显示最近确认的记录。','Disconnected. Showing last confirmed data.',true);
    else if (view.receipt) runMessage('仅查看回执，不授予控制权。','Read-only receipt. Controls are unavailable.');
    else runMessage('已核对作业记录。','Job record confirmed.');
  }
  function checkRun() {
    if (!tasks?.key) return;
    if ($('runAction').open) {
      tasks.timer = setTimeout(checkRun,12000);
      return;
    }
    runRequest(async get => {
      const view = tasks.view;
      const path = view && !view.receipt ? '/' + view.run_id + '?after=' + tasks.cursor : '/key/' + tasks.key;
      applyView(await get(path));
    });
  }
  async function runRequest(work) {
    const panel = tasks;
    if (!panel || panel.busy || !current?.token) return;
    clearTimeout(panel.timer);
    panel.busy = $('tasks').disabled = true;
    runMessage('正在核对…','Checking…');
    let writing = false;
    async function get(path,data,resource='runs') {
      const headers = {Authorization:'Bearer ' + current.token};
      const options = {headers,credentials:'omit',cache:'no-store',redirect:'error'};
      if (data) {
        writing = true;
        headers['Content-Type'] = 'application/json';
        options.method = 'POST';
        options.body = JSON.stringify(data);
      }
      const response = await fetch('/api/' + resource + path,options);
      const result = await response.json();
      if (tasks !== panel || !response.ok) throw response.status;
      return result;
    }
    try {
      await work(get);
    } catch (code) {
      if (tasks !== panel) return;
      panel.disconnected = panel.offline = true;
      if (code === 403) {
        failure(403,{});
        $('controls').disabled = true;
      } else if (code === 404) runMessage('未找到记录或此宿主未启用作业。','Record unavailable or jobs disabled.',true);
      else if (code === 409) runMessage('记录冲突，请重新查询。','Conflict. Check status again.',true);
      else if (writing) runMessage('结果未确认，请查询原请求，勿重发。','Unconfirmed. Look up the request without resubmitting.',true);
      else runMessage('连接断开，保留最近确认的记录。','Disconnected. Last confirmation retained.',true);
    } finally {
      if (tasks === panel) {
        panel.busy = $('tasks').disabled = false;
        renderTasks();
        if (!panel.offline && panel.view?.refreshable === true) {
          panel.timer = setTimeout(checkRun,12000);
        }
      }
    }
  }
  $('runConfirm').onchange = renderTasks;
  function filterHistory() {
    if (!tasks || tasks.busy) return;
    if (tasks.key && !historyRows().some(row => row.key === tasks.key)) {
      clearTimeout(tasks.timer);
      runMessage('请选择原请求核实。','Select the original request to check it.');
      chooseRequest(null);
    } else renderTasks();
  }
  $('runSearch').oninput = filterHistory;
  $('runPendingOnly').onchange = filterHistory;
  $('submitRun').onclick = () => {
    if ($('submitRun').disabled || !$('runConfirm').checked) return;
    const {key,project_id,freeze_id,candidates} = tasks.project;
    tasks.requested = key;
    $('runSearch').value = '';
    $('runPendingOnly').checked = false;
    chooseRequest(key);
    runRequest(async get => applyView(await get('',{project_id,freeze_id,key,candidates,confirm:true})));
  };
  $('refreshRun').onclick = checkRun;
  async function loadHistory(get) {
    const {runs,damaged} = await get('');
    tasks.list = runs;
    tasks.damaged = damaged;
    const id = current.record?.project_id;
    if (id) tasks.project = await get('/project/' + id);
    // Reloading project metadata can recover a failed initial connection.
    // Only a new detail response can make a cached attempt actionable.
    if (!tasks.view) tasks.offline = false;
    if (current.environment?.projects === false) runMessage('请选择只读回执。','Choose a read-only receipt.');
    else if (tasks.offline) runMessage('详情仍离线，请重新查询状态。','Details still offline. Check status again.',true);
    else runMessage('请选择作业或核对提交范围。','Choose a job or review submission.');
  }
  $('refreshRuns').onclick = () => runRequest(loadHistory);
  $('openTasks').onclick = () => {
    if (!current?.token || current.busy || tasks?.busy) return;
    if (!tasks) {
      tasks = {list:[],events:new Map()};
      $('tasks').hidden = false;
    }
    $('tasks').scrollIntoView({block:'start'});
    runRequest(loadHistory);
  };
