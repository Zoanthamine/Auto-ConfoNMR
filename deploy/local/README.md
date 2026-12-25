# Auto-ConfoNMR V4.6.0 · Linux Local 部署版

> **未经测试，仅供试用。** V4.6.0 的 PBS、Slurm、Linux Local 三个部署包均未在目标环境完成端到端测试。正式计算和论文复现请优先使用[已在原 PBS 环境跑通的主力版 V4.5.1](https://github.com/Zoanthamine/Auto-ConfoNMR/releases/tag/V4.5.1)。

先按[软件与路径清单](../../docs/MIGRATION.md)准备依赖。请在独立目录试用，保留现有安装和项目。

适用于无作业调度器的 Linux 工作站、WSL2 或 Linux 容器。Windows Studio 可用于准备输入；原生 Windows 或 Git Bash 不可替代本机运行所需的 Linux `/proc`、文件锁和进程组。

## 配置（不会提交作业）

执行本指南中的 `python` 命令前，先用 `conda activate confonmr_v4` 激活环境，或将 `python` 替换为该环境的解释器路径；配置已存在时可使用其中 `python` 字段指定的路径（有空格时加引号）。

优先在目标 Linux 的解包根目录生成候选配置：

```bash
python cluster_config.py init-local
```

或将 `config/deployment.example.json`（源码中为 `config/cluster.local.example.json`）用 `cp -n` 复制为 `config/cluster.json`，手工填写。两种方式选一个，保留已有配置。模板中的 `/opt`、`/data` 路径仅是示例，初始化也不会安装软件或预留资源。

- 用当前账户可控的持久目录保存项目和 `scratch_root`。同一主机、同一账户的项目必须使用同一个槽位目录及一致的 `max_concurrent_batches` 才会共享并发限制；默认 `1`。
- `max_cores`、`max_memory_gb` 是**每批**上限；`0` 只表示不设固定上限，不表示无限资源。
- WSL2 首选发行版内部的 Linux 文件系统。容器停止后，后台任务不会继续。

## 运维入口（部署后使用）

运行 `python cluster_config.py scheduler-type`，确认输出 `local`。完成[Linux 本机配置](../../docs/LOCAL_LINUX.md)后再新建项目。在项目根目录按需选择：`bash 01_submit.sh` 后台运行，或 `bash 01_submit.sh --foreground` 前台运行。用 `bash 02_status.sh` 查看进度；启动记录和退出码位于项目的 `.local_jobs/`。取消已登记作业用 `python workflow/project_console.py cancel . --job-id '<完整作业号>'`，不要手工向未经核实的 PID 发信号。

此部署编辑版未另跑测试；原生 Linux 实测仍待补，不把 Windows 模拟当作 Linux 验收。
