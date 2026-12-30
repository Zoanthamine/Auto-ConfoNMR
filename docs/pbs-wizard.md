# PBS 远程向导的隔离模拟

本页描述完整流程演练。已有真实站点登记的受信桌面另见[只读连接与环境检查](pbs-readonly.md)或经单独授权的[单候选建项与确认提交](pbs-project.md)。各入口互不授予权限。

**此模式仅供开发演练。** 普通 Studio 仍可导出便携包，原登录节点脚本与已有站点的本地建项入口不变。没有新增面向网页的远端命令、实际站点注册或计算权限。演练中的作业号、结构、峰表与结果均为合成样例。模拟器不会连接真实站点、队列或计费系统。

在已具备项目依赖和 Playwright Chromium 的开发环境运行。窗口关闭后移除本次临时演练，保留旧项目。Windows 的演练窗口本身不依赖 WSL。独立 SSH/SFTP 回环验收另需 Linux 测试端。

```text
python -B -X utf8 tests/run_pbs_wizard.py --case recovery
python -B -X utf8 tests/run_pbs_wizard.py --case normal
python -B -X utf8 tests/run_pbs_wizard.py --case restricted
```

## 用什么来核对

站点样例由 [受信测试宿主](../tests/simlab/site_wizard.py) 和[专用目录配置](../tests/simlab/project_flow.py)生成。配置不读取个人 SSH 目录，不接受任意地址。示例为单节点 pub_cpu、4 核、12 GiB、每进程 MaxCore 2048 MB、1 小时。最多同时 2 批，3 批上限共 12 核时，费率未知。替换模板仅在单独的策略测试中验证。由宿主预先选择账号、队列、预算、5 个候选和报告范围。向导提供中英文切换。涉及测试授权的操作均在新窗口内逐项确认。

|步骤|所需权限|观察和恢复|
|---|---|---|
|连接和检查|已登记主机、原账号、二次认证和只读能力|身份、模块或队列发生变化时停止。断开后用原身份重连并复核站点。无法恢复时保留导出。|
|私有环境|单独准备权限，受限包还需许可和传输授权|优先复用。缺项先看预览，镜像或配套 MPI 不合格时交站方处理。此演练不安装科学软件。|
|上传并冻结|建项及传输，核对输入摘要和目标私有目录|默认只传结构。检查文件、资源和工作目录，冻结后仍为零提交。中断后用原清单续传。|
|提交、查询|逐次确认计划，监控仅读取本人登记|恢复案例中第二批受理后回包丢失。查看 1/1/1 三种状态，核实原回执，只对 E 再确认一次。刷新时演练时钟推进，模拟节点核查分配并另写退出与产物证据。查询本身不生成证据。|
|取消|本人的活跃完整作业号、逐作业确认|点击 C 所在行的取消预览会列出 C 和 D。可返回保留作业。确认后等终态，不能把请求已发送视为取消完成。|
|报告|发布及预先批准的范围，离站另核传输|恢复案例自动回传中断后核验原指针并继续，打开离线报告。限制案例只显示站内状态。补比较需要排队时另作确认。|

关闭窗口后输出脱敏汇总 JSON，仅含阶段、模式、计数、范围和回传量。不要把私有工程、原始报告、站点文件或外部凭据加入支持材料。公共回归只执行合成用例。登录、传输、持久队列和节点差异分别有专测。集成向导使用同机隔离文件通道与调度替身，独立 SSH/SFTP 用例只连回环。实站能力、首次使用、真实取消和回传需另行授权验证。

## English

This developer rehearsal uses a disposable desktop host with a synthetic site, a persistent queue double and fixture reports. Use the commands above to choose normal operation, lost acknowledgements and interrupted transfer, or no export. The regular Studio page has no remote control channel. Only explicitly approved data enters the private project. Preview and freeze send no jobs. Reconnect with the original identity, verify any missing receipt, then approve only the remaining group. Review all affected candidates before cancellation. Verify the published version before resuming an interrupted transfer. A site that prohibits export sends no bytes. The closing summary excludes credentials, inputs and private paths. Actual sites, chemistry, billing and production support remain unverified.
