# V4.2 脚本、配置与输入输出参考

## 用户入口

| 入口 | 输入 | 结果 |
|---|---|---|
| `00_new_project.sh` | 显式候选结构、项目电荷/多重度、任务预设与预算，或 `--from-export studio_export.json` | 固定计算配置并创建项目 |
| `01_submit.sh` | `project.ini`、输入结构、站点配置 | 预检、提交与作业回执 |
| `02_status.sh` | 项目配置与现有阶段回执 | 实时状态、结果总览与过程文件索引 |
| `03_compare.sh` | 完成的计算结果、实验表及归属。可用 `--check-only` 先验证 | 样品独立的比较结果与输入快照 |
| `04_collect.sh` | 已产生的过程和结果 | 更新文件索引、构象布居与模块汇总 |

Web Studio 可枚举或导入候选，导出同序 SDF/PDB、实验峰表和建项选项。任务预设包括 `ann_check`、`economy_nmr`、`standard_nmr`、`full_nmr`、`full_evidence`、`conformers_only`，也支持 `custom`。

已完成项目可在底座一致的情况下追加支持的 NMR、ANN-PRA、J 或 ECD 分支。`01_submit.sh` 复用已有构象优化、频率、布居及保留的性质结果。实验文件与绘图设置由 `03_compare.sh` 使用。详见 [模块与预设](MODULES.md)。

## 内部脚本

| 文件 | 职责 |
|---|---|
| `project_console.py`、`init_project.py` | 新建项目、导入 Studio 清单、同步 INI、管理项目入口 |
| `cluster_config.py`、`run_nmr.pbs`、`submit.sh` | 加载站点配置、软件预检、提交及锁、现场日志 |
| `sampling.py` | Open Babel 输入转换，CREST 3 iMTD-GC，SDF 参考图校验，分池 GFN2 精修，isostat 聚类和簇来源记录 |
| `nmrflow.py` | 配置、回执及计算身份，默认 ORCA B97-3c 优化和频率，wB97M-V/def2-TZVP 单点，Shermo 布居和光谱分支 |
| `protocol_options.py`、`module_options.py` | 任务预设、构象预算、NMR 方法、附加模块及后处理选项 |
| `postprocess.py`、`nmr_assignment.py` | 加权屏蔽、显式或自动归属、逐核种拟合和 DP4+/STS |
| `experiment_batch.py`、`diagnostic_report.py` | 样品发现、配对、输入快照与离线报告 |
| `coupling.py`、`ecd.py`、`spectrum.py` | Bally/DU4、ECD 和理论核磁谱的导出 |
| `project_views.py` | 汇总实际文件、样品结果与显示索引 |
| `tools/build_release.py` | 生成源码包、过滤后的运行包和 Linux 资源包 |

## 配置与模板

- `config/cluster.json` 保存站点路径与 PBS 设置。`project.ini` 保存任务选择、物理模型及实验表引用。`job.json` 是各脚本使用的生效配置。
- `03_orca_opt_tem1.inp`、`03_orca_opt_tem2.inp`、`04_orca_freq_tem.inp` 配置 ORCA 优化/频率，`05_tem.inp` 配置单点。选择 Gaussian 优化时用备用 `03_tem*.gjf` 和 `04_tem.gjf` 模板。
- `06_tem01_nmr.gjf` 至 `06_tem03_nmr.gjf` 是 NMR 01–03，`09_annpra_nmr.gjf` 是气相 04。J 用 `08_coupling_fc.gjf` 与 `08_coupling_du4.gjf`，ECD 用 `07_tem*_ecd.gjf`。
- `calibration.json` 保存固定校准参数。实验表可在量化结束后补填，多个样品的 J/ECD 可用专属表或显式共享。

默认采样为 CREST GFN-FF + GFN2，ALPB 跟随共用溶剂，刚性预算档的 GFN2 窗口为 5 kcal/mol，最多送 10 个构象做 DFT。精修的优化/频率默认气相，ORCA 单点默认 CPCM。NMR 01–03 默认 IEFPCM 与 G09Defaults，方法 04 保持气相。软件路径和资源设定以实际站点为准。

```bash
bash 00_new_project.sh /path/to/project \
  --inputs /path/to/A.sdf /path/to/B.sdf \
  --charge 0 --multiplicity 1 --task-preset economy_nmr
```

更多参数见 [简明操作手册](QUICKSTART_V2.md) 和 [输出位置](OUTPUTS.md)。
