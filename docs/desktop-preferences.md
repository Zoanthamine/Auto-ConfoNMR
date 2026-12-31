# 桌面换源、设置迁移与撤销

[English](#english)

## 下载受限时

在「环境管理 → 本机计算设置 → 下载与离线安装」查看当前方式。默认无需配置文件。选「创建示例」，复核后用「打开配置位置」找到 `sources.json`。也可以用向导直接选渠道。Windows 只在宿主机保存一份。

| 系统 | 个人目录 |
| --- | --- |
| Windows | `%APPDATA%\Auto-ConfoNMR` |
| Linux | `$XDG_CONFIG_HOME/Auto-ConfoNMR`，未指定时用 `~/.config/Auto-ConfoNMR` |

默认文件如下。请保留全部字段，使用 UTF-8，大小不超过 16 KiB。

```json
{
  "schema_version": 1,
  "wsl": {"system": "default", "distro": "default"},
  "components": "bundled",
  "media": {"compute": ""}
}
```

1. **WSL 系统组件** 选 `default` 由 Windows 处理，选 `offline` 由管理员另行准备。Ubuntu 发行版的 `distro` 可选 `default`、`web` 或 `offline`。只有当前 WSL 的安装命令支持官方网络下载时才用 `web`。离线准备后点「检查本机」并选已核实的实例。原生 Linux 忽略这两个选择。
2. **计算组件** 默认 `bundled` 随包，下载量为零。如需更换介质，用「选择同版离线包」，或将 `components` 改为 `local` 并在 `media.compute` 填本机绝对路径，例如 `"D:\\Kits\\compute.tar.gz"`。须与当前桌面核准的大小、摘要及目标相符。回到 `bundled` 时清空路径。安装器本身不完整时请重新获取可信整包。
3. 手改前请自留副本。保存后点「重新读取并比较」，核对前后方式及文件名旁的路径标识，确认后重新检查本机。向导覆盖原配置前保存 `sources.json.bak`，格式错误的旧文件另存 `sources.json.invalid.bak`。超大文件需手动移走或修正。建模无需等待修复。
4. Windows 若提示进度或结果未知，先检查本机、原实例和重启状态，勿重复安装。系统拒绝访问、策略限制或证书错误请联系管理员。Ubuntu 缺库时先看 deb 旁的 `.install.txt`。应用不改 APT、不执行任意安装脚本，也不接受自填网址或校验值。ORCA 仍需用户持有许可并另行提供。

## 换机时

在受信桌面工作台点「设置迁移」。空白工作台也能导出。文件名为 `Auto-ConfoNMR-settings-<随机后缀>.json`，实际位置见保存提示。默认包含界面语言、交付目标和当前建项参数，预算与渠道需单独勾选。格式为 `confonmr_settings` 第 1 版，含应用版本和选中的设置组。

- 在新机选择「导入设置」，对照已保存值，勾选要带走的组。渠道默认跳过。应用到已打开的草稿需要另外勾选。预览可取消，确认在 5 分钟后失效。
- 预算和渠道是供复核的偏好。主动「诊断并预览站点」后，保持本机向导打开，再预览导入。有效诊断最多保留 10 分钟，超限时可选择建议值或跳过预算。没有诊断时标为待核。实际站点、工具、计算预算及权限另行确认。导入不启动 WSL、不覆盖来源、不提交任务。
- 可选旧版 `studio_export.json` 提取建项参数，或选择旧个人站点、预算偏好 JSON 提取完整预算。缺项需重选。旧文件可能有样品数据或路径，宜在原机转换后只传纯设置。导入文件限 1 MiB。峰、归属、结构、任务、报告和凭据不会随设置迁移。完整工程继续走便携 ZIP。
- 个人目录下 `settings/preferences.json` 同时保存当前值和上次备份。「恢复上次备份」需预览后整份确认。并发修改或诊断改变后请重新预览。若替换后无法复读，先重开核对，再决定是否恢复。

## English

Open **Set up local computation → Downloads and offline setup**. The default JSON above is optional. Select **Create example** and **Open config folder**. Keep all fields, UTF-8 encoding and a maximum size of 16 KiB. After editing, choose **Reload and compare**, approve the changes and check the host again. The reset action saves the previous file. Correct oversized files manually.

- WSL system components support `default` or separate `offline` preparation. For the distribution, `web` is available only if the installed WSL supports official web download. For `offline`, prepare the distribution separately and select the verified instance. For an unknown result, check the original request and restart status before proceeding.
- Compute uses `bundled` by default. For `local`, select the matching archive or set `media.compute` to its absolute local path. Reset the path to an empty string for bundled mode. Only the approved kit is accepted. URLs and trust settings are excluded. For missing Ubuntu libraries, see the installation note next to the deb. System sources and licensed ORCA copies stay under separate control.
- In the desktop workbench choose **Transfer settings**. Export language, destination or project options without a project. Budget and channel are optional hints. Import a settings JSON, a legacy Studio export or a complete budget from old personal preferences. The limit is 1 MiB. Prefer converting legacy data locally. Use portable ZIP for a complete project.
- Compare and select groups before confirming. Applying project defaults to an open draft is separate. To compare with this machine, diagnose the local site first and leave its wizard open. The observation expires after ten minutes. Approve a suggested budget or skip that group. With no diagnosis, review the preference later. No task, permission, source change or installation follows from an import.
- Confirm within five minutes. Reopen to verify and use **Restore last backup** if necessary. A failed readback after replacement requires checking current and backup values first.
