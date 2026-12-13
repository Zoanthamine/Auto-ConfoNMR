# Auto-ConfoNMR 亚甲基（CH₂）归属与 J/NOE 诊断规范（V4.3）

本规范定义 V4.3 起对非对映异位亚甲基（`CH₂`）两氢在化学位移评分、物理归属锁定以及 J 耦合 / NOE 诊断对照中的统一行为。

---

## 一、核心原则

1. **基准模型统一编号**：实验峰与对比输出统一映射为基准候选的 1-based 模型编号，例如 `C3`、`H2`、`C3-Ha`、`C3-Hb`、`C7-Me`。对完整成对的亚甲基氢峰，实验高 ppm 峰记为 `C{c}-Ha`，低 ppm 峰记为 `C{c}-Hb`。
2. **位移与立体信息分离**：
   - 常规 1D / HSQC 通常只能区分同一碳上的高 ppm 峰与低 ppm 峰，无法确定空间上的 `pro-R` / `pro-S`；
   - 当已有明确的 `³J` 或 NOESY/ROESY 立体归属证据时，物理证据优先级高于计算化学位移排序。
3. **逐方法独立按位移高低排序**：在 `shift_rank` 模式下，每个 NMR 计算方法（`01` / `02` / `03` / `04`）均使用**各自方法自身的 Boltzmann 加权 ¹H 屏蔽值**独立决定 `Ha / Hb` 对应关系，不再用单一方法（如 Method 02）的排序强套其他方法。

---

## 二、`ch2_pairing` 三态配置与位点锁定

在 `project.ini` 的 `[对比]` 段及 `job.json` 中使用 `ch2_pairing` 与 `locked_ch2_sites` 控制（修改这两项后处理配置**不会**使已有 DFT 计算缓存失效）：

| 配置值 | 含义 | 适用场景 |
| :--- | :--- | :--- |
| `shift_rank`（默认） | 未锁定的完整 CH₂ 双峰按**各方法自身**计算屏蔽高低逐候选独立配对（`Ha↔Ha`、`Hb↔Hb`） | 常规仅有 1D/HSQC、无立体归属证据时的通用默认模式 |
| `strict_assigned` | 所有位点严格保留 `assignments.csv` 给出的物理原子编号，不按计算位移重排 | 全分子或主要位点已完成 ³J / NOESY 立体指认 |
| `min_mae_legacy` | 保留 V4.2 遗留的最小 ¹H 拟合 MAE 几何穷举交换逻辑（含前后排序反转偏倚警报） | 仅用于兼容历史 `auto_swap_diastereotopic = true` 项目 |

### 1. 位点级物理锁定

即使全局采用 `ch2_pairing = shift_rank`，对已有明确立体证据的个别亚甲基仍可单独锁定（物理归属不被位移秩改写）：

- **方式 A（项目配置锁定）**：在 `project.ini` `[对比]` 中填写 `locked_ch2_sites = C3, C7`（支持写基准模型的 `C3` 或裸碳号 `3`，逗号/分号/空白分隔）。
- **方式 B（逐行归属表锁定，兼作后续 Web Studio 填表协议）**：在 `assignments.csv` 增加可选列 `ch2_lock`；当某 `CH₂` 的任一行填为 `true` / `1` / `yes` / `locked`（不区分大小写）时，该 `CH₂` 位点在所有方法均严守输入物理原子。

### 2. 交换不变审计（`ch2_shift_audit.csv`）

不论评分采用 `shift_rank` 还是 `strict_assigned`，`ch2_shift_audit.csv` 始终以**原始物理归属**为基准计算：
- `center_error_ppm`：CH₂ 两氢平均位移误差 `((δ_calc,low + δ_calc,high) - (δ_exp,low + δ_exp,high)) / 2`（**交换不变**）
- `gap_error_ppm`：CH₂ 两氢裂分间隔误差 `(δ_calc,high - δ_calc,low) - (δ_exp,high - δ_exp,low)`（**交换不变**）
- `assigned_mae_ppm` vs `ranked_mae_ppm`：原始物理配对误差与高低重排误差的对比，用于识别"靠互换两氢掩盖环境错误"的候选。

---

## 三、J 耦合与 NOE 诊断的方案 A（实验峰对照 + 置信度门控 + 空间同侧对照）

在无实测氢归属或只分高/低 ppm 峰时，`J_diagnostic_pairs.csv` 与 `noe_diagnostic_pairs.csv` 采用**方案 A**：

1. **保留 `Ha/Hb` 实验峰对照视角**：当实验端能分辨高/低 ppm 峰时，用户可直接按高 ppm 峰（`Ha`）或低 ppm 峰（`Hb`）对照预测 `J` 与 NOE 有效距离 `r_eff`。
2. **位移差置信度门槛（`0.20 ppm`）与跨方法一致性校验**：
   - 计算该 CH₂ 在所有参与对比候选中的最小 ¹H 位移差 `ch2_delta_ppm_min = min(|δ_calc,Ha - δ_calc,Hb|)`。
   - 若 `ch2_delta_ppm_min < 0.20 ppm`（落入 DFT ¹H 计算误差带内），或不同 NMR 方法计算出的 `Ha/Hb` 高低顺序互相矛盾，则将该位点标为 `ch2_order_confidence = low`。
   - **Top 榜单保护**：`ch2_order_confidence = low` 的诊断对在 `J_diagnostic_pairs.csv` / `noe_diagnostic_pairs.csv` 中自动排在真实高置信度对之后，避免由 0.05 ppm 计算误差导致标签翻转而制造出假 `ΔJ` / `Δr` 霸占榜首；在 HTML 报告中对应行以柔和灰底标示。
3. **同表并列空间物理对照（`spatial_j_summary` / `spatial_r_summary`）**：
   - 当某 CH₂ 出现候选间空间翻转（即某候选的高位移氢与另一候选的高位移氢并非同一空间拓扑侧原子）时，诊断表同栏给出**按空间拓扑同侧对齐的真实 `J` / `r_eff` 与真实差值**（`spatial_delta_j_max_hz` / `spatial_delta_r_angstrom`），帮助研究者区分"真实构象差异"与"位移顺序翻转带来的联合峰差异"。
