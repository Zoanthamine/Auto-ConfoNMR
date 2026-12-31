# PBS 只读连接与环境检查

获准取回派生结果时请使用[报告专用入口](pbs-reports.md)。

供已有可信站点登记的源码桌面使用。普通网页、默认桌面、[隔离演练](pbs-wizard.md)均不读取此登记。实算可按[站点检查](pbs-site-check.md)从登录节点进行，或使用另行授权的[单候选建项与确认提交](pbs-project.md)。本入口没有建项、上传、安装、提交、取消、回传或任意命令能力。

## 使用条件

- 桌面端使用本项目的 Python 环境和系统 OpenSSH。图形入口还需要 Playwright 及 Chromium。先核对软件来源和当前桌面身份，在本人使用的受信环境操作。
- Linux 登录端已部署经审核的源码和私有 `config/cluster.json`，已有 Python 3.12 和可直接找到的 `qstat`。登记的解释器应与计算环境一致。使用已有账号、单跳、单把专用密钥、预先核实的主机公钥。禁止使用 root。
- 需要跳板机、MFA、密码交互、SSH 代理、登录后加载模块或证书签发的环境不在本入口的支持范围内。保留原有站点策略，沿用管理员认可的登录方式。不要为检查降低认证要求。
- 登记只交给桌面宿主。文件留在本人私有且不受版本管理的目录，限制其他用户访问。不要放进项目、工单、截图或反馈包，也不要在命令行传密钥内容。

## 登记

以下全部为虚构占位值。路径使用本地系统格式，Windows 可使用 `C:/Users/example/.ssh/...`。文件需为普通文件，使用真实绝对路径，避免软链接。远端路径相对于本人的远端主目录，不写前导斜杠、`~` 或变量。

```json
{
  "host": "login.example.invalid",
  "port": 22,
  "user": "example",
  "identity": "/home/example/.ssh/compute_key",
  "known_hosts": "/home/example/.ssh/known_hosts",
  "pin": "0000000000000000000000000000000000000000000000000000000000000000",
  "python": "envs/compute/bin/python",
  "installation": "software/Auto-ConfoNMR"
}
```

`server` 为可选的 PBS 服务名。只读检查和建项均先移除登录环境的 `PBS_SERVER`。显式填写时使用登记值，省略时使用客户端默认服务。需要依赖登录环境的站点请显式登记并核实默认服务。窗口的 12 位站点代号标识登记目标，不能证明客户端默认服务未变化。登记为 UTF-8 JSON，最多 8192 字节。拒绝重复或未知字段。

`pin` 为已核实的主机公钥二进制数据的 SHA-256 小写十六进制值，共 64 位。请通过管理员提供的可信渠道独立核实主机指纹。已有经独立核实的 OpenSSH `SHA256:...` 指纹时，可在本机转换，输入只交给终端。不要照抄示例或信任临时获取的未知密钥。

```python
import base64
value = input("Verified OpenSSH SHA256 fingerprint > ").strip()
if not value.startswith("SHA256:"):
    raise ValueError("Expected SHA256 fingerprint")
data = value[7:]
digest = base64.b64decode(data + "=" * (-len(data) % 4), validate=True)
if len(digest) != 32:
    raise ValueError("Invalid SHA256 digest")
print(digest.hex())
```

宿主在已登记的 known_hosts 中按主机和端口查找完全匹配的一条密钥，支持 Ed25519、ECDSA P-256 和 RSA 公钥。密钥变动或重复匹配时停止，请先由站点核实。连接不用个人 SSH 配置，不启用转发、密码回退或新密钥写入。

## 启动与判读

在受信源码目录中运行。将示例路径替换为本人的私有登记文件路径。也可使用 `--registration -` 从标准输入读取。

```text
python -B pbs_readonly.py --registration /private/registration.json --check quick
python -B pbs_readonly.py --registration /private/registration.json
```

带 `--check` 时仅输出限定字段的 JSON。可选 `quick` 快筛、`refine` 精修、`fixed` 固定构象和 `ecd`。不带该参数时，在工作台选择 PBS 并打开环境窗口，点击“验证已登记站点”，选择要检查的任务。检查完断开。一次授权约 5 分钟，每次检查均重新核验主机和本人身份。检查失败、到期或断开后清除旧结果。

- 只读程序由宿主提供，通过标准输入交给隔离解释器。仅查询登录端元数据、`qstat --version` 和已支持的队列属性。不会枚举其他人的作业或读取计算结果。正常 SSH 登录仍可能产生站点审计日志。
- 当前按项目已支持的单节点 `pub_cpu` 策略识别直达队列或经登记的 Torque 路由。匹配只说明路由目的集合与配置一致。停用、未知、配置不符均应交给站点核查。登录端成功不能替代计算节点验证。
- 可见表示发现文件、可执行入口或包元数据。不会导入站点包、运行 ORCA 或检查授权。可选 SciPy 单列，影响布居敏感性分析。空间为所在卷估算，个人配额、ACL、节点临时盘、内存及发布原子性另核。
- 如果连接失败，先核查桌面身份、登记、OpenSSH、密钥和远端 Python 路径，再核对非交互登录下的 PBS 客户端。输出有额外提示、响应格式异常或超时均可能使检查停止。不要把原始诊断输出贴到公开渠道。

## 开发验收

```text
python -B -m unittest discover -s tests -p test_pbs_inspection.py
python -B -m unittest discover -s tests -p test_remote_wizard.py
```

自动测试使用本地替身和隔离浏览器。真实连接仅在本人已获授权的站点单独进行，核对四种模式、语言切换、断开清屏、重连及无写入按钮。实算、恢复和独立首用验收分别记录。
