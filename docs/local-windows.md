# Windows 本机计算准备

只在 Windows 11 x64 的受信桌面中使用本机向导。建模和远程模式不调用此流程。系统授权、暂存和安装、工具验证、计算、交付分别确认。准备完成不授予提交权。

## 操作与恢复

| 向导发现的情况 | 可执行操作 | 再次打开时的检查 |
| --- | --- | --- |
| 组织策略禁止、固件虚拟化关闭或读取被拒 | 保留建模和导出，按提示联系管理员或检查固件 | 重新检测，不获取管理员权限 |
| 系统尚未安装 WSL | 确认后由系统自带 wsl.exe 请求 UAC，仅启用 WSL | 组件就绪后才可单独确认注册。需要重启时由用户自行决定时间 |
| WSL 已安装、没有发行版 | 确认注册独立 Ubuntu 26.04 | 先写入专属首次配置，延后启动，复查实际注册结果 |
| 已有多个实例、实例已停止 | 逐个列出，明确选择后才允许启动所选实例 | Windows 账号、实际注册和启动用户都要一致 |
| WSL1、非兼容 Ubuntu、root 或账号初始化尚未完成 | 另选实例、并存新装，或先在 Ubuntu 系统窗口完成账号初始化再点复查 | 不转换、不升级、不重置、不注销、不更改默认发行版 |
| 注册响应中断 | 保留记录，不自动重发注册请求 | 点「检查本机」后明确改选已有实例。首次启动检查未通过，原回执仍待核实 |
| 计算端离线包损坏、入口缺失或版本错配 | 停止执行，保留安装与数据，换回原先核实的包后再检查 | 验证清单、指针、激活记录、实际文件树和摘要 |

Windows 向导的 `inspect()` 和 `resume()` 只读。受信宿主保留预览结果 `facts`，确认后调用 `prepare(name, confirmed=True, expected=facts)`。授权绑定账号、开机标识、组件、候选发行版及当前恢复步骤。系统安装使用唯一固定的 `--install --no-distribution`，不替用户重启。新装按 8 GiB 起始空间检查，计算包及作业另计实际预算。若系统组件已就绪，不要求额外重启。恢复记录保存在受 ACL 保护的应用目录 `wsl-v1.json`，不写登录凭据或命令。

专属名称形如 `ConfoNMR-26.04-<随机标识>`。新实例使用同名的 `.cloud-init/<实例名>.user-data`，仅独占新建，不覆盖原文件。首次配置创建锁定口令的普通用户 `confonmr`，不添加 sudo 授权。启动先核对配置内容和注册身份，等待 cloud-init 完成，再检查用户名、UID、组、架构、内核和 Ubuntu 版本。已有实例只检查普通用户和兼容性，不设置 cloud-init。支持 22.04、24.04、26.04 x86-64 的常规 ASCII 名称、`/home/<用户名>` 和与 Linux 根目录同设备的 ext 文件系统。停机后需重选并确认启动。

## 受限通道

第一次选择、打开复核页及确认时的清单要一致。同名实例的注册标识变了，需重新点「检查本机」。实际唤醒前再核一次注册，进入系统后再次核实。已经写好初始化文件、尚未发起注册时，如果外部出现同名实例，请保留现场并另选目标。不要借用该实例启动，也不要手动覆盖初始化文件。

`WindowsTarget` 的身份来自受信的准备结果。调用前按 Windows 用户、注册标识、VHD 位置、用户名、UID、主目录和 Ubuntu 版本核实。使用系统目录的 wsl.exe、固定的绝对程序路径、参数数组和精简环境。普通网页和工程包不能选择解释器或传入命令。

- `bootstrap` 仅接受独立批准的本地 tar.gz 和 compute.json 摘要。预览也要先授权暂存。整体复核后流式传输到临时私有目录，按同一摘要复查。只允许指定布局的普通文件，拒绝链接和异常成员。目标无需系统 Python，使用已验证的私有解释器和本版入口。应用时再次核实预览确认值。可离线重开，重新核实原包并复用已安装的完整版本。进程被强制结束可能留下临时目录，不自动接管未识别的暂存。
- `invoke` 只允许 inspect、plan、apply、verify、water、history、maintain。请求及响应各限 128 KiB，执行前核实激活记录、独立摘要、获准组件、目录、权限、脚本及解释器。失联后先复查，禁止盲目重发写请求。
- `open_refine` 为受信 ORCA 导入单开二进制流，按独立协议分段复核，不经过网页或 JSON 控制消息。
- `volumes` 复用 [WSL 容量核查](../wsl_storage.py)。VHDX 承载卷计入工作与临时空间，输出盘单列，卷 GUID 相同则累加需求。Linux 来宾可用量还须独立检查。Windows 私有目录仅授当前用户和系统完全控制，既有目录不接管或重置权限。

## 核验范围

[准备测试](../tests/test_local_windows.py)与[通道测试](../tests/test_local_windows_channel.py)采用隔离目录和受控替身。开发阶段已有 Windows 11 加 Ubuntu 22.04 WSL2 的只读身份核查和临时离线包试装。全新系统 UAC、真实重启、Ubuntu 26.04 注册与 cloud-init 首启仍待独立净机验证，未据此认定全新 Windows 可交付。

系统步骤依据 [Microsoft 的安装说明](https://learn.microsoft.com/windows/wsl/install)和[WSL 命令说明](https://learn.microsoft.com/windows/wsl/basic-commands)，策略参考 [Intune 设置](https://learn.microsoft.com/windows/wsl/intune)和 [Microsoft WSL 策略模板](https://github.com/microsoft/WSL/blob/master/intune/WSL.admx)。首次配置遵循 [Canonical 的 Ubuntu WSL cloud-init 说明](https://ubuntu.com/wsl/docs/latest/howto/cloud-init/)。目录创建参考 [Windows 文件访问控制](https://learn.microsoft.com/windows/win32/fileio/file-security-and-access-rights)。
