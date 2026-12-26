# AutoConfoNMR V5.0 rc1 · ORCA 7

## 建项与重算

在 Linux 计算环境中使用本目录代码。已有项目保留建项时的 workflow 快照。请勿把新的 job.json 覆盖到旧版计算目录。

1. 核实 config/cluster.json 中的 Python、ORCA 7.0.0 包装器、OpenMPI、CREST、Shermo、Open Babel、resource_bundle/isostat 和 PBS。示例配置为 config/cluster.example.json。无需 g16、formchk 或旧版工作簿。示例队列为 pub_cpu，默认单节点 8 核，不写 PBS mem。
2. 以保留立体化学和显式氢的三维 SDF 建项。例子中的上限是每候选 6 个初选构象。standard_nmr 启用快速与精确两档，full_nmr 加算 JHH_fast，economy_nmr 仅快速档。NMR_ctrl 是已标定的备用档，默认关闭，后续文章补充计算不使用该档。
3. 建项后核对计算方案、project.ini、参数预览和 input_hydrogen_alignment.json。单候选没有跨候选对齐文件。核对波谱的实验编号、候选编号和计算原子号，特别是甲撑氢和等价氢组。实验表和归属表格式沿用项目根目录的模板。实验归属从 1 开始，ORCA 的 0 基编号只在输入输出适配时转换一次。
4. 按项目授权及队列情况另行提交。普通后处理无需重跑量化。已知物理归属时选择 strict_assigned，或用 locked_ch2_sites 锁定个别碳。默认 shift_rank 允许每个方法独立按位移排序，保留 model_numbering.json 和 assignment_snapshot.csv 供复核。自动归属仅作探索。

```bash
python project_console.py prepare /path/to/project --inputs /path/A.sdf /path/B.sdf --solvent acetone-d6 --task-preset full_nmr --cap 6
cd /path/to/project
python workflow/nmrflow.py check job.json
# 已核实预检和权限时才提交
bash 01_submit.sh
bash 02_status.sh
# 补齐 experiment.csv、assignments.csv 后
bash 03_compare.sh --check-only
bash 03_compare.sh
bash 04_collect.sh
```

## 溶剂与适用范围

实际屏蔽和溶液单点使用目标溶剂 CPCM。默认几何为气相 B97-3c。多氢键方案的 CPCM 几何涉及标定外推。吡啶在 CREST 采样阶段使用气相，屏蔽仍为吡啶。JHH_fast 使用气相 B3LYP/G pcJ-1 FC，先保留符号并按布居平均，乘 0.91559。不要再次标度，不调用 J5 或独立 DU4 拟合。

|目标溶剂|STS C 参数来源|NMR_fast / NMR_acc 的 TMS 来源|
|---|---|---|
|氯仿、DMSO、甲醇|各自标定|各自实算|
|二氯甲烷、苯|CDCl3|各自实算|
|丙酮、吡啶|DMSO|各自实算|
|THF|CDCl3|氯仿代理|
|乙腈、DMF|DMSO|DMSO 代理|
|水|CD3OD|甲醇代理|

这是可调整的经验分类，未在其余八种溶剂独立验证。尤其要注意水相质子交换、离子化及吡啶的特异相互作用。代理参照仅用于探索。NMR_ctrl 仅有氯仿 TMS，不借用其他基组的 TMS。DP4+ 的误差模型来自氯仿中 150 个分子的实验位移基准（项目简称 STX150）。优先使用目标溶剂同档 TMS，缺失时依次选择同类溶剂和同档氯仿。调整映射见 profiles/v5_orca7/v5_registry.json 的 solvent_transfer。新增同档 TMS 需保留原始日志哈希。修改后应新建快照并重新核对参数。

## 报告复核

- v5_candidates.csv 和分档工作簿并列显示 DP4+ 分核与合计概率、STS Pmean、Prel、MAE 和 RMSD。DP4+ 与 STS 共享屏蔽，禁止相乘。单候选不输出相对排名。
- v5_signals.csv 区分原始 σ、δu、STX150 全局预测、候选内 DP4+ 拟合、STS C 预测和各自残差。STS C 按 ¹³C 桶直接使用 slope × σ + intercept，误差取预测减实验，按折外 Student-t 的位置、尺度和自由度计算双侧概率。候选间仅比较共同可评分的核种。缺少重原子修正时该 STS 分支跳过。方案 A 仅作存档，无自动混用。
- solvent_provenance.json 和 comparison_results.json 保留参数来源。检查 per_conformer_shielding.csv、weighted_shielding.csv、模块内 weighted_JHH_fast.csv，以及 results 下每个样品的独立 HTML 报告。信号误差.csv 是描述性回归残差，不能代替外部预测误差。
- 本项目早期试用中 ANN-PRA 与 DP5 的区分效果不稳定。ANN-PRA 缺少针对当前 ORCA 特征训练并验证的权重，DP5 的局部环境误差模型也未在当前方法下验证，V5 不采用这两项。旧文档和历史读取代码仅供追溯。

## 离线验证

运行 python test_gaussian_disabled.py。需要 RDKit、SciPy、NumPy、openpyxl。它在临时目录生成测试结构和模拟的 ORCA 输出，检查建项、方法、原子对齐、概率、带符号 J、工作簿、模拟谱、批处理、HTML 与回执篡改拒绝。测试不会提交 PBS。正式投产还需在目标站点验证完整的采样、优化、频率、Shermo 和调度链。

## ORCA 7 ECD

在建项界面选自由能权重及 ECD。可独立用构象底座，也可用 full_evidence 与 NMR、JHH 联算。prepare 可附加 --ecd --ecd-methods 01,02 --ecd-states 50 --ecd-solvent acetonitrile。默认 ECD 溶剂为甲醇，独立于构象权重和 NMR 的溶剂。应按实验选择甲醇、乙腈、氯仿、DMSO 或水。

闭壳层单重态，全 TDDFT（tda false），def2/J RIJCOSX SmartSCF，SMD。M01 CAM-B3LYP 与 M02 PBE0 均用 ma-def2-TZVP。M03 CAM-B3LYP/def2-SVPD 仅作基组对照。权重沿用入选构象归一化自由能权重，报告另列覆盖率。必须保留 ORCA 7.0.0 输入、输出及回执。

实验表 experiment_ecd.csv 含 wavelength_nm,delta_epsilon，单位 nm 与 L mol⁻¹ cm⁻¹。多样品分别配对。默认 190–400 nm、步长 1 nm、速度规范、FWHM 0.35 eV，保留两种旋光强度及振子强度。逐构象与加权原始谱保留物理单位。归一化仅供图形比较。

每候选的 ecd_methods.svg 汇总各方法。ecd_metrics.csv 及 HTML 报告分列原始、用户指定显示修正与探索扫描的 r。扫描平移 −20 至 +20 nm，步长 1 nm，正值红移，在固定实验点计算理论谱 λ−Δλ，能量倍率为 1。少于五点或恒定曲线不报告 r。扫描结果不回写参数。检查 ecd_shift_scan.csv 的短波覆盖警示，必要时增加激发态数。

ecd_cotton_effects.csv 按每个同号区间保留最强内部峰，排除边界最大值。实验和理论阈值分别取各自绝对最大值的 20% 与 5%，最小间距 8 nm。按最近实验峰分区，从 ±20 nm 内选择最强显示谱峰，不按符号择峰。这些阈值仅作初筛。双方法异号标记构型证据不足，缺峰或重叠峰需人工核查。禁止自动翻号、按最高 r 挑选泛函或与 NMR 概率相乘。

python test_ecd_v5.py 在临时目录测试模拟日志和报告。
