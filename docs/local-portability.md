# 第十二批 · 本机便携项目和报告交接

**未签 L4。** 5.0.0-rc2 内部开发版，按提交区分。沿用[第十一批的安装与回退说明](local-recovery.md)。未开放生产试用，未改变受理、交付和计算许可。全部 PBS 测试及混合 CI 延后。

## 交接前后各核一次

1. 保留原 ZIP。在工作台导入便携项目，核对候选顺序、结构、溶剂、方法顺序和高级设置中的构象聚类方案。选择另一任务预设会重设 NMR 方法顺序。单独核对 ECD 方法组合和溶剂。
2. 查看原始峰表与归属。零峰项目应保持无实验峰。标准合成样例应有 7 峰、14 行归属，A、B 的 H2 原子组均为 9、10。分拆样例还要核对候选独立的原子号、锁定标记和位移原文。
3. 将当前数据另存为新 ZIP，在新窗口重新导入并比对。原包下载会完整保留发送方的原件。工作台再导出只覆盖支持的工程数据和标准模板，不能替代原始归档或移交站点权限。外部分析文件与工作台未提供的高级分析参数需另核。保留原件直至确认可重开。
4. 在报告页选择含有唯一「诊断报告.html」的样品目录，按相对路径和 SHA-256 与发送方清单核对。摘要由本机文件计算，不能证明来源或化学结论。若仅有 HTML，仍可使用单页预览。详见[离线目录核对](studio-attachments.md)。

出现结构、方法或峰表差异时停止迁移，保留两端原件和核对记录。缺件或路径冲突时按相对路径修复副本并重新核对，切勿从另一候选借用同名文件。需要回退时先停受理、核账、确认退出，再用上一版桌面包和保留的原件重开。计算组件版本未变。

## 范围

若包内含有与预设不同、表单未提供的后处理参数，导入栏会列出未恢复的参数名。重新导出使用相应预设值。请保留原包并逐项核对这些差异。

本机替代环境为 Windows 11 与同机 WSL2 Ubuntu。桌面检查按窗口仅允许各自的回环服务，测试分别按资源类型核对主动阻断和请求失败，未记录请求地址。浏览器事件不能作为整机网络审计。仍需独立第二设备、新用户、净机首装、重启与断电、实际实验配对和正式 Studio 全链验证。

## Local project and report handoff

**L4 unsigned.** This internal 5.0.0-rc2 revision keeps the existing compute component and permissions. All PBS testing and mixed CI are deferred.

The import bar lists non-default analysis settings outside the form. Re-export uses the preset values for those keys.

Keep the sender's ZIP. Check both candidate structures, method order, ECD options, solvent, clustering, peaks, atom groups and locks after import. Export a new ZIP and reopen it separately. An original download preserves the input in full. A new export covers supported model data and standard templates. Keep external analysis files and settings outside the form separately.

Select the sample folder containing 诊断报告.html. Compare each relative path and locally computed digest with the sender's inventory before opening the sandboxed preview. A standalone HTML file does not include its siblings. Stop on differences, retain both copies and never substitute a namesake file from another candidate. To roll back, pause intake, reconcile active jobs, confirm exit and reopen the originals with the preceding desktop package.

Windows and WSL2 on one computer cover local development only. Independent hardware, clean systems, new users, real interruptions and authorized experimental pairing remain open.
