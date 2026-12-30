# Linux 私有计算环境

此实现用于本机离线开发验证。应用清单和已核对的本机第三方文件仅证明被测样本的身份，不能据此分发安装包。正式发行仍需补齐各组件来源、许可、引用、系统库范围及签名审批。未提供外部下载入口。

## 使用边界

桌面在用户选择计算模式后展示变更。仅建模不启动安装。选择采样时检查 CREST 3 和 Open Babel。已有完整 XYZ 的派生路径可省略两者。所有计算模式保留冻结工作流使用的 isostat。外部 xTB 只在有采样需求且明确选择时附带，安装器不会替换采样方法。精修提供 Shermo、模板、工作簿和分析依赖。已核准的私有 MPI 组件按模式准备，已有合格安装优先复用。ORCA 始终由用户自备。授权、配对、动态库和通信由[精修入口](local-refine.md)另行核验。

| 模式 | 采样 | 精修依赖 | 特别说明 |
| --- | --- | --- | --- |
| model | 无 | 无 | 不部署计算端 |
| sdf-quick | CREST、Open Babel 及插件 | 无 | 可另选外部 xTB 及参数 |
| xyz-quick | 无 | 无 | 仍需原工作流核验现有来源 |
| sdf-core-refine | CREST、Open Babel 及插件 | 有 | 无需 ECD 绘图库的 SDF 精修 |
| xyz-core-refine | 无 | 有 | 无需 ECD 绘图库的完整 GFN2 精修 |
| sdf-refine | CREST、Open Babel 及插件 | 有 | 含绘图库，可另选外部 xTB 及参数 |
| xyz-refine | 无 | 有 | 含绘图库，无需采样工具 |

表中是[计算端模式](../local_compute.py)。向导中的「快筛后补精修」与「已有 XYZ 精修」按相同方式选择 `xyz-core-refine` 或 `xyz-refine`。旧完整模式的安装回执仍按原组件集核对。`xyz-quick` 属于计算端模式，向导不会把任意 XYZ 当作已核验来源。桌面包携带相同的 Linux 计算归档，Ubuntu 与 WSL2 在各自环境复检。历史依赖观察值与包内运行时有别，参见[依赖与分发](supply-chain.md)。

本机使用时保留原始许可和引用说明。Molclus 引用见 `tools/notices/Molclus_LICENSE.txt`，isostat 版本未得到独立证明，标识以文件摘要为准。Shermo 2.4.1 使用条件、论文引用见 `tools/notices/Shermo_LICENSE.txt`。xTB 6.6.1 携带 `tools/share/xtb`、许可证及对应源码。CREST 3.0.2、Open Babel CLI 3.1.0 和 openbabel-wheel 3.1.1.23 分别登记，后者保留 wheel 的许可文本。引用各软件及方法时还应核对 [参考文献](REFERENCES.md)。无权使用某组件时请勿确认该项，建模和导出可独立进行。

## 部署与核对

1. 受信桌面提供独立绑定的归档 SHA-256 和 `compute.json` SHA-256。离线包顶层只含 `compute.json`、`app/`、`runtime/` 和 `tools/` 下的普通文件。原生通过 `extract_archive` 先验整包再限量提取。Windows 在所选 WSL2 的普通用户下传送受审归档，先验整体和成员，再进入同一计算端安装入口。目标不需系统 Python，安装不运行编译器，不修改系统解释器、Conda 或登录环境。
2. `Compute(root, bundle, pin, mode=..., external_xtb=...)` 的 `preview()` 返回用途、占用、条款、旧版和确认摘要。目标目录的直属父目录须为本人私有的 Linux 本地目录。用户确认后的 `apply(confirmation, confirmed=True)` 锁定目标，复核当前预览，先在暂存目录重核入选文件，再排他发布版本目录。复检在切换前完成。缺少兼容内核、共享库或权限时保持原激活版本。无授权不能由项目文件触发此操作。
3. `inspect()` 在无缓存时也核对当前版本。检查所有者、文件类型和权限、额外成员、解释器、模板和组件摘要。以 `-IB` 清洁环境启动私有 Python，核对导入位置、版本、动态库、procfs、pidfd、子进程回收及 cgroup v2 资源读数。用无效消息检查固定入口只返回协议拒绝，实际站点身份另由握手验证。Open Babel 启动器固定包内数据和插件路径，使用已知 SDF 经 MOL2 转 XYZ，核对原子和坐标。CREST 和可选 xTB 仅取版本。isostat、Shermo 核对文件与动态链接，无试算。
4. 完整复检结果的指纹包含安装版本、用户、路径、内核和实际系统库摘要。当前空闲内存和可用处理器单独回传以便重查预算。修复受损组件会生成另一份完整、可核对的版本，旧目录和旧工程保持原位。`versions()` 只枚举有登记的版本，检查指定旧版应传入独立核准的旧 pin、模式和 `inspect(version=...)`。切换记录保存在 `active.json`、`previous.json` 和 `journal/` 中。
5. 安装记录不授予计算、精修自检、报告发布、迁移或卸载权限。复检通过仅代表已完成轻量探测。原生 Ubuntu 和 WSL2 必须各自实测，不能相互替代。

## 开发构建

仅在已核准的 Linux x86-64 构建机上运行 `tests/build_compute.py`。使用隔离的 CPython 3.12 及新的私有目录。脚本不接受项目内容、上游地址或自定义命令。

- `runtime DEST --desktop DESKTOP --packages SITE_PACKAGES --crest CREST` 取第五批已核对的 Ubuntu 私有解释器和包内依赖。使用 Ubuntu 计算锁的 Python 包版本，含 packaging 26.4。WSL 档案另有 packaging 26.3，本样本不混装。Open Babel 按已记录的整份本机 wheel 指纹复核，CREST 按二进制摘要复核。Open Babel 插件所需的 X11 动态库来自同一桌面样本，未带入浏览器、Playwright 或桌面图形进程。应用辅助资源按原始 SHA256SUMS 及独立摘要逐项复核。
- `assemble DEST --pin RUNTIME_SHA256 --archive OUTPUT.tar.gz` 校验准备阶段的清单和文件，按远端应用白名单及文件索引装配，输出应用版本、归档大小和两项校验摘要。保管这两项独立审批输入。勿从目标端的自报信息重建信任。两个步骤均不覆盖已有输出。
- 开发构建可在上述任一步骤单独传入 `--mpi-root`。只接纳已核准、消除旧绝对 RPATH 的可迁移 Open MPI 4.1.8 私有试验组件，拒绝以系统目录或原始用户安装替代。只在精修模式安装该组件。归档内链接以普通文本和独立索引承载，接收端重建后重新校验受审整树摘要。使用者确认和非化学通信验证由精修入口负责。未提供组件时，精修需另有已通过核验的兼容用户安装。
- `tests/test_local_compute.py` 在普通 Linux 用户下覆盖安装、复用、缺件、损坏、故障恢复、并发和归档反例。真实开发样包的核验还需在独立 Linux 目录完成。
