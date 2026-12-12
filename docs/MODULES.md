# V4.2 模块与任务组合

## 构象底座与任务预设

常规底座用 CREST 3 的 GFN-FF iMTD-GC 搜索，经结构过滤和粗聚类后，用 GFN2-xTB 精修。也可选纯 GFN2 iMTD-GC 快筛。OpenConf 默认补充最多 50 帧，独立完成同条件 GFN2 精修后再并池。`sampling.json` 记录每个保留簇的来源和参与帧。采样可共享 ALPB 溶剂或使用气相。

精修模式默认做气相 ORCA B97-3c 优化和正频率筛选，再用 ORCA wB97M-V/def2-TZVP 单点能与 Shermo 热校正计算布居。优化可选 ORCA r2SCAN 系列或 Gaussian。ORCA 单点默认使用共用溶剂的 CPCM。详见 [溶剂设置](SOLVENTS.md)。

| 任务预设 | NMR 分支 | 附加计算 |
|---|---|---|
| `ann_check` | 04 气相 | ANN-PRA 单结构质检 |
| `economy_nmr` | 01 DP4+、03 STS | 经济初筛 |
| `standard_nmr` | 02 DP4+、03 STS、04 气相 | 精准主力（双主裁判 + ANN-PRA） |
| `full_nmr` | 01、02、03、04 | ANN-PRA、Bally–Rablen / DU4 J 耦合 |
| `full_evidence` | 01–04 | ANN-PRA、Bally–Rablen / DU4 J 耦合、TDDFT ECD |
| `conformers_only` | 无 | 精修构象底座，可自定义加挂 J 或 ECD |

`custom` 可逐项选择。`conformer_weight = gfn2_energy` 只导出 GFN2 电子能估算布居，适合快速构象筛选。直接输入多构象 XYZ 会跳过搜索。该模式须在 `job.json` 声明 `input_energy_model: "gfn2"`，并在各帧注释提供 Hartree 能量。若有同名 SDF，可为 XYZ 提供带键级和形式电荷的参考图。

`project.ini` 的 `[模块]` 控制实际计算。项目完成后，如果结构、采样、优化、布居等底座设置一致，可以新增 NMR 方法、ANN-PRA、J、ECD 或兼容的 ECD 泛函。重新执行 `01_submit.sh` 会复用已有构象、布居和性质结果，并新增缺失的性质计算。底座条件变更需新建项目。`[模块后处理]` 管理实验配对、图谱参数和导出数目，修改这些选项后用 `03_compare.sh` 刷新结果。

`top_n` 只控制展示多少个构象。送 DFT 的上限由预算档位或 `max_conformers` 控制。`populations.csv` 同时保留全集布居、子集归一比例和累计覆盖率。GFN2 快速布居仅反映电子能。精修布居覆盖当前通过频率检查的 DFT 子集。

## J 耦合与实验归属

| 分支 | 计算级别 | 比对与输出 |
|---|---|---|
| Bally–Rablen H–H | `08_coupling_fc.gjf` 的 B3LYP/Gen，H-only `u+1s` | 带符号的 FC 乘 0.9155，导出理论矩阵和实验误差 |
| DU4 同碳 CH₂ | `08_coupling_du4.gjf` 的 B3LYP/Gen，C 4-31G、O 6-31G、H 8s1p | 按 CH₂ 环境选择独立标度，导出候选分类和实验误差 |

Bally 和 DU4 分别计算、加权并比较。使用当前优化几何和 Shermo 布居时请核对文献校准的适用性。DU4 环境选项包括 `sp3_general`、`sp3_adjacent_sp2`、`sp2` 和外推的 `small_ring`。理论筛查见 `CH2_scaling_worksheet.csv`。新项目工作簿为 `coupling_bally_du4.xlsx`。历史 `legacy_dj` 布局才导出 `dJ_DP4_tables.xlsx`。

`experiment_j.csv` 的列为 `signal,j_hz,mode,bond_count`。`signed` 比较有符号的 J，`magnitude` 在完成带符号的构象加权后比较绝对值。`assignments_j.csv` 的列为 `candidate,signal,atoms_a,atoms_b,du4_class`。原子编号以 `atom_map.json` 的 `calculation_atom` 为准，等价氢用分号连接。同碳 `2J` 填对应 DU4 类别，常规比较用 `3J`。计算矩阵、Bally 误差、DU4 误差分别保存。模拟谱只采用 Bally–Rablen 的常规 H–H 耦合，同碳 CH₂ 留在 DU4 表中。

## ECD

| ECD 编号 | TDDFT 方法 | 默认溶剂与激发态 |
|---|---|---|
| 01 | PBE0/TZVP | SMD 甲醇，30 态 |
| 02 | CAM-B3LYP/6-311G* | 同上 |
| 03 | B3LYP/6-311G* | 同上 |

ECD 仅支持闭壳层单重态。`ecd_methods = 02` 可做单泛函快筛。默认用速度规范与 0.5 eV 的高斯半高全宽，逐构象展宽后按布居加权。实验 CSV 列为 `wavelength_nm,delta_epsilon`，Δε 单位为 L mol⁻¹ cm⁻¹。若仪器记录 mdeg，须先用浓度与光程换算。每个候选与方法输出 `transitions.csv`、`curves.csv` 和 PNG/SVG，显示修正与原始曲线分别保存。完整绘图依赖见 `requirements-ecd.txt`。

## 单样品与多样品配对

单样品仍可用项目根的 `experiment_j.csv`、`assignments_j.csv` 和 `experiment_ecd.csv`，或用 `[模块后处理]` 的 `j_experiment`、`j_assignments`、`ecd_experiment` 指定默认文件。

多样品按名称寻找 `experiment_j_<样品>.csv` 和 `assignments_j_<样品>.csv`、`experiment_ecd_<样品>.csv`。可在 `[模块后处理]` 或 `[对比]` 设置 `j_experiment_<样品>`、`j_assignments_<样品>`、`ecd_experiment_<样品>`。确需共用时显式设置 `shared_j_experiment = true` 或 `shared_ecd_experiment = true`，并指定对应的项目级文件。J 的实验表与归属表成对使用。

每次比较把参与计算的实验表与哈希写入 `results/comparison_<时间>/_inputs_<样品>/`，样品的理论与比较输出位于 `<样品>/module_exports/`。缺少本样品配对时，J/ECD/模拟谱显示 `unpaired_for_sample` 并保留理论结果。报告区分已配对实验、仅理论计算与多样品未配对实验。

## ANN-PRA 判读（`ann_pra`）

原文：Zanardi, Sarotti, *Org. Biomol. Chem.* 2013, 11, 4847（[10.1039/c3ob40843d](https://doi.org/10.1039/c3ob40843d)）；第二代：*J. Org. Chem.* 2015, 80, 9371（[10.1021/acs.joc.5b01663](https://doi.org/10.1021/acs.joc.5b01663)）。

先明确它**不是**什么：ANN-PRA 的网络输入不是逐核 Δδ，输出也不是概率。它吃的是 18 个描述符——**9 个误差统计量，做两遍**（先对 MSTD 多标准，再对 TMS）：`MAE, s, MaxErr, R², m, b, CMAE, Cs, CMaxErr`；输出是 2 节点 `correct / incorrect`，各自经 `(tanh(z)+1)/2` 映射（两节点独立，**没有 softmax**），比较大小得结论。所以它回答"这个候选与实验谱相容吗"，候选之间排序仍归 DP4+/STS。

### 描述符怎么算

1. 计算位移：`δ_TMS = σ_TMS − σ`；`δ_MSTD = σ_ref − σ + δ_ref`，sp² 碳用苯（`σ_ref = 73.93158`、`δ_ref = 128.37`），sp³ 碳用甲醇（`144.3507`、`50.41`）。三套常数取自发布的 HF 神经网络。
2. 配对：实测 δ 降序、计算 δ 降序，按名次配对，**不做原子映射**（与计算器里 `LARGE`/`SMALL` 两列同一逻辑）。
3. 统计：`BC = |δcalc − δexp|` 给 MAE / 样本标准差 s / MaxErr；`R²` 为两者 Pearson 平方；`m, b` 为 δcalc 对 δexp 的最小二乘；再把 δcalc 反解回实验尺度 `(δcalc − b)/m` 得到 CMAE / Cs / CMaxErr。
4. 归一化 `2(x−min)/(max−min)−1`，min/max 逐描述符硬编码在该网络的参数里。

### 权重从哪来

权重不再"拿不到"：它们以 Excel 计算器的形式公开在 `chemicalchange/EasyCalcNMR_for_OrgSynLab` 仓库（`ANN_PRA_13/tool/ANN_PRA_13_calculator.xls` 的 `ANN-MM-18` / `ANN-AM1-18` / `ANN-HF-18` 三张表，sheet 名与 2013 ESI 目录一致）。本仓库把它们解码成

- `resources/annpra_13_hf_18.json`（默认）：HF/3-21G 几何级别的网络，20×18 隐层 → 2 输出；
- `resources/annpra_13_am1_18.json`、`resources/annpra_13_mm_18.json`：AM1、分子力场几何级别的同名网络；
- `tools/build_annpra_network.py`：从计算器 dump 重建上述文件，逐个数字可回溯到工作表单元格。三套权重、偏置、参考屏蔽、归一化常数各不相同，**不能混用**。

三个网络的差别只在**几何级别**，GIAO 级别都是 mPW1PW91/6-31G(d) 气相。本流程的几何是 DFT 优化的，没有哪套能严格对上；默认取 `hf`（最接近"波函数级别几何"），代价是网络自带的参考屏蔽（TMS 194.763 / 苯 73.93158 / 甲醇 144.3507）与本流程几何级别不一致，这部分系统偏差会留在描述符里，协议中照实记录，不做修正。

### 配置与级别

- `annpra_network` 默认 `annpra_13_hf_18.json`：先找项目目录，找不到回落到 `resources/`，所以开箱即用；换成自己的网络时放进项目目录即可。
- `annpra_method` 默认 **02（mPW1PW91/6-311+G(d,p)+IEFPCM）**：三套方案里只有它的泛函与训练级别一致，基组与溶剂仍不同，`level_status` 报 `functional_matches_original_2013,second_2015_basis_differs`；01/03 为 `level_not_reported`。这条路径是外推。
- `annpra_level = training`（**默认**）是"按训练级别跑"：用第4套核磁（方法 04，随 `ann_pra` 一起算）的屏蔽常数，`level_status` 报 `level_matches_original_2013`，协议里 `shielding_source` 记为 method 04。`nmr` 是退路：不消费第4套、改用 `annpra_method` 那套已算屏蔽（属外推），此时第4套照样会算、只作用在 DP4+ 的第 4 组分支上。
- `annpra_requires_network = true` 时缺网络直接报错；默认 `false` 只警告。`annpra_standards`（默认 `annpra_standards.json`）提供自算甲醇/苯参考屏蔽，缺失时用网络自带的发表常数，绝不代入编造数值。
- 2015 版网络（`ANN_PRA_15_calculator.xlsm`：36→10→2 TMSvac、36→20→2 MSTDsol、72→20→2 mix，多出 ¹H 与 HSQC 描述符）已解码但不内置：该副本的 mix 网络有 6 个隐层节点输入为空、权重为 0（等效 14 个），需以官方 ESI 复核后再启用。

### 输出

`module_exports/ann_pra/`：`annpra_shifts.csv`（逐信号屏蔽、实验位移、分支参考位移与网络参考位移）、`annpra_descriptors.csv`（18 个描述符）、`annpra_summary.csv`（两类原始节点值、0–1映射分数、`annpra_classification`与描述符超范围提示）、`annpra_protocol.json`（实际屏蔽分支、参考常数、输入及网络哈希）。两类分数彼此独立，不作为结构正确概率。

只提供一个候选也可判读ANN-PRA，此时DP4+/STS导出原始输入和描述误差，不生成相对概率。没有实验表时保存 `annpra_status.json` 的 `awaiting_experimental_data` 状态；补齐表格后运行03即可。多样品分别输出到 `results/comparison_<时间>/<样品>/module_exports/`，04收集时同时保留输入快照和模块结果。

## 模拟核磁谱图（`spectra`）

不加算任何量化：用各分支加权屏蔽换算的 δ 与 Bally–Rablen 的 H–H J，搭一阶多重峰（Pascal 强度），Lorentzian 线型，直接手写 SVG，所以**不需要 matplotlib**。

**默认开启，且每个计算级别各一套图**：`spectra` 默认 `true`（仅 `base = nmr` 时生效，conformers-only 项目自动关闭），`spectrum_method` 默认 `all`——`01`/`02`/`03` 各出自己那套 ¹H/¹³C 图，方便按级别对比；打开 `ann_pra` 时方法 04也在这里多出一套。也可以写成 `01` 或 `01,03` 只画指定分支。

- 输出：`附加模块/spectra/` 下逐候选逐分支 `<候选>_<分支>_1H_simulated.svg`、`<候选>_<分支>_13C_simulated.svg`（如 `candidate_A_02_1H_simulated.svg`）、每分支每核素的 `<分支>_<核素>_comparison.svg`，以及 `spectrum_peaks.csv`（带 `method` 列的峰位/相对强度/归属信号）与 `spectrum_protocol.json`（逐分支记录参考、实际画线宽度、跳过的分支）。
- 分支能力不同：DP4+ 分支（`01`/`02`）自带 C/H 的 TMS 参考，δ 直接相减，¹H 与 ¹³C 都画；STS 分支（`03`）是**只有 ¹³C 的分段标度**，δ = a·σ + b 需要每个碳的 `carbon_type`，取自 `assignments.csv` 的同一套分类。所以 `03` 只出 ¹³C 一张图，且没有归属表时无法分类：`all` 模式下跳过并在协议 `skipped` 里记明原因；若用户显式点名该分支（`spectrum_method = 03`）则直接报错，不静默出图。
- 有配对实验表时可额外绘制对应的一阶实验示意谱。多样品缺少 J 配对时仅保留理论谱。
- 参数：`spectrum_method`（默认 `all`）、`spectrum_field_mhz`（默认 600，用于把 Hz 换算成 ppm）、`spectrum_linewidth_hz`（默认 1.0）、`spectrum_j_cutoff_hz`（默认 0.3，小于此的耦合忽略）。
- 外部 ANMR/autohnmr 谱：`anmr_files` 收 `anmr -plain` 写出的 `anmr.dat`（两列 `ppm, intensity` 的采样谱，不是峰表；autohnmr 就是用这些点喂 nmrplot.py）。本模块读迹线、抽局部极大峰（`anmr_peak_threshold` 相对强度门槛、`anmr_peak_separation_ppm` 最小峰间距），画成 `<文件名>_anmr.svg`，同名核素时与本流程的迹线**同轴叠加**，便于比较两条预测；外部文件的计算级别不做校验，协议里只记录路径与点数。`anmr_files` 支持逗号分隔、相对配置目录、`.dat/.txt/.csv/.out`。
- 画线宽度：按配置的物理FWHM计算，不再按像素放大。自适应采样保留峰中心和半高附近的点，全谱显示太密时应放大局部查看。`spectrum_field_mhz` 填仪器的¹H频率；¹³C用TMS标尺的频率比换算实际MHz。
- 等价氢：归属表中同一信号的氢按组平均位移和外部耦合，不画组内相互裂分；没有归属表时仅自动合并位移和外部J完全相同的氢。相同位置的谱线合并，复杂度超预算时给出明确错误。潜在强耦合（Δν/|J| < 10）写入协议，不伪装成精确自旋模拟。未启用J时图上注明只显示位移。
- 局限：一阶近似在 Δν/J 不够大时偏差明显；没有考虑弛豫、二阶效应、溶剂与温度展宽，也没有做实验谱的峰形拟合；13C 默认不含弛豫差异与 NOE。这些量级只能用来看"算出来的谱长什么样"，不能当作实测谱的证据。

## 第四套核磁 · 气相 GIAO mPW1PW91/6-31G(d)（随 `ann_pra` 算）

为什么单列一套：ANN-PRA 的 18 个描述符吃的是**屏蔽常数**，而三套 DP4+/STS 方案里没有一套的 GIAO 级别与训练级别一致（02 只对上泛函，基组与溶剂都不同）。级别差不是整体平移——同一个分子上，6-31G(d) → 6-311+G(d,p) 让 sp²/羰基碳的 δ 平均抬高约 10.9 ppm，sp³ 碳只动 0.1 ppm；网络没有"级别"这个输入，它会把这套偏移当成结构不合。所以要么承认外推，要么真按训练级别再算一遍。

- **没有独立开关**：`ann_pra = true` 就同时算这套核磁；ini 里再写 `annpra_nmr` 会被 `read_settings` 直接拒绝（已并入 `ann_pra`）。这样不会出现"开了 ANN-PRA 却没有同级屏蔽"的半套状态。
- **登记为方法 04**：`protocol_options.add_ann_pra_branch(cfg)` 幂等地把 `'04'` 追加进 `cfg['methods']`，并加一条 DP4+ 后处理分支（`parameter_key = mPW1PW91|Gas Phase|6-31G(d)`，`calibration.json` 里有这条：TMS C 193.86025 / H 32.1158667）。于是 **DP4+ 表多一列**，`最终结果/exports/` 里 04 与 01–03 并列，`spectra` 也多一套 `_04_` 图；STS（03）不受影响。
- **模板**：`resources/09_annpra_nmr.gjf`，`# mPW1PW91/6-31G(d) 6D NMR=GIAO Int=NoBasisTransform`，气相、无溶剂、单点（几何用现有 DFT 优化结构）。上游 `ANN_PRA_13/template_nmr.gjf` 是 `# mPW1PW91/6-31G* nmr g09default scf=noincore`，同一级别。它不走通用 `06_tem0X_nmr.gjf` 路径：`nmr_text()` 要求模板里恰有一处 `SCRF`，气相模板没有，所以在 `run_candidate` 里单独用 `stage='annpra_nmr'` 提交，结果仍写回 `row['nmr']['04']`，目录名也沿用 `nmr04` 以便进度统计。
- **多候选也可以**：04 只是给每个候选多一组同级数据，不再限制单候选；先在候选之间排序、再决定拿谁去写论文，仍由 DP4+/STS 负责。
- **参考屏蔽**：直接取 `calibration.json` 的 `mPW1PW91|Gas Phase|6-31G(d)` 条目（TMS C 193.86025、H 32.1158667），无需另算 TMS。
- **输出**：与 01–03 同一套导出（`exports/per_conformer_shielding.csv`、`weighted_shielding.csv`、`<候选>_nmr04_result.txt`、DP4+ 比较结果里的方法 04 列）；ANN-PRA 协议里 `shielding_source` 记为 method 04。
- **局限**：① 几何仍是本流程的 DFT 结构（默认气相 ORCA B97-3c），三套网络训练用 MM/AM1/HF-3-21G 几何，几何级别差仍在，只是不再叠 GIAO 级别差；② 这是**气相**参数，样品在 CDCl₃ 里，溶剂差没有补偿；③ DP4+ 第 4 组与前三组不是同一级别，四列并列比较时要知道自己在比什么。


## 单候选与后期 ANN-PRA

单候选也能用ANN-PRA；建项时会提醒考虑同时开启ANN-PRA及J，是否增加计算由使用者决定。算完后补实验CSV，普通03按样品生成DP4+/STS/ANN-PRA表；也可以 `bash 03_compare.sh --annpra-only` 只检查已有屏蔽。输出新增 `annpra_report.xlsx` 和可填写CSV模板，重复比较另存新版本。完整命令、表头及没有第04套数据时的处理见[后期比较说明](POSTPROCESS.md)。
