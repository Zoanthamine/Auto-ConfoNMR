# V4.2 输出路径、命名与日志

`00_new_project.sh` 创建的新项目将过程文件写入项目下的 `过程文件/`。真实软件输入、日志和检查点留在各候选及构象目录，`04_collect.sh` 汇总结果与索引。

```text
项目/
  inputs/
    candidate_A.sdf
    candidate_A.pdb
  过程文件/
    candidate_A/
      sampling/
        input.xyz
        molecule.mol2
        atom_map.json
        sampling.json
        crest_gff/ 或 crest_gfn2/
        gfn2_crest/
        gfn2_openconf/          # 有 OpenConf 池时生成
        gfn2/                   # isostat 输入、日志与聚类结果
        gfn2.xyz
      conformers/c0001/
        opt1/Orca_opt_candidate_A_C0001_A01.inp
        opt1/Orca_opt_candidate_A_C0001_A01.log
        freq/Orca_freq_candidate_A_C0001.log
        sp/Orca_sp_candidate_A_C0001.log
        nmr01/ 至 nmr04/        # 仅生成启用的 NMR 分支
        coupling/
        coupling_du4/
        ecd01/ 至 ecd03/
      shermo/
      conformers.json
      state.json
    exports/
    module_exports/
  results/comparison_<时间>/
    _inputs_<样品>/
    <样品>/
      comparison_results.json
      信号误差.csv
      诊断报告.html
      module_exports/
  运行日志/
  文件索引.csv
```

- `sampling.json` 包含参考图、各阶段帧数、结构过滤、OpenConf 回退与 `source_summary.gfn2_true_sources`。后者逐簇列出达到代表的 CREST/OpenConf 帧索引，及仅 CREST、仅 OpenConf、两池均达到的汇总。`atom_map.json` 把输入原子顺序映射到计算编号，`molecule.mol2` 记录传给后续工具的连接图。SDF 优先提供参考键级和形式电荷。高级 XYZ 直入时采样记录标为 `external_xyz`。
- `Orca_opt`、`Orca_freq` 和 `Orca_sp` 是优化、频率和单点的文件名前缀，正文为 `.log`。选择 Gaussian 优化时相应前缀为 `Gau_opt` 和 `Gau_freq`。`opt1/`、`opt2/` 等保留不同尝试的输入、输出和回执。
- `nmr01` 是 B3LYP DP4+，`nmr02` 是 mPW1PW91 DP4+，`nmr03` 是 wB97XD STS，`nmr04` 是气相 mPW1PW91 的 ANN-PRA / DP4+。`coupling` 和 `coupling_du4` 分别保存 Bally–Rablen 与 DU4 的原始量化文件，`ecd01` 至 `ecd03` 保存选用的 TDDFT 分支。
- `03_compare.sh` 为每个样品保存比较和输入快照。未配对的 J/ECD 样品保留理论输出及 `unpaired_for_sample` 状态。`最终结果/附加模块/` 汇总项目级附加模块，样品级结果以独立比较目录为准。已有的比较批次会保留。
- PBS 总日志位于 `运行日志/run_*.log`，提交日志为 `submit_*.log`，样品比较日志为 `compare_*.log`。根据总日志定位阶段，再检查该阶段的原始输出和 `receipt.json`。

历史工程使用其固定的程序与路径布局。更多信息见 [V4.2 简明操作手册](QUICKSTART_V2.md) 和 [任务模块说明](MODULES.md)。
