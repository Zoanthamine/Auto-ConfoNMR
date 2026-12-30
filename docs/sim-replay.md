# 第五版第四批 · 可重建的模拟设施

**隔离模拟，未连接生产站点，未执行科学实算。** 运行器仅接受层级名称，无站点、账号、作业、上传路径或任意命令参数。只在可信测试源码、可执行的临时卷和普通用户环境使用。开发机或可还原的测试实例须与真实任务隔离。

[SSH 与文件传输](sim-transport.md) · [持久测试队列](sim-queue.md) · [节点、报告及外传](sim-nodes.md) · [前置站点样本与计量](site-simulation.md)

## 复跑

从项目根目录使用 CPython 3.12，保留 stderr 的用例记录和 stdout 的脱敏 JSON。禁用执行优化。Windows 和 Ubuntu 可先运行第一组。Linux 测试端另按 S02 说明使用已核对的测试依赖和本机 /usr/bin/strace，不启动系统服务。Windows 跨端联测按 S02 手册另行执行。

~~~sh
python -B -X utf8 tests/pbs_ci.py
python -B -X utf8 tests/run_simulation.py commands > offline.json
~~~

~~~sh
PYTHONPATH="$deps" python -B -s -X utf8 tests/run_simulation.py changes > change.json
PYTHONPATH="$deps" python -B -s -X utf8 tests/run_simulation.py candidate > candidate.json
~~~

|入口|验收范围|
|---|---|
|commands|每次变更的命令、离线协议、节点样本和发行物检查。现有 CI 调用本层。Windows 冻结脚本仅验证协议，Linux 专项跳过单列。没有内核跟踪时 monitors 为 null 条目。|
|changes|在已配置的本地 Linux 测试机上比较当前工作区与 HEAD 的直接父提交，含未跟踪文件。仅改 Markdown 时跑 commands，其余都跑 endpoint。不适用于无 Git 的归档。|
|endpoint|命令层加真实测试 SSH/SFTP、冻结脚本、独立内核跟踪，运行一轮。|
|candidate 或 full|评审前在隔离 Linux 实例完整重建两轮，包括真实产品与模拟队列交错调用、故障回放和负控。全程还须保留独立评审意见。|

测试端不可用时仅记录实际跑过的层。缺少传输依赖、跟踪工具、必须执行的用例或出现未登记跳过均无法签收完整层。用例组与名称固定在 [required.txt](../tests/simlab/required.txt)，逐行规范化为 LF 后由 [gate.py](../tests/simlab/gate.py) 核对摘要。新增、删除和更名须一并复核。平台专项以外的跳过不计成功。

## 如何读证据

- SIM-01 重用 S01 的拒绝、计数正控和监测失效样本。正控专用的合成事件不会发起实际调用。
- SIM-02 和 SIM-06 在临时服务上测试认证和分段传输。每轮新建身份和主机记录，输出只保留协议、算法、断点、摘要和动作。没有真实 MFA、VPN 或实际外部跳板。
- SIM-03 至 SIM-05 与 SIM-13 至 SIM-15 使用合成模块、节点和产物。核对执行轨迹、来源、真实暂存文件摘要、登记前后的版本和撤权后的接收事件。真实入口拒绝保留目录、测试作业编号或模拟来源。旧工程不回写。
- SIM-07 至 SIM-09 在原脚本和宿主接口之间交错提交。首个入口在登记意图后停在测试预检，另两个入口使用同一输入。按原请求首次出现的次序编号 request-1、request-2，不输出临时根或用户标识。检查器分别比对测试队列独立受理日志、工程 JSON 与新进程中读取的 receipts 命令状态。无远端向导界面验收。
- SIM-10 至 SIM-12 检查矛盾回执、无历史、跨主体短号、撤权、自然完成和整批取消。虚拟时钟驱动，无真实队列或睡眠排队。
- SIM-16 重新创建服务、队列、节点和工程，核对两份完整业务 JSON，另在独立队列真的多提交一次测试批次，并在观察副本植入一次错版本。两个预期报警必须分别击中受理和版本判据。仅保留脱敏诊断，正常清理不留临时工作根。归属不明时停下并保留现场。

[独立检查器](../tests/simlab/oracle.py)不导入产品和模拟器。内核观察覆盖两轮专用进程树内的命令入口和网络目的地，核算实际运行的模拟 qsub、qstat 和 qdel，区分测试动作与生产动作。监测日志保存在私有临时根并在解析后清除。结果不涵盖主机其他进程。命令控制和测试自身的负控不并入两轮业务计数。

[发行物检查](../tests/simlab/release.py)按现有清单在临时目录逐件组装桌面端、远端和冻结运行文件，检查路径、类型、摘要和测试残留。另验证插入地址、样本密钥、命令替身和标记必被拒绝。B25 已审只读规则含保留主机字面量，按原文件完整摘要特许。开发源码包包含 tests，不能当作用户发行物。
