# AutoConfoNMR V5.0.0-rc2

**简体中文** · [English](README.en.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**用实测谱检验单个结构，或比较多个候选。** 在中英双语 Web Studio 中准备结构、枚举立体异构体、核对原子编号与归属。离线诊断报告汇总构象布居、¹³C 和 ¹H 位移、氢氢耦合常数（JHH）、核奥弗豪泽效应（NOE）距离和电子圆二色谱（ECD）。

|你手上的数据|建议先看|
|---|---|
|只有结构，暂时没有实测谱|先预测谱图和构象布居。补齐实验表与归属后，可用已有计算结果重新比较。|
|一个候选，有实测位移和归属|看 [StereoCheck v0.3](#stereocheck-v03) 的主模型、结论与局部异常，定位需要复查的位点。|
|多个候选，共用一套实测谱|先核对归属和布居覆盖，再对照 [DP4+ 和 STS 排名](#如何复核结果)。逐个候选查看 StereoCheck，避免把相对领先当成结构确证。|

**V5 的主要变化**　核磁屏蔽和氢氢耦合已迁入 ORCA 7。与旧版 Gaussian 16 的 mPW1PW91/6-311+G(d,p) 相比，精确档在 150 个分子的屏蔽基准上节省 40.2% 核时，碳位移平均绝对误差同为 1.459 ppm，氢从 0.100 降到 0.095 ppm。两组使用的核数不同，实际累计墙钟时间有所增加。

[工作台实操](#工作台实操) · [升级内容](#从-v47-到-v5) · [安装](#安装与迁移配置) · [建项](#建立项目) · [提交与续算](#提交比较与收集) · [实验表](#实验数据与原子归属) · [读报告](#如何复核结果) · [单候选复核](#stereocheck-v03) · [构象与权重](#计算流程) · [精度与成本](#与旧版-gaussian-的同口径比较) · [标定方法](#新参数如何拟合) · [参考与许可](#参考与许可)

[计算核心学习指南与两项离线练习](docs/compute-core-guide.zh-CN.md) · [开发验证范围、未验环境和复核人](docs/development-scope.md)

> **选择运行入口**　普通 Web Studio 可以建模、导出和预览报告，不能直接启动计算。受信桌面默认不允许新提交或交付写入，未登记可复用的构象来源。已有 PBS 站点仍可按原流程手工建项和提交。旧工程请保留原 workflow 快照，V4 的 Slurm 和本机命令不适用于本分支。

**历史实算样例**　基线 `ff119142` 的 2-丁醇案例在 VMware 原生 Ubuntu 26.04.1 LTS 和 Windows 11 经 WSL2 Ubuntu 22.04.5 LTS 分别通过三项验收。T41 从结构运行到预测报告。T42 复核报告重发和交付恢复，未重算，WSL 回传中断后仅补传缺件。T44 [复用完整 GFN2 构象集](docs/verified-ensemble.md)直接精修，未重新采样。两端均仅预测，无实验排名。原生 T44 的 56 个加权位移中有一项相差 0.0001 ppm，仅为本例观察。

签收仅覆盖上述版本、样品和环境。轻量检查的 `unverified` 状态仍表示站点未经实算验证。受信源码桌面可选择[真实 PBS 只读检查](docs/pbs-readonly.md)。已单独授权的站点可启用[单候选建项、资源预览与确认提交](docs/pbs-project.md)。[完整向导演练](docs/pbs-wizard.md)继续使用隔离模拟。

## 从工作台到诊断报告

1. **准备候选。** 在工作台输入 SMILES 或导入 MOL / SDF。检查键级、形式电荷和立体化学。枚举时可指定手性中心、桥环联动关系、双键 E/Z 或顺反关系。连接位置不同的候选也可分别导入。
2. **核对编号。** 对照二维标号和三维结构，沿 C↔H 关系检查甲基、非等价甲撑氢和实验峰。可粘贴核磁文本，再逐项核对解析结果。连接方式不同的候选只沿用能确认的对应关系，其余位点分别归属。
3. **选任务。** 根据候选数、柔性、氢键供体和溶剂查看预算建议。只需判断主要构象时先做构象任务。比较相对构型时可加 JHH 和 NOE，有实测 ECD 时再选相应溶剂和激发态数。
4. **导出并计算。** 将整个导出目录复制到集群，按下文建项、预检和提交。启动工作台本身不会提交作业。
5. **读报告。** 先检查入选构象覆盖了多少布居，再比较不同方法的排名，最后点击或对照 2D 标号、3D 构象和逐信号残差，定位造成差异的位点。未配对的理论谱只供预测。

## 工作台实操

以下截图来自本地 Web Studio 的 `V5A_fus` 双档建项示例。两个候选均为 C₁₃H₁₆O₅，连接方式不同。导入规范化的 `fus_01.sdf` 与 `fus_02.sdf` 后，先查看各自的原子编号，再核对可以共享的实验归属。

![工作台中两个连接异构候选及其原子编号](docs/images/fus-candidates-zh.png)

**选择完整任务。** 勾选快速档和精确档，启用 JHH、NOE、模拟核磁谱和 ECD。此例的 ECD 采用氯仿、50 态、两种泛函。右上角可切换界面语言。导出 ZIP 后可在工作台恢复，也可在集群导入建项。

![V5 工作台选择双档核磁、JHH、NOE 和 ECD](docs/images/fus-methods-zh.png)

### 诊断报告实例

`fus_revised` 有 13 条碳和 7 条氢实验信号，最终计分数以归属和过滤记录为准。该样品的 JHH、NOE 与 ECD 只有理论预测。集群验收作业额外计算了备用档，用于核对软件输出。下文的[报告阅读指南](#如何复核结果)列出需要逐项检查的结果。

![本地诊断报告中两个候选的 DP4+ 与 STS 分档结果](docs/images/fus-report-zh.png)

这次 12 核联跑中，三档的 DP4+ 与 STS 均将 **fus_01** 排在首位。fast 和 acc 两档下，fus_01 的 STS 碳位移 MAE 分别为 0.705 和 0.730 ppm，fus_02 为 4.743 和 4.665 ppm。报告将自定义几何与布居标为探索性条件，且 fus_01 的入选构象仅覆盖 96.32% 布居，低于 99% 目标。表中 100.0000% 是候选集内的舍入值。展开各档可检查逐峰残差与原子编号。

## 从 V4.7 到 V5

V4.7 已用 ORCA 7 做优化、频率、单点和 ECD。V5 把剩余的 **GIAO 核磁屏蔽和自旋耦合** 也迁入 ORCA 7.0.0。正常计算与出报告无需 Gaussian、formchk 或旧版 Excel 宏。

|要解决的问题|V4.7 的做法|V5 的做法与影响|
|---|---|---|
|从屏蔽预测位移|Gaussian 16 用 B3LYP/6-31G(d) 或 mPW1PW91/6-311+G(d,p) 做 DP4+，另算 ωB97X-D/6-31G(d) 做 STS|默认算两套 PBE0 屏蔽。**每套屏蔽同时给出 DP4+ 和 STS**，无需为 STS 再跑一套量化任务。|
|判断位移误差有多大|各方法使用原有参照和误差参数|按 ORCA 方法分别重算 TMS 参照、拟合碳氢位移及误差分布。十类碳的预测在数据稀少时跨溶剂共享斜率，保留各溶剂截距。|
|比较氢氢耦合|Gaussian B3LYP/Gen，氢用专门处理的基组，同碳双氢另走 DU4|气相 B3LYP/G 配 pcJ-1，只算费米接触项。统一用实验氢对重新拟合比例系数，报告逐对保留符号及误差。|
|复核结构|工作台、构象筛选、模拟谱、NOE 和双方法 ECD|保留这些功能，按方法追踪位移标度、实验归属、溶剂参数来源和构象覆盖率，可回查到单个原子或氢对。|

**为何不采用 ANN-PRA 和 DP5？** 在本项目此前的试用中，两者都没有稳定改善候选区分。ANN-PRA 缺少针对当前 ORCA 输入特征训练并验证的网络权重。DP5 依赖独立的局部环境误差模型，旧模型在这套计算条件下也未经验证。V5 不运行这两项，也不把它们计入排名。[StereoCheck v0.3](#stereocheck-v03) 输出异常分，不提供 ANN-PRA 或 DP5 概率。

### 两档常规核磁与一个备用档

|用途与配置名|ORCA 7 GIAO 计算级别|选择依据|
|---|---|---|
|快速档 `NMR_fast`|PBE0/pcSseg-1，CPCM|默认。适合多候选初筛，预算有限时可单用。|
|精确档 `NMR_acc`|PBE0/pcSseg-2，CPCM|默认。扩大屏蔽基组，在下方基准中氢位移误差最小。|
|备用档 `NMR_ctrl`|revTPSS/pcSseg-1，CPCM，DEFGRID3|已标定，默认关闭。仅在需要更换泛函做敏感性检查时手动勾选。|

**本项目后续文章的补充 NMR 计算只采用快速档和精确档，未使用备用档。** 常规复现无需开启 `NMR_ctrl`。

三种方法均使用 RIJCOSX、AutoAux、SmartSCF、NoUseSym。每档独立使用自己的参照和统计参数。若两档排序相反，先查主导差异的氢归属、构象权重和溶剂外推，再决定是否补算对照。

## 安装与迁移配置

**V6.2 PBS 试验分支** 在 Linux 登录节点运行 `bash 00_v62.sh`，个人 CLI 建项默认 8 核，可用 `new --cores 16` 选择 16 核。按提示检查程序、复用或导入 OMol、创建首个工程。详见[站点引导与计算范围](docs/V6.2-kernel.zh-CN.md)。在桌面环境管理可检查、导入或按需下载模型。建项工作台选择「远程 PBS」，在第 4 步切换到 V6.2 普通或多氢键模式导出单候选方案。获准的[独立 PBS 向导](docs/pbs-project.md)可导入方案，按站点授权预览资源、建项并单独确认提交。工作台和 PBS 向导默认 8 核，可选 16 核或手动设置。旧登记仅开放 V6.2 的 8 核资源。V5 默认保持原样。

下载受限时，在桌面向导的「下载与离线安装」中查看或调整来源。换机时，可从工作台「设置迁移」单独带走建项参数。详见[换源、迁移与撤销](docs/desktop-preferences.md)。

### 内测桌面安装与回退

此处交付源码。`INTERNAL-TEST` 载体仅供获准的隔离开发，未正式签名，生产试用、软件下载和公开发包关闭。已有内测载体时，先用独立可信记录核对完整文件的 SHA-256。使用源码启动普通建模工作台请看下一节。

| 平台 | 入口与范围 |
| --- | --- |
| [Windows 11 x64](packaging/windows/README.md) | 以当前用户运行 EXE。仅建模无需安装 Python 或启用 WSL。计算另选 WSL2 Ubuntu 22.04 |
| [Ubuntu 22.04 x86-64](packaging/ubuntu/README.md) | 用图形软件管理器打开 deb，再从菜单确认个人安装。开发回放使用同机 WSL2 的隔离目录，原生净机待验 |
| [计算与报告](tests/first-report.md) | 使用合成工具回放快筛、升级与直接精修。真实站点、同样品实测配对和新计算需另行授权 |

[安装与维护](packaging/README.md)默认仅建模。桌面、计算环境、试算、建项、提交和报告交付分别确认。快筛无需 ORCA。[快筛后补精修](docs/verified-ensemble.md)可选原路径下已完成的本机快筛工程 `job.json` 或经核对的完整 GFN2 JSON。精修要求已有许可安装或用户自备的授权 ORCA 原包与配套 MPI。应用不下载或分发 ORCA。

升级前核对在途任务，关闭工作台并保留旧工程、工作流快照和原可信载体。回退时重开旧载体并确认切换，另行复检计算环境和台账。重开当前载体也可修复或预览卸载。净机、新用户、真实重启与断电、第二台设备等条件见[支持与未验范围](docs/development-scope.md)。

### 本机工作台与离线测试

推荐 Python 3.12。以下 Bash 示例获取公开主线。核验开发版本时请使用对应候选源码和随附说明。Windows 可在已激活的 Python 环境中运行相同的 pip 和工作台命令。只做结构编辑和导出时无需安装集群软件。

~~~bash
git clone --branch main --single-branch https://github.com/Zoanthamine/Auto-ConfoNMR.git
cd Auto-ConfoNMR
python3.12 -m venv ../confonmr-env
source ../confonmr-env/bin/activate
python -m pip install -r requirements.txt
python -m pip install scipy
python web_studio.py
~~~

无桌面时可用 `python web_studio.py --no-browser --port 8765`，在同一台机器访问 `http://127.0.0.1:8765`。要先看联合报告，停止工作台或新开终端，在相同环境和源码目录运行下列命令。示例输出目录须尚不存在。

~~~bash
python test_studio_v5.py
python test_gaussian_disabled.py
python test_ecd_v5.py
python test_gaussian_disabled.py --joint ../v5-demo-report
~~~

测试使用模拟量化日志，不提交 PBS。它能检查软件流程和报告，不能验证集群上的量化软件、MPI 或计算精度。

最后一条命令生成的 A/B 联合示例有 45 份不同的附件。两份布居表在概览和明细中各出现一次，因此[浏览器回归](tests/README.md#studio-browser-round-trips)会点击 47 次。其他报告的附件取决于启用的模块和实际数据。

### 按运行环境选择入口

|任务|入口与限制|
|---|---|
|检查依赖与计算参数|用 `python site_doctor.py` 做[环境诊断](docs/site-diagnostics.md)，缺 RDKit 也可运行。默认不启动计算或修改 PBS 配置。[只读计划](docs/effective-plan.md)可查看生效参数和每个候选的资源预算。|
|从工作台确认建项|首次默认仅建模和导出。练习包用专门入口排除示例峰。另用 [studio_setup.py](docs/studio-projects.md) 选择已配置的站点、核对预算和计划、确认创建快照。建项不会提交作业。|
|本地建项或部署 PBS|[本地工程命令](docs/local-project.md)可预览、冻结和复查项目，无需 PBS，也不会启动计算。集群管理员可先按 [PBS 站点验收](docs/pbs-site-check.md)核对配置。|
|Windows 连接 WSL2|受信 Python 客户端可借助 [WSL2 通道](docs/wsl-channel.md)预览并建项。已有私有台账时可[登记作业、断线核对和续传报告](docs/wsl-jobs.md)。Linux 端需另行授权派发。|
|安装桌面与本机工具|[桌面安装包](docs/desktop-package.md)与[本机计算设置](docs/local-setup.md)分开选择。按提示确认系统变更，Windows 如需重启由本人决定。快筛无需 ORCA。[精修](docs/local-refine.md)优先复查已有许可安装，缺少时需自备获准的 Linux ORCA 7.0.0 原包并匹配 Open MPI 4.1.8。|
|查看和管理本机作业|受信宿主按[作业策略](docs/studio-runs.md)核对[个人台账](docs/local-ledger.md)，由 Linux [监管进程](docs/managed-linux.md)。手工启动 `studio_setup.py` 时，查账与安全取消需 `--run-policy`。提交和[重试](docs/candidate-recovery.md)另需 `--allow-submit`，发布与回传另需 `--allow-publish`。本机向导关闭或重载即撤销窗口写权限，已受理作业继续运行。|
|登录 PBS 或演练远程流程|已有站点可在授权登录节点用 `00_new_project.sh` 直接建项，核对后另行提交。[模拟向导](docs/pbs-wizard.md)演练主机与账号核验、优先复用集群工具、按需补齐和按范围回传。安装、受限包传输和结果离站都需站方许可。|
|查看报告附件|普通工作台提供沙箱预览。受信 Python 宿主可另行启动[本机控制实例](docs/studio-control.md)，[登记已发布样品并下载经核验的公开附件](docs/studio-attachments.md)。|

### Linux 计算节点

在登录节点准备以上源码和 Python 环境，复制模板 `cp config/cluster.example.json config/cluster.json`，逐项替换 [config/cluster.example.json](config/cluster.example.json) 中的 `/CHANGE_ME`。

|配置|迁移时检查|
|---|---|
|`python`、`projects_root`、`scratch_root`|指向环境内 Python、项目根目录和临时目录。计算节点应能访问程序和输入，并能写入工作目录。|
|`software.orca`、`software.openmpi`|ORCA 7.0.0 启动包装器和匹配的 OpenMPI 根目录。按许可独立安装 ORCA。|
|`software.crest`、`software.shermo`、`software.obabel`|独立安装的 CREST 3、Shermo、Open Babel 可执行文件。确认计算节点也能找到 xTB。|
|`resource_bundle`、`modules`、`path_prepend`、`ld_library_path_prepend`|核对资源包中的 isostat、执行权限、站点模块、程序和动态库路径。|
|`scheduler`|核对 PBS 队列、墙钟和节点资源。模板为 `pub_cpu`、72 h、单节点，默认每作业 8 核，不写 PBS mem。|

运行 `python cluster_config.py check` 检查基础配置。若登录节点能运行而作业失败，先对比计算节点的路径、模块、MPI 和执行权限。不要把真实集群配置、实验数据或计算日志提交到公共仓库。

## 建立项目

每个候选准备一个保留立体化学和显式氢的三维 SDF，也可用元素列和键连正确的含氢 PDB。用字母开头的文件名作为候选 ID，仅含英文字母、数字、下划线和短横线。候选共用电荷与多重度。以下示例用中性单重态，在源码目录外建立尚不存在的项目目录。

|`--task-preset`|启用的任务|
|---|---|
|`standard_nmr`|快速档和精确档、模拟谱、NOE，适合常规比较|
|`economy_nmr`|仅快速档核磁、模拟谱、NOE，适合初筛|
|`full_nmr`|在常规比较上增加 JHH|
|`full_evidence`|在完整核磁任务上增加 ECD|
|`conformers_only`|只做构象分析。可选自由能精修或用 `--conformer-weight gfn2_energy` 快筛。需加 JHH 或 ECD 时用自由能权重。|

**三种入口任选其一。** 工作台导出要保留 PDB、SDF、实验表与 `studio_export.json` 的相对位置。交互方式准备好 PDB 目录，按提示选择任务和预算。直接建项示例用氯仿测核磁、甲醇测 ECD。

~~~bash
# 方式一，导入完整工作台导出包
bash 00_new_project.sh /path/to/V5_demo --from-export /path/to/export/studio_export.json

# 方式二，交互选择
bash 00_new_project.sh

# 方式三，两个候选联合计算
bash 00_new_project.sh /path/to/V5_demo --inputs /path/A.sdf /path/B.sdf \
  --charge 0 --multiplicity 1 --solvent chloroform --budget-profile rigid \
  --task-preset full_evidence --ecd-solvent methanol --ecd-methods 01,02 --ecd-states 50
~~~

直接建项时可用 `--nmr-methods NMR_fast` 或 `--nmr-methods NMR_acc` 单跑一档。仅在需要备用档时加 `--nmr-methods NMR_fast,NMR_acc,NMR_ctrl`。采样只用 CREST 可加 `--no-openconf`。建项会保存程序快照，尚未排队。核对 `计算方案.md`、`参数预览/`、`project.ini` 和多候选的 `input_hydrogen_alignment.json`。项目目录名用于生成 PBS 作业名，最多 15 个字符，建议在开头区分样品。

## 提交、比较与收集

以下命令在**项目目录**运行。若希望两个候选共用一个 12 核作业，提交前在 `project.ini` 把 `cores` 改为 12，再按下例将两者放进同一批。批内按顺序计算，共享同一份核数配额。默认每批 4 个候选，超过批大小会拆成多个作业。

~~~bash
cd /path/to/V5_demo
python workflow/nmrflow.py check job.json
qstat -u "$USER"
bash 01_submit.sh --batch-size 2
bash 02_status.sh
~~~

全部候选成功后自动生成报告。待原子映射已生成，补齐下节的实验与归属表后，可独立检查和重新比较。

~~~bash
bash 03_compare.sh --check-only
bash 03_compare.sh
bash 04_collect.sh
~~~

|情况|处理方法|
|---|---|
|提交后终端中断|先用 `qstat`、`02_status.sh`、`提交记录.json` 和 `workflow/submissions.tsv` 确认 PBS 是否收单，避免重复提交。|
|中途失败|检查 `运行日志/run_*.log`、阶段日志和[提交回执](docs/pbs-recovery.md)。先核实作业终态并修复原因。相同计算中已受理的候选会被排除，队列清空并不解除保护。保留旧工程，勿删回执重投。|
|初筛后要补精确档|结构、溶剂、采样、优化和权重均不变时，在空闲项目运行 `bash 01_submit.sh --append-methods NMR_acc`。补 JHH 或 ECD 时先修改 `project.ini` 的模块选择，再提交。|
|只改实验归属、NOE 表或导出数量|重跑 `03_compare.sh` 和 `04_collect.sh`，无需重算量化。|
|改结构、溶剂、几何协议或权重方案|新建项目，保留旧快照和回执供复核。不要把新 `job.json` 覆盖到旧项目中。|

## 实验数据与原子归属

在项目根目录编辑 UTF-8 CSV。单样品使用下列文件名。多样品给同组文件加相同后缀，例如 `experiment_S1.csv`、`assignments_S1.csv`、`experiment_j_S1.csv`、`assignments_j_S1.csv`。`signal` 是实验信号的唯一标签，`candidate` 必须匹配候选 ID。

### 核磁位移

`experiment.csv` 示例（ppm）

~~~csv
signal,nucleus,ppm
C1,C,21.4
C2,C,72.8
C3,C,174.2
H1,H,1.23
~~~

如有实验 J 值，可在 `experiment.csv` 添加第 4 列 `j_hz`。仅在 ¹H 行填写以空格分隔的绝对值（Hz），例如 `H1,H,1.23,9.5 6.6`。未分辨时留空。信号级匹配不能确定耦合伙伴，已知氢对时请用下方的 `experiment_j.csv` 和 `assignments_j.csv`。

`assignments.csv` 示例。假设两个候选中同一个甲基的计算编号不同，实验标签仍保持一致。请用自己的映射替换示例编号。

~~~csv
candidate,signal,atoms,hybridization,carbon_type,heavy_atom
A,C1,1,sp3,sp3-CH3,None
A,C2,2,sp3,sp3-CH2/CH/C,None
A,C3,3,sp2,X-C=O,None
A,H1,9;10;11,sp3,,None
B,C1,2,sp3,sp3-CH3,None
B,C2,1,sp3,sp3-CH2/CH/C,None
B,C3,3,sp2,X-C=O,None
B,H1,12;13;14,sp3,,None
~~~

- 在 `过程文件/<候选>/sampling/atom_map.json` 核实 **从 1 开始**的计算原子号，等价原子用分号分隔。无需手工转换成 ORCA 的零基编号。每个候选应覆盖相同实验信号。
- DP4+ 填 `sp2` 或 `sp3`。氢的碳类型留空。无重原子修正填 `None`，需要修正但参数不支持时检查 STS 跳过原因。默认对所有候选同步排除 O–H、N–H 和 S–H，包括螯合酚羟基。接触布居仅供复核。导入旧表时，程序按结构核对 X-C=O 分型和漏标的 C–Cl、C–Br、C–I，改动写入 `sts_topology_audit.csv`。方案 C 没有对应重原子修正时跳过该样品的 STS。
- **CH₂ 合峰时**，保留一个实验信号，在同一行用 `9;10` 这样的编号归属两个氢。工作台往返导入导出时保留各候选自己的映射。合峰无法提供两氢的位移差，不要复制成两个相同的实验值。
- **CH₂ 两峰可分辨时**，分别建行。默认 `shift_rank` 在每个方法内把高位移记作 Ha、低位移记作 Hb，标签本身不能证明空间朝向。有独立归属时选 `strict_assigned` 或用 `locked_ch2_sites` 锁定特定位点，再核对 J 和 NOE 的氢对。
- DP4+ 中每个参与评分的核种至少需 3 条有效信号。示例只有 1 条氢信号，不能据此做氢 DP4+。碳不足时跳过 STS，仍可用充足的氢数据。[StereoCheck](#stereocheck-v03) 对碳、氢信号数另有要求。

### JHH、NOE 和 ECD

|文件|CSV 表头|
|---|---|
|`experiment_j.csv`|`signal,j_hz,mode,bond_count,du4_class`|
|`assignments_j.csv`|`candidate,signal,atoms_a,atoms_b,du4_class`|
|`experiment_noe.csv`|`signal,intensity,is_reference,ref_distance_angstrom`|
|`assignments_noe.csv`|`candidate,signal,atoms_a,atoms_b`|
|`experiment_ecd.csv`|`wavelength_nm,delta_epsilon`|

- **JHH**　已知符号可填 `J1,-12.4,signed,2,`，仅测得大小可填 `J2,7.2,magnitude,3,`。同碳双氢为 2 键，邻位为 3 键。对应归属如 `A,J1,7,8,`。兼容列 `du4_class` 可留空。先做带符号平均，选择 magnitude 时再比较绝对值。
- **NOE**　两端均用映射后的氢编号，例如 `A,N1,9;10;11,8` 表示甲基与 H8。强度取正值，每个样品最多指定一个参考对，参考距离填 Å。无可靠参考时优先看预测距离和相对趋势。
- **ECD**　按波长 nm 和 Δε（L mol⁻¹ cm⁻¹）填两列，保留正负号。缺少实验曲线时只检查理论谱。少于五个有效点或曲线恒定时不报告相关系数。

## 如何复核结果

正式报告需等项目中的所有候选通过核验。读取 `results/latest.json` 中的 `version`，再按 `results/<版本>/manifest.json` 的 `samples[].report` 打开对应样品的 `诊断报告.html`。若任一样品发布失败，先前版本仍保留。只看预测时运行 `bash 03_compare.sh --prediction-only`，本次比较将忽略全部实验资料。详见[发布、复核与补发](docs/report-publication.md)。

要使用报告中的相对下载链接，请保留完整样品目录。工作台中单独选取或拖入 HTML 时，仍可使用页内导出，配套附件不可用。旧版目录预览继续沿用原有附件白名单。

|想确认什么|查看哪里|
|---|---|
|哪些构象进入了平均，去掉了多少布居|`sampling/sampling.json`、`conformers.json`、报告中的能量和布居表，以及 XYZ 构象|
|候选优势来自碳还是氢|`v5_candidates.csv` 与分档 Excel，分别读碳、氢、合计 DP4+ 和 STS 的 Pmean、Prel、MAE、RMSD|
|某个异常位点是屏蔽问题还是归属问题|2D 残差图、3D 构象、`v5_signals.csv`、`assignment_snapshot.csv` 和 `model_numbering.json`。逐列区分原始屏蔽、TMS 位移、全局预测、候选内回归和 STS 预测。|
|能否回查单个构象或氢对|`per_conformer_shielding.csv`、`weighted_shielding.csv`、`weighted_JHH_fast.csv` 以及逐对 JHH 和 NOE 表。模拟 ¹H 谱可用已有 J 生成一级裂分。|
|ECD 的结论是否依赖平移|`ecd_methods.svg`、`ecd_metrics.csv`、`ecd_shift_scan.csv` 和 `ecd_cotton_effects.csv`，对照原始峰、平移后峰和异号提示|
|复现本次比较|保存 `comparison_results.json`、`solvent_provenance.json`、`module_exports/`、实验表、项目快照和计算回执。`信号误差.csv` 的回归残差不能代替外部预测误差。|

更多核查步骤见 [V5 操作说明](docs/V5_ORCA7.md)。

## StereoCheck v0.3

**先看带 ★ 的主模型，再看结论和提示。** 程序用已有屏蔽值和实测位移逐个复核候选，无需额外量化计算。异常分越低，残差整体越小。负分正常，0 没有特殊含义。这个分数不能换算成结构正确率，也不会改变 DP4+ 或 STS 排名。

- **能否打分**　每个参与的方法至少需要 6 条独立 ¹³C 信号、5 条独立 ¹H 信号，以及至少一个可分析的碳立体中心（3 个键以内至少有 3 条信号）。缺少必要数据时查看跳过原因。
- **选哪一行**　只有 `NMR_fast` 或 `NMR_acc` 时看对应单档。两档都有时，实验信号与位移必须一致，以联合模型为主，两条单档结果用于交叉检查。`NMR_ctrl` 不参与。`full` 用于新骨架，`Gxx` 表示留出相应骨架组的模型。
- **怎么看界限**　使用本行模型的低界和高界，按未舍入值分档。不同模型的分数不能直接比较。

|异常分范围|原始分档|建议|
|---|---|---|
|低于低界|残差较低|检查独立证据，低残差本身不能排除其他构型。|
|低界至高界，含两个边界|证据不足|先检查峰归属和构象布居，再对照已归属的 JHH 或 NOE。|
|高于高界|优先复核|从异常最大的立体中心入手，核查邻近碳氢的有符号误差、环内 CH₂ 或偕二甲基的位移分离度。|

**原始分档和最终结论可能不同。** Fast 与 Acc 分档不一致、Fast 布居扰动后的评分区间跨界，或明确指定 `bond_count=3` 且已归属氢对的 ³JHH 绝对误差达到 2.5 Hz 时，原本的“残差较低”会降为“证据不足”。缺少实验 J 不扣分。最大环超过 8 元或可旋转键超过 4 个时，仅展示域外探索分，不分档。

例如，回放上面的 `fus_revised` 数据，联合模型 `G02` 的低界为 −0.2229，高界为 0.2480。`fus_01` 得 −1.0644，残差较低。`fus_02` 得 7.6390，优先复核。这组界限只适用于该模型。

在样品目录的 `module_exports/stereocheck/` 中查看 `stereocheck_summary.csv`、`stereocheck_results.json` 和成功评分候选的 `report_<候选ID>.html`。局部异常分用于确定优先复核的位点，不套用分子的分档界限。含 Fast 时可在 `module_exports/population/summary.json` 核查布居敏感性。

## 计算流程

~~~mermaid
flowchart TD
  A["候选结构与原子编号"] --> B["CREST 3 搜索"]
  A --> C["可选 OpenConf 补充"]
  B --> D["GFN2-xTB 与几何检查、聚类去重"]
  C --> D
  D --> E["按预算选帧 → B97-3c 优化 → 去重"]
  E --> F["溶液单点能筛选 → 频率检查 → Shermo 自由能"]
  F --> G["每个候选的完整构象布居"]
  G --> H["低能构象入选并重新归一化"]
  G --> I["NOE 有效距离"]
  H --> J["核磁屏蔽 → DP4+ 与 STS"]
  H --> K["可选 JHH 与 ECD"]
  I --> L["实验归属、诊断报告与数据导出"]
  J --> L
  K --> L
~~~

### CREST 怎样找构象

**CREST 负责探索构象空间，最终布居来自后面的自由能计算。** 默认使用 CREST 3 的 iMTD-GC 搜索，先用 GFN-FF 和适用的 ALPB 隐式溶剂。可旋转键不超过 4 且重原子不超过 45 时走刚性设置，其他走柔性设置。

|搜索设置|初搜能窗|初搜失败或合格比例低于 20% 时|
|---|---:|---|
|刚性|6 kcal/mol|GFN2-xTB 快速搜索，5 kcal/mol|
|柔性|8 kcal/mol|GFN2-xTB 快速搜索，6 kcal/mol|

超过 200 帧时先用 isostat 预聚类。可选的 OpenConf 默认开启，最多补充 50 帧，独立经过 GFN2-xTB 的 `-mdopt` 处理。检查连接、立体化学与几何合理性后合并去重。保留采样记录和原子映射，防止不同构象的氢编号错位。

**送入 DFT 的预算另设。** 下表是每个候选的初选上限，和 CREST 搜索能窗分开控制。建项时可用 `--cap 6` 将上限改为 6 帧。

|预算|初选能窗 kcal/mol|最多送优化的帧数|
|---|---:|---:|
|极刚性 `ultra_rigid`|4|6|
|刚性 `rigid`（默认）|5|10|
|柔性 `flexible`|5|15|
|高柔性 `very_flexible`|6|25|

### 从优化到谱学权重

1. 默认在气相做 B97-3c 优化，去重后以 **ωB97M-V/def2-TZVP + CPCM（目标溶剂）** 算单点。按单点能顺序做 B97-3c 频率检查，剔除有虚频的结构。以首个通过检查的构象为能量基准，超过 3.5 kcal/mol 的高能构象跳过后续频率计算。
2. Shermo 在 298.15 K 处理热校正和低频振动（`ilowfreq=2`，`intpvib=100`）。单点电子能加热力学校正得到 G。**每个候选内部**按 `wᵢ = exp(−ΔGᵢ/RT) / Σⱼ exp(−ΔGⱼ/RT)` 求布居。不同候选之间不共用分母。
3. 保留最低自由能构象，按布居依次纳入 ΔG ≤ 3 kcal/mol 且布居 ≥ 2% 的其余构象，累计到 99% 即可停止。阈值可能使实际覆盖率低于 99%。NMR、JHH 和 ECD 用入选构象重新归一化的权重，NOE 用完整有效系综。`top_n` 只控制 XYZ 导出。
4. 例如完整布居为 80%、19%、1%，前两帧通过筛选。位移按 80/99 和 19/99 加权，NOE 仍计入第三帧，因为偶尔出现的短距离也可能明显影响结果。

**多羟基和分子内氢键。** 加 `--hbond-profile polyol` 可按不同氢键拓扑补帧，默认在 5 kcal/mol 内安排 15 帧，B97-3c 优化和频率改用 CPCM，仍按 3.5 kcal/mol 单点能窗筛选。几何条件偏离默认标定，建议对照气相方案检查布居与关键位点。

## 与旧版 Gaussian 的同口径比较

项目把氯仿中 150 个分子的实验位移数据集简称为 STX150，另计四甲基硅烷（TMS）参照。采用相同的 B97-3c 几何及清洗后的 1,157 条碳信号、911 条氢信号。下表的 MAE 是全样本线性标度后的平均绝对误差，单位 ppm。时间仅统计这一组屏蔽计算。

|引擎与方法|核数|¹³C MAE|¹H MAE|累计墙钟 min|核时|
|---|---:|---:|---:|---:|---:|
|Gaussian 16 m01 · B3LYP/6-31G(d) PCM|16|1.692|0.120|90.4|24.10|
|Gaussian 16 m02 · mPW1PW91/6-311+G(d,p) PCM|16|1.459|0.100|180.0|47.99|
|ORCA 7 NMR_fast · PBE0/pcSseg-1 CPCM|8|1.480|0.112|110.5|14.73|
|ORCA 7 NMR_acc · PBE0/pcSseg-2 CPCM|8|1.459|0.095|215.1|28.69|
|ORCA 7 NMR_ctrl · revTPSS/pcSseg-1 CPCM|8|1.899|0.107|100.2|13.36|

- **精确档与 m02 比较**，碳 MAE 按三位小数相同，氢 MAE 降低 0.005 ppm，核时节省 40.2%。8 核的累计墙钟多了 35.1 分钟。
- **快速档与 m01 比较**，碳、氢 MAE 分别降低 0.212、0.008 ppm，核时节省 38.9%。与 m02 比较，核时节省 69.3%，碳、氢 MAE 分别增加 0.021、0.012 ppm。
- 这些数字同时受方法、基组、溶剂模型和核数影响。它们只描述该基准，不能等同于全流程加速或结构判对率。旧 m02 缺少可核验的同口径分子留一结果，故不作跨引擎留一优劣判断。

## 新参数如何拟合

用户直接使用[随程序发布的参数](profiles/v5_orca7/v5_registry.json)，无需准备训练集。这里分开回答三个问题——屏蔽怎样换成位移、给定碳环境通常能预测多准、计算出的耦合要缩放多少。下文的分子留一验证每次剔除一个分子的**全部信号**，重新拟合后再预测该分子。

### ¹³C 和 ¹H 位移及 DP4+ 误差分布

四甲基硅烷（TMS）提供零点。用同一计算级别的 TMS 平均屏蔽减去目标核的布居加权屏蔽，得到未标度位移 δᵤ。以氯仿中 150 个已知分子的实测位移为基准，分别拟合碳、氢的 `δᵤ = m × δ实验 + b`。新结构无需实测数据也能用 `(δᵤ − b) / m` 得到全局预测。

|档位|碳 m / b|氢 m / b|分子留一 MAE，碳 / 氢 ppm|
|---|---|---|---|
|NMR_fast|1.052976 / 1.400652|1.087904 / −0.187794|1.484 / 0.113|
|NMR_acc|1.087097 / 1.700719|1.098842 / −0.144017|1.463 / 0.095|
|NMR_ctrl|0.989578 / 3.379153|1.037958 / −0.069915|1.906 / 0.107|

**报告中的 DP4+ 另做候选内回归。** 有实验归属时，程序按候选、核种拟合计算与实验的关系，比较标度前后的误差。全局预测用于检查绝对偏差，候选内回归用于检验这一组归属的一致性。两列数值可以不同。

每档在基准上拟合六组 Student-t 误差分布。¹³C、¹H 各有未标度 sp²、未标度 sp³ 和标度后三组，保存位置、尺度和自由度，标度后位置固定为零。DP4+ 用这些分布衡量各信号误差，按候选间共同可评分的核种合并并归一化。增加或删减候选会改变相对概率。

### 十类碳的位移预测与 STS 评分

[STS 2020](https://doi.org/10.1021/acs.joc.0c01451) 数据集清洗后保留 98 个化合物的 949 条已归属 ¹³C 信号。V5 直接从屏蔽预测 `δ = a × σ + b`，不对待测分子重新拟合。按下表为 `assignments.csv` 选择 `carbon_type`。

|碳环境|表中填写的类型|
|---|---|
|饱和甲基，其他饱和碳|`sp3-CH3`，`sp3-CH2/CH/C`|
|双键或芳香碳，按连接 2、1、0 个氢区分|`sp2-CH2`，`sp2-CH`，`sp2-C`|
|醛酮羰基，酯或酰胺等羰基，羧酸碳|`C=O`，`X-C=O`，`COOH`|
|带氢、不带氢的 sp 碳|`sp-CH`，`sp-C`|

**方案 C 如何处理少见碳环境？** 在某一溶剂中，同类碳至少有 15 条信号、来自至少 6 个分子且屏蔽标准差 ≥ 4 ppm 时，独立做最小二乘拟合。样本不足时，先减去各溶剂内的均值，再跨溶剂拟合同类碳的共同斜率，最后分别恢复截距。这样可以减少少数点决定整条直线的风险。两档常规方法和备用档各自拟合，三种溶剂共保留 90 组参数。

|档位|方案 C 分子留一 MAE / RMSD，ppm|相对方案 A 的 MAE 降幅，ppm|
|---|---|---|
|NMR_fast|1.167 / 1.610|0.149，95% CI 0.075–0.237|
|NMR_acc|1.116 / 1.532|0.132，95% CI 0.074–0.201|
|NMR_ctrl|1.414 / 2.027|未列出|

区间来自按分子配对的 5,000 次 Bootstrap。方案 A 是同一 ORCA 数据上的原 STS 拟合策略。精确档在 CDCl₃、DMSO、CD₃OD 的分子留一 MAE 分别为 1.073、1.213、1.103 ppm。此验证采用固定归属及 298.15 K 下的 B97-3c 电子能布居，实际项目默认采用 Shermo 自由能布居。

每类保存留出预测误差（预测减实验）的正态和 Student-t 参数，评分取后者的双侧概率。`Pmean` 是各信号概率的几何平均，`Prel` 将概率乘积在同档候选之间归一化。**DP4+ 与 STS 使用相同屏蔽，不能相乘当作独立证据。**

[方案 C 参数](profiles/v5_orca7/sts2020_schemeC_profiles.json) · [方案 A 存档](profiles/v5_orca7/sts2020_v2_profiles.json) · [导出脚本](profiles/v5_orca7/export_sts_schemeC_profile.py)。仅重新导出时需自备 S4/S5 表并用 `AUTOCONFONMR_SI_TABLES` 指定目录。

### 非标定溶剂怎样处理

溶液单点和核磁屏蔽仍用目标溶剂的 CPCM。下表只决定后处理用哪组碳参数和 TMS 零点。DP4+ 的碳氢误差分布均来自氯仿。

|实验溶剂|STS 参数|快速档和精确档的 TMS|
|---|---|---|
|氯仿、DMSO、甲醇|各自标定|各自实算|
|二氯甲烷、苯|氯仿|各自实算|
|丙酮、吡啶|DMSO|各自实算|
|THF|氯仿|氯仿代理|
|乙腈、DMF|DMSO|DMSO 代理|
|水|甲醇|甲醇代理|

备用档仅有同档氯仿 TMS。上述八种外推溶剂未独立验证，特别留意交换、离子化和特异氢键。吡啶的 CREST 搜索走气相。可在 `solvent_provenance.json` 核对实际参照。

### 氢氢耦合常数如何标定

`JHH_fast` 使用 **ORCA 7 气相 B3LYP/G，pcJ-1 基组**，启用 TightSCF、DEFGRID3、RIJCOSX 和 AutoAux。只求费米接触项（FC，`ssfc`），没有显式计算其余自旋耦合贡献。

- **对实验拟合。** 在 Bally–Rablen 的 66 个分子、165 个实验氢对上，以计算 FC 为 x、实测 J 为 y，令截距为零，最小二乘斜率 `Σxy / Σx² = 0.91559`。对每个氢对先按构象布居平均带符号的 FC，再算 `J预测 = 0.91559 × ⟨FC⟩`。只标度一次。留一 MAE 为 0.4157 Hz，RMSD 为 0.5984 Hz。原 Gaussian 文献参考留一 MAE 为 0.3673 Hz，这项误差略有增加。
- **为什么选 pcJ-1？** 另在 DU4 的 31 个天然产物构型、8,157 个氢对上比较同一泛函的 pcJ-2 和 pcJ-1。8 核累计用时从 15.243 h 降至 3.374 h，约快 4.52 倍。两套预测的均方根差为 0.0570 Hz，这个数只说明基组间一致性。生产流程不再单独跑 pcJ-2 或按 DU4 分类二次拟合。

### NOE 距离与 ECD 曲线

**NOE** 在每个构象内对两个端点所含氢的所有组合取 `r⁻⁶` 的平均，再按完整布居加权，最后取 −1/6 次幂得到有效距离。甲基使用映射到该甲基的三个氢，非等价甲撑氢分别指定。该静态距离模型不包含完整弛豫动力学。

**ECD** 对闭壳层单重态默认计算 CAM-B3LYP 和 PBE0 两种泛函，均用 ma-def2-TZVP、def2/J、RIJCOSX、SmartSCF 和 SMD。全 TDDFT（`TDA false`）取 50 态，默认甲醇，可独立选择溶剂。用速度规范旋光强度和 0.35 eV 半高全宽展宽，默认 190–400 nm、步长 1 nm。

比较原始谱、用户指定平移谱和 −20 至 +20 nm 探索扫描时，优先检查关键 Cotton 效应的正负号及短波覆盖。扫描按固定实验点计算相关系数，结果不会自动应用。两种泛函给出异号峰时应复核构型和构象，不能自动翻号或仅凭最高相关系数挑选方法。

### 可选的 STS 标度敏感性分析

默认报告沿用方案 C。要复核二次线性回归对候选排序的影响，将下面的第一个路径换成包含 `v5_signals.csv`、`structure_ensembles.json` 的单样品结果目录，第二个路径指定尚不存在的新目录。

```bash
python -B sts_sensitivity.py results/comparison_RUN/SAMPLE sts_review_SAMPLE
```

若候选包含直连重原子取代碳（`Cl`、`Br`、`S`、`sp3-C-OSO2R`），可显式传入独立探索性 ORCA 重原子标定表：

```bash
python -B sts_sensitivity.py results/comparison_RUN/SAMPLE sts_review_SAMPLE --heavy profiles/v5_orca7/sts_heavy_exploratory.json
```

`candidates.csv` 列出 Pmean、Prel、斜率及截距，`signals.csv` 提供原子、误差与对数贡献，`sources.json` 记录输入摘要。`native` 为原生方案 C。`direct`、`offset`、`SC` 使用同一组 761 条标定信号分别重训的误差分布，依次对应直接预测、仅调整截距、调整斜率和截距。少于四条有效碳信号时回退到 native，少于三条时拒绝比较。

探索性重原子表 `sts_heavy_exploratory.json` 覆盖 `NMR_fast`、`NMR_acc`、`NMR_ctrl` 三档与 7 类唯一归属位点（`Br_sp3` 14、`Br_sp2` 8、`S_sp2` 9、`S_sp3` 11、`Cl_sp2` 17、`Cl_sp3` 13、`sp3-C-OSO2R_sp3` 10 个化合物；其中 `Cl_sp2` 覆盖 CD₃OD+CDCl₃+DMSO、`Cl_sp3` 覆盖 CD₃OD+CDCl₃、`Br_sp2` 覆盖 CDCl₃+DMSO，其余 4 类仅覆盖 CDCl₃）。超出训练屏蔽区间或跨溶剂时会在 `flags` 中标注 `extrapolation` / `new_solvent`。上述分支均只用于敏感性分析，默认报告仍沿用原生方案 C；请勿逐样品挑选最高分，也不移植 Gaussian 系数。

RC2 主流程会自动对支持的位点应用探索性屏蔽修正，再按方案 C 直接预测。独立复核脚本需要显式指定 `--heavy`。主报告不会自动选择 offset 或 SC。逐峰表保留原始屏蔽值和修正后的 `STS_HX_sigma_ppm`，候选表的 `STS_review` 给出外推或跳过原因。多重取代、归属与拓扑冲突或不支持的类别会跳过该 STS 比较，DP4+ 独立处理。

## 参考与许可

- 位移、耦合与谱图方法见 [DP4+](https://doi.org/10.1021/acs.joc.5b02396)、[STS](https://doi.org/10.1021/acs.joc.0c01451)、[Bally–Rablen](https://doi.org/10.1021/jo200513q)、[DU4](https://doi.org/10.1021/jo501781b) 和 [ECD 展宽](https://doi.org/10.1007/s11418-013-0768-x)。
- 历史方法与上游资料见 [DP5](https://doi.org/10.1039/d1sc04406k)、[ANN-PRA](https://doi.org/10.1039/c3ob40843d)、[EasyCalcNMR](https://github.com/chemicalchange/EasyCalcNMR_for_OrgSynLab/tree/095dbc16db04b40371edfaa61a03aa581e5c7d93) 和 [参考文献清单](docs/REFERENCES.md)。其中旧版计算命令和工作簿仅供追溯。
- 自编程序、文档和模板采用 [MIT License](LICENSE)。第三方软件、参数和资源按各自许可使用，详见[资源清单](confonmr-resources/README.md)及[第三方许可说明](LICENSE_NOTICE.md)。
