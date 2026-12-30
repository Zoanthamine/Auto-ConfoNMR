# 接收单样品 ZIP 和核对桌面页面

第五版第十七批 · 本机隔离开发 · **未签 L4**。仅限开发复验。默认权限保持关闭，PBS 相关测试和混合 CI 延后。

## 收到报告后

1. 让发送方按[导出说明](local-reconciliation.md)下载指定样品，单独通过可信渠道提供查看器显示的整包 SHA-256。保留原始 ZIP，文件名可以改变。
2. 在普通工作台打开「报告查看器 → 核对样品 ZIP」。选原包，粘贴单独收到的 64 位摘要。页面只在本机内存中检查这份副本，不写入磁盘、不执行包内脚本、不恢复作业。
3. 分开看三项结果。**整包摘要**比对全部 ZIP 字节，**随包清单**比对报告和所链接附件，**比对来源清单**可用独立取得的 `report.sha256` 再核对各件。随包清单和附件同时被替换时，两者仍可能相符。现场保存的清单来自当前副本，不能用来证明自身来源。
4. 核对样品和版本。摘要缺失、不一致、文件损坏或清单有差异时，请保留原件，先向发送方核实。字节相符也不能证明科学结论或授予分享权限。需要看报告时，请确认来源可信、在空目录解压后另选「核对样品目录」。文件改变后须重选，重选会清空旧的输入和结果。

只识别 Studio 从第十六批起导出的单样品原包，包含单个 `report-样品-release_版本` 目录、诊断 HTML、登记公开附件与清单。ZIP32 不压缩，整包最多 32 MiB，清单最多 2 MiB。重新打包、非标准文件、路径冲突、缺件或损坏时请索取原包。便携建项包仍在「建项工作台」导入。

## 桌面与停用范围

桌面应用每次访问工作台 `/`、`/index.html` 或受管窗口 `/wizard`、`/viewer` 时，都会向当前回环服务核对正文和响应策略。服务关闭或响应不符时停止该页加载，请重开原应用。此项只覆盖上述准确的导航地址。普通浏览器、带查询参数的地址、用户报告与 API 仍走各自原有流程。桌面窗口继续阻止非同源请求。

| 使用范围 | Windows 桌面与已有 WSL2 | 同机 Ubuntu 环境 |
| --- | --- | --- |
| 普通建模、便携包、报告核对 | 临时目录开发复验 | WSL 内复验，原生桌面首装待补 |
| 快筛、精修与固定构象复用 | 既有授权只供历史核对 | 未新增获准计算 |
| 查账、取消、交付 | 原账户和原站点另验权限，WSL 镜像可按原版本核查 | 同样逐项检查授权，原生路径无镜像重传 |
| 试用与发布 | 暂缓 | 暂缓 |

发现异常请先停用新受理及交付写入，按[原请求核对](local-reconciliation.md)查账、核实在途尝试退出并保存旧报告，再按原记录回退。不要重派、清锁或沿用一次性计算许可。净机、新用户、实际重启及断电、第二设备、实测配对与正式 Studio 全链仍需分别验收。

## Receive a single sample

This local development build has **no L4 sign-off**. Trials and releases are on hold. Obtain the ZIP digest from the sender via a separate trusted channel. Choose **Report viewer → Check sample ZIP**, select the original Studio ZIP and paste all 64 hexadecimal digits. The check runs locally without extraction or script execution.

Compare the whole ZIP, the bundled inventory and a separately supplied source inventory independently. A rewritten bundle can be internally consistent. Keep the original closed if any result is missing or unexpected. Confirm the sample, version, provenance and permission to share. To view a trusted report, extract it into an empty folder and select **Check sample folder**. Reselect after changes. Only original uncompressed Studio sample ZIPs up to 32 MiB with an inventory up to 2 MiB are supported.

The desktop app checks the current loopback response on each exact workbench, wizard and viewer navigation listed above. Reopen the application if the listener is unavailable or the document differs. Ordinary browser requests, APIs and report data retain their existing handling. If operation must stop, disable admission and delivery writes, reconcile the original requests, confirm exit and preserve reports before rollback. Do not submit again.
