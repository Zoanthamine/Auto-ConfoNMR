# 站点配置字段手册

在目标 Linux 环境，将 [PBS](cluster.example.json)、[Slurm](cluster.slurm.example.json) 或 [Local](cluster.local.example.json) 示例复制为 `config/cluster.json`；本机也可运行 `python cluster_config.py init-local` 生成候选配置。填写实际路径及队列，不提交私有配置。[迁移步骤](../docs/MIGRATION.md)说明如何用 `check` 和 `doctor --json` 验证配置。新建项目冻结站点设置与程序，修改程序目录的配置不会覆盖既有项目。

## 必填顶层字段（10 项）

| 字段 | 类型与用法 |
|---|---|
| `python` | 含项目依赖的 Python 绝对路径；推荐使用 [environment.yml](../environment.yml)。 |
| `projects_root` | 交互建项使用的绝对路径。 |
| `scratch_root` | 站点 scratch 绝对路径；Local 默认在其下建槽位锁目录。计算过程文件仍写在各项目中。 |
| `resource_bundle` | 辅助资源目录的绝对路径；见[资源清单](../confonmr-resources/README.md)。 |
| `software` | 必含 `g16`、`formchk`、`orca`、`openmpi`、`crest`、`shermo`、`obabel`。推荐绝对路径；命令名须能在作业环境的 `PATH` 解析。`openmpi` 是安装根目录绝对路径，或用 `"auto"` 从 `mpirun` 推导。可选 `xtb` 和历史键 `multiwfn`、`vmd`、`gmx`。 |
| `modules` | 按顺序加载的模块名数组；不需要时 `[]`。 |
| `gaussian_profile` | 初始化脚本绝对路径，或 `""`。已由站点环境设置 `GAUSS_EXEDIR` 时可留空；若未设置且 `g16` 是绝对路径，则沿真实可执行文件推导。 |
| `path_prepend` | 前置到 `PATH` 的目录数组；可为 `[]`。 |
| `ld_library_path_prepend` | 前置到 `LD_LIBRARY_PATH` 的目录数组；可为 `[]`。 |
| `scheduler` | 只选一个 `type`，其余字段按下列类型填写。 |

## 可选顶层字段（7 项）

| 字段 | 默认 | 用法 |
|---|---|---|
| `module_init` | `""` | 启用模块加载时显式指定初始化脚本绝对路径。 |
| `module_use` | `[]` | 按序 `module use` 的目录数组。 |
| `module_purge` | `false` | 加载前是否执行 `module purge`；确认站点没有必须继承的模块再开启。 |
| `env_setup` | `[]` | 可信初始化脚本的绝对路径数组，在模块加载后依次 `source`（有无模块均可用）。 |
| `extra_env` | `{}` | 最后导出的环境变量；键为有效环境变量名，值是单行字符串，不做 shell 展开。不放口令。 |
| `orca_mpi_env` | `{}` | 只为 ORCA 进程设置的环境变量对象；与 `extra_env` 同样的键和值规则。默认不强制 `OMPI_MCA_btl`。 |
| `defaults` | `{}` | `cores`、`memory_gb`、`orca_maxcore_mb` 为新项目资源默认值（正整数，未设沿用 [job.example.json](../job.example.json)）；`mem_safety_margin_gb` 为非负有限数，默认 4 GiB。`orca_maxcore_mb × cores` 必须严格小于 `memory_gb × 1024 × 0.85`。 |

有 Environment Modules / Lmod：填写 `modules`，按需加 `module_init`、`module_use`、`module_purge`，加载 MPI 后可用 `software.openmpi: "auto"`。无模块系统：设 `modules: []`、`module_use: []`、`module_purge: false`、省略 `module_init` 或设 `""`，用 `env_setup`、软件路径和 `extra_env` 管理环境。仅 `module_init` 非空而不启用其他模块选项，不会触发模块初始化。生成的 `workflow/cluster_runtime.sh` 在资源含 `share/xtb` 时前置 `XTBPATH`，默认设置 `OMP_STACKSIZE=4G`，且在可用时启用 UTF-8 locale。

## PBS

| `scheduler` 字段（全部必填） | 含义 |
|---|---|
| `type` | `"pbs"`。旧五键配置和旧 PBS 作业记录不必迁移。 |
| `queue` | 站点实际队列名。 |
| `walltime` | `HH:MM:SS`（小时可多于两位）。 |
| `node_resource` | 单节点资源表达式，必含 `{cores}`，可用 `{memory_gb}`；如 Torque `nodes=1:ppn={cores}`，或按站点规则使用 `select=1:ncpus={cores}:mem={memory_gb}gb`。 |
| `extra_qsub_args` | 额外 argv 数组（如站点要求账户，可填 `["-A", "project_account"]`）；无需时 `[]`，不要覆盖单节点分配或程序管理的 `-v`。 |

PBS 的项目路径不要含空格、逗号或控制字符。保留完整作业号（例如 `123.pbs.example.org`）。

## Slurm

| `scheduler` 字段 | 含义 |
|---|---|
| `type`、`partition`、`time` | 必填；`"slurm"`、真实分区及 `HH:MM:SS` 或 `D-HH:MM:SS`。 |
| `account`、`qos`、`constraint`、`gres` | 可选单行字符串，省略或设 `""` 时不请求对应参数。 |
| `cpus_per_task_format` | 默认 `"{cores}"`；生成值须为整数且不小于应用核数。 |
| `mem_format` | 默认 `"{allocation_memory_gb}G"`，申请 `ceil(memory_gb + mem_safety_margin_gb) + 1` GiB。`"{memory_gb}G"` 仅申请应用值，通常不够覆盖运行余量。JSON `null` 表示程序不生成 `--mem`，不是 `--mem=null`。 |
| `use_scheduler_tmpdir` | 布尔值，默认 `false`；只有启用且计算节点的 `$SLURM_TMPDIR` 是目录时，才用于 Gaussian 临时文件。 |
| `extra_sbatch_args` | 额外 argv 数组，默认 `[]`；如 `["--reservation=site_reservation"]`。禁止用它重定义节点数、任务数、CPU/任务、数组、异构分段、脚本、导出或回执接口；`--nodelist` 只允许一个明确节点。 |

资源格式支持简单的 `{cores}`、`{memory_gb}`、`{allocation_memory_gb}`，不用表达式、格式修饰或转换。不要在 `extra_sbatch_args` 重复配置内存、Account、QoS 等；只保留一处资源请求。站点路由用 `--clusters=<站点集群>`，保留回执的完整 `id;cluster`。详见 [Slurm 指南](../docs/SLURM_GUIDE.md)。

## Local

| `scheduler` 字段 | 含义 |
|---|---|
| `type` | 必填 `"local"`。 |
| `max_concurrent_batches` | 正整数，默认 `1`；同一站点锁目录中同时运行的批次数，不是单批候选数。 |
| `max_cores`、`max_memory_gb` | 每批 CPU / 应用内存整数上限，`0`（默认）不加站点固定上限；仍受目标机实际可用资源约束。 |
| `lock_dir` | 默认 `""`，此时使用 `<scratch_root>/.confonmr_local_locks`；显式设置时须为绝对路径。 |

同一主机同一账户需要统一 `scratch_root` / `lock_dir` / `max_concurrent_batches`；不同锁目录不会共享槽位，跨机器不能把它当分布式队列。详见 [Linux 本机指南](../docs/LOCAL_LINUX.md)。

## 扩展调度器

LSF、SGE 与 Custom 接口已经实现，但仅有 Mock 验证。站点模板是可信的固定 argv，不经 shell 自动解析；禁止包装器对展开参数使用 `eval` 或将其拼为 shell 程序。三个后端共用冻结的 `run_nmr_core.sh`，没有独立 `.lsf` / `.sge` 脚本。

| `scheduler` 字段 | 合法占位符与输出 |
|---|---|
| `submit_cmd` | argv 首项为固定可执行命令；必含 `{script}`（入口路径）及 `{env}`（逗号分隔的 `K=V` 环境导出；含 `JOB_CONFIG`、`CONFONMR_WORKFLOW_HOME`、`CONFONMR_SCHEDULER`，按需含候选子集）；可用 `{cores}`、`{memory_gb}`。stdout 去除首尾空白后须完整匹配回执正则。 |
| `status_cmd` | 必含 `{job_id}`；覆盖命令 stdout 恰好返回查询对象的一行 `id state`，无标题。内置 SGE 使用下述 XML 快照例外。 |
| `list_cmd` | 可用 `{user}`；覆盖命令输出 `id state` 每行一个，无标题；空输出仅在确实没有记录时合法。 |
| `cancel_cmd` | 必含 `{job_id}`；零退出且无 stderr 才确认请求发出，不等于作业已结束。 |
| `job_id_regex` | 单行 Python 正则，恰好一个 ID 捕获组；LSF/SGE ID 为纯数字，Custom 允许字母或数字开头，后续可用字母数字、`_`、`.`、`-`。 |
| `queued_states`、`running_states`、`finished_states` | 状态码数组，区分大小写、无空白、全局唯一，至少配置一个状态。 |
| `job_id_env`、`workdir_env`、`slots_env`、`hosts_env` | 仅 Custom 可选，填环境变量名而非变量值；站点须提供运行时作业号及可核实的节点数和核数。若不配置，使用归一化变量 `CONFONMR_JOB_ID`、`CONFONMR_WORKDIR`、`CONFONMR_ALLOCATED_CORES`、`CONFONMR_ALLOCATED_NODES`。 |

各后端起点（尖括号式作业号为输出示例，花括号为实际 argv 占位符）：

- `"lsf"`：内置提交 `bsub -n {cores} -R 'span[hosts=1]' -env 'all,{env}' {script}`，回执如 `Job <123> is submitted to queue <normal>.`；用 `bjobs -a -noheader -o 'jobid stat' {job_id}` 查询、`bjobs -noheader -o 'jobid stat' -u {user}` 列队、`bkill {job_id}` 取消。内置状态 `PEND`/`PSUSP`、`RUN`/`USUSP`/`SSUSP`、`DONE`/`EXIT` 分别对应等待、运行、终态。分配证据来自 `LSB_MCPU_HOSTS` 或 `LSB_HOSTS`。
- `"sge"`：内置提交 `qsub -terse -cwd -S /bin/bash -pe smp {cores} -v {env} {script}`，回执仅数字；查询和列队使用 `qstat -xml -u {user}`，取消用 `qdel {job_id}`。内置识别 `qw`/`hqw` 等待、`r`/`t` 运行，**列表消失不代表终态**。若要可靠续提，站点应提供结合历史/记账、按 `id state` 输出的 `status_cmd` 并显式配置 `finished_states`。核对 `smp` 是否适用以及 `NHOSTS=1`、`NSLOTS` 是否足够。
- `"custom"`：必填 `submit_cmd`、`status_cmd`、`job_id_regex`，自行填写状态码。`list_cmd` 和 `cancel_cmd` 在配置校验上可省略，但没有 `list_cmd`，项目入口不能核实队列并拒绝提交；没有 `cancel_cmd`，不能用项目取消入口。不要把无输出、超时、权限错误或未知状态改报成终态。

下面是 Custom 的 `scheduler` 对象示意，命令名需替换为站点实际提供且经过验证的包装器：

```json
{
  "type": "custom",
  "submit_cmd": ["/opt/site/bin/submit", "--script", "{script}", "--env", "{env}", "--cores", "{cores}", "--memory-gb", "{memory_gb}"],
  "status_cmd": ["/opt/site/bin/status", "{job_id}"],
  "list_cmd": ["/opt/site/bin/list", "{user}"],
  "cancel_cmd": ["/opt/site/bin/cancel", "{job_id}"],
  "job_id_regex": "Submitted ([A-Za-z0-9][A-Za-z0-9_.-]*)",
  "queued_states": ["WAITING"],
  "running_states": ["RUNNING"],
  "finished_states": ["DONE", "FAILED"]
}
```

这个示意要求提交输出形如 `Submitted job-123`，对应查询输出形如 `job-123 RUNNING`，并在执行环境提供归一化作业 ID、工作目录及单节点分配证据。

在程序根目录用 `python cluster_config.py submit-cmd /path/to/project/job.json` 预览 argv（不执行）。`doctor` 不自动运行 LSF、SGE 或 Custom 站点模板；应由站点管理员用真实队列、单节点证据和最小试作业验收。
