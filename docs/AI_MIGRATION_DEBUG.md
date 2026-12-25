# 用 AI 辅助迁移与诊断 Auto ConfoNMR

Gaussian、ORCA、OpenMPI、CREST 及 Environment Modules/Lmod 在不同站点有不同版本、路径和配额。让 AI 对照脱敏的 `doctor` 结果逐项定位缺库、初始化和调度参数，通常比反复提交试错更有效；仍以目标站点文档和实测为准。

## 三步流程

1. **生成候选配置。** 在目标 Linux 本机用 `python cluster_config.py init-local`；在 PBS / Slurm 上复制对应的示例到 `config/cluster.json`，按 [迁移手册](MIGRATION.md) 填实际路径与后端。已有配置不要覆盖。先运行 `python cluster_config.py check`，解决结构和路径问题。
2. **保存诊断报告。** 在程序根目录运行 `python cluster_config.py doctor --json --output doctor_report.json`。报告中的 `checks` 各项包括 `status`、`summary`、`detail`、`hint`；`fail` 时退出非零也可能已成功写出报告，`warn` 表示需核对或未验证。`--output` 只能写新文件，复验用不同文件名。已有项目可以加 `--job /path/to/project/job.json`，仅验证提交参数可生成，不实际提交。
3. **脱敏后发给 AI 并复验。** 分享相关检查项，或补一小段已脱敏的报错日志末尾以及已知的站点限制。要求给出改 `config/cluster.json` 的最小建议；人工审阅后应用并重跑 `doctor`，处理 `fail`、解释剩余 `warn`，然后在目标运行环境验收小项目。即使全是 `pass`，也不等于队列配额、真实软件组合或量化结果已通过验收。

报告不转储完整环境变量、不原样打印工具输出；分享前仍要人工检查。去掉密码、私钥、Token、许可证凭据、内部服务器/账号、真实路径或未公开结构。不要贴完整环境、项目输入、真实 `cluster.json` 或所有日志；用一致的占位符保留路径关系和报错上下文。

## 提示词 A：无 `module` 的首次配置

```text
我要在目标 Linux 配置 Auto ConfoNMR V4.6.0。没有 Modules/Lmod，后端是
[local / slurm / pbs 中的一种]。下面是已脱敏的软件安装路径、目标机配额、
站点规则和 doctor 检查项：[粘贴]。

请依据本项目的 config/README.md 与相应 cluster.*.example.json 给出候选
config/cluster.json。无 module 依赖；解释是否需要 env_setup、extra_env、
gaussian_profile、orca_mpi_env，以及 defaults 应按哪些配额填写。不知道
的值请保留占位符并要求我确认，不要猜测站点设置。最后给出 check 和 doctor
复验命令，不运行安装或提交，不改科学协议或冻结项目。
```

## 提示词 B：逐条解释诊断失败

```text
下面是 Auto ConfoNMR V4.6.0 的脱敏 doctor --json 检查项及必要日志末尾：
[粘贴]。目标平台、后端和检查位置（登录节点或计算节点）：[填写]。

请逐条列出 fail / warn 的已知证据、最可能根因、还缺的证据，以及可在目标
环境运行的只读验证命令。优先用最小 config/cluster.json 改动修正，说明每项
为什么改、如何复验。若队列状态或提交回执不明，不要建议删锁、清台账或重提。
```

## 提示词 C：PBS 或 Slurm 队列资源

```text
我要为 Auto ConfoNMR 的单节点作业配置 [PBS / Slurm]。以下是管理员允许
读取且已脱敏的 qmgr（或 sinfo）输出、队列/分区规则、可用时限和资源配额：
[粘贴]。每批预期资源：[填写]。

请给出最小 scheduler 配置与 defaults.cores、defaults.memory_gb、
defaults.orca_maxcore_mb 建议，确保 orca_maxcore_mb × cores 严格小于
memory_gb × 1024 × 0.85。把应用内存、运行余量与集群申请内存分开；如果
Slurm 站点禁用 --mem，使用 JSON null 并说明所需的站点默认配额证据。
请指出调度器限制还需哪些证据，并给出 doctor --job 的只读复验命令，
不自行提交或取消作业。
```

## 配置与科学协议的边界

只允许提出站点配置和硬件资源参数变更。不为绕过报错而改 `calibration.json`、`b97_3c_stx150.json`、`resources/` 科学模板、采样或打分代码、计算指纹和阶段回执；不要修改冻结工作流、伪造调度状态或删除不明回执标记。需要管理员开权限、安装软件或在目标节点验证时，请把它列成单独步骤，由拥有权限的人执行。见 [提交状态不明的处置](MIGRATION.md#提交状态不明时)。
