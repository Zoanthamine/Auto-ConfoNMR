# Windows 端作业对账与报告回传

新提交先通过只读 `ledger_identity` 核对工程与冻结编号，绑定台账实例。旧接收端不支持此请求时停止提交，已有实例和作业号仍沿用旧查询。受理中断时只按原实例核实，切换到同名但不同实例的库会被拒绝。没有实例和回执的历史意图请保留，交由原站点核查。

先按[通道说明](wsl-channel.md)选定受信安装、发行版、普通用户、站点和工程。两端安装须支持相同动作。以下是本机受信 Python 接口，未向 Studio、网络或导入文件开放。保留用户自己的请求键和建项凭证。Windows 输出目录必须是本人独占、稳定、无链接的本地目录。镜像含输入、内部结果和 Linux 路径，应与原工程同等保护。

[受信桌面策略与受测范围](studio-runs.md)区分登录、查账和写入。Windows 11 经 WSL2 Ubuntu 22.04.5 LTS 在 `ff119142` 的 2-丁醇案例中完成 T41 预测报告、T42 中断恢复和 [T44 固定构象精修](verified-ensemble.md)。T42 在原请求下复用 122 件、只补传 1 件，未新增计算。新宿主、新站点及[远程 PBS](pbs-wizard.md)另行验证。

## 先登记，再查账

Linux 端预先按[台账说明](local-ledger.md)建立个人台账，旧库先按[迁移说明](candidate-recovery.md)完成显式升级。通道只打开现有 v3 库，不升级、不接管或重置。沿用建项示例的 channel 和 created，确认要提交的候选后单独调用。

~~~python
from wsl_jobs import WslProject
from wsl_protocol import ChannelError

project = WslProject(channel, "sample01", created["receipt"]["freeze_id"])
key = "sample01-first-batch"   # 同一意图保留同一个键
view = project.admit(key, ["A", "B"])
print(view["run_id"], view["attempts"])
~~~

Linux 提交持久事务后才返回受理记录。相同键绑定相同冻结工程、计算意图和规范化候选集合。已认领的候选不能改用新键绕过重试限制。Windows 在发出请求前先保存意图，再次使用同键时只查询。只有 Linux 侧另行授权的[受控派发](managed-linux.md)才可开始工作。这里没有自动派发、自动重交、重试、强制解锁或关闭发行版的动作。

即使 wsl.exe 退出，Linux 也可能已经受理。关闭浏览器或控制进程同样不会取消工作。重新建立相同的 channel 和 WslProject，使用原键查询。即使索引丢失也可按键重建。

~~~python
try:
    view = project.query(key)
    while view["more"]:
        print(view["events"])
        view = project.query(key)
    print(view["events"], view["attempts"])
except ChannelError as error:
    saved = project.last(key)
    if saved:
        print("离线缓存", saved["confirmed_utc"], saved["last_event"])
    print(error.code)
~~~

- events 每页至多 256 条，cursor 是该批已确认的最后一个事件序号。其他 run 也占序号，允许跳号。attempts 给出本次 Linux 快照的当前尝试，可能领先于尚未读完的历史。新快照整体验证后才推进本机游标。last 只读最近确认，不连接 Linux。未经确认时返回 None。
- 本版 query 仅读取目标台账，Windows 仍独立保存最近确认时间、游标和已核实的观察值。即使查询断线，last 仍保留上次确认时间。
- 进程心跳与控制版本分别更新。连接 stale 需要复核。由受信宿主先查回同一请求，再显式调用 `project.reconcile(key)`。核实要求两端支持同一动作，旧端不支持时停止并保留原记录。已消费许可的监护身份无法确认时，Linux 标为 unknown 并保留额度。没有整棵进程树的退出证据就不能释放。返回 verifying 仍须核验科学结果。
- 取消前先查询并核对候选。用户确认后传入同一个快照中的四个字段。过期或身份不明时返回冲突。排队取消不派发，已运行时由原监护进程执行，cancelling 期间继续查询至有退出证据。

~~~python
a = next(row for row in view["attempts"] if row["candidate"] == "A")
subject = {k: a[k] for k in ("run_id", "candidate", "attempt_id", "version")}
updated = project.cancel(key, **subject)
~~~

## 发布和复制分开重试

以下示例用于全部候选通过核验的工程。取消了某一候选的工程不能据此发布。首次发布传 expected_version=None，已有版本时传已核对的版本。prediction=True 明确要求纯预测，False 按项目资料执行[完整报告规则](report-publication.md)。版本检查在 Linux 工程锁内完成。

~~~python
published = project.publish(key, run_id=view["run_id"], prediction=True, expected_version=None)
print(published["version"])
~~~

已有正式版本或发布回复丢失时，直接读取 Linux 的最新清单。只有确认版本后才回传。若传输中断，保留原版本号，重试 transfer 即可，无需重新发布。

~~~python
import report_store

source = project.manifest()
version = source["version"]
result = project.transfer(version)
print(len(result["copied"]), len(result["reused"]))
local = report_store.latest(project.root)
print(local["version"], local["attachments"])
~~~

Linux 核实冻结凭证与 managed 发布清单。传输按排序清单的编号和字节区间取件，客户端无法指定文件路径。最多 16,384 件，每批最多 512 个区间、12 MiB 原字节，大文件分块读取。使用通道的 48 MiB 消息上限。路径按便携包规则检查，额外拒绝含波浪号的名称以避免 Windows 短名冲突。完整清单 files 包含内部资料，公开附件仅限 attachments。

同工程本机写者互斥。对 staging 下同一版本逐件比对长度和 SHA-256，只复制缺失或损坏的文件。单个大文件中断后重传该文件。核实源指针及整套文件，独占改名到 results 下的版本目录，复验后原子写入 latest.json。完整孤立目录可直接复验。读取端只认正式指针，禁止合并或手动改写版本目录。Linux 可以在最后一次核对之后继续发布，查看时请分别显示源版本和本机版本。

## 故障处理

| 状态 | 下一步 |
|---|---|
| operation_unknown、timeout、invalid_response | 保留原键，查询台账。发布则先查 manifest。不能根据退出码判断成功。 |
| not_found | 核实目标、键和冻结工程。未知写入可能仍在处理，先复核 Linux 台账。确认从未受理后才可人为发起新的请求。 |
| conflict、ledger_unavailable | 重新核对台账、工程、当前尝试或发布版本，不接管旧进程。 |
| publication_rejected | 查看完整候选的核验缺口及发布记录。 |
| invalid_report、stale_release | 复查源清单、版本、路径和字节。确认源最新版后另行传输。 |
| windows_space、mirror_conflict、系统 I/O 错误 | 保留旧指针和暂存，核对余量、目录归属、冲突及磁盘状态，必要时改用新的私有输出目录重建。 |

目录检查用于发现路径异常，不能替代本机访问控制。传输期间禁止其他程序改动安装、站点、工程、索引或镜像目录。停用本入口时保留 Linux 台账、监护进程和证据，继续通过原生接口查询或取消。
