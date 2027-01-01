var STUDIO_ZH_EN={
  'PBS 计算协议':'PBS protocol','V5 · 原有建项与导出':'V5 · standard setup and export',
  'V6.2 · 普通':'V6.2 · standard','V6.2 · 多氢键':'V6.2 · multiple H bonds',
  '每项 CPU 核数':'CPU cores per job','手动核数':'Custom core count','手动设置':'Custom',
  '8 核（默认）':'8 cores (default)','16 核':'16 cores',
  '核数应用于每个 PBS 作业。使用受管向导时须匹配站点批准的资源档。':'Cores apply per PBS job. A managed wizard requires a matching approved allocation.',
  'PBS 候选编号':'PBS candidate ID','DFT 起点上限':'DFT starting structures',
  '导出 V6.2 方案 (.json)':'Export V6.2 plan (.json)','打开 PBS 向导':'Open PBS wizard',
  '只携带一个显式氢三维结构和计算选项。实验表、模型、账户和提交权限均不随方案导出。':'Only one explicit-H 3D structure and calculation settings are exported. No experiments, weights, account or permissions.',
  '已登记站点可在向导载入方案。其他站点请在试用包中执行 bash 00_v62.sh，选择新建工程并输入方案路径。':'Load the plan in a registered PBS wizard or run bash 00_v62.sh in the PBS package, choose New project and enter the plan path.',
  '建项工作台':'Project Studio','报告查看器':'Report viewer','选择任务':'Choose a task',
  '高级设置':'Advanced','环境管理':'Environments','仅建模':'Model only','添加结构，核对编号':'Add structures and check atom IDs',
  '设置迁移':'Transfer settings','恢复上次备份':'Restore last backup','选择导出内容':'Choose settings to export',
  '导出设置':'Export settings','导入设置':'Import settings','确认导入':'Confirm import','确认恢复':'Confirm restore',
  '仅迁移个人设置。工程、样品、凭据和站点权限留在原机。完整工程请用便携 ZIP。':'Transfers only your preferences. Projects, samples, credentials and permissions stay on the original device. Use a portable ZIP for a full project.',
  '选择设置 JSON、旧版 studio_export.json 或预算偏好文件。确认前会显示差异。':'Choose a settings JSON, a previous studio_export.json or a budget preference file to preview changes.',
  '建项参数的导入和导出仅适用于 V5。要保存当前结构、V6.2 模式、溶剂和 DFT 上限，请在第 4 步单独选择「导出 V6.2 方案」。':'Project options are imported and exported for V5 only. To save this structure, V6.2 mode, solvent and DFT limit, choose “Export V6.2 plan” separately in step 4.',
  '界面语言与交付目标':'Language and destination','V5 建项参数':'V5 project options',
  '资源预算偏好':'Resource preferences','下载渠道偏好':'Download channel preference',
  '每组核心数':'Cores per group','每组内存（GiB）':'Memory per group (GiB)','并发组数':'Parallel groups',
  '渠道代号':'Channel','随包组件':'Bundled components','本地介质':'Local media','官方渠道':'Official channel',
  '界面语言':'Language','每组内存':'Memory per group','任务预设':'Task preset','NMR 方法':'NMR methods',
  '溶剂':'Solvent','构象档位':'Budget profile','标定档':'Calibration','构象上限':'Conformer cap','聚类方案':'Clustering profile',
  '预算和渠道仅供新机复核。路径与工具需在目标机重新选择。':'Review budgets and channels on the new device. Select paths and tools there.',
  '对照已保存的设置。未勾选的组保持不变。资源与来源需在环境管理中另行确认。':'Compare with saved preferences. Unchecked groups stay unchanged. Confirm resources and sources separately in Environments.',
  '设置项':'Setting','已保存':'Saved','拟导入':'Incoming','状态':'Status','已跳过':'Skipped',
  '采用建议预算':'Use suggested budget','同时替换当前草稿的 V5 建项参数':'Also replace V5 project options in the open draft',
  '预览设置':'Review settings','旧版建项参数':'Legacy project options','旧版预算偏好':'Legacy resource preferences',
  '恢复全部备份设置':'Restore all backed-up settings','将应用':'Apply','有冲突':'Conflict','待复核':'Review','相同':'Same',
  '需在目标机复核资源。':'Verify resources on the target device.',
  '预算超出当前上限。请复核建议值或跳过资源组。':'Budget exceeds current limits. Review the suggestion or skip resources.',
  '预算在当前上限内，使用前仍需复核。':'The budget fits current limits. Recheck before use.',
  '已保存设置。':'Preferences saved.','已恢复备份。':'Backup restored.',
  '设置格式或参数无效。请核对输入，完整工程请用便携 ZIP。':'Invalid settings or options. Check your input. Use a portable ZIP for a full project.',
  'NMR 方法不可用，请在原设备复核 nmr_methods。':'An NMR method is unavailable. Check nmr_methods on the original device.',
  '设置已变化或确认过期，请重新预览。':'Settings changed or confirmation expired. Preview again.',
  '无法访问个人设置，请检查目录权限与可用空间。':'Cannot access settings. Check directory permissions and free space.',
  '设置已替换，复读失败。请重开核对当前值与备份，必要时恢复，勿直接重试。':'Settings were replaced but could not be verified. Reopen to check current and backup values. Restore if needed. Do not retry blindly.',
  '未找到上次备份。':'No previous backup found.','请至少选择一组设置。':'Select at least one group.',
  '不支持此设置版本。':'Unsupported settings version.','请选择不超过 1 MiB 的 JSON 文件。':'Choose a JSON file up to 1 MiB.',
  '请等待当前工作台操作完成。':'Wait for the current Studio operation to finish.',
  '关闭':'Close','取消':'Cancel',
  '本机计算':'Local calculation','选择已有计算环境':'Use a registered environment',
  '远程 PBS':'Remote PBS','在集群上建项':'Create a project on the cluster',
  '便携导出':'Portable export','保存 ZIP，换机继续':'Save a ZIP and resume elsewhere',
  '批量添加候选':'Add candidate files','批量添加候选 · SDF / PDB':'Add candidates · SDF / PDB',
  '恢复便携包 · ZIP / JSON':'Restore a bundle · ZIP / JSON',
  '核对两份便携 ZIP':'Compare two portable ZIPs',
  '只读比对，不替换当前工程。仅核对 v1 结构、峰表、归属和建项选项。请另核来源与使用许可。':'Read-only comparison of v1 structures, peaks, assignments and project settings. Your current project stays open. Verify provenance and permission separately.',
  '原包':'Original','重导包':'Re-export','清除比对':'Clear comparison',
  '请选择原包和重导包。':'Choose the original and the re-exported ZIP.',
  '正在核对两份 ZIP…':'Checking both ZIPs…',
  '原包核对失败，请检查 ZIP 与大小限制。':'Could not check the original. Verify the ZIP and its size.',
  '重导包核对失败，请检查 ZIP 与大小限制。':'Could not check the re-export. Verify the ZIP and its size.',
  '核对项有差异，请保留两份文件。':'Differences found. Keep both files.',
  '核对项一致，ZIP 字节不同。':'Checked inputs match. ZIP bytes differ.',
  '两份 ZIP 字节一致。':'ZIP files are byte-identical.',
  '查看两份 ZIP 的 SHA-256':'Show SHA-256 for both ZIPs',
  '候选':'Candidates','峰数':'Peaks','归属行':'Assignments','锁定行':'Locked rows',
  '候选及顺序':'Candidate IDs and order','结构文件':'Structure files','峰表与耦合':'Peaks and couplings',
  '信号与原子组':'Signal-to-atom mappings','CH₂ 锁定':'CH₂ locks','建项设置':'Project setting',
  '原包无法恢复的设置':'Original settings excluded on import',
  '重导包无法恢复的设置':'Re-export settings excluded on import',
  '选择候选后下载 ZIP。保存结构、峰表与设置，无需计算环境。':'Select candidates and download a ZIP with structures, peaks and settings. No compute environment required.',
  '建议选用已登记的 WSL 2。首次准备可能需要下载 Linux 和工具，占用磁盘；可跳过并导出 ZIP。':'Use a registered WSL 2 environment. Linux and tool downloads may take disk space. You can skip setup and export a ZIP.',
  '建议选用已登记的 Linux 站点。计算将占用 CPU、内存和磁盘；可跳过并导出 ZIP。':'Use a registered Linux site. Calculations consume CPU, memory and disk. You can skip setup and export a ZIP.',
  '本平台建议导出 ZIP，转到已登记的计算站点。':'Export a ZIP on this platform and move it to a registered site.',
  '跳过本机计算环境。导出 ZIP 后在集群建项，提交后使用集群配额。本页不连接站点。':'Skip local setup. Export a ZIP for the cluster. Submission consumes cluster quota. This page does not connect to a site.',
  '请在独立窗口核对环境。':'Review environments in the separate window.',
  '请从本机桌面应用打开环境管理。此处可继续建模和导出 ZIP。':'Open Environments in the local desktop app. You can still model and export a ZIP here.',
  '首次使用':'Getting started',
  '直接添加结构即可导出。这里不会探测环境或启动计算。':'Add structures to export. No environment checks or calculations run here.',
  '选择运行环境':'Choose environment','跳过，继续建模':'Skip to modeling',
  '交付目标':'Destination','仅建模与导出':'Model and export','本机建项':'Local project','PBS 集群':'PBS cluster',
  '记住本页目标':'Remember destination','清除目标偏好':'Clear preference',
  '已记住此浏览器的交付目标。':'Destination saved in this browser.',
  '浏览器未允许保存偏好。':'Browser storage unavailable.',
  '仅建模与导出。无需 WSL、计算程序或实验峰。':'Model and export without WSL, calculation tools or experimental peaks.',
  'PBS · 导出后待在集群建项。请在登录节点核对下方命令。':'PBS · After export, review the commands below on the login node to create the project.',
  '下载 ZIP 后，在受信宿主打开的建项确认页选择站点、检查预算与计划。':'Download the ZIP. Choose a site and check the budget and plan in the project wizard opened by your trusted host.',
  '练习包只载入结构与配置':'Practice ZIP · structures and settings only',
  '练习 ZIP 请从上方「选择运行环境」载入，以排除示例峰。':'For practice ZIPs, use Choose environment above to exclude example peaks.',
  '目录操作将按旧版 PBS 设置建项，不提交作业。':'Directory creation uses legacy PBS settings. No jobs are submitted.',
  '正在读取数据，请稍候':'Reading inputs. Please wait.',
  '请选择练习 ZIP。':'Choose a practice ZIP.',
  '查看示例峰表':'View example peaks','示例仅供阅读，不写入项目。':'Read-only example, excluded from your project.',
  '拖入一个 HTML 文件核对摘要。确认来源后再预览。':'Drop one HTML file to check its digest. Confirm the source before previewing.',
  '单个 HTML 的配套附件不可用。请打开完整离线目录或已登记报告。本页内嵌的导出功能仍可使用。':'Attachments are unavailable for a single HTML file. Open the full offline folder or a registered report. Embedded exports still work.',
  '备用档 NMR_ctrl · revTPSS/pcSseg-1':'Optional NMR_ctrl · revTPSS/pcSseg-1',
  '常规计算只需 fast 和 acc。备用档已标定，默认关闭。':'Use fast and acc for routine work. The calibrated control is off by default.',
  '① 建项工作台':'① Project Studio','② 报告查看器':'② Report Viewer',
  '结构输入':'Structure Input','候选审阅':'Candidates','实验峰表':'NMR Table','计算与建项':'Compute & Build',
  '跨机便携工作流':'Portable Workflow','导入配置/便携包：':'Import config / ZIP: ',
  '1 · 输入结构与识别手性中心和 E/Z 双键':'1 · Input Structure & Detect Stereocenters / E-Z Bonds',
  '填入三醇示例':'Load Triol Example','或加载本地结构文件：':'Or load local file: ',
  '图上标出 C/H 氢号':'Show C/H Labels','显示全部氢原子编号':'Show All H IDs',
  '渲染并识别立体位点':'Render & Detect Stereocenters','一键勾选非桥头中心':'Select Non-Bridgehead',
  '一键添加桥头联动组（整体同翻）':'Group Bridgehead Centers',
  '分子化学特征与计算建议卡':'Chemical Features & Protocol Advice',
  '请先渲染主结构。':'Render the primary structure first.',
  '采纳推荐构象档位':'Apply Budget Advice','启用多氢键优化与分层选帧':'Enable H-Bond Profile',
  '采用推荐任务':'Apply Task Advice','选用 DP5 单结构质检':'Use DP5 Single Check',
  '添加联动组':'Add Linked Group','（暂无联动组）':'(No linked groups)',
  '可立体翻转双键（E/Z 顺反异构）':'Flippable Double Bonds (E/Z)',
  '请先渲染结构':'Render structure first',
  '2 · 枚举非对映异构体与自定义补充候选':'2 · Enumerate Diastereomers & Custom Candidates',
  '枚举勾选的中心、联动组和双键':'Enumerate Selected Sites','将主结构加入候选':'Add Reference Structure',
  '全选候选':'Select All','取消全选':'Clear Selection',
  '区域/骨架异构体原子编号对齐器':'Regio/Scaffold Atom Alignment Editor',
  '自定义候选':'Custom Candidate','一键 MCS 自动预对齐':'Auto MCS Pre-align','主结构':'Reference','当前候选':'Candidate',
  '候选 ID':'Candidate ID','区域异构体 SMILES 或 3D PDB/MOL 文本':'Regioisomer SMILES or 3D PDB/MOL text',
  '添加自定义候选':'Add Custom Candidate','批量导入本地 3D/2D 结构文件：':'Batch import 3D/2D files: ',
  '3 · 可视化核磁归属填表（可选）':'3 · Visual NMR Assignment Table (Optional)',
  '可视化归属填表':'Visual Assignment Grid','论文 SI 文本 / CSV 快捷导入':'SI Text / CSV Import',
  '下载 experiment.csv':'Download experiment.csv','下载 assignments.csv':'Download assignments.csv',
  '提交方式':'Submission Mode','按当前结构归属（双 CSV）':'Assigned to structure (dual CSV)',
  '独立峰表（无归属 experiment.csv）':'Unassigned peak list (experiment.csv)',
  '仅结构（不含实验数据）':'Structure only (omit experimental data)',
  '仅导出结构，本次不包含实验数据。':'Export structures only. Experimental data will be omitted.',
  '下载原始 ZIP':'Download original ZIP','需核对实验数据':'Check experimental data',
  '保留各候选原锁定状态，点击后统一设置':'Mixed locks. Click to apply one setting to all candidates.',
  '未提供实验峰':'No experimental peaks',
  '解析文献 SI 峰表':'Parse SI Peak List','按输入顺序回填':'Fill in Input Order','按 δ 降序回填':'Fill by Descending δ',
  '填入示例峰表':'Load Example Peaks','或上传峰表 CSV：':'Or upload CSV: ','尚未解析核磁数据':'No NMR data parsed yet',
  '展开解析明细与 CSV':'Expand Parsed Details & CSV',
  '4 · 导出输入或直接建项':'4 · Export Inputs or Create Project',
  'NMR 后处理标定档':'NMR Postprocess Calibration Profile',
  '自标定 · B97-3c / STX150（默认）':'Self-calibrated · B97-3c / STX150 (Default)',
  '官方参数 · Official':'Official Parameters · Official',
  '多氢键分层选帧':'Stratified H-Bond Selection','补充构象名额':'Reserved H-Bond Slots',
  '单点能筛选窗（kcal/mol）':'SP Energy Window (kcal/mol)','任务组合':'Task Preset',
  '展开计算方法和附加模块':'Expand Methods & Modules','NMR 计算方法':'NMR Methods','附加模块':'Optional Modules',
  '构象权重与 ECD 档位':'Conformer Weight & ECD Tier','构象权重':'Conformer Weight',
  'DFT 精修自由能':'DFT Gibbs Free Energy','GFN2 电子能 · 纯快速构象':'GFN2 Electronic Energy · Fast Conformers',
  'ECD 泛函':'ECD Functionals','ECD 引擎':'ECD Engine','ECD 激发态数':'ECD Excited States',
  'ORCA 7（推荐 / 默认）':'ORCA 7 (Recommended / Default)','Gaussian（兼容模式）':'Gaussian (Legacy)',
  '01/02 推荐双泛函（ORCA: CAM-B3LYP + PBE0 / ma-def2-TZVP）':'01/02 Recommended (ORCA: CAM-B3LYP + PBE0 / ma-def2-TZVP)',
  '01 快速单泛函':'01 Single Functional','02 快速单泛函':'02 Single Functional','新项目绝对路径':'New Project Absolute Path','核磁溶剂':'NMR Solvent',
  '分子总电荷':'Total Charge','自旋多重度':'Spin Multiplicity','几何优化与频率':'Geometry Opt & Freq',
  '优化/频率隐式溶剂':'Opt/Freq Implicit Solvent','none · 气相':'none · Gas Phase',
  'CPCM · 跟随所选溶剂（ORCA）':'CPCM · Follow NMR Solvent (ORCA)',
  '高级采样参数（常规任务可保持默认）':'Advanced Sampling Controls',
  '构象聚类方案':'Conformer Clustering','coarse（默认）':'coarse (default)',
  '已恢复以下后处理设置。切换任务预设会重置这些值。':'Restored analysis settings. Choosing a task preset resets these values.',
  '恢复后处理默认值':'Reset analysis defaults',
  '以下后处理设置未恢复。请保留原包，再导出将使用预设值。':'These analysis settings were not restored. Keep the original package. New exports use preset values.',
  'fine（精细聚类）':'fine (fine clustering)','gfn_coarse（仅 GFN 粗聚类）':'gfn_coarse (coarse for GFN only)',
  '最大 DFT 构象数（留空按档位，0=不限）':'Max DFT Conformers (blank=preset, 0=unlimited)',
  'GFN2 能量窗 kcal/mol（留空按档位）':'GFN2 Energy Window kcal/mol (blank=preset)',
  '构象采样引擎':'Conformer Sampling Engine','CREST 隐式溶剂':'CREST Implicit Solvent',
  'OpenConf 补充构象':'OpenConf Extra Conformers','执行模式':'Execution Mode',
  '导出候选与建项配置':'Export Candidates & Config','直接建项（旧版 PBS）':'Create project (legacy PBS)',
  '极性溶剂 / 多供氢基团风险':'Polar Solvent / Multi-H-Bond Donor Risk','应用多氢键方案':'Apply H-Bond Profile',
  '建项前摘要':'Pre-build Summary','待选择候选':'No Candidates Selected','可执行预检':'Ready for Preflight',
  '有构象风险':'Conformer Risk','需修正设置':'Fix Settings','需重新枚举':'Re-enumerate Needed','正在建项':'Building Project',
  '预估计算量 · 候选数 × 构象上限':'Estimated Load · Candidates × Cap',
  '本次计算方案预览 · Methods':'Calculation Plan Preview · Methods',
  '首次迁移 · 选择站点后端并检查环境':'First-Time Migration · Backend Setup & Doctor',
  '一键复制迁移命令':'Copy Migration Commands','已有项目 · 补算方法或更新报告':'Existing Project · Append Methods or Rebuild Report',
  '打包下载便携迁移包 (.zip · 跨机建项)':'Download Portable ZIP (Cross-Machine)',
  '执行导出 / 建项（本地目录）':'Export / Build Locally','（尚未执行）':'(Not executed yet)',
  '报告查看器':'Report Viewer','加载示例诊断报告（预览 2D 残差热图）':'Load Demo Report (2D Error Map)',
  '全屏查看':'Fullscreen','退出全屏':'Exit Fullscreen','未确认':'Unconfirmed',
  '本地建项 · 多调度器/本地 Linux 便携打包 · 仅监听 127.0.0.1 · 不联网不上传 · 2D 编号与导出 3D SDF/PDB 一致':'Local builder · Multi-scheduler / Local Linux portable bundle · 127.0.0.1 only · Offline · 2D labels match 3D SDF/PDB',
  'ANN-PRA 质检':'ANN-PRA Check','J 耦合 Bally–Rablen + DU4':'J Coupling Bally–Rablen + DU4','TDDFT ECD':'TDDFT ECD',
  '模拟核磁谱图':'Simulated NMR Spectra','NOE 空间距离辅助 · 零算力':'NOE Distances · Zero DFT Cost',
  'DP5 自动体检（方法 02 · 出报告前执行 · 不重算量化）':'DP5 Auto Check (Method 02 · Pre-report · No re-DFT)',
  '01 快速单泛函 PBE0':'01 Fast Single-Func PBE0','01/02/03 标准三泛函':'01/02/03 Standard Trio',
  '02 快速单泛函 CAM-B3LYP':'02 Fast Single-Func CAM-B3LYP',
  '02 mPW1PW91/6-311+G** · 高耗':'02 mPW1PW91/6-311+G** · Expensive',
  '04 气相 mPW1PW91/6-31G* · 联动 ANN-PRA':'04 Gas mPW1PW91/6-31G* · ANN-PRA',
  '7 元及以下小环中的双键不直接翻转。':'Double bonds in ≤7-membered rings are not flipped.',
  'ANN-PRA 单结构快速质检 · 04 气相':'ANN-PRA Single-Structure Check · 04 Gas',
  'CPCM 仅适用于 ORCA；Gaussian 路线需保持 none。':'CPCM applies to ORCA only; keep none for Gaussian.',
  'DP5 单结构质检 · 02 屏蔽':'DP5 Single-Structure Check · 02 Shieldings',
  '经济双范式初筛 · 01 DP4+ + 03 STS':'Economy Screen · 01 DP4+ + 03 STS',
  '精准主力 · 02 DP4+ + 03 STS + 04 ANN-PRA':'Standard Core · 02 DP4+ + 03 STS + 04 ANN-PRA',
  '全套常规核磁 · 01–04 + ANN-PRA + J + DP5':'Full Routine NMR · 01–04 + ANN-PRA + J + DP5',
  '全证据发表级 · 01–04 + ANN-PRA + J + DP5 + ECD':'Full Evidence · 01–04 + ANN-PRA + J + DP5 + ECD',
  '纯构象 / 专项谱 · 仅构象底座':'Conformers Only · Ensemble Base',
  '自定义 · 逐项勾选':'Custom · Pick Manually',
  'acetone (丙酮)':'acetone (Acetone)','acetonitrile (乙腈)':'acetonitrile (MeCN)',
  'benzene (苯)':'benzene (Benzene)','chloroform (氯仿)':'chloroform (Chloroform)',
  'dichloromethane (二氯甲烷)':'dichloromethane (DCM)','methanol (MeOH / 甲醇)':'methanol (MeOH)',
  'pyridine (吡啶)':'pyridine (Pyridine)','thf (THF / 四氢呋喃)':'thf (THF)','water (水)':'water (Water)',
  'alpb（跟随核磁溶剂，默认）':'alpb (Follow NMR solvent, default)','none（气相采样）':'none (Gas phase)',
  'crest_gff_gfn2（默认：自动分档 iMTD-GC）':'crest_gff_gfn2 (Default: auto-tiered iMTD-GC)',
  'crest_gfn2_quick（纯 GFN2 快筛备选）':'crest_gfn2_quick (Pure GFN2 fast option)',
  'ultra_rigid（极刚性/快筛，窗口 4.0，上限 6）':'ultra_rigid (Ultra-rigid/fast, win 4.0, cap 6)',
  'rigid（常规刚性，窗口 5.0，上限 10）':'rigid (Standard rigid, win 5.0, cap 10)',
  'flexible（常规柔性，窗口 5.0，上限 15）':'flexible (Standard flexible, win 5.0, cap 15)',
  'very_flexible（高柔性/大环，窗口 6.0，上限 25）':'very_flexible (Very flexible/macrocycle, win 6.0, cap 25)',
  'custom（自定义上限与窗口）':'custom (Custom cap & window)',
  '开启：用 OpenConf 额外生成 ≤50 个构象，合并进同一构象池补漏（默认）':'On: add ≤50 OpenConf conformers to pool (default)',
  '关闭：只用 CREST 采样':'Off: CREST sampling only',
  '按档位默认 (10)':'Preset default (10)','按档位默认 (5.0)':'Preset default (5.0)',
  '默认总数的 1/3':'Default 1/3 of cap','构象搜索规模档位':'Conformer Budget Preset',
  '（决定搜索多少构象、保留多大能量范围）':' (controls conformer count and energy window)',
  '建项进度':'Build Progress','跨电脑便携恢复':'Portable Cross-Machine Restore',
  '· 可在任意电脑恢复上次导出的':'· Restore your last exported',
  '或便携':'or portable','继续编辑':'to continue editing on any PC',
  '峰表录入方式':'Peak Input Mode','光谱模块启用状态':'Spectra Module Status',
  '渲染后显示带编号的 2D 结构，蓝色光晕标出手性中心':'Renders numbered 2D structure with blue halos on stereocenters',
  '勾选独立存疑中心；桥头/稠环碳请通过下方联动组整体同步翻转：':'Check independent stereocenters; link bridgehead/fused carbons below:',
  '联动翻转组（桥头或环连接碳绑定同步正反翻转）':'Linked Flip Groups (sync bridgehead/ring carbons)',
  '输入原子编号，如 7,8,9,13':'Enter atom IDs, e.g. 7,8,9,13',
  '所有枚举候选采用同一 2D 朝向对照':'All enumerated candidates share one 2D orientation',
  '粗张力差仅来自 RDKit ETKDGv3 单构象与 MMFF94s 力场粗优化（无参数时标为 UFF）；用于剔除 >40 kcal/mol 高张力不可能体，非 DFT 自由能，不作构象权重。':'Rough strain comes from single-conformer RDKit ETKDGv3 + MMFF94s (or UFF) optimization to prune >40 kcal/mol implausible geometries; not DFT free energies.',
  '已混入不同连接方式的区域/骨架异构体。请在下方对齐器核对各候选的模型原子号，确认后再导出':'Mixed regio/scaffold isomers detected. Verify model atom IDs below before exporting',
  '补充自定义候选（区域选择性异构体 / 骨架异构体 / 直接提交外部 3D PDB·SDF·MOL 文件）':'Add custom candidates (regioisomers / scaffold isomers / external 3D PDB·SDF·MOL)',
  '例如 regio_B':'e.g. regio_B','粘贴 SMILES 或 PDB/MOL 文本':'Paste SMILES or PDB/MOL text',
  '粘贴 SMILES，或粘贴 MOL/SDF/PDB 结构文本':'Paste SMILES or MOL/SDF/PDB structure text',
  '例如 E:/work/nmr_project':'e.g. E:/work/nmr_project',
  '例如 E:/AI/project/results/comparison_xxx/sample/诊断报告.html':'e.g. E:/AI/project/results/comparison_xxx/sample/report.html',
  '填候选的 1-based 模型原子号；甲基 3H 用分号分隔。MCS 只提供拓扑建议，不判定对称位点及 Ha/Hb 的立体对应。':'Enter 1-based candidate atom IDs (semicolon-separate methyl 3H). MCS suggests topology only—not symmetry or Ha/Hb stereochemistry.',
  '仅提交填有 δ 的启用行；未锁定 CH₂ 默认走':'Submits enabled rows with δ only; unlocked CH₂ uses',
  '，有明确 J/NOESY 证据再勾':'by default; check only with J/NOESY proof',
  '直接粘贴论文 SI 段落，例如：\n13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9\n1H NMR (600 MHz, CDCl3) δ 7.21 (d, J = 8.0 Hz, 1H), 1.02 (s, 9H)':'Paste paper SI NMR text, e.g.:\n13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9\n1H NMR (600 MHz, CDCl3) δ 7.21 (d, J = 8.0 Hz, 1H), 1.02 (s, 9H)',
  '适用于方法 01、02、04 的 DP4+ 和方法 04 的 ANN-PRA 参考。切换无需重算构象。':'Applies to DP4+ (01/02/04) and ANN-PRA (04) reference. Switching requires no conformer re-run.',
  '选择候选与计算条件后，这里显示最终提交摘要。':'Final submission summary appears here once candidates and options are selected.',
  '作业全部完成后会自动生成诊断报告。补齐实验峰表或归属后，可手动更新。':'Diagnostic report is generated automatically after all jobs finish; update manually once NMR inputs are complete.',
  '当前 Studio 安装的站点后端：':'Configured backend for this Studio install: ',
  '。仅显示配置声明，不查询队列；跨机以目标站点配置为准，已有项目继续使用其冻结配置。':'. Shows declared config only (no queue query); target machine config governs execution, and existing projects keep frozen configs.',
  '在目标机的 Auto-ConfoNMR 程序目录操作：Slurm 使用':'On the target Auto-ConfoNMR directory: for Slurm use',
  '，PBS 使用':'and for PBS use',
  '作为':'as',
  '的模板；已有有效配置无需替换。':'template; no need to replace a valid config.',
  '首次配置纯 Linux（含 WSL2 或 Linux 容器）可手动运行':'For first-time local Linux (incl. WSL2/container), run',
  '生成候选配置，或参考':'to generate a candidate config, or copy from',
  '手工填写。初始化写入':'manually. Writes to',
  '，默认不覆盖；使用前请核对软件和资源路径。':', no overwrite by default; verify software & resource paths before use.',
  '在目标机手动运行':'On target host, run',
  '确认后端，运行':'to check backend, then run',
  '检查环境（会加载受信任的站点环境脚本，不提交作业、不改项目）。Studio 不执行这些命令。把报告交给 AI 排错前请核查敏感信息；参见':'to inspect environment (loads trusted site env scripts; no jobs submitted). Studio never executes these commands. Scrub secrets before sharing; see',
  '进入已有项目目录。构象和 01 已算好时，':'Inside an existing project with conformers & 01 done,',
  '会保留 01 并提交缺少的 02。需要同时启用 DP5 时加':'keeps 01 and submits missing 02; add DP5 with',
  '方法已算完、只更新实验数据或报告时，运行':'To refresh experimental data or reports without re-running DFT, run',
  '。已算 02 时可用':'or temporarily enable DP5 with',
  '临时启用 DP5 后处理。':'for postprocessing.',
  '旧项目如无追加命令，可在':'For legacy projects without append flags, in',
  '的':'section',
  '保留原方法并添加 02，例如':'keep existing methods and add 02, e.g.',
  '，再运行原项目的':'then re-run',
  '跨机可下载便携 ZIP。先配置目标站点，再使用包内':'Download portable ZIP for cross-machine use. Configure target site, then run',
  '建项。':'to build.',
  '可免等计算，直接交互体验红线预警、2D 误差热图与多范式投票':'Preview red-line alerts, 2D error maps, and multi-paradigm voting instantly',
  '诊断报告预览':'Diagnostic Report Preview',
  '将任意电脑拷来的':'Drop any offline',
  '拖放到此处，或从下方选择文件 / 填写路径预览':'here, or choose a file / enter path below',
  '输入已变更，请核对后重新导入。':'Inputs changed. Review them before importing again.',
  '输入已变更，请核对后重新导出或建项。':'Inputs changed. Review them before exporting or creating a project again.',
  '以下结果对应更改前的输入，请先核对原目录。':'This result uses the previous inputs. Check the original folder first.',
  '核对单个 HTML':'Check single HTML',
  '只读本机文件，限 32 MiB。核对时不运行脚本，不读取附件。':'Read one local file up to 32 MiB. The check runs no scripts and reads no attachments.',
  '单页 SHA-256':'HTML SHA-256',
  '另选可信来源的 report.sha256，仅比对其中的「诊断报告.html」。文件变动后请重选。预览会在沙箱内运行页面脚本。':'Choose a trusted report.sha256 separately. Only the 诊断报告.html entry is compared. Reselect after changes. Preview runs page scripts in a sandbox.',
  '请选择一个非空的 HTML 文件，限 32 MiB。':'Choose one nonempty HTML file up to 32 MiB.',
  '正在核对单页…':'Checking HTML…',
  '已读取 HTML，未核对附件。':'Only the HTML was read. Attachments were not checked.',
  '单页与来源清单一致。附件未核对。':'HTML matches the source inventory. Attachments were not checked.',
  '单页与来源清单不一致，请向发送方核实。':'HTML differs from the source inventory. Check with the sender.',
  '无法读取单页，请检查文件和 UTF-8 编码。':'Cannot read the HTML. Check the file and its UTF-8 encoding.',
  '核对样品目录':'Check sample folder',
  '核对样品 ZIP':'Check sample ZIP',
  '选择 Studio 导出的单样品原包，限 32 MiB。仅在本机核对，不解压、不打开报告。':'Choose an original single-sample Studio ZIP up to 32 MiB. Checks run locally without extracting files or opening the report.',
  '整包 SHA-256':'ZIP SHA-256',
  '发送方另行提供的 SHA-256':'SHA-256 obtained separately from the sender',
  '尚未核对整包摘要。请从可信渠道获取。':'ZIP digest not compared. Obtain it via a trusted channel.',
  '请完整输入 64 位十六进制摘要。':'Enter all 64 hexadecimal digits.',
  '整包摘要一致。请另核下方的文件和清单。':'ZIP digest matches. Check the files and inventory below.',
  '整包摘要不一致。请勿解压，先向发送方核实。':'ZIP digest mismatch. Keep the ZIP closed and check with the sender.',
  '正在核对样品 ZIP…':'Checking sample ZIP…',
  '报告、附件或清单需复核':'Review the report, attachments or inventory',
  '请选择不超过 32 MiB 的单样品 ZIP。':'Choose a single-sample ZIP up to 32 MiB.',
  '无法核对原包。请检查 ZIP 格式、文件是否齐全和路径冲突。':'Cannot check this package. Check the ZIP format, missing files and path conflicts.',
  '选择直接包含 诊断报告.html 的单个样品目录。只在本机读取报告、引用的标准附件和同级 report.sha256 清单，不上传文件。':'Choose one sample folder containing 诊断报告.html directly. Only the report, linked standard attachments and adjacent report.sha256 are read on this device. No files are uploaded.',
  '查看报告和附件的 SHA-256':'View report and attachment SHA-256 digests',
  '随包清单只能核对包内文件是否一致。请另行取得可信的来源清单，独立比对。':'The bundled inventory checks internal consistency only. Obtain a trusted inventory separately for an independent comparison.',
  '可另选来源清单，与本次读取的 HTML 和链接附件独立比对。文件变动后请重新选择原包或目录。':'Compare a separate source inventory with the HTML and linked attachments just read. Select the ZIP or folder again after any changes.',
  '正在核对随包清单…':'Checking the bundled inventory…',
  '报告和附件与随包清单一致':'Report and attachments match the bundled inventory',
  '与随包清单不一致，请保留原件并核实差异。':'Bundled inventory mismatch. Keep the originals and review the differences.',
  '随包清单路径冲突，请核对 report.sha256 的名称。':'Conflicting bundled inventory paths. Check the spelling of report.sha256.',
  '随包清单无效或无法读取，请检查文件与 2 MiB 大小限制。':'Invalid or unreadable bundled inventory. Check the file and the 2 MiB size limit.',
  '随包清单未列出':'Not in the bundled inventory','内容已变，随包摘要如下':'Content changed. Bundled digest below',
  '清单仅含相对路径和 SHA-256。请另行确认来源和分享范围。比对结果不授予下载权限。':'The inventory contains only relative paths and SHA-256 digests. Verify its origin and permission to share separately. Comparison grants no download access.',
  '保存摘要清单':'Save inventory','比对来源清单':'Compare source inventory',
  '正在比对清单…':'Comparing inventory…',
  '报告和附件与清单一致':'Report and attachments match the inventory',
  '与来源清单不一致，请复核差异':'Inventory mismatch. Review the differences below.',
  '清单超过 2 MiB，无法保存。':'Cannot save an inventory larger than 2 MiB.',
  '清单无效或无法读取，请使用不超过 2 MiB 的原始清单。':'Invalid or unreadable inventory. Choose an original inventory up to 2 MiB.',
  '本机报告缺少此链接':'Not linked in the local report','来源清单未列出':'Not in the source inventory',
  '内容已变，来源摘要如下':'Content changed. Source digest below',
  '仅预览此报告的 HTML':'Preview HTML only',
  '正在核对目录…':'Checking folder…',
  '请重新选择含有唯一 诊断报告.html 的样品目录。':'Choose a sample folder with one unambiguous 诊断报告.html at its root.',
  '报告不可读取。请检查文件与 32 MiB 大小限制。':'Cannot read the report. Check the file and the 32 MiB size limit.',
  '附件均已读取':'All linked attachments read','部分附件需复核':'Review incomplete attachments',
  '未发现附件链接':'No linked attachments found',
  '已读取':'Read','未找到':'Missing','路径冲突':'Path conflict',
  '文件为空、超出 32 MiB 或无法读取':'Empty, over 32 MiB or unreadable',
  '非标准链接，已跳过':'Nonstandard link skipped',
  '本地诊断报告.html 绝对路径':'Absolute path to local diagnostic report HTML',
  '在下方内嵌预览':'Preview Inline','在新标签页打开':'Open in New Tab',
  '生成的 诊断报告.html 本身也是 100% 离线单文件，双击文件同样可打开':'Generated diagnostic reports are 100% offline single files and can be opened directly anywhere',
  '适用 B97-3c 优化。更新方法 01、02、04 的 DP4+ 和 04 的 ANN-PRA 自动参考。不改变 DP5 模型，切换无需重算构象。':'Recommended for B97-3c optimization. Updates DP4+ (01/02/04) and ANN-PRA (04) reference. Leaves DP5 unchanged; no conformer re-run needed.',
  '当前优化方法与自标定条件不同，请留意外推风险。更新方法 01、02、04 的 DP4+ 和 04 的 ANN-PRA 自动参考。不改变 DP5 模型，切换无需重算构象。':'Optimization engine differs from calibration set—mind extrapolation risk. Updates DP4+ (01/02/04) and ANN-PRA (04) reference. Leaves DP5 unchanged.',
  '使用官方位移参数与原有 ANN-PRA 参考规则。不改变 DP5 模型，切换无需重算构象。':'Uses official shift parameters and default ANN-PRA reference rules. Leaves DP5 unchanged; no conformer re-run needed.',
  '未知或无效的标定档，请重新选择。':'Unknown or invalid calibration profile; please re-select.',
  'C ↔ H 原子标号对照（与导出 PDB 一致）':'C ↔ H Atom Numbering Reference (matches exported PDB)',
  '* 甲基 3H 等价兼并，仅列 1 个代表氢标号；亚甲基均列双氢；蓝色框为手性中心':'* Methyl 3H merged (1 representative H shown); both CH₂ protons shown; blue = stereocenter',
  'N/O 供体':'N/O Donors','刚柔性 · 构象档位':'Flexibility · Budget Preset',
  'HALA / 杂原子':'HALA / Heteroatoms','可交换质子':'Exchangeable H','DP5 适用性':'DP5 Applicability',
  '注意':'Caution','常规':'Normal','风险':'Risk',
  '未见 Br/I/Cl/S/P/Si':'No Br/I/Cl/S/P/Si detected',
  '采用 ANN-PRA 快速质检':'Use ANN-PRA Fast QC',
  '链上':'Acyclic','环内':'Ring','桥头':'Bridgehead',
  '勾选为存疑中心':'Mark as uncertain center',
  '当前结构无可翻转双键':'No flippable E/Z double bonds detected',
  '¹³C 碳谱填表':'¹³C NMR Table','¹H 氢谱填表':'¹H NMR Table',
  '模型信号':'Model Signal','类型 / 编号或杂原子':'Type / Atom ID or Heteroatom',
  '文献信号名（可选）':'Lit. Signal Name (optional)','选项':'Options',
  '纳入':'Include','ch2_lock（成对）':'ch2_lock (paired)',
  '选择文件':'Choose File','未选择任何文件':'No file chosen',
  '# 在目标站点的 Auto-ConfoNMR 程序目录分步执行；已有站点配置请保留。':'# Run step by step in the target Auto-ConfoNMR directory; keep any existing site config.',
  '# 配置 Slurm 或 PBS 时，参阅相应模板 config/cluster.slurm.example.json 或 config/cluster.example.json。':'# For Slurm or PBS, refer to config/cluster.slurm.example.json or config/cluster.example.json.',
  '# 仅首次配置纯 Linux 时手动执行：python cluster_config.py init-local（生成候选配置，默认不覆盖）。':'# First-time local Linux setup: run python cluster_config.py init-local (writes candidate config, no overwrite).',
  '# 如需手工配置纯 Linux，参考 config/cluster.local.example.json。':'# For manual local Linux setup, refer to config/cluster.local.example.json.',
  '# 核对 config/cluster.json 后，运行 python cluster_config.py scheduler-type 确认后端。':'# After verifying config/cluster.json, run python cluster_config.py scheduler-type to confirm backend.',
  '# 用 python cluster_config.py doctor --json 检查受信任的站点环境，不提交作业。':'# Run python cluster_config.py doctor --json to inspect the trusted site environment (submits no jobs).',
  '# 环境就绪后修改以下两个目标站点路径，再建项。':'# Once ready, update the two target-site paths below before creating the project.',
  '# 从目标站点的已建项目目录分步执行；已有项目继续使用冻结的站点配置。':'# Run step by step from the existing project directory; existing projects keep their frozen site config.',
  '# 仅当项目使用支持前台模式的 Local Linux 后端，可将下一行替换为 bash 01_submit.sh --foreground。':'# Only for Local Linux backend supporting foreground mode: optionally use bash 01_submit.sh --foreground.',
  '# 等待全部计算完成；可用 bash 02_status.sh 查看状态，再运行下面的比较命令':'# Wait for all jobs to finish (check with bash 02_status.sh), then run the comparison command below.',
  '# 03 出报告前自动运行 DP5；请在目标站点预先配置受信任的运行环境':'# DP5 runs automatically before step 03 report generation; configure the trusted runtime on target host:'
};
Object.assign(STUDIO_ZH_EN,{"本地建项 · 跨机便携打包 · 仅监听 127.0.0.1 · 不联网不上传 · 2D 编号与导出 3D SDF/PDB 一致": "Local projects and portable exports · Loopback only · Consistent numbering across 2D and 3D structures", "无 CH₂": "No CH₂", "采用双档核磁方案": "Use both NMR methods", "手工/区域异构体": "Imported isomer", "纳入计算候选": "Include in calculation", "移除": "Remove", "查看原子编号与 C↔H 对照": "Atom numbers and C↔H mapping", "已填编号通过检查；空白位点需在导出该信号前补齐。": "Entered IDs passed validation. Complete missing sites before exporting their signals.", "主结构信号": "Reference signal", "主结构原子号": "Reference atom", "候选模型原子号": "Candidate atom", "双档 + JHH_fast": "Both NMR methods + JHH_fast", "双档 + JHH_fast + ECD": "Both NMR methods + JHH_fast + ECD", "J 耦合 JHH_fast · pcJ-1": "JHH_fast couplings · pcJ-1", "M01 + M02 双泛函 / ma-def2-TZVP": "M01 + M02 / ma-def2-TZVP", "M01 + M02 + M03 基组对照": "M01 + M02 + M03 basis comparison", "全 TDDFT 激发态数": "Excited states (full TDDFT)", "ECD 实验溶剂（独立 SMD）": "ECD solvent (SMD)", "甲醇": "Methanol", "氯仿": "Chloroform", "乙腈": "Acetonitrile", "水": "Water", "每档屏蔽同时用于 DP4+ 和 STS C，分别报告。": "Each method supplies both DP4+ and STS C. Scores are reported separately.", "屏蔽使用实际溶剂 CPCM。": "Shielding uses CPCM for the target solvent.", "ORCA 7 · 碳氢位移与十类碳标定（默认）": "ORCA 7 · Carbon and proton shifts plus ten carbon environments (default)"});
Object.assign(STUDIO_ZH_EN,{
 '打包下载便携迁移包 (.zip · 跨电脑/集群直接用)':'Download portable project (.zip)',
 'PBS 作业全部完成后会自动生成诊断报告。补齐实验峰表或归属后，可手动更新。':'The report is generated when all jobs finish. Update it after adding experimental data.',
 '若需迁移到集群或其他电脑，推荐直接下载便携 ZIP（内含 cluster_bootstrap.sh，无需手填路径）。':'Transfer the ZIP with cluster_bootstrap.sh to another computer or cluster.',
 '# 在已配置的 Auto-ConfoNMR 程序目录运行；修改以下两个集群路径':'# Run from the configured Auto-ConfoNMR folder after editing both paths.'
});
Object.assign(STUDIO_ZH_EN,{
  "(季碳/无氢): –": "(C without H): –",
  "CSV 峰表已载入并通过结构校验。": "CSV peak list loaded and validated.",
  "例如 4;5;6": "e.g. 4;5;6",
  "例如 D:/project/results/comparison_xxx/sample/诊断报告.html": "e.g. D:/project/results/comparison_xxx/sample/report.html",
  "信号名/归属号": "Signal / assignment",
  "多氢键方案采用 B97-3c / CPCM，标定属于外推。": "B97-3c / CPCM geometries extend beyond the calibration set.",
  "已启用 CPCM 和多氢键分层选帧。请核对构象上限及 NMR 方法。": "CPCM and hydrogen-bond sampling enabled. Check the conformer limit and NMR methods.",
  "快速档项目可用": "For a fast-only project, use",
  "更新实验表后用": "After updating the experiments, use",
  "核种": "Nucleus",
  "追加精确档。": "to add the accurate method.",
  "重新比较。": "to rerun the comparison.",
  "导出 / 建项配置已完成。": "Project configuration exported.",
  "已复制集群迁移命令。": "Cluster commands copied.",
  "命令已选中，请按 Ctrl+C 复制。": "Press Ctrl+C to copy the selected commands.",
  "正在检查输入并生成项目文件…": "Validating input and creating project files…",
  "正在打包跨机便携迁移包 (.zip)…": "Preparing portable ZIP…",
  "解压后在任意有 Auto-ConfoNMR 程序的电脑或集群运行：": "Extract the ZIP and run on a computer or cluster with Auto-ConfoNMR installed:",
  "本次生成包的完整集群执行清单：": "Cluster commands for this export:",
  "请先渲染并识别结构": "Render the structure first.",
  "# 从在目标集群完成配置的项目目录执行": "# Run in the configured project directory.",
  "# 等待全部计算完成；可用 bash 02_status.sh 查看状态，再运行下面的比较命令": "# Wait for completion. Check with bash 02_status.sh before comparing."
});
var STUDIO_PATTERNS=[
  [/^已恢复 (\d+) 条实验峰，待配对$/,'Restored $1 experimental peaks, awaiting assignment'],
  [/^(.+) 的归属未能完整回填。请修正归属，或明确选择仅结构。$/,'Cannot restore $1. Check assignments or select structure only.'],
  [/^(.+)。请修正归属，或明确选择仅结构。$/,function(_,issue){
    var where=issue.split('：')[0];
    return 'Check assignments'+(/[一-龥]/.test(where)?'':' for '+where)+' or select structure only.';
  }],
  [/^CSV 峰表 (\d+) 个 ¹³C · (\d+) 个 ¹H$/,'CSV peaks: $1 ¹³C · $2 ¹H'],
  [/^校验通过：(\d+) 条峰表记录。$/,'Validated $1 peak records.'],
  [/^(.+) 的模型原子号$/,'$1 model atom ID'],
  [/^已从 (.+) 恢复建项配置。$/,'Restored project settings from $1.'],
  [/^已恢复 (\d+) 条实验峰$/,'Restored $1 experimental peaks'],
  [/^已开始下载便携迁移包 (.+)$/,'Downloading $1'],
  [/^已生成跨机便携迁移包：/,'Portable archive: '],
  [/^后续命令：/,'Next command: '],
  [/^完成：/,'Created: '],
  [/^失败：/,'Failed: '],
  [/^打包失败：/,'Packaging failed: '],
  [/^集群迁移文件：([^。]+)。.*$/,function(_,files){return 'Files for transfer: '+files.replace(/、/g,', ').replace('计算方案.md','calculation plan (Markdown)')+'. Check assignments before submission.'}],
  [/^CPCM (.+) · STS C (.+) · DP4[+] STX150 氯仿误差模型。跨溶剂项仅作探索。$/,function(_,a,b){return 'CPCM '+a+' · STS C '+b+' · DP4+ errors from 150 molecules in chloroform. Solvent transfer is exploratory.'}],
  [/^双档分别比较 DP4[+] 和 STS C。(.+)$/,function(){return 'Compare DP4+ and STS C separately. Consider the hydrogen-bond sampling preset for flexible structures with several donors.'}],

  [/^按档位默认 \(([\d.]+)\)$/,'Preset default ($1)'],
  [/^Auto-ConfoNMR (\S+) 建项工作台$/,'Auto-ConfoNMR $1 Project Studio'],
  [/^(.+?) · 重原子 (\d+)（总原子 (\d+)）· 手性中心 (\d+)(?: · 双键 (\d+))?$/,function(_,f,h,t,c,d){return f+' · '+h+' heavy atoms ('+t+' total) · '+c+' stereocenters'+(d?' · '+d+' double bonds':'');}],
  [/^CH₂ 位点（(\d+)）$/,'CH₂ Sites ($1)'],
  [/^(\d+) 个（建议 CPCM）$/,'$1 (CPCM recommended)'],
  [/^(\d+) 个$/,'$1'],
  [/^(\d+) 可旋转键 · (\d+) 环\(最大(\d+)元\) · 推荐 (\S+)$/,'$1 RotB · $2 rings (max $3-membered) · rec. $4'],
  [/^(\d+) 显式原子（上限 < (\d+)）$/,'$1 explicit atoms (limit < $2)'],
  [/^(?:OH|NH|SH) H\d+\(C\/杂\d+\).*$/,function(m){return m.replace(/C\/杂/g,'C/Het').replace(/、/g,', ');}],
  [/^单结构初筛可选 ([\s\S]+)$/,function(_,b){return 'Single-structure screen: '+b.replace(/需要独立 DP5 体检时，可单选方法 02，并提供独立 ¹³C 归属。/g,'For standalone DP5 check, select Method 02 with independent ¹³C assignments.').replace(/检测到多氢键柔性体系，建议启用 (\S+) CPCM \+ 多氢键分层选帧。/g,'Flexible multi-HBD system detected; enable $1 CPCM + H-bond stratified sampling.').replace(/多候选比较建议/g,'Multi-candidate comparison: ').replace(/。/g,'. ');}],
  [/^检测到多氢键柔性体系，建议启用 (\S+) CPCM \+ 多氢键分层选帧。$/,'Flexible multi-HBD system detected; enable $1 CPCM + H-bond stratified sampling.'],
  [/^采用 (.+)$/,'Use $1'],
  [/^原子 (\d+) · (.+)$/,'Atom $1 · $2'],
  [/^环内：(是|否) ｜ 桥头：(是|否)$/,function(_,r,b){return 'In ring: '+(r==='是'?'Yes':'No')+' | Bridgehead: '+(b==='是'?'Yes':'No');}],
  [/^(.+?) · 3H 等价兼并 · 原子 (.+)$/,'$1 · 3H merged · atoms $2'],
  [/^(.+?) · 可交换质子（默认不纳入打分）· 原子 (.+)$/,'$1 · exchangeable H (excluded by default) · atom $2'],
  [/^(.+?) · 原子 (.+)$/,'$1 · atom $2'],
  [/^(\S+) 文献信号名$/,'$1 literature label'],
  [/^(\S+) 实测 δ$/,'$1 experimental δ'],
  [/^当前将运行 ([\s\S]+)$/,function(_,b){return 'Will run '+b.replace(/保留 DFT 精修时，可按需单独加选 J 或 ECD。/g,'With DFT refinement, J or ECD can be added independently.').replace(/每档屏蔽同时用于 DP4[+] 和 STS C，分别报告。/g,'Each method supplies both DP4+ and STS C. Scores are reported separately.').replace(/DFT 构象精修/g,'DFT refinement').replace(/GFN2 快速预筛/g,'GFN2 fast screen').replace(/模拟核磁谱图/g,'Simulated NMR').replace(/NOE 空间距离/g,'NOE distances').replace(/J 耦合/g,'J coupling').replace(/已完成项目可在复用的底座支持下无损追加计算。/g,'Add methods later if the ensemble is unchanged.').replace(/请先勾选至少一项计算内容。/g,'Select at least one computation.').replace(/。/g,'. ').trim();}],
  [/^迁移与建项文件：([\s\S]+)$/,function(_,b){return 'Export & build files: '+b.replace(/实验数据未齐时，诊断报告先展示已完成的计算结果。/g,'If experimental data is incomplete, the report shows finished calculations first.').replace(/已填实验数据，完成后自动生成完整诊断报告。/g,'Experimental data provided; full report builds automatically on completion.').replace(/、/g,', ').replace(/。/g,'.');}],
  [/^模拟核磁谱图：(.+)$/,function(_,s){return 'Simulated NMR: '+(s==='已启用'?'On':'Off');}],
  [/^TDDFT ECD：(.+)$/,function(_,s){return 'TDDFT ECD: '+(s==='已启用'?'On':'Off');}],
  [/^(\d+) × (\d+) = 最多 ([\d,]+) 个构象$/,'$1 × $2 = up to $3 conformers'],
  [/^(\d+) × 不限$/,'$1 × unlimited'],
  [/^构象采样：([\s\S]+)$/,function(_,b){return 'Sampling: '+b.replace(/气相/g,'Gas phase').replace(/开启（最多 50 个补充构象）/g,'On (≤50 extra)').replace(/关闭/g,'Off').replace(/GFN2 能量窗/g,'GFN2 window').replace(/约 2\/3 低能保底，其余按氢键拓扑和重原子 RMSD 补齐/g,'~2/3 low-energy floor + H-bond/RMSD stratified');}],
  [/^几何优化与频率：([\s\S]+)$/,function(_,b){return 'Opt & Freq: '+b.replace(/跳过 DFT；按 GFN2 电子能加权。/g,'Skip DFT; GFN2 electronic weights.').replace(/气相/g,'Gas phase').replace(/单候选 DFT 上限/g,'Per-candidate DFT cap').replace(/估算/g,'est.').replace(/最多/g,'up to').replace(/个/g,'').replace(/不限/g,'unlimited').replace(/无效/g,'invalid').replace(/补充名额/g,'reserved slots').replace(/单点能超过/g,'SP window >').replace(/跳过频率和 NMR/g,'skip freq & NMR');}],
  [/^NMR 屏蔽张量：([\s\S]+)$/,function(_,b){return 'NMR Shieldings: '+b.replace(/气相/g,'Gas phase').replace(/未启用/g,'Disabled').replace(/已启用/g,'Enabled').replace(/仅 ¹³C/g,'¹³C only');}],
  [/^附加谱学与后处理：([\s\S]+)$/,function(_,b){return 'Extras & Postprocessing: '+b.replace(/空间距离辅助/g,'distances').replace(/模拟谱图：启用/g,'Spectra: On').replace(/模拟谱图：关/g,'Spectra: Off').replace(/J：关/g,'J: Off').replace(/NOE：关/g,'NOE: Off').replace(/DP5：关/g,'DP5: Off').replace(/TDDFT ECD：关/g,'TDDFT ECD: Off').replace(/DP5：复用方法 02，比较完成后独立执行/g,'DP5: reuses 02, runs post-comparison').replace(/已锁定/g,'locked').replace(/无/g,'none').replace(/标定：/g,'Calibration: ').replace(/可交换 H：默认剔除非螯合，保留螯合酚羟基\(≥80%\)/g,'Exchangeable H: exclude non-chelated, retain chelated phenols (≥80%)').replace(/甲醇/g,'MeOH').replace(/态/g,' states');}],
  [/^候选：([\s\S]+)$/,function(_,b){return 'Candidates: '+b.replace(/未选择/g,'None').replace(/可旋转键/g,'RotB').replace(/几何优化溶剂：/g,'Opt solv: ').replace(/溶剂：/g,'Solvent: ').replace(/引擎：/g,'Engine: ').replace(/构象档位：/g,'Budget: ').replace(/构象上限：/g,'Cap: ').replace(/按档位默认/g,'preset default').replace(/采样：/g,'Sampling: ').replace(/核磁峰表：/g,'NMR peaks: ').replace(/行/g,'rows').replace(/模式：/g,'Mode: ').replace(/标定档：/g,'Calibration: ').replace(/自标定 B97-3c \/ STX150/g,'Self-calibrated B97-3c / STX150').replace(/官方参数 Official/g,'Official');}]
];
var _sZhText=new WeakMap(),_sZhAttr=new WeakMap();
function setStudioAttr(node,attr,zh){
  if(!node)return;
  var store=_sZhAttr.get(node)||{};
  store[attr]=zh;
  _sZhAttr.set(node,store);
  node.setAttribute(attr,(typeof window!=='undefined'&&window._studioLang==='en')?translateStudioText(zh):zh);
}
function translateStudioText(raw){
  if(!raw)return raw;
  if(raw.startsWith('练习包已排除实验峰数 · '))return raw.replace('练习包已排除实验峰数','Practice peaks excluded');
  var lead=raw.match(/^\s*/)[0],trail=raw.match(/\s*$/)[0],core=raw.slice(lead.length,raw.length-trail.length);
  if(!core)return raw;
  if(Object.prototype.hasOwnProperty.call(STUDIO_ZH_EN,core))return lead+STUDIO_ZH_EN[core]+trail;
  for(var i=0;i<STUDIO_PATTERNS.length;i++){
    var rule=STUDIO_PATTERNS[i];
    if(rule[0].test(core))return lead+core.replace(rule[0],rule[1])+trail;
  }
  return raw;
}
function formatClusterCommands(raw,lang){
  if(!raw)return raw;
  if(lang!=='en')return raw;
  return raw.split('\n').map(function(line){
    return /^# /.test(line)?translateStudioText(line):line;
  }).join('\n');
}
function showFileSelection(input,filename){
  const name=input.closest('.file-pick-wrap')?.querySelector('.file-pick-name');
  if(!name)return;
  name.toggleAttribute('data-no-i18n',Boolean(filename));
  name.textContent=filename||'未选择任何文件';
}
function enhanceFileInputs(){
  document.querySelectorAll('input[type="file"]').forEach(function(input){
    if(input.dataset.styledFile==='1')return;
    input.dataset.styledFile='1';
    var wrap=document.createElement('span');wrap.className='file-pick-wrap';
    var btn=document.createElement('span');btn.className='file-pick-btn';btn.textContent='选择文件';
    var name=document.createElement('span');name.className='file-pick-name';name.textContent='未选择任何文件';
    input.parentNode.insertBefore(wrap,input);
    input.classList.add('file-input-hidden');
    wrap.appendChild(input);wrap.appendChild(btn);wrap.appendChild(name);
    var inLabel=Boolean(wrap.closest('label'));
    if(!inLabel){
      wrap.addEventListener('click',function(e){if(e.target!==input)input.click();});
    }
    input.addEventListener('change',function(){
      var files=input.files;
      if(!files?.length&&input.matches('#practiceZip,#importExportFile'))return restoreBundleLabels();
      showFileSelection(input,files?.length>1?files.length+' files':files?.[0]?.name);
    });
  });
}
function syncReportFrameLang(lang){
  var frame=el('reportFrame');
  if(frame&&frame.contentWindow){try{frame.contentWindow.postMessage({type:'autoconfonmr-set-lang',lang:lang},'*');}catch(e){}}
}
function applyStudioLang(lang,opts){
  lang=(lang==='en')?'en':'zh';
  var prev=window._studioLang;
  window._studioLang=lang;
  document.documentElement.lang=lang==='en'?'en':'zh-CN';
  var btn=el('langToggle');
  if(btn){btn.dataset.lang=lang;btn.textContent=lang==='en'?'中文 / EN':'EN / 中文';btn.setAttribute('aria-label',lang==='en'?'Switch to Chinese':'切换到英文');}
  var walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,{
    acceptNode:function(node){
      var p=node.parentElement;
      if(!p||p.id==='langToggle'||p.id==='clusterCommands'||p.id==='prepareout'||p.tagName==='OPTION'||p.tagName==='TITLE')return NodeFilter.FILTER_REJECT;
      if(/^(SCRIPT|STYLE|CODE|PRE)$/i.test(p.tagName)||p.closest('svg,script,style,code,pre,#clusterCommands,#prepareout,[data-no-i18n]'))return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    }
  });
  var node;
  while((node=walker.nextNode())){
    if(!_sZhText.has(node))_sZhText.set(node,node.nodeValue);
    var orig=_sZhText.get(node);
    node.nodeValue=lang==='en'?translateStudioText(orig):orig;
  }
  document.querySelectorAll('title,option,[placeholder],[title],[aria-label]').forEach(function(item){
    if(item.id==='langToggle'||item.closest('svg,[data-no-i18n]'))return;
    if(item.tagName==='TITLE'||item.tagName==='OPTION'){
      if(!_sZhText.has(item))_sZhText.set(item,item.textContent);
      var tOrig=_sZhText.get(item);
      item.textContent=lang==='en'?translateStudioText(tOrig):tOrig;
    }
    ['placeholder','title','aria-label'].forEach(function(attr){
      if(!item.hasAttribute(attr))return;
      var store=_sZhAttr.get(item);if(!store){store={};_sZhAttr.set(item,store);}
      if(!Object.prototype.hasOwnProperty.call(store,attr))store[attr]=item.getAttribute(attr);
      item.setAttribute(attr,lang==='en'?translateStudioText(store[attr]):store[attr]);
    });
  });
  if(el('pbsProtocol').value!=='v5') renderPbsPlan();
  var cmdBox=el('clusterCommands');
  if(cmdBox){
    if(!cmdBox.dataset.zhCmd)cmdBox.dataset.zhCmd=cmdBox.textContent;
    cmdBox.textContent=formatClusterCommands(cmdBox.dataset.zhCmd,lang);
  }
  var prepOut=el('prepareout');
  if(prepOut&&prepOut.firstChild){
    var text=prepOut.firstChild;
    if(!_sZhText.has(text))_sZhText.set(text,text.nodeValue);
    var original=_sZhText.get(text);
    text.nodeValue=lang==='en'?original.split('\n').map(translateStudioText).join('\n').replace('[新项目名]','[project_name]'):original;
  }
  if(!opts?.skipSave&&prev!==lang){try{localStorage.setItem('autoconfonmr_lang',lang);}catch(e){}}
  if((opts&&opts.forceSync)||prev!==lang)syncReportFrameLang(lang);
}
window.applyStudioLang=applyStudioLang;
(function(){
  var btn=el('langToggle');
  if(btn)btn.addEventListener('click',function(){applyStudioLang(window._studioLang==='en'?'zh':'en')});
  var frame=el('reportFrame');
  if(frame)frame.addEventListener('load',function(){if(window._studioLang)syncReportFrameLang(window._studioLang)});
  enhanceFileInputs();
  var saved='zh';try{saved=localStorage.getItem('autoconfonmr_lang')||'zh';}catch(e){}
  if(saved==='en')applyStudioLang('en',{skipSave:true,forceSync:true});else window._studioLang='zh';
})();

var languageObserver=new MutationObserver(function(changes){
  if(window._studioLang!=='en'||!changes.some(function(c){return Array.from(c.addedNodes).some(function(n){return n.nodeType===1||/[一-龥]/.test(n.textContent)})}))return;
  languageObserver.disconnect();
  try{applyStudioLang('en',{skipSave:true})}finally{watchStudioText()}
});
function watchStudioText(){languageObserver.observe(document.body,{childList:true,subtree:true})}
watchStudioText();
