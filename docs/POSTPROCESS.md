# 计算完成后再放实验数据

DP4+、STS和ANN-PRA都可后期比较，不要求提交计算前拿到实验谱。原始屏蔽、构象与布居足够时，下面的操作不会提交或重跑量化。

## 建项时准备什么

- 一个或多个完整PDB，每个文件一个候选。
- 只有一个NMR候选时，建项会提示建议开启ANN-PRA与J耦合；两者会增加计算，是否开启由使用者选择。
- ANN-PRA默认使用第04套气相mPW1PW91/6-31G(d)屏蔽。想在算完后用它检查，建项时先开ANN-PRA即可，实验表可晚些再填。
- J不是ANN-PRA的前提；开启J是为了补充耦合信息和模拟裂分，没有实验J也能先得到计算矩阵。

## 1. 三类表一起比较

准备 `experiment_样品名.csv` 和 `assignments_样品名.csv`，或者使用默认的 `experiment.csv`、`assignments.csv`。可以只给碳谱。只有一个候选也能正常导出表和误差；DP4+/STS没有可解释的单候选相对概率时，结果注明不适用，不假造100%。

```bash
bash 03_compare.sh --check-only
bash 03_compare.sh
bash 04_collect.sh
```

已选择的模块会按实验样品分别导出。比较结果在 `results/comparison_时间/样品/`；04集中到 `最终结果/实验比较/`。ANN-PRA在其中的 `module_exports/ann_pra/`。

## 2. 单独做ANN-PRA，或另拿一份碳谱来检查

```bash
# 读取项目现有实验表，单候选/多候选都可
bash 03_compare.sh --annpra-only

# 单独指定另一份实验数据，不改job.json或原实验表
bash 03_compare.sh --annpra-only --experiment experiment_new.csv --assignments assignments_new.csv

# 只检查数据和已有屏蔽，不生成结果
bash 03_compare.sh --annpra-only --experiment experiment_new.csv --assignments assignments_new.csv --check-only
```

结果独立放在 `results/annpra_时间/样品/module_exports/ann_pra/`，同时保存当次输入和哈希。集中副本在 `最终结果/ANN-PRA后期比较/`；再次运行会新建版本，保留旧结果。一个候选也会运行真实作者网络，输出两类分数和分类，而非候选间归一化概率。

ANN-PRA至少需要4条不同的碳信号；不要求氢谱，也不要求填写STS专用的carbon_type。模板的hybridization仍需填sp2或sp3。不要复制同一信号来凑数。

## 3. 表怎么填

实验CSV：

```csv
signal,nucleus,ppm
C1,C,39.35
C2,C,79.37
C3,C,77.99
C4,C,53.94
```

归属CSV（候选ID必须与job.json一致，下列数据仅演示格式）：

```csv
candidate,signal,atoms,hybridization,carbon_type,heavy_atom
candidate_A,C1,1,sp3,,
candidate_A,C2,2,sp3,,
candidate_A,C3,3,sp3,,
candidate_A,C4,4,sp3,,
```

上例适用于ANN-PRA单独比较；如果同时做STS，还应按实际结构填写carbon_type等字段，见[模块说明](MODULES.md)。计算原子号应核对本项目 `原子编号对照.csv` 或 `sampling/atom_map.json`。同一甲基的3H作为一个观测；不把静态计算中3个氢的位移差异当成3条独立实验矛盾。

## 4. 输出中的工作簿

`annpra_report.xlsx`有六页：

|页|用途|
|---|---|
|结果|每个候选的误差、网络两类分数、分类和超范围提示|
|逐碳对照|原子归属、原始屏蔽、实验位移和各参考下的计算位移|
|描述符|送入网络的18个统计量|
|填写实验|空白ppm列，信号号已列出；按真实谱填写|
|填写归属|候选ID和计算碳原子号已列出；核对归属并填写sp2/sp3|
|说明|使用方法、参考口径和局限|

没有实验表时，结果页和描述符页暂留空，其他模板仍会生成。也会输出 `experiment_annpra.template.csv`、`assignments_annpra.template.csv`。可以从工作簿两张填写页分别另存为UTF-8 CSV，或直接编辑这两个CSV模板。不要把计算位移填成实验值。

工作簿是结果快照；修改Excel不会自动重新计算神经网络。保存正式CSV后再运行03，原始CSV/JSON与网络哈希一并保留。

## 5. 哪些情况不能直接后处理

- **没有第04套屏蔽**：默认停止并提示，不自动排队。若明确要用已有01或02分支探索，可加 `--annpra-method 01` 或 `02`；协议会标明级别不同，不会伪装成训练级别。03的STS分支不用于该外推入口。
- **还在计算或回执/哈希不匹配**：先解决计算状态或数据来源，不绕过校验。
- **不足4条碳信号、重复信号或原子重复归属**：修正真实输入，不能生成有效网络判读。
- **没有实验J**：计算J和标度表照常输出，dJ实验比较继续等待数据。

ANN-PRA分数不是结构正确概率；网络统计按作者方法排序配对，不能拿它代替逐原子归属验证。单候选的高分类分数也不能排除未计算的近似异构体。
