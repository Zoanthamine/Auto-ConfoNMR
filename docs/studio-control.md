# Studio 本机控制权限

日常建模继续运行 `python web_studio.py`。普通工作台可以按原有规则准备工程、导出便携包和预览报告。显式远程模式及额外允许来源仍然适用于旧建模接口，旧客户端仍可省略 Origin。旧接口有文件写入能力，只在可信环境开放。配置 `--report-root` 限制旧预览的目录，不会把整台建模服务器改成只读服务。

## 哪个端口可以做什么

| 入口 | 身份与限制 | 允许的操作 |
|---|---|---|
| 默认工作台 | 原 Host 与来源策略 | 原建模、导入、导出和预览接口 |
| 工作台报告视图 | iframe 沙箱。通过 HTTP 打开的报告另有响应头沙箱 | 本页交互和导出。旧目录预览仍使用原有附件白名单 |
| 独立控制实例 | 回环、精确 Host，读取资源需有效会话，写入另需匹配 Origin | 查看本人登记的资源类型、预览已登记的样品报告、下载该报告的公开附件、撤销当前会话。宿主可为指定所有者另行启用建项 |

控制实例只供受信 Python 宿主显式启动。默认不登记站点。启用[独立建项页](studio-projects.md)后，可按本人登记的站点探测、保存选择、核对有效计划和创建快照。`GET /wizard` 只返回空壳。没有登录页和远程会话签发。桌面宿主可为单独会话选择[只读环境检查](studio-desktop.md)，按所有者登记只读回执，或另行配置[作业权限](studio-runs.md)。仅启用建项时不开放任务提交、取消或发布。关闭实例清空内存中的会话和登记信息，不触碰工程、台账和运行中的作业。普通启动不会创建控制端口。

## 在本机验证一次授权

以下示例从进程内签发一份 60 秒会话，并在同一个进程中读取资源的最小描述。每次启动使用独立的端口和内存表。宿主负责核实用户身份，应使用稳定且无歧义的主体标识。不要从导入文件、URL 或客户端请求确定所有者。

~~~python
from http.client import HTTPConnection
import json
from web_studio import start_server

server, thread, origin = start_server(local_control=True)
try:
    owner = "local-example"
    resource = server.control.register(owner, "project")
    token = server.control.issue(owner, ttl=60)
    conn = HTTPConnection(*server.server_address[:2], timeout=5)
    try:
        conn.request("GET", "/api/resources/" + resource,
                     headers={"Authorization": "Bearer " + token})
        response = conn.getresponse()
        metadata = json.loads(response.read())
        assert response.status == 200 and metadata == {"id": resource, "kind": "project"}
        conn.request("POST", "/api/session/revoke",
                     headers={"Authorization": "Bearer " + token, "Origin": origin})
        response = conn.getresponse()
        assert response.status == 200 and json.loads(response.read())["ok"]
    finally:
        conn.close()
finally:
    server.shutdown()
    thread.join()
    server.server_close()
~~~

- 监听仅支持 127.0.0.1 和 ::1，localhost 固定为 127.0.0.1。使用服务器返回的地址，Host 和 Origin 必须匹配其实际端口和表示法。不得同时启用远程许可、额外来源或报告目录。
- `GET /` 只说明服务身份。`GET /viewer` 返回空白查看器，不包含报告或凭证。资源类别限 site、project、run、report，ID 由服务器生成。GET 读取可省略 Origin，提供时必须精确匹配。POST 撤销只作用于随请求传入的会话，需带 Origin 和零长度正文。控制接口不接受查询参数或文件路径。
- 会话默认 900 秒，可缩短至 1 秒。到期后由受信宿主重新核实身份。缺少授权、令牌失效、来源或请求格式不符会收到 403。有效会话查询不存在或不属于自己的 ID 均收到 404。同一所有者的另一会话不受撤销影响。
- 令牌代表该用户的访问权。只经私下的内存通道传递，用 Authorization 头随请求发送。不要写入 URL、日志、Cookie、浏览器存储、报告、便携包或自动化跟踪。浏览器不能自行签发令牌。回环 HTTP 不防范本机恶意程序、能读取浏览器内存的扩展或令牌泄露，不应代理或转发端口。

## 预览和附件权限

工作台从服务读取的报告即使独立打开，也由响应头强制沙箱。选择或拖入本地单页时先在本机核对原始字节，不执行页面脚本。只有点击「仅预览此报告的 HTML」后才在沙箱中加载本页。服务报告和本地单页都不获得同源权限或控制会话。

- **选取或拖入单个 HTML**　只读取所选文件。先按[单页核对说明](local-selection.md)核实来源和 SHA-256。比对清单无效或不匹配时关闭预览。主动预览后可使用页内跳转和基于内嵌数据的导出。单页不能提供配套附件，请另核对样品目录或 ZIP。
- **旧目录预览**　`--report-root` 限定可预览的目录。`/report-artifact` 仍按原有白名单提供文件，不会因此开放构象 XYZ 或新增的静态谱图。
- **已登记报告**　受信宿主调用 `server.control.register_report(owner, project, sample)` 核验并登记一个已发布样品。普通的 `register(owner, "report")` 仅登记资源类型。查看器外层持有会话，按报告 ID 和附件键发起只读请求。报告所在的沙箱不接收令牌。详见[报告登记与附件下载](studio-attachments.md)。
