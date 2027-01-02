# 第二轮现场采样

首轮 [collect](README.md) 仍只读历史工程。**第二轮优先在获准的现有作业内执行一次 `live`，私下回传 `field.json` 与 `live.jsonl`。** 其他模式各自需要独立的计算授权和资源。没有合适的作业或已知 PID 就跳过，不自动投递，不改正式任务。

## 让自动化工具执行

1. 读取 [PR #26](https://github.com/Zoanthamine/Auto-ConfoNMR/pull/26) 正文的 `acn-pbs-field-1` JSON。按 `base_url + 文件名` 在可联网的准备机下载 `files_sha256` 中的六个文件。逐个按原始字节核对 SHA-256，缺文件或不一致即停止。将六个文件同名放进工程外、可信、私有的空目录，整体带到节点。也可从同一固定提交取 [round2.json](round2.json) 和其中列出的文件。本地清单用 `source_path` 相对于仓库根定位，PR 额外提供提交号和下载前缀。
2. 节点需 Linux、Python 3.9+ 和现有单节点 PBS 分配。使用站点准许的同作业内旁路机制，在上述目录按数组逐项替换占位符，直接执行 `argv`。只选择一项，不用 shell 拼接。不要从登录节点跨机附加，不要修改冻结脚本、伪造 PBS 变量或遍历系统进程。运行阶段不联网、不提交作业、不自动上传。
3. `{flow_pid}` 由作业内已有的启动器或站点工具提供，是当前 `nmrflow.py run` 的 Python PID。避免选到 `check`、外层 bash、tee 或旧作业 PID。现场观察校验同一用户、PBS_JOBID、cgroup 和节点。`{out}` 是工程外尚不存在的新目录，父目录须存在。每个正常、慢、复测窗口各用新目录，保留分组。
4. 仅当退出码为 0 时，解析 stdout 的唯一 JSON，确认 `schema=acn-field-result-1`、`mode`、`review_for_return` 与所选清单的 `return_files` 一致。目录内的 `field.json` 保存同一结果，`data_sha256` 校验对应 JSONL。正常提前结束会标记 `ended_before_limit`。非零退出、缺少完成清单或摘要不符都不回传。保留本机 stderr 排错，不上传残留文件或 `.partial`，不要自动重试付费计算。

## 首选观察

示例中的 `FLOW_PID` 为以上已知 PID。默认每 2 秒一次，最多 1800 次，目标正常退出会提前结束。长任务可调整 `--samples`，短暂交接可在许可下改为 `--interval 1`。频繁采样本身也有成本。输出优先放在允许的节点临时盘，及时按站点规定保存结果。

```bash
python3 -I -B field.py live --pid "$FLOW_PID" --out acn-field-live
```

可追加 `--label slow` 或 `--label normal`。知道窗口关注的候选在本次运行中的位置时可加 `--position first`、`later` 或 `only`，默认未知。只读采样不会调整目标线程设置、亲和性或计算参数。

| 要核实的情况 | 最少覆盖的窗口 | 对照方法 |
|---|---|---|
| 后一个候选的 xTB 优化偏慢 | A 首次模型前最后一次 GFN2 优化，A 首次模型后第一轮 ALPB/gas，A 结束到 B 第一次优化 | 跟踪同一 Python 主线程 `affinity_cpus`、`main_affinity_changed` 和子进程 `parent_main_affinity_same`、`thread_affinity_union`。父进程先收窄且 B 仍受限支持状态延续。仅子进程收窄时查启动环境和工具内部绑定。不同阶段不直接比较耗时。 |
| 首个或唯一候选中的 ORCA 粗优化、Freq、NMR 偏慢 | 尽量覆盖同一次调用变慢前、期间和恢复后。另有正常任务时对同一阶段、同一输入和核数采一份 | 用 `stage`、`conformer` 和相对顺序对应首轮记录。先查 MPI 成员和掩码，再查限流、运行队列与 I/O。按同一网格、方法、溶剂、MaxCore、构建与续算条件核对首轮 SCF 分项和总时间。 |

`first_seen_candidate` 是本次采样按目录首次出现编号，不能直接当作工程候选序号。`samples_with_mpi=0` 仅表示没有捕获带秩标记的进程。若没有采到目标阶段或只有一个快照，请注明覆盖不足。旁路采样可能漏掉短命进程，无法直接分辨 Torch 导入、模型加载、首次预测的确切边界。需要更细区分时见[候选交接与只读打点](ADVANCED.md#候选交接和单步耗时)。

### ORCA 的判读顺序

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
