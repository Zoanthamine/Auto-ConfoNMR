# 可选的节点复测与观察

[首轮只读扫描](README.md)无需本页操作。以下各项均需单独授权。使用本目录下的整套工具，在工程外的私有工作目录内准备好存放结果的 out 子目录。

## 同一节点复测固定输入，按需执行

**会消耗真实计算额度。** 仅在站点允许、已分配的单节点 Linux PBS 作业内使用。不要在登录节点跑。先核对队列、内存、时限、核数和软件环境。程序按 PBS_NODEFILE 检查单节点、主机和槽位，无法确认时停止。部分站点按 MPI 进程写节点文件，遇到槽位不符请交站点核对。不要伪造环境。

### 最短路径

`bench.pbs` 是独立 xTB 示例。默认 pub_cpu、8 核、30 分钟。请按站点修改这份副本，保持 ACN_CORES 与申请一致，使用与原工程相同且可信的站点环境。示例会启动 4 次小样本 SPH。以下命令仅供获准后由合作者在探针目录执行一次。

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

每次运行记录 `start`、`run`，正常结束有 `summary`。需 xTB 6.6.1 或 ORCA 7.0.0。失败即停，检查返回码、`threads_ok`、`output_ok` 和 `version_ok`。xTB 即使旧版工作流允许 8 核缺线程行，受控对照也要求明确打印。ORCA 无法从输入证明实际 MPI 数，`threads_ok` 留空。临时子目录在正常退出或一般错误后清理，强杀后可能残留结构，请按照站点规则处理。脚本使用 PBS 时限，不另设强杀超时。

## 偶发问题的现场采样

如站点允许在**同一个作业内部**运行旁路工具，指定该作业已知的 nmrflow 主进程 PID。只观察自身同一用户、相同 PBS_JOBID、相同 cgroup 的目标树。请用站点批准的方式启动，保留原冻结工程。

```bash
python3 -B observe.py --pid "$FLOW_PID" --interval 10 --samples 360 > out/live.jsonl
```

观察器不能在登录节点跨机附加。它从 Linux procfs 读取目标进程属性、存活线程和子进程列表，读取环境时仅保留 PBS_JOBID 做匹配。无法验证或权限不足就停止。此时跳过观察，仍可做前两步。短命 xTB、MPI 重托管进程可能漏采。计数差只覆盖可比较的存活线程。

- `cpu_pct` 中 100 代表一个逻辑 CPU。结合 `thread_affinity_union`、`runqueue_wait_s`、`involuntary_switches` 看线程可用范围和等待。单个线程绑定一核可能正常，应看并集。
- `quota_cores`、`physical_cores`、`affinity_cpus` 与申请值对照。`nr_throttled`、`throttled_usec` 是所属组增量，`limit_` 前缀是可见最紧 CPU 限制那层。两套可能相同，不能相加。`cg_*` 与 `host_*` 压力含组内或全机其他活动。`cpu_mhz_avg` 只是采样瞬间可见逻辑 CPU 的报告均值。空值表示未知。
- `reported_cpu_wall` 是工具输出的 CPU 时间/墙钟时间。`waited_cpu_wall` 来自系统回收的子进程，可能遗漏 MPI 工作。真加速比用同输入 `T1/TN`，并行效率用 `T1/(N×TN)`。`estimated_wall_min` 是程序中途预估。

**分享前复核。** 只需上述 JSON/JSONL 和简短说明。工具不导出结构、能量、完整路径、原日志、原始主机名、用户名、作业号和环境变量值。文件和节点摘要可跨记录关联，时间及资源信息仍可能敏感。请按站点规则审阅，不要转发 stderr、PBS 标准输出、环境脚本、注册信息或原始工程。
