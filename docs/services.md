# V5 公共服务与本地验收

本轮可用范围为受信源码目录、隔离的用户目录、合成工程、WSL 协议夹具及命令替身。没有发布签名、生产下载、集群权限或计算授权。

## 只读配置与冻结

`project_config_reader.read_project(project, rules=nmrflow.project_rules())` 返回配置路径、有效选项和解析后的 INI。调用方需要预演追加方法时显式提供 `project_options.extend_methods`。配置不一致仍拒绝只读检查。旧命令行的 `sync(write=False)`、本机冻结和报告发布共用解析规则。仅显式写入入口取得工程锁并复查旧值、候选、队列与未核实意图。

PBS 生成和复用报告均复核本版共用运行文件，重新读取项目设置与证据后才提交指针。冻结的本机工程仍以原目录、受信安装、工具和原始回执为准。历史工程只读，不能把新文件复制到旧 workflow 或重新签收来取得执行权。若缺少原安装，保留工程，使用受信旧版本核对或另行建项确认。

[站点与建项](studio-projects.md) · [受管执行与恢复](studio-runs.md) · [WSL 作业协议](wsl-jobs.md) · [PBS 批次与人工复核](pbs-recovery.md)

## 安装程序

从受信源码根使用本机 Python 3.12 启动独立的 `installer.py`。它不启动 Studio。选择本机私有父目录下尚不存在的绝对路径，或本程序已登记的同一位置。示例仅显示预览。

```powershell
python -IB -X utf8 installer.py "$HOME\ConfoNMR-Local"
```

```sh
python3 -IB -X utf8 installer.py "$HOME/ConfoNMR-Local"
```

本地维护人核对卷、峰值空间、内容版本、前一版本和两份许可后，方可在交互终端添加 `--apply` 并确认。仅安装桌面白名单中的应用文件，保持原系统组件、Python 环境和用户工程不变。离线候选仍需要现有解释器和依赖，不含特权助手、浏览器、第三方计算工具或下载入口。正式依赖和许可缺口见[分发记录](supply-chain.md)。

确认前后重算安装方案。操作系统锁限定同一目标，按清单摘要隔离缓存，先校验再组装。新版本目录独占发布，核实完整文件树后才原子替换 active.json。每一步在 journal 下记录输入、产物和成功条件，激活回执关联原确认和前次版本。中断后用同样的安装器重新预览和确认，复用通过复查的内容。损坏缓存只能从匹配的可信源重新取回。旧目录不会被删除或覆盖。可用保留的旧版可信安装器重新确认回切。不要在版本目录写入用户数据或字节码。找不到所有权、清单或已激活树存在异常时保留现场，换一个新目标。

## 离线回归

使用未优化的 Python 3.12。先执行 `python tests/pbs_ci.py`，再执行 `python -m unittest discover -s tests -p "test_ci_contract.py" -v`。命名清单在 tests/pbs-required.txt。允许新增测试，禁止漏测、预期失败、空发现、异常跳过及将 Linux 脚本测试跳过当成 Linux 通过。其余命令按 [CI 顺序](../.github/workflows/v5-baseline.yml) 独立执行。

新增运行文件要同步复核 runtime_files.py、tests/architecture/runtime.csv、modules.csv 和三份分发清单。复核输入后执行 `python -B tests/test_supply_lock.py --write`，同时更新单独安装入口里的桌面清单摘要。再次运行不带 --write 的检查。摘要变动意味着必须重新验收，不能视为生产发布签名。
