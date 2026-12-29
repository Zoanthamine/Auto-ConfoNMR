# Windows 通过 WSL2 预览和建项

这是给本机受信 Python 调用者的接口。它把一份 Studio 导出交给指定 Linux 用户，在该用户的私有目录中生成[本地冻结工程](local-project.md)。预览和建项不会启动作业。[独立建项页](studio-projects.md)可使用宿主已确认的目标。需要受理、取消、发布或回传时请另读[作业对账与报告回传](wsl-jobs.md)。关闭调用端不会取消 Linux 上的任何工作。

## 一次性准备

在 Windows 和指定 WSL2 发行版分别准备同一版本的可信安装及 Python 3.12 依赖。Linux 安装放在发行版内，入口为安装根目录的 `wsl_entry.py`。在 Linux 用[个人站点检查](site-diagnostics.md)保存站点，使用实际调用的同一路径解释器。站点读取位置为 Linux 用户主目录下的 `.config/Auto-ConfoNMR/sites`。请设置工作与临时目录，使用本人持有、权限 0700、已存在且可写的规范绝对路径，均在发行版根文件系统内。其他虚拟磁盘不在当前容量检查范围内。

Windows 使用已确认的发行版名、非 root 用户及数字 UID、Linux 绝对路径和站点 ID。导出包不能指定这些信息。当前仅支持常规 ASCII 发行版名与 Linux 用户名。Windows 输出目录需已存在，并且能查到本机卷 GUID。根据实际站点和项目替换示例值。运行前先核对是否允许启动已停止的发行版。

~~~python
from pathlib import Path
from wsl_channel import Channel, Target

target = Target("Ubuntu", "alice", 1000, "/home/alice/env/bin/python",
                "/home/alice/Auto-ConfoNMR/wsl_entry.py", "laptop")
GiB = 1 << 30
costs = dict(work=GiB, scratch=2*GiB, output=GiB)
channel = Channel(target, Path("D:/NMR/reports"), costs, start=False)
print(channel.probe())            # 兼容原有身份和存储探测
print(channel.discover("quick"))  # 另查快筛工具。只接受四种轻量用途

manifest = Path("D:/NMR/export/studio_export.json")
options = dict(
    limits=dict(affinity_cores=2, available_bytes=8*GiB, reserve_bytes=2*GiB),
    request=dict(cores=2, memory_bytes=4*GiB, orca_maxcore_mb=1024, concurrent=1),
)
preview = channel.preview(manifest, **options)
plan = preview["plan"]
print(plan["config"], plan["changes"], plan["budget"], plan["plan_id"])
~~~

探测会核验身份、已保存的站点、目录和实际卷空间。预览会按任务检查依赖，可调用隔离的包导入、MPI 版本和动态库检查。请用本机实测的保守上限填写[计划参数](effective-plan.md)，包括适用的站点、宿主和 cgroup 上限。Linux 每次独立复测 CPU、内存和 cgroup，防止沿用已失效的余量。探测和建项均不预留资源。

确认变更和预算后再单独调用下例。项目 ID 为 1 至 64 个小写 ASCII 字母、数字、下划线或连字符，以字母或数字开头。计划含科学调整时需要明确传入 `accept_changes=True`，并发超过一组另需 `accept_concurrency=True`。这两个选择只对本次建项有效。

~~~python
created = channel.create(manifest, project="sample01", plan_id=plan["plan_id"], **options)
print(created["receipt"]["root"], created["receipt"]["freeze_id"])
~~~

## 为什么不直接读映射路径

Windows 只将盘符根交给目标发行版的 wslpath 做可见性诊断。即使 `mount` 为 `unavailable`，输入也始终走标准输入。客户端只接受绝对路径下的 studio_export.json 与相邻 Studio 数据，拒绝链接、重解析点、共享硬链接、非法成员和带 BOM 的文本。ZIP 需先在 Studio 重新导出为目录。UTF-8 换行和字节保持原样。总计最多 1,024 个数据文件、32 MiB，结构大小沿用便携包限制，编码后的单条消息上限 48 MiB。

协议 v1 每个进程处理一份 UTF-8 JSON。请求含 version、id、target、action 和 body。响应按版本、请求 ID 和动作配对，只有 result 或 error 其中之一。先 hello，再执行 probe、discover、preview 或 create。客户端使用系统 wsl.exe、固定参数数组和精简环境，显式选择用户、发行版及工作目录。Linux 入口逐次核验身份，按文件重算 SHA-256。预览给出计划和输入摘要，建项重新读取并确认，按 P05 独占发布。清单摘要保存在 plan.json，结构和表格另以原字节存放。客户端验证预算、计划与冻结摘要、目标和文件清单。摘要用于核对一致性，安装目录、解释器与站点配置必须可信。

`discover` 是 v1 的可选只读动作，正文只用 storage 和 task。用途限 model、quick、refine 和 refine-xyz。只返回预定义的工具名、来源、状态、用途和摘要。接收端旧版不认识此动作时停止，不切换到其他站点，不把通道连通解释成依赖齐全。原有 `probe` 保留存储检查语义。

工作与临时空间按 Linux 设备合计。Windows 从当前用户的 WSL2 注册信息找到实际 VHDX，把两项预算之和计入其承载卷。输出预算单列，卷 GUID 相同时再合计。字节数为调用者提供的正整数估计值，实际使用量仍可能超出估计。

## 出错后怎么做

捕获 `wsl_channel.ChannelError` 并读取 `code`。保留原工程和本地导出。不要自动换用户、换发行版或重试写操作。

| 错误 | 下一步 |
|---|---|
| wsl_unavailable、distribution_missing、distribution_stopped | 核对系统和发行版。明确同意启动后可用 start=True 重新连接。 |
| wrong_user、wrong_target、python_missing、entry_missing、entry_failed、incompatible | 核实 UID、解释器、入口、两端版本及依赖。 |
| invalid_request、invalid_input、invalid_response、timeout | 检查参数和原始导出，重新探测。 |
| site_unavailable、unsafe_root、probe_failed | 核对站点、权限及 Linux 私有目录。 |
| windows_storage_unknown、windows_space、linux_space、resources | 核实注册的磁盘、输出位置、共用卷及本机可用容量。 |
| plan_rejected、project_exists、creation_failed | 检查导出和站点，重看预览与确认项。同名工程受保护。 |
| creation_unknown | 请求可能已完成。先在指定 Linux 站点用 local_project.py check 检查原工程及 plan_id。缺少证据时保持未决，不重发。 |
