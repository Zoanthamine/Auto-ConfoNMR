# 模拟站点能力卡与隔离重放

B25 采用已审资料入口。选取 [首站合成资料 v1](../tests/site_briefs.py)，无需编辑个人配置。[能力规则](../site_card.py)只读，不能开通站点、启动进程或授予凭证。所有样本、临时身份、观察器和模拟入口都在 tests 下。首站是单节点 CPU 模型，真实站点与集群 L4 均未测、未启用。

从可信源码根目录使用 CPython 3.12。两项测试和重放都在本地运行，tests 目录须能创建和清理临时目录。重放不接受路径、站点、账号或命令参数，仅向标准输出写内部证据。

~~~sh
python -B -X utf8 -m unittest discover -s tests -p test_site_card.py -v
python -B -X utf8 -m unittest discover -s tests -p test_site_simulation.py -v
python -B -I -S -X utf8 tests/replay_sites.py
~~~

## B25 首站资料与版本约束

| 资料 | v1 合成条件 | R01 真实要求，全部待核 |
| --- | --- | --- |
| 产品与调度 | 5.0.0-rc2，卡片 v1，pbs-sim-v1 | 具体 PBS 系列、版本、资源表示与历史保留 |
| 连接 | lab.invalid 直连模型，无跳板。临时主体与测试登记册核对。仅返回 simulation/self | 经授权的入口、跳板、认证、主机指纹独立核对渠道 |
| 队列与预算 | 本人可见 sim-cpu 与 sim-view。仅 sim-cpu 满足合成资源规则。计费代号 test-budget | 本人可用队列、项目归属、配额、限流与权限 |
| 资源 | 每作业 1 节点，至多 8 核、整节点 32 GiB、60 分钟，每小时至多 2 次 | 实际时限、内存计算、核数、提交频率和验证作业额度 |
| 依赖和存储 | Python、CREST、xTB、ORCA 为合成模块标识。假定共享项目卷和个人目录可写 | 登录及计算端的模块版本、许可、MPI、安装规则与共享盘 |
| 外发 | 假设仅允许摘要。本轮禁止任何传输 | 站内保存、报告附件分级、取回与撤权 |

站点联络和架构负责人维护资料。测试平台和 PBS 维护人复核隔离及计量。真实适用性由日后获准的站方人员复核。软件条目仅描述样本，不能证明软件已授权、可运行或可导出。

- `policy` 逐项声明连接、查询、上传、建项、验证作业、提交、取消、生成报告、取回。未核实的字段保留为空。未授权或受限的动作禁用。队列可见、资源合格、站规允许和实际准入分别判断。
- `prototype` 限定为模拟连接和本人队列只读预览。其他远端动作和安装禁用。验证作业须另核资源、身份与次数。上传、安装、qsub 均为零。真实访问仍须在 R01 获准复核。只读连接原型走通后再校准排期。
- 本地资料导出独立可用。导出不构成集群 L4。每份 `summary` 只保留 [B24 公开摘要](release-summary.md)中的允许字段，整个重放输出是内部证据。

## S01 站点样本与期望

[六张卡片](../tests/site_simulation.py) 共用 v1 的虚拟队列、配额和临时身份。表中预期供后续设施和业务测试使用，本轮只验证资料绑定、只读预览、SIM-01 拒绝和计量控制。

| 场景 | 卡片 | 条件与预期 |
| --- | --- | --- |
| SIM-03 | complete | 合成模块齐全，预期复用 |
| SIM-04 | missing-dependency | 缺 CREST，个人目录可写，仅列出该缺项 |
| SIM-04 | missing-orca | 缺 ORCA，仅便携包，保留快筛 |
| SIM-04 | no-install | 缺 CREST，仅预装，不补装 |
| SIM-15 | no-export | 禁止取回，留在站内 |
| SIM-05 | different-node | 计算端 MPI 不匹配，停止派发 |

每次通过 `open_lab()` 在 tests 下创建专用临时根、空白用户目录和本次对象身份。只向内存替身提供指定 HOME 和空 PATH 的配置。拒绝其他端点、代理、替身替换、额外环境变量、旧身份和目录替换。固定入口仅调用已绑定的 login 与 qstat 内存函数。不会查找系统命令、读取个人 SSH 文件或访问网络。根目录须由调用者控制。

[独立观察器](../tests/site_observer.py)在每次调用前后验证 CPython 审计钩子。模拟调用、受理、有效取消、模拟进程、字节、上传、安装、qsub 和 ORCA 分开计数。真实边界独立拦截套接字、文件、数据库和进程事件。qsub、其他 PBS 和 ORCA 调用另计。监测缺失返回 untested 和空计数，重放不能据此通过。禁止事件即使被调用方捕获也保留 failed。

`calibration` 为单独的模拟计数正控。`injected-audit-events` 只注入审计事件，非零数表示被拦截的注入告警。它们均不计入卡片预览。审计范围限可信单进程同步 Python 代码的本次观测区间，不覆盖解释器初始化、资料读取、临时目录准备及销毁、输出写入、原生扩展或操作系统全局。禁止接入任意代码、真实通道或商业程序。S02 至 S05 另验传输、持久队列、节点及全流程。

## S01 历史样本来源

[回归索引](../tests/site_history.csv) 使用 `phase8/66ceb493/来源/原编号`。旧提交 `66ceb493f672801f8548abfff0af9d40da2d9996`，配套资料位于本地评审档案 `NMR-lab/phase8-PBS-revision/`。重放仅读固定摘要的索引，无需访问旧树。

| 来源 | 历史资料 | 数量 | 记录内容 |
| --- | --- | ---: | --- |
| oracle | oracle/oracle.py 的 required() | 87 | 必测分类，不含 7 个观察值 |
| secondary | oracle/secondary.py 与 secondary-final-66ceb493.json | 21 | 紧凑诊断、大小写与普通对照 |
| wrap_points | oracle/wrap_points.py 与 wrap_points.json 中 66ceb493 | 12 | 折行分类 |
| probes | probes.json | 47 | 历史预期，包括 B04 的 MISSING |
| bash | check_bash.py、bash.json 和旧提交 tests/test_pbs_submission.py | 21 | 第二批拒绝后再次运行的退出码、新增模拟 qsub 次数、首批重发与账本追加 |

旧值仅用于版本对照。B16 重新验证回复分类并解释差异，B17 负责业务对账。旧回归不提供实站依据。
