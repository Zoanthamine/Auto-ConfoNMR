# 第二轮现场采样

首轮 [collect](README.md) 仍只读历史工程。**第二轮优先在获准的现有作业内执行一次 `live`，私下回传 `field.json` 与 `live.jsonl`。** 其他模式各自需要独立的计算授权和资源。没有合适的作业或已知 PID 就跳过，不自动投递，不改正式任务。

## 让自动化工具执行

1. 读取 [PR #26](https://github.com/Zoanthamine/Auto-ConfoNMR/pull/26) 正文的 `acn-pbs-field-1` JSON。按 `base_url + 文件名` 在可联网的准备机下载 `files_sha256` 中的全部 11 个文件。逐个按原始字节核对 SHA-256，缺文件或不一致即停止。保留文件名，放进工程外、可信、私有的空目录，整体带到节点。也可从同一固定提交取 [round2.json](round2.json) 和其中列出的文件。本地清单用 `source_path` 相对于仓库根定位，PR 额外提供提交号和下载前缀。
2. 节点需 Linux、Python 3.9+ 和现有单节点 PBS 分配。使用站点准许的同作业内旁路机制，在上述目录按数组逐项替换占位符，直接执行 `argv`。只选择一项，不用 shell 拼接。不要从登录节点跨机附加，不要修改冻结脚本、伪造 PBS 变量或遍历系统进程。运行阶段不联网、不提交作业、不自动上传。
3. `{flow_pid}` 由作业内已有的启动器或站点工具提供，是当前 `nmrflow.py run` 的 Python PID。避免选到 `check`、外层 bash、tee 或旧作业 PID。现场观察校验同一用户、PBS_JOBID、cgroup 和节点。`{out}` 是工程外尚不存在的新目录，父目录须存在。每个正常、慢、复测窗口各用新目录，保留分组。
4. 仅当退出码为 0 时，解析 stdout 的唯一 JSON，确认 `schema=acn-field-result-1`、`mode`、`review_for_return` 与所选清单的 `return_files` 一致。目录内的 `field.json` 保存同一结果，`data_sha256` 校验对应 JSONL。正常提前结束会标记 `ended_before_limit`。非零退出、缺少完成清单或摘要不符都不回传。保留本机 stderr 排错，不上传残留文件或 `.partial`，不要自动重试付费计算。

## 首选观察

示例中的 `FLOW_PID` 为以上已知 PID。默认每 2 秒一次，最多 1800 次，目标正常退出会提前结束。长任务可调整 `--samples`，短暂交接可在许可下改为 `--interval 1`。频繁采样本身也有成本。输出优先放在允许的节点临时盘，及时按站点规定保存结果。

```bash
python3 -I -B field.py live --pid "$FLOW_PID" --detail --out acn-field-live
```

可追加 `--label slow` 或 `--label normal`。知道窗口关注的候选在本次运行中的位置时可加 `--position first`、`later` 或 `only`，默认未知。只读采样不会调整目标线程设置、亲和性或计算参数。

清单已包含 `--detail`。该选项需要站点允许在同一作业内只读检查目标 Python 的动态库映射和 ORCA 独立日志。若只允许原有进程计数器，或工作盘非常繁忙，在执行前删掉这一个参数即可。基础模式仍有 MPI 秩覆盖与 cpuset 变化。两种模式都不修改启动脚本、注入代码、导入 Torch 或发送信号，不要同时运行。

先看 `field.json` 的 `observer_one_core_pct`（采样期间探针自身 CPU 时间占一颗逻辑核的百分比）、`capture_s` 和 `max_scan_s`（最慢一次完整扫描）。短窗口、首次导入和慢文件系统会影响读数。它们不含事后校验，不能直接度量目标作业损失。若扫描接近采样间隔，按现场情况放大间隔或下个窗口用基础模式。

| 要核实的情况 | 最少覆盖的窗口 | 对照方法 |
|---|---|---|
| 后一个候选的 xTB 优化偏慢 | A 首次模型前最后一次 GFN2 优化，A 首次模型后第一轮 ALPB/gas，A 结束到 B 第一次优化 | 跟踪同一 Python 主线程 `affinity_cpus`、`main_affinity_changed` 和子进程 `parent_main_affinity_same`、`thread_affinity_union`。父进程先收窄且 B 仍受限支持状态延续。仅子进程收窄时查启动环境和工具内部绑定。不同阶段不直接比较耗时。 |
| 首个或唯一候选中的 ORCA 粗优化、Freq、NMR 偏慢 | 尽量覆盖同一次调用变慢前、期间和恢复后。另有正常任务时对同一阶段、同一输入和核数采一份 | 用 `stage`、`conformer` 和相对顺序对应首轮记录。先查 MPI 成员和掩码，再查限流、运行队列与 I/O。按同一网格、方法、溶剂、MaxCore、构建与续算条件核对首轮 SCF 分项和总时间。 |

`first_seen_candidate` 是本次采样按目录首次出现编号，不能直接当作工程候选序号。`samples_with_mpi=0` 仅表示没有捕获带秩标记的进程。用 `stages_seen` 核对完整扫描，另查 `detail.handoff_stages` 是否发现短命令。`detail.orca_log_gaps` 统计读取失败、跳过字节、日志重置或事件截断的记录数。若没有采到目标阶段或只有一个快照，请注明覆盖不足。

### NUMA 放置风险

基础和详细模式都记录 `by_role.xtb.numa`、`by_role.orca.numa` 和 `by_role.orca_mpi.numa`，仅针对实际看到的角色。每次完整扫描读取一份 Linux 节点拓扑，复用各线程已有的 `status`。先逐线程求允许 CPU 所属节点与允许内存节点的交集，再按角色统计。间隙检查不读拓扑。不采集原始页分布，不输出 CPU 掩码、节点号、线程 ID 或路径。

| 字段 | 含义 |
|---|---|
| `assessed_threads` | 该角色中可以判定的线程数 |
| `disjoint_threads` | 其中两组节点无交集的线程数，已包含在上一项内 |
| `unknown_threads` | 缺读、掩码冲突、CPU 映射不明或线程在扫描中消失等导致的未知数。完全漏采的进程无法计数 |
| `changed` | 比较相邻帧同一批线程的 CPU 和允许内存集合。任一集合变更为 true，包括互换后总数不变。首帧、换成员或阶段、拓扑变化、任一帧覆盖不全、MPI 秩不能确认齐全时为 null |

只把无交集当作风险提示。有交集也可能访问远端页。对齐正常、慢段和恢复窗口的工作量、活跃线程、MPI 成员、绑核、限流、调度等待及 I/O。若站内已有监控，可进一步核对忙秩实际运行节点、内存页分布与远端访存占比是否同步变化。不需要额外启动性能分析器。

### 找到 xTB 交接窗口

- `--detail` 在两次完整扫描之间最多加 7 次轻量检查，默认间隔约 250 ms。只检查已核验的 Python 主线程和单个新出现或尚待识别的直接子进程。变化记录随下一帧写入 `handoff.events`，按事件自己的 `time_unix_s` 排序。`previous_check_s` 是与上一次检查的间隔。任务结束前未写出的间隙、很短的命令、多个并发子进程或由其他线程启动的命令仍可能漏掉。
- 找到事件中 `child.stage` 的 `xtb_opt`、`xtb_alpb`、`xtb_gas`、`xtb_sph` 及下一候选的首次命令。结合 `process_seq`，比较 `previous_parent_cpus`、`parent_cpus`、`child.affinity_cpus` 和 `child.previous_parent_same`。上一检查已经变窄且新子进程掩码相同，支持状态延续。观察点可能晚于 fork，不能证明继承。`reaped_children_cpu_s` 是两次完整扫描间新回收的子进程累计 CPU 秒数，可能包含此前很长时间的工作，不能当作当前利用率，也不能与 MPI 用时相加。
- `detail.first_torch_mapping_sample` 指首次看到 Torch 库映射的事件所在帧。探针在基线、观察到优化后的空档及后续阶段有限检查，每次最多 1 MiB，全程至多 11 次，命中即停。仅输出 `torch_mapping` 的 `seen`、`not_seen`、`limited` 或 `unavailable`，不输出地址和路径。若基线已命中，就无法判定何时加载。未命中、截断或缺权限均不能排除运行库影响。精确区分设线程、加载权重和首次预测仍需[获准的进程内打点](ADVANCED.md#候选交接和单步耗时)。

### 可选的站内边界对齐

不要求部署工作流埋点。若已有同一作业、同一时钟的独立边界 JSONL，可在采样完成后离线运行清单的 `optional_boundary_alignment.argv`。只替换 `{out}`（已完成的 live 目录）、`{boundary_jsonl}`（单次运行的时间有序记录）和 `{aligned_jsonl}`（工程外、live 目录外的新文件）。保留原有回传两文件，边界输入和对齐输出均留在站内。

```bash
python3 -I -B align.py --live acn-field-live --events boundaries.jsonl --out aligned.jsonl --relative
```

- 可直接读取[合作者的六行样例](https://github.com/Zoanthamine/Auto-ConfoNMR/pull/26#issuecomment-8303873821)，例如 `{"t_rel_ms":35,"candidate":"A","operation":"torch_threads"}`。候选名仅用于标记连续分组 `candidate_group`，与采样中的候选序号不保证一致。仅有相对毫秒或秒级日历时，保留 `order_only`，不推断时钟原点。
- 只有明确知道同机 `t_rel_ms=0` 的精确 Unix 毫秒时，才追加 `--origin-unix-ms "$ORIGIN_MS"`。不可拿首帧、首次 Torch 映射或取整到秒的日历时间代替。已有亚秒 Unix 时间的独立记录可改用 `absolute_argv`，省去 `--relative`，每行提供 `time_unix_s`、`event`。两种形式都支持清单中的六个操作名及成对的 `_before`、`_after` 标签。自定义顶层字段可用 `--time-key`、`--event-key`，标签别名可用 `--event-map aliases.json`，例如 `{"my_load":"torch_load"}`。
- 工具复核 `field.json`、`live.jsonl` 摘要和帧序，使用带 `scan_s` 的采样记录。核对相邻采样的墙钟和单调时钟间隔，遇到明显跳时、事件倒序、未知标签或摘要不符会失败。它无法独自验证两个来源是否属于同一作业，请在站内按候选、操作顺序和独立时钟复核。
- 退出码为 0 时 stdout 为 `acn-boundary-alignment-1` 计数。输出每行的 `index` 为原记录行号。`between` 仅表示在 `left_sample` 与 `right_sample` 两帧之间，若有间隙事件，`left_handoff` 和 `right_handoff` 为右帧 `handoff.events` 中从 1 起的相邻序号，缺侧留空。扫描期间或距观测时间 1 毫秒以内按 `overlap` 处理，窗口外为 `outside`，均不指定归属帧。不能据此将两次观测之间的收窄归到某一个调用。

### ORCA 的判读顺序

- 详细模式分开记录普通 SCF 循环（`{"event":"scf_converged","cycles":7}`）和 SMARTSCF 宏迭代（`{"event":"smartscf_converged","macroiterations":7}`）。缺少完整收敛行时不补零。两者不能相加或直接换算。

- 先查 `by_role.orca_mpi.rank_coverage` 和 `samples_with_full_rank_set`。`complete` 仅表示同一可见启动来源、同一阶段构象、声明规模一致且采到完整秩编号集合。`partial` 为只见部分，重复或冲突为 `ambiguous`，证据不足为 `unknown`。即使编号齐全也要核对 `world_size` 与申请值。`main_masks_changed` 在可比成员间计数，可识别总并集不变的换核。`main_shared_cpus` 是至少两个秩主线程均获准使用的逻辑 CPU 数。范围重叠不等于实际争用。若 `node.cpuset_changed` 同步变化，先查作业可用集合是否整体被调换。
- `--detail` 给直接启动的 ORCA 驱动添加 `orca_progress`。只检查与驱动标准输出一致、属主相同的已知普通日志，每次最多读取 16 KiB。管道、重定向到其他位置或权限不足会标为 `unavailable`。`baseline` 内的事件可能早已发生，`gap` 表示缺口或文件重置，仅在 `append` 时按相邻采样窗口对齐新行。每次最多 32 项，超限末项为 `truncated`。查 `geometry_cycle`、`scf_converged`，有明确秒数时参考 `scf_time` 和 `gradient_time`。`module_time` 是整次模块汇总。输出缓冲、驱动在下一帧前退出和格式差异都会漏标，不能用日志到达时间推算单步耗时。最终结果仍看首轮报告。
- 若 `orca_progress.device_delta` 可见，核对日志所在块设备的 `read_ios/write_ios` 和 `read_ms/write_ms`。请求数非零时，可用对应毫秒数除以请求数，观察全设备平均请求耗时。它可能包含其他作业，日志盘与临时盘也可能不同。网络盘等缺少可见块设备时为 null，仍需站点同期存储统计。

- 分开看驱动和 `by_role.orca_mpi`。对照 `processes`、`measured_processes`、`members_changed`。当成员稳定时，检查同一 `process_seq` 的主线程与全线程掩码变化。即使宽度不变，`thread_affinity_union_changed` 也能标出集合变化。成员轮换、线程数变化和模块切换都会影响并集，不能据此直接断言重绑。
- 对照 `cpu_pct`、`node.cpuset_cpus`、`node.quota_cores`、`delta.throttled_usec` 和 `delta.limit_throttled_usec`。范围足够但限流增加时查配额。若限流少、`runqueue_wait_s` 与 CPU 压力升高，进一步核查调度争用。组和主机指标可能包含其他任务。
- `io_read_bytes`、`io_write_bytes` 为进程存储层字节计数增量，`io_rchar`、`io_wchar` 为逻辑读写增量。结合存活线程 `blkio_delay_s`、I/O 压力与实际 CPU 使用观察同一窗口。缺读数用 null，内核关闭延迟记账时也可能读到零。父进程计数可包含已回收子进程，切勿跨进程树相加。该信息无法独自定位具体工作盘。
- 同时核对 `scf_iterations` 对应的收敛轮数、`scf_response`、`property_integrals` 与 `startup`。循环变多也可使总耗时增长。首轮的模块计时是整次汇总，不能由此推断每个采样瞬间执行的模块。

## 回传文件与可选对照

每个成功目录只回传下表同一行中的两个文件，保留目录分组。另附一行核数、慢或正常、候选位置与是否续算、关注的阶段和大致变慢时段或采样编号。已有首轮 `slow.json` 和 `normal.json` 可沿用，无需为采样重算或重复发送。可只提供慢窗口。请在站内复核后私下传递，不在 PR、评论、CI 上传。不要传 PID、作业号、原始工程、结构、日志、环境、标准错误或整目录。

| 模式 | 回传文件 | 运行成本和适用范围 |
|---|---|---|
| `live` | `field.json`、`live.jsonl` | 既有作业内旁路观察，不新起科学计算 |
| `pool` | `field.json`、`pool.jsonl` | 独立授权的两轮 NumPy/Torch CPU 小矩阵对照，不加载模型权重 |
| `xtb` | `field.json`、`xtb.jsonl` | 独立授权，清单只运行一次固定输入 GFN2/ALPB 优化 |
| `freq` | `field.json`、`freq.jsonl` | 独立授权，清单只运行一次气相 B97-3c Freq，无法替代原有溶剂、补救网格或 NMR 任务 |

`optional_profiles` 内的命令均不自动运行。仅在已核准独立对照时，用所选项的完整 `argv` 替换顶层命令。沿用项目的可信环境和栈设置，核对站点时限及内存。不得与正式计算争用资源。每次对照为独立进程，先后运行 `pool`、`xtb` 无法模拟同进程交接。

- `{cores}` 与分配一致，至少 2。`pool` 依次选择 `ACN_PYTHON`、`CONFONMR_PYTHON`、启动解释器，需有 NumPy 和 Torch。仅对照子进程设置 OMP 线程数。
- `{xyz}` 为显式氢、中性单重态、单帧 XYZ 的站内路径。`{work}` 为工程外已存在的可写目录。`{xtb}` 是 xTB 6.6.1 绝对路径，`{solvent}` 使用原 ALPB 溶剂名。`{orca}` 是 ORCA 7.0.0 绝对路径，`{openmpi}` 是匹配的 Open MPI 前缀，`{maxcore}` 是核准的每进程 MB。
- 如另获四次计算的预算，才将 `--test repeat` 换成 `--test storage --other-work <另一已有工作目录>`、`--test scale` 或仅限 xTB 的 `--test logs`。每项一次 A、B、B、A，解释见[固定输入复测](ADVANCED.md#同一节点复测固定输入按需执行)。如不符合模板的科学条件，跳过该项。
