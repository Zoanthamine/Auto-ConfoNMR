# RC2 接入 StereoCheck v0.3
## 计划
保留 Fast 布居计算中间数据。正式报告和候选详情使用 v0.3，展示实际模型、各档上下界、原始分档与复核结论。验收 Fast、Acc、双档和域外分支，保存修改前备份。无量化任务。
## 实施
接入 experiment_batch 与诊断报告，Fast 中间计算迁到 population/fast_reference，主结果保持 module_exports/stereocheck。新增三模式离线验证。
## 验收通过
Fast、Acc、双档对 fus_01 均为残差较低，fus_02 均为优先复核。双档总报告验证了主模型、说明和布居区块，原 RC2 J 测试通过。新导出的比较使用 v0.3，历史包未更新。
## Git 同步计划与修改
基于 codex/v5.0-rc2 的 d71defd 同步评分、布居敏感性、J 配对、诊断报告和验证脚本。保留仓库 Python 3.12 说明，排除本地实验数据与导出物。
同步副本通过 J 回归与独立 fus 三模式回放。
