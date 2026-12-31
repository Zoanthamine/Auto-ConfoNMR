# PBS 派生报告取回和离线查看

支持单候选构象快筛和 NMR_fast 的已发布预测。站点维护者逐份核实并批准，每个版本单独登记。建项权限、查询权限都不自动授予取回权限。没有取回登记时，站内工程和已保存的本机版本不受影响。

## 桌面操作

1. 在[建项向导](pbs-project.md)的连接页或已核验的作业状态页选择「取回与本地报告」。从作业进入会按冻结凭据过滤本地和远端列表。调度记录不可见时，取回也不能代替站方核实作业终态。
2. 如使用独立的交付登记，运行 `python -B pbs_reports.py --registration PRIVATE_FILE`。使用与[只读桌面](pbs-readonly.md)相同的私有登记格式，installation 指向已审核的报告程序目录。这个入口没有提交或取消动作。
3. 点击「查询可取回报告」，按协议和建项凭据选择版本。核对文件名、范围、版本、SHA-256、字节数和本机位置后勾选，再点击「确认取回或续传」。预览仅查询登记和摘要，不取文件正文。
4. 中断后重新预览同一版。每个 256 KiB 块均校验，已通过的块可复用。窗口关闭会停止后续请求，在途的只读请求可能稍后结束。临时文件会留在本地等待续传。授权失效、文件损坏或版本变化时保留原件，请联系站方，勿再次提交计算。
5. 运行 `python -B pbs_reports.py --offline` 可不提供站点凭据直接打开本机报告库。点击「离线查看」后可阅读报告，在页面上方或报告链接中选择附件。CSV 预览前 64 KiB，SVG 以图片方式显示。标为「仅站内」的链接没有传回。窗口使用本机内存页面和无同源权限的沙箱，没有对外的 Web 接口。

本地目录为当前用户主目录的 `.confonmr-pbs-reports`，包含独立回执、内容和续传片段。仅在本人受保护且不会同步到外部的目录使用。内容未额外加密。获准的副本保存到用户手动清理，远端授权过期不会自动删除本机文件。按站方数据保留约定管理。不要直接双击缓存里的 HTML 或上传整个缓存。

## 站点准备

受信 Linux 站点和桌面使用相同代码版本。沿用固定的 OpenSSH 主机指纹、身份检查和隔离解释器。独立报告入口只依赖以下 10 个受信模块，放入私有安装目录。使用建项入口时将这些模块置于同一套已核准源码中。

```text
pbs_report_site.py  pbs_release.py  pbs_receipts.py  pbs_qstat.py
personal_site.py    managed_contract.py  runtime_files.py  evidence_files.py
report_index.py     report_origin.py
```

授权前由站方独立核实接收人、保留期限、项目、冻结凭据、工作节点终态、三份受理记录和自动发布回执。确认样品无实验配对。仅在受信站内执行下列检查，传入已经审核过的私有工程路径和实际登录身份。

```python
from pbs_report_site import inspect_project
proof, mode, report = inspect_project(project, owner, lambda _, scope: scope == "derived")
# 站内逐一检查 report.index 和 report.content，不输出或发送未审批内容。
entry = dict(project=project.name, pin=report.pin, proof=proof, mode=mode)
```

`inspect_project` 仅供现场审阅，不能写入登记或证明调度器终态。确认交付范围后在安装目录的上一级放置私有 `pbs-reports.json`。以下示例默认已过期。目录需归该站点用户所有、权限 0700，登记文件 0600。root 是已审核的私有工程根目录。项目、版本或内容变更后需重新审核，不得自动续签。

```json
{
  "expires": 0,
  "root": "/PRIVATE/PROJECTS",
  "recipient": "APPROVED_LOGIN",
  "entries": [
    {"project": "p-REVIEWED_ID", "mode": "quick", "pin": "PROJECTION_SHA256", "proof": "FROZEN_SHA256"}
  ]
}
```

到期时间为 UTC Unix 秒，每次预览后最多有 15 分钟确认及传输。站方可移走登记停止后续读取。站点对每次请求重查权限、发布指针与索引，按既有 Export 的 derived 范围继续收窄，只传去掉结果目录的诊断页和公开派生 CSV、SVG。排除原始输入、XYZ、JSON、实验和归属表、日志与配置。每份最多 64 个文件，投影前入选内容最多 32 MiB。HTML 可能含结构、原子编号、图和预测值。自动路径检查无法代替内容审阅或数据许可。

## 回归

`python -B tests/pbs_ci.py` 检查交付、授权和续传，安装测试浏览器后用 `python -B -m unittest discover -s tests -p test_remote_wizard.py` 检查桌面入口。测试使用合成数据，不能代替真实用户首用和另一操作系统的实站签收。
