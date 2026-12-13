# DP5 单候选体检预览

工作台的「DP5 单结构质检」预设 `dp5_check` 独立计算方法 02。方法 02 是本流程的 Gaussian 计算配置，产生供 DP5 复用的 ¹³C 屏蔽。与 ANN-PRA 快速质检预设相比，方法 02 需要更多量化时间。

用一个候选的已归属 ¹³C 实验峰、方法 02 各构象屏蔽、坐标和布居，调用 Goodman Lab 的原版 FCHL 与统计计算。无需重跑量化计算。报告把该得分作为独立证据，现有位移、J、NOE 和候选排序各自保留。

## 启用后：比较 → DP5 → 报告

在 Studio 勾选 DP5（须启用 V4 方法 02），或在命令行建项时使用 `prepare … --dp5`。选用含方法 02 的多氢键方案以及 `full_nmr` 或 `full_evidence` 预设时默认启用。可以在建项时取消勾选或用 `--no-dp5`。已有新版工作流的项目可编辑 `project.ini` 的 `[模块] dp5 = true` 后重跑 `03_compare.sh`。DP5 开关独立于量化缓存。

启用后，`03_compare.sh` 和 `nmrflow.py post` 会在比较导出中对每个候选尝试 DP5。请在**运行比较的机器**配置经核验的独立环境。站点管理员可在模板的 `config/dp5_runtime.json` 写入 `python`（可执行文件）和 `upstream`（可信资源目录）两个绝对路径，新建项目会将设置冻结至 `workflow/config/`。临时覆盖时请在同一个 Shell 中设置两个变量。

```sh
export DP5_PYTHON=/path/to/verified/venv/bin/python
export DP5_UPSTREAM=/path/to/verified/Goodman-lab/DP5
bash 03_compare.sh
```

默认读取随工作流冻结的 `config/dp5_goodman_b6cf559.json`。只有更换到另一个已独立核验的官方版本时，才由站点操作者设定 `DP5_PINS`。不自动下载或安装任何运行资源。

每个样品有 `dp5_batch_status.json`；逐候选成功结果在 `dp5_single_<候选ID>.json`。缺独立归属（例如仅有 SELF-02）、方法 02 不完整、等价碳组、超出显式原子数上限等会写明不适用原因。未配置环境、资源指纹不符、后端超时或其他故障也会明确记录，不阻断其余候选及指标的报告生成。每候选单进程封装、默认时限 600 秒，限制数值库线程；官方后端内部最多启动 6 个工作进程。旧项目自带冻结版工作流，不会因为仓库更新而自动改变；可在已有结果的副本上用下方手动方式补做，无需重提作业。

## 手动补算：本地预检

在工作流目录运行：

```text
python dp5_single.py prepare <比较目录> <该候选的conformers.json> <候选ID> <dp5_input.json>
```

本步检查构象清单哈希、方法 02 有效碳归属、逐构象权重和屏蔽加权结果。只输出请求中的一个候选，比较目录可来自单候选或多候选项目。预览要求每条实测峰对应一个碳，碳信号重合或等价原子平均需要另行验证。

## 集群后端

```text
<独立环境的python> dp5_single.py score <dp5_input.json> <可信官方DP5资源目录> <资源SHA256清单.json> <dp5_single.json>
```

SHA256 清单有 `commit` 和 `sha256` 两个字段，后者包含 `DP5.py`、`folded_scaled_errors.p`、`atomic_reps.gz`、`c_w_kde_mean_s_0.025.p` 和 `i_w_kde_mean_s_0.025.p` 五个文件。清单应由已核验来源的官方固定提交生成。原版资源包括 Python 和 pickle，使用独立目录和可信清单。后端需要原版 `qml` 接口，或经兼容验证提供该接口的适配器。

当前原版入口仅对少于 86 个显式原子的完整构象开放。大分子碎片表示需单独验证。本流程的几何、方法 02 和布居与原训练协议有差异，现阶段分数表示探索性的碳谱相容程度。暂无适用于本流程的正确概率阈值。

同一个比较里有多个候选时，对每个候选独立运行一次，将结果分别命名为
`dp5_single_<候选ID>.json`。也兼容旧的 `dp5_single.json`。重新生成诊断报告后会逐候选显示得分或具体状态，并核对每份结果的归属和逐构象屏蔽指纹。没有实验谱，或严格比较缺归属而无法生成完整报告时，`最终结果/` 会留下带时间戳的 DP5 输入待补网页。

```text
python diagnostic_report.py <比较目录>
```
