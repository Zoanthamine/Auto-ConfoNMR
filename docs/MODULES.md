> 当前版本 V3.1，整合 V1.2 接口、两张 J 参考页与 V3.0 新增的两个可选模块（ANN-PRA，含随它一起算的第4套核磁 / 模拟谱图）。操作入口见 [README](../README.md)。

# V2 模块、输入文件与计算依据

## 1. 模块表

| 基础/附加 | 选项 | 实际计算 | 实际输出 |
|---|---|---|---|
| 基础0 | 默认NMR | 现有采样、DFT优化/频率、ORCA、Shermo，01/02 DP4+、03 STS | V1全部输出，另加构象坐标/布居表 |
| 基础1快速 | `conformers` + `gfn2_energy` | 保留RESP2/MD/GFN1/GFN2采样；跳过DFT和谱学性质 | XYZ与GFN2电子能估算布居 |
| 基础1精修 | `conformers` + `free_energy` | 采样、DFT优化/正频率、ORCA、Shermo；跳过三套NMR | XYZ与自由能布居 |
| 附加2 | `coupling = true` | 独立气相B3LYP/6-31G(d,p) FC-only和GIAO，G09Defaults | 每构象J、H–H矩阵、独立屏蔽、C/H/J工作簿 |
| 附加3 | `ecd = true` | 旧三套TDDFT，默认30态/SMD甲醇 | 逐态表、逐构象及加权曲线、PNG/SVG |
| 附加5 | `ann_pra = true` | 复用已算屏蔽 + 加算第4套核磁（气相 GIAO mPW1PW91/6-31G(d)）；作者权重已随包内置 | 13C描述符表 + 残差门控 + 网络二分类；DP4+ 多一组气相分支（方法 04） |
| 附加6 | `spectra = true`（默认开） | 不加算量化；用加权δ与J搭一阶谱 | 逐候选逐分支¹H/¹³C模拟SVG、峰表 |

0/1二选一；J、ECD可同时选择，也可独立附加到精修基础1。快速档不与J/ECD混用。未选择的模块不会执行。附加模块复用本项目已完成优化和布居的构象，仍受DFT预算和累计布居限制。

## 2. 只改 project.ini

`[模块]`属于计算身份：基础模式、布居模型、J/ECD开关、ECD方法/态数/溶剂。提交后修改这些项必须另建项目；不能对活动项目打开新模块。

`[模块后处理]`不重跑量化：导出数量、J探索比较开关、实验表路径、ECD展宽/规范/显示平移/能量缩放/波长范围。计算结束后修改，再运行03重新导出；04刷新集中查看文件。先保留旧结果版本。

`top_n=6`表示导出权重最高的6个，**不是DFT预算**。增加`top_n`不会补算被预算截掉的构象。`max_conformers=6`才是送DFT的预算，0为全部。

## 3. 构象比例如何读

`最终结果/附加模块/conformers/候选/populations.csv`包含全集布居、是否导出、子集内比例及累计覆盖；`summary.json`记录温度、能量来源、可用构象数和前N覆盖。坐标分别为`cXXXX.xyz`及多构象`top_conformers.xyz`。

快速档用GFN2电子能做Boltzmann估算，未计熵和热校正；精修档用ORCA单点与Shermo热校正的G。两档都只代表当前采样/计算集合。例：前6个累计占80%，子集混合表可归一到100%，但全集覆盖仍是80%。

PDB输入走现有采样。高级XYZ输入可跳过采样；快速档必须在`job.json`显式声明`input_energy_model: "gfn2"`且XYZ注释为Hartree能量。不可用任意软件能量冒充GFN2。

## 4. J与dJ-DP4的实验输入

没有实验表也能提交J计算并得到矩阵。之后准备以下四份表；从`.template.csv`复制成同名正式CSV并填写，UTF-8编码。

### experiment.csv 和 assignments.csv

J分支使用 `[对比] experiment/assignments` 显式指定的C/H表，以及 `[模块后处理]` 指定的J表；同一甲基3H一组。这里**使用另算的B3LYP/6-31G(d,p)气相屏蔽**。V1.2整合后的多样品扫描仅用于两组DP4+与STS，不自动将J/ECD匹配到每个样品。多个实验点的J数据不同，需分别保存并修改显式文件路径，保留各轮模块快照；无真实实验J时仅输出计算矩阵和工作簿。

### experiment_j.csv

| 列 | 填写内容 | 示例（演示，不是真实实验） |
|---|---|---|
| signal | 唯一耦合信号名称 | J_Ha_Hb |
| j_hz | 实验J，Hz | 7.5 |
| mode | `signed`保留符号；`magnitude`比较绝对值 | magnitude |
| bond_count | 本版dJ只允许3键的3JHH | 3 |

### assignments_j.csv

| 列 | 填写内容 |
|---|---|
| candidate | 与项目候选ID相同 |
| signal | 与实验J信号相同 |
| atoms_a | 第一个氢原子或等价氢组；用分号连接，例如14;15;16 |
| atoms_b | 第二个氢原子或等价氢组，例如20 |

**编号以本次`sampling/atom_map.json`中的calculation_atom为准。** 每候选、每信号都填写。软件核查H元素、原子组不重叠、键连距离为3、同一耦合对不重复。先平均带符号J，再按`magnitude`取绝对值；不会先取绝对值再平均。采样的`molecule.mol2`提供键连证据；XYZ跳过采样时，本开发版只导出J矩阵，不支持自动dJ比较。

`coupling_allow_exploratory=false`默认导出对比输入表；审核后改true再运行03，会输出H、C、H+C、J、all概率和逐项误差。每个用于回归的C/H核种至少3个不同信号。概率为候选集合内的相对概率，不是绝对正确率。

### 原文与本版差异

原J-DP4文献：Grimblat等，*Org. Lett.* 2019, 21, 4003–4007，[DOI](https://doi.org/10.1021/acs.orglett.9b01193)。默认统计表针对B3LYP/6-31G**//MMFF，耦合只取FC。上游[EasyCalcNMR dJ_DP4](https://github.com/chemicalchange/EasyCalcNMR_for_OrgSynLab/tree/095dbc16db04b40371edfaa61a03aa581e5c7d93/dJ_DP4)使用独立FC与屏蔽单点，含G09兼容关键词。本版按同一FC/屏蔽计算等级新建分支，继续用用户DFT几何及ORCA/Shermo布居，所以必须保留自定义条件标记。

数值实现核对作者工作簿：J斜率0.9509、截距−0.1405、σ=0.992、ν=3.06；C/H统计参数保存在`coupling.PARAMETERS`。传统Excel `TDIST`将自由度截为整数，本版明确复现该行为并在元数据记录。采用对数似然避免连乘下溢。dJ-DP4独立于DP4+；本版只提供dJ分支，iJ约束构象搜索和iJ/dJ组合尚未实现。

`dJ_DP4_tables.xlsx`是本项目新建工作簿，含Main、各候选原始J矩阵、各候选“经验标度”页、条件和来源；启用探索比较后另含概率页。标度页按 `(J_raw + 0.1405)/0.9509` 对整张H–H矩阵非对角元输出一次标度后的带符号数值，不自动筛选键距。页首明确注明该经验标度仅适用于³JHH，使用者应按原子归属自行挑选；²J及长程J的本页代入值未经过对应校准验证。对角线为空。等价氢组先平均原始值，再按实验符号约定做比较；不能将标度页数据作为原始J再次输入统计程序。新增页不会改动原始CSV、构象权重或概率算法，仍标明自定义几何/权重的校准差异。

`dJ_DP4_input.csv`的Type/Exp/候选列可用于向作者原表粘贴，Signal为额外追溯列。dJ工作簿由本脚本生成；随附DP4+/STS接口表的来源和许可见辅助资源目录。

## 5. ECD的输入、方法与图片

ECD默认保留旧流程参数：

| ECD编号 | TDDFT方法 | 溶剂与激发态 |
|---|---|---|
| 01 | PBE1PBE（PBE0）/TZVP | SMD甲醇，30态 |
| 02 | CAM-B3LYP/6-311G* | 同上 |
| 03 | B3LYP/6-311G* | 同上 |

三套均保留旧`Int=Fine`和`EM=GD3BJ`，不继承NMR的PCM或G09Defaults。只支持闭壳层单重态TDDFT；其他情况需扩展并重新验收。共用气相几何和气相自由能仍有溶剂条件差异；这不是甲醇中完整构象自由能研究。

默认读取速度规范，兼容旧Multiwfn选项；原始表同时保留length和velocity值。可在模块后处理选`length`；不要为了匹配结论反复切换。展宽采用高斯函数，参数`ecd_fwhm_ev=0.5`为**半高全宽FWHM**，不能与文献sigma或1/e半宽直接等同。公式与换算见[Nugroho与Morita，2014，式1](https://doi.org/10.1007/s11418-013-0768-x)；FWHM=2√ln2×1/e半宽。

实验可选：`experiment_ecd.csv`两列`wavelength_nm,delta_epsilon`，后者单位L mol⁻¹ cm⁻¹。若仪器只有mdeg，先按实测浓度与光程换算，不能直接把mdeg改列名当Δε。未提供实验曲线仍会生成计算图。

每候选/方法输出`transitions.csv`、`curves.csv`、`ecd_raw.png/.svg`；额外有同方法四候选叠加图。CSV列包含原始加权曲线、显式显示修正后曲线和各构象曲线。曲线先按每个构象的原始跃迁展宽再混合，不把不同构象的第n个激发态强行对齐平均。

默认能量缩放1.0、波长平移0nm。手动修正时保留原始图和调整后图，并在metadata中记录；可选归一化图使用任意单位。软件不自动调偏移/宽度，不给出伪ECD候选概率。30态可能不足以覆盖短波段，需检查跃迁覆盖和态数收敛。

## 6. 集中查看、迁移与复现

01/02/03/04入口不增加。新建项目的真实Gaussian中间文件位于`过程文件/候选/conformers/cXXXX/coupling`、`coupling_shielding`及`ecd01/02/03`；文件名含软件、阶段、候选和构象，例如`Gau_ecd02_001RR_C0001.log`。ORCA、checkpoint、采样、Shermo也直接保存在项目内；所有模块结果位于`最终结果/附加模块`。`运行日志/run_*.log`保留阶段开始、结束、路径与返回值，量化正文保留独立软件日志；搜索与聚类输出仍写入总日志。

原集群资源配置与模块化环境按MIGRATION填写。ECD额外需要matplotlib，安装`requirements-ecd.txt`；未启用ECD时不导入绘图库。J使用已配置Gaussian，不需要增加ORCA J模块或CENSO。辅助工具随资源包提供；Gaussian等完整安装按各自许可另行配置。

提交后项目固定workflow及哈希；修改计算参数或脚本应新建项目。失败保存日志和输入，不删除receipt/锁文件绕过保护。新V2项目不读取或覆盖旧生产作业。

## Bally–Rablen H–H参考页

工作簿同时保留原始矩阵、dJ-DP4经验标度页和Bally参考页。Bally页由原始带符号FC矩阵独立生成：`J_reference = 0.9155 * J_raw`，没有截距；不是先做dJ标度再乘因子。整页不筛选键距。该因子来自Bally–Rablen（JOC 2011，DOI https://doi.org/10.1021/jo200513q）推荐的H-only去收缩/核心增广`B3LYP/6-31G(d,p)u+1s[H]`协议及其probe-set/Figure 4说明。它属于总体H–H校准，包含偕位耦合案例，不是单独拟合的²J系数。

当前任务实际算的是普通6-31G(d,p)，并未加紧s函数；因此本页明确标记跨基组外推、未经当前体系验证。新增页不更改Gaussian模板、不重算量化、不修改构象权重、原始CSV或dJ概率算法。不得把本页标成实际用+1s计算，或用文献原协议的误差指标代表本页精度。

## dJ 的 C/H 文件引用规则（V2.1复核）

dJ读取 `[对比] experiment` 和 `assignments` 指定的一组位移表，默认 `experiment.csv`、`assignments.csv`；另读取模块后处理指定的 J 表。不自动循环采用全部 `experiment_样品名.csv`。如果只准备了多样品表，须明确指定其中一组供J使用；J/ECD与NMR批次独立。相对dJ概率至少两个候选，单候选仍可输出原始J矩阵和标度参考页。

长候选名工作表使用确定性摘要后缀，完整身份保留在来源元数据中；短名称保持可读。两张标度页都从原始矩阵独立生成，不能把其中一页作为另一页输入。

## 7. 耦合模块 V2.2：两条独立分支

V2.2 起，`coupling = true` 会为每个代表构象跑**两组** FC-only 作业，分别对应两套文献方法：

| 分支 | 作业 | 基组 | 用途 | 标度 |
|---|---|---|---|---|
| 常规 H–H | `08_coupling_fc.gjf` | B3LYP/Gen：C/O 6-31G(d,p) + H u+1s | 全部 H–H 对 | `J = 0.9155 × FC`（Bally–Rablen 2011） |
| 同碳 CH2 | `08_coupling_du4.gjf` | B3LYP/Gen：C 4-31G、O 6-31G、H 8s1p | 仅 CH2 的 ²J_HH | 按 CH2 环境取斜率/截距（Kutateladze–Mukhina 2014） |

DU4 环境分类（`coupling_methods.classify_ch2`，逐构象记录到 `CH2_geminal_DU4.csv`）：

| 类别 | 判据 | 公式 |
|---|---|---|
| sp3_general | 普通 sp3 CH2（含 5 元及以上环） | 1.240 fc + 0.57 |
| sp3_adjacent_sp2 | CH2 邻接 sp2 碳/氧 | 1.072 fc − 1.66 |
| small_ring | 3/4 元环 CH2（DU4 无此拟合） | 借用 sp3_general 并标 `extrapolative=true` |
| sp2 | sp2 CH2 | 1.337 fc + 0.52 |

- 两套结果**分别标度、分别加权、从不合并**；同一 H–H 对不会同时用两种方法。
- 两分支均沿用气相 B3LYP/6-31G(d) 几何与 Shermo 布居，属自定义条件，导出时保留 `exploratory` 标记。
- 文献资产仅含 C/H/O；其他元素（如 Si）按 `coupling_methods.FALLBACK_BASIS` 借用并记录（Bally: Si 6-31G(d)；DU4: Si 4-31G），属外推。
- 与 V2.1 的差异：常规分支由普通 6-31G(d,p) 改为 Bally 的 H-only u+1s Gen 基组，数值会变；旧项目仍用各自冻结快照。

V3.1的共用溶剂设置影响ORCA单点与NMR01–03，不改J/ECD各自的气相/溶剂输入。第四套仍为气相屏蔽，但共用的布居会跟随ORCA单点能更新。详见[溶剂设置](SOLVENTS.md)。

## 8. ANN-PRA 判读（V3.0，`ann_pra`）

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
- `annpra_level = training`（**默认**）是"按训练级别跑"：用第4套核磁（方法 04，见 §10，随 `ann_pra` 一起算）的屏蔽常数，`level_status` 报 `level_matches_original_2013`，协议里 `shielding_source` 记为 method 04。`nmr` 是退路：不消费第4套、改用 `annpra_method` 那套已算屏蔽（属外推），此时第4套照样会算、只作用在 DP4+ 的第 4 组分支上。
- `annpra_requires_network = true` 时缺网络直接报错；默认 `false` 只警告。`annpra_standards`（默认 `annpra_standards.json`）提供自算甲醇/苯参考屏蔽，缺失时用网络自带的发表常数，绝不代入编造数值。
- 2015 版网络（`ANN_PRA_15_calculator.xlsm`：36→10→2 TMSvac、36→20→2 MSTDsol、72→20→2 mix，多出 ¹H 与 HSQC 描述符）已解码但不内置：该副本的 mix 网络有 6 个隐层节点输入为空、权重为 0（等效 14 个），需以官方 ESI 复核后再启用。

### 输出

`module_exports/ann_pra/`：`annpra_shifts.csv`（逐信号屏蔽、实验位移、分支参考位移与网络参考位移）、`annpra_descriptors.csv`（18 个描述符）、`annpra_summary.csv`（两类原始节点值、0–1映射分数、`annpra_classification`与描述符超范围提示）、`annpra_protocol.json`（实际屏蔽分支、参考常数、输入及网络哈希）。两类分数彼此独立，不作为结构正确概率。

只提供一个候选也可判读ANN-PRA，此时DP4+/STS导出原始输入和描述误差，不生成相对概率。没有实验表时保存 `annpra_status.json` 的 `awaiting_experimental_data` 状态；补齐表格后运行03即可。多样品分别输出到 `results/comparison_<时间>/<样品>/module_exports/`，04收集时同时保留输入快照和模块结果。

## 9. 模拟核磁谱图（V3.0，`spectra`）

不加算任何量化：用与 DP4+/STS 完全一致的加权 δ 与 coupling 模块的加权 J，搭一阶多重峰（Pascal 强度），Lorentzian 线型，直接手写 SVG，所以**不需要 matplotlib**。

**默认开启，且每个计算级别各一套图**：`spectra` 默认 `true`（仅 `base = nmr` 时生效，conformers-only 项目自动关闭），`spectrum_method` 默认 `all`——`01`/`02`/`03` 各出自己那套 ¹H/¹³C 图，方便按级别对比；打开 `ann_pra` 时方法 04（§10）也在这里多出一套。也可以写成 `01` 或 `01,03` 只画指定分支。

- 输出：`附加模块/spectra/` 下逐候选逐分支 `<候选>_<分支>_1H_simulated.svg`、`<候选>_<分支>_13C_simulated.svg`（如 `candidate_A_02_1H_simulated.svg`）、每分支每核素的 `<分支>_<核素>_comparison.svg`，以及 `spectrum_peaks.csv`（带 `method` 列的峰位/相对强度/归属信号）与 `spectrum_protocol.json`（逐分支记录参考、实际画线宽度、跳过的分支）。
- 分支能力不同：DP4+ 分支（`01`/`02`）自带 C/H 的 TMS 参考，δ 直接相减，¹H 与 ¹³C 都画；STS 分支（`03`）是**只有 ¹³C 的分段标度**，δ = a·σ + b 需要每个碳的 `carbon_type`，取自 `assignments.csv` 的同一套分类。所以 `03` 只出 ¹³C 一张图，且没有归属表时无法分类：`all` 模式下跳过并在协议 `skipped` 里记明原因；若用户显式点名该分支（`spectrum_method = 03`）则直接报错，不静默出图。
- 有实验表时额外画 `experimental.svg` 作对照（实测 δ + 实测 J 的一阶谱，不是真实谱线拟合）。
- 参数：`spectrum_method`（默认 `all`）、`spectrum_field_mhz`（默认 600，用于把 Hz 换算成 ppm）、`spectrum_linewidth_hz`（默认 1.0）、`spectrum_j_cutoff_hz`（默认 0.3，小于此的耦合忽略）。
- 外部 ANMR/autohnmr 谱：`anmr_files` 收 `anmr -plain` 写出的 `anmr.dat`（两列 `ppm, intensity` 的采样谱，不是峰表；autohnmr 就是用这些点喂 nmrplot.py）。本模块读迹线、抽局部极大峰（`anmr_peak_threshold` 相对强度门槛、`anmr_peak_separation_ppm` 最小峰间距），画成 `<文件名>_anmr.svg`，同名核素时与本流程的迹线**同轴叠加**，便于比较两条预测；外部文件的计算级别不做校验，协议里只记录路径与点数。`anmr_files` 支持逗号分隔、相对配置目录、`.dat/.txt/.csv/.out`。
- 画线宽度：按配置的物理FWHM计算，不再按像素放大。自适应采样保留峰中心和半高附近的点，全谱显示太密时应放大局部查看。`spectrum_field_mhz` 填仪器的¹H频率；¹³C用TMS标尺的频率比换算实际MHz。
- 等价氢：归属表中同一信号的氢按组平均位移和外部耦合，不画组内相互裂分；没有归属表时仅自动合并位移和外部J完全相同的氢。相同位置的谱线合并，复杂度超预算时给出明确错误。潜在强耦合（Δν/|J| < 10）写入协议，不伪装成精确自旋模拟。未启用J时图上注明只显示位移。
- 局限：一阶近似在 Δν/J 不够大时偏差明显；没有考虑弛豫、二阶效应、溶剂与温度展宽，也没有做实验谱的峰形拟合；13C 默认不含弛豫差异与 NOE。这些量级只能用来看"算出来的谱长什么样"，不能当作实测谱的证据。

## 10. 第4套核磁：气相 GIAO mPW1PW91/6-31G(d)（V3.0，随 `ann_pra` 算）

为什么单列一套：ANN-PRA 的 18 个描述符吃的是**屏蔽常数**，而三套 DP4+/STS 方案里没有一套的 GIAO 级别与训练级别一致（02 只对上泛函，基组与溶剂都不同）。级别差不是整体平移——同一个分子上，6-31G(d) → 6-311+G(d,p) 让 sp²/羰基碳的 δ 平均抬高约 10.9 ppm，sp³ 碳只动 0.1 ppm；网络没有"级别"这个输入，它会把这套偏移当成结构不合。所以要么承认外推，要么真按训练级别再算一遍。

- **没有独立开关**：`ann_pra = true` 就同时算这套核磁；ini 里再写 `annpra_nmr` 会被 `read_settings` 直接拒绝（已并入 `ann_pra`）。这样不会出现"开了 ANN-PRA 却没有同级屏蔽"的半套状态。
- **登记为方法 04**：`protocol_options.add_ann_pra_branch(cfg)` 幂等地把 `'04'` 追加进 `cfg['methods']`，并加一条 DP4+ 后处理分支（`parameter_key = mPW1PW91|Gas Phase|6-31G(d)`，`calibration.json` 里有这条：TMS C 193.86025 / H 32.1158667）。于是 **DP4+ 表多一列**，`最终结果/exports/` 里 04 与 01–03 并列，`spectra` 也多一套 `_04_` 图；STS（03）不受影响。
- **模板**：`resources/09_annpra_nmr.gjf`，`# mPW1PW91/6-31G(d) 6D NMR=GIAO Int=NoBasisTransform`，气相、无溶剂、单点（几何用现有 DFT 优化结构）。上游 `ANN_PRA_13/template_nmr.gjf` 是 `# mPW1PW91/6-31G* nmr g09default scf=noincore`，同一级别。它不走通用 `06_tem0X_nmr.gjf` 路径：`nmr_text()` 要求模板里恰有一处 `SCRF`，气相模板没有，所以在 `run_candidate` 里单独用 `stage='annpra_nmr'` 提交，结果仍写回 `row['nmr']['04']`，目录名也沿用 `nmr04` 以便进度统计。
- **多候选也可以**：04 只是给每个候选多一组同级数据，不再限制单候选；先在候选之间排序、再决定拿谁去写论文，仍由 DP4+/STS 负责。
- **参考屏蔽**：直接取 `calibration.json` 的 `mPW1PW91|Gas Phase|6-31G(d)` 条目（TMS C 193.86025、H 32.1158667），无需另算 TMS。
- **输出**：与 01–03 同一套导出（`exports/per_conformer_shielding.csv`、`weighted_shielding.csv`、`<候选>_nmr04_result.txt`、DP4+ 比较结果里的方法 04 列）；ANN-PRA 协议里 `shielding_source` 记为 method 04。
- **局限**：① 几何仍是本流程的 DFT 结构（气相近 B3LYP-D3BJ/6-31G(d)），三套网络训练用 MM/AM1/HF-3-21G 几何，几何级别差仍在，只是不再叠 GIAO 级别差；② 这是**气相**参数，样品在 CDCl₃ 里，溶剂差没有补偿；③ DP4+ 第 4 组与前三组不是同一级别，四列并列比较时要知道自己在比什么。


## V3.1：单候选与后期ANN-PRA

单候选也能用ANN-PRA；建项时会提醒考虑同时开启ANN-PRA及J，是否增加计算由使用者决定。算完后补实验CSV，普通03按样品生成DP4+/STS/ANN-PRA表；也可以 `bash 03_compare.sh --annpra-only` 只检查已有屏蔽。输出新增 `annpra_report.xlsx` 和可填写CSV模板，重复比较另存新版本。完整命令、表头及没有第04套数据时的处理见[后期比较说明](POSTPROCESS.md)。
