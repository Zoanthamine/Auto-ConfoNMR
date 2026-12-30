# 切换建项输入与核对单页报告

> 本文记录当批次的适用条件和验收结论。当前平台、默认权限和待验项目见[开发验证范围](development-scope.md)。

第五版第十八批 · 本机隔离开发 · **未签 L4**。Windows 和同机 WSL2 Ubuntu 仅供开发复验。生产试用与发布暂缓，PBS 相关测试和混合 CI 延后。

## 在建项工作台更换输入

1. 普通导入用于恢复自己的便携工程。只想试用示例结构时选「高级设置」里的练习入口。练习包载入成功后，先确认峰表为空，再录入自己的数据。
2. 若正在读取一个包，改选另一份包或编辑输入会使前一次读取失效。成功载入完整 ZIP 后，旧结构和 CSV 的文件名会清空。新包出错时，工作台保留原有草稿。导出前请检查当前候选、峰数、归属、方法和目标。导入失败不代表已切到练习模式。
3. 解析峰表或生成 ZIP 期间改动输入，工作台会停止这次下载。核对新输入后再导出。已下载的文件请单独保留。
4. 已发出的目录建项请求可能已经写入文件。若看到结果对应更改前的输入，请先核实原目录和回执。不要用当前草稿直接重试。目录建项与提交计算是分开的操作。

## 在报告查看器接收一个 HTML

选择「核对单个 HTML」或拖入一个文件。文件须非空，后缀为 `.html`，使用 UTF-8，最多 32 MiB。核对在本机进行。此时不运行页面脚本，不读取同目录文件，也不能保存整套报告的摘要清单。

- 请通过独立可信渠道取得发送方提供的单页 SHA-256 或原始 `report.sha256`。可直接对照屏幕上的单页摘要，或选择「比对来源清单」。清单最多 2 MiB，须符合[样品清单格式](studio-attachments.md)。工作台只比对其中的 `诊断报告.html` 一项。文件可以改名，换行或编码变化会改变摘要。
- 比对期间、清单无效或单页不一致时，预览关闭。请保留原件，向发送方核实。文件变动后需重选。切换文件会清空之前的比对结果。
- 确认来源可信后，点「仅预览此报告的 HTML」。沙箱会运行这次读取的页面脚本。页面内嵌的导出可用，单独的附件仍不可用。要核对附件，请选择「核对样品目录」或[核对样品 ZIP](local-intake.md)。绝对路径预览、示例和受管查看器各自沿用原流程。

单页摘要一致只能说明对应文件的字节相同。不能据此判断附件、样品来源、分享许可、实验配对或科学结论。报告不会移交站点权限或恢复作业。

## 能力与停用

两端均可在临时目录复验建模、便携导出与报告核对。快筛、精修和固定构象复用仍需单独授权。原生 Linux 没有 WSL 镜像重传。发生异常时先停用新受理和交付写入，再按[原请求查账](local-reconciliation.md)，分别核验查询、取消和旧报告权限，确认在途任务退出，保存原件后回退。净机、新用户、实际重启和断电、第二台设备、同样品实测配对及正式 Studio 全流程待验。

## Switching inputs and checking a single report

This local development build has **no L4 sign-off**. Trials and releases remain on hold. Choosing another bundle or editing inputs while an import is pending discards the earlier import. If the new bundle fails, check the current draft before exporting. Changes during peak parsing or ZIP creation stop that download. A directory request already sent may have written files. Check its original directory and receipt before taking further action.

In Report Viewer, choose **Check single HTML** or drop one nonempty UTF-8 `.html` file up to 32 MiB. Check the displayed digest or use **Compare source inventory** with a trusted `report.sha256` obtained separately. Only the original bytes of the `诊断报告.html` entry are compared. The local copy may have a different name. Reselect after changes.

Checks run without executing scripts. An invalid inventory or a mismatch closes the preview. Confirm provenance before using **Preview HTML only**, which runs page scripts in a sandbox. Separate attachments remain unavailable. Use the folder or ZIP check for attachments. A matching digest alone cannot establish provenance, sharing rights or scientific validity.
