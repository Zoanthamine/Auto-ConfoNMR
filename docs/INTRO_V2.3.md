# Auto ConfoNMR V2.3：CREST3默认流程

## 本版本的含义

V2.3 是 Auto ConfoNMR 脚本发行版本；底层已验证的 CREST 为 **3.0.2**，不是“CREST2.3”。本站以后用主程序的 `00_new_project.sh` 建立新项目，冻结 V2.3 的代码、VERSION 和软件配置。既有项目继续使用自己的快照，不热更新。

这次不安装任何计算软件、不切换 GROMACS、不改 Gaussian/ORCA/Shermo 参数、不更改科学协议、DFT预算或已有计算；也没有发布 GitHub 标签。旧科学协议标识如 `Auto_ConfoNMR_V2.1_custom` 仍表示沿用的方法布局，不等于脚本发行版本。

## 保留 GROMACS，采用已验证 CREST3

- 本站保留 `apps/gromacs/2020_1`、`software.gmx = "gmx"`、原 MD 的 `-ntmpi 1 -ntomp N -nt N` 和环境。
- 不直接将 `gmx` 换成外部MPI的 `gmx_mpi`；已试过的其它模块只是可用性报告，不构成本发行的生产变更。
- `software.crest` 填**独立安装的CREST3.0.2**实际可执行路径。本站已验证路径仍保存在不进入公开包的 `config/cluster.json`；其它机器按实际路径填写。
- 公共示例不带本站配置。资源包保留旧CREST2.12、原来源和许可证，不覆盖旧二进制；它不是V2.3选用的默认后端。Gaussian、ORCA及其匹配MPI也保持原配置。
- 项目冻结脚本和配置，不复制这些外部大型程序。不要覆盖旧项目仍引用的可执行文件；版本专用安装目录继续保留。

## 精修流程未扩大

原 MD 轨迹 → 手性筛选 → CREST `-mdopt input.xyz -gfn 1` → isostat → CREST `-mdopt input.xyz -gfn 2` → isostat。

仍显式传电荷、自旋及 `-T`，每阶段使用新目录和短ASCII输入文件。此处是**已有MD快照精修**，不是完整 iMTD-GC 搜索；没有自动增加ALPB、改变气相精修、聚类阈值、热化学或布居模型。

- 每个CREST阶段要求退出成功、正常终止标记及完整输出。
- 所有帧的元素顺序/有限坐标/Hartree能量必须有效。
- `1.0 Eh` 是已确认的CREST失败优化占位，记入 `crest_validation.json` 后剔除；原始 `crest_ensemble.xyz` 保留。
- 全部失败或未知格式立即停止；不自动回退旧CREST、不复用旧stage目录或伪造成功收据。

## 使用与验证

解压 `Auto_ConfoNMR_V2.3_runtime.zip`；按原方式配置实际 `config/cluster.json` 后运行00建新项目。已配置本站主目录只更新版本/说明，CREST3路径已经验证，GROMACS实际配置没有改。

源码包包括测试，完整回归使用 `python -m pytest -q`；仅unittest discovery会遗漏pytest函数用例。测试依赖由已有开发环境提供，不要求生产解释器为了计算而安装pytest。

已复用相同精修源码/二进制的真实92原子GFN1→GFN2验证：3帧精修至1个构象、7个手性中心保持，约87.5秒。它证明这一接口和输出链可运行，**不证明完整MD搜索、溶液自由能、GPU表现、DFT准确度或CREST加速倍数**。

## 备份与回退

更新前的本地和集群V2.2.1（已适配CREST3）完整快照另存，初始CREST2.12备份也继续保留。V2.3发布只更改版本、文档、公共配置示例和版本继承回归；精修、MD和实际软件配置不变。

回退V2.3先校验当前发布文件与记录SHA，使用本次定点回退工具恢复版本/说明到更新前V2.2.1（仍CREST3），新文件移入备份隔离目录，不删除未知编辑。若另外希望退回CREST2.12，应在上述回退后按旧迁移工具独立预检/执行。回退不是本次发布时对生产自动执行的步骤。

共享NFS发布/回退工具使用已验证的原子目录锁；未知持有者不自动清锁。这只协调工具间互斥，不代替人工编辑器的并发控制；发布时不要同时人工修改主模板。
