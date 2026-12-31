# 内部桌面安装与维护 · Internal desktop setup

[Windows 11 x64](windows/README.md) · [Ubuntu 22.04 x86-64](ubuntu/README.md) · [支持与未验范围 · Support and pending checks](../docs/development-scope.md)

## 中文

### 初次安装

仅在获准的隔离测试环境使用 `INTERNAL-TEST`。这些载体没有生产签名。先核对独立可信渠道记录的文件名、版本、平台与完整载体 SHA-256。摘要不符、来源不明或权限不足时停止，保留原安装和项目。

1. **Windows** 以当前用户运行 EXE。系统在个人临时目录解包并验证内容，无需系统 Python。**Ubuntu** 用图形软件管理器打开 deb，按系统提示核对依赖与安装权限，然后从菜单选择「Auto-ConfoNMR 安装与维护」。系统安装源与个人副本独立管理。
2. 检查个人目录、快捷方式、变更文件数量和临时空间，阅读许可与第三方说明后确认。安装完成可立即打开工作台，也可稍后从用户目录的 `Auto-ConfoNMR.lnk` 或 `Auto-ConfoNMR.desktop` 启动。
3. 默认仅建模。添加 SDF，核对原子编号，导出再打开便携 ZIP。只建模无需 WSL 或计算工具。需要本机计算时另开[环境管理](../docs/local-setup.md)，确认目标、组件、许可和资源。安装不会自动试算、建项、提交或交付报告。

### 已有站点登记时打开 PBS 工作台

普通快捷方式继续打开本机工作台。若站点已单独授权，请用安装完成时显示的 **Auto-ConfoNMR-PBS**。在 Windows 文件资源管理器中打开 `%LOCALAPPDATA%\Auto-ConfoNMR-app`，进入本次安装确认的版本目录，双击 `Auto-ConfoNMR-PBS.cmd`。Ubuntu 可在支持快捷操作的桌面上右键个人快捷方式，选“打开已登记的 PBS 站点”，或在个人目录的 `Auto-ConfoNMR-app` 下进入同版目录，运行 `Auto-ConfoNMR-PBS`。并存多个版本时请核对安装路径，不按目录名猜测新旧。

在系统对话框选取站方为本人准备的私有登记 JSON。取消即退出，不会自动连接。进入工作台后选“远程 PBS → 环境管理”，核实站点并按[站点说明](../docs/pbs-project.md)继续。每次启动重新选择，登记与密钥不要放进安装目录、设置迁移包或结构方案。V6.2 方案请在工作台单独导出，设置迁移中的建项参数只覆盖 V5。

### 升级、恢复和移除

- **切换版本**。先停止本窗口的新提交与交付，按原请求核实作业状态。任务未明时暂不切换。关闭工作台，保留原工程、工作流快照、旧版载体与旧计算环境。核对新载体后启动，确认预览。不同版本使用独立目录。
- **回退**。在相同检查后重开原可信载体，确认切回旧版并核对快捷方式。Ubuntu 按系统策略先恢复对应的安装源。计算环境需通过[独立恢复流程](../docs/local-continuity.md)复检版本、站点、台账和权限。禁止把新文件覆盖到旧工程。
- **修复**。中断或缺件时重开匹配的完整载体，按预览补齐。空间不足先释放对应卷空间。发生同名快捷方式冲突时先核对归属。原请求失去响应时只查原记录，避免重复提交。
- **卸载**。从同版维护入口选择「否」进入移除预览，核对目标后再确认。仅移除当前受管应用和链接，保留其他版本、项目、报告、台账、许可、ORCA、WSL 与系统依赖。Ubuntu 可另从软件管理器移除系统安装源和菜单。计算环境的「预览卸载登记」只撤销激活登记。

## English

### First installation

Use `INTERNAL-TEST` only for authorized, isolated testing. These installers have no production signature. Compare the file name, version, platform and full installer SHA-256 with an independently trusted record. Stop on any mismatch, unknown origin or insufficient permissions. Keep the previous installation and projects intact.

1. **Windows** users run the EXE as the current user. The installer unpacks and checks the contents in a personal temporary directory. It requires no system Python. **Ubuntu** users open the deb in a graphical package manager, review the requested dependencies and permissions, then choose the Auto-ConfoNMR setup and maintenance menu entry. The system package and personal copy are managed separately.
2. Review the personal directory, shortcut, changed file count, temporary storage and license notices before confirming. Open the workbench immediately or later with `Auto-ConfoNMR.lnk` or `Auto-ConfoNMR.desktop` in the home directory.
3. Start in modelling mode. Add an SDF, check atom numbering, export a portable ZIP and reopen it. Modelling needs no WSL or computation tools. For local computation, open [environment management](../docs/local-setup.md) separately, then confirm the target, components, licensing and resources. Installation grants no trial run, project creation, submission or delivery.

### Opening a registered PBS site

Use **Auto-ConfoNMR-PBS** in the version directory shown at installation. On Windows, open `%LOCALAPPDATA%\Auto-ConfoNMR-app` in Explorer, select the verified version and double-click `Auto-ConfoNMR-PBS.cmd`. On Ubuntu use the shortcut action **Open registered PBS site** where supported, or run `Auto-ConfoNMR-PBS` in the matching version under `~/Auto-ConfoNMR-app`.

Select your private registration JSON in the native dialog. Cancel to exit. Opening the workbench does not connect to a site. Choose Remote PBS and Environment Management, verify the site, then follow the [site guide](../docs/pbs-project.md). The usual shortcut stays unregistered. Keep registrations and keys outside the installation, settings exports and structure plans. Transfer V6.2 plans separately from V5 project preferences.

### Upgrade, recovery and removal

- **Switch versions.** Stop new submissions and deliveries in this window. Look up original requests before switching. Wait for unclear job states to be resolved. Close the workbench. Keep the projects, original workflow snapshots, previous installer and compute environment. Verify the new installer, open it and confirm the preview. Versions use separate directories.
- **Roll back.** Repeat those checks, reopen the previous trusted installer, confirm the switch and verify the shortcut. On Ubuntu, restore the corresponding system package first under local policy. [Recover the compute environment separately](../docs/local-continuity.md) and recheck the version, site, ledger and permissions. Preserve each frozen project's files.
- **Repair.** After interruption or missing files, reopen the matching complete installer. Check the repair preview. Free space on the affected volume when needed. Verify the owner of any conflicting shortcut. If a response was lost, look up the original request before attempting any further action.
- **Remove.** In the matching maintenance entry choose **No** to preview removal, then verify the target and confirm. Removal covers only the current managed application and shortcut. It keeps other versions, projects, reports, ledger, licenses, ORCA, WSL and system dependencies. On Ubuntu, remove the system package and menu separately in the package manager if needed. Deregistering a compute environment only removes its active registration.

## 组件交接

沿用安装器的目标身份、排他锁、原子发布和确认摘要。文件名均相对私有版本目录。桌面版本绑定完整成员清单，计算包仍使用 desktop.json 的 compute.pin 并交给本机向导按任务选择。组件准备应返回以下预览字段，授权仅适用于用户确认的精确计划。

```json
{"schema":1,"action":"install","target":"windows-desktop","source":"offline","download_bytes":0,"peak_extra_bytes":4096,"steps":["stage","verify","activate"],"compute_authority":false,"production_release":false}
```

缺少组件时示例为 `{"error":"missing_kit","repair":"重新选择匹配的完整离线包"}`。来源、摘要或签名不匹配时拒绝激活。空间不足时先释放目标卷空间。另有安装在进行时等待其结束。状态或身份变化时重新预览。作业未明时只核对原站点台账。中断后重开原安装程序，逐件复核暂存，仅补齐未通过项。


### V6.2 PBS 试用包

从已核验的源码根目录运行 `python packaging/pbs/build.py Auto-ConfoNMR-V6.2-PBS.tar.gz`。脚本按 PBS 快照清单添加向导、说明与配置示例，打印整包 SHA-256。将摘要经可信渠道提供给使用者。交付前在干净目录解压，执行 `sha256sum -c code.sha256 --quiet`，再按 [PBS 首次使用](pbs/README.md) 操作。此试用包没有正式发布签名。
