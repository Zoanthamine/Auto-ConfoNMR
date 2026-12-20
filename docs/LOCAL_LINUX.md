# 在 Linux 本机运行 Auto ConfoNMR

`local` 供没有作业调度器的 Linux 工作站、单机服务器、WSL2 和 Linux 容器使用。在目标 Linux 用户环境内建项、运行和取消。Windows 可以运行 Web Studio，但原生 Windows Python、Git Bash 都不能替代 Linux 的 `/proc`、进程组与锁语义。

## 准备环境并生成候选配置

按 [迁移手册](MIGRATION.md) 装好 Python、量化软件和资源。目标环境需要 Bash、`flock` 及可用的 Linux `/proc`；WSL2 建议使用发行版自己的 Linux 文件系统。容器须有可写的项目/锁目录及实际可用的 CPU、内存配额；后台任务不会在容器或 WSL 实例停止后继续。不要跨容器或 PID 命名空间对原实例的作业发信号。

在程序根目录运行：

```bash
python cluster_config.py init-local
python cluster_config.py check
python cluster_config.py doctor --json --output doctor_report.json
```

先审阅第一步写出的 `config/cluster.json` 再进行后两步。`init-local` 按当前 `PATH` 和有效资源估计生成候选，可能留下未发现的命令；它不安装软件，也不保留当时空闲的 CPU 或内存。已有配置时，可用 `python cluster_config.py init-local --output cluster.local.candidate.json` 另存并对照；默认不覆盖，只有审阅并备份后才考虑 `--force`。也可从 [Local 样例](../config/cluster.local.example.json) 起步。无模块路径和字段见 [配置手册](../config/README.md)。

## 前后台运行与资源槽位

在已建好的项目目录中任选一种提交方式，不要对同一活动项目并行再提交：

| 模式 | 使用方式 |
|---|---|
| 后台（默认） | `bash 01_submit.sh`；Python 直接创建独立会话，不调用 `nohup` / `setsid` 命令。后台 worker 忽略 `SIGHUP`，不占用提交终端的输入输出；核验注册后返回作业号。终端退出不等于杀死后台作业，宿主实例停止除外。 |
| 前台 | `bash 01_submit.sh --foreground`；终端等待、显示输出，多批顺序执行，失败即停。适用于 `tmux`、`screen`、CI 或交互调试；在另一终端用项目取消入口能核对进程组。 |
| 查看 | `bash 02_status.sh`；等待槽位、运行和终态不是同一状态。 |

跨项目使用 `flock` 槽位限制并发。`max_concurrent_batches` 默认 `1`，没有空闲槽位时批次等待；这是跨项目资源限制，不替代项目级的防重复提交。同机同账户的项目应共用 `scratch_root`、`lock_dir`、`max_concurrent_batches`；不指定 `lock_dir` 时使用 `<scratch_root>/.confonmr_local_locks`。锁目录必须是当前账户所有、其他用户不可写的真实目录，勿用符号链接或跨机器共享锁目录。`max_cores` / `max_memory_gb` 是每批上限，`0` 仅表示不加固定上限，执行前仍要核对有效资源。提高槽位数时需给所有并发批次及系统预留总量；槽位不是 CPU/内存资源预留。

## 日志、身份与取消

- `.local_jobs/<作业号>.json` 是本机注册记录，包含 PID、进程组、`start_ticks` 等身份信息；同目录 `.log` 是启动、排队和转发输出，`.exit` 是 worker 收尾时记录的退出码。作业号形如 `local_12345_20261220215130`，以实际台账为准。
- `运行日志/run_*.log` 是计算核心总日志，从取得槽位、启动计算后才出现。Gaussian / ORCA / 采样详情还在 `过程文件/` 下。状态未知时不要自行删 `.local_jobs` 或锁。
- 从项目目录运行 `python workflow/project_console.py cancel . --job-id '<ID>'`，替换为实际完整作业号，再运行 `bash 02_status.sh`。取消先校验同账户、本机与作业身份；用 `/proc` 的 `start_ticks` 防 PID 复用，不按数字 PID 盲杀。先向进程组发 `TERM`，宽限期后仅在身份仍能核实时升级到 `KILL`，避免只终止父进程留下子进程。进程已不可核实时，交由项目负责人/管理员查看证据。
- 升级 `KILL` 后，只有在原作用域内收到内核确认进程组已不存在，才写 `.local_jobs/<作业号>.cancelled`。该回执记录身份和确认时间，不编造 `.exit`，也不表示计算成功。未被回收的僵尸进程可能暂时占住进程组编号；此时即便本机状态已能判为结束，也不写跨重启可用的取消回执。

### 无终态回执且作用域已变化

断电、外部强杀、容器重建等可能留下无 `.exit` / `.cancelled` 的注册记录。原作用域内有时可从内核状态判断终态；若主机、启动实例、PID 命名空间或账户不符，仍按未知处理。当前不提供自动解锁或人工覆盖命令，不要补写退出码、删改记录或锁，也不要凭相同主机名或当前 PID 不存在就重提。保留注册记录、提交台账、项目锁与日志，由管理员使用原主机/容器的可核验记录确认旧实例及其进程组的去向。若将来增加恢复入口，应串行化恢复与提交、只针对已核实的确切作业保存证据与操作者身份，并保留原始记录；无法核对外机或命名空间时不能解除保护。

若提交回执未确认，按 [迁移手册](MIGRATION.md#提交状态不明时) 保留证据，核对是否收单后再处理。

## 在目标 Linux 验收

本次 Windows/Git Bash 验证未运行以下需要原生 Linux 的用例。在目标 Linux / WSL2 的已安装测试环境，从**源码包**根目录运行：

```bash
python -m pytest -q -rs \
  tests/test_linux_release_smoke.py \
  tests/test_scheduler_local.py::test_linux_background_does_not_need_wrappers_and_ignores_hangup \
  tests/test_scheduler_local.py::test_linux_background_slot_serializes_across_projects_and_foreground_reports_exit \
  tests/test_scheduler_local.py::test_linux_term_drains_group_and_kill_escalates_for_stubborn_child
```

应实际运行并得到通过，而非跳过；用例需要 `/proc`、`bash`、`flock`、`sleep` 和至少 1 GiB 可用内存另加运行余量。第一项在临时目录用假软件贯穿 `init-local` → `doctor` → `00` → `01`（两种模式）→ `02`，其余用例核对后台挂断、跨项目槽位和进程组取消。它们不验证真实量化软件。试用真实软件时另建两个独立小项目分别执行后台与前台，核对两层日志、退出记录和槽位释放。
