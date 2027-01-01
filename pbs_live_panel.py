"""Bilingual public view for the separate project host."""
from html import escape

from pbs_panel import _STYLE
from v62_request import MODES as V62
from solvent_options import CREST_ALPB_SOLVENTS


_EXTRA = """
body{font-size:15px}main{max-width:944px}header span{color:#50717a;font-size:13px}
nav{margin:18px 0}nav div{display:flex;gap:8px;align-items:center}
nav div span{font-variant-numeric:tabular-nums;font-size:12px;opacity:.76}
h2{font-size:18px;margin:0 0 6px}.note{color:#546e78}
form{display:grid;grid-template-columns:1fr 1fr;gap:14px 18px;margin:18px 0}
label{display:block;color:#33535d;font-weight:600;min-width:0}
input:not([type=checkbox]),select{width:100%;min-height:46px;font:inherit;font-weight:400;color:#1a3540;
border:1px solid #b9cdd2;padding:9px 12px;border-radius:8px;background:white;margin-top:6px}
input::file-selector-button{cursor:pointer;border:none;border-radius:5px;padding:5px 10px;
color:#065e50;background:#e1f1ec;margin-right:12px}
input:focus-visible,button:focus-visible,select:focus-visible{outline:3px solid #239884}
[hidden]{display:none!important}.full{grid-column:1/-1}.confirm{border-radius:9px;padding:12px;background:#fff3d8;color:#704500;
display:flex;gap:10px;align-items:center;cursor:pointer}input[type=checkbox]{accent-color:#006759;width:20px;height:20px}
button:disabled{cursor:not-allowed;opacity:.5;box-shadow:none}.small{font-weight:400;color:#55717a}
.site{margin:8px 0}.site code{font-size:14px;font-weight:600;color:#005748;letter-spacing:.04em}
.grid div{display:flex;flex-direction:column;justify-content:center}
.grid b{font-size:23px;font-variant-numeric:tabular-nums}
.badge{color:#005748;background:#daf0e9;padding:5px 12px;border-radius:99px;font-weight:600}
table{margin-bottom:12px}td,th{padding:7px 0;overflow-wrap:anywhere}th{width:24%}footer{margin-top:14px}
section>p:last-child{margin-bottom:0}.alert{border-left:4px solid #c5842b;color:#754207;background:#fff4e1;
padding:12px 16px;margin:12px 0;border-radius:6px}small{display:block;margin-top:5px}
@media(max-width:650px){form{grid-template-columns:1fr}.grid{grid-template-columns:1fr 1fr}.grid div:last-child{grid-column:1/-1}
.grid b{font-size:20px}nav div{display:block}nav div span{display:block}header span{display:none}th{width:30%}}
"""


_STATES = {
    "accepted": ("已受理", "Accepted"), "queued": ("排队中", "Queued"),
    "running": ("正在计算", "Running"), "finishing": ("正在收尾", "Finishing"),
    "awaiting": ("等待站内文件", "Waiting for on-site files"),
    "failed": ("作业异常结束", "Job failed"), "complete": ("已核验计算和报告", "Job and report verified"),
    "missing": ("队列记录已不可见", "Scheduler record unavailable"),
    "unknown": ("结果待核实", "Unconfirmed outcome"), "blocked": ("建项待复核", "Review required"),
}


def project_panel(s, *, english=False, busy=False, failure=None):
    def t(zh, en):
        return en if english else zh

    def e(value):
        return escape(str(value), quote=True)

    def button(action, zh, en, primary=False):
        cls = ' class="primary"' if primary else ""
        locked = s.get("reports_open") and action in ("status", "reports")
        disabled = " disabled" if busy or action == "submit" or locked else ""
        return f'<button type="button" data-action="{action}"{cls}{disabled}>{t(zh, en)}</button>'

    step = s["step"]
    pos = {"offline": 0, "expired": 0, "edit": 1, "review": 2, "frozen": 3}.get(step, 4)
    lang = "en" if english else "zh-CN"
    steps = (("连接", "Connect"), ("建项", "Project"), ("资源预览", "Resources"),
             ("确认提交", "Confirm"), ("作业状态", "Status"))
    title = t(*steps[pos]) if step not in _STATES else t(*_STATES[step])
    modes = {"v62": t("V6.2 · 普通", "V6.2 · standard"),
             "v62_polyol": t("V6.2 · 多氢键", "V6.2 · multiple H bonds"),
             "quick": t("构象快筛 · 全部采样构象", "Quick screen · all sampled conformers"),
             "refine": t("NMR_fast · 最多精修 1 个构象", "NMR_fast · refine up to 1 conformer")}
    view = [f'<!doctype html><html lang="{lang}"><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">""",
            f'<title>PBS · {title}</title><style>{_STYLE}{_EXTRA}</style>',
            f'<main data-step="{step}" data-revision="{s["revision"]}">',
            '<header><b>Auto-ConfoNMR · PBS</b><span>',
            t("单候选计算", "Single candidate"), "</span><div>",
            button("logout", "断开", "Disconnect") if pos else "",
            " ", button("language", "English", "中文"), "</div></header><nav>"]
    active = 1 if step == "blocked" else pos
    for i, name in enumerate(steps):
        style = "done" if i < active else "active" if i == active else ""
        view.append(f'<div class="{style}"><span>0{i+1}</span>{t(*name)}</div>')
    view.append('</nav><section><div class="bar"><h1>' + title + '</h1>')
    if pos >= 2:
        view.append('<span class="badge">' + e(s["candidate"]) + " · " + e(s["atoms"])
                    + t(" 原子", " atoms") + '</span>')
    view.append('</div>')
    if s.get("site_tag"):
        view += ['<p class="site">', t("站点代号", "Site ID"), ' <code>', e(s["site_tag"]), '</code></p>']
    if failure:
        message = {
            "reports": t("报告库未能打开。请检查本机目录和读写权限后重试。原工程已保留。",
                         "Could not open reports. Check the local folder and permissions, then retry. Project retained."),
            "file": t("请检查文件、候选编号、显式氢、立体化学和三维坐标。未上传结构。JSON 方案须与所选参数及站点授权一致。",
                      "Check the file, identifier, explicit H, stereochemistry and 3D coordinates. "
                      "JSON settings must match the original plan and site approval. Nothing uploaded."),
            "preview": t("预览未通过。请核对站点批准的结构、原编号和资源档，重新连接。",
                         "Check the approved structure, original name and allocation before reconnecting."),
            "connect": t("连接未通过。请核对主机指纹、程序版本、授权期限和站点环境。",
                         "Check the pinned host, installed version, policy expiry and site environment.")
        }.get(failure, t("当前操作已失效，请重新核对。", "Expired decision. Review again."))
        view.append('<p class="alert" role="alert">' + message + '</p>')
    if s.get("reports_open"):
        view += ['<p class="note" role="status" data-report-notice>',
                 t("报告窗口已打开。为保护取回进度，关闭报告窗口后可刷新工程状态。",
                   "Reports are open. Close the report window to refresh project status without interrupting transfers."),
                 '</p>']
    if busy:
        view.extend(['<p role="status">', t("正在核对，请保持窗口打开…", "Checking. Keep this window open…"),
                     '</p></section></main></html>'])
        return "".join(view)
    if pos == 0:
        if step == "expired":
            view.append('<p class="alert" role="alert">' + t("会话已过期，重新连接后可核对同一工程。", "Session expired. Reconnect to review the same project.") + '</p>')
        view += ['<p class="note">', t("验证已登记的站点、权限、队列和软件。连接时不上传结构，不提交作业。",
                                        "Check the registered site, permissions, queue and software. No upload or submission."),
                 '</p><footer>', button("connect", "连接并检测", "Connect and check", True), '</footer>']
    elif pos == 1:
        view += ['<p class="note">', t("选择一个含显式氢的三维结构。仅支持中性、单重态。",
                                      "Choose one neutral, singlet 3D structure with explicit hydrogens."),
                 '</p><form><label class="full">', t("结构文件", "Structure file"),
                 '<input id="structure" type="file" accept=".sdf,.zip' + (',.json' if "v62_dft_max" in s else '') + '" required><small>',
                 t("单份 SDF 或 Studio 单候选 ZIP，最大 2 MiB。ZIP 中只取 SDF。",
                   "One SDF or single-candidate Studio ZIP up to 2 MiB. Only the SDF is extracted from ZIP."),
                 '</small></label><label>', t("候选编号", "Candidate ID"),
                 '<input id="candidate" required maxlength="24" value="Sample1" pattern="[A-Za-z][A-Za-z0-9_]{0,23}"><small>',
                 t("字母开头，限英文、数字和下划线。", "Start with a letter. Use ASCII letters, digits and underscores."),
                 '</small></label><label>', t("计算协议", "Protocol"), '<select id="mode">']
        for key in s["modes"]:
            view.append(f'<option value="{key}">{modes[key]}</option>')
        view += ['</select></label>']
        if "v62_dft_max" in s:
            ceiling = s["v62_dft_max"]
            choices = sorted(s.get("v62_cores", [8]))
            view += ['<div class="full"><small>', t("可导入工作台 V6.2 JSON，自动回填计算选项。站点 OMol 已核验。",
                     "Studio V6.2 JSON fills in your calculation settings. Station OMol verified."), '</small>',
                     '<small id="planError" class="alert" role="alert" hidden>',
                     t("无法载入此方案。请核对 JSON、候选编号、批准的模式、溶剂、核数与 DFT 上限，或重新选择结构文件。",
                       "Cannot load this plan. Check the JSON, candidate ID, approved mode, solvent, cores and DFT limit, or select another structure."),
                     '</small></div>',
                     '<label data-v62 hidden>', t("溶剂","Solvent"), '<select id="v62Solvent">']
            for name in CREST_ALPB_SOLVENTS:
                view.append(f'<option value="{name}">{name}</option>')
            view += ['</select></label><label data-v62 hidden>',t("DFT 起点上限","DFT budget"),
                     f'<input id="v62Dft" type="number" min="1" max="{ceiling}" required value="{min(6,ceiling)}"></label>']
            view += ['<label data-v62 hidden>', t("每项 CPU 核数","CPU cores per job"),
                     '<select id="v62Cores" aria-describedby="cpuHint">']
            for n in (8, 16):
                suffix = t(" 核", " cores") + (t("（默认）", " (default)") if n == 8 else "")
                disabled = "" if n in choices else " disabled"
                view.append(f'<option value="{n}"{disabled}>{n}{suffix}</option>')
            view += ['<option value="custom">', t("手动设置","Custom"), '</option></select></label>',
                     '<label id="customCoreField" data-v62 hidden>', t("手动核数","Custom core count"),
                     '<input id="v62CustomCores" inputmode="numeric" pattern="[0-9]+" '
                     'aria-describedby="cpuHint" required></label>',
                     '<small class="full" data-v62 id="cpuHint" hidden>',
                     t("站点已批准的核数为 ", "Approved CPU counts are "), ", ".join(map(str, choices)),
                     t("。核数相同时，请按内存选择资源档。", ". For matching counts, choose the memory preset."),
                     '</small><small class="full warn" id="coreWarning" role="status" hidden>',
                     t("请选择站点已批准的核数。修改带核数的导出方案请回工作台重新导出。",
                       "Choose an approved core count. Re-export a plan to change its explicit CPU request."),
                     '</small>']
        view += ['<label class="full">', t("站点资源档", "Approved allocation"), '<select id="preset" required>']
        for i, item in enumerate(s["options"]):
            label = f'{item["cores"]} CPU · {item["memory_gb"]} GiB · MaxCore {item["maxcore"]} MB · {s["walltime"]}'
            approved = "1" if item["cores"] in s.get("v62_cores", [8]) else "0"
            view.append(f'<option data-v62-ok="{approved}" data-cores="{item["cores"]}" value="{i}">{label}</option>')
        view += ['</select></label></form><footer><small>',
                 t("预览只发送编号、结构摘要、大小、原子数和选项。", "Preview sends only ID, digest, size, atom count and selections."),
                 '</small>', button("preview", "预览资源", "Preview resources", True), '</footer>']
    else:
        r = s["resources"]
        if s["mode"] in V62:
            poly = s["mode"] == "v62_polyol"
            n = s["n_dft"]
            sph = max(60, 3*n) if poly else max(40, 2*n)
            view += ['<p class="note">',modes[s["mode"]],' · ',e(s["solvent"]),
                     f' · {r["cores"]} CPU · CREST V4 → GFN2 → OMol → SPH ≤ {sph} → DFT ≤ {n}</p>',
                     '<small>B97-3c · ', 'CPCM' if poly else 'gas', ' → SMD → Shermo → NMR_fast · CPCM</small>']
        else:
            view += ['<p class="note">', modes[s["mode"]], ' · CHCl₃ · CREST GFN2-xTB / ALPB</p>']
        if pos < 4:
            protocol = (t("按 GFN2 电子能加权，不做 DFT 精修。", "GFN2 electronic weights, no DFT.")
                        if s["mode"] == "quick" else
                        t("B97-3c 优化与频率，wB97M-V 单点，PBE0/pcSseg-1 位移预测。",
                          "B97-3c optimization and frequencies, wB97M-V energy, PBE0/pcSseg-1 shift prediction."))
            view += ['<small>', t("电荷 0 · 单重态 · ", "Charge 0 · singlet · "), protocol, '</small>']
            cards = [(str(r["cores"])+" CPU", t("1 个节点 · 1 个作业", "1 node · 1 job")),
                     (str(r["memory_gb"])+" GiB", t("程序内存预算", "Application budget")),
                     (e(r["walltime"]), t("最长运行时间", "Wall time limit"))]
            view.append('<div class="grid">')
            for value, label in cards:
                view.append(f'<div><b>{value}</b>{label}</div>')
            view += ['</div><table>']
            rows = [(t("队列与资源", "Allocation"), "pub_cpu · " + e(r["argv"][3])),
                    (t("核时上限", "Core-hour limit"), f'{r["core_hours"]:.3f} ' + t("核时，费用未知", "core-hours, rate unknown")),
                    (t("优化 / 频率 / 单点 MaxCore", "Opt / Freq / SP MaxCore"), (f'{r["maxcore"]} MB × {r["cores"]} = {r["maxcore"] * r["cores"]} MB'
                                      if s["mode"] != "quick" else t("快筛不调用 ORCA", "No ORCA in quick screen"))),
                    (t("结构摘要", "Structure digest"), f'{e(s["tag"])} · {s["size"]} B')]
            if s["mode"] != "quick":
                cap = s["nmr_maxcore"]
                rows.append(("NMR_fast MaxCore", f'{cap} MB × {r["cores"]} = {cap * r["cores"]} MB'))
            for name, value in rows:
                view.append(f'<tr><th>{name}</th><td>{value}</td></tr>')
            view += ['</table><small>', t("登记的节点内存", "Registered node memory"), f' {s["node_gib"]} GiB · ',
                     t("程序预算外须留超过 4 GiB。实际分配在计算节点复核。",
                       "Reserve over 4 GiB beyond the budget. The worker checks actual allocation."), '</small>']
        if pos == 2:
            view += ['<p>', t("下一步上传此 SDF，在站内创建私有工程并执行预检。此时不会提交作业。",
                               "Next, upload this SDF, freeze a private project and run checks. No job is submitted."),
                     '</p><footer>', button("back", "返回修改", "Edit"), button("create", "上传并建项", "Upload and create", True), '</footer>']
        elif pos == 3:
            view += ['<p>', t("工程已冻结，预检通过。确认凭据", "Project frozen and checked. Receipt"),
                     ' <code>', e(s["receipt"]), '</code></p>',
                     '<label class="confirm"><input id="approve" type="checkbox" autocomplete="off">',
                     t("我确认按以上设置提交 1 个真实 PBS 作业，可能产生费用。", "I approve one real PBS job with these settings. Charges may apply."),
                     '</label><footer><small>', t("提交后请刷新状态，勿重复提交。", "Refresh status after submitting. Do not resubmit."),
                     '</small>', button("submit", "确认提交", "Submit job", True), '</footer>']
        elif step == "blocked":
            view += ['<p class="alert" role="alert">',
                     t("建项尚未完成。请联系站方核查，再断开并重新连接原工程。预览摘要不能用于提交。",
                       "Project setup is incomplete. Check with the site, then disconnect and reopen the same project. "
                       "The preview digest cannot authorize submission."),
                     '</p><p>', t("预览摘要", "Preview digest"), ' <code>', e(s["receipt"]), '</code></p>']
        else:
            if step == "awaiting":
                view += ['<p class="alert" role="alert">', t("作业退出码为 0，所需文件尚未全部可读。请稍后刷新，持续缺失时在站内核对。请勿重投。",
                                                "Exit code 0. Some required files are unavailable. Refresh later. Check persistent gaps on site. Do not resubmit."), '</p>']
            if step in ("unknown", "missing", "failed"):
                view += ['<p class="alert" role="alert">', t("请在站内核对记录。不要重新提交，队列记录消失不能证明成功。",
                                                "Check on-site records. Do not resubmit. A missing queue record does not establish success."), '</p>']
            if step == "complete" or s.get("files"):
                view += ['<p>', t("站内报告已核验", "On-site report verified"),
                         f' · {s["files"]} ', t("个文件", "files"), f' · {s["attachments"]} ', t("个附件", "attachments"), '</p>']
            if step != "unknown":
                view += ['<small>', t("站内三份受理记录已生成并核对一致。", "Three matching admission records verified on site."),
                         '</small><code>pbs-requests.json · workflow/submissions.tsv · 提交记录.json</code>']
            if s.get("receipt"):
                view += ['<p>', t("回执", "Receipt"), ' <code>', e(s["receipt"]), '</code></p>']
            view += ['<footer><small>', t("刷新只查询当前工程，不触发取回。", "Refresh only checks this project. No transfer."),
                     '</small>', button("status", "刷新状态", "Refresh status", True), '</footer>']
    if s.get("reports") and step in ("offline", "complete", "missing"):
        view += ['<footer><small>', t("取回需要独立登记。可离线查看已保存的版本。",
                                     "Transfers require approval. Saved versions open offline."), '</small>',
                 button("reports", "取回与本地报告", "Retrieve and view reports"), '</footer>']
    view += ['</section><aside>', t("断开或关闭窗口不会取消作业。重新连接，选择同一文件、编号和设置，可回到原工程。",
                                    "Disconnecting leaves jobs intact. Reconnect with the same file, ID and selections to reopen."),
             '</aside></main></html>']
    return "".join(view)
