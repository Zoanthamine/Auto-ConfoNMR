  function sourceIssue(code){
    const messages={
      sources_format:['请检查 JSON 语法、必填字段和 16 KiB 大小限制。','Check JSON syntax, required fields and the 16 KiB size limit.'],
      sources_access:['配置不可访问。请核对个人配置目录的权限和位置。','Check your personal configuration folder and permissions.'],
      sources_duplicate:['请移除重复的字段。','Remove the duplicated field.'],
      sources_version:['请使用第 1 版来源配置。','Use version 1 of the source preferences.'],
      sources_unknown:['有未识别的字段。请按示例修改，不要添加网址或命令。','Unknown field. Follow the example without adding URLs or commands.'],
      sources_value:['选项或本地路径无效。请按示例修改并重新读取。','Invalid choice or local path. Edit the file and reload it.'],
      sources_changed:['来源或文件已变化。请重新读取并复核，再检查本机。','The source or file changed. Reload, review, then check the host again.'],
      sources_exists:['文件已存在。请重新读取，原件未被覆盖。','File already exists. Reload it. The original was preserved.'],
      sources_missing:['请先创建示例，再打开配置位置。','Create the example first to open the configuration folder.'],
      media_unavailable:['无法读取离线包。请检查介质，或改用随包组件。','Check the local archive or return to the bundled kit.'],
      media_mismatch:['离线包与当前桌面不匹配。请选择原版计算包。','Wrong archive. Select the exact compute kit for this desktop.'],
      web_unavailable:['当前 WSL 不支持该下载选项。可用默认渠道或选择已核实的实例。','Web download is unavailable. Use the default channel or a verified instance.'],
      system_offline:['请由管理员离线准备 WSL，完成后重新检查本机。','Ask your administrator to prepare WSL offline, then check the host.'],
      distro_offline:['请选择已核实的 Ubuntu 实例，或由管理员离线准备后重检。','Select a verified Ubuntu instance or have one prepared offline, then check again.'],
      register_unknown:['发行版注册结果待核实。检查本机并核对原实例，不要重复注册。','Registration is unresolved. Check the original instance. Do not register it again.'],
      system_unknown:['系统安装结果未知。请先检查 Windows 组件与重启状态，勿重复安装。','Check Windows features and restart status before proceeding. Do not repeat installation.'],
      certificate:['证书核验失败。先核对安装结果，勿重复请求。请管理员检查时间、代理与证书。','Certificate verification failed. Verify the installation before retrying. Ask your administrator to check the clock, proxy and certificates.'],
      network:['网络不可用。先检查本机并核对原请求结果，勿重复安装。可另行离线准备。','The network is unavailable. Check the host and original request before trying again. Offline preparation is available.'],
      timeout:['等待超时。先检查本机并核对原请求结果，勿重复安装。','Timed out. Check the host and original request. Do not repeat installation.'],
      policy:['组织策略限制 WSL，请联系管理员。','WSL is restricted by policy. Contact your administrator.'],
      access_denied:['Windows 拒绝访问。请核对账号权限和组织策略。','Access denied. Check your Windows account permissions and organization policy.'],
      elevation_declined:['已取消系统授权。可稍后重新检查并确认。','Elevation cancelled. Check the host and confirm again later.'],
      elevation_failed:['系统授权失败。请核对管理员权限。','Elevation failed. Check administrator permissions.'],
      features_unavailable:['无法读取系统组件和虚拟化状态，请核对系统权限。','Cannot check Windows features and virtualization. Check system permissions.'],
      wsl_unavailable:['无法核实 WSL 服务。请检查 Windows 组件。','Check Windows features. The WSL service status is unknown.'],
      vmp_unavailable:['虚拟机平台不可用。请检查系统组件与重启状态，保留已有实例。','Virtual Machine Platform is unavailable. Check Windows features and restart status. Keep existing instances.'],
      virtualization:['未检测到虚拟化支持，请管理员检查固件设置。','Virtualization unavailable. Ask your administrator to check firmware settings.'],
      registration_pending:['注册信息尚未一致，请等待并重新检查本机，勿重复注册。','Registration is still pending. Wait and check the host again. Do not register twice.'],
      invalid_journal:['恢复记录不完整。请核查原实例，勿重复安装。','Recovery record incomplete. Check the original instance. Do not install again.'],
      archive_changed:['原包已改变，请重新选择与桌面匹配的可信离线包。','The archive changed. Locate the verified matching offline kit again.'],
      busy:['另一窗口正在处理。请等待完成，再检查本机。','Another window is working. Wait, then check the host again.'],
      windows_space:['Windows 个人目录所在卷空间不足。请清理后重新检查本机。','Free space on the Windows profile volume, then check the host again.'],
      unsupported_launcher:['当前 WSL 无法独立注册新实例。请选择可核实的已有实例，或请管理员协助。','This WSL cannot register a separate instance. Select a verified instance or contact your administrator.'],
      launcher_missing:['找不到 WSL 启动入口。请检查 Windows 组件。','WSL launcher missing. Check Windows features.'],
      low_space:['请检查计算盘可用空间，包括解压、回退和运行空间。','Check free space for extraction, rollback and runtime files.'],
      missing_kit:['请重新打开含匹配 compute.tar.gz 的已核准离线包。','Reopen the full verified offline installer containing compute.tar.gz.']
    };
    return Object.hasOwn(messages,code)?t(...messages[code]):'';
  }
  function sourceSummary(s){
    if(!s.valid)return [s.field,sourceIssue(s.code)].filter(Boolean).join(' · ');
    const labels={default:t('默认','Default'),web:t('官方网络','Official web'),offline:t('另行离线准备','Prepared offline'),
      bundled:t('随包','Bundled'),local:t('本地介质','Local media'),official:t('官方渠道','Official channel')};
    const parts=[labels[s.components],s.media,s.media_id];
    if(s.windows??current.sourceView?.windows)parts.push('WSL · '+labels[s.system],'Ubuntu · '+labels[s.distro]);
    return parts.filter(Boolean).join(' / ');
  }
  function renderSources(s){
    $('sourcePath').textContent=s.path;
    $('sourceWindows').hidden=!s.windows;
    $('sourceLinux').hidden=s.windows;
    $('sourceCurrent').textContent=sourceSummary(s);
    const hint=$('sourceHint');
    hint.className=s.valid&&!s.changed?'muted':'error';
    hint.textContent=!s.valid?t('已暂停相关安装，仍可建模。','Setup paused. Modeling is still available.')
      :s.changed?sourceIssue('sources_changed')
      :s.suggested?t('迁移的渠道偏好仅供复核，尚未更改本机来源。','Imported preference only. Your sources have not changed.')+' '+s.suggested
      :s.exists?'':t('当前使用默认值，不需要创建文件。','Defaults are in use. No file is required.');
    $('webAvailability').textContent=current.webDownload===true?'':t(
      '检查本机并确认 WSL 支持安装时使用官方网络下载后，才能选择该方式。','Check the host to confirm web download is supported for installation.');
    const choice=id=>$('localSources').querySelector('[data-choice="'+id+'"]');
    choice('create').hidden=s.exists||!s.valid;
    choice('folder').hidden=!s.exists;
    choice('reset').hidden=!s.exists||!s.revision;
    choice('local').hidden=!s.kit;
    choice('web').disabled=current.webDownload!==true;
  }
  function budgetComparison(budget,facts){
    const summarize=r=>r.cores+' CPU · '+(r.memory_bytes/GiB)+' GiB · ×'+r.concurrent+' · MaxCore '+r.orca_maxcore_mb+' MB';
    facts(t('迁移的偏好（仅供复核）','Imported preference (review only)'),summarize(budget.requested));
    if(budget.state==='over') facts(t('超出本机上限','Exceeds local capacity'),
      budget.suggestion?summarize(budget.suggestion):t('请重新配置预算','Review the budget'));
    else facts(t('偏好复核','Preference review'),budget.state==='fits'
      ?t('符合上限，仍按本机方案确认','Within limits. Confirm the local plan separately.')
      :t('待核对本机资源','Awaiting host diagnostics'));
  }
