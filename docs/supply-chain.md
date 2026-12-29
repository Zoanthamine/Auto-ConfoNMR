# V5 依赖与分发复核

**四份候选锁均禁止下载和发包。** 现有证据支持离线核对依赖、已存文件和失败边界。尚缺正式签名、完整桌面浏览器、部分上游原包和再分发审查。每份锁的 `download_enabled` 为 false。遇到缺项只关闭相关能力，保留用户已有的可用安装和工程。

## 按能力核对

[能力表](../distribution/capabilities.json)把具体参数交给 [task_needs](../site_doctor.py)，后者按 [task_requirements](../task_requirements.py) 判断工具、模板、对齐和直接依赖。锁内的 `capabilities` 展开传递依赖。桌面向导只在模型界面使用配套浏览器，计算端不安装它。

| 能力 | 必需组件与条件 |
| --- | --- |
| 建模、导入和导出 | CPython 3.12、RDKit 及其 NumPy、Pillow 依赖，V5 参数注册表。受信桌面还需 Playwright、greenlet 和可开窗口的 Chromium。不安装任何化学计算工具。 |
| SDF 快筛与工程报告 | NumPy、RDKit、CREST 3.0.2、Open Babel CLI 3.1.0 和 isostat。电子能量出口不要求 DFT 或 Shermo。 |
| 固定 GFN2 XYZ 与配套 SDF 的 NMR 精修 | NumPy、RDKit、openpyxl、ORCA 7.0.0 AVX2、Open MPI 4.1.8、Shermo、isostat 和五份精修模板。省去 CREST、Open Babel、OpenConf 和 xTB。 |
| SDF 新采样精修 | 在精修依赖上增加 CREST 和 Open Babel。配置外部 xTB 时核对执行文件和 `share/xtb/param_gfn2-xtb.txt`。OpenConf 补池另核，不能默认为已启用。 |
| 可选分析 | 纯构象自由能不要求工作簿。J 需要分子图、对齐与 openpyxl。ECD 按所选方法加载 01、02、03 的对应模板和 Matplotlib。NOE 依赖分子图，模拟谱用 NumPy。布居敏感性需要 NumPy、SciPy，还通过 stereocheck 引入 RDKit 和 Pillow。未启用的 DP5、ANN-PRA 和旧工作簿不自动安装。 |
| 离线测试 | 测试宿主另备 OpenSSH 的 ssh-keygen、Playwright 和无头浏览器。无头浏览器、测试代码和签名测试材料排除在用户清单之外。 |

## 三份文件清单

[总索引](../distribution/file-index.json)逐文件记录相对路径、字节数与 SHA-256。每棵树的摘要覆盖按键排序的子索引 JSON，编码为 UTF-8，缩进两格，末尾一个 LF。只取白名单列出的文件，不能打包整个源码目录。三者都排除试验原型、构建与测试工具、现场配置、台账、凭证、用户资料和第三方二进制。

- [桌面](../distribution/manifests/desktop.json)含工作台、向导、任务页、站点卡与摘要导出，以及现有工作流所需源码。Windows 通道只在这里加载桌面控制端。
- [计算运行时](../distribution/manifests/remote.json)含 Linux 本机与 WSL 接收入口、管理逻辑、共用冻结工作流、PBS 脚本和 `studio_engine` 的受管操作。排除网页、浏览器、桌面向导和站点卡。这里没有允许远端部署的授权。
- [工程快照](../distribution/manifests/snapshot.json)逐项对照 [runtime_files](../runtime_files.py)。本机取 `files`，PBS 再取 `pbs_extra`。两者均包含 `pbs_qstat.py`。PBS 在获准工程内另行生成站点配置和运行脚本并渲染模板。两种工程均从站点单独复制 `resources/isostat`，该复制须有适用授权。工程快照不直接用作发行物。

## 锁、来源与分发决策

[Windows 桌面](../distribution/locks/windows-desktop.json) · [Ubuntu 桌面](../distribution/locks/ubuntu-desktop.json) · [Ubuntu 计算](../distribution/locks/ubuntu-compute.json) · [WSL 计算](../distribution/locks/wsl-compute.json) · [CycloneDX 1.5 候选物料清单](../distribution/sbom.cdx.json)

所有目标均为 x86-64。每行列出候选版本、来源线索、许可依据、依赖、验证方法、分发路径和阻塞原因。`rollback: null` 表示没有已签过的回退制品，不自动换版。首次安装失败就停止，升级失败时保留原已验证版本。待补字段不能用动态版本、在线求解或系统默认软件填补。

[已观察材料](../distribution/observations.json)区分三种证据。已核对归档的大小和摘要写入 `artifact`。本机执行文件、源码树、Python 已安装子树及历史指纹写入 `observed`。Python 子树仅统计 RECORD 中有摘要、存在于相应包目录内的非 pyc 文件，按相对路径、实测大小、格式和 SHA-256 形成汇总摘要。安装后的摘要不能用来验证 wheel 下载。原生 Ubuntu 只有历史版本和部分二进制指纹，传递依赖参考 WSL 的已安装元数据，须在原生平台重验。SBOM 对已测原包使用 hashes，对观测值使用独立属性。候选 SBOM 不证明已经交付这些软件。

| 组件 | 拟用路径 | 放行前核对及受阻能力 |
| --- | --- | --- |
| 自编程序与输入模板 | 随包 | 保留 [LICENSE](../LICENSE) 和 [第三方说明](../LICENSE_NOTICE.md)。复核参数、校准数据来源和本次工作树的完整归档与签名。 |
| Python、底层库和 Python 包 | 经批准的固定来源 | Windows、WSL 的 Conda 原包已逐个核对到本地缓存。仍需核渠道条款、对应 wheel、许可通知和原生库。PyPI 页面只标识候选版本。开发环境中的 pip 等依赖不构成现场解依赖许可。 |
| Playwright 与 Chromium | 经批准的固定来源 | Playwright 1.66.1 对应 Chromium 161.0.8219.4、修订 1260。两端仅见无头 shell。已记驱动 LICENSE、NOTICE、ThirdPartyNotices 和 shell 通知摘要。须另取完整浏览器的来源、原包签名和摘要、第三方通知及系统依赖并实测窗口，当前桌面分发阻塞。 |
| CREST、Open Babel | 仅复用已核验安装 | 核 CREST 的来源、许可和链接库。Open Babel 同时查脚本、实际 ELF、工具版本、数据及 MDL、MOL2、XYZ 插件。wheel 3.1.1.23 与 CLI 3.1.0 分开登记。影响新采样。 |
| Shermo 2.4.1 | 仅本机复用 | [随附条款](../confonmr-resources/notices/Shermo_LICENSE.txt)涉及事先阅读同意、免费组件、修改版出售和论文引用。保留通知及 DOI 10.1016/j.comptc.2021.113249。来源和本次交付条件待核，阻塞精修自动补齐。 |
| Molclus 的 isostat | 仅本机复用 | [随附材料](../confonmr-resources/notices/Molclus_LICENSE.txt)给出引用格式。独立二进制版本、来源、复制入工程及再分发许可均未确认。直接阻塞快筛和两类精修的自动交付。 |
| xTB 6.6.1 | 仅本机复用 | [辅助索引](../distribution/helper-index.json)覆盖参数、许可、对应源码及依赖归档。核 [SOURCES](../confonmr-resources/SOURCES.json)、COPYING、COPYING.LESSER 和 jsonfortran 通知。须另核二进制与源码对应及完整履约条件。影响外部 xTB 配置。 |
| ORCA 与 Open MPI | ORCA 仅合法已有安装或用户获准导入，MPI 仅本机复用 | ORCA 原包、安装文件、专有数据均不得进入制品、镜像、公共 CI 或下载清单。核用户权益、AVX2、配套 MPI 的来源、版本、worker 动态库与真实通信。当前只登记构建要求，无 ORCA 原件。 |

上述决定仅按本地材料限制本轮分发。WSL 静态 ELF 记录保留 DT_NEEDED 及候选库摘要，实际加载链和原生系统库仍须单独验证。禁止据此自动下载、代用户接受条款或启动计算。

## 重建与离线验证

在已审源码根目录用 Python 3.12 和本机 OpenSSH 运行下列命令。第一条只检查。审核源文件、资源及去标识观测记录变化后，才可给第一条加 `--write` 重建索引，再执行检查和测试。

```sh
python -B -X utf8 tests/test_supply_lock.py
python -B -X utf8 -m unittest discover -s tests -p "test_supply*.py" -v
```

[暂存验证器](../tests/test_supply_verify.py)只检查隔离目录。正式入口的受信公钥与固定清单映射为空，不能从下载内容、命令行或环境变量提供。未来放行需经独立审核的公钥、目标、版本、明确列名的制品和可信验证程序。验证器先比对固定清单字节并核 OpenSSH Ed25519 签名，再查完整文件集合、文件类型、硬链接、大小和 SHA-256。它不提取、安装或执行载荷。安装器接入时还需在私有暂存区维持文件身份，防止验证后被替换。

测试在临时目录新建一次性密钥，使用独立命名空间和身份，验证错误密钥、损坏签名、清单篡改、错平台、重放、目录逃逸、同名、文件替换及缺件拒绝。测试成功没有发布效力。
