# Auto ConfoNMR 跨机迁移手册

V4.6.0 的站点配置适用于 Linux 上的 PBS、Slurm 和无调度器本机运行，不改变科学协议。旧项目继续使用建项时冻结的脚本和配置。历史安装和实算记录见 [CHANGELOG](../CHANGELOG.md) 和 [V2.3 指南](INTRO_V2.3.md)。

## 1. 选择运行环境并准备软件

| 目标 | 程序根目录中的起点 |
|---|---|
| PBS / OpenPBS / PBS Pro / Torque | `cp -n config/cluster.example.json config/cluster.json`，用站点实际 queue、walltime 和单节点资源表达式。 |
| Slurm | `cp -n config/cluster.slurm.example.json config/cluster.json`，按 [Slurm 指南](SLURM_GUIDE.md) 填分区和资源。 |
| Linux 本机（含 WSL2 或 Linux 容器） | `python cluster_config.py init-local`，或 `cp -n config/cluster.local.example.json config/cluster.json`；见 [本机指南](LOCAL_LINUX.md)。 |

复制前检查目标文件是否已有配置；不要覆盖既有私有配置。站点扩展 `lsf`、`sge`、`custom` 仅有 Mock 验证，见 [配置字段手册](../config/README.md#扩展调度器)。Windows 可用于 Studio 预览和导出；Git Bash 不是原生 Linux 验收环境。

在程序根目录创建 Python 环境：

```bash
conda env create -f environment.yml
conda activate confonmr_v4
```

环境包含 Python 3.12、NumPy、openpyxl、RDKit、OpenConf 和 ECD 绘图所需的 Matplotlib。使用现有 Python 时核对这些依赖。OpenConf 失败时采样可回退到合格的纯 CREST 池，完整的拓扑和立体校验仍需 RDKit 及适用的带键级参考。

| 依赖 | 迁移时核对 |
|---|---|
| Gaussian | 同安装的 `g16` 和 `formchk`；确认初始化后有 `GAUSS_EXEDIR/l1.exe`。 |
| ORCA、OpenMPI | ORCA 发行包要求的 MPI 版本、实际 `mpirun` 及 `.so` 解析。 |
| CREST、xTB、Open Babel | 新项目推荐独立安装 CREST 3.0.2；确认配套 xTB、参数与动态库。`obabel` 用于转换 PDB、MOL2 与 XYZ。 |
| Shermo、isostat、工作簿 | `software.shermo` 指向站点安装或辅助资源的 Shermo。`resource_bundle` 指向含 `isostat`、`share/xtb` 的资源根目录；NMR 项目还需要 `upstream/DP4plus.xlsx`、`upstream/STS.xlsx`。 |
| Linux / 调度客户端 | Bash、`tee`、`flock` 及所选后端客户端；登录和计算环境都须能访问项目和所需软件。 |

随包的 CREST 2.12 用于历史复现。正式运行 ZIP 和 Linux 资源 tar 记录 Unix 模式；在 Linux 解包后，从程序根目录验证归档的资源校验表和执行权限：

```bash
(cd confonmr-resources && sha256sum -c SHA256SUMS.txt && test -x isostat)
```

上述命令用于带归档内校验表的资源包；来源、许可和原始归档见[资源清单](../confonmr-resources/README.md)。单独构象项目建项不复制 NMR 工作簿，但通用 `check` / `doctor` 仍检查资源包中的工作簿。

## 2. 按站点初始化方式配置

### 有 Environment Modules 或 Lmod

在 `config/cluster.json` 中将真实模块名按加载顺序填入 `modules`；非登录 shell 没有 `module` 时可用绝对路径指定 `module_init`，不指定则先查现有 `module`，再尝试常见初始化文件。用 `module_use` 增加站点模块目录；只在确认不依赖继承模块时使用 `module_purge: true`。如果模块使匹配的 `mpirun` 可从 `PATH` 找到，`software.openmpi` 可填 `"auto"`。核对 `software.orca` 等命令实际解析到的版本；Gaussian 已由模块正确初始化时，`gaussian_profile` 可留空。

### 无模块系统

用 `modules: []`、`module_use: []`、`module_purge: false`、`module_init: ""`（可选项也可省略）。用 `env_setup` 依序加载可信的绝对路径初始化脚本，或者用 `path_prepend`、`ld_library_path_prepend` 和纯字符串 `extra_env`。Gaussian 如需原厂 profile，填写 `gaussian_profile` 的绝对路径；否则使用真实 `g16` 绝对路径，未设置 `GAUSS_EXEDIR` 时运行脚本会尝试推导。`init-local` 仅适用于目标 Linux（含 WSL2 / 容器），生成的是候选配置；没有发现软件时还要手工填补，不授权自动安装。

完整字段见 [配置字段手册](../config/README.md)。项目数据与站点配置保存在本地，不要把密码、私钥或机器私有配置纳入版本控制。

## 3. 实测和建立小项目

在程序根目录，按下列顺序执行（每次保存报告选一个新文件名）：

```bash
python cluster_config.py check
python cluster_config.py scheduler-type
python cluster_config.py doctor --json --output doctor_report.json
```

`check` 校验结构、Python 路径和资源文件；`doctor` 在非登录 Bash 中加载生成的环境，启动目标 Python，检查软件、辅助资源和调度器，不提交或取消作业。`fail` 应解决后重试，`warn` 要核对是否影响本站流程；报告不等于队列或真实计算验收。首次迁移建议按 [AI 辅助指南](AI_MIGRATION_DEBUG.md) 分享经过脱敏的诊断。集群还应在管理员允许的计算分配中核验软件、架构与配额，不能将登录节点的资源报告当作计算分配。

在程序目录用 `bash 00_new_project.sh` 交互建项，或从 Studio 导出目录导入（新项目目录不能已存在）：

```bash
bash 00_new_project.sh /path/to/new_project --from-export /path/to/export/studio_export.json
python cluster_config.py doctor --json --job /path/to/new_project/job.json
```

一并传输导出的 PDB 与实验表。`--job` 仅验证可生成提交参数，不保证站点接受分配。在已获准试跑的目标环境，用一个小候选先验收，然后在项目目录使用 `bash 01_submit.sh`、`bash 02_status.sh`；已有结果的比较、收集用 `bash 03_compare.sh`、`bash 04_collect.sh`。`--foreground` 只用于 Local。取消本项目已登记且状态可核实的作业：`python workflow/project_console.py cancel . --job-id '<ID>'`，再查看 `02_status.sh`。

新项目保存 `workflow/config/cluster.json`、`workflow/cluster_runtime.sh`、`job.json`、`project.ini`、程序哈希与参数预览。移动已运行项目先归档完整输入、冻结程序及输出；路径改变后要单独验收续跑。组间迁移优先在目标机从导出或输入新建项目，不把原项目的锁或台账复制成新项目，也不手工修改冻结脚本来切换调度器。

## 提交状态不明时

查询超时、连接失败、权限异常或输出不可解析时，状态为未知：保锁、拒绝重复提交，而非当成已结束。Slurm 队列消失还须查主作业的记账记录；SGE 内置查询不能把消失判作终态。状态已知的失败作业也不等于计算成功，应检查退出码、日志和阶段回执。

如果冻结项目的 `workflow/.submission_uncertain.json` 存在，程序会拒绝再次提交。不要删标记、锁或台账来尝试解卡；先保留标记、`workflow/submissions.tsv`、`提交记录.json`、`运行日志/submit_*.log`，以及相应队列/记账记录（Local 再看 `.local_jobs/`）。按时间、配置和候选批次请站点管理员或项目负责人核对是否收单。若已收单，先核对并保全完整作业号和可验证台账，等作业状态落定；仅在人工确认是否收单并妥善处置原作业与台账后，才可人工归档/移走该标记，再跑 `02_status.sh` 核对。仍不能确认则保持标记、不重提。

## 常见故障

| 现象 | 先检查与处理 |
|---|---|
| ORCA 的 UCX / BTL 报错 | 对照 ORCA 发行说明核对 MPI ABI 和 `mpirun --version`；不要默认照搬旧站 `OMPI_MCA_btl=self,vader,tcp`。确有站点要求才在 `orca_mpi_env` 设置。 |
| 找不到 MPI 的 `.so` | 检查 `openmpi` 根目录或实际 `mpirun`；运行环境会检查 `lib` 与 `lib64`，再核对依赖、优先级和同套 MPI 组件。 |
| `GAUSS_EXEDIR` 未设置或缺 `l1.exe` | 检查 `g16` 符号链接最终路径、Gaussian 安装与 profile；不要从另一版本复制内部模块。 |
| CREST / xTB 启动失败 | 看版本检查、xTB 的 `ldd` 缺库、动态库前置路径和 `XTBPATH`；兼容库要与目标架构和软件构建匹配。 |
| `LANG=C` 下中文路径异常 | 用 `locale -a` / `locale charmap` 确认可用 UTF-8 locale；运行脚本尝试 `C.UTF-8`、`en_US.UTF-8` 并启用 Python UTF-8。PBS 项目路径仍不得含空格、逗号或控制字符。 |
| `PBS_NODEFILE` 只有一行 | 单一主机名合法，但需核实际槽位。核数取文件行数与有效 `NCPUS`、`PBS_NCPUS` 中最大值；确认 PBS 单节点资源写法，不伪造节点文件。 |
| 宿主机内存充足却拒绝运行 | 以实际作业/容器有效配额为准，核对 cgroup 限制与当前占用、Slurm 内存分配和安全余量；按实际配额调整每批资源与并发，不能绕过检查。 |
| `isostat` / Shermo 报 glibc、libgfortran 或 ELF 架构错误 | 用 `doctor` 在目标 Linux 复核，换与机器架构和目标 glibc 相容的可信构建，不用不兼容的预编译文件。 |
