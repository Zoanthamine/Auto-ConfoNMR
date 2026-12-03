# 在自己的集群配置 Auto ConfoNMR V4.2

V4.2 以 CREST `iMTD-GC` 为采样入口，默认加入 OpenConf 补采，后接 GFN2 精修、ORCA B97-3c 优化和 Shermo 布居。新项目从当前程序和站点配置创建固定快照。旧项目及早期采样链路按原版本运行。历史版本的安装和实算记录见 [CHANGELOG](../CHANGELOG.md)和 [V2.3 指南](INTRO_V2.3.md)。

## 1. 准备后端和 Python

| `software` 字段 | 安装或配置 |
|---|---|
| `g16`、`formchk` | Gaussian 和同安装的格式转换工具，确认作业环境可以初始化 Gaussian。 |
| `orca`、`openmpi` | ORCA 路径和所需 MPI 实现的安装根目录。确定版本匹配。 |
| `crest` | 配置独立安装的 CREST 3.0.2，检查 iMTD-GC 和 GFN2 `-mdopt` 能运行。依赖的 xTB 程序、参数及动态库按安装方式准备。 |
| `shermo` | 站点安装或辅助资源中的 Shermo 可执行文件。 |
| `obabel` | Open Babel，用于将候选 PDB 转为 MOL2 和 XYZ。 |

单节点 PBS 作业还需要 Bash、`qsub`、`qstat`、`flock`、`readlink`、`tee`，以及计算节点可访问的项目与软件路径。七项映射的示例在 [cluster.example.json](../config/cluster.example.json)。

```bash
conda env create -f environment.yml
conda activate confonmr_v4
```

环境文件包含 Python 3.12、NumPy、openpyxl、RDKit、OpenConf 和 ECD 绘图所需的 Matplotlib。使用现有 Python 时逐项核对这些依赖。OpenConf 缺失或运行失败时采样可回退到合格的纯 CREST 池，完整的拓扑和立体校验需要 RDKit 及适用的带键级参考。

## 2. 配置当前资源

把 `resource_bundle` 指向运行包中的 `confonmr-resources/`，或本站准备好的同结构目录。首要文件如下。

```text
confonmr-resources/
  isostat
  bin/Shermo
  share/xtb/
  upstream/DP4plus.xlsx
  upstream/STS.xlsx
```

`isostat` 供本项目聚类，由建项程序复制进固定快照。NMR 项目复制两份上游工作簿，单独构象项目无需准备工作簿。Shermo 通过 `software.shermo` 使用。随附 `bin/crest` 是保留的 CREST 2.12，当前示例指向已独立安装的 CREST 3.0.2。资源许可、来源及原始归档见 [资源清单](../confonmr-resources/README.md)。

正式运行包 ZIP 和 Linux 资源 tar 记录 Unix 模式，包含有效的归档内校验表。用支持保留 Unix 权限的工具在目标 Linux 解包，再检查：

```bash
cd /path/to/Auto_ConfoNMR/confonmr-resources
sha256sum -c SHA256SUMS.txt
test -x isostat
```

## 3. 填写站点配置并预检

复制 `config/cluster.example.json` 为 `config/cluster.json`。填写 Python、项目根目录、资源目录、七个后端和队列。ORCA 的 `openmpi` 填安装根目录。站点已配置模块时，将真实名称按加载顺序写入 `modules`。适用时补 `gaussian_profile`、`path_prepend` 与 `ld_library_path_prepend`。详细字段见 [配置手册](../config/README.md)。

生成的运行脚本在资源目录含 `share/xtb` 时设置 `XTBPATH`，同时默认设置 `OMP_STACKSIZE=4G`。旧的站点可选键仍可读取，退役依赖的环境配置以其固定历史项目为准。

```bash
python cluster_config.py check
python project_console.py --help
python nmrflow.py --help
```

配置通过后可为自己的站点建立小规模验证项目，核对 PBS 的 CPU、内存和时限，使用一个含氢候选检查真实软件输出及布居。站点预检、无头 Studio 检查和真实节点验收分别产生不同证据。

## 4. 创建和迁移项目

在目标环境用 `bash 00_new_project.sh` 交互建项，或使用本机 Web Studio 导出后导入。

```bash
bash 00_new_project.sh /path/to/new_project --from-export /path/to/export/studio_export.json
```

一并传输导出的 PDB 与实验表。新项目保存 `workflow/cluster_runtime.sh`、`job.json`、`project.ini`、程序哈希与参数预览。从项目目录使用 01 提交、02 查看进度、03 比较、04 收集。移动已运行的项目先归档完整输入、固定程序和输出，绝对路径变化后的续跑需单独验收。项目数据和站点配置保存在本地。
