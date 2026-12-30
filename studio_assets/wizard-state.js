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
    renderJourney();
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
    current.check = null;
    renderJourney();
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
