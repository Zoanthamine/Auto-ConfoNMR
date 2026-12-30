# A01 分层和迁移回归

第八批以 [A11 迁移与回退记录](integration.md) 所列新边界为准。以下数量记录 A01 起点。当前检查包括条件和函数内导入，禁止恢复反向依赖例外与领域层循环。

在仓库根目录使用 CI 同版 Python 3.12。检查代码只在 tests/ 下运行。它不接收站点参数，也不创建实际作业。

```sh
python -B tests/layer_guard.py
python -B tests/layer_guard.py --json
python -B -m unittest discover -s tests -p "test_architecture*.py" -v
```

## 读图

对合并提交 `ff1191422fef42c3f4c07b5a1a6ccab676a50d6c` 扫描根目录中不以 test_ 开头的 101 个 Python 文件，边按有向模块对去重。新增 4 个 A02 模块只服务桌面查询。它们不随工程快照分发。

| 口径 | 基线边数 | 导入 nmrflow 的模块 | 互相可达组大小 |
| --- | ---: | ---: | --- |
| 模块体第一层 import / from | 278 | 24 | 无环 |
| 加入函数体、类及条件分支 | 456 | 35 | 39、8、4、2 |

输出中的 direct 和 including_lazy 使用上述口径。dynamic 单列动态装载位置、表达式和可解析目标。检查规则还处理包初始化、相对导入及常见动态装载别名。已有动态入口有以下约束。

- nmrflow 的 _managed_main 和 run_orca 只在受管宿主环境加载 site_probes。现有工程工作流没有该模块。原生受管入口仍从受信安装核对冻结身份，不能让项目内代码代替宿主。
- nmrflow.check_requirements 从任务依赖清单探测第三方包与 RDKit 组件。dp5_single.score 使用已有的外部 DP5.py 校验路径。web_studio 动态读取 orca7。新增未登记的计算型模块名会被拒绝。
- 00_new_project.sh 和生成的入口指向 project_console。submit.sh 依赖 nmrflow 和 cluster_config，run_nmr.pbs 依赖 nmrflow 和 project_views。入口和新工程脚本均在离线测试中核对。

这是静态检查，无法证明反射、运行时拼接的命令和每条平台分支的实际行为。保留脚本回放、适配器契约和隔离回归，切换运行入口前另验实际身份与执行许可。

## 新增或迁移模块

1. 在[模块表](../tests/architecture/modules.csv)登记精确导入名、逻辑名和层。保留迁移前的 logical_id。普通包和命名空间包按可导入路径登记。独立的 profiles/v5_orca7/export_sts_schemeC_profile.py 系数转换脚本不属于应用。
2. 领域层只依赖领域层，应用层可依赖领域和应用。入口层、适配器层各自可以依赖本层、领域及应用。宿主负责装配。新增用户界面不通过旧 project_console 访问调度器。受限驱动及可直接辨认的进程调用另查。
3. [例外表](../tests/architecture/exceptions.csv)中每行限定一个源、目标与责任组。A03 至 A10 按对应迁移任务清除。余项至迟在 A11 到期并重新评审，若继续保留原科学环，必须重新说明责任、范围和复核条件。删除相关导入时同时移除对应行。禁止目录通配。legacy_cycle 和 legacy_targets 约束旧环的成员及内部允许边，清除的边应同步从该列移除，防止重引入。
4. 关单前用 `python -B tests/layer_guard.py --completed A03` 等命令预查。仍有该阶段的例外时应失败。将已交付的移除阶段写入[完成阶段](../tests/architecture/completed.json)，随同代码送审，CI 据此验证到期。编号可以按实际交付顺序逐项增加。
5. 移动运行文件时同步审查 [runtime_files.py](../runtime_files.py) 与[独立清单](../tests/architecture/runtime.csv)。当前安装提供本机 94 项和 PBS 96 项。两者另有受信来源的 isostat，PBS 另由站点生成运行脚本和配置。检查新建项目的完整文件集，再以临时空目录、独立 HOME 和 `python -ISB` 执行冻结版 CLI 的 check，工具探测由替身接收。不得把非清单文件、用户配置、测试工具或开发缓存补进工程。

## 兼容性与停机

[迁移样本目录](../tests/architecture/samples.csv)按场景分别规定正例、拒绝样本、不可变字段、许可和允许变化。图形工作台只验证建模及导入导出数据契约。旧命令使用模拟分配和候选替身。台账和报告按基线测试生成临时合成副本。两次独立建项可有不同目录、时间和随机标识，单份冻结件内的字节、引用关系和摘要严格核对。禁止用时间差掩盖重派、版本漂移或错认归属。

缺样本、逆向依赖、新跨层环、到期例外、运行缺件或未登记文件都会使检查失败。修复前暂停迁移，保留旧入口、旧工程和原始回执，不重签历史快照。
