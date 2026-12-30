# 安装后首份报告回放

[check_first_report.py](check_first_report.py) 由 Windows 和 Ubuntu 的安装验收脚本在私有桌面安装完成、卸载之前运行。它需要完整的 INTERNAL-TEST 桌面镜像、匹配的源码测试目录和可用的图形会话。不需要真实样品、远程账户或 ORCA。

在仓库根目录可单独重放。IMAGE 为已通过校验的版本目录，EVIDENCE 为尚不存在的输出目录，均为绝对路径。Windows 使用第一条命令，Ubuntu 普通用户使用第二条命令。

~~~text
IMAGE\runtime\python.exe -ISB -X utf8 tests/check_first_report.py IMAGE EVIDENCE
IMAGE/runtime/bin/python3.12 -ISB -X utf8 tests/check_first_report.py IMAGE EVIDENCE
~~~

脚本使用配套浏览器和安装目录中的模块。测试宿主隔离个人目录与台账，用合成 SDF 和固定工具回执替代真实计算，用测试端口替代系统配置、许可安装、进程启动与文件选择。工作台导入、向导逐步确认、建项冻结、任务页面、台账受理、报告核验、发布与下载均走应用流程。各路径保留独立的冻结号和请求号。

- SDF 快筛只做构象分析，零实验峰时不得产生实验配对或化学位移排名。
- 快筛后补精修在向导中选择上一步原工程的 job.json。应用核验冻结号、成功状态、采样回执和完整 GFN2 结果，在确认后保存私有副本。建项时核对配套 SDF、候选顺序和来源摘要。任何再次采样都会使测试失败。
- SDF 直接精修使用新采样路径。精修均需单独确认已有许可安装的测试替身。零峰只允许发布预测。

验收时检查退出码和 result.json 中的提交、平台、三条记录与来源摘要。每条记录附发布后界面、下载的 ZIP、逐件核对的报告目录和单页界面。重载工作台后，分别验证 ZIP、目录和单页。单页只能匹配 HTML 原始字节，附件仍需整包核验。测试不会执行生产授权、实算或真实队列提交。
