# AutoConfoNMR V5.0.0-rc1

从三维候选结构出发，计算构象布居、¹³C / ¹H 化学位移、JHH、NOE 有效距离与 ECD。V5 将 V4.7 中仍需 Gaussian 的屏蔽和自旋耦合步骤迁移到 **ORCA 7.0.0**，重新拟合各档统计参数。常规计算与报告均无需 Gaussian、formchk 或旧版 Excel 宏。

本分支是 **Linux / PBS 候选版**。离线联合测试已覆盖建项、原子对齐、实验归属与报告。完整集群实算仍在验收。旧项目请保留原 workflow 快照。需要旧版多调度器接口时可查阅 [V4.7.0](https://github.com/Zoanthamine/Auto-ConfoNMR/tree/V4.7.0)。

## 从 V4 升级到 V5

|环节|V5 的处理|
|---|---|
|构象与权重|CREST 3、可选 OpenConf 补充采样、GFN2 与几何筛选。默认气相 B97-3c 优化和频率，ωB97M-V/def2-TZVP CPCM 单点，Shermo 自由能布居。|
|NMR|默认并行报告 NMR_fast 与 NMR_acc，NMR_ctrl 为可选对照。每档的同一份屏蔽同时用于 DP4+ 和 STS，节省重复计算。|
|标定|STX150 的 C/H 分布、STS 2020 方案 C 的十类碳参数、JHH 过原点标度均与方法绑定。ANN-PRA 和 DP5 缺少匹配的 ORCA 标定，暂时关闭。|
|JHH 与 NOE|逐对列出带符号或绝对值 J、实验误差及 NOE 距离。按原子映射处理甲基和非等价氢，连接方式不同的候选只对齐可确认的部分。|
|ECD|CAM-B3LYP 与 PBE0 / ma-def2-TZVP，SMD 独立选溶剂，全 TDDFT 50 态。默认速度规范、0.35 eV 半高全宽。原始、用户平移、探索扫描分别列出，异号关键峰提示复核。|
|诊断报告|构象布居与筛选记录、2D 位点残差、3D 结构、模拟谱、分档评分、逐对 JHH 和 NOE、ECD 叠图。配套 CSV、XYZ 和 Excel。|

## 与旧版 Gaussian 的同口径比较

STX150 共 150 个分子，另计 TMS。采用相同的 B97-3c 几何及清洗后的 1,157 条碳信号、911 条氢信号。下表的 MAE 是全样本线性标度后的平均绝对误差，单位 ppm。时间仅统计这一组屏蔽计算。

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

### DP4+ 与 STX150

用同档 TMS 屏蔽均值减去目标核的加权屏蔽，得到 δᵤ。按核种拟合 δᵤ = m × δ实验 + b，使用 δₛ = (δᵤ − b) / m 作全局标定预测。下表最后一列每次留出一个分子的全部信号后重新拟合。

|档位|碳 m / b|氢 m / b|分子留一 MAE，碳 / 氢 ppm|
|---|---|---|---|
|NMR_fast|1.052976 / 1.400652|1.087904 / −0.187794|1.484 / 0.113|
|NMR_acc|1.087097 / 1.700719|1.098842 / −0.144017|1.463 / 0.095|
|NMR_ctrl|0.989578 / 3.379153|1.037958 / −0.069915|1.906 / 0.107|

每档分别拟合碳、氢的未标度 sp²、未标度 sp³ 和已标度总体误差，共六组 Student-t 分布。已标度组的位置固定为零，保留拟合的非整数自由度。报告把全局预测、候选内拟合和残差分列。DP4+ 的相对概率取决于候选集合。

### STS 2020 方案 C

按 [STS 2020](https://doi.org/10.1021/acs.joc.0c01451) 的十类碳环境处理 98 个化合物、949 条清洗后信号。CDCl₃、DMSO、CD₃OD 各自保留截距。桶内至少有 15 条信号、6 个分子且屏蔽标准差 ≥ 4 ppm 时独立拟合。稀疏桶先在各溶剂内中心化，再跨溶剂共享同类碳斜率，回算各自截距。预测式为 δ = a × σ + b。

|档位|方案 C 分子留一 MAE / RMSD，ppm|相对方案 A 的 MAE 降幅，ppm|
|---|---|---|
|NMR_fast|1.167 / 1.610|0.149，95% CI 0.075–0.237|
|NMR_acc|1.116 / 1.532|0.132，95% CI 0.074–0.201|
|NMR_ctrl|1.414 / 2.027|未列出|

区间来自 5,000 次按分子配对的 Bootstrap。这里的方案 A 是旧 STS 拟合策略。参数包保留折外正态和 Student-t 分布，评分采用后者的双侧概率。Pmean 是信号概率的几何平均，Prel 在同档候选间归一。**DP4+ 与 STS 共享屏蔽，禁止将两者相乘。**

[参数注册表](profiles/v5_orca7/v5_registry.json) · [方案 C 参数](profiles/v5_orca7/sts2020_schemeC_profiles.json) · [参数导出脚本](profiles/v5_orca7/export_sts_schemeC_profile.py)。使用随附参数无需重新拟合。重新导出需自备 S4/S5 表，用环境变量 AUTOCONFONMR_SI_TABLES 指定目录。其他溶剂保留真实 CPCM，采用同档 TMS 和分类迁移，具体来源及外推限制见[溶剂表](docs/V5_ORCA7.md)。

### JHH_fast

B3LYP/G / pcJ-1 气相 Fermi contact 项按布居加权，保留符号。在 Bally–Rablen 165 条实验耦合上做过原点拟合，J = 0.91559 × J_FC。留一 MAE 0.4157 Hz，RMSD 0.5984 Hz。Gaussian 文献参考的留一 MAE 为 0.3673 Hz，V5 此项误差略大。DU4 上与 pcJ-2 预测的 RMS 差 0.0570 Hz 只衡量两种预测的一致性。NOE 使用完整构象系综的 ⟨r⁻⁶⟩⁻¹⁄⁶，等价端点取平均。

## 快速开始

建议 Python 3.12。请自行安装并核对 ORCA 7.0.0、兼容的 OpenMPI、CREST、xTB、Open Babel、Shermo、isostat 和 PBS。ORCA 需要独立许可。按站点修改配置模板中的路径、模块、队列和资源。不要提交实际集群配置或数据。

~~~bash
python -m pip install -r requirements.txt
cp config/cluster.example.json config/cluster.json
# 配好站点后，从带显式氢和立体化学的 3D SDF 建项
bash 00_new_project.sh /path/to/V5_demo --inputs /path/A.sdf /path/B.sdf \
  --solvent chloroform --task-preset full_evidence --ecd-solvent methanol
cd /path/to/V5_demo
# 先核对 project.ini、计算方案和参数预览。两个候选合并为一批
bash 01_submit.sh --batch-size 2
bash 02_status.sh
# 已有计算结果时，补齐实验表和归属表后可独立重出报告
bash 03_compare.sh --check-only
bash 03_compare.sh
bash 04_collect.sh
~~~

项目目录名用于生成 PBS 作业名，最多 15 个字符。默认每作业 8 核，修改 project.ini 的 cores 后在提交时同步。要加入对照档，在建项时附加 `--nmr-methods NMR_fast,NMR_acc,NMR_ctrl`。Web Studio 可用 `python web_studio.py` 启动。缺少配套实验数据时，理论谱和距离仅作预测。

### 不提交计算的验收

~~~bash
python -m pip install scipy
python test_gaussian_disabled.py
python test_ecd_v5.py
# 输出目录须尚不存在
python test_gaussian_disabled.py --joint ../v5-demo-report
~~~

测试采用模拟量化日志。真实项目应检查正常终止、原子编号、构象覆盖率、回执哈希及实验配对情况。详见[操作说明](docs/V5_ORCA7.md)、[方法来源](docs/REFERENCES.md)和[第三方许可](LICENSE_NOTICE.md)。
