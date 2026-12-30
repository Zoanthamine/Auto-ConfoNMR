# 第十一批本机恢复与报告复核

**未签 L4。** 5.0.0-rc2 按提交区分，仅供隔离开发。沿用[第十批范围](local-review.md)，不开放试用，不变更默认权限，不发布安装包。PBS 的模拟、实站和混合 CI 全部延后。

## 中断后的操作

| 现象 | 先检查什么 | 何时可以继续 |
| --- | --- | --- |
| Windows 两个窗口选择同一目标 | 点「检查本机」，重新核对账号和实例。若清单改变，先前的选择失效 | 复核后只确认当前一步。注册回执未知时不重发。即使出现同名实例，也要明确改选并完成首次启动检查 |
| 升级尚未切换就中断 | 用原版桌面检查当前激活项、台账和之前的回退目标 | 当前版仍可按原计划回退。要继续升级，重新核对待装包及占用，确认新预览 |
| 已切到新版，旧版登记尚未更新 | 用新版桌面检查当前版本和回退预览。保留版本目录、安装日志及隐藏的临时记录 | 只有原安装计划、上版摘要、文件和台账都匹配，才可确认退回。记录缺损或对不上时暂停切换 |
| 已请求回退但结果不明 | 先查激活版本，再用匹配的整包重开站点并核对历史 | 不重放旧请求。活动或未确认退出的任务按原台账跟踪，不清锁、不重派。重开不恢复提交或交付权 |

安装程序按新版本的原始计划摘要暂存上一版登记。切换前保留原有的 `previous.json`，切换后才更新它。维护程序会复算原计划，拒绝把其他版本的旧登记当作回退目标。卸载只移除激活登记。回退是一次退到已核实的直接前版，不能任意跨版。详见[计算组件](local-compute.md)、[Windows 准备](local-windows.md)和[站点恢复](local-acceptance.md)。

## 验收范围

| 第五版任务 | 本机可验证 | 仍待独立签收 |
| --- | --- | --- |
| B41、B42 | 在同一台机器上用 Windows 和 WSLg 的私有桌面包复查建模、双 SDF、零峰导出和重开。用替身检查 WSL 恢复 | 无 WSL 的 Windows 11、原生 Ubuntu 净机，新用户、真实系统重启与首份快筛 |
| B43、B44 | 合成固定构象进入精修前停止，检查未重采样。隔离镜像中断只补缺件。组件升级、竞争、异常退出及回退单独复测 | 历史批次与本次测试分开。实际水分子自检、跨机精修、断电和真实网络故障需另验 |
| B45、B46 | 保持按当前授权控制受理和交付，保留建模和已获准的只读历史 | 未批准生产试用，仍待第二台设备与独立用户迁移 |
| B47 | 合成样品分别检查峰表、归属方式、候选、方法和相对概率。摘要误差跟随所选排名分支。缺归属、单候选及纯预测不作实验相对排名 | 同一样品的获准实测记录、真实数值与正式 Studio 建项到下载全链待验。合成回放不提供实验结论 |
| B52 | 仅在隔离目录验证开发整包和回退，允许审查通过后保存个人 fork 源码 | 发行签名、再分发、默认开关和上线另审。未测组合持续关闭 |

出现错站点、回执冲突、重复受理、误取消、越权交付或错误科学结论时，运行负责人应暂停受影响的写入。保留原版、报告、台账和安装记录，核对请求并确认退出后切回上个已验证整包。版本负责人和独立复核人重新检查后再决定开放范围。旧报告保留原件，需要新版显示时在副本重绘。

使用 Python 3.12 和配套的 Playwright、Chromium 运行本机复验。桌面试装按[试装说明](desktop-package.md)加 `--local-only`。在仓库根目录分别运行下列测试，Ubuntu 的组件切换测试需普通用户和可执行的本地临时目录。

```sh
python -B -X utf8 -m unittest discover -s tests -p 'test_local_*.py' -v
python -B -X utf8 -m unittest discover -s tests -p 'test_installer.py' -v
python -B -X utf8 -m unittest discover -s tests -p 'test_sample_replay.py' -v
python -B -X utf8 -m unittest discover -s tests -p 'test_managed_ensemble.py' -v
```

## Internal release notes

**No L4 sign-off.** This commit identifies a private 5.0.0-rc2 development build. Windows and Ubuntu via WSLg share one host. Clean systems, new users, a second device and authorized experimental data are still required. All PBS testing is deferred. No production release, new scientific runs or changes to default permissions.

Review the selected Windows registration again if the inventory changes. A lost reply never retries registration. An interrupted upgrade retains the previous rollback target until activation. Verify the active version, its predecessor and the ledger before switching back. Keep the original records and reopen with the matching desktop. Stop writes on conflicting evidence.

Synthetic replays check sample identity, assignment mode, candidate sets and probability tables. Summary errors follow the selected ranking method. Retain the original report and render copies for comparison. Real experimental rankings and the full Studio workflow require separate acceptance.
