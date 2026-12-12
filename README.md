# Auto-ConfoNMR

Auto-ConfoNMR 面向天然产物及其他有机分子的结构鉴定。它将候选生成、构象搜索、量化计算与核磁证据汇总到同一套工作流。可用它检查一个候选与实验谱是否相容，也可对多个候选进行比较。

**当前发布版为 V4.3.2。** 运行源码、配置样例和完整手册位于 [V4.3.2 发布分支](https://github.com/Zoanthamine/Auto-ConfoNMR/tree/codex/v4.3.2)。

## 从建项到看报告

1. **本机建项。** 在 Web Studio 导入 SMILES、MOL、SDF 或 PDB，渲染带计算编号的分子。可枚举手性或 E/Z 候选，核对原子对应关系，录入实测峰与归属。分子生成后，工作台结合刚柔性、供氢基团、候选数量和溶剂给出任务与预算建议，由用户选择。
2. **集群计算。** 将 Studio 导出的结构和 `studio_export.json` 导入 Linux/PBS 项目。按所选预设进行 CREST 构象搜索、聚类、ORCA 优化与能量计算，并用 Shermo 生成自由能布居。随后计算所选 NMR、J 耦合或 ECD 项目。
3. **离线读报告。** 打开 `诊断报告.html`，查看适用的 DP5、ANN-PRA、DP4+、STS、位点残差、2D 原子编号、可旋转的 3D 构象、J／NOE 及模拟谱。实验数据未齐时，同一个诊断入口先展示已完成的计算结果，如模拟谱。补齐实验峰表和归属后运行 `03_compare.sh` 更新比较。

## 按问题选任务

| 你想解决的问题 | 适用入口 |
| --- | --- |
| 先看构象与布居 | `conformers_only`，可选快速 GFN2 电子能布居或 DFT 自由能布居，并导出 XYZ 和布居表 |
| 快速体检一个结构 | `ann_check`，方法 04 的气相屏蔽与 ANN-PRA |
| 用已归属碳谱体检 | `dp5_check`，方法 02 的 ¹³C 屏蔽与 DP5，每个合格候选独立评分 |
| 对照多个结构 | 经济或标准核磁预设，按已有实验数据比较方法 01／02 的 DP4+ 与方法 03 的 STS |
| 按额外证据区分候选 | 全核磁或全证据预设，按需加入 J 耦合、NOE、模拟核磁谱和 ECD |

DP5 使用单候选构象环境、计算屏蔽及已归属的实测 ¹³C 峰。已有方法 02 时，DP5 可在后处理运行。方法 02 本身的计算成本高于快速质检使用的方法 04。DP5 模型适用性与未评分原因会逐候选记录；DP4+ 可用于多候选的相对排序。模拟 ¹H 谱在有适用 J 数据时可显示一级裂分。

未锁定归属的 CH₂ 双氢按位移在同一个碳下配对，较高位移记为 `Cn-Ha`，较低记为 `Cn-Hb`。位移、J 和 NOE 使用同一套计算模型标签；有独立证据的位点可锁定归属。

## 多氢键优化

对柔性多羟基、多供体体系，可启用多氢键方案。典型预算为每候选 15 帧，其中 10 帧保留低能构象，5 帧补充不同的氢键拓扑和骨架构象。GFN2 能量窗默认 5.0 kcal/mol，总数及补充名额可调整。分层选择及排除原因会保留在构象记录中。

| 阶段 | 多氢键方案默认设置 |
| --- | --- |
| 采样 | CREST／GFN2，溶剂支持时使用 ALPB |
| 优化与频率 | ORCA B97-3c／CPCM |
| 单点能 | ORCA ωB97M-V／def2-TZVP／CPCM |
| 布居 | Shermo qRRHO，298.15 K，低频截断 100 cm⁻¹ |
| 核磁 | 已选方法 01–03 默认 IEFPCM，方法 04 始终为气相 |

先优化、去重并算单点。以通过频率验真的最低单点电子能为基准，超过默认 4.0 kcal/mol 的构象退出后续频率和 NMR 阶段。比较时可用已有屏蔽检查 Gibbs 布居、电子能布居及自由能扰动对候选排序的影响。见 [多氢键设置与原理](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/codex/v4.3.2/docs/POLYOL_V432.md)。

## 安装与运行

```sh
git clone --branch codex/v4.3.2 https://github.com/Zoanthamine/Auto-ConfoNMR.git
cd Auto-ConfoNMR
conda env create -f environment.yml
conda activate confonmr_v4
python web_studio.py
```

本机工作台通过本地浏览器访问。集群端按站点配置接入 Gaussian、ORCA、CREST、Shermo、Open Babel、Open MPI 与所需资源。DP5 需要独立校验的 `qml` 后端与官方统计资源。见 [部署与迁移](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/codex/v4.3.2/docs/MIGRATION.md)及 [DP5 配置](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/codex/v4.3.2/docs/DP5_SINGLE_PREVIEW.md)。

```sh
bash 00_new_project.sh /path/to/new_project --from-export /path/to/export/studio_export.json
cd /path/to/new_project
bash 01_submit.sh
bash 02_status.sh
```

| 已有结果与下一步 | 在项目目录执行 |
| --- | --- |
| 恢复未完成的原任务 | `bash 01_submit.sh` |
| 已有方法 01，补算方法 02 | `bash 01_submit.sh --append-methods 02` |
| 已有方法 01，补算 02 并启用 DP5 | `bash 01_submit.sh --append-methods 02 --dp5` |
| 已有计算结果，补入实验峰或修改归属 | `bash 03_compare.sh` |
| 已有方法 02，为本轮比较启用 DP5 | `bash 03_compare.sh --dp5` |
| 汇总已有输出 | `bash 04_collect.sh` |

续算和补算会核对结构、采样、溶剂、优化及布居配置，再复用已核验的结果。改变计算底座时请另建项目。旧项目使用建项时冻结的工作流。见 [操作手册](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/codex/v4.3.2/docs/QUICKSTART_V2.md)。

## 原理与许可

实现和校准范围见 [计算原理](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/codex/v4.3.2/docs/THEORY.md)与 [参考文献](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/codex/v4.3.2/docs/REFERENCES.md)。自编程序与文档采用 [MIT 许可](LICENSE)。第三方组件的使用条款见 [许可声明](https://github.com/Zoanthamine/Auto-ConfoNMR/blob/codex/v4.3.2/LICENSE_NOTICE.md)。
