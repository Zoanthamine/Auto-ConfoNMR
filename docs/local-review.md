# 第十批本机复核与版本说明

> 本文记录当批次的适用条件和验收结论。当前平台、默认权限和待验项目见[开发验证范围](development-scope.md)。

后续见[第十一批恢复与报告复核](local-recovery.md)。各批结论只适用于当时的源码、制品和环境。

**仅限隔离开发，未签 L4。** 第五版 5.0.0-rc2 的 INTERNAL-TEST 构建使用提交号区分。版本负责人只审议本机范围，不开生产试用，不改变默认开关，不发布软件包。个人 fork 保存源码。包摘要、签名演练记录、输入、日志和截图仅留本机。

## 支持与限制

| 路径 | 本轮可复核 | 尚未签收 |
|---|---|---|
| Windows 11，已有 WSL2 | 独立目录运行桌面包、建模导出、本机检查、历史与权限切换、报告及附件 | 无 WSL 的首装、系统重启与新用户测试。跨系统镜像重传另验 |
| Ubuntu，经 WSLg | Linux 版桌面包、同一组建模与权限用例、便携包接收与回传 | 独立原生 Ubuntu 桌面、净机首装与新用户。原生本机不涉及镜像重传 |
| 快筛和精修 | 对[第九批](local-acceptance.md)封存结果的副本重绘，不改变已登记报告、原始数值、配套文件或旧回执 | 本版不新增实算。首装、真实中断与恢复仍需独立环境 |
| B46 便携包 | 同机 Windows 和 WSL 独立进程交换，核对项目内容、命名冲突和只读附件 | 第二台设备和新用户待验。单页 HTML 缺少配套目录时无法提供附件 |
| B47 实验配对 | 检查缺表、缺归属、纯预测、单独模块配对的显示边界 | 未获授权的真实配对数据不得用于排名。实测逐样品核算、正式向导全链和独立复核均待补 |
| R01、B48–B51 | 无 | PBS 模拟、实站、提交、监控、交付和恢复全部延后。个人分支跳过含 PBS 的混合 CI |

### 报告变化

快筛明确标出纯构象任务。纯预测不显示实验排名、残差和补跑命令。理论 ECD 只列方法、窗口和短波覆盖，已配对的 ECD 仍可看比较指标。风险提示随摘要复制。窄窗口可在表格内滚动。受限查看器会选中摘要供手动复制，打印请单独打开离线 HTML。旧报告需保留原件，在副本重绘后才能看到新版显示。

### B45 停用和 B52 回退清单

1. 运行负责人按站点关闭新受理、交付写入和完整构象来源，分别检查。无运行策略仍可建模和导出。旧缓存不能授予操作权限。保留有效的只读策略时才可查阅获准的历史报告。
2. 在原账户和原台账查请求号、尝试和资源保留，逐项等候退出。仅对已核实且获准的尝试确认取消。状态不明时保留现场，不重派、不清锁、不提前释放资源。
3. 版本负责人留存旧整包和摘要、站点配置、原项目、报告和台账。核验新旧包来源、提交号和配套组件摘要，平行解压。停止活动后切回上个已核验的完整桌面目录。若计算组件也有变更，另按[组件回退步骤](local-acceptance.md)处理。不得拼接不同版本的文件。
4. 重开只读检查，核对账户、历史和附件，再由独立复核人核验。错站点、误取消、重复提交、越权、数据不一致或错误化学结论均暂停对应路径。产品负责人补齐所缺环境和授权后另行审议试用、发布及开关。

按[桌面试装说明](desktop-package.md)准备包和样本。在测试命令末尾加 `--local-only`，只检查本机、便携包、建模以及重开本机向导。Python 3.12 配套 Playwright 和 Chromium 可分别执行 `python -B -X utf8 -m unittest discover -s tests -p test_studio_viewport.py -v`，以及同样方式的 `test_local_stop.py`、`test_portable_transfer.py`、`test_report_display.py`。

## Release notes · internal evaluation only

**No L4 sign-off.** Version 5.0.0-rc2 is identified by its source commit. No production release, default changes or new calculations. Windows with existing WSL2 and Ubuntu via WSLg share one machine. Clean installations, independent users, physical device transfer, authorized experimental comparisons and all PBS tests remain pending.

The report separates predictions, missing assignments and paired results. It keeps warnings visible and hides inapplicable comparison columns. Narrow viewers support keyboard downloads. Open the offline HTML separately to print. Keep its companion files. Rebuild copies only.

Cached records cannot restore withdrawn access. Stop intake and writes, follow original attempts until exit, preserve the ledger and results, then return to the verified previous package in a separate directory. Recheck the site and read-only access before considering any new grant.
