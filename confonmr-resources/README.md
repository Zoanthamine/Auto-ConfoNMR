# V4.2 Linux 辅助资源包

资源二进制适用于 Linux x86-64。V4.2 推荐将 `software.crest` 指向独立安装的 **CREST ≥ 3.0.2**，配合 **xTB 6.6.1** 及其参数。运行包中保留的 CREST 2.12 及对应源码用于历史复现。软件需要由使用者或管理员按目标环境配置。站点配置详见 [配置字段](../config/README.md)。

| 运行包内资源 | 用途 |
|---|---|
| `bin/xtb` 与 `share/xtb/` | xTB 6.6.1 可执行程序和参数 |
| `bin/Shermo` | Shermo 2.4.1 热化学校正 |
| `isostat` | Molclus 的独立聚类工具 |
| `upstream/DP4plus.xlsx`、`upstream/STS.xlsx` | 原始方法的工作簿接口 |
| `licenses/`、`notices/`、`sources/` | 上游许可、引用说明及对应源码 |
| `SHA256SUMS.txt`、`SOURCES.json` | 包内文件校验与历史来源记录 |

`tools/build_release.py` 从运行包及 Linux 资源包过滤 Sobtop 及其拓扑参数、`multiwfn/`、`optional/molclus/`、`mol2_xyz`、`xyz2QC`，并从运行包过滤 `resources/md01.mdp` 至 `md03.mdp` 和旧 dJ 屏蔽模板。旧资产可在源码历史中查阅。GROMACS、VMD 以及上述历史组件均已退出 V4.2 运行链。

## 配置

保留资源目录层级。把 `config/cluster.json` 的 `resource_bundle` 指向实际资源目录，并将 `software.crest` 设为当前 CREST 的可执行文件路径。`software.shermo` 可指向该目录的 `bin/Shermo`。在 `path_prepend` 声明相应程序搜索路径。生成的项目环境会检测 `share/xtb` 并设置 `XTBPATH`。

```bash
cd /path/to/Auto_ConfoNMR/confonmr-resources
sha256sum -c SHA256SUMS.txt
bin/xtb --version
/path/to/crest-3/crest --version
```

站点还需 Gaussian 与 formchk、ORCA 与匹配的 OpenMPI、Open Babel、PBS 以及按 `environment.yml` 配置的 Python、RDKit 与 OpenConf。绘制 ECD 图时需要 matplotlib，依赖见 `requirements-ecd.txt`。工作簿用于 NMR 项目。辅助二进制的动态库兼容性以目标环境为准。

## 许可与引用

各资源保留上游许可。CREST 和 xTB 对应版本的 GPL/LGPL 文本、源码和 xTB 参考依赖见 `licenses/` 与 `sources/`。Shermo 和 isostat 的引用要求见 `notices/`。DP4+ 与 STS 工作簿的固定上游来源见 `SOURCES.json`，原始论文见 [项目参考文献](../README.md#参考与许可)。
