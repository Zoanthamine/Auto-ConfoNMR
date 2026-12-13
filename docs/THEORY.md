# V4.5 计算原理与适用边界

构象布居描述同一个候选内部的相对权重。DP4+ 和 STS 比较的是不同候选与同一份实验数据的吻合程度。参考方法与版本来源见 [REFERENCES.md](REFERENCES.md)。

## 1. 从输入到 GFN2 样本

Open Babel 将输入结构转为 MOL2 和 XYZ。程序核对原子顺序并保留 `atom_map.json`。RDKit 优先使用输入 SDF 或同名 SDF 的原子顺序、键级和形式电荷，再兼容 MOL2 与 PDB。候选构象按参考图复核键连、手性和 E/Z。`sampling.json` 记录实际参考来源。

默认 `crest_gff_gfn2` 做 CREST GFN-FF `iMTD-GC` 搜索。可旋转键不超过 4 且重原子不超过 45 时按刚性档，能窗 6.0 kcal/mol。其余用柔性档，先传 `--quick` 再设 8.0 kcal/mol 能窗。超过默认 200 个合格样本时，在 GFN2 精修前做固定 isostat 粗聚类，`Edis=0.5 kcal/mol`、`Gdis=0.5 Å`、`T=300 K`、`Eout=100 kcal/mol`。CREST 与最多 50 帧 OpenConf 候选分别进行同条件 GFN2 `-mdopt` 精修，再合并聚类并保留各簇的来源。

GFN-FF 失败或合格率低于阈值时可回退到纯 GFN2 `iMTD-GC`。OpenConf 生成或独立精修失败时，使用通过结构校验的 CREST 池。采样默认为跟随项目溶剂的 ALPB，气相可选。GFN2 采样窗与下表的 DFT 预算窗是独立参数。

| 预算档 | DFT 前 GFN2 能窗（kcal/mol） | DFT 构象上限 |
|---|---:|---:|
| 极刚性 `ultra_rigid` | 4.0 | 6 |
| 刚性 `rigid`，默认 | 5.0 | 10 |
| 柔性 `flexible` | 5.0 | 15 |
| 高柔性 `very_flexible` | 6.0 | 25 |

后续 GFN2 和 DFT 的默认 `coarse` 聚类用 0.3 kcal/mol 和 0.2 Å，`fine` 用 0.2 kcal/mol 和 0.1 Å。XYZ 注释中的能量使用 Hartree。isostat 的布居显示温度为 300 K 或 350 K，Shermo 的热力学温度另设。

## 2. DFT 精修、频率和自由能

默认用 ORCA B97-3c 气相优化及频率计算。可选 ORCA r2SCAN/def2-SVP-D4、r2SCAN-3c 或 Gaussian B3LYP-D3(BJ)/6-31G(d)。ORCA 优化可单独开启 CPCM。DFT 优化后按原参考图复核，并把聚类结果映射回稳定构象 ID。

默认先算 ORCA wB97M-V/def2-TZVP 单点（RIJCOSX、def2/J，CPCM 跟随共用溶剂）。按 SP 能量从低到高验频，首个合格极小值作 3.5 kcal/mol 预筛窗的零点。虚频构象被排除。Shermo 以验收的频率热校正和该 ORCA 单点能得到自由能。

```text
G_i = E_ORCA,i + G_thermal_correction,i
f_i = exp[-(G_i-G_min)/(R*T)]
w_i = f_i / sum_j(f_j)
```

Hartree 差乘 627.509474 转为 kcal/mol，R = 0.00198720425864083 kcal mol⁻¹ K⁻¹。默认 298.15 K、1 atm，低频插值阈值为 100 cm⁻¹，缩放因子为 1。NMR 按自由能从低到高选取，默认目标累计布居 0.99，同时采用 2% 最低占比与 3.0 kcal/mol 的自由能窗。应用筛选后可能出现实际覆盖不足，程序记录覆盖及告警。入选权重重新归一，覆盖率只相对于已验收的计算集合。

## 3. GIAO 屏蔽与溶剂

每个入选构象在同一几何上计算 GIAO 屏蔽。NMR 01–03 默认 IEFPCM 与 G09Defaults，启用 ANN-PRA 时额外产生气相方法 04。共用溶剂包括氯仿、DMSO、甲醇、丙酮、水、乙腈、苯、THF 和二氯甲烷。共用选择用于 CREST ALPB、ORCA CPCM 单点和方法 01–03 的 SCRF 设置。

原子 a 的平均屏蔽为各构象屏蔽乘归一权重之和。等价原子作为同一实验信号，保留其归属关系。DP4+ 使用对应的 TMS 参考转为未标度位移；STS 使用按碳环境划分的标度和支持的重原子修正。

## 4. DP4+ 与 STS

DP4+ 分开处理 C 与 H。先将计算的未标度位移对实验位移拟合，再反变换得到标度位移。未标度 C/H 按杂化使用各自的校准参数。程序在对数空间累加 t 分布尾概率并在候选间归一。官方档保留 Excel TDIST 对自由度取整的约定。新项目默认使用 [B97-3c / STX150 自标定档](POSTPROCESS.md)，方法 01、02、04 的未缩放项使用小数自由度。参与拟合的核种需要至少三条实验信号。

STS 对 ¹³C 按碳化学环境修正屏蔽并得到预测位移，再将实验位移对预测值拟合。逐信号残差为 `拟合位移 − 实验位移`，用于统计、绝对误差红线和 STS 热图。输出 `Pmean`、相对 `Prel_percent`、MAE 和 RMSE。¹³C 少于 3 条时跳过 STS。STS 对氯仿、DMSO、甲醇选用配套的 CDCl3、DMSO、CD3OD 表，其余溶剂使用 CDCl3 表并记录外推。

DP4+ 和 STS 原文采用各自的几何及布居协议。当前共用 ORCA 几何和 ORCA/Shermo 权重属于自定义方案。PCM、SMD 与 G09Defaults 的选项也影响校准可比性。详见 [DP4+ 原文](https://doi.org/10.1021/acs.joc.5b02396)和 [STS 原文](https://doi.org/10.1021/acs.joc.0c01451)。

## 5. J 耦合与证据边界

一般 H–H 使用 Bally–Rablen 的专用 FC 基组及 `0.9155 × FC`。同碳 CH₂ 使用 DU4 基组和所属环境的斜率、截距。DU4 类别可显式填写，留空时采用结构建议。通用类别会提示复核。对等价组先保留符号并取平均，再按实验表的 `signed` 或 `magnitude` 约定计算残差。两种方法分别统计。来源见 [Bally–Rablen](https://doi.org/10.1021/jo200513q)和 [DU4](https://doi.org/10.1021/jo501781b)。

结构判断依赖候选集合、实验归属和协议适用性。应结合绝对误差、独立耦合、二维 NMR 或单晶证据。非手性环境中的常规 NMR 对一对严格对映体通常给出相同响应。
