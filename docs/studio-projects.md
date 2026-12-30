# 从建模到确认工程

快照创建后，单独授权的宿主可以使用[作业与历史](studio-runs.md)。提交及交付写入默认关闭。

## 不配置站点也能建模

第十五批新增[比对两份便携 ZIP 和核对建项输入](local-verification.md)。核对原包和重导包时不替换当前工程。**未签 L4。**

从桌面或 `python web_studio.py` 打开工作台，默认仅建模。在首屏的「批量添加候选」中同时选择 A.sdf、B.sdf，再到第 02 步核对候选。在第 03 步留空峰表或选择仅结构，在第 04 步下载 ZIP。新开工作台导入这个包，核对候选顺序与零峰。批量读取完成前不能导出，同批任一失败都不会只加入部分候选。

- **练习包**　用「高级设置」里的练习入口。它丢弃包内峰表与归属，清除上一份实验的草稿、映射和原包，只恢复候选与计算设置。示例峰表只供查看。普通 ZIP 导入会完整恢复实验，单独导入配置会保留当前实验。v1 包不能自动判断峰表来自模拟还是实测。
- **切换输入**　导入过程中改动输入或改选其他包时，较早的包将不再载入。导出时若修改了输入，请[重新核对当前工程](local-selection.md)。已发送的目录建项请求可能已写入原目录，先看回执再决定下一步。
- **后处理设置**　核对[第十三批支持的参数](local-handoff.md)。导入栏显示恢复的非默认值与未恢复的键名。切换任务预设、使用练习入口或点「恢复后处理默认值」会重置这些值。保留原件以便复查。
- **交付目标**　普通工作台只在当前浏览器的同一来源记住目标提示。端口变化可能需要重选。切换目标不改变方法，不检查主机，不启动 WSL。选择 PBS 后请在登录节点检查工作台显示的后续命令。目录操作里的直接建项沿用已有 PBS 配置。导出、建项均不代表提交成功。
- **本机建项**　把下载的 ZIP 交给下述独立建项页。普通工作台与报告不持有建项会话。ZIP 内的脚本、路径和软件设置不能授权探测或执行。

## 环境管理

选择「本机计算」或「远程 PBS」先查看成本和可跳过的步骤。「跳过，继续建模」返回仅建模。需要继续时，选择「环境管理」。桌面宿主重新核对身份，在独立窗口只读检查安装记录和已登记的环境。普通浏览器提示从桌面打开。无受信站点时仍可建模与导出。详见[双语入口与授权说明](studio-desktop.md)。

## 在受信桌面打开确认页

先按[站点诊断](site-diagnostics.md)准备本人的站点和工作根，程序目录外另备一个空的私有状态目录。在 Linux 仅允许本人访问（0700），Windows 使用本人的私有目录和 ACL。它保存默认选择和确认摘要，不能放在导入目录、共享目录或网页服务根目录。仅在受信本机使用，不转发端口。

以下示例假定已确认并保存的个人站点名为 laptop。在已安装项目依赖的桌面环境另装 Playwright 和带窗口的 Chromium。只安装 headless shell 足以运行测试，桌面使用需要完整浏览器。

~~~sh
python -m pip install "playwright>=1.49,<2"
python -m playwright install chromium
python studio_setup.py --profiles profiles.json --state /private/studio
~~~

`profiles.json` 由本人在导出包之外编写。每个键对应一个已确认的站点 ID。请将示例替换成目标端实测的[资源上限](effective-plan.md)，包括适用的 cgroup、宿主和站点限制。请求量为每个候选的预算。内存与预留量按字节填写，界面换算为 GiB，MaxCore 使用每进程 MB。例中 8 核、31 GiB 留出 4 GiB 后，按每组 4 核与 12 GiB 最多可容纳两组，默认只使用一组。

~~~json
{
  "laptop": {
    "limits": {"affinity_cores":8, "available_bytes":33285996544, "reserve_bytes":4294967296},
    "request": {"cores":4, "memory_bytes":12884901888, "orca_maxcore_mb":2048, "concurrent":1}
  }
}
~~~

Windows 要经 WSL2 建项时，在对应条目增加下面的 `wsl` 对象。别名由宿主选定，target.site 指向 Linux 用户预先保存的站点。只用[已核对的 P10 目标](wsl-channel.md)。通道不唤醒已停止的发行版。Studio 的轻量探测会在目标端检查身份、目录、存储和所选用途的依赖。预览和冻结时还会根据工程重新验证。数据经标准输入传输，Windows 只为已核验的数据文件建立临时目录。未配置该对象时不会加载通道。

~~~json
{
  "target": {"distro":"Ubuntu", "user":"alice", "uid":1000, "python":"/home/alice/env/bin/python",
             "entry":"/home/alice/Auto-ConfoNMR/wsl_entry.py", "site":"laptop"},
  "output":"D:/NMR/reports",
  "storage":{"work":1073741824, "scratch":2147483648, "output":1073741824}
}
~~~

## 确认时看什么

1. 选站点和检查用途。每次点击轻量探测都会复查，可能启动受信解释器、动态库或 MPI 诊断。`unverified` 仅表示本次轻量检查未验证实算，独立案例通过也不会自动改变此状态。本建项页不能启动水分子自检。请在[站点命令行](site-diagnostics.md)或受信桌面的[本机计算设置](local-setup.md)另行授权。
2. 核对预算。保存偏好只记录站点和预算。若原站点已移除或预算超限，重新选择或清除。清除不会删除站点配置和工程。
3. 选择 ZIP（最大 8 MiB），预览将要冻结的设置。检查 A/B、峰数、方法、采样、每组及合计资源、输入摘要和站点指纹。无实验时按纯预测准备。科学调整、额外并发和实测来源需分别核对。最后一项只确认创建工程。
4. 计划在当前会话内有效 300 秒，宿主最多保留最近 64 份。创建时重读所选 ZIP 并重建计划。收到 409 时检查列出的差异，再重新预览。创建成功后记录工程 ID。目录名就是这个 ID，位于对应工作根下。关闭页面后重新运行宿主并输入 ID 可查看当时的确认摘要。如需验证当前工程文件、站点与工具，另用 [local_project.py check](local-project.md)。
5. 会话最长 900 秒。刷新页面不会自动恢复会话，重新启动受信宿主即可。建项期间若断连、会话失效或收到 `creation_unknown`，先去目标工作根核对工程和 plan_id，不要直接重发。WSL 操作一旦交给目标端，浏览器关闭不能撤回。没有作业提交、资源预留或执行许可。

## 进程内接入

宿主用 `start_server(local_control=True)` 创建[独立控制实例](studio-control.md)。只向已核实的所有者调用 `server.control.enable_projects(owner, Projects(state, sites))`。字典的值为 `Site(profile_loader, limits, request)`，或 `Site(None, limits, request, channel=channel)`。使用独立隔离窗口和 `studio_setup.connect(page, server, owner)` 打开 `/wizard`。会话由宿主通过内存交付，不写入日志、地址、下载或持久存储。关闭时停止服务器并调用 server_close。

| 请求 | 内容与边界 |
|---|---|
| GET /api/sites | 本人登记的别名、通道、资源限制和有效默认选择 |
| POST /api/sites/probe | site 和 task，限 model、quick、refine，另有已登记完整构象时可选 refine-xyz |
| POST /api/sites/save、/api/sites/clear | 保存 site 与 request，清除使用空对象 |
| POST /api/projects/plan | site、request、zip_base64。返回 review_id、plan、有效期、实验峰数和 input_review 输入摘要 |
| POST /api/projects/create | 重传当前输入和预算，携带 review_id、plan_id、confirm、accept_changes、accept_concurrency 和 accept_experiment。201 返回工程 ID 与确认摘要 |
| GET /api/projects/ID | 读取本人留存的确认摘要和冻结 ID，不查询作业 |

写操作限同源 JSON，凭证不合格返回 403，未知或他人的资源返回 404。控制实例只信任宿主选择的目录与程序，假设其他进程不会并发替换私有目录。

## 站点服务和复核

`studio_projects.Site` 保留原生与 WSL 构造方式，在宿主内选择适配器。`site_service.Projects` 通过站点端口预览、核对确认、冻结及读取旧回执。预览与创建必须使用同一份站点登记。站点被替换、工具指纹、路径、构象来源或预算改变时须重新预览。建项不会调用调度器。读取回执只核对保存的本人记录，不能据此继续计算。

探测结果的 `sources` 标注个人配置、运行依赖、系统或安装包，`reasons` 列出未通过项。只有依赖齐全的建模用途可以显示 ready。轻量检查不授予执行或安装权限。宿主可用 `site.recheck(previous)` 重测并查看 `invalidated`。规则、目标或工具变化均使旧结果失效。

受信原生宿主可在构造 Site 时用 `repair=` 传入经过人工核对的完整软件路径表。先调用 `review = site.preview_repair("quick")`，核对站点、变动工具和前后摘要。仅在另行确认后调用 `site.apply_repair(review, confirmed=True)`。它重新核对同一份个人配置，保留原文件的备份，原子替换软件表后再次探测。此操作不安装软件、不改系统、不触发计算。网页、便携包、WSL 与模拟站点都没有此写入口。

只读站点只向 `site_service.RegisteredSite` 注入发现能力。隔离测试用合成站点卡演示可用模块、缺包、禁止安装和缺共享目录，不注册实际 PBS 连接，不从模块列表推断队列资格。见 `tests/test_site_service.py`。
