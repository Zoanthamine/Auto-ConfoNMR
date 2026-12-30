# 从候选结构到可核验报告

先用合成数据回答两个问题。改 DP4+ 的公式，该改哪个文件？如果候选显示 `complete`，为什么工作台仍然拒绝重发报告？两项练习共用[一个测试文件](../tests/test_compute_guide.py)，在临时目录运行，无需私人样品、实际计算软件或队列。

本文描述当前仓库。**现行接口**可在调用方和回归测试中核对。**内部实现**包括下划线开头的入口、工作进程身份与锁，仅供追踪。**协作建议**供贡献者评审变更时参考。旧版协作草稿仅供追溯，不构成接口承诺。

## 先找模块

仓库按模块化单体组织。六边形架构中的端口描述应用需要的能力，宿主在不同运行环境中接上适配器。下图展示各层的职责。工具执行时的调用方向见下一节。

~~~mermaid
flowchart TB
    H["宿主与入口 · 桌面工作台、WSL、PBS"]
    subgraph M["模块化单体"]
        A["适配器 · 台账、进程、调度器、报告存储"]
        P{{"应用端口"}}
        U["应用 · 建项、候选循环、核验"]
        D["领域 · 计量、统计、格式"]
        A -->|实现| P
        U -->|使用| P
        U -->|调用| D
    end
    H -->|装配| A
    H -->|调用| U
~~~

- **科学维护者**可从领域层的[配置](../science_config.py)、[格式](../science_formats.py)、[统计](../shift_statistics.py)、[采样化学](../sampling_chemistry.py)读起。领域只依赖领域内的项目代码，不能反向导入工作台、队列或应用编排。
- **平台维护者**可从[桌面宿主](../desktop_host.py)、[工作台建项](../studio_projects.py)、[任务编排](../studio_runs.py)、[受管服务](../managed_service.py)和[调度适配器](../ledger_dispatch.py)读起。应用通过端口使用平台能力，避免在计算函数中读取宿主会话或选择队列。
- **双方共同评审**[候选计算](../nmrflow.py)、[证据核验](../candidate_evidence.py)和[报告发布](../managed_publication.py)的边界。改共享函数前先写明输入、输出、单位和失败例子，在一个实现中修改，用旧入口和新入口回归。

以[模块分层表](../tests/architecture/modules.csv)和[分层检查](../tests/layer_guard.py)为准。一个文件所在层描述它的依赖责任，同一科学问题可能涉及多个层。

## 追踪一次执行

~~~text
工作台 → 校对候选、有效配置与预算 → 确认建项 → 冻结 → 单独确认提交
  ├─ Linux 本机 → 台账受理 → 受管工作进程 ──────────┐
  ├─ Windows → 受信 WSL 通道 → 同一 Linux 流程 ───┤
  └─ PBS 正式工程 → 调度器 → 工作节点核对分配 ──────┤
                                              ↓
       已授权作用域 → nmrflow.execute → 逐项 run_candidate
                         ↓                  ↕
            候选结果元组与磁盘证据     science_runtime → 工具适配器
                         ↓
       独立核验 → 发布前复核 → 报告版本与附件清单 → 交付
~~~

1. **本机 Linux**。工作台的[引擎](../studio_engine.py)把用户的操作交给受管服务。沿[Linux 适配器](../managed_linux.py)、[宿主](../managed_host.py)到 [managed_v5](../managed_v5.py)。工作进程核对台账、站点、冻结工程、运行与尝试、候选和进程身份后进入当前候选的作用域。
2. **Windows 经 WSL**。[通道](../wsl_channel.py)与[任务适配器](../wsl_jobs.py)把请求送到 [Linux 入口](../wsl_entry.py)。计算权限仍取决于 Linux 侧的受理与调度。网络或通道中断时先按原请求查账，避免重复派发。
3. **正式 PBS**。查看 [run_nmr.pbs](../run_nmr.pbs)、[工作流命令行](../workflow_cli.py)和 [run_pbs](../workflow_execution.py)。工作节点核对已接收作业号、所属账号、节点与槽位、工程、候选范围和锁。整批执行成功后先释放候选锁再调用收尾，单个 `--candidate` 延后发布。向导的[模拟站点](site-simulation.md)只用于验证交互，无法产生真实分配。
4. **共同入口**。`nmrflow.execute` 按 `cfg["candidates"]` 原始顺序筛选已授权候选。例如配置 A、B、C，请求 C、A，结果依次为 A、C。每次调用返回元组，即使只处理 A，仍是 `(CandidateResult(...),)`。每项的 `candidate` 是候选名，`state` 是指向 `state.json` 的 **Path**，`conformers_sha256` 是构象清单的字节摘要。中途抛错时保留先前完成的证据，调用方不能把部分成功当作整批完成。
5. **内部实现**。`run_candidate` 通过 [science_runtime.current](../science_runtime.py) 取得当前进程、线程与候选范围内已绑定的运行时。[sampling](../sampling.py) 和 [orca7](../orca7.py) 通过 `command`、`run_orca` 调用工具适配器。退出作用域即撤销绑定。`_scope`、`_bind` 由平台提供。单独提供 `job.json`、复制脚本、调用 `check` 或 `post` 都不会取得执行授权。

对照[执行凭据说明](science-execution.md)与 [BatchTests.test_whole_batch_returns_evidence_and_callbacks_only_after_unlock](../tests/test_execution_scope.py)。后者用模拟分配检查 A、B、C 的顺序和解锁后的回调。

## 判断结果能否复用

先分清计算的对象、工程的批准范围和报告的输入。三者分别核对。

| 问题 | 从哪里读 | 何时停下来复核 |
| --- | --- | --- |
| 算的是哪个候选 | `job.json` 的候选 ID、输入、有效配置，`sampling/atom_map.json` 的 `input_serial`、`calculation_atom` 和元素 | 编号从 1 开始。改变显式氢、原子顺序、键级、手性、电荷或多重度时需重新核对结构、映射与归属。同名文件不足以证明相同 |
| 旧计算能否接着用 | [计算身份](../candidate_identity.py)与 `state.json.identity`。核对候选、`calculation_config`、`input_sha256`、适用的同名 SDF 摘要、资源摘要与分阶段输入输出回执 | 结构原始字节、模板、程序、路径或方法变化时，按原规则重新判断。只接受实现明确允许的增量扩展。不能用科学配置相近替代续算核验 |
| 这次允许做什么 | [建项](local-project.md)时的预览、`plan.json`、站点与项目冻结号 `freeze_id`，以及之后的运行和尝试 | 修改冻结内容、换站点或复制工程后重新预览并确认。冻结号关联获准工程，不能充当候选摘要或执行许可 |
| 这份报告来自什么 | [发布清单](../report_store.py)的输入、候选证据、样品、实验表与归属、分析参数、版本、文件及附件摘要 | 只改分析或配对时先复查计算证据和允许的报告入口，按新输入重发。保留原冻结工程及老版本，禁止手改封存文件或套用旧排名 |

**快筛**使用 GFN2 电子能。以 Hartree 存储能量，按设定温度 K 计算[电子能布居](../conformer_exports.py)，相对能量以 kcal/mol 展示。`records` 中的 `weight` 在当前保留的构象集合内求和为 1。快筛的 `dft_selected` 为 0，`nmr_ids` 为空。布居未含热力学与熵校正，无法当作精修后的自由能布居。

**精修**可从结构开始，也可用[已核验的完整 GFN2 集合](verified-ensemble.md)另建精修工程并跳过采样。后者需逐候选核对原始 XYZ、同名显式氢 SDF、原子顺序、帧数、能量和来源摘要。报告导出的 Top-N 不能替代完整来源。精修由 `nmrflow.populations` 按合格的计算子集和 Gibbs 自由能得到布居。`ensemble_total`、`dft_selected`、通过频率等筛选的记录及 `nmr_ids` 各有范围，保留每项排除原因。

**从快筛升级**时在向导中选原本机工程的 `job.json`。[quick_upgrade.read](../quick_upgrade.py) 读取原冻结记录、计划和每个候选的采样证据，派生完整来源。确认时再次核对来源和冻结号，只把确认过的数据写入宿主私有目录。原工程保持不变。参考 [Upgrade.test_preview_consent_change_and_full_ensemble](../tests/test_quick_upgrade.py)。

**核对分母**。若合格记录权重为 0.6、0.3、0.1，仅前两项进入性质计算，则 `coverage_within_computed_ensemble` 为 0.9，`nmr_weight` 依次为 2/3、1/3。它们只覆盖已算合格子集中的 90%，不能推断整个构象空间覆盖率。见 [RefinedTests.test_rejections_and_coverage_have_different_denominators](../tests/test_recovery_evidence.py)。

**预测与配对**是另一项选择。沿 [postprocess](../postprocess.py) 查加权屏蔽与位移（ppm）、J（Hz）、NOE 距离（Å）。零峰冻结只允许预测，不给实验排名。比较时分别核对样品、候选、实验表与原子归属。`auto_sorted_unassigned` 仅作探索，必须保留自动匹配标识。多个候选间的相对概率不能单独证明结构正确。

## 练习一　找到公式修改点

在仓库根目录，用隔离的 Python 3.12 环境执行。依赖已准备好时直接运行第二条命令。

~~~sh
python -m pip install -r requirements.txt scipy
python -B -X utf8 -m unittest discover -s tests -p "test_compute_guide.py" -v
~~~

确认输出包含 `StatisticsLesson.test_shared_dp4plus_and_missing_signal` 和 `ReceiptLesson.test_quick_candidates_through_publication_and_missing_receipt` 两项及 `OK`。空发现、跳过或导入错误都需要先检查工作目录、测试名和解释器依赖。夹具刻意隔离 OpenConf，允许出现回退到 CREST 夹具的提示。两项均使用合成输入。

1. 在 [postprocess.py](../postprocess.py) 搜索 `dp4plus`，沿导入读到 [shift_statistics.py](../shift_statistics.py)。练习用 `assertIs` 验证新旧名称指向同一个函数对象，再核对函数的源文件。
2. 阅读 `_branch_fits` 和 `dp4plus`。A、B 各给三个 sp³ 碳信号，实验位移为 10、25、60 ppm，合成屏蔽值为 200 减实验位移。练习参数只用于验证对称性。以实验位移为自变量拟合计算位移，反算校正后误差，汇总对数似然并在候选间归一化。两者 `all_combined` 各得 50%。
3. B 只保留两个信号。该核种无法在所有候选上拟合，C 的状态变为 `insufficient_signals`。没有其他可比核种时概率表为空。若要改误差模型，在 `shift_statistics.py` 改共享实现并补数值与拒绝回归，保留旧入口。

旧名可按下表继续追踪。用 [ScienceBoundaryTests.test_legacy_names_keep_the_shared_implementations](../tests/test_science_boundary.py) 核对函数对象，用 [SampleReplay.test_wrong_sample_scope_blocks_publication_even_with_updated_file_hash](../tests/test_sample_replay.py) 核对错误统计结果的发布拒绝。

| 原调用文件 | 查找这些名字 | 当前实现 |
| --- | --- | --- |
| [postprocess.py](../postprocess.py) | `dp4`、`dp4plus`、`sts`、`linear_fit`、`log_student_tail` | [shift_statistics.py](../shift_statistics.py) |
| [nmrflow.py](../nmrflow.py) | `calculation_config`、`resolve_ch2_pairing`、`is_additive_config_extension` | [science_config.py](../science_config.py) |
| [nmrflow.py](../nmrflow.py) | `gaussian_read`、`orca_read`、`orca_ecd_read`、`select_ensemble`、`rms`、`xyz_text` | [science_formats.py](../science_formats.py) |
| [sampling.py](../sampling.py) | `filter_rdkit_chemistry`、`filter_stereochemistry`、`sdf_reference` | [sampling_chemistry.py](../sampling_chemistry.py) |
| [ecd.py](../ecd.py)、[coupling.py](../coupling.py) | `parse_orca_transitions`、`parse_transitions`、`parse_fc` | [science_formats.py](../science_formats.py) |

## 练习二　沿候选追到附件

沿 [ReceiptLesson](../tests/test_compute_guide.py) 的断言读一遍即可复现。其基类 [FlowCase](../tests/test_recovery_flow.py) 自动创建临时工程和台账，使用 A、B 两份合成结构、`conformers_only` 与 `gfn2_energy`。[工具夹具](../tests/managed_host_case.py) 提供原始输出，候选逻辑、回执写入、核验与发布走仓库实现。**不要在实际工程里删除回执。**

1. 每个受理候选各执行一次。观察到两个单项元组。沿 `result.state` 读取 `过程文件/A/state.json`，核对 `status` 为 `complete`，`conformers_sha256` 同时匹配返回值和 `conformers.json` 实际摘要。B 同理。
2. 从 `conformers.json` 查 `weight_model` 为 `gfn2_electronic_energy`，权重和为 1，性质列表为空。把 `sampling/receipt.json` 的 `source_sha256`、`output_sha256` 分别与 `inputs/A.sdf` 和该候选的 `sampling/gfn2.xyz` 原始字节核对。独立核验还会检查各阶段回执、内容和权重。
3. [受管恢复](../managed_recovery.py)给出 `verified` 为 A、B。[本机发布](../managed_reports.py)要求所有冻结候选核验通过，持锁重查工程与封存摘要。沿 `results/latest.json` 的 `version` 到 `results/<version>/manifest.json`，复算 `manifest_sha256`。按 `attachments` 定位 `single/module_exports/conformers/A/populations.csv`，再核对 `files` 中该文件的 SHA-256。版本号由程序生成，每次可以不同。
4. 测试只在一次性工程中移除 B 的 `sampling/receipt.json`。`candidate_complete` 仍返回真，因为状态与构象清单仍匹配。重发必须抛出 `ValueError`，旧 `latest.json` 字节保持不变，工具调用数也不变。由此可见，候选完成标记只回答局部问题。

**遇到失败先判定断点。** 执行结果未明时先[查账](local-reconciliation.md)。确认失败且获准重试后，只恢复允许的候选。缺回执或摘要不符时保留现场，复查原始证据，无法证明有效时由平台按[恢复流程](candidate-recovery.md)决定重算范围。证据完整但核验或发布中断时只重做该步骤。版本完整而附件传输中断时，按[报告发布与交付](report-publication.md)核对原版本并补传缺件。

## 提交改动前

1. 新增模块先查[依赖表](../tests/architecture/modules.csv)、[运行文件分类](../tests/architecture/runtime.csv)和[冻结文件](../runtime_files.py)。逐项核对[工程快照](../distribution/manifests/snapshot.json)、[桌面](../distribution/manifests/desktop.json)、[远端](../distribution/manifests/remote.json)清单及[供应链检查](supply-chain.md)。仅把模块加入需要它的载荷，避免把宿主台账带进冻结工程。
2. 改接口、身份、权重口径或回执字段时先写旧格式的只读测试和损坏反例，再更新读取器，最后改写入器。请平台维护者一起确认版本、失效条件和回退路径。旧工程保留原快照，不覆盖原文件续算。
3. 在练习命令之外执行以下检查。分层失败时查第一条反向依赖，改用端口。旧名失败时查导入与共享实现。清单失败时核对分发范围和来源，再按构建流程更新，禁止放宽检查来消除报错。

~~~sh
python -B tests/layer_guard.py --json
python -B -X utf8 -m unittest discover -s tests -p "test_science_boundary.py" -v
python -B -X utf8 -m unittest discover -s tests -p "test_supply.py" -v
~~~
