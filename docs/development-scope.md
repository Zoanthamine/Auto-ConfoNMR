# 开发验证范围与未验条件 · Development and pending checks

[中文入口](../README.md) · [English entry](../README.en.md) · [安装与回退 · Installation and rollback](../packaging/README.md)

## 当前范围

源码可用于本地开发与离线复核。`INTERNAL-TEST` 载体限获准的隔离环境，未经生产签名。**未签 L4，生产试用、正式下载和公开发包关闭。** 按提交、平台和输入分别记录结果。早期的实算样例保留原版本和环境限定。托管代码测试不覆盖操作系统安装、独立用户或真实计算站点。

普通 Web Studio 可建模、导出和查看报告。受信桌面默认仅建模，无登记的构象来源，不受理新任务，不写入交付目录。安装桌面、配置环境、试算、建项、提交和交付分别确认。重载或关闭向导会撤销当前窗口的写权限。停止新操作后，既有任务仍可能在运行。先按[原请求核对](local-reconciliation.md)，只使用仍获准的查询和历史查看入口。

| 平台或功能 | 当前开发验证方法 | 触发复验的条件与负责人 |
| --- | --- | --- |
| Windows 11 x64 | 独立个人目录回放 EXE 安装、建模和移除。已有 WSL2 Ubuntu 22.04 用于 Linux 路径。缺失、授权拒绝和重启状态用系统替身模拟 | 平台维护者在无 WSL 的净机与新账号上复验系统授权、首启、真正重启、断电恢复与回退 |
| Ubuntu 22.04 x86-64 | 同机 WSL2 与图形会话中使用临时系统根和用户目录，核对 deb、菜单、个人安装与移除 | 平台维护者在原生 Ubuntu 桌面净机用新用户复验图形软件管理器、系统依赖、实际安装与回退 |
| 本机快筛与精修 | [合成报告回放](../tests/first-report.md)覆盖 SDF 快筛、完整 GFN2 升级与 SDF 直接精修。系统配置和工具输出采用替身。另有旧版本实算回执 | 获准新计算后，由平台和科学复核者检查实际软件、MPI、图形水分子自检、首份预测报告及中断恢复。方法、模板、版本或硬件改变后重验 |
| 多用户试用 | 隔离台账、受控停止、权限关闭、原请求查询与历史报告 | 产品与运行负责人在真实多用户环境验证在途作业退出和权限隔离，完成平台验收后再决定试用 |
| 便携工程和报告 | 同机 Windows 与 WSL 双向重导，[核对 ZIP](local-intake.md)、目录与[单个 HTML](local-selection.md) | 取得可分享的数据后，由兼容性复核者安排第二台设备及未参与开发的新用户复验 |
| 实验配对 | 合成配对、预测、错配拒绝和历史输出只读回放。零峰只出预测，不给实验排名 | 数据提供方与科学复核者在获准同一样品的真实峰表、映射及输出后，用正式 Studio 复验。需要实算时单独取得许可 |
| 远程 PBS | [隔离端点、模拟队列与合成节点](site-simulation.md)检查向导和恢复流程。无真实站点写权限 | 站点管理员与远程平台负责人获准后先核对规则，再验实际认证、提交、监控、重连、取消和报告回传 |
| 生产发布 | 复核源码、依赖记录、内测载荷、离线缓存和切换流程。测试签名只在隔离环境生效 | 版本负责人与独立复核者在来源、签名、信任、再分发、真实安装及回退均有证据后单独作出发行决定 |

[Windows 向导](local-windows.md)接受符合要求的既有 WSL2 Ubuntu 22.04、24.04 和 26.04 x86-64，另装独立实例时选择 26.04。此处只记录既有 22.04 环境，其他版本与新注册仍需各自复验。

更新桌面或计算组件前，保存原工程、工作流快照和旧版可信载体。来源、站点、输入或已批准计划变化时重新预览。任务状态未明时先查原台账。更换平台、运行时、样品或方法后只沿用仍能核验的证据，未验能力继续关闭。

## Current scope

The source supports local development and offline review. `INTERNAL-TEST` installers are unsigned and restricted to authorized, isolated environments. **There is no L4 sign-off. Production trials, downloads and public packaging remain disabled.** Results apply only to the tested revision, platform and inputs. Earlier calculations retain their original scope. Hosted software checks do not cover OS installation, independent users or live compute sites.

Ordinary Web Studio supports modelling, export and report viewing. The trusted desktop starts in modelling mode with no registered ensemble source, new job admission or delivery writes. Confirm desktop installation, compute setup, trial runs, project creation, submission and delivery separately. Reloading or closing the wizard revokes that window's write access. Accepted jobs may continue. [Check the original request](local-reconciliation.md) using the remaining authorized query and history functions.

| Platform or feature | Development checks | When to retest and who reviews |
| --- | --- | --- |
| Windows 11 x64 | EXE installation, modelling and removal in temporary user directories. Existing WSL2 Ubuntu 22.04 for Linux paths. Simulated missing WSL, denied consent and restart states | Platform maintainers need a clean machine without WSL and a new account to check OS consent, first launch, actual restart, power loss and rollback |
| Ubuntu 22.04 x86-64 | deb metadata, menu entry, personal install and removal in temporary system and user roots under WSL2 with graphical access on the same machine | Platform maintainers need a clean native Ubuntu desktop and new user to verify the graphical package manager, system dependencies, installation and rollback |
| Local screening and refinement | [Synthetic report replay](../tests/first-report.md) covers SDF screening, complete GFN2 upgrade and direct SDF refinement with simulated provisioning and tool outputs. Older calculation receipts remain separate | With permission for new computations, platform and science reviewers check actual tools, MPI, graphical water test, first prediction and recovery. Repeat after method, template, version or hardware changes |
| Multi-user trials | Isolated ledger, controlled stop, permission revocation, original request lookup and historical reports | Product and operations owners verify in-flight job termination and access boundaries with real users, then decide on trials after platform acceptance |
| Transfer between users | Same-machine Windows and WSL round trips, [ZIP](local-intake.md), folder and [single HTML checks](local-selection.md) | Compatibility reviewers need shareable data, a second device and a new user outside the development team |
| Experimental comparisons | Synthetic pairs, predictions, rejection of mismatches and read-only replay. Zero-peak runs produce predictions without experimental rankings | Data providers and science reviewers need authorized peaks, mappings and outputs for the same sample in the full Studio workflow. Obtain separate approval for new calculations |
| Remote PBS | [Isolated endpoints, simulated queues and synthetic nodes](site-simulation.md) exercise the wizard and recovery. Live site writes remain disabled | Site administrators and remote platform owners must obtain permission, review local rules and verify real authentication, submission, monitoring, reconnection, cancellation and report transfer |
| Production release | Source review, dependency records, internal payloads, offline caching and switching. Test signatures apply only in isolation | Release owners and independent reviewers need provenance, signing, trust, redistribution approval and actual installation and rollback records before a separate release decision |

The [Windows wizard](local-windows.md) accepts compatible existing WSL2 Ubuntu 22.04, 24.04 and 26.04 x86-64 instances. New registrations target 26.04. This scope covers the existing 22.04 instance only. Other versions and new registrations require separate checks.

Keep original projects, workflow snapshots and the previous trusted installer before updating. Review changes to source, site, inputs or approved plans again. Check the original ledger if any job status is unclear. After platform, runtime, sample or method changes, reuse only evidence that still passes verification. Keep unverified capabilities disabled.
