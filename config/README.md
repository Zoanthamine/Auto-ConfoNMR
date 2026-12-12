# 集群配置文件填写说明

在 Linux/PBS 环境复制 `cluster.example.json` 为 `cluster.json`，按本站安装与队列填写。Web Studio 可以在本机先导出建项文件，再由目标环境导入。准备顺序和预检命令见 [V4.2 迁移说明](../docs/MIGRATION.md)。

| 字段 | V4.2 填写要求 |
|---|---|
| `python` | 含项目依赖的 Python 完整路径。推荐用 `environment.yml` 创建含 RDKit 和 OpenConf 的环境。 |
| `projects_root`、`scratch_root` | 本站绝对路径。交互建项使用 `projects_root`，新项目过程文件直接写入项目目录。 |
| `resource_bundle` | 辅助资源目录的绝对路径，含 `isostat`、xTB 参数及 NMR 项目使用的上游工作簿。 |
| `software.g16`、`software.formchk` | 同一套 Gaussian 安装的可执行程序。 |
| `software.orca`、`software.openmpi` | ORCA 程序和匹配的 OpenMPI 安装根目录。 |
| `software.crest` | CREST 可执行文件。新项目推荐独立安装的 CREST 3.0.2。 |
| `software.shermo`、`software.obabel` | Shermo 和 Open Babel 可执行文件。 |
| `modules` | 按本站顺序加载的模块名称数组。可以为空。 |
| `gaussian_profile` | Gaussian 环境初始化脚本绝对路径，已通过模块初始化时可留空。 |
| `path_prepend`、`ld_library_path_prepend` | 需追加在搜索路径前的目录数组，按实际动态库和 xTB 配套环境设置。 |
| `scheduler` | `type=pbs`，填写队列、时限、单节点资源表达式及额外参数。节点表达式必须有 `{cores}`，可用 `{memory_gb}`。 |

建项会冻结软件映射、资源与程序版本，并生成 `workflow/cluster_runtime.sh`。运行环境在资源内的 `share/xtb` 存在时设置 `XTBPATH`，默认 `OMP_STACKSIZE=4G`。旧站点配置中的 `xtb`、`multiwfn`、`vmd`、`gmx` 可继续读取。后面三项属于历史流程，V4.2 配置示例只列七项必需后端。

使用自己的环境运行 `python cluster_config.py check` 核对配置和资源。计算条件在新项目 `project.ini` 管理，已有项目以其固定快照为准。站点配置及项目输入按本地文件保存。
