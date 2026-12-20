# 在 Slurm 上运行 Auto ConfoNMR

Slurm 后端请求单节点、单任务，再为该任务分配所需 CPU；不按多个节点或作业数组拆分一个计算批次。当前验证覆盖 Mock 提交、查询、取消及作业分配检查；迁移时仍需在目标站点跑小项目。

## 配置并预检

在程序根目录操作。如已有 `config/cluster.json`，先备份并审阅，不盲目覆盖：

```bash
cp -n config/cluster.slurm.example.json config/cluster.json
sinfo -o '%P %a %l %D %c %m'
```

参照 [迁移手册](MIGRATION.md) 补全软件和资源路径，填写实际 `partition` 与 `time`（`HH:MM:SS` 或 `D-HH:MM:SS`）。按管理员公布的限制填写 `account` / `qos`，不知道时不要猜；空字符串表示不申请该项。`constraint` / `gres` 也按站点要求填写。跨集群路由应明确放在 `extra_sbatch_args` 中，例如 `["--clusters=site_cluster"]`，不要依赖 `SLURM_CLUSTERS` 或 `SBATCH_*` 替代配置。不要在额外参数中覆盖节点、任务、数组或导出等结构性设置，也不要重复声明内存、Account 或 QoS；见 [字段手册](../config/README.md#slurm)。

```bash
python cluster_config.py check
python cluster_config.py doctor --json
```

## 核数、内存与临时目录

| 配置 | 行为 |
|---|---|
| `cpus_per_task_format: "{cores}"`（默认） | `--cpus-per-task` 不得低于 `job.json` 的应用核数；运行时还要核对实际可用核数。 |
| `mem_format: "{allocation_memory_gb}G"`（默认） | 申请 `ceil(memory_gb + mem_safety_margin_gb) + 1` GiB；例如应用 60 GiB、默认余量 4 GiB 时请求 `65G`。 |
| `mem_format: "{memory_gb}G"` | 只请求应用内存值（例 `60G`），不补余量；可能因运行检查或 cgroup 限制而失败。 |
| `mem_format: null` | 适用于不允许直接请求 `--mem` 的站点：程序省略 `--mem`，不传 `--mem=null`。仍须保证站点默认分配或管理员认可的资源参数足以覆盖应用和运行开销。 |
| `use_scheduler_tmpdir: true` | 仅当计算节点提供已存在的 `$SLURM_TMPDIR` 目录时，用作 Gaussian scratch 根目录，计算使用隔离子目录；否则维持原项目内的 scratch 行为。默认 `false`。 |

在程序根目录可用 `python cluster_config.py submit-cmd /path/to/project/job.json` 查看会生成的 argv（不执行）；现有项目应以该项目冻结的配置和脚本为准。

## 提交、监控和取消

在已建好的项目目录执行：

```bash
bash 01_submit.sh
bash 02_status.sh
```

`sbatch --parsable` 回执可能是 `123456` 或 `123456;site_cluster`；不要截断台账中的 ID。程序显式指定集群路由时，运行上下文也会保留 `id;cluster`。手工核对时用纯数字 ID 查询，并把集群名作为单独的 `--clusters` 参数；本站作业没有集群后缀时省略它：

```bash
squeue --clusters=site_cluster -h -j 123456 -o %T --states=all
sacct --clusters=site_cluster -j 123456 --format=JobIDRaw,State%64 --noheader -P
```

`squeue` 返回空或确认该 ID 已离开控制器时，程序才查 `sacct`。只有可解析且匹配的主作业记录能说明记账状态；`123456.batch`、`123456.extern` 等步骤不能证明作业已结束。主记录缺失、查询失败或状态无法解释时保锁并阻止重提，需等待记账同步或与管理员核对。

取消当前项目已登记且可核实的作业，使用完整引用的 ID（单引号避免分号被 shell 解释）：

```bash
python workflow/project_console.py cancel . --job-id '123456;site_cluster'
bash 02_status.sh
```

适配器调用 `scancel --clusters=site_cluster 123456`；取消请求送达不表示已经结束。程序总日志见 `运行日志/run_*.log`，预启动日志还可查站点 Slurm 输出。回执不明的处置见 [迁移手册](MIGRATION.md#提交状态不明时)。
