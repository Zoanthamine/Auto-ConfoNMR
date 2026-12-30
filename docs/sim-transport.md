# S02　可重建的本地 SSH/SFTP 测试端

仅在测试源码树，从可信项目根运行。Windows 与 Ubuntu 客户端都使用 AsyncSSH。Ubuntu 普通用户启动一次性 Python 进程，只监听 IPv4 回环地址的系统分配端口。没有系统 sshd、系统测试账号、生产登录、真实调度、远程向导或商业计算。模拟的二次验证和跳板拒绝不能证明真实 MFA、VPN 或跳板兼容性。实站及集群 L4 未测。

## 准备与重放

离线协议控制不需 SSH 库或网络，Windows 和 Ubuntu 均可运行。

~~~sh
python -I -S -B -X utf8 -m unittest discover -s tests -p test_sim_protocol.py -v
~~~

回环层使用 Ubuntu 22.04 x86-64 的 CPython 3.12 普通用户。测试程序只使用本机回环，依赖在准备阶段单独安装。先从已核对的 [测试锁文件](../tests/simlab/transport-requirements.txt) 准备二进制轮子。以下示例使用已有的离线 wheel 目录，离线包仅属于开发测试。需要准备离线包时，在相应平台获准联网的准备环境运行 `python -I -B -m pip --isolated download --only-binary=:all: --require-hashes -r tests/simlab/transport-requirements.txt -d wheels`。禁止将轮子、测试入口、账号或记录纳入用户包。

~~~sh
deps=$(mktemp -d)
python -I -B -m pip --isolated install --no-index --find-links wheels --no-compile --only-binary=:all: --require-hashes -r tests/simlab/transport-requirements.txt --target "$deps"
PYTHONPATH="$deps:tests" python -B -s -X utf8 -m unittest test_sim_transport -v
PYTHONPATH="$deps:tests" python -B -s -X utf8 -c 'import json, simlab.transport as t; print(json.dumps([t.replay(), t.interrupted()]))'
~~~

在 WSL 重启后须重新确认依赖目录仍存在。若没有可还原的测试实例或缺少依赖，回环层未测，验收时禁止把跳过计为通过。Ubuntu 子进程工作目录固定为系统根，PATH 为空。测试库导入时可能通过系统的 ldconfig 只读查询可选库，启动位置不能指向可写的共享目录。自动回放入口 [transport.py](../tests/simlab/transport.py) 只发现测试依赖目录，再以 `-I -S -B` 启动 [隔离子进程](../tests/simlab/transport_endpoint.py)。它不接受用户站点、账号、命令或文件参数。

### Windows 和 Ubuntu 联测

Windows x86-64 的 CPython 3.12 也按锁文件安装适合 Windows 的轮子。WSL2 使用名为 Ubuntu 的发行版，要求 Windows 能通过本机回环直达 WSL 监听端口。项目所在盘在 Linux 的 `/mnt` 下按盘符挂载。PowerShell 变量 `$LinuxPython` 和 `$LinuxDeps` 分别指向同一 WSL 发行版内的绝对解释器路径和测试依赖目录。以下示例中的 `wheels-win` 是 Windows 的离线轮子目录。

~~~powershell
$WindowsDeps = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
python -I -B -m pip --isolated install --no-index --find-links wheels-win --no-compile --only-binary=:all: --require-hashes -r tests/simlab/transport-requirements.txt --target $WindowsDeps.FullName
python -I -S -B -X utf8 tests/simlab/transport_windows.py $WindowsDeps.FullName $LinuxPython $LinuxDeps
~~~

[联测脚本](../tests/simlab/transport_windows.py) 通过匿名管道传递一次性公钥、测试主体和端口。私钥只在所属解释器内存中。Windows 以自己的临时密钥连接 Ubuntu 刚完成上传验证的同一端点，先故意用错主机记录，再从正确连接读取冻结样本并验证拒绝覆盖。若回环转发不可用，联测停止，禁止回退到局域网或外部主机。依赖目录由准备者单独管理，测试重置不删除解释器和 wheel 缓存。

## 证据和边界

- SIM-02 以专用只读记录连接，保留同一监听端口重建 SSH 服务并轮换主机密钥。原记录必须拒绝，另建经测试端核对的记录。依次检查错账户、错密钥、授权撤回、键盘交互双字段挑战、挑战期间仅凭密钥登录被拒、不可用跳板、原主体重认证及命令与转发拒绝。该阶段无上传。
- SIM-06 只允许上传指定的合成分块。18 字节容量上限针对暂存及冻结文件，独立于测试元数据。只读目录、指向工作区外哨兵的链接、路径穿越、超额和其他内容均应遭拒。第 9 字节后中断，重新读取并核对前缀。同长度错误尾块不能冻结，换回原始尾块并核验后可冻结一次。旧句柄不允许继续改写。撤权后已打开的句柄和新打开请求都必须拒绝读取，暂存文件也不能写入或激活。输出记录 3 次写入共 27 字节、摘要与事件次序。
- 独立 Python 审计钩子检查指定回环端口、进程调用、SSH 配置读取、调度数据库访问和 S01 受理事件。无队列路由，任何模拟受理都使本层失败。入口和结束探针、回环正控或计数缺失时不能通过。监测区间从解释器和可信测试库装载后到工作区回收完成。Windows 先启动固定 WSL 入口再开始监测。此审计范围不覆盖原生扩展内部或系统全局。仅适用于可信测试代码和独占临时目录。
- 正常和可捕获异常退出都关闭会话与监听器。工作区位于 `confonmr-sim-` 前缀下。Linux 在登记时为每项保留 O_PATH 和 O_NOFOLLOW 描述符，以防删除后重建的文件复用原 inode。清理逐项核对原目录、文件和链接本身的归属，禁止递归删除。遇到未知项、替换或硬链接，保留现场并输出供内部核对的目录名。硬断电或强制终止后可能留下临时目录，后续运行不复用、不代删。私钥不会随目录落盘。
- Linux 样例封装为 [两项端点测试](../tests/test_sim_transport.py)，默认 [离线协议测试](../tests/test_sim_protocol.py) 单独运行。两轮输出比较仅用脱敏后的用户角色、版本、受理计数和文件名。服务端重新生成主体、主机及客户端密钥、工作区和端口，禁止把随机身份写入公开材料。
