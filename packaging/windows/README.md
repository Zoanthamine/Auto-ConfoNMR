# Windows 用户级入口

仅用于 Windows 11 x64 上的隔离内测。启动前从独立可信记录核对 EXE 的 SHA-256。未签名的 EXE 不能证明来源。它使用当前用户权限和 Windows 自带的 tar.exe，先在本机固定盘的个人临时目录校验、解包，再用包内解释器打开[安装与维护](../README.md)。此步无需 Python、编译工具、外部浏览器或环境变量配置。解包和新装在同一卷时建议至少预留 4 GiB。

确认后才写入个人安装目录和快捷方式。启动工作台可双击用户目录的 Auto-ConfoNMR.lnk。重开原安装程序可复查、修复或卸载。首次安装与版本切换前先关闭工作台。出现来源或完整性错误时重新核验原包。若系统缺少 tar.exe，请由系统维护人员检查 Windows 自带组件。临时目录或安装卷空间不够时先释放空间，再打开原安装程序复查。

## 在构建机复验

在同一干净源码的仓库根目录使用 CPython 3.12、MinGW-w64 x64 的 g++、windres。输入为 [build_candidate.py](../../tests/build_candidate.py) 生成的完整 Windows ZIP 及其独立摘要。测试驱动使用 Pillow，仅测试端需要。示例中的目录与摘要由构建者指定，两个输出文件和验收目录需尚未创建。

~~~powershell
python -IB -X utf8 packaging/windows/build.py $kit $kitSha256 first.exe
python -IB -X utf8 packaging/windows/build.py $kit $kitSha256 second.exe
Get-FileHash first.exe, second.exe -Algorithm SHA256
python -IB -X utf8 packaging/windows/probe.py first.exe $exeSha256 evidence $samples
~~~

验收输入目录含两份不同的、可供建模的合成 A.sdf 和 B.sdf。测试驱动创建一次性用户目录，隔离 PATH，先测试损坏副本和取消，再从正常入口安装。它核对安装目录、快捷方式和完整清单，用已安装的运行时执行 [check_desktop.py](../../tests/check_desktop.py) 的双轮建模重开，最后从同一入口移除并核对保留文件。窗口帧、安装步骤、输入摘要和双轮输出保存在验收目录。重放过程中可看到窗口。不会授权计算、安装 WSL 或接入真实队列。隔离用户目录不能替代全新账户和净机验收。

同一工具链和相同输入下应得到相同 EXE 摘要。构建器固定 PE 时间、启动器和三段输入的长度及 SHA-256，运行时在执行任何载荷前核对 ZIP、installer.py 和 maintain.py 的整体摘要。若升级工具链，请重新比对载体和安装后的逐件清单。
