# V4.5 共用溶剂设置

建项时按提示选溶剂，直接回车默认氯仿。也可在计算开始前编辑 `project.ini`：

```ini
[方案]
clustering_profile = coarse
nmr_profile = legacy_pcm_g09
solvent = chloroform
```

例如换DMSO填 `solvent = dmso`，甲醇填 `methanol`。命令行建项支持 `--solvent dmso`，其他操作仍用01–04。

|编号|溶剂|INI名称|常见别名|
|---|---|---|---|
|1，默认|氯仿|`chloroform`|`CDCl3`、`CHCl3`|
|2|二甲基亚砜|`dmso`|`DMSO-d6`|
|3|甲醇|`methanol`|`MeOH`、`CD3OD`|
|4|丙酮|`acetone`|`acetone-d6`|
|5|水|`water`|`D2O`|
|6|乙腈|`acetonitrile`|`MeCN`、`CD3CN`|
|7|吡啶|`pyridine`|`C5D5N`，需将 `sampling_solvation` 设为 `none`|
|8|二甲基甲酰胺|`dmf`|`DMF-d7`|
|9|苯|`benzene`|`C6D6`|
|10|四氢呋喃|`thf`|`THF-d8`|
|11|二氯甲烷|`dichloromethane`|`DCM`、`CD2Cl2`|

氘代名称会映射到对应非氘代溶剂的连续介质参数，不额外模拟氘代同位素效应。未知名称会报错，不会静默回退。

## 哪些步骤跟着改

|步骤|共用溶剂的作用|
|---|---|
|ORCA单点能|加入 `CPCM(所选溶剂)`，默认 `CPCM(chloroform)`；保持wB97M-V/def2-TZVP、def2/J和RIJCOSX|
|NMR 01–03|替换Gaussian的 `SCRF` 溶剂名称；保留所选IEFPCM/SMD和G09/G16设置|
|NMR 04 / ANN-PRA屏蔽|气相模板保持原样，不加入SCRF或CPCM|
|共同构象布居|使用新的溶剂单点能与原气相频率热校正，所以权重及加权后的第四套数据也可能改变|
|CREST 3 采样|默认 ALPB 使用共用溶剂。设为气相时不启用 ALPB。|
|优化、频率|默认气相。选择 ORCA 且将优化溶剂化设为 CPCM 时，跟随共用溶剂。|
|J、ECD|自身输入保留独立设置；共用构象和权重会沿用更新后的结果|

ORCA的CPCM和Gaussian的IEFPCM/SMD是不同实现，不应把“同一溶剂”写成“同一溶剂模型”。ORCA设置依据[官方隐式溶剂文档](https://www.faccts.de/docs/orca/6.1/manual/contents/essentialelements/solvationmodels.html)，Gaussian关键词见[SCRF说明](https://gaussian.com/scrf/)。

## 提交前检查

查看 `计算方案.md`，以及 `参数预览/` 中的ORCA与NMR模板。例如选择DMSO后：

```text
ORCA：! ... CPCM(dmso)
NMR 01–03：SCRF=(IEFPCM,Solvent=DiMethylSulfoxide) G09Defaults
NMR 04：气相，无SCRF
```

`nmr_profile` 若选SMD/G16，前三套仍用该模型，只替换溶剂。ORCA的CPCM设置不随NMR模型选项切换。

溶剂写入计算身份、输入哈希、ORCA回执和比较结果。已有计算记录后修改溶剂会被拒绝，要换条件请新建项目。旧版 `job.json` 没有 `orca_solvation` 标记时仍保留气相ORCA语义；不要覆盖旧项目的固定程序来续跑。

## 后期比较

方法 03 的 STS 已接入三套原生校准表。氯仿使用 CDCl₃ 表，甲醇使用 CD₃OD 表，DMSO-d₆ 使用代码中标识为 `DMSO` 的表。丙酮、水、乙腈、苯、四氢呋喃和二氯甲烷继续使用 CDCl₃ 表做探索比较。结果会记录实际计算溶剂和校准差异。DP4+ 的条件差异独立记录，方法 04 使用气相参数。
