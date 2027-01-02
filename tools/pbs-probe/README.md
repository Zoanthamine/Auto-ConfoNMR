# PBS 慢作业诊断

## 首轮只读已有工程

6.2 新增逐构象 xTB 调用、SPH 与低能虚频补救，整项耗时会随工作量增长。早期快照在每条命令前后重建项目视图，`2cb9ec5` 已关闭 6.2 的逐次刷新。相同输入的初次 ORCA Freq 暂未发现统一降核的证据。节点可用 CPU、争用和存储仍需实测。xTB 的 `ratio c/w` 是 CPU 时间除以墙钟时间，在途的 `estimated wall time` 可能偏离最终时间。

**只需本目录的 `probe.py` 和 Python 3.9+ 标准库。** 可将这一个文件放到能读取项目的主机，在工程外运行。无需安装 Auto-ConfoNMR、申请计算节点、修改冻结文件或重算。扫描器不执行工程代码，不联网，不上传。

1. 先选一个异常工程。如有正常工程，优先同一分子、协议、参数、核数和缓存条件。项目根目录应含 `job.json` 或 `job_compute.json` 及项目内的原始计算输出。只有 HTML、结果副本或指向其他机器的绝对路径时，取数可能不完整。
2. 在工程外的新工作目录内，按手头数据**任选一条**。把示例路径改成实际路径。大工程建议在作业结束后扫描一次。

```bash
python3 -I -B probe.py collect --slow "/path/to/slow" --normal "/path/to/normal" --out acn-report
```

只有异常工程也可以运行。

```bash
python3 -I -B probe.py collect --slow "/path/to/slow" --out acn-report
```

3. **请通过约定的私下渠道回传 `slow.json` 和有对照时的 `normal.json`。** 附一行说明，写明申请核数、异常字段原名、正常值与异常值及单位、是否是最终耗时、是否续算。我们可自行生成 `compare.json`。请勿在公开的 PR、评论或 CI 日志里上传现场输出。

### 自动化约定

- 入口为同一个 `collect` 命令。只传已有的项目路径，缺少正常工程时省略整组 `--normal` 参数。指定工程外、尚不存在的输出目录，父目录需存在。默认目录为当前路径下的 `acn-report`。已有目录和重复输入会被拒绝。每次采集使用不同输出目录。
- 退出码 0 时 stdout 为一份 `acn-collect-1` JSON。按 `files` 在输出目录中读取生成物，`review_for_return` 列出可供人工核对的回传文件。若 `no_stage_logs` 非空，请核对对应工程的计算目录。非零退出时检查本机 stderr，忽略不完整结果。工具不自动发送任何内容。
- 单工程文件采用 `acn-scan-1` 结构。双工程额外生成 `acn-comparison-1` 格式的 `compare.json`，方向为异常除以正常。已有文件可直接运行 `python3 -I -B probe.py compare normal.json slow.json`，结果写到 stdout。原有 `scan PROJECT` 也继续输出单个 JSON。
- JSON 不包含分子坐标、能量、原始日志、完整路径、账号或原始作业号。文件摘要、工作量和计时仍能关联不同记录，请按站点要求审阅。不要转发原始工程、环境文件、stderr、完整 qstat 或注册信息。
- 首轮到此结束。只有需要进一步定位且另获站点授权时，才使用[第二轮自动化入口和回传清单](FIELD.md)及[节点复测与观察说明](ADVANCED.md)。自动化首轮不运行其他脚本，不执行 qsub。

### 维护者验证

从仓库根目录运行 `python3 -B -m unittest discover -s tools/pbs-probe -v`。Linux 和 Windows CI 在安装应用依赖前独立执行这组测试。测试使用临时工程和模拟节点，不依赖科学软件或 PBS。

### 如何读结果

| 位置 | 含义 |
|---|---|
| `workflow.matching_reference`、`refresh_hint` | 按几个关键文件与本地参考提交配对。`null` 表示不能确认。`per_event_likely` 且协议为 6.2 时重点排查逐次刷新。`deferred_if_v62` 仅在开启 6.2 协议时生效。|
| `candidates[].workload`、`audit.counts` | 构象池、精修、频率、补救等工作量。`expected_xtb_fresh` 是无缓存、完整成功运行时的独立 xTB 科学调用估计，排除版本检查和 CREST 内部工作。部分运行仅供参考。|
| `audit.stages` | 当前审计文件对应的一次流程调用，含缓存检查。`allocated_core_h` 为墙钟小时乘申请核数。|
| `inventory`、`calls` | 现存原始日志按类型计数，列出正常结束的总计、中位、P95、最大值。`engine_wall_s` 取 xTB 的 total、CREST 的 Wall Time Summary 或 ORCA 的 TOTAL RUN TIME。`receipt_wall_s` 是产生回执那次的命令耗时。`candidate` 从 1 起，`conformer` 为 c 后面的数字。|
| `events_all_history` | 用目录和日志配对 started 与 finished，时间精度仅为 1 秒。`by_candidate` 与 `candidates[].inventory` 均按配置序号归类，无法识别的事件归入 `unassigned`。`first_seen_order` 按历史首次出现排序，可能包含多个作业或续算，不能证明同进程交接。|
| `compare.json` | 比值为第二份除以第一份。`normal_timed_counts`、`cumulative_ratio`、`median_ratio` 可辅助判断调用数或耗时变化。`matched_cases` 要求同类、相同配置核数、线程声明或输入 nprocs 对得上、相同报告版本且输入摘要一致。ORCA 比较整份输入，xTB 比较 XYZ 与回执参数，未对 CREST 进行精确配对。缺证据则跳过。|

### 先看回执，再判断单次耗时

仅当 `input_verification` 与 `log_verification` 均为 `verified`，才使用回执耗时或尝试精确配对。日志核对 xTB 的 `outputs["run.log"]` 或 ORCA 的 `output_sha256`。输入与日志各自区分摘要冲突 `conflict`、读取期间变化或失败 `unstable`、缺少依据 `unverified`。这些记录仍保留在盘点中。**全体中位数和累计比值可能包含冲突记录**。旧报告缺少核验字段，若要精配，请用新版重新扫描两边的原工程，不必重算。

有输出摘要时会顺序读取整份日志计算 SHA-256，大工程请留意共享盘负载。解析仅保留头尾各 64 KiB，连续片段直接拼接，遇到真实空档才加分隔。缺失字段保留未知。`normal` 只表示程序正常结束，科学判定仍由原工作流负责。

`median_matched_ratio` 先对相同输入的多次测时取各自中位数，再对每个输入的比值取中位数。`max_matched_ratio` 可找尾部异常。`matched_cases = 0` 时不能下单次变慢的结论。有配对仍须核对软件构建、依赖和节点。不同调用的耗时相加可能包含并行重叠，不能直接当作作业总墙钟。

阶段名区分排名 `xtb_sph` 和终点 `xtb_endpoint_sph`、`orca_nmrNMR_fast` 和 `orca_nmrNMR_acc`、首次 `orca_freq` 和补救 `orca_rescue_freq`。ORCA 的 `mpi_reports` 仅表示可见日志中的进程数声明，和配置冲突时跳过精配。每条 `orca_modules_s` 只读取末次模块计时表的已知行，`groups.<阶段>.orca_modules` 仅比较两边都有正耗时的已配对输入。各模块有独立样本数。请勿把模块时间再加到总时间上。[单步分析与可选现场观察](ADVANCED.md#候选交接和单步耗时)
