# 第八批集成与内部试装

本期仅冻结隔离开发构建。Windows 与 Ubuntu 都使用同一份源码归档及 Linux 计算组件。PBS 只做隔离模拟。普通工作台不获得新的远程写入权限。历史试验、实际调度、科学验收、公开发布分别核对。

## 分层与兼容

[精确模块表](../tests/architecture/modules.csv)中 logical_id 标识迁移后的用例，旧导入名仍由兼容入口提供。领域层只可引用领域模块，不得反向引用入口、应用或平台驱动。清空的例外及跨层环不可恢复。

| 旧边界 | 共享逻辑 | 仍由外层处理 |
| --- | --- | --- |
| nmrflow、sampling | science_config、science_formats、sampling_chemistry、shift_statistics，原有 project_options | 流程编排、资源选择、工具调用与默认路径 |
| runtime_files、site_probes | evidence_files | 受信运行文件清单、安装与站点校验 |
| init_project、project_console、local_project | project_inputs、project_render、project_freeze | 本机工具探测、建项、复制及 CLI |
| experiment_batch、report_store、project_views | sample_analysis、report_index、project_files、project_overview | 落盘、站点进度与总日志 |
| report_publication、managed_reports | publication_case、managed_publication | 锁、发布、快照与管理台账 |
| managed_recovery、studio_runs | 恢复规则保留在应用层 | 台账事务、受控存储和实际调度由适配器提供 |

保留的同层延迟循环由任务管理维护人负责 ledger_dispatch、local_ledger、managed_jobs、managed_unit、managed_v5，由 WSL 维护人负责 wsl_control、wsl_delivery、wsl_protocol 以及 wsl_jobs、wsl_mirror。每次改动这些内部接口均需重放台账及跨端回归。禁止产生新的顶层环。模块静态检查另配合独立进程、受控导入、合成重放和新工程完整性测试。

## 受理、升级与回退

- [同一组用例](../tests/test_integration_adapters.py)在两种回执存储上重放 PBS，提交许可缺失时均拒绝。原生入口及 WSL 接收替身共用同一私有 v3 台账，换入口不迁移归属。
- 提交新请求前先只读核对工程与台账身份。接收端在同一台账对象上复核后才能写入。首次响应丢失时只查原实例。旧回执仍可读取。旧意图缺少身份时保留原件，停止自动接管。详见 [Studio](studio-runs.md) 与 [WSL](wsl-jobs.md)。
- 更新前关闭新受理，保留原工具、原工程及原台账。已受理、在途或状态未知的请求在原环境核实。只在允许升级的静止副本上核对备份、实例与摘要。断电后检查原版本及完整回执。退回旧应用不覆盖数据或自动降库。新旧版本按内容摘要识别，不能只看 VERSION。
- 共享计算文件变更需要复查本机与 PBS 的新冻结工程。历史工程不重写。旧版实测结论仍只属于原版。涉及实际执行、回传和科学结果的变动进入对应平台复验，不能从模拟推导生产签收。

## 构建与诊断

从干净提交使用 git archive --format=zip 生成源码，保留提交注释和独立摘要。使用与[桌面试装](desktop-package.md)一致的平台运行时。按 [Linux 构建器](../tests/build_compute.py) 的 assemble 步骤，把同一提交的 remote 清单与独立核验的运行时组装为配套组件。使用同一提交中 tests/build_candidate.py 的 --help 检查平台参数，提供归档、提交、运行时、计算包、新旧清单摘要及空输出目录。每个平台独立生成 INTERNAL-TEST 包，核对二次构建的字节摘要。恢复桌面版时重新选择保存的完整旧版本目录。

包内 INTERNAL-TEST.json 标记目标、最低要求、协议、项目摘要与禁用的实际站点。THIRD-PARTY.json 提供组件版本及来源，许可和引用见 [LICENSE_NOTICE](../LICENSE_NOTICE.md)。实际使用还需复核操作系统、图形服务、外部工具许可和站点策略。受限软件必须由用户按许可自备。应用包不得携带用户配置、私有样品、测试端、替身队列或故障设置。

内部样包只允许在已核验摘要的隔离环境中试装。使用独立的测试签名和测试信任域检查完整性，缺签名、缺依赖、清单或来源不符时停止。tests/test_supply_verify.py 中生产信任表为空，测试签名没有发布权限。平台签名、再分发核准、原生净机和真实站点验收未完成。出现异常时保留本机日志，外发前仅导出脱敏汇总，勿发送绝对路径、身份、结构或原始报告。

## Internal candidate only

Keep the full previous build and its ledger. Pin the original ledger instance before submitting work. After a lost response, reconnect to that instance and look up the request without resubmitting. Unknown ownership blocks automatic adoption. Reverting the application does not downgrade a database. The desktop images and Linux kit are for private testing only. Fixture signatures do not authorize release, redistribution, production computation or remote writes.
