# 可选的节点复测与观察

[首轮只读扫描](README.md)无需现场操作。以下节点测试和旁路观察均需单独授权。使用本目录下的整套工具，在工程外的私有工作目录内准备好存放结果的 out 子目录。

**自动化优先使用 [第二轮入口](FIELD.md)**。下文的手工命令用于单独调试，无需与自动化命令重复执行。

## 候选交接和单步耗时

1. 先确认 A、B 是否在同一条 `nmrflow run` 内。逐批 PBS 作业、单候选任务以及前置 `check` 各有自己的解释器。完全命中缓存的候选可能跳过模型。先核对工作量、首次和补救调用数，再比较同一阶段的单次耗时。
2. 同批次的 `nmrflow.execute` 复用 Python 进程。候选退出时清理了运行上下文。`v62_proxy.Omol` 设置 Torch intra-op 线程数，释放模型后进程内运行库状态可能保留。xTB 和 ORCA 启动独立程序时会获得各自的环境设置，还可能继承启动线程的 CPU 掩码。Open MPI 可以再次绑核。只看 Python 线程总数或 xTB 打印的线程数会漏掉这个差异。
3. 建议对齐 A 的首轮 GFN2、首次模型加载与预测、后续 ALPB/gas、SPH、ORCA 及 B 的首轮 GFN2。若在获准的测试副本中加只读打点，分别在导入 Torch 前后、设置线程数后、加载模型后、首帧预测和不变性检查后、启动外部命令前及 B 入口记录主线程掩码与线程并集。Torch 已初始化后再查 intra/inter-op，避免测量本身提前加载运行库。旁路采样无法精确定位 Python 内部函数边界。
4. 对 ORCA 先固定几何、方法、溶剂、网格、MaxCore、核数、构建和续算条件，按 `TOTAL RUN TIME` 看整步。再对照 `scf_iterations` 与原日志收敛循环数，区分循环增多和单轮变慢。频率的 `scf_response`、性质积分 `property_integrals`、启动 `startup` 单独看。优化可能包含多轮 SCF，不能拿最后一次迭代数除整步时间。缺失行或取整为零的分段不做倍数比较。

### 可选的两轮 CPU 对照

仅在独立分配的 Linux PBS 单节点作业内，加载相同的项目环境、NumPy 和 Torch，令示例中的 8 与实际申请一致。不要与正式计算争用资源。此测试执行两轮小矩阵 CPU 运算，不加载 OMol 权重，不读取工程，也不调整绑核。

```bash
OMP_NUM_THREADS=8 "${CONFONMR_PYTHON:-python3}" -B poolcheck.py --cores 8 > out/pool.jsonl
```

观察 `entry`、`numpy`、`torch_import`、第一轮设置和前向、释放层及 `pass2_entry`。Linux 上 `main_cpus` 是调用线程可用宽度，`union_cpus` 是所有线程的并集宽度。每个阶段另起一个隔离 Python，`exec_cpus` 和 `exec_matches_main` 用来检查它继承的掩码。这个合成对照只验证运行库机制，不能替代真实 OMol 或 MPI 测量。仅在非集群工作站自测时可加 `--local`，缺少 Linux 接口时省略亲和性字段。

## 同一节点复测固定输入，按需执行

**会消耗真实计算额度。** 仅在站点允许、已分配的单节点 Linux PBS 作业内使用。不要在登录节点跑。先核对队列、内存、时限、核数和软件环境。程序按 PBS_NODEFILE 检查单节点、主机和槽位，无法确认时停止。部分站点按 MPI 进程写节点文件，遇到槽位不符请交站点核对。不要伪造环境。

### 最短路径

`bench.pbs` 是独立 xTB 示例。默认 pub_cpu、8 核、30 分钟。请按站点修改这份副本，保持 ACN_CORES 与申请一致，使用与原工程相同且可信的站点环境。加载环境后优先选用 `ACN_PYTHON`，其次为 `CONFONMR_PYTHON`，最后回退到 `python3`。示例会启动 4 次小样本 SPH。以下命令仅供获准后由合作者在探针目录执行一次。

```bash
export ACN_XTB=/absolute/path/to/xtb
export ACN_RUNTIME=/absolute/path/to/trusted/workflow/cluster_runtime.sh
qsub -v ACN_XTB,ACN_RUNTIME bench.pbs
```

回传 `acn-run-*.jsonl`。`ACN_RUNTIME` 会被 shell 执行，只指定本站自己信任的文件。若站点另行加载了软件环境，可以省略此变量和对应的 `-v` 项。自带乙醇 `smoke.xyz` 只验证工具链。查大任务请使用**同一个**异常构象的 `sampling/cNNNN/sph/s.xyz` 或其他对应步骤的 `s.xyz`。结构留在站内，可通过 `-v` 传入 `ACN_XYZ,ACN_OP,ACN_TEST,ACN_CYCLES,ACN_WORK` 等已导出的变量。表中给出选择依据。

| 测试 | 对照 | 适用情况 |
|---|---|---|
| `scale` | A 为 1 核，B 为 N 核 | 需要求真实加速比和并行效率 |
| `repeat` | 每轮只跑一次 N 核 | 偶发尖峰，或单次费用较高 |
| `logs` | A 为文件直写，B 为管道转两份即时刷新的文件 | xTB 输出阻塞。此模式模拟写入，未重现整条 PBS 输出链 |
| `storage` | A 为工作盘，B 为显式指定的另一目录 | 同一节点比较项目所在文件系统与站点允许的节点临时盘。`same_device` 只比较设备号 |

除 `repeat` 外每轮均为 A、B、B、A，每次都在新临时子目录计算。`--cycles 3` 即 12 次，默认 1 轮。第一次启动也计入，建议先小样本再决定预算。`--test repeat --cycles 6` 为 6 次。优先分别收集一个正常时段和一次慢时段的记录，保持环境、二进制、输入和参数一致。

### 已在作业内时可直接运行

以下命令各自独立，按症状选一项。先设置站内绝对路径 `XTB`、`XYZ`、`WORK`、`NODE_SCRATCH`，工作目录需事先存在，放在工程外。复现 6.2 时与原作业一样加载模块和 XTBPATH 并设置 `ulimit -s unlimited`。默认气相 SPH。`--op` 另支持 `gas`、`alpb`、`opt`，后两者用 `--solvent chcl3` 或原来的 ALPB 溶剂名。

```bash
python3 -B bench.py --xyz "$XYZ" --cores 8 --work "$WORK" --xtb "$XTB" \
  --op sph --test repeat --cycles 6 > out/repeat.jsonl

python3 -B bench.py --xyz "$XYZ" --cores 8 --work "$WORK" --xtb "$XTB" \
  --op sph --test storage --other-work "$NODE_SCRATCH" > out/storage.jsonl
```

可选的 ORCA 对照会新建中性单重态气相 B97-3c Freq 输入。只适用于显式氢、中性闭壳层、单帧 XYZ。请先核对许可、匹配的 Open MPI 安装前缀和每进程 MaxCore。下例只跑 1 次 8 核频率任务。换成 `scale` 才会做 1 核和 N 核的 4 次比较。此基准不能代表 CPCM、DEFGRID3 补救或原有多氢键方案。

```bash
python3 -B bench.py --xyz "$XYZ" --cores 8 --work "$WORK" --op freq \
  --orca "$ORCA" --openmpi "$MPI_PREFIX" --maxcore 3000 --test repeat > out/freq.jsonl
```

每次运行记录 `start`、`run`，正常结束有 `summary`。需 xTB 6.6.1 或 ORCA 7.0.0。失败即停，检查返回码、`threads_ok`、`output_ok` 和 `version_ok`。xTB 即使旧版工作流允许 8 核缺线程行，受控对照也要求明确打印。ORCA 的 `mpi_report_ok` 仅核对可见日志中的进程数声明，冲突时停止，缺失时为 null。实际用核仍需现场采样，`threads_ok` 留空。临时子目录在正常退出或一般错误后清理，强杀后可能残留结构，请按照站点规则处理。脚本使用 PBS 时限，不另设强杀超时。

## 偶发问题的现场采样

如站点允许在**同一个作业内部**运行旁路工具，指定该作业已知的 nmrflow 主进程 PID。只观察自身同一用户、相同 PBS_JOBID、相同 cgroup 的目标树。请用站点批准的方式启动，保留原冻结工程。

```bash
python3 -B observe.py --pid "$FLOW_PID" --interval 10 --samples 360 > out/live.jsonl
```

观察器不能在登录节点跨机附加。它从 Linux procfs 读取目标进程属性、存活线程和子进程列表。PBS_JOBID 只用于匹配，Open MPI 数值秩和声明规模用于分类和核对覆盖。进程切换或退出时，若作业标记暂缺或读取环境、工作目录被拒绝，会在同一个进程目录句柄上等待 10 毫秒后重新核验一次。已退出的进程跳过，身份冲突或仍无法核验则停止。短命 xTB、脱离进程树的 MPI 工作进程可能漏采。计数差只覆盖可比较的存活线程。

手工运行 `observe.py` 只做基础观察。自动化清单的 [`field.py live --detail`](FIELD.md) 还在两帧间检查主线程与新子进程，限定次数检查 Torch 库映射，限量提取 ORCA 日志进度及可见块设备的请求增量。无需同时运行两份观察器。

- `process_seq`、`parent_seq` 用于串联同一次观察中的父子进程。`first_seen_candidate` 按本次采样中首次看见的目录编号，不能直接当作离线配置序号。请结合阶段和时间核对。`initial_threads` 只保留启动时可识别的线程数、绑定模式和部分变量是否设置，无法反映 Torch 运行时实际线程池。
- 关注 Python 主线程 `affinity_cpus` 和 `main_affinity_changed`，再看 xTB 的 `thread_affinity_union`。即使 Python 全线程并集很宽，启动外部进程的线程仍可能只允许使用一核。`parent_main_affinity_same` 只表示采样时与直接父进程主线程掩码相同。
- `by_role` 分别统计 Python、xTB、ORCA 和带 Open MPI 秩标记的 `orca_mpi`。比较 MPI 进程的掩码并集，勿将宽度相加。无秩标记或未采到的进程不能判定为串行。`cpu_pct` 中 100 代表一个逻辑 CPU，同时看 `measured_processes`、`threads_with_cpu_ticks`、`runqueue_wait_s` 和 `involuntary_switches`。
- 将有效 `cpuset_cpus`、`quota_cores` 和申请值对照。`node.affinity_cpus` 仅代表观察器本身。`delta.cg_cpu_usage_usec / (interval_s × 1000000)` 估算整组实际使用的逻辑核数。`nr_throttled`、`throttled_usec` 是所属组增量，`limit_` 前缀是可见最紧 CPU 限制那层。两套可能相同，不能相加。可用范围宽但限流增长时查配额，排队和 CPU 压力高时查争用，I/O 压力高时再查存储。`cg_*` 与 `host_*` 压力含组内或全机其他活动。`cpu_mhz_avg` 只是采样瞬间报告均值。空值表示未知。
- `reported_cpu_wall` 是工具输出的 CPU 时间/墙钟时间。`waited_cpu_wall` 来自系统回收的子进程，可能遗漏 MPI 工作。真加速比用同输入 `T1/TN`，并行效率用 `T1/(N×TN)`。`estimated_wall_min` 是程序中途预估。

**分享前复核。** 只需私下提供选做项目的 JSON/JSONL 和简短说明。工具不导出结构、能量、完整路径、原日志、原始主机名、用户名、作业号或完整环境。文件和节点摘要可跨记录关联，线程设置、时间及资源信息仍可能敏感。请按站点规则审阅，不要转发 stderr、PBS 标准输出、环境脚本、注册信息或原始工程。
