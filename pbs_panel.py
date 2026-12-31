"""Isolated desktop PBS panel. Render a public snapshot without credentials."""
from html import escape


_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#eff4f5;color:#132f39;font:15px/1.55 "Segoe UI","Microsoft YaHei",sans-serif}
main{max-width:1040px;margin:auto;padding:22px 28px}header,footer,.bar{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}
header{font-size:14px;letter-spacing:.03em;color:#466069}header b{font-size:20px;color:#17343c}
small{font-size:13px;color:#54717d}h1{margin:0;font-size:28px;letter-spacing:-.5px}
nav{display:flex;margin:22px 0;gap:6px}nav div{flex:1;padding:9px 2px;border-top:4px solid #cbd9dd;font-size:14px}
nav .done{border-color:#269881}nav .active{border-color:#056a5b;color:#056a5b;font-weight:bold}
section,aside{background:white;padding:22px 26px;border:1px solid #d8e4e7;border-radius:16px}
section{margin-bottom:14px}p{margin:8px 0 14px}code{overflow-wrap:anywhere;color:#3c606b;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:18px 0}
.grid div{padding:10px 16px;background:#edf5f3;border-radius:10px;color:#41695f}
.grid b{color:#125b4c;font-size:25px;margin-right:8px}
.warn,.grid .warn{background:#fff3d8;color:#825100;border-radius:9px;padding:12px 16px;margin-top:12px}
.grid .warn{margin:0;padding:10px 16px}
table{width:100%;border-collapse:collapse;text-align:left;font-variant-numeric:tabular-nums}
td,th{padding:9px 7px;border-bottom:1px solid #e3ebec}th{color:#506771;font-size:13px;font-weight:500}
button{border-radius:9px;border:1px solid #bfd2d4;padding:9px 14px;background:#fff;color:#1e5058;font:inherit;cursor:pointer}
button.primary{background:#006759;border-color:#006759;color:white;padding:11px 22px;font-weight:600}
button:hover{box-shadow:0 0 0 3px #75cfba88}footer{margin-top:22px}
details{margin:12px 0;overflow-wrap:anywhere}summary{cursor:pointer;color:#066759}
iframe{width:100%;border:1px solid #dae6e9;border-radius:9px;height:175px}aside{font-size:14px}
@media(max-width:700px){main{padding:13px}section,aside{padding:15px}h1{font-size:22px}nav div{font-size:12px}
.grid{gap:5px}.grid div,.grid .warn{padding:6px;font-size:12px}.grid b{display:block}table{font-size:12px;table-layout:fixed}td,th{padding:7px 2px;overflow-wrap:anywhere}button{padding:7px;font-size:13px}}
"""

_ACTIONS = {
    "connect": ("验证模拟站点", "Verify simulation site"),
    "preview": ("预览资源与上传范围", "Review allocation and files"),
    "prepare": ("确认补齐缺件", "Confirm missing components"),
    "freeze": ("确认上传并冻结", "Approve upload and freeze"),
    "submit": ("确认提交", "Confirm submission"),
    "retry": ("仅补算列出的候选", "Retry listed candidates only"),
    "reconcile": ("核实原回执", "Verify original receipts"),
    "refresh": ("刷新作业状态", "Refresh job status"),
    "cancel": ("确认取消整批", "Cancel entire job"),
    "publish": ("核验并登记报告", "Verify and register report"),
    "resume": ("复核版本并续传", "Verify version and resume"),
    "offline": ("重新验证身份", "Reauthenticate"),
    "local": ("查看离线报告", "Open offline report"),
    "restricted": ("仅限站内查看", "On-site only"),
}
_STEPS = (("connect", "preview", "offline", "prepare"), ("freeze",), ("submit", "retry"),
          ("refresh", "reconcile", "cancel"), ("publish", "resume", "restricted", "local"))


def panel(s, *, english=False, report=None, failure=False):
    def t(zh, en):
        return en if english else zh

    def e(value):
        return escape(str(value), quote=True)

    def button(action, label, attrs=""):
        return f'<button data-action="{action}" {attrs}>{e(label)}</button>'

    step = s["step"]
    position = next(i for i, stages in enumerate(_STEPS) if step in stages)
    title = t(*_ACTIONS[step])
    html = ['<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
            """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; frame-src 'self' about:">""",
            f'<style>{_STYLE}</style><main data-revision="{s["revision"]}"><header><b>ConfoNMR　/　PBS</b>',
            t("隔离模拟 · 合成数据", "Isolated simulation · Synthetic data"),
            button("language", t("English", "中文")), "</header><nav>"]
    for i, label in enumerate(t(["站点", "建项", "提交", "监控", "报告"],
                                ["Site", "Project", "Submit", "Monitor", "Report"])):
        color = "active" if position == i else "done" if i < position else ""
        html.append(f'<div class="{color}">0{i+1}　{label}</div>')
    html.extend(["</nav><section>", f'<div class="bar"><h1>{title}</h1>',
                 f'<code>{e(s["owner"])} @ {e(s["site"])}</code></div>'])
    if failure:
        html.append('<p class="warn">' + t("操作已停止。核对身份、资源和原回执后再继续。",
                                           "Stopped. Verify identity, resources and receipts.") + "</p>")
    if step == "connect":
        html.append("<p>" + t("仅连接已登记的模拟端。主机指纹、账号或二次认证不符时停止。",
                            "Registered test peer only. Stop on a key, account or MFA mismatch.") + "</p>")
    if s.get("pins"):
        html.append('<details><summary>' + t("主机身份", "Host identity") +
                    f' · {e(s["source"])}</summary><code>SHA256 {e(s["pins"][0])}</code></details>')
    if step in ("freeze", "prepare"):
        html.append("<p>" + t("已核验可复用　", "Verified for reuse　") + e(", ".join(s["reuse"])) + "</p>")
    if step == "prepare":
        plan = s["preparation"]
        html.append('<div class="warn">' + t("仅从站内镜像补齐到个人目录。确认后重新核验环境，项目仍未上传。",
                    "Use the site mirror in private storage. Recheck the environment before any project upload.")
                    + "<br>" + e(", ".join(c["name"] for c in plan["changes"])) + "<br>"
                    + t("下载量 / 峰值空间　", "Download / peak space　")
                    + f'{plan["download_bytes"]:,} / {plan["peak_bytes"]:,} B</div>')
    if s["batches"]:
        html.append('<div class="grid">')
        for key, label in zip(("accepted", "unknown", "unsent"),
                              t(["已受理", "待核实", "未发送"], ["Accepted", "Unknown", "Unsent"])):
            color = "warn" if key == "unknown" and s["counts"][key] else ""
            html.append(f'<div class="{color}"><b>{s["counts"][key]}</b>{label}</div>')
        html.append("</div>")
        headings = t(["候选", "作业号", "受理", "队列", "结果", "操作"],
                     ["Candidates", "Job", "Request", "Queue", "Results", "Action"])
        html.append("<table><tr>" + "".join(f"<th>{h}</th>" for h in headings) + "</tr>")
        names = dict(accepted="已受理", unknown="待核实", unsent="未发送", rejected="已拒绝",
                     queued="排队", running="运行中", finished="已结束", cancelled="已取消", exiting="退出中",
                     pending="取消待核", confirmed="已取消", retryable="可补算", success="成功")

        def label(key):
            return e(t(names.get(key, key), key))

        for i, row in enumerate(s["batches"]):
            action = "—"
            if step == "refresh" and row["queue_state"] in ("queued", "running") and not row["cancel"]:
                action = button("cancel-preview", t("取消预览", "Review cancel"), f'data-index="{i}"')
            result = " / ".join(label(v) for v in row["results"].values()) or "—"
            html.append(f'<tr><td>{e(" + ".join(row["candidates"]))}</td><td>{e(row["job_id"] or "—")}</td>'
                        f'<td>{label(row["state"])}</td><td>{label(row["cancel"] or row["queue_state"])}</td>'
                        f'<td>{result}</td><td>{action}</td></tr>')
        html.append("</table>")
        html.append("<details><summary>" + t("状态与资源记录", "Status and resources") + "</summary>")
        for row in s["batches"]:
            html.append("<p>" + e(" · ".join(str(row.get(k) if row.get(k) is not None else "—")
                         for k in ("job_id", "reason", "last_confirmed", "used", "log_summary"))) + "</p>")
        html.append("</details>")
    if s["groups"]:
        html.append("<p>" + t("本次分批　", "Current groups　") +
                    e("　/　".join(" + ".join(group) for group in s["groups"])) + "</p>")
    if step == "cancel":
        impact = s["impact"]
        html.append('<div class="warn">' + t("取消影响整批，已用资源可能计费。", "Entire job affected. Usage may be billed.") +
                    e("　" + impact["job_id"] + "　" + " + ".join(impact["candidates"])) + "</div>")
    if step in ("reconcile", "resume", "offline"):
        html.append('<div class="warn">' + {
            "reconcile": t("部分批次回执缺失。已暂停后续提交，核实操作不会重发。", "Receipt missing. Submission paused. Verification will not resubmit."),
            "resume": t("回传中断。保留已核验分块，续传不增加计算。", "Transfer paused. Verified blocks will be reused without new jobs."),
            "offline": t("已断开，保留上次记录。用原身份重连。", "Disconnected. Showing last receipt. Reconnect with the original identity.")
        }[step] + "</div>")
    if s.get("remote_version"):
        for key, label in (("remote_version", t("站点版本", "Remote")), ("local_version", t("本机版本", "Local"))):
            html.append(f'<div>{label}　<code>{e(s.get(key) or "—")}</code></div>')
        html.append("<p>" + t("已复用 / 本次接收", "Reused / received") +
                    f'　{s["reused"]:,} / {s["received"]:,} B</p>')
    if report:
        html.append(f'<iframe sandbox srcdoc="{e(report["html"])}"></iframe>')
        html.append(t("已核验附件", "Verified files") + "　" +
                    e(", ".join(f["name"] for f in report["files"].values())))
    html.append("<footer>")
    if s["online"]:
        html.append(button("logout", t("断开连接", "Disconnect")))
    if step == "cancel":
        html.append(button("back", t("保留作业", "Keep job")))
    if step != "restricted":
        html.append(button(step, title, 'class="primary"'))
    html.append("</footer></section><aside>")
    if s.get("resources"):
        r = s["resources"]
        html.append(f'<b>{e(r["queue"])}　·　{r["cores"]} CPU　·　{r["memory_gb"]} GiB　·　'
                    f'MaxCore {r["maxcore"]} MB　·　{e(r["walltime"])}</b><br>')
        html.append(t("作业上限 / 并发 / 核时", "Jobs / concurrency / core hours") +
                    f'　{r["batches"]} / {r["concurrent"]} / {r["core_hours"]:g}　' +
                    t("费率未知", "Rate unknown"))
        data = s["inputs"]
        html.append('<details><summary>' + t("传入清单", "Upload manifest") +
                    f' · {len(data["files"])} / {data["bytes"]:,} B</summary><code>{e(data["project"])}'
                    + "<br>" + "<br>".join(f'{e(n)} · {v["bytes"]} B' for n, v in data["files"].items())
                    + "</code></details>")
    html.append(t("回传范围　", "Approved export　") +
                (t("报告及公开附件", "Report and public files") if s["scope"] == "derived"
                 else t("禁止外传", "No export")) + "</aside></main>")
    return "".join(html)


def inspection_panel(state, *, english=False, failure=False, busy=False):
    """An offline, check-only view. Never render the registration or raw command output."""
    def t(zh,en):
        return en if english else zh

    def button(action,zh,en,primary=False):
        attrs = ' class="primary"' if primary else ''
        if busy:
            attrs += ' disabled'
        return f'<button data-action="{action}"{attrs}>{t(zh,en)}</button>'

    def label(key):
        names = {
            "visible":("可见","Visible"), "missing":("未找到","Missing"), "unknown":("待核实","Unverified"),
            "private":("私有","Private"), "reserved":("私有目录预留","Private reservation"),
            "exclusive":("独占改名","Exclusive rename"), "route":("路由队列","Routing queue"),
            "execution":("执行队列","Execution queue"), "disabled":("未启用","Disabled"),
            "unsupported":("模板不匹配","Policy mismatch"), "matched":("目标匹配","Destinations match"),
            "mismatch":("目标不符","Destination mismatch"), "direct":("直接执行","Direct"),
            "quick":("构象快筛","Quick screen"), "refine":("NMR 精修","NMR refinement"),
            "fixed":("固定构象精修","Fixed ensemble"), "ecd":("ECD 精修","ECD refinement"),
            "torque":("Torque","Torque"),"pbs":("PBS","PBS"),
        }
        return t(*names[key]) if key in names else escape(str(key))

    step = state["step"]
    connected = step in ("connected","checked")
    html = ['<!doctype html><html lang="'+t("zh-CN","en")+'"><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">""",
            '<title>'+t("PBS 站点检查","PBS site check")+'</title>',
            '<style>'+_STYLE+'td,th{overflow-wrap:anywhere}button:disabled{opacity:.55} '
            '.facts{display:flex;gap:8px;flex-wrap:wrap}.facts span{background:#edf5f3;padding:7px 12px;border-radius:6px}'
            'h2{font-size:19px}td:nth-child(2),td:last-child{width:25%}</style>',
            f'<main data-revision="{int(state["revision"])}"><header><b>ConfoNMR　/　PBS</b>',
            t("真实站点 · 只读检查","Live site · Read-only inspection"),
            escape(state.get("site_tag") or ""),
            button("language","English","中文"),'</header><nav>']
    for n, title in enumerate((t("身份核验","Identity"),t("登录环境","Login environment"),
                               t("节点待分配","Worker pending"))):
        cls = "done" if connected and not n else "active" if n == int(connected) else ""
        html.append(f'<div class="{cls}">0{n+1}　{title}</div>')
    html.append('</nav><section><div class="bar"><h1>'+t("站点环境检查","Site inspection")+'</h1>')
    if connected:
        html.append(button("logout","断开连接","Disconnect"))
    html.append('</div>')
    if failure or step=="expired":
        html.append('<p class="warn">'+(t("会话已过期，请重新核验身份。","Session expired. Verify the connection again.")
                    if step=="expired" else t("检查已停止，旧结果已清除。请核对登记、主机密钥、账号和 PBS 客户端。",
                    "Check stopped. Results cleared. Verify registration, host key, account and PBS client."))+'</p>')
    if busy:
        html.append('<p role="status">'+t("正在核验，请稍候…","Checking…")+'</p>')
    elif not connected:
        html.append('<p>'+t("仅使用桌面端预先登记的密钥与站点。先核对主机、登录身份和 PBS 客户端。",
            "Use only the desktop registration. Check the host key, login account and PBS client first.")+'</p>')
        html.append(button("connect","验证已登记站点","Verify registered site",True))
    else:
        html.append('<p>'+t("主机密钥、登录身份与 PBS 客户端已核验。选择任务查看所需组件。",
            "Host key, login identity and PBS client checked. Select a task to inspect its requirements.")+'</p>')
        html.append('<div class="facts">')
        for mode in ("quick","refine","fixed","ecd"):
            html.append(button(mode,label(mode),label(mode),mode==state.get("facts",{}).get("mode","quick")))
        html.append('</div>')
    html.append('</section>')
    if step == "checked" and not busy:
        r=state["facts"]
        rows=r["tools"]
        n=sum(x=="visible" for x in rows.values())
        html.append('<section><h2>'+label(r["mode"])+t(" · 登录端"," · Login host")+'</h2>')
        html.append('<div class="facts">'+"".join('<span>'+v+'</span>' for v in (
            label(r["scheduler"])+" "+label(r["version"]), "Python "+label(r["python"]),
            label(r["arch"]), label(r["queue"])+" · "+label(r["route"])))+'</div>')
        html.append('<div class="grid">')
        for key,heading,number in (
                ("visible",t("可见","Visible"),n),
                ("missing",t("未找到","Missing"),list(rows.values()).count("missing")),
                ("unknown",t("待核实","Unverified"),list(rows.values()).count("unknown"))):
            css=' class="warn"' if number and key!="visible" else ""
            html.append(f'<div{css}><b>{number}</b>{heading}</div>')
        html.append('</div>')
        if (r["queue"] not in ("execution","route") or r["route"] not in ("matched","direct")
                or not r["python"].startswith("3.12.")):
            html.append('<p class="warn">'+t("请复核 Python 版本、队列策略或路由目标。","Review Python version and queue routing.")+'</p>')
        html.append('<p>'+t("项目目录　","Projects · ")+label(r["storage"])+"　/　"+label(r["publication"])+"　/　"+
                    t("暂存区　","Scratch · ")+label(r["scratch"])+'</p>')
        html.append('<p>'+t("卷可用空间估算 ","Estimated filesystem space ")+
                    (str(r["available_gib"])+" GiB" if r["storage"] in ("visible","private") else label("unknown"))+
                    t("，个人配额另核。"," (quota unverified).")+'</p>')
        html.append('<table><thead><tr><th>'+t("依赖项","Requirement")+'</th><th>'+t("登录端","Login")+
                    '</th><th>'+t("计算节点","Worker")+'</th></tr></thead><tbody>')
        for name,value in rows.items():
            html.append('<tr><td>'+escape(name)+'</td><td>'+label(value)+'</td><td>'+label("unknown")+'</td></tr>')
        html.append('</tbody></table></section>')
        if "scipy" in r["optional"]:
            html.append('<section>'+t("可选依赖 · 布居敏感性分析　","Optional · Population sensitivity　")+
                        'SciPy　'+label(r["optional"]["scipy"])+'</section>')
    html.append('<aside>'+t("仅检查登录端元数据。程序可见不代表许可证、动态库或节点可用。此窗口不能安装、上传、提交或取消作业。",
               "Login metadata only. Visibility does not establish licensing, library or worker compatibility. "
               "This window cannot install, upload, submit or cancel.")+'</aside></main></html>')
    return "".join(html)
