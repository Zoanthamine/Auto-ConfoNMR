# 第十五批 · 核对便携工程和建项输入

> 本文记录当批次的适用条件和验收结论。当前平台、默认权限和待验项目见[开发验证范围](development-scope.md)。

**未签 L4。** 本次仅做本机隔离开发。Windows 和 WSL Ubuntu 共用一台主机。PBS 相关测试和混合 CI 延后。未新增实算、生产试用或发布授权。

## 收到两份 ZIP 后

1. 保留发送方的原包。用「恢复便携包」载入副本，检查未恢复的设置，另存一份重导包。练习入口会排除实验峰，不能用于完整交接。
2. 在建项工作台展开「核对两份便携 ZIP」，分别选择原包和重导包。每份最大 8 MiB。比对只读取文件，不改变工作台上的结构、实验或站点，不运行包内脚本。换文件会清除上次结果。点「清除比对」可同时清空两栏。
3. 核对候选、峰数、归属行和锁定行。逐项比对还包括候选顺序、PDB 和 SDF 文本、信号顺序、核种、位移、J 值、按候选和信号索引的原子组、CH₂ 锁定、方法顺序和设置。归属表换行顺序或小数末尾补零不改变相应结论。文件引用等无法恢复的选项只显示键名。
4. 展开 SHA-256 核对两份 ZIP 的完整字节摘要。核对项一致时，压缩方式、包内目录、表格格式或非建项文件仍可能不同。先查明差别再交接。出现差异或核对失败时保留原件，不要覆盖旧工程。相同文件也不能证明数据来源、使用许可或科学结论。

比对范围包含显式建项选择。例如，手工指定与默认值相同的单点能量窗，也可能与未指定该选项的包显示差异。此工具不判定最终计算方案是否等价。

## 确认工程前

选择站点和 ZIP，预览计划。零峰只按预测准备。若有峰表，核对 ¹³C、¹H 的峰数、位移单位 ppm、含 J 值的峰数及单位 Hz。有归属表时逐候选查看归属行、多原子行和 CH₂ 锁定行。未提供归属表时回查原始记录。锁定行数和锁定碳原子数可能不同。

预览中的 CSV 摘要对应将要冻结的输入。普通建项会去除开头的 UTF-8 BOM，因此摘要可能不同于 ZIP 内的原始字节。更换同名 ZIP 也要重新预览。样品、溶剂、编号、映射与使用许可核对完毕后，才可确认实测来源。创建工程不提交计算。重开旧记录若缺少核对摘要，请查原件，不能由峰数推断归属。

## 适用范围与回退

普通工作台页面限制页面脚本和联网资源。宿主或浏览器可能另外插入内容。请核对本机拦截和响应记录。自动化检查不代表主机所有网络活动。若核对不符，暂停交接和新建项，保留 ZIP、回执、台账和报告，使用独立目录中的第十四批完整桌面版本。计算包和权限默认值未变，旧版没有本批的核对界面。

## English

**L4 unsigned.** Local development only. All PBS tests and mixed CI remain deferred.

Keep the original ZIP and a separate re-export. In **Compare two portable ZIPs**, select both files, up to 8 MiB each. Checks include ordered candidates, PDB and SDF text, peaks, couplings, signal-to-atom mappings, CH₂ locks and project settings. Comparing files leaves the editor unchanged. Check both archive hashes. Equal inputs can have different packaging or extra files. Keep both copies and investigate differences before handoff.

Review the nucleus counts, shifts in ppm, peaks with J values in Hz, assignment coverage and locked rows in the project wizard. CSV hashes describe the inputs to be frozen. Ordinary project creation strips a leading UTF-8 BOM. Recheck after replacing a ZIP. Verify the original sample, solvent, atom numbering and permissions separately. Older receipts may lack this summary. No measurement or ranking is established by these checks.

Stop new project creation on discrepancies. Keep the source files, ledger and receipts. Reopen the previous desktop in a separate directory. The compute component and default permissions are unchanged.
