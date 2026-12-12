# V4.2 自动化运行过程

```mermaid
flowchart TD
  accTitle: PBS 提交与结果流
  accDescr: 固定的项目配置经预检后拆批执行，所有候选验收后才比较并收集结果。
  setup["00 或 Studio 建项"] --> queue["01 校验与 PBS 提交"]
  queue --> search["逐候选 CREST iMTD-GC、OpenConf 与 GFN2"]
  search --> refine["DFT 优化、频率、ORCA 单点"]
  refine --> output["Shermo 布居及所选性质"]
  output --> check["校验候选完成态与产物摘要"]
  check --> compare["03 多样品比较与模块汇总"]
  compare --> archive["04 收集结果和历史批次"]
```

## 建立固定项目

`project_console.prepare()` 从 PDB 及所选方案创建独立项目，复制程序及所需资源，生成 `workflow/cluster_runtime.sh`、`job.json`、`project.ini`、参数预览、四个入口和 `程序版本SHA256.json`。Web Studio 的 `studio_export.json` 可通过 `00_new_project.sh <新项目路径> --from-export <配置路径>` 导入。构象预算、采样引擎、共用溶剂和模块选择会随导出配置保存。

## 提交与候选互斥

01 先检查队列与提交记录，再同步配置和执行预检。PBS 提交传入绝对 `JOB_CONFIG`。多批或部分完成时传入冒号分隔的候选子集。运行脚本锁定同一配置与批次，Python 按候选 ID 顺序获取候选级锁。交叠候选会发生互斥，独立子集可以并行。后处理另持项目级锁并再次核验候选完成态。

PBS 在分配内验证单节点 CPU 槽位和内存余量。采样和工具标准输出进入 `运行日志/run_*.log`，Gaussian/ORCA 正文保存在各计算阶段的独立日志，事件索引保留起止和返回值。

## 候选内部与重跑

Open Babel 转换并保留原子映射。采样阶段按 CREST GFN-FF 或纯 GFN2 `iMTD-GC` 路径运行，校验键连、手性和 E/Z，筛选后的帧经过 GFN2 精修、聚类。再用 GFN2 能窗与预算选择构象，使用稳定 ID 相互索引。默认 ORCA B97-3c 优化，验收几何后 SP 和频率筛选，以第一个确认的极小值为 SP 窗口基准。Shermo 求布居，入选构象计算所选性质。

| 记录 | 用途 |
|---|---|
| `sampling/sampling.json` | 采样档位、引擎、实际能窗、回退、参考图及筛选记录。 |
| `sampling/receipt.json` | 源输入和最终集合哈希。 |
| 各阶段 `receipt.json` | 量化输入输出摘要、状态及验收依据。 |
| `conformers.json` | 构象 ID、能量、权重、频率、选择及覆盖率。 |
| `state.json` | 候选配置身份、状态及 `conformers_sha256`。 |
| `提交记录.json`、`workflow/submissions.tsv` | 作业号、提交历史和候选子集。 |

哈希有效的已完成阶段可以复用。已有计算记录的科学条件改变时需新建项目。候选产物缺失或 SHA-256 不匹配时，01 将它列为待处理，03 停止并报告。未完成的采样保留现场以便诊断。

发现锁占用时先核对 owner 里的主机、PID 和 PBS 作业号。`nmrflow.py unlock job.json --candidate <ID>` 按候选解锁，省略 ID 时检查所有工作流互斥锁。正常解锁保留活跃所有者的锁。

## 后处理和归档

02 刷新进度与文件索引。03 验证实验表，按样品分别保留输入、比较结果及离线诊断报告。J 和 ECD 采用独立实验表，报告保存本批次的摘要。04 更新构象和模块视图，以及已完成的比较快照和归档索引。原始量化文件保存在项目的 `过程文件/`，备份完整项目可同时保留复核所需的日志、配置和程序版本。
