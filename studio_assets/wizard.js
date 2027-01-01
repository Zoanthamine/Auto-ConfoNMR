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
{{tasks.js}}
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
    if (current?.sourceView) renderSources(current.sourceView);
    renderTasks();
    renderEnvironment();
  };
{{wizard-state.js}}
{{wizard-requests.js}}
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
  $('task').onchange = () => { $('checks').replaceChildren(); current.check = null; renderJourney(); };
  for (const id of ['cores','memory','maxcore','concurrent']) $(id).oninput = changed;
  $('bundle').oninput = () => {
    if (!current?.record) return;
    display(null);
    status('便携包已更改，请重新预览。','ZIP changed. Preview the inputs again.');
  };
  for (const id of approvals) $(id).onchange = updateConsent;
  $('probe').onclick = () => {
    $('checks').replaceChildren();
    if (selected()) send('sites/probe',{site:$('site').value,task:$('task').value},result => {
      current.check = result.status;
      renderJourney();
      add($('checks'),'strong',result.status);
      if (result.status !== 'ready') {
        add($('checks'),'p',t('所选用途仍需核实。请核对下列工具及站点来源，修复后重新检查。不会自动启动计算。',
          'Check the listed tools and site sources for this task, then check again. No calculations start automatically.')).className='warning';
      }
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
{{local-setup.js}}
{{environment.js}}
})();
