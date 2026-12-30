# 桌面安装与内测镜像

普通工作台可以直接从源码运行，见[安装与迁移配置](../README.md#安装与迁移配置)。下文适用于获准的 `INTERNAL-TEST` 隔离桌面。版本号相同时仍需核对来源、提交、平台及完整文件摘要。缺少独立可信的摘要时不要启动。正式签名、第三方再分发、原生净机和新用户另见[支持与未验范围](development-scope.md)。

## 个人安装

- [Windows 11 x64](../packaging/windows/README.md) 运行自包含 EXE，使用系统解包组件和自带解释器。选择仅建模无需 WSL 或外部 Python。
- [Ubuntu 22.04 x86-64](../packaging/ubuntu/README.md) 用软件管理器打开 deb，按系统策略安装来源。普通用户在应用菜单启动个人安装。系统来源和个人副本可分别移除。
- 核对目标、快捷方式和空间，确认后才写入个人安装目录。完成后可立即打开工作台或从用户目录的快捷方式启动。重新打开对应安装入口可复查、修复或预览卸载。中断、升级与回退详见[安装与维护](../packaging/README.md)。
- 添加两份 SDF，核对候选和结构编号。无需实验峰即可导出再打开便携 ZIP。下载目录默认为 `Downloads/Auto-ConfoNMR`，以界面显示的实际保存位置为准。
- [环境管理](studio-desktop.md)打开独立窗口。安装桌面不会配置计算、登记来源或授予提交权。需要时打开[本机计算设置](local-setup.md)。站点、环境、试算、建项、提交和交付分别确认。PBS 真实访问另需站点授权。

## 开发者直接检查解包镜像

仅当手里已有受审的完整内部 ZIP 或 tar.gz 时，才将其解压到新的个人目录。Ubuntu 需保留执行权限。Windows 可运行 `Auto-ConfoNMR.cmd`，Ubuntu 在图形会话运行 `Auto-ConfoNMR`。同目录的 `Create-Shortcut`（Windows 后缀为 `.cmd`）只为该解包目录创建快捷方式，移动目录后需重新创建。图形安装载体会管理自己的个人副本，不需要此步骤。

启动失败先核对载体摘要、系统架构、剩余空间、图形会话和浏览器依赖。若有 `ConfoNMR-*.log`，只在本人临时目录核对错误类别，避免外发路径或私有数据。重开完整安装程序或回到保留的可信版本，勿混合两个版本的文件。

## 构建核验

构建者在每个平台使用锁定的 x86-64 Python 3.12 环境和同版 Playwright 的完整 Chromium，提供经过复核的本机只读输入。下列两条命令用于独立桌面运行时和不附计算包的基础镜像。目录由构建者指定。终端用户无需开发环境。

~~~sh
python -IB tests/build_desktop.py runtime IMAGE --deps WHEELS_DIR --browsers BROWSERS_DIR
python -IB tests/build_desktop.py assemble IMAGE --pin RUNTIME_JSON_SHA256
~~~

Ubuntu 构建时在第一步附加 `--font-root FONT_DIR` 指向已解包的 Ubuntu fonts-wqy-zenhei 0.9.45-8。私有字体和上游声明各自校验摘要后存放在 `graphics/fonts/`，仅供本应用使用。

第一步校验 wheel 版本和 RECORD，拷贝解释器、私有库和浏览器，输出文件数及 runtime.json 的 SHA-256。Ubuntu 构建端需要图形依赖齐备，私有备份仅涵盖配套系统库，不含 glibc 和图形服务。第二步将同平台运行时与安装清单逐项核对，按桌面清单加入应用和离线资源。运行时使用独立模式，禁用环境注入、site 和字节码缓存。Ubuntu 若检测到缺库则在应用子进程内补入同版私有库并复检，仍缺失时停止。不会安装系统软件。

用包内解释器执行 `-ISB -X utf8 app/desktop_bootstrap.py --check` 验证导入与浏览器选择。用同一解释器执行 `-ISB -X utf8 tests/check_desktop.py IMAGE SAMPLES EVIDENCE` 做两轮有窗口测试。传入绝对路径，样本目录包含 A.sdf 和 B.sdf。检查截图、主窗口、控制窗口、快捷方式目标、请求摘要和 ZIP 重开后的文件哈希。首次启动仍须外部可信的整包摘要，包内自检无法证明发行来源。

完整内测镜像由 [build_candidate.py](../tests/build_candidate.py) 绑定同源的桌面、Linux 计算归档及独立清单摘要，再由平台构建入口生成 EXE 与 deb。图形回放在临时目录完成个人安装和双轮建模，随后进行[三条合成报告路径](../tests/first-report.md)，最后从原入口移除。这里的安装根与工具替身不代表真实净机和新计算。
