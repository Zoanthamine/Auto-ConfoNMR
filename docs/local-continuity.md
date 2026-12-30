# 第十四批 · 重新激活与报告核对

> 本文记录当批次的适用条件和验收结论。当前平台、默认权限和待验项目见[开发验证范围](development-scope.md)。

**未签 L4。** 仅限本机隔离开发。PBS 测试和混合 CI 延后。示例使用合成数据，未新增实算、生产试用或发行授权。

## 卸载登记后继续使用

1. 在「本机计算设置」检查目标，选择原来的模式和外部 xTB 选项。打开配套离线包，点击「复核离线安装、修复或重新激活」，确认缓存核验。
2. 若当前没有激活版本，且上次移除的登记与组件清单摘要、模式和 xTB 选项一致，向导会复检保留的副本。确认框显示「重新激活保留的版本」时，核对版本号、许可和额外空间，再单独确认。此步骤不会另建版本目录。缓存、离线包传输与解压仍需空间。
3. 如果显示安装、升级或修复，请先核对所选包和模式。已有副本能够续用时，界面会显示副本编号。移除登记不会清除版本、缓存、工程、台账、报告、许可、原包或 WSL 实例。
4. 重新激活后，选「重开已保存站点」复检，或「诊断并预览站点」。提交、重试与报告写入需另行授权。需要回退时核对预览中的当前版本和目标版本，跨版本回退后打开对应旧桌面包。

登记或台账发生变化时保留原文件，重新检查本机。若有作业活动或状态不明，先按原请求查询，勿重发。缺失、损坏或来源不明的记录须先核实，勿自行覆盖登记。

## 打开指定样品的报告

在任务页选择样品，核对**本地**报告版本。若计算端已有新版但本地尚未同步，当前摘要仍指向本地版本。同步后再核对版本、样品和状态。查看器顶部显示本次打开的版本，已打开的旧页不会随之切换。

化学位移区分按归属表配对、自动排序配对但未归属、缺少归属表、仅理论值和未启用。J、NOE、ECD 各自显示有证据支持的状态。若显示未知，请核对原报告和清单。峰数或某个模块已配对都不能证明其他模块完成配对。

下载后核对状态栏中的样品相对路径和 SHA-256。不同候选的同名附件要分目录保存。详见[报告附件](studio-attachments.md)。

## English

**L4 unsigned.** Local development only. PBS and mixed CI remain deferred.

Open the matching offline kit. Check the host and choose the original mode and external xTB option. Review staging first. If no version is active and the last removal matches, check the retained version and terms before confirming reactivation. Keep space for the archive and cache. Recheck the saved site or diagnose a site, then authorize writes separately. Investigate changed records and outstanding work before switching versions.

Select a sample and check the local release ID in Tasks and in the viewer. A pending transfer leaves the local summary on its existing release. Review chemical shift assignments separately from each module. Automatic sorting does not assign individual peaks. Check the sample-relative path and SHA-256 after each download.
