# Auto-ConfoNMR V4.6.0 · PBS 部署版

> **未经测试，仅供试用。** V4.6.0 的 PBS、Slurm、Linux Local 三个部署包均未在目标环境完成端到端测试。正式计算和论文复现请优先使用[已在原 PBS 环境跑通的主力版 V4.5.1](https://github.com/Zoanthamine/Auto-ConfoNMR/releases/tag/V4.5.1)。

先按[软件与路径清单](../../docs/MIGRATION.md)准备依赖。请在独立目录试用，保留现有安装和项目。

适用于已有 PBS Pro、OpenPBS 或 Torque 的站点。部署包与通用 V4.6.0 共用运行核心；已有冻结 PBS 项目继续使用自己的 `workflow/`，不要替换成此包的脚本。

## 配置（不会提交作业）

在解包根目录操作。包内首选模板是 `config/deployment.example.json`；在源码目录可改用 `config/cluster.example.json`：

```bash
cp -n config/deployment.example.json config/cluster.json
```

- 文件已存在就保留，不要盲目覆盖。填入目标站点的 `python`、软件路径、资源目录与实际 `queue`、`walltime`。
- 按站点选 **一种**单节点语法：Torque 的 `nodes=1:ppn={cores}`，或 PBS Pro/OpenPBS 的 `select=1:ncpus={cores}`，并按管理员要求加内存字段。`memory_gb` 是应用预算；节点申请还须能容纳 `mem_safety_margin_gb` 和运行开销。不要在 `extra_qsub_args` 重复指定资源或覆盖程序管理的 `-v`。
- 安装目录和项目路径最好避免空格和逗号；PBS 提交要求作业配置路径不含这些字符。

## 运维入口（部署后使用）

执行下列 `python` 命令前，先用 `conda activate confonmr_v4` 激活环境，或将 `python` 替换为站点配置中 `python` 字段指定的解释器路径（有空格时加引号）。

运行 `python cluster_config.py scheduler-type`，确认输出 `pbs`。完成[站点迁移配置](../../docs/MIGRATION.md)后再新建项目。在项目根目录用 `bash 01_submit.sh` 提交，`bash 02_status.sh` 看状态。记录完整作业号（如 `123.pbs.example.org`）；取消已登记的作业用 `python workflow/project_console.py cancel . --job-id '<完整作业号>'`。

`qstat` / 历史查询异常不代表作业已经结束；保留锁和台账，先向站点管理员核实。此部署编辑版未另跑测试或真实站点作业。
