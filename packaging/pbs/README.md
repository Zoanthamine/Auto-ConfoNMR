# Auto-ConfoNMR V6.2 · PBS 试用包

解压到本人长期保留、计算节点可见的目录。先在受信任的来源核对整个压缩包的 SHA-256，然后进入解压目录。每次启动向导会再次校验程序文件。

```bash
sha256sum -c code.sha256 --quiet
bash 00_v62.sh
```

1. 选择配置环境。推荐 Python 3.12，可先激活科学环境。系统版本过低时按提示输入 Python 3.10 以上的绝对路径。
2. 导入本人可信的站点配置或按提示填写。需要已经开通的 Linux PBS 账户、pub_cpu 单节点资源（默认 8 核）、无限栈和可用的软件路径。准备 CREST 3.1.0、xTB 6.6.1、Open Babel、ORCA 7.0.0 及匹配的 MPI、Shermo 2.4.1 和含 isostat 的站点资源目录。此包不包含第三方程序、站点配置或模型权重。
3. 直接输入已有 OMol 模型路径，或输入 IMPORT 复制到个人缓存。联网机可输入 DOWNLOAD，阅读并接受[上游条款](https://github.com/gabor1/asl)后从[官方发布页](https://github.com/ACEsuit/mace-foundations/releases/tag/mace_omol_0)获取约 403 MiB 的文件。无外网时可在其他电脑运行 `python v62_setup.py model --download --accept-asl --cache ./models`，仅在确认许可后使用该参数，再由本人按站点规定传入。
4. 选择已具备依赖的科学环境、同 Python 版本的独立 MACE 环境，或由站方提供的锁定版离线依赖包。检查通过后可以马上建项。新配置和私有环境保存在本目录下，切勿删除仍有工程在用的安装目录。
5. 选择显式氢、三维、中性单分子 SDF 与溶剂，或输入桌面工作台生成的 V6.2 JSON 方案路径。确认普通或多氢键模式及 DFT 预算。进入生成的工程查看 `计算方案.md`、`project.ini` 和 `参数预览`。在此命令行流程中只有另行执行 `bash 01_submit.sh` 才会提交作业。后续用 `bash 02_status.sh` 看状态。

个人 CLI 使用 `bash 00_v62.sh new` 建项时可加 `--cores 16`，请先核对队列许可与内存。图形建项默认 8 核，可选择 16 核或手动输入。受管 V6.2 仅使用站点已批准的资源档，旧登记默认只开放 8 核。再次运行 `bash 00_v62.sh` 可复检或建项。升级时请另解压一份，避免覆盖旧配置和历史工程。详细参数和验证边界见[计算说明](docs/V6.2-kernel.zh-CN.md)。此包面向已有 PBS 站点，桌面安装器和图形向导另行交付。

本试用包包含站点端所需模块。已有受信桌面与站方审批时，可按[站点登记说明](docs/pbs-project.md)接入图形建项和独立的[派生报告取回](docs/pbs-reports.md)。桌面本身、站点登记、软件及模型需另行准备。
