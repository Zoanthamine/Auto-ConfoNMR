# Studio 作业与历史

## 先看开放范围

普通工作台只负责建模、导出和预览。单独的[受信桌面向导](studio-projects.md)可查询冻结摘要。作业适配器、提交和交付写入默认关闭。真实 2-丁醇全链及恢复仍须在原生 Linux、Windows 经 WSL2 两个平台分别验收。以下说明面向有授权的隔离测试环境。PBS 继续使用登录节点原站点流程。

| 宿主选项 | 获得的能力 |
|---|---|
| 仅原有 `--profiles`、`--state` | 建项与重开，已有 Studio 历史只显示缓存 |
| 另加 `--run-policy` 指定个人策略文件 | 所列站点查账、安全取消、打开已交付的报告 |
| 再加 `--allow-submit` | 允许用户单独确认受理和失败重试，可实际启动 Linux 计算 |
| 再加 `--allow-publish` | 允许用户发布、重发及重传，无需开放新计算 |

先核对[站点](site-diagnostics.md)、[工程](local-project.md)、[个人台账](local-ledger.md)、[受管执行](managed-linux.md)和[恢复条件](candidate-recovery.md)。WSL 另核对[通道](wsl-channel.md)和[镜像](wsl-jobs.md)。目标端需要同版本受信安装、已有 v3 台账和足够的资源。原生 Windows 不能充当计算端。向导不升级台账，不启动已停止的发行版，不接管原有监护。一个桌面只服务一名本机用户，不转发端口，不允许其他程序写入私有状态目录。

策略文件必须在导入包和工程之外，由宿主单独选择。键是已确认的站点别名。值为每个候选所需的输出和临时盘字节数。下面仅演示格式，实际数值由站点结合任务测量，不能照搬。CPU、主存和并发仍受已冻结计划、台账和运行时余量限制。

~~~json
{"laptop":{"output_bytes":4294967296,"scratch_bytes":17179869184}}
~~~

仅恢复查账与安全取消时，保持原有用户、状态目录、策略和配置，省略两个允许写入的选项。

~~~sh
python studio_setup.py --profiles profiles.json --state /private/studio --run-policy storage.json
~~~

## 在向导里操作

1. 在工作台准备 SDF，下载 ZIP。到受信向导预览、确认创建，或用工程 ID 打开自己的快照。打开「作业与历史」，核实站点和全部候选，再独立勾选提交。收到 202 只说明台账已受理。关闭页面不会取消作业。
2. 历史来自当前所有者的私有记录。响应丢失时先查原请求。服务重启后用相同配置重新打开。已知请求只查询，绝不自动重派。若意图已写而台账查不到，或受理后未进入派发，先由站点核对现场。勿更换键、删除记录或清锁。
3. 查看每个候选的尝试、控制版本、阶段、已确认启动与结束次数和最近确认时间。事件页按各自游标推进。断线或心跳过期后保留最后一次观察。软件次数不是完成百分比。退出仍需核验证据。各筛选步骤的进入和保留数与已算集合内的性质覆盖分别显示。快筛不产生 DFT 性质。
4. 排队项可直接取消。运行项提交取消后等待整棵进程树的退出证据，状态未知时仍占额度。A 已完成、B 失败时，只有符合恢复条件的 B 可在确认后新建一次尝试。对不明身份不发信号。
5. 全部候选通过核验后单独确认发布。零峰时仅可选预测，缺实测时不排名。已有版本时核对预期版本后重发。WSL 的源版本和本机版本分别显示，按源版本单独回传。查看器打开时核对本机正式版本、冻结 ID、样品和文件清单。下载沿用[附件白名单](studio-attachments.md)。版本冲突先刷新，传输中断只重传，不补算。
6. 旧工程可用原来的查看器和建项记录只读查看。历史不扫描工作目录，也不把其他工具创建的任务当成本机 Studio 的受理记录。回退时保留原台账、控制实例所需目录和已有证据，先关闭新提交和交付写入。

## 控制接口

全部操作沿用[回环会话](studio-control.md)。写请求要求精确来源、单个长度、JSON 正文和显式确认。凭证失效返回 403，未登记或其他所有者的资源返回 404。冲突返回 409，响应不明时先查账。读到 `online=false` 的记录仅供展示。

| 方法与路径 | 约束 |
|---|---|
| GET `/api/runs`、`/api/runs/project/ID` | 列表与提交范围。损坏项单独计数 |
| POST `/api/runs` | project_id、freeze_id、key、candidates、confirm。键由服务端按所有者、冻结范围和意图导出 |
| GET `/api/runs/key/KEY`、`/api/runs/ID?after=N` | 按原键找回，或按运行 ID 分页。每页最多 256 条 |
| POST `/api/runs/ID/cancel`、`/api/runs/ID/retry` | candidate、attempt_id、version、confirm。只操作明确的当前尝试 |
| POST `/api/runs/ID/publish` | prediction、expected_version、confirm。首次版本为 null |
| POST `/api/reports/TRANSFER_ID/transfer` | expected_version、confirm。传输 ID 绑定源版本和运行 |
| POST `/api/runs/ID/open` | sample、expected_version、confirm。返回本次查看器使用的私有登记 ID |

回环 API 不接收工具位置、站点路径、PID、信号、环境变量或执行许可。新增 WSL 动作只在受信作业适配器内调用。已有 P11 单独受理接口保持原行为。
