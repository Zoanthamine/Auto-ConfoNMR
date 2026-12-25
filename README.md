# Auto ConfoNMR

> **V4.7.0 说明**：基于 V4.6.0 多调度器架构合入了集群已上线的 **ORCA 7.0.0 TD-DFT ECD 引擎（默认）**、**离线中英双语 Web Studio 与诊断报告**、**NMR/ECD 谱图坐标轴标度与图例优化**及 **GPT-6.3 三轮只读审查修复**。除 NMR 屏蔽与可选 J 耦合仍走 Gaussian 外，其余全部 DFT / TD-DFT 计算（Opt、Freq、SP、ECD）默认走 ORCA 7 并启用 `SmartSCF`，**整体计算速度显著提升约 20%–30%**（实测 59 原子 `B97-3c Opt CPCM(methanol)` 耗时降低约 22.8% / 提速 1.29×）。多调度器（Slurm / Linux Local）部署包仍建议在独立目录验证；原 PBS 生产复现亦可参考 [V4.5.1](https://github.com/Zoanthamine/Auto-ConfoNMR/releases/tag/V4.5.1)。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**V4.7.0（ORCA 7 ECD · 中英双语工作台 · 多调度器与 Linux 本机）** 从三维候选结构出发，利用 `CREST 3` 与 `ORCA` 生成构象集合与自由能布居，结合实测核磁数据输出 DP4+、STS、DP5、ANN-PRA、J 耦合、NOE 和 ECD（默认 ORCA 7 `CAM-B3LYP / PBE0 / ma-def2-TZVP`，50 态，保留 Gaussian 兼容）等证据。Web Studio 与离线 `诊断报告.html` 支持 `EN / 中文` 一键切换，可本机建项与预览报告。柔性多羟基体系可启用 [多氢键方案](docs/POLYOL_V432.md)，自定补充帧预算，先用单点能筛去高能帧，再进入频率和 NMR。

**公开版 V4.5（未含方法 01 自标定修复）** [源码与配套文档](https://github.com/Zoanthamine/Auto-ConfoNMR/tree/V4.5)

- [工作台与诊断报告](#从工作台到诊断报告)
- [计算原理、溶剂与构象选项](#计算流程)
- [安装与集群迁移](#迁移配置)
- [建立项目与任务预设](#建立项目)
- [提交、续算、实验数据格式与结果收集](#提交比较与收集)
- [参考文献与许可](#参考与许可)

**首次迁移强烈建议用 AI 配合 `doctor --json` 辅助配置与排错。** 先核对并脱敏诊断报告，再按 [AI 辅助迁移与排错指南](docs/AI_MIGRATION_DEBUG.md) 中的提示词操作。

## 从工作台到诊断报告

工作台把候选结构、计算原子编号和实验归属放在同一个建项流程中。渲染后可按分子刚柔性、氢键供体、候选数和溶剂查看任务与预算建议。具体启动和导出步骤见 [建立项目](#建立项目)。

所有候选完成后，程序自动生成离线 `诊断报告.html`。报告可查看候选排名、逐信号残差、2D 标号与 3D 构象、J/NOE 对照及模拟谱。模拟 ¹H 谱可使用已有 J 耦合生成一级裂分。实验峰表或归属未齐时，报告先展示已完成的计算结果，如模拟谱，并标出待补项。补齐实验数据后，可用已有产物更新比较。

| 模块 | 机制 |
|---|---|
| ANN-PRA 快速质检 | 单结构筛查，使用方法 04 的气相屏蔽。 |
| DP5 单结构质检 | 独立预设 `dp5_check`，计算方法 02，并用已归属的实验 ¹³C 峰评估单候选的相容性。多候选项目也可逐个独立评分。 [DP5 说明](docs/DP5_SINGLE_PREVIEW.md) |
| 多氢键优化 | 在低能构象之外补齐不同氢键拓扑，使用 CPCM 优化和单点能窗控制后续频率与 NMR 开销。 [多氢键方案](docs/POLYOL_V432.md) |

### V4.5.1 标定与评分

在工作台第 4 步选择 **NMR 后处理标定档**。新项目默认 `b97_3c_stx150`，也可选 `official` 复核。自标定档针对 B97-3c 优化，调整方法 01、02、04 的 DP4+ 参考与未缩放误差分布，以及 04 的 ANN-PRA 自动参考。使用其他优化方案请留意外推风险。DP5 模型保持独立。

默认从 ¹H 拟合、评分与绝对偏差红线中排除可交换氢，保留满足持续邻羰基螯合条件的酚羟基。报告可核对标定档和过滤记录。用 `bash 03_compare.sh --calibration official` 临时切回官方档，无需重新提交量化任务。详见[标定与筛选规则](docs/POSTPROCESS.md)。

## 计算流程

```mermaid
flowchart LR
  accTitle: V4.5 构象与核磁流程
  accDescr: 采样后可以直接导出 GFN2 构象，也可以继续精修布居并计算所选性质。
  input["候选 PDB"] --> search["CREST iMTD-GC 与 OpenConf"]
  search --> gfn2["GFN2 精修、结构校验、聚类"]
  gfn2 --> fast["快速构象与电子能布居"]
  gfn2 --> refine["DFT 优化、单点与频率验真"]
  refine --> weights["Shermo 自由能布居"]
  weights --> properties["NMR、J 或 ECD"]
  properties --> compare["按样品比较和诊断"]
```

- 默认采样做 CREST GFN-FF `iMTD-GC` 搜索。RDKit 依据可旋转键和重原子数选择刚性或柔性档。通过键连和立体筛选的池超出精修上限时先粗聚类，再并入最多 50 帧 OpenConf 候选，做 CREST GFN2 `-mdopt` 和 isostat 聚类。
- `crest_gfn2_quick` 可直接选用，也是默认 GFN-FF 搜索失败或合格率过低时的回退路径。OpenConf 生成或精修失败时仍可用合格的 CREST 池继续。
- 优化和频率默认用气相 ORCA B97-3c。ORCA wB97M-V/def2-TZVP 单点默认用 CPCM，配合 Shermo 热校正计算自由能布居。以首个频率验真通过的极小值为 SP 能窗基准。
- 共用溶剂为氯仿、DMSO、甲醇、丙酮、水、乙腈、苯、THF、二氯甲烷、DMF 和吡啶。建项默认氯仿。吡啶需显式设置 `sampling_solvation = none`。该选择用于 CREST ALPB、ORCA CPCM 单点及 NMR 01–03，方法 04 保持气相。优化默认气相，也可为 ORCA 优化单独启用 CPCM。

| 构象预算 | GFN2 窗口（kcal/mol） | DFT 上限 |
|---|---:|---:|
| `ultra_rigid` 极刚性 | 4.0 | 6 |
| `rigid` 刚性，默认 | 5.0 | 10 |
| `flexible` 柔性 | 5.0 | 15 |
| `very_flexible` 高柔性 | 6.0 | 25 |

Studio 和 CLI 支持自定义 DFT 上限与 GFN2 窗口。DFT 上限 `0` 表示不限。GFN-FF 超帧粗聚类使用固定阈值，`coarse` 和 `fine` 控制后续 GFN2 及 DFT 聚类。计算原理及所用默认值见 [THEORY.md](docs/THEORY.md)。

### 多氢键方案（专项模式）

多氢键方案适用于希望保留多种分子内氢键拓扑的柔性体系。常规路线和专项模式分别使用各自的参数。

| 参数 | 专项模式默认值 |
|---|---|
| 分层构象预算 | 每候选 15 帧，10 帧按低能保留，5 帧补足不同氢键拓扑或骨架构象 |
| GFN2 能量窗 | 5.0 kcal/mol |
| 优化与频率 | ORCA B97-3c／CPCM |
| 单点能 | ORCA ωB97M-V／def2-TZVP／CPCM |
| 热化学与布居 | Shermo qRRHO，298.15 K，低频截断 100 cm⁻¹ |
| 单点能筛选 | 优化并去重后先算单点。以通过频率验真的最低单点能构象为基准，超过 4.5 kcal/mol 的后续构象跳过频率与 NMR |
| 排序稳健性 | 复用已算屏蔽，对比 Gibbs 布居、纯电子能布居及 ΔG 扰动下的候选排序 |

见 [多氢键方案与参数详情](docs/POLYOL_V432.md)。

## 迁移配置

### 跨平台迁移速览

在目标 Linux 环境从下列三条路径中选一条。Windows 可运行 Web Studio 浏览或导出建项文件；Git Bash 不等于 Linux 本机计算。`config/cluster.json` 仅保存在本站，不提交 Git。

| 运行环境 | 创建候选配置 | 继续阅读 |
|---|---|---|
| PBS / OpenPBS / PBS Pro / Torque | 从 [PBS 示例](config/cluster.example.json) 复制 | [跨机迁移](docs/MIGRATION.md) |
| Slurm | 从 [Slurm 示例](config/cluster.slurm.example.json) 复制 | [Slurm 指南](docs/SLURM_GUIDE.md) |
| Linux 单机 / WSL2 / Linux 容器 | `python cluster_config.py init-local` 或从 [Local 示例](config/cluster.local.example.json) 复制 | [Linux 本机指南](docs/LOCAL_LINUX.md) |

按后端分发时，可直接阅读 [PBS 部署版](deploy/pbs/README.md)、[Slurm 部署版](deploy/slurm/README.md) 或 [Linux Local 部署版](deploy/local/README.md)。三版共用运行核心，分别提供首选站点模板和操作入口；解包不会激活站点配置或切换已有项目。

通用运行包保留上述三份指南；构建工具只随源码提供。维护者从干净 Git 检出运行 `python tools/build_deployments.py <同版本通用运行包> <新输出目录>`，建议把输出放在检出目录之外。部署版清单分别记录通用包的 `base_runtime_commit` 与提供文档的 `deployment_commit`，并原样保留通用包清单为 `BASE_RUNTIME_MANIFEST.json`；其中被替换文档的哈希对应通用包原文，部署版文档的哈希以部署版清单为准。构建不会覆盖已有部署目录，也不会包含真实站点配置。

复制模板时以 `config/cluster.json` 为目标，替换 `CHANGE_ME`；`init-local` 也只生成候选配置。按 [迁移手册](docs/MIGRATION.md) 安装后端和依赖，运行 `python cluster_config.py check` 与 `python cluster_config.py doctor --json`，再用小项目验证目标环境。`lsf` / `sge` / `custom` 是已实现的 [站点模板适配器](config/README.md#扩展调度器)，目前仅有 Mock 验证，不是已认证的集群部署。

### 安装与历史版本

从已取得的当前源码或解包目录创建环境；以下 Studio 命令不会运行量化任务：

```sh
conda env create -f environment.yml
conda activate confonmr_v4
python web_studio.py
```

新项目的 `software` 映射需要七项：`g16`、`formchk`、`orca`、`openmpi`、`crest`、`shermo`、`obabel`。另需 Python 环境、所选调度或本机运行工具与资源包内的 isostat。NMR 项目还需 DP4+ 和 STS 工作簿。推荐使用独立安装的 CREST 3.0.2，随包保留的 CREST 2.12 用于历史复现。详见 [配置字段](config/README.md)。

如需启用 DP5，还需配置独立校验的 `qml` 后端与官方统计资源。见 [DP5 配置文档](docs/DP5_SINGLE_PREVIEW.md)。

获取主力版源码可用 `git clone --branch V4.5.1 --single-branch https://github.com/Zoanthamine/Auto-ConfoNMR.git`。V4.6.0 的三个试用包共用计算核心，区别是首选配置与部署指南。旧项目继续使用建项时冻结的 `workflow/`，不会随程序目录升级而自动换后端。历次版本记录见 [CHANGELOG.md](CHANGELOG.md)。

## 建立项目

每个候选准备一个含氢三维 PDB，保留元素列和正确键连，并确认电荷与立体构型。候选 ID 使用字母、数字、下划线或短横线。所有候选共用一个总电荷和多重度。

- **Web Studio**：在含 RDKit 的环境运行 `python web_studio.py`，在本机检查 SMILES/MOL/SDF、设置手性/桥头联动翻转与双键顺反（E/Z）枚举、混编区域异构体并展开带编号 2D `C ↔ H` 映射表，还能直接解析论文核磁文本并预览离线诊断报告。支持直接建项，或导出 PDB、SDF、实验表与 `studio_export.json`。
- **交互建项**：在已配置的程序目录运行 `bash 00_new_project.sh`。输入项目名和结构目录，再选择任务预设及预算。
- **导入 Studio 配置**：将导出目录完整复制到目标操作环境，运行 `bash 00_new_project.sh /path/to/new_project --from-export /path/to/export/studio_export.json`。新项目路径应尚未存在。

| 任务预设 | 计算内容 | 适用场景 |
|---|---|---|
| `standard_nmr`（默认主力） | 02 DP4+、03 STS、04 + ANN-PRA、模拟谱、NOE | 日常精准核磁鉴定的双主裁判 + ANN-PRA 判别 |
| `economy_nmr` | 01 DP4+、03 STS、模拟谱、NOE | 经济快速初筛 |
| `full_nmr` | 01–04、ANN-PRA、DP5、J 耦合、模拟谱、NOE | 全套 1D 核磁与耦合差异核验 |
| `full_evidence` | 01–04、ANN-PRA、DP5、J 耦合、ECD、模拟谱、NOE | 需要多个显著证据分支的立体化学比较 |
| `ann_check` | 04 气相 + ANN-PRA、模拟谱、NOE | 单候选快速结构相容性体检 |
| `dp5_check` | 02 + DP5、模拟谱、NOE | 独立的单结构 DP5 质检，方法 02 成本较高 |
| `conformers_only` | 快速 GFN2 或 DFT 精修构象（可自定义加挂 J/ECD/NOE） | 纯构象搜寻与自由能权重导出 |

建项后核对 `project.ini`、`计算方案.md` 和 `参数预览/`。同底座项目（结构、溶剂、采样、优化与自由能权重不变）后续可直接编辑 `project.ini` **无损追加** `01`/J/ECD 等缺失模块并重跑 `bash 01_submit.sh` 复用已有构象与旧核磁结果；若需更换底座或溶剂，请新建项目。实验表、NOE 表与导出数量可在计算完成后随时更新并重跑 `03_compare.sh`。

## 提交、比较与收集

在项目目录使用四个入口。向固定程序提供的文本配置与实验 CSV 使用 UTF-8。

| 入口 | 用途 |
|---|---|
| `bash 01_submit.sh` | 核对队列、配置和输入并提交。候选较多时拆批，续提时只提交待完成候选。 |
| `bash 01_submit.sh --foreground` | 仅 `local`；在当前终端等待并显示输出，多批按顺序执行。 |
| `bash 02_status.sh` | 更新计算总览和实时进度，可查看当前阶段和独立软件日志。 |
| `bash 03_compare.sh --check-only` | 检查位移表和归属，适用于已有原子映射或构象记录的项目。 |
| `bash 03_compare.sh` | 使用已完成的计算按样品比较或重导出。 |
| `bash 04_collect.sh` | 汇总模块结果、各样品比较和历史批次。 |

### 补算与重跑后处理

进入已有项目目录，若 DFT 构象与方法 01 已完成，可用 `bash 01_submit.sh --append-methods 02` 追加 02，复用已核验的构象、布居和方法 01。需要补算 02 并启用 DP5 时，加 `--dp5`。旧版冻结脚本可通过 `project.ini` 的 `[模块]` 把 `nmr_methods` 改成 `01,02`，再运行该项目的 `01_submit.sh`。

若所需方法已有结果，只须补充或修改实验表、归属或报告选项，再运行 `bash 03_compare.sh`。方法 02 已完成时，`bash 03_compare.sh --dp5` 可为本次比较启用 DP5。结构、溶剂、优化和布居模型须与已有记录一致。

各后端的计算总日志位于 `运行日志/run_*.log`；Local 的排队和启动日志另见 `.local_jobs/`。Gaussian 和 ORCA 原始输入输出位于 `过程文件/<候选>/conformers/`，采样记录位于对应的 `sampling/`。每份实验报告位于 `results/comparison_<时间>/<样品>/`，包含输入快照、比较工作簿、逐信号残差和离线 `诊断报告.html`。历史操作步骤见 [V4.5.1 简明操作手册](docs/QUICKSTART_V2.md)。取消当前项目已登记的作业可运行 `python workflow/project_console.py cancel . --job-id '<ID>'`，再查最终状态；遇到提交回执不明先按 [迁移手册](docs/MIGRATION.md#提交状态不明时)核对，不直接重提。

### NMR 实验数据

单样品使用 `experiment.csv` 与 `assignments.csv`，多样品用 `experiment_样品.csv` 和对应的 `assignments_样品.csv`。未提供个别样品归属时，程序可以采用共用归属表。启用 `--auto-assign` 可按实验位移与计算屏蔽自动匹配，结果需要复核。

| 表 | 表头 |
|---|---|
| 位移 | `signal,nucleus,ppm` |
| 归属 | `candidate,signal,atoms,hybridization,carbon_type,heavy_atom` |

归属表使用各候选的 1-based 计算原子号，等价原子以分号分隔。通过 `sampling/atom_map.json` 或 Studio 的 C↔H 标号核对。DP4+ 的杂化填 `sp2` 或 `sp3`。STS 碳类型包括 `sp3-CH3`、`sp3-CH2/CH/C`、`sp2-CH2`、`sp2-CH`、`sp2-C`、`C=O`、`X-C=O`、`COOH`、`sp-CH`、`sp-C`。重原子修正用校准表支持的组合，未修正填 `None`。

未锁定的 CH₂ 双氢按位移在同一个碳下配对，较高位移记为 `Cn-Ha`，较低记为 `Cn-Hb`。位移、J 耦合和 NOE 使用同一套模型标签。有独立证据的位点可锁定归属。

| 方法 | 默认 GIAO 屏蔽和统计 |
|---|---|
| 01 | B3LYP/6-31G(d)，DP4+ |
| 02 | mPW1PW91/6-311+G(d,p)，DP4+（后处理可启用 DP5） |
| 03 | wB97X-D/6-31G(d)，STS，仅 ¹³C |
| 04，随 ANN-PRA 开启 | 气相 mPW1PW91/6-31G(d)，ANN-PRA 与 DP4+ |

前三套默认 IEFPCM + G09Defaults。可用 DP4+ 核种需至少三条信号。¹³C 不足三条时 STS 显示跳过，¹H 数据充足时仍可做 ¹H DP4+。单候选输出可用误差，以及按配置启用的 ANN-PRA 和 DP5 检查。DP4+ 和 STS 的相对概率需要两个及以上候选。实验数据可在计算完成后补齐，已算方法 04 时可用 `bash 03_compare.sh --annpra-only`。详见 [后期比较说明](docs/POSTPROCESS.md)。

### J 耦合与 ECD

| 文件 | 表头 |
|---|---|
| `experiment_j.csv` | `signal,j_hz,mode,bond_count,du4_class` |
| `assignments_j.csv` | `candidate,signal,atoms_a,atoms_b,du4_class` |
| `experiment_ecd.csv` | `wavelength_nm,delta_epsilon` |

J 的 `mode` 为 `signed` 或 `magnitude`。同碳 CH₂ 填 `bond_count=2`，由 DU4 专用 FC 计算。其余项用 Bally–Rablen 的 `0.9155 × FC`。可在任一 J 表填写可选的 `du4_class`，兼容列名 `class`，候选归属表优先。留空采用结构建议，通用 `sp3_general` 等需要复核的建议会标记。比较结果分别写入 `J_comparison_bally.csv`、`DU4_comparison.csv`，`J_summary_metrics.json` 按方法统计信号数、MAE 和 RMSE。`CH2_scaling_worksheet.csv` 保留全部公式和实际使用的类。`legacy_dj` 用于没有新方法布局的历史快照。

ECD 默认用 SMD 甲醇、30 态，按独立配置输出跃迁、加权曲线和候选叠加图。实验可选，曲线单位为 nm 与 L mol⁻¹ cm⁻¹。J 与 ECD 使用其各自配置的实验表，位移样品报告保存该批次的模块摘要。

## 参考与许可

- 候选统计和谱学方法：[DP4+](https://doi.org/10.1021/acs.joc.5b02396)、[STS](https://doi.org/10.1021/acs.joc.0c01451)、[Bally–Rablen](https://doi.org/10.1021/jo200513q)、[DU4](https://doi.org/10.1021/jo501781b)、[ECD 展宽](https://doi.org/10.1007/s11418-013-0768-x)。
- 单候选结构质检方法见 Howarth 与 Goodman 的 [DP5 原始论文](https://doi.org/10.1039/d1sc04406k)和 Sarotti 的 [ANN-PRA 原始论文](https://doi.org/10.1039/c3ob40843d)。
- 校准与上游工作簿：[EasyCalcNMR](https://github.com/chemicalchange/EasyCalcNMR_for_OrgSynLab/tree/095dbc16db04b40371edfaa61a03aa581e5c7d93)。更多参考见 [REFERENCES.md](docs/REFERENCES.md)。
- 自编程序、文档和模板采用 [MIT License](LICENSE)。随附第三方程序、参数和工作簿的来源见 [资源清单](confonmr-resources/README.md)和 [LICENSE_NOTICE.md](LICENSE_NOTICE.md)。旧版流程和实算记录保留在 [历史验证](docs/VALIDATION_V2.md)。

原 V4.2 首页和旧版配置可在 [历史 README](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/f91e9f8cd6d262585e43a2e691b2e22fb3f98fc4/README.md) 查看。
