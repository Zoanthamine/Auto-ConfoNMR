# Auto-ConfoNMR V4.6.0 · Slurm 部署版

> **未经测试，仅供试用。** V4.6.0 的 PBS、Slurm、Linux Local 三个部署包均未在目标环境完成端到端测试。正式计算和论文复现请优先使用[已在原 PBS 环境跑通的主力版 V4.5.1](https://github.com/Zoanthamine/Auto-ConfoNMR/releases/tag/V4.5.1)。

先按[软件与路径清单](../../docs/MIGRATION.md)准备依赖。请在独立目录试用，保留现有安装和项目。

适用于已有 Slurm 的站点。此版以 Slurm 为首选配置，不会把已有 PBS 或 Local 项目切换为 Slurm。

## 配置（不会提交作业）

在解包根目录操作。包内首选模板是 `config/deployment.example.json`；在源码目录可改用 `config/cluster.slurm.example.json`：

```bash
cp -n config/deployment.example.json config/cluster.json
```

- 文件已存在就保留。确认 `partition`、时限、需要的 `account` 和 `qos`；不要用额外参数覆盖单节点、单任务约束。
- 默认内存格式 `{allocation_memory_gb}G` 将应用预算、配置余量和额外运行开销计入申请值。只有站点自行提供内存资源时才设为 JSON `null`，它会省略 `--mem`，不是把字符串 `null` 传给调度器。
- `use_scheduler_tmpdir` 默认关闭；仅在站点确实提供 `$SLURM_TMPDIR` 且允许使用时打开。项目结果仍写回项目目录。

## 运维入口（部署后使用）

执行下列 `python` 命令前，先用 `conda activate confonmr_v4` 激活环境，或将 `python` 替换为站点配置中 `python` 字段指定的解释器路径（有空格时加引号）。

运行 `python cluster_config.py scheduler-type`，确认输出 `slurm`。完成[Slurm 站点配置](../../docs/SLURM_GUIDE.md)后再新建项目。在项目根目录用 `bash 01_submit.sh` / `bash 02_status.sh` 提交和查看；联邦作业要保留完整的 `123456;cluster`。取消时使用 `python workflow/project_console.py cancel . --job-id '<完整作业号>'`，不要省略集群后缀。

作业退出 `squeue` 后要用 `sacct` 主作业记录核实；没有主记录不能当作结束。此部署编辑版未另跑测试或真实站点作业。
