# 停用后核对原请求与离线交接单个样品

第五版第十六批 · 本机隔离开发 · **未签 L4**。PBS 相关测试与混合 CI 延后。默认权限保持关闭。本批只用合成样例和既有记录，不新增实算、试用或发布授权。

## 没有收到作业号时

1. 回到原账户、原站点的「作业与历史」，刷新历史。勾选「仅看待核实和在途请求」，可按原请求号、工程号或作业号筛选。筛选只查当前列表。
2. 优先检查「受理未确认」。核对原请求号后点选记录。即使第一次回包丢失，也只按原请求查询，不要再次提交。台账实例不符或离线时，保留原目录，先恢复原连接。
3. 列表是上次保存的状态。以查询结果和最后确认时间为准。取消中仍须查询，全部尝试已退出也须另查结果和交付状态。停用新提交、关闭窗口均不会替你取消在途作业。
4. 桌面端的取消、重试、发布和传输会再显示目标与请求号。核对后才点「确认操作」。返回或按 Esc 不执行。查询不授予写权限。原请求号请在私有环境内保管。

## 导出和接收

1. 在已核验的本机版本中选中样品，打开已登记报告。核对样品、版本和实验对照方式。点「下载此样品的离线 ZIP」，再检查附件数、大小与分享许可。返回或按 Esc 可放弃。
2. 确认后，查看器核对整包 SHA-256。桌面保存到个人下载目录下的 Auto-ConfoNMR，显示实际文件名。保留原件，另行传递可信摘要。附件和 HTML 可能包含科研数据、候选标识和用户文字。
3. 将可信包解压到空的短路径。在普通工作台选「报告查看器 → 核对样品目录」，选择直接包含 `诊断报告.html` 的文件夹。保留子目录。自动核对同级 `report.sha256`。另点「比对来源清单」选独立取得的清单，两项结果分别显示。
4. 发现差异、缺件或清单无效，请先核实来源。修改副本后重选目录。随包清单只核对内容，同时改写文件和清单也可能匹配。独立来源和科学结论仍需另审。目录检查不会执行报告脚本或恢复作业。

整包限 32 MiB，含 ZIP 开销和不超过 2 MiB 的清单。包含原始诊断 HTML 与该样品登记的公开附件。路径过长、大小写冲突、保留名、旧版含私有目录标头或受限附件时，整包可能不可用。可以继续核对获准的单件。第十五批可用「比对来源清单」手工核对解压后的目录。

## Check a request and hand off one sample

In **Jobs and history**, filter by the original request, project or job ID. The list shows saved observations. Select the original request to check its status. A missing receipt leaves admission uncertain. Do not resubmit. Restore the original connection if needed. Closing a window or disabling submissions leaves existing jobs in place. Review the target and request ID before confirming an action.

Open a verified local report and check its sample, version and comparison mode. Choose **Download sample ZIP**, check permission to share the data, then confirm. The 32 MiB limit includes the inventory and ZIP overhead. Keep the original and communicate a trusted digest separately. Extract a trusted archive into an empty directory. Choose **Check sample folder** on the folder containing `诊断报告.html`. Review the bundled inventory and choose **Compare source inventory** for an independent copy. A matching bundle alone cannot establish provenance. Check again after any change. This development build has no L4 sign-off.
