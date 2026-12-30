# 在 Studio 查看已发布的报告

第十八批可在预览前[核对单个 HTML](local-selection.md)，也可在解压前[核对样品 ZIP 与来源](local-intake.md)。本机隔离开发，未签 L4。

先确认手里有哪些文件。

| 现有材料 | 操作 | 可用内容 |
|---|---|---|
| 一个 HTML | 在普通工作台选择或拖入单个文件，核对摘要与来源后再点「仅预览此报告的 HTML」 | 只核对单页。预览支持页内导航、图表和内嵌数据导出。配套附件不可用 |
| 完整离线样品目录 | 在普通工作台选择「核对样品目录」。确认来源和文件摘要后，保留相对位置，直接打开可信的诊断报告 | 目录核对显示报告和标准附件的 SHA-256。直接打开原件可用原始相对链接，旧路径预览仍限原有白名单 |
| 本机受信的已发布工程 | 宿主在独立的[本机控制实例](studio-control.md)登记样品 | 已核验的报告和该样品声明的公开附件 |

只有完整、受信的[发布版本](report-publication.md)才能登记。宿主负责确定所有者、绝对工程目录和样品名，确保项目在本机私有目录内。不要让其他进程改写版本目录或把外部上传的目录当成受信工程。诊断报告能含有科研数据和用户填写的文字。分享报告前仍需核对这些内容。

## 迁移前后核对离线目录

已登记的本机受管报告可[导出单样品 ZIP 并核对随包清单](local-reconciliation.md)。解压后再选目录。随包清单异常时，暂停保存新清单，仍可比对独立取得的来源清单。

1. 在「报告查看器」点「核对样品目录」，选直接包含 `诊断报告.html` 的单个样品目录。浏览器会请求选择整个目录。工作台在本机读取文件，不上传目录、不登记工程，也不执行报告脚本。
2. 发送方点「保存摘要清单」。清单 `report.sha256` 使用 UTF-8，每行是小写 SHA-256、两个空格和相对路径。清单包含 HTML 和引用的标准附件，按路径排序，同一链接只计一次。保留原件，按样品分开存放。分享前确认路径中的候选标识可披露，另行核实来源。
3. 接收方先核对自己的样品目录，再点「比对来源清单」，选发送方的清单。分数表示匹配数与核对总数，包含 HTML。新增链接、丢失链接、缺文件和内容改变分别列出。内容改变时，差异项显示来源摘要，展开上方详情可查本机值。即使 HTML 和链接一起改变也会提示。未引用的文件不参与比对，清单中的路径不会触发额外读取。
4. 遇到「部分附件需复核」，先按原目录补齐缺件，核对大小写、文件与目录重名、Windows 保留名称。单个文件须非空且不超过 32 MiB，HTML 使用 UTF-8。缺件、冲突、不可读取或含跳过的非标准链接时不能生成完整清单。清单上限 2 MiB。只修复副本，修改后重新选择目录再比对。结果只适用于刚才读取的字节，不能证明来源、发布版本或科学结论。
5. 点「仅预览此报告的 HTML」后，工作台才在沙箱内打开刚才读取的 HTML。页内脚本和内嵌导出可用，预览不会接收目录中的附件或下载权限。改选其他报告时，旧目录的核对结果自动清除。

**Offline folder check**　In Report Viewer, choose **Check sample folder** and select one folder containing `诊断报告.html` directly. On the source machine, use **Save inventory** after a complete read. Keep the resulting `report.sha256` separately for each sample and confirm permission to share the relative paths. On the receiving machine, check the folder and choose **Compare source inventory**. This compares the last read of the HTML and linked standard attachments, including missing and added links. The inventory is limited to 2 MiB. It cannot direct the viewer to read other files. Resolve differences on a copy and select the folder again after edits. Digests establish neither provenance nor scientific validity. Only **Preview HTML only** runs the report in the existing sandbox. Separate attachments remain unavailable there.

## 从宿主打开

下例适用于已发布的 PBS 样品。若宿主已经独立核实来源为获准的历史离线回放，登记时应指定 `authority="replay"`。托管样品由任务面板按冻结凭证、版本和样品登记。缺少来源的旧版本仍可按原权限离线查看，不能借由新的登记获得取件权限。

下面的 Python 示例接收已核实的参数，用独立 Chromium 上下文核对一次预览。需要测试环境的 [Playwright 和 Chromium](../tests/README.md#studio-browser-round-trips)。实际交互时，宿主可以在关闭上下文前让用户查看和保存文件。不要在传递凭证的页面开启跟踪、录制或请求日志。

~~~python
from playwright.sync_api import sync_playwright
from web_studio import start_server

def check_preview(owner, project, sample):
    server, thread, origin = start_server(local_control=True)
    try:
        report_id = server.control.register_report(owner, project, sample)
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            try:
                context = browser.new_context(accept_downloads=True)
                page = context.new_page()
                response = page.goto(origin + "/viewer")
                if response.status != 200 or page.url != origin + "/viewer":
                    raise RuntimeError("Viewer unavailable")
                token = server.control.issue(owner, ttl=120)
                page.evaluate("([id, token]) => window.openReport(id, token)",
                              [report_id, token])
                page.frame_locator("#preview").locator("h1").first.wait_for()
                return page.locator("#status").inner_text()
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
~~~

普通的 `register(owner, "report")` 只登记类别。查看器没有签发会话或任意登记目录的 HTTP 接口。凭证只通过宿主与外层查看器之间的内存通道传递。不要把它放在链接、报告、Cookie 或磁盘上。

## 一次下载经过哪些检查

1. 宿主登记时读取 `results/latest.json`，核对版本、清单、目录内容和报告链接。清单的 `files` 包括私有材料。只有列入 `attachments` 且属于所选样品的公开文件才可能得到下载键。内部的 `weighted_shielding.csv` 没有下载键。
2. 查看器凭会话读取 `GET /api/reports/{report_id}`。服务返回内存中改写的 HTML 和各文件的名称、类型、长度及 SHA-256。原版离线 HTML 保持不变。报告在没有同源权限的 iframe 中显示。外层只在有用户操作时处理当前报告窗口传来的已登记键。
3. 外层请求 `GET /api/reports/{report_id}/files/{file_key}`。两个标识符都是服务生成的 32 位十六进制字符串。不能传文件名或路径，也不能在其他登记下复用键。服务核对会话、所有者、版本清单、HTML 和目标文件，在读取后复核身份、摘要和会话。每个受控文件上限为 32 MiB，不允许链接或重解析点。
4. 查看器核对下载名、媒体类型、长度和摘要后交给浏览器保存。CSV、XYZ、JSON 和静态 SVG 分别使用 `text/csv`、`chemical/x-xyz`、`application/json` 和 `image/svg+xml`。不同候选可能有同名文件，保存时请按候选分目录。

会话无效时返回 403。登记不可见、键不匹配、文件丢失或校验失败时返回 404。新版发布后原 ID 仍指向原版本，查看新版请重新登记。关闭服务会清除全部登记和会话，已保存的文件不会随之删除。

## 历史报告

参见[第十四批的样品与版本核对步骤](local-continuity.md)。同名附件请比对查看器显示的样品相对路径和 SHA-256。

新发布的比较指纹保留每条耦合记录的候选、构象、阶段及日志摘要。物理路径仍保存在私有记录中。公开构象摘要保留负频等筛选原因和数值。旧比较指纹若包含额外的私有字段，登记预览会停用该链接。若旧构象排除记录已将日志路径写入正文，登记会失败。可用新版本重新发布，或在可信机器上离线查看原件。
