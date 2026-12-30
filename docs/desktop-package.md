# 桌面试装

[第九批本机验收与恢复](local-acceptance.md)说明隔离复验、现有 WSL 实算与净机签收的区别，以及本轮推迟的 PBS 测试。

第八批沿用第五批桌面运行时，按新清单重新装配应用与配套 Linux 组件。包上标有 INTERNAL-TEST，供本机隔离验收。没有生产站点、安装许可或提交许可。正式签名、依赖再分发核准和原生干净系统安装仍待验证。仅使用由可信渠道提供且摘要一致的完整包。详见[集成范围和回退](integration.md)。

## 试用

1. 将与操作系统对应的包解压到个人目录下的新文件夹。Ubuntu 使用保留执行权限的 tar 解包。保留旧版和原工程。
2. Windows 双击 `Auto-ConfoNMR.cmd`。Ubuntu 图形桌面运行 `Auto-ConfoNMR`。可先运行同目录下的 `Create-Shortcut`（Windows 为 `.cmd`）生成指向本包的快捷方式，再将生成的 `.lnk` 或 `.desktop` 移到自己的桌面。移动程序目录后需重新创建。现有快捷方式不会被覆盖。
3. 在默认的「仅建模」中添加两份 SDF，确认候选与结构编号。不填实验峰即可导出 ZIP。下载在个人目录的 `Downloads/Auto-ConfoNMR`，工作台显示实际保存位置。重新导入 ZIP 检查候选。
4. [环境管理](studio-desktop.md)打开独立窗口。便携试装默认只读发现。已有登记目录由受信宿主传给 `desktop_host.session(..., projects=...)` 或通过原有 [Studio 建项入口](studio-projects.md)核对。切换本机与 PBS 将关闭旧向导并撤销会话。PBS 页面只给出离线提示。
5. 启动错误时根据提示取回临时目录的 `ConfoNMR-*.log`，核对包的摘要、系统架构、图形会话及浏览器依赖。重新解压到新目录或退回完整旧版。不要混合两个版本的文件。日志仅包含错误类别，避免发送路径或私有数据。

## 构建核验

构建者在每个平台使用锁定的 x86-64 Python 3.12 环境和同版 Playwright 的完整 Chromium，提供经过复核的本机只读输入。以下命令中的目录由构建者指定。终端用户无需开发环境。

~~~sh
python -IB tests/build_desktop.py runtime IMAGE --deps WHEELS_DIR --browsers BROWSERS_DIR
python -IB tests/build_desktop.py assemble IMAGE --pin RUNTIME_JSON_SHA256
~~~

Ubuntu 构建时在第一步附加 `--font-root FONT_DIR` 指向已解包的 Ubuntu fonts-wqy-zenhei 0.9.45-8。私有字体和上游声明各自校验摘要后存放在 `graphics/fonts/`，仅供本应用使用。

第一步校验 wheel 版本和 RECORD，拷贝解释器、私有库和浏览器，输出文件数及 runtime.json 的 SHA-256。Ubuntu 构建端需要图形依赖齐备，私有备份仅涵盖配套系统库，不含 glibc 和图形服务。第二步将同平台运行时与安装清单逐项核对，按桌面清单加入应用和离线资源。运行时使用独立模式，禁用环境注入、site 和字节码缓存。Ubuntu 若检测到缺库则在应用子进程内补入同版私有库并复检，仍缺失时停止。不会安装系统软件。

用包内解释器执行 `-ISB -X utf8 app/desktop_bootstrap.py --check` 验证导入与浏览器选择。用同一解释器执行 `-ISB -X utf8 tests/check_desktop.py IMAGE SAMPLES EVIDENCE` 做两轮有窗口测试。传入绝对路径，样本目录包含 A.sdf 和 B.sdf。检查截图、主窗口、控制窗口、快捷方式目标、请求摘要和 ZIP 重开后的文件哈希。首次启动仍须外部可信的整包摘要，包内自检无法证明发行来源。
