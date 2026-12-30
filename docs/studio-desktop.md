# Studio 桌面工作流 · Desktop workflow

## 首次使用

```mermaid
flowchart LR
    A[仅建模 · 默认] --> B[批量添加 SDF]
    B --> C[核对候选与可选峰表]
    C --> D[便携导出 ZIP]
    D --> E[恢复便携包]
    A --> F[本机计算]
    A --> G[远程 PBS]
    G --> D
    F --> H[环境管理]
    H --> I[独立受信窗口]
    I --> J[选择已登记站点并复检]
    J --> K[核对计划并确认快照]
    F -->|跳过| A
    I -->|未确认站点| D
```

切换目标只改变提示并将目录操作切回导出。科学设置、结构顺序和峰表保持不变。在「高级设置」可记住当前浏览器来源的目标，或用练习包载入结构与设置并排除示例峰。第 04 步仍可显式选择旧版 PBS 直接建项。提交和报告发布均要另行授权。

## First use

```mermaid
flowchart LR
    A[Model only by default] --> B[Add SDF candidates]
    B --> C[Check atom IDs and optional peaks]
    C --> D[Export a portable ZIP]
    D --> E[Restore the ZIP]
    A --> F[Local calculation]
    A --> G[Remote PBS]
    G --> D
    F --> H[Environments]
    H --> I[Separate trusted window]
    I --> J[Choose a registered site and check it]
    J --> K[Review plan and approve snapshot]
    F -->|Skip| A
    I -->|No confirmed site| D
```

Use **Advanced** to remember a destination in the current browser origin or load a practice ZIP without experimental data. Destination changes preserve scientific settings, candidate order and peaks. The legacy PBS directory option remains available in step 04. Job submission and report publication need separate authorization.

## 入口与授权 · Entry points and permissions

| 入口 | 功能与限制 | English |
| --- | --- | --- |
| 工作台 `/`、`/index.html` | 本机建模、原有目录操作、导入导出和报告预览。普通网页不接收控制会话。 | Studio keeps the original modelling, directory, ZIP and preview features. No control session reaches this page. |
| 环境管理 | 桌面核对窗口、顶层来源与用户后打开新会话。普通浏览器仍可导出。 | The desktop checks the originating window, frame and user before opening an isolated wizard. Standalone browsers can still export. |
| 独立控制端口 `/wizard` | 仅有空壳。宿主按用户、会话和目标授予权限。刷新和关闭时撤销旧会话。 | The shell has no credentials. The host binds access to the user, session and target. Closing or reloading retires the previous desktop grant. |
| `GET /api/environment` | 仅持有宿主授予的发现权限时可用。缺失、不兼容或同名多个版本不能自动成为计算目标。 | This read-only catalogue requires a desktop grant. Duplicates and unverified records cannot select an execution target. |
| 作业与历史 | 只读回执可看批次、受影响候选及最后确认时间。受管作业按应用返回的能力显示动作与报告版本。 | Receipt access shows batch membership and the last confirmation. Managed jobs use application-supplied permissions and report versions. |
| `/viewer` 与离线报告 | 只查看已授权版本和允许的附件。报告留在沙箱内。 | Only approved reports and permitted attachments are available. The report stays sandboxed. |

## 旧环境检查范围

仅检查当前应用所在目录及当前用户的固定位置。读取安装记录 `desktop.json`、`active.json` 和站点元数据时拒绝链接、特殊文件和超大文件。不会根据记录中给出的目录继续查找。Windows 仅从当前用户的 Lxss 注册表列出 WSL 发行版，不调用 `wsl.exe`。Linux 只检查 `~/.local/bin`、`~/bin`、`~/opt/orca`、`~/orca` 下预定工具名的文件类型。远程 PBS 跳过本机工具和 WSL 检查。

发现结果只作提示。实际站点选择始终来自受信宿主的登记目录。多个候选版本需人工复核，选定站点后才可执行轻量检查。点击「重新检查」只刷新清单，不自动安装、试算、建项或提交。配置入口见[确认工程](studio-projects.md)。

## 离线资源和回退

`web_studio.py` 保留 CLI 和 HTTP 入口。`studio_requests.py` 负责建模和便携包处理。`studio_pages.py` 在本机组装 `studio_assets/` 下的离线文件，浏览器不从外部请求模板、脚本或样式。资源只随桌面清单分发。计算快照仍按 `runtime_files.runtime_paths` 冻结。

宿主可用 `enable_receipts(owner, host.query, request, groups=...)` 展示单一授权请求。批次成员必须来自宿主确认的映射。读取失败、确认过期或缺少成员时按未确认显示。此入口没有写权限。原独立静态回执页仍可离线使用。

发现故障时保留工作台和 ZIP。取消受信入口的授权即可隔离控制服务。需要版本回退时使用已验证的完整旧桌面包，并保留工程、回执和原始输入。不要放宽回环、来源或所有者检查。
