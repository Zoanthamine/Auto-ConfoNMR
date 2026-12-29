"""Static, control-only project wizard. The trusted host passes a session in memory."""

from studio_tasks import TASK_HTML, TASK_SCRIPT, TASK_STYLE


WIZARD = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Auto-ConfoNMR · 建项确认</title>
<style>
*{box-sizing:border-box} [hidden]{display:none!important}
body{margin:0;background:#f4f7f7;color:#173342;font:15px/1.55 system-ui,sans-serif;overflow-wrap:anywhere}
header{background:#123544;color:white}main,header>div{max-width:1160px;margin:auto;padding:18px 26px}
.row{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
.brand{font-size:17px;letter-spacing:.03em;margin-right:auto}.brand svg{vertical-align:middle;margin-right:10px}
header button{background:transparent;color:white;border-color:#75969f;padding:5px 13px}
header button:hover{background:#275060}.intro{margin:6px 0 20px;justify-content:space-between}
h1,h2,p,dl,pre,fieldset{margin:0}h1{font-size:26px}h2{font-size:17px;display:flex;gap:10px;align-items:center;margin-bottom:14px}
h2 small{font-size:13px;letter-spacing:.08em;color:#11756d}
fieldset{min-width:0;border:0;padding:0}.layout{display:grid;grid-template-columns:minmax(330px,2fr) minmax(0,3fr);gap:18px}
section{min-width:0;background:white;border-radius:14px;border:1px solid #dbe5e7;padding:20px;box-shadow:0 3px 12px #19374505}
section+section,.open{margin-top:16px}.stack>*+*{margin-top:12px}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
label,summary{font-size:14px;font-weight:600}summary{cursor:pointer;color:#126a65}
button,input,select{font:inherit;color:inherit;border:1px solid #b9cbd0;border-radius:8px;padding:9px 12px;background:white}
select,input:not([type=checkbox]){display:block;width:100%;min-width:0;margin-top:5px;font-weight:400}
input[type=file]{padding:8px;border-style:dashed;background:#f8fbfb}
input::file-selector-button{color:#096c65;border:0;background:#daefec;border-radius:5px;padding:6px;cursor:pointer}
button{font-weight:600;cursor:pointer;font-size:14px}button:hover{background:#edf7f6}
button.primary{color:white;background:#096e68;border-color:#096e68}button.primary:hover{background:#075752}
button:disabled{cursor:default;opacity:.5}button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid #539ac2}
input[type=checkbox]{accent-color:#096e68;width:18px;height:18px;margin:1px 0;flex:none}
.muted,details{font-size:13px;color:#536d77}.notice{color:#11645e;background:#e4f4ef;padding:8px 12px;border-radius:8px}
.warning,.error{background:#fff2dc;color:#85460c;padding:10px 12px;border-radius:8px}
.review{border-top:4px solid #10756d}.wide{width:100%}.open label{flex:1;min-width:190px}
.open button{align-self:flex-end}.open h2{margin:0}.open input{font-family:monospace}
#summary:empty + p{display:block}#summary:not(:empty) + p{display:none}
dl{display:grid;grid-template-columns:120px minmax(0,1fr);gap:8px 10px}
dt{color:#506b75;font-size:14px}dd{margin:0;font-weight:500}
code,pre{font:13px/1.55 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere}
pre{max-height:340px;overflow:auto;margin-top:8px;padding:12px;background:#f3f6f7;border-radius:6px}
.change{display:grid;gap:4px;border-left:3px solid #c68f42;padding:6px 12px;background:#fff9ee;margin-top:8px}
#consents{border-top:1px solid #dbe5e7;padding-top:14px}#consents label{display:flex;align-items:flex-start;gap:9px}
@media(max-width:790px){.layout{grid-template-columns:100%}main,header>div{padding:14px}section{padding:16px}
 .open label{flex-basis:100%}dl{grid-template-columns:1fr;gap:4px}dt:not(:first-child){margin-top:8px}}
""" + TASK_STYLE + r"""</style></head><body>
<header><div class="row"><strong class="brand"><svg width="32" height="28" viewBox="0 0 32 28" aria-hidden="true">
<path d="M0 20H6L9 8 12 20H16L19 2 22 20H26L28 13 30 20H32" fill="none" stroke="#8de0cc" stroke-width="2"/>
</svg>Auto-ConfoNMR</strong><button id="langToggle">English</button></div></header>
<main>
<div class="row intro"><div><h1 data-en="Review your project">建项确认</h1>
<p class="muted" data-en="Create a frozen snapshot. No resource reservation or job submission.">仅创建工程快照，不预留资源，不提交作业。</p></div>
<p id="status" class="notice" role="status" data-en="Open this page from the trusted local app.">请从受信本机应用打开。</p></div>
<fieldset id="controls" disabled>
<div class="layout"><div>
<section class="stack">
<h2><small>01</small><span data-en="Site check">站点检查</span></h2>
<div class="pair">
<label><span data-en="Registered site">已登记站点</span><select id="site"></select></label>
<label><span data-en="Check for">探测用途</span><select id="task">
<option value="quick" data-en="Quick sampling">新快筛</option>
<option value="refine" data-en="Refinement">采样与精修</option>
<option id="xyzTask" value="refine-xyz" hidden data-en="Refine existing XYZ">已有 XYZ 精修</option>
<option value="model" data-en="Modeling">建模与导出</option></select></label></div>
<div id="ensembleOptions" hidden>
<label><span data-en="Conformer source">构象来源</span>
<select id="ensemble"><option value="" data-en="New sampling from the ZIP">从便携包新采样</option></select></label>
<p class="muted" data-en="Choose a registered set to skip sampling. Supply the ZIP with matching SDF files and refinement settings.">选择已登记的完整构象集可跳过采样。请同时提供含同名 SDF 和精修设置的便携包。</p>
</div>
<button id="probe" data-en="Check again">轻量探测 / 复查</button>
<p class="muted" data-en="Check tools for the selected task on the target. Water smoke tests require separate consent in the CLI.">按用途检查目标站点的工具。水分子自检须在命令行独立确认。</p>
<div id="checks" role="status"></div>
</section>
<section class="stack">
<h2><small>02</small><span data-en="Resources per candidate">每个候选的预算</span></h2>
<div class="pair">
<label><span data-en="CPU cores">核数</span><input id="cores" type="number" min="1" required></label>
<label><span data-en="Memory (GiB)">内存 (GiB)</span><input id="memory" type="number" min="1" required></label>
<label><span data-en="MaxCore (MB/process)">MaxCore (MB/进程)</span><input id="maxcore" type="number" min="1" required></label>
<label><span data-en="Concurrent groups">并发组数</span><input id="concurrent" type="number" min="1" required></label>
</div>
<details><summary data-en="Site limits (bytes and cores)">站点上限（字节与核数）</summary><pre id="limits"></pre></details>
<div class="row"><button id="save" data-en="Save preference">保存偏好</button>
<button id="clear" data-en="Clear preference">清除偏好</button></div>
<p class="muted" data-en="Only the site and budget are saved. Clearing them preserves all snapshots.">仅保存站点与预算。清除偏好不影响已有快照。</p>
</section>
</div>
<section class="review stack">
<h2><small>03</small><span data-en="Review the effective plan">核对有效计划</span></h2>
<label><span data-en="Studio export (.zip, up to 8 MiB)">Studio 便携包（.zip，最大 8 MiB）</span>
<input type="file" accept=".zip,application/zip" id="bundle"></label>
<button class="primary" id="plan" data-en="Preview plan">检查并预览计划</button>
<p id="changed" class="warning" hidden data-en="Inputs changed. Preview again or check for conflicts before creation.">输入已更改。请重新预览，或在建项时核对冲突。</p>
<div id="summary" class="stack"></div>
<p class="muted" data-en="Preview to see sources, effective settings and differences.">预览后可核对候选来源、有效参数与差异。</p>
<div id="differences" role="alert"></div>
<div id="consents" class="stack" hidden>
<label><input id="acceptChanges" type="checkbox"><span data-en="I accept the scientific changes listed above.">我同意上列科学参数调整。</span></label>
<label><input id="acceptConcurrency" type="checkbox"><span data-en="I approve the concurrent groups and combined budget.">我同意多组并发与总预算。</span></label>
<label><input id="acceptExperiment" type="checkbox"><span data-en="I verified that the peaks are real measurements for this project.">我已核对峰表来自本项目实测，未混入练习数据。</span></label>
<label><input id="confirm" type="checkbox"><span data-en="I confirm this plan and want to create the project.">我已核对这份计划，确认创建工程。</span></label>
<button class="primary wide" id="create" disabled data-en="Create snapshot">创建工程快照</button>
</div>
</section></div>
<section class="open row"><h2 data-en="Open saved summary">核对已有快照</h2>
<label><span data-en="Project ID">工程 ID</span><input id="projectId" autocomplete="off" spellcheck="false" maxlength="32"></label>
<button id="reopen" data-en="Open summary">重新打开摘要</button></section>
</fieldset>""" + TASK_HTML + r"""</main>
<script>
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const GiB = 2 ** 30, approvals = ['acceptChanges','acceptConcurrency','acceptExperiment','confirm'];
  let current, english = false;
  const t = (zh,en) => english ? en : zh;
  const json = value => JSON.stringify(value,null,2);
  function add(parent,tag,text) {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }
  function status(zh,en,error=false) {
    const node = $('status');
    node.dataset.zh = zh;
    node.dataset.en = en;
    node.textContent = t(zh,en);
    node.className = error ? 'error' : 'notice';
  }
""" + TASK_SCRIPT + r"""
  $('langToggle').onclick = () => {
    english = !english;
    document.documentElement.lang = t('zh-CN','en');
    document.title = 'Auto-ConfoNMR · ' + t('建项确认','Review your project');
    $('langToggle').textContent = t('English','中文');
    document.querySelectorAll('[data-en]').forEach(node => {
      node.dataset.zh ??= node.textContent;
      node.textContent = t(node.dataset.zh,node.dataset.en);
    });
    if (current?.record) summary(current.record);
    renderTasks();
  };
  function changes(parent, rows) {
    for (const row of rows) {
      const entry = add(parent,'div','');
      entry.className = 'change';
      add(entry,'strong',[row.kind,row.field].filter(Boolean).join(' · '));
      add(entry,'code',json(row.before) + ' → ' + json(row.after));
    }
  }
  function summary(record) {
    const {plan,site,project_id,freeze_id,peaks,ttl} = record;
    const {source,config,budget} = plan;
    const root = $('summary');
    root.replaceChildren();
    const list = add(root,'dl','');
    function field(label,value) {
      add(list,'dt',label);
      add(list,'dd',value);
    }
    if (project_id) field(t('工程 ID','Project ID'),project_id);
    field(t('站点','Site'),site);
    const reuse = source.kind === 'verified_ensemble';
    if (reuse) {
      field(t('复用完整构象集','Reuse full ensemble'),source.candidates.map(c =>
        c.id + ' · ' + c.frames + t(' 帧',' frames') + ' · ' + c.input).join(' / '));
      field(t('能量模型 / 单位','Energy model / unit'),source.energy_model.toUpperCase() + ' / ' + source.energy_unit);
      field(t('来源 SHA-256','Source SHA-256'),source.sha256);
      const windowLabel = config.gfn2_energy_window_kcal == null ? t('不限能窗','no energy cutoff')
        : config.gfn2_energy_window_kcal + ' kcal/mol';
      field(t('精修选择','Refinement selection'),windowLabel + ' · ' +
        (config.max_conformers ? t('上限 ','cap ') + config.max_conformers : t('无数量上限','no cap')));
      field(t('派生工程','Derived project'),t('跳过 CREST 与重采样。新工程独立精修，不沿用旧任务状态。',
        'Skip CREST and resampling. Refine in a new project without carrying over old run state.'));
    } else {
      field(t('新采样','New sampling'),source.candidates.map(c => c.id + ' · ' + c.input).join(' / '));
      field(t('采样','Sampling'),config.sampling_engine + ' · ' + config.sampling_solvation);
    }
    field(t('实验峰','Peaks'),peaks || t('0 · 仅预测','0 · Prediction only'));
    field(t('方法 / 溶剂','Methods / solvent'),(config.methods.join(', ') || config.task_preset) + ' / ' + config.solvent);
    const {cores,memory_gb,orca_maxcore_mb} = budget.v5;
    field(t('每组预算','Per group'),cores + t(' 核',' cores') + ' · ' + memory_gb + ' GiB · MaxCore ' + orca_maxcore_mb + ' MB');
    field(t('并发 / 总预算','Groups / total'),budget.concurrent + ' / ' + budget.total_cores + t(' 核',' cores') +
      ' · ' + budget.total_bytes / GiB + ' GiB');
    field(t('站点指纹','Site fingerprint'),plan.site_fingerprint);
    field(t('计划 ID','Plan ID'),plan.plan_id);
    if (freeze_id) field(t('冻结 ID','Freeze ID'),freeze_id);
    else field(t('有效期','Valid for'),ttl + t(' 秒，建项时重新核验',' s, rechecked on creation'));
    add(root,'strong',t('计划调整','Plan changes') + ' · ' + plan.changes.length);
    changes(root,plan.changes);
    const details = add(root,'details','');
    add(details,'summary',t('输入 SHA-256 与完整计划','Input SHA-256 and full plan'));
    add(details,'pre',json(plan));
  }
  function updateConsent() {
    $('create').disabled = !current?.record?.review_id ||
      approvals.some(id => !$(id).parentElement.hidden && !$(id).checked);
  }
  function resetConsent() {
    approvals.forEach(id => $(id).checked = false);
    updateConsent();
  }
  function display(record) {
    resetTasks();
    current.record = record;
    $('changed').hidden = true;
    $('summary').replaceChildren();
    $('differences').replaceChildren();
    $('consents').hidden = !record?.review_id;
    if (record?.review_id) {
      $('acceptChanges').parentElement.hidden = !record.plan.changes.some(row => row.kind === 'science');
      $('acceptConcurrency').parentElement.hidden = record.plan.budget.concurrent <= 1;
      $('acceptExperiment').parentElement.hidden = !record.peaks;
    }
    resetConsent();
    if (record) summary(record);
  }
  function changed() {
    if (!current?.record?.review_id) return;
    $('changed').hidden = false;
    resetConsent();
  }
  function selectSource(site) {
    const reuse = !!$('ensemble').value;
    const previous = $('task').value === 'refine-xyz';
    $('xyzTask').hidden = !reuse;
    if (reuse) $('task').value = 'refine-xyz';
    else if (previous) $('task').value = 'quick';
    $('task').disabled = reuse;
    $('checks').replaceChildren();
    if (current.record?.review_id && (reuse || previous)) display(null);
  }
  function siteDefaults(request) {
    const site = current.sites.find(s => s.id === $('site').value);
    const defaults = request ?? site?.request;
    $('cores').value = defaults?.cores ?? '';
    $('memory').value = defaults ? defaults.memory_bytes / GiB : '';
    $('maxcore').value = defaults?.orca_maxcore_mb ?? '';
    $('concurrent').value = defaults?.concurrent ?? 1;
    $('limits').textContent = site ? json(site.limits) : '';
    const aliases = site?.ensembles || [];
    $('ensembleOptions').hidden = !aliases.length;
    $('ensemble').length = 1;
    $('ensemble').value = '';
    for (const alias of aliases) $('ensemble').append(new Option(alias,alias));
    selectSource(site);
    changed();
  }
  function preference() {
    const number = id => $(id).valueAsNumber;
    return {site:$('site').value,request:{cores:number('cores'),memory_bytes:number('memory') * GiB,
      orca_maxcore_mb:number('maxcore'),concurrent:number('concurrent')}};
  }
  function archive(file) {
    return new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = reader.onabort = reject;
      reader.readAsDataURL(file);
    });
  }
  function failure(code,body,creating) {
    const reason = body.error || 'HTTP ' + code;
    if (code === 403) {
      current.token = null;
      display(null);
      if (creating) status('会话已失效。请先在原站点核对建项结果，勿重发。','Session expired. Check the original site before any retry.',true);
      else status('会话不可用，请从受信应用重新打开。','Open a new session from the trusted app.',true);
      return;
    }
    if (creating || code === 409) display(null);
    if (body.project_id) $('projectId').value = body.project_id;
    if (reason === 'creation_unknown' || (creating && !code)) {
      status('建项结果未明，请在原站点核对，勿重发。','Creation uncertain. Check the original site before any retry.',true);
    } else if (code === 409) {
      status('计划冲突，请重新预览。','Conflict. Review a new preview.',true);
    } else if (reason === 'invalid_ensemble') {
      status('构象来源核验失败，请复查已登记的原件和摘要。','Check the registered ensemble file and its digest.',true);
    } else {
      status('请求失败，请核对输入与站点。','Check the selected site and inputs.',true);
    }
    const box = $('differences');
    box.replaceChildren();
    add(box,'strong',reason);
    if (body.project_id) add(box,'p',body.project_id);
    changes(box,body.differences || []);
  }
  // Serialize UI actions. Replacing the host session invalidates every pending continuation.
  async function send(path,data,done) {
    const owner = current;
    if (!owner?.token || owner.busy) return;
    owner.busy = $('controls').disabled = true;
    const creating = path === 'projects/create';
    status('正在核对…','Checking…');
    try {
      const headers = {Authorization:'Bearer ' + owner.token};
      const options = {headers,credentials:'omit',cache:'no-store',redirect:'error'};
      if (data) {
        if (data.file) {
          data.zip_base64 = await archive(data.file);
          delete data.file;
          if (current !== owner) return;
        }
        headers['Content-Type'] = 'application/json';
        options.method = 'POST';
        options.body = JSON.stringify(data);
      }
      const response = await fetch('/api/' + path,options);
      const body = await response.json();
      if (current !== owner) return;
      if (response.status !== (creating ? 201 : 200)) failure(response.status,body,creating);
      else done(body);
    } catch {
      if (current === owner) failure(0,{error:'unavailable'},creating);
    } finally {
      if (current === owner) {
        owner.busy = false;
        $('controls').disabled = !owner.token || !owner.sites;
      }
    }
  }
  function selected() {
    if ($('site').value) return true;
    status('请先选择站点。','Select a site first.',true);
    return false;
  }
  function validBudget() {
    return selected() && ['cores','memory','maxcore','concurrent'].every(id => $(id).reportValidity());
  }
  $('site').onchange = () => siteDefaults();
  $('ensemble').onchange = () => selectSource(current.sites.find(s => s.id === $('site').value));
  $('task').onchange = () => $('checks').replaceChildren();
  for (const id of ['cores','memory','maxcore','concurrent','bundle']) $(id).oninput = changed;
  for (const id of approvals) $(id).onchange = updateConsent;
  $('probe').onclick = () => {
    $('checks').replaceChildren();
    if (selected()) send('sites/probe',{site:$('site').value,task:$('task').value},result => {
      add($('checks'),'strong',result.status);
      for (const [name,value] of Object.entries(result.items)) {
        add($('checks'),'p',[name,value,result.sources[name]].join(' · '));
      }
      status('已返回探测结果。','Check results available.');
    });
  };
  $('save').onclick = () => {
    if (validBudget()) send('sites/save',preference(),() => status('已保存偏好。','Preference saved.'));
  };
  $('clear').onclick = () => send('sites/clear',{},() => status('已清除偏好。','Preference cleared.'));
  function project(create) {
    if (!validBudget()) return;
    const file = $('bundle').files[0];
    if (!file?.size || file.size > 8 * 1024 ** 2) {
      status('请选择不超过 8 MiB 的 ZIP。','Choose a ZIP up to 8 MiB.',true);
      return;
    }
    const body = {...preference(),file};
    if ($('ensemble').value) body.ensemble = $('ensemble').value;
    if (create) {
      if ($('create').disabled) return;
      const {review_id,plan} = current.record;
      Object.assign(body,{review_id,plan_id:plan.plan_id,confirm:$('confirm').checked,
        accept_changes:$('acceptChanges').checked,accept_concurrency:$('acceptConcurrency').checked,
        accept_experiment:$('acceptExperiment').checked});
    } else display(null);
    send(create ? 'projects/create' : 'projects/plan',body,result => {
      display(result);
      if (create) {
        $('projectId').value = result.project_id;
        status('已创建快照，未提交作业。','Snapshot created. No jobs submitted.');
      } else status('请核对计划与差异。','Review the plan and differences.');
    });
  }
  $('plan').onclick = () => project(false);
  $('create').onclick = () => project(true);
  $('reopen').onclick = () => {
    const id = $('projectId').value.trim();
    if (!/^[a-f0-9]{32}$/.test(id)) {
      status('请核对工程 ID。','Check the project ID.',true);
      return;
    }
    display(null);
    send('projects/' + id,null,result => {
      display(result);
      status('已打开冻结摘要。','Frozen summary opened.');
      $('summary').scrollIntoView({block:'nearest'});
    });
  };
  window.openProjectWizard = async token => {
    current = {token};
    $('controls').disabled = true;
    $('site').replaceChildren();
    $('ensembleOptions').hidden = true;
    $('ensemble').length = 1;
    $('checks').replaceChildren();
    $('limits').textContent = '';
    $('task').value = 'quick';
    for (const id of ['bundle','projectId','cores','memory','maxcore','concurrent']) $(id).value = '';
    display(null);
    if (!/^[a-f0-9]{64}$/.test(token)) return failure(403,{});
    await send('sites',null,({sites,preference,preference_invalid}) => {
      current.sites = sites;
      $('site').append(new Option('—',''));
      for (const site of sites) $('site').append(new Option(site.id + ' · ' + site.backend,site.id));
      if (preference && sites.some(site => site.id === preference.site)) {
        $('site').value = preference.site;
        siteDefaults(preference.request);
      } else siteDefaults();
      if (!sites.length) status('没有已登记的站点。','No registered sites.',true);
      else if (preference_invalid) status('已保存的偏好已失效，请重新选择或清除。','Saved preference unavailable. Choose again or clear it.',true);
      else status('已连接本机会话。','Local session connected.');
    });
  };
  window.addEventListener('pagehide',() => {
    current = null;
    resetTasks();
    $('controls').disabled = true;
  });
})();
</script></body></html>"""
