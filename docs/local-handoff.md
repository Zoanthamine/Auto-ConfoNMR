# 第十三批 · 窗口停用与本机交接

> 本文记录当批次的适用条件和验收结论。当前平台、默认权限和待验项目见[开发验证范围](development-scope.md)。

**未签 L4。** 仅供 5.0.0-rc2 本机隔离开发，按 Git 提交区分。默认权限不变。PBS 全部测试和混合 CI 延后。未开放生产试用，未追加真实计算或发布制品。

## 停止本窗口的新操作

在桌面向导展开「本机计算设置」。已挂载本机站点时，「当前窗口」分开列出提交与重试、报告写入与镜像的生效状态。勾选框代表拟议变更，复核确认后才会授权。

1. 需要停用时点「立即停止提交与交付」，核对两项均已关闭。无需连接计算环境或重新检查剩余空间。待确认的旧预览失效。其他窗口和站点要分别核实。
2. 停用不会撤回已发出的操作。按原请求号查台账，保留尝试号、回执和资源占用。已有权限允许时可查询、打开历史报告或确认取消指定尝试。离线或结果未知时保留现场，重连核实后再处理，勿重发。
3. 恢复环境不会自动授权。核对目标、账户、资源和原任务后，按需要重新复核窗口权限。任务本身仍须单独确认。

## 便携工程重开

沿用[第十二批交接步骤](local-portability.md)，先保留原 ZIP。普通导入或明确选择仅恢复 JSON 配置时，工作台会展示下列设置中通过验证且偏离预设的值。

| 用途 | 可恢复的键 |
| --- | --- |
| 导出和 NOE | `top_n`、`noe_top_pairs` |
| 模拟谱 | `spectrum_method`、`spectrum_field_mhz`、`spectrum_linewidth_hz`、`spectrum_j_cutoff_hz` |
| ANMR | `anmr_peak_threshold`、`anmr_peak_separation_ppm` |
| ECD | `ecd_gauge`、`ecd_fwhm_ev`、`ecd_energy_scale`、`ecd_shift_nm`、`ecd_min_nm`、`ecd_max_nm`、`ecd_step_nm`、`ecd_normalize` |

未恢复的非默认项只列键名。外部文件引用、ANN-PRA 设置、探索性计算开关和超出安全数值范围的选项都需另核。取消所引用的 NMR 方法会重置模拟谱方法选择。切换任务预设、载入练习包或点「恢复后处理默认值」会清除导入的后处理覆盖值。导出一份新 ZIP，在空白窗口重新检查候选、峰表、归属、方法和上述参数。出现差异时保留两份文件，暂停交接。

## 报告清单和回退

发送方在报告页核对完整目录并保存 `report.sha256`。接收方核对目录后点「比对来源清单」。[核对说明](studio-attachments.md)列出文件限制和差异类型。只在副本补件，不能使用另一个候选下的同名文件。清单无法证明来源、数据使用许可或实验结论。

发生错站点、误操作、回执冲突、文件错配或科学结论异常时停止相关写入。运行负责人核对原台账并确认退出。版本负责人保留当前包、工程和历史记录，改用独立目录中的第十二批完整桌面包。计算组件未改变。旧版只提示新的高级参数差异，勿用旧版重导覆盖原件。由独立复核人确认后再评估恢复范围。

## Internal release notes

**L4 unsigned.** This 5.0.0-rc2 revision is for isolated development only. All PBS tests and mixed CI are deferred. No production trial, new computation, release or default permission change.

Check the active grants under **Current window**. **Stop submissions and delivery now** turns off submission, retry, report writing and mirroring even if the compute target cannot be checked. Pending reviews expire. Previously sent work can still complete. Retain the ledger, confirm outstanding results and use existing query or cancellation permissions as appropriate. Enabling writes again requires a fresh review.

Review the restored values and omitted keys after import. Keep the original ZIP. A new preset, practice import or manual reset clears imported analysis overrides. On a complete folder, save the inventory and compare it at the receiving end. Check provenance separately. On discrepancies pause writes, reconcile work, confirm exit and reopen the originals using the intact previous desktop in a separate folder.

Windows 11 and Ubuntu via WSL2 use one machine. Clean systems, new users, real interruptions, a second device, approved experimental pairs and the complete experimental Studio workflow remain pending.
