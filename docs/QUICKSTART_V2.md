# Auto ConfoNMR V4.6.0 简明操作手册

工作台第 4 步选择标定档，新项目默认 B97-3c / STX150，覆盖方法 01、02、04 的 DP4+。使用 `bash 03_compare.sh --calibration official` 可临时按官方参数复核。非螯合可交换氢默认排除，规则见 `workflow/docs/POSTPROCESS.md`。

项目中的 `使用说明.md` 是此手册的副本。V4.6.0 沿用 CREST `iMTD-GC`、OpenConf 补采、GFN2 精修和默认的 ORCA B97-3c 优化。每个项目带自己的固定程序和站点配置，升级安装不原地改变已有项目。柔性多羟基体系可在 Studio 启用「多氢键分层选帧」，调节补充名额和频率前单点能窗。详见 [多氢键方案](POLYOL_V432.md)。

PBS、Slurm 或 Linux Local 项目最后一批候选完成后自动后处理。有实验峰表和归属时生成实验比较。实验输入待补时生成计算预测诊断报告，入口记录在 `最终结果/最新_预测报告位置.txt`，可查看已启用模块的可用数据。DP5 等待独立归属的 ¹³C 实验峰。补齐实验数据后运行 `03_compare.sh` 生成新比较，复用已有量化结果。

已有方法 01 时，用 `bash 01_submit.sh --append-methods 02` 补算 02，另加 `--dp5` 可同时启用 DP5。已有方法 02 时，只需 `bash 03_compare.sh --dp5`。新建单候选时，`ann_check` 只用方法 04 做 ANN-PRA；`dp5_check` 独立计算方法 02。

## 1. 准备软件与候选结构

首次安装时在目标 Linux 选择 PBS、Slurm 或无外部调度器的 Local，填写程序目录的 `config/cluster.json`。Local 可用 `python cluster_config.py init-local` 生成候选配置；任何后端都先跑 `python cluster_config.py doctor --json`。站点需要 Gaussian `g16` 与 `formchk`、ORCA 与匹配的 OpenMPI、CREST、xTB、Shermo、Open Babel 及资源包的 isostat。NMR 模式需要上游 DP4+ 和 STS 工作簿。推荐用 `environment.yml` 准备 Python、RDKit 与 OpenConf。详细安装步骤在程序的 `docs/MIGRATION.md`，已建项目也可在 `workflow/docs/` 查看。

每个候选提供一个含氢、元素列和键连的三维 PDB。核对质子化状态、电荷和立体构型。所有候选共用总电荷和多重度。

## 2. 在 CLI 或 Studio 建项目

- 交互建项用 `bash 00_new_project.sh`，输入项目名和 PDB 目录并确认候选。
- 本机工作台用 `python web_studio.py`。可以检查 SMILES、设置联动翻转组、混编自定义候选、解析位移和预览诊断报告。要在另一环境运行时，先保留整个导出目录，再用以下命令导入新项目。

```bash
bash 00_new_project.sh /path/to/new_project --from-export /path/to/export/studio_export.json
```

| 选项 | 默认值与可选项 |
|---|---|
| 基础计算 | 默认 NMR。也可选快速构象的 GFN2 电子能布居，或精修构象的自由能布居。 |
| 附加性质 | NMR 可加 ANN-PRA，NMR 或精修构象可加 J、ECD。 |
| 采样 | 默认 GFN-FF `iMTD-GC` 与 GFN2 精修，可选纯 GFN2 快筛。OpenConf 补采默认开。 |
| 优化 / 频率 | 默认气相 ORCA B97-3c。还可选 ORCA r2SCAN/def2-SVP-D4、r2SCAN-3c 或 Gaussian。 |
| 共用溶剂 | 氯仿默认。另有 DMSO、甲醇、丙酮、水、乙腈、苯、THF、二氯甲烷。用于 CREST ALPB、ORCA CPCM 单点和 NMR 01–03。 |
| DFT 预算 | 极刚性 6 / 4.0、刚性 10 / 5.0（默认）、柔性 15 / 5.0、高柔性 25 / 6.0，分别为构象数与 GFN2 窗口（kcal/mol）。可自定义，构象数 `0` 表示不限。 |
| NMR 方案 | 默认 IEFPCM + G09Defaults。还可选 IEFPCM/G16、SMD/G16。ANN-PRA 方法 04 保持气相。 |
| 导出数量 | 默认前 6 个构象。 |

## 3. 核对参数、提交和看进度

打开 `project.ini`、`计算方案.md`、`参数预览/`，核对候选、溶剂、预算、核数、内存和模块。配置用 UTF-8，已有计算的项目应另建以改变科学条件。实验表与导出数量可以稍后更新。

```bash
bash 01_submit.sh
bash 02_status.sh
```

记下完整作业号，查看 `实时进度.html`、`运行日志/submit_*.log` 与 `运行日志/run_*.log`。Local 可用 `bash 01_submit.sh --foreground` 前台运行；其后台排队及完整记录也可查 `.local_jobs/`。需要取消时，在项目根执行 `python workflow/project_console.py cancel . --job-id '<完整作业号>'`。Gaussian/ORCA 正文位于 `过程文件/`。发生失败先保留日志并核对队列；遇提交结果未核实，不要直接重试。相同或交叠候选由候选锁保护。

## 4. 填写实验数据与比较

| 目的 | 正式文件 |
|---|---|
| 位移比较 | `experiment.csv` 与 `assignments.csv`。多样品用 `experiment_样品.csv`，优先使用配套 `assignments_样品.csv`。 |
| J 误差 | `experiment_j.csv` 和 `assignments_j.csv`。填写 `signed` 或 `magnitude`，同碳 CH₂ 用 `bond_count=2`。两表可选填 `du4_class`。 |
| ECD 实验叠加 | `experiment_ecd.csv`，两列为 `wavelength_nm,delta_epsilon`。 |

复制项目自带的 `.template.csv` 生成正式实验表。位移和耦合原子号按 `sampling/atom_map.json` 中的 1-based 计算原子号填写，等价原子用分号分隔。

```bash
bash 03_compare.sh --check-only
bash 03_compare.sh
bash 04_collect.sh
```

位移比较保存每个样品的输入快照、工作簿、误差和离线 `诊断报告.html`。在选择自动归属时可加 `--auto-assign`。已有气相方法 04 数据时，`bash 03_compare.sh --annpra-only` 可以独立判读。仅一个候选时查看误差和所选模块，多个候选才比较相对概率。缺少 ¹³C 或 ¹³C 不足三条时，报告会标记 STS 跳过。

J 使用各自独立基组。一般 H–H 看 `J_comparison_bally.csv`，同碳 CH₂ 看 `DU4_comparison.csv`。留空的 DU4 类别采用结构建议，通用类需人工复核。两轨误差指标分别收录在 `J_summary_metrics.json`。ECD 的实验叠加单位为 nm 与 L mol⁻¹ cm⁻¹。

## 5. 保存与续查

`04_collect.sh` 汇总 `最终结果/`、`results/` 的比较快照和各模块导出。长期复核宜保存完整项目，包括位于 `过程文件/` 内的构象、权重、输入输出与回执。覆盖告警表示入选 NMR 构象的布居低于项目目标，范围为已验收的计算集合。

03 若提示候选产物缺失或摘要不符，先看 02 和对应候选的原始记录。遇到锁占用时核对 owner 记录及队列状态，确认相关进程结束后再按需要解锁。旧版采样、资源及旧 J 统计以其项目快照和版本记录为准。
