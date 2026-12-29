"""Static fragments used only by the trusted project wizard."""

TASK_STYLE = r"""
.tasks-head{margin:18px 0;justify-content:space-between}
#tasks .row h2{margin:0}#tasks code{display:block}
#tasks .task-layout{display:grid;gap:18px;grid-template-columns:minmax(230px,1fr) minmax(0,2fr)}
#tasks .task-layout>div{min-width:0}
#runList{max-height:390px;overflow:auto}
#runList button{display:block;width:100%;text-align:left;font-weight:500;font-size:13px}
#runList button[aria-current=true]{border-color:#096e68;background:#e4f4ef}
.attempt{border:1px solid #dbe5e7;border-radius:10px;padding:14px}
.attempt strong{font-size:16px}.attempt p{margin:5px 0}
.attempt .row{justify-content:space-between}.attempt button{padding:6px 11px}
#runEvents{max-height:290px;overflow:auto}#runEvents li{margin:8px 0}
#delivery{border-top:1px solid #dbe5e7;padding-top:14px}
#delivery .row label{min-width:0;flex:1 1 190px}
@media(max-width:790px){#tasks .task-layout{grid-template-columns:100%}}
"""

TASK_HTML = r"""
<div class="row tasks-head">
<button id="openTasks" disabled data-en="Jobs and history">作业与历史</button>
<p class="muted" data-en="To submit, first create or open a snapshot. Closing this window does not cancel jobs.">提交前请创建或打开快照。关闭窗口不会取消作业。</p>
</div>
<fieldset id="tasks" disabled hidden>
<section class="stack">
<div class="row"><h2><small>04</small><span data-en="Jobs and history">作业与历史</span></h2>
<p id="runStatus" class="notice" role="status"></p></div>
<div id="runSubmission" class="stack" hidden>
<div id="runProject"></div>
<label class="row"><input id="runConfirm" type="checkbox" autocomplete="off">
<span data-en="I approve submission of all candidates in this snapshot for computation.">我同意提交此快照的全部候选进行计算。</span></label>
<button class="primary" id="submitRun" disabled data-en="Submit for computation">提交计算</button>
<p class="muted" data-en="Acceptance records the request. Execution requires a separate resource check.">受理只登记请求。实际启动还需核验资源。</p>
</div>
<div class="task-layout">
<div class="stack">
<div class="row"><b data-en="My jobs">我的作业</b><button id="refreshRuns" data-en="Refresh history">刷新历史</button></div>
<div id="runList" class="stack"></div>
</div>
<div class="stack">
<div class="row"><b data-en="Job details">作业详情</b><button id="refreshRun" data-en="Check status">查询状态</button></div>
<code id="runId"></code>
<div id="runConfirmed" class="muted"></div>
<div id="runSummary"></div>
<div id="attempts" class="stack"></div>
<details id="eventLog" hidden><summary data-en="Event history">事件记录</summary><ol id="runEvents"></ol></details>
<div id="delivery" class="stack" hidden>
<h2><small>05</small><span data-en="Reports">报告交付</span></h2>
<div id="deliveryState"></div>
<div class="row">
<label class="row"><input id="prediction" type="checkbox" disabled autocomplete="off">
<span data-en="Prediction only, without experimental comparison">仅预测，不作实验对照</span></label>
<button id="publish" class="primary" disabled>发布报告</button>
<button id="transfer" disabled hidden>传输镜像</button>
</div>
<div class="row">
<label><span data-en="Local report sample">本地报告样品</span><select id="reportSample" disabled></select></label>
<button id="openReport" disabled data-en="Open in viewer">在新窗口查看</button>
</div>
</div>
</div>
</div>
</section>
</fieldset>
"""

# Inserted inside the wizard closure. Each open owns one request at a time,
# its event cursor and its timer. No bearer, request key or run data is persisted.
TASK_SCRIPT = r"""
  let tasks;
  function resetTasks() {
    clearTimeout(tasks?.timer);
    tasks = null;
    $('openTasks').disabled = !current?.token;
    $('tasks').hidden = $('tasks').disabled = true;
    $('runSubmission').hidden = true;
    $('runConfirm').checked = false;
    $('submitRun').disabled = true;
    renderDelivery(null);
    for (const id of ['runProject','runList','runId','runConfirmed','runSummary','attempts','runEvents','runStatus'])
      $(id).replaceChildren();
  }
  function runMessage(zh,en,error=false) {
    tasks.message = [zh,en];
    $('runStatus').className = error ? 'error' : 'notice';
    $('runStatus').textContent = t(zh,en);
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
    const safe = !tasks.offline && !row.uncertain && !row.cancelling &&
      !['stale','unknown'].includes(row.connection);
    function action(name,label,allowed) {
      const btn = add(box,'button',label);
      btn.dataset.action = name;
      btn.disabled = !safe || !allowed;
      btn.onclick = () => {
        if (!confirm(label + ' · ' + row.candidate + ' · ' + row.attempt_id + '?')) return;
        const body = {candidate:row.candidate, attempt_id:row.attempt_id, version:row.version, confirm:true};
        runRequest(async get => applyView(await get('/' + view.run_id + '/' + name,body)));
      };
    }
    action('cancel',t('取消此尝试','Cancel attempt'),row.state !== 'exited');
    box.append(' ');
    action('retry',t('仅重试此候选','Retry this candidate'),view.submit && row.retryable);
  }
  function renderDelivery(view) {
    const root = $('deliveryState'), choice = $('reportSample');
    const sample = choice.value;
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
    if (!d.enabled) add(root,'p',t('此宿主未开放发布与镜像传输。','Publication disabled on this host. Transfers disabled.')).className = 'muted';
    if (!view.peaks) add(root,'p',t('未提供实验峰，只能发布预测结果。','No experimental peaks. Prediction only.')).className = 'muted';
    const existing = /^release_[0-9a-f]{32}$/.test(d.source);
    if (existing) $('publish').textContent = t('重新发布','Republish');
    const writable = !tasks.offline && d.enabled;
    $('publish').disabled = !writable || !(existing || (d.state === 'pending' && d.source === null));
    $('prediction').disabled = $('publish').disabled || !view.peaks;
    if (d.remote) {
      $('transfer').hidden = false;
      $('transfer').textContent = d.state === 'verified' ? t('重新传输','Transfer again') : t('传输镜像','Transfer mirror');
      $('transfer').disabled = !writable || !existing || !/^[0-9a-f]{32}$/.test(d.transfer_id);
    }
    if (existing) add(root,'p',t('重新发布或传输镜像均不重跑计算。','Republishing or transferring a mirror does not repeat calculations.')).className = 'muted';
    for (const name of d.samples) add(choice,'option',name).value = name;
    if (d.samples.includes(sample)) choice.value = sample;
    $('openReport').disabled = choice.disabled = tasks.offline || !d.local || !d.samples.length;
  }
  $('publish').onclick = () => {
    if ($('publish').disabled) return;
    const {run_id,peaks,delivery} = tasks.view;
    const prediction = !peaks || $('prediction').checked;
    const mode = prediction ? t('仅预测','Prediction only') : t('含实验对照','With experimental comparison');
    const previous = delivery.source || t('尚无已发布版本','No published version yet');
    if (!confirm($('publish').textContent + ' · ' + mode + '?\n' + run_id + '\n' + previous)) return;
    const body = {confirm:true,prediction,expected_version:delivery.source};
    runRequest(async get => applyView(await get('/' + run_id + '/publish',body)));
  };
  $('transfer').onclick = () => {
    if ($('transfer').disabled) return;
    const {run_id,delivery} = tasks.view;
    if (!confirm($('transfer').textContent + '?\n' + run_id + '\n' + delivery.source)) return;
    const body = {confirm:true,expected_version:delivery.source};
    runRequest(async get => applyView(await get('/' + delivery.transfer_id + '/transfer',body,'reports')));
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
            await popup.openReport(report_id,current.token);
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
  function renderTasks() {
    if (!tasks) return;
    const {view,project,list,key,events,message} = tasks;
    if (message) $('runStatus').textContent = t(...message);
    $('runSubmission').hidden = !project;
    if (project) {
      const submitted = list.some(r => r.key === project.key) || tasks.requested === project.key;
      const enabled = project.enabled && project.submit && !submitted && !tasks.offline;
      $('runConfirm').disabled = !enabled;
      $('submitRun').disabled = !enabled || !$('runConfirm').checked;
      const root = $('runProject');
      root.replaceChildren();
      add(root,'strong',project.site + ' · ' + project.candidates.join(' / '));
      add(root,'code',t('工程','Project') + ' ' + project.project_id);
      add(root,'code',t('冻结 ID','Freeze ID') + ' ' + project.freeze_id);
      if (!enabled) add(root,'p',submitted ? t('已有请求，请查询原记录。','Check the existing request.') :
        t('此站点未开放提交，当前仅供查阅。','Submission disabled for this site. Read only.')).className = 'muted';
    }
    const history = $('runList');
    history.replaceChildren();
    if (tasks.damaged) add(history,'p',t('有 ' + tasks.damaged + ' 条损坏记录，已隔离，请检查原台账。',
      tasks.damaged + ' damaged records isolated. Check the original ledger.')).className = 'warning';
    if (!list.length) add(history,'p',t('暂无记录','No records')).className = 'muted';
    for (const item of list) {
      const btn = add(history,'button',item.site + ' · ' + item.project_id);
      add(btn,'code',item.run_id || t('待确认','Unconfirmed'));
      if (item.confirmed_utc) add(btn,'span',item.confirmed_utc).className = 'muted';
      btn.setAttribute('aria-current',String(key === item.key));
      btn.onclick = () => {
        if (tasks.key !== item.key) chooseRequest(item.key);
        checkRun();
      };
    }
    $('refreshRun').disabled = !key;
    $('refreshRun').textContent = view?.more ? t('读取后续事件','Load more events') : t('查询状态','Check status');
    $('runId').textContent = view?.run_id || '';
    $('runConfirmed').textContent = view ? t('最近确认','Last confirmed') + ' · ' + view.confirmed_utc : '';
    const state = {incomplete:t('尚未完成','Incomplete'),blocked:t('需核对','Review required'),
      partial_failure:t('部分失败','Partial failure'),failed:t('失败','Failed'),
      succeeded:t('全部核验通过','All verified'),cancelled:t('已取消','Cancelled')};
    $('runSummary').textContent = view ? [view.site,view.project_id,state[view.assessment],
      view.peaks ? t('实验峰','Peaks') + ' · ' + view.peaks : t('仅预测','Prediction only')].join(' · ') : '';
    const expanded = new Set([...$('attempts').querySelectorAll('details[open]')].map(el => el.dataset.attempt));
    $('attempts').replaceChildren();
    if (view) view.attempts.forEach(row => attempt(row,expanded));
    renderDelivery(view);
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
    tasks.view = view;
    tasks.offline = !view.online;
    // Another window may have cached a later page. An offline snapshot can
    // describe the run, but it cannot acknowledge event delivery here.
    if (view.online) {
      for (const e of view.events) tasks.events.set(e.seq,e);
      tasks.cursor = Math.max(tasks.cursor, view.cursor);
    }
    const {key,project_id,run_id,site,confirmed_utc} = view;
    tasks.list = [{key,project_id,run_id,site,confirmed_utc}, ...tasks.list.filter(r => r.key !== key)];
    if (tasks.offline) runMessage('连接断开，显示最近确认的记录。','Disconnected. Showing last confirmed data.',true);
    else runMessage('已核对作业记录。','Job record confirmed.');
  }
  function checkRun() {
    runRequest(async get => {
      const view = tasks.view;
      const path = view ? '/' + view.run_id + '?after=' + tasks.cursor : '/key/' + tasks.key;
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
      panel.offline = true;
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
        if (!panel.offline && panel.view?.attempts.some(a => a.state !== 'exited' && !a.uncertain)) {
          panel.timer = setTimeout(checkRun,12000);
        }
      }
    }
  }
  $('runConfirm').onchange = renderTasks;
  $('submitRun').onclick = () => {
    if ($('submitRun').disabled || !$('runConfirm').checked) return;
    const {key,project_id,freeze_id,candidates} = tasks.project;
    tasks.requested = key;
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
    if (tasks.offline) runMessage('详情仍离线，请重新查询状态。','Details still offline. Check status again.',true);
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
"""
