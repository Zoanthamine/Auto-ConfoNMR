# 首次启动与传递试制

本目录属于 B02。试制入口和传递工具与正式计算、作业控制及发布流程隔离。所有示例使用合成数据。

## 支持范围与实测条件

| 环境 | 本次有证据的行为 | 暂时不承诺 |
| --- | --- | --- |
| Windows 11 x64 | 单文件 Win32 用户级试制入口。只依赖系统 DLL。空 PATH、新建用户目录和缓存下能显示首屏。用临时目录模拟用户安装位置。 | 全新系统上的安装、签名与信誉检查、提权、启用 WSL、系统重启和真实发行版初始化。 |
| Ubuntu 22.04 x86-64，GTK 3、可用 X 显示及已有兼容图形包安装器 | WSLg 下 GDebi 可打开本机 deb，显示依赖已满足。从解出的包启动首屏，PATH 仅提供 cat。 | WSLg 镜像自身没有默认 deb 打开器。未安装到系统，未在原生干净桌面复测。没有图形安装器的系统不在此路径内。 |
| Windows 11 到已有的本地 Ubuntu WSL | 经标准输入独立流式传递合成 TAR。需要 PowerShell 7、WSL 能访问脚本所在盘以及 Linux 基础工具。 | 商业包导入、解压、执行、远端上传、分块续传或持久安装。 |

普通入口单击安装只在当前用户的 LocalAppData 下建立 Auto-ConfoNMR-Preview。再次运行入口可恢复步骤。拒绝模拟授权会退回建模入口，未连接工作台。待办信息绑定目标、版本和用户 SID。信息不符即停止，保留记录。此版本不会请求管理员权限、写入自动启动项或更改系统功能。

## 开发者复跑

在空的输出目录中构建。工具链和测试驱动所用 Python 只在开发端使用。Windows 示例从源码根目录运行，输出路径须未被占用。

~~~powershell
g++.exe -std=c++17 -O2 -Wall -Wextra -Werror -static -municode -mwindows '-Wl,--no-insert-timestamp' prototypes/windows/preview.cpp -lgdi32 -lshell32 -ladvapi32 -o "$env:TEMP/Preview.exe"
python -IB -X utf8 tests/probe_first_screen.py "$env:TEMP/Preview.exe" "$env:TEMP/first-screen-results"
~~~

驱动只在新建临时目录内执行带探针标志的入口。13 个进程分开运行，检查首屏、拒绝、重开、待重启、三类身份不匹配、模拟初始化及最终状态。每一步同时保留点击前的窗口图像和点击后的状态值。

Ubuntu 从源码根目录按下列方式生成样包。首选标准 GTK 3 开发环境，Jammy 精简测试镜像可用 GCC 11 后端与 binutils。脚本检查包内容并以普通用户从临时目录启动，不调用安装器。

~~~sh
src=$PWD/prototypes/ubuntu
work=$(mktemp -d)
(cd "$work" && sh "$src/build.sh")
~~~

在已获准的本机测试发行版上，运行 `python -IB -X utf8 tests/probe_bulk.py`。预留 Windows 临时空间 1.1 GiB 和 Linux 临时空间 550 MiB 以上。接收端先检查可用空间和测试限额，保留 16 MiB 余量。写到私有目录后比对长度和 SHA-256，仅完整匹配才原子建立可见名称，退出即清理本次样本。取消用发送到一半后关流模拟。重试从头发送。48 MiB 业务消息通道保持原限制。

## 下一阶段估算

试制可继续用于 B04 的隔离开发。补验预计需 Windows 可回滚快照 1–1.5 人日，原生 Ubuntu 桌面包打开、安装与移除 0.5–1 人日，合计 1.5–2.5 人日。假设已有测试镜像和安装授权，不含等待与签名采购。若桌面不能直接打开包，先保持收窄的矩阵。WSL 续接和大包接入独立排期，均不作为建模入口的前置。
