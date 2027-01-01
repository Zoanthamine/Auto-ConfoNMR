"""Trusted PBS report window. No browser bindings, remote paths or arbitrary downloads."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from html import escape
from pathlib import Path
import sys
from threading import Event

import desktop_host
from pbs_live_ssh import exchange
from pbs_panel import _STYLE
from pbs_report_library import Library, Remote, catalog
from pbs_ssh import Profile
from studio_pages import REPORT_PREFIX
from studio_viewer import _CLICK


_ORIGIN = "https://pbs-reports.invalid/"


_STYLE += """
main{max-width:1160px}header{margin-bottom:20px}header div,footer div{display:flex;gap:8px;flex-wrap:wrap}
button:disabled{opacity:.5;cursor:not-allowed}button:focus-visible{outline:3px solid #58b5a0}
h2{font-size:17px;margin:0 0 10px}.bar{padding:12px 0;border-bottom:1px solid #e4eeee}
.bar:last-child{border:none}section{overflow-wrap:anywhere}iframe{height:76vh;margin-top:12px}
pre{max-height:45vh;overflow:auto;padding:14px;background:#f1f6f6}img{max-width:100%}
progress{width:100%;accent-color:#006759}label{display:block;background:#fff3dc;padding:12px;border-radius:8px}
.grid div b{display:block}.files{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
"""
_LISTENER = """() => {
  let item = null, approved = false
  const check = document.querySelector('#accept'), submit = document.querySelector('[data-do=receive]')
  if(check) check.onclick = e => {
    if(!e.isTrusted) e.preventDefault()
    approved = e.isTrusted && check.checked
    submit.disabled = !approved
  }
  function send(op, key) {
    if(item || (op === 'receive' && !(approved && check.checked))) return
    item = {op, key}
    document.querySelectorAll('button,input').forEach(el => el.disabled = true)
  }
  document.onclick = e => {
    const btn = e.target.closest('button[data-do]')
    if(e.isTrusted && btn && !btn.disabled) send(btn.dataset.do, btn.dataset.key)
  }
  const frame = document.querySelector('#report')
  if(frame) window.onmessage = e => {
    if(e.source === frame.contentWindow && e.origin === 'null' && e.data?.type === 'studio-attachment'
       && navigator.userActivation.isActive && typeof e.data.key === 'string') send('file',e.data.key)
  }
  return () => item
}"""


_READER = """<script>
document.addEventListener('click', event => {
  const a = event.target.closest('a[href^="#"]:not([data-file-key])')
  if (!a) return
  event.preventDefault()
  let id
  try { id = decodeURIComponent(a.getAttribute('href').slice(1)) } catch { return }
  document.getElementById(id)?.scrollIntoView({behavior:'instant', block:'start'})
}, true)
// Capture the nearest visible section before the report translates its text.
window.addEventListener('message', e => {
  if (e.source !== parent || e.data?.type !== 'autoconfonmr-set-lang' || !scrollY) return
  const anchors = [...document.querySelectorAll('section[id],h1[id],h2[id],h3[id],div[id]')]
  const near = anchors.map(el => [el, el.getBoundingClientRect()])
    .filter(([,r]) => r.height && r.top < innerHeight && r.bottom > 0)
    .sort((a,b) => Math.abs(a[1].top) - Math.abs(b[1].top))[0]
  if (near) requestAnimationFrame(() => {
    if (near[0].isConnected) scrollBy({top:near[0].getBoundingClientRect().top - near[1].top,behavior:'instant'})
  })
})
</script>"""

_LANGUAGE = """(frame, {lang, labels, html}) => {
  const send = () => frame.contentWindow.postMessage({type:'autoconfonmr-set-lang',lang}, '*')
  document.documentElement.lang = lang === 'en' ? 'en' : 'zh-CN'
  for (const [selector, text] of Object.entries(labels)) {
    const el = document.querySelector(selector)
    if (el) el.textContent = text
  }
  if (html) {
    frame.onload = send
    frame.srcdoc = html
  } else send()
}"""


def local_library():
    return Library(Path.home() / ".confonmr-pbs-reports")


class Reports:
    def __init__(self, page, guard, library, call=None, proof=None, english=False):
        self.page, self.guard, self.library, self.call = page, guard, library, call
        guard()
        # A blank top-level site crashes some Chromium builds when committing
        # a large opaque srcdoc. Provide a fixed in-memory origin, never DNS.
        def shell(route):
            req = route.request
            if req.url == _ORIGIN and req.is_navigation_request() and req.frame == page.main_frame:
                route.fulfill(status=200, content_type="text/html", body=REPORT_PREFIX)
            else:
                route.abort()
        page.route("**/*", shell)
        page.goto(_ORIGIN)
        self.proof, self.english = proof, english
        self.listener = self.future = self.remote = self.reader = self.stats = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.stop = Event()
        self.rows, self.step, self.done = [], "home", 0
        try:
            self.render()
        except Exception:
            self.close()
            raise

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        if not self.page.is_closed():
            self.page.close()

    def valid(self):
        self.guard()
        if self.page.is_closed() or self.page.url != _ORIGIN or self.stop.is_set():
            raise PermissionError("Expired window")

    def t(self, zh, en):
        return en if self.english else zh

    def render(self, error=False):
        self.valid()
        t = self.t
        busy = self.future is not None

        def button(op, zh, en, key="", primary=False):
            disabled = " disabled" if busy or op == "receive" else ""
            cls = ' class="primary"' if primary else ""
            return (f'<button data-do="{op}" data-key="{escape(key)}"{cls}{disabled}>'
                    f'{escape(t(zh, en))}</button>')

        view = [REPORT_PREFIX, "<title>PBS · ", t("报告库", "Report library"), "</title><style>", _STYLE,
                f'</style><main data-step="{self.step}"><header><b>Auto-ConfoNMR · PBS</b><div>',
                button("home", "本地报告", "Local reports") if self.step != "home" else "",
                button("language", "English", "中文"), "</div></header>"]
        if error:
            view += ['<p role="alert" class="warn">',
                     t("核验未通过。请检查连接、权限、版本和本地文件。重新预览同一版本可续传，勿重投作业。",
                       "Check access, connection, version and local files. Review the same version to resume. Do not resubmit."),
                     '</p>']
        if busy:
            view += ['<section role="status"><h2>', t("正在核对站内报告", "Checking publication"),
                     '</h2><progress></progress><p id="progress"></p></section>']
        elif self.step == "home":
            view += ['<section><div class="bar"><h1>', t("本地报告", "Local reports"), '</h1>',
                     button("list", "查询可取回报告", "Find approved reports", primary=True) if self.call else "",
                     '</div><p>', t("仅查看本机已核验版本。报告保留到手动清理。", "Verified local copies stay until manually removed."),
                     '</p><small>', escape(str(self.library.base)), '</small>']
            items = self.library.entries(self.proof)
            if not items:
                view += ["<p>", t("暂无本地报告。", "No saved reports."), "</p>"]
            for row in items:
                if not row:
                    view += ['<p class="warn">', t("一份登记损坏。", "Damaged receipt."), '</p>']
                    continue
                view += ['<div class="bar"><div><b>', escape(row["candidate"]), ' · ', self.mode(row),
                         '</b><br>', escape(row["sample"]), ' · ', t("版本 ", "Pin "), '<code>', row["pin"][:12],
                         '</code><br><code>', escape(row["version"]), '</code></div>',
                         button("open", "离线查看", "Open offline", row["pin"]), '</div>']
            view += ['</section>']
        elif self.step == "list":
            view += ['<section><h1>', t("站内可取回报告", "Approved publications"), '</h1>']
            if not self.rows:
                view += ['<p>', t("没有匹配的交付登记，请在站内核对权限。", "No matching approval. Check with the site."), '</p>']
            for row in self.rows:
                view += ['<div class="bar"><div><b>', self.mode(row), '</b><br><code>',
                         t("建项凭据 ", "Project receipt "), row["proof"][:12], t(" · 版本 ", " · Pin "), row["pin"][:12],
                         '</code></div>', button("review", "预览取回范围", "Review scope", row["pin"], True), '</div>']
            view += ['</section>']
        elif self.step == "review":
            src = self.remote
            view += ['<section><h1>', t("确认取回", "Review transfer"), '</h1><p>',
                     '<b>', escape(src.release.origin.candidates[0]), '</b> · ', self.mode(src.row), '<br>',
                     escape(src.release.origin.samples[0]), ' · ', t("建项凭据 ", "Project receipt "),
                     '<code>', src.row["proof"][:12], '</code>', t(" · 版本 ", " · Pin "), '<code>', src.pin[:12], '</code>',
                     '</p><code>', src.release.version, '</code><div class="grid">']
            for value, label in [(src.size, t("总字节", "Bytes")), (len(src.index["files"]), t("取回文件", "Included")),
                                 (src.index["excluded"], t("仅留站内", "Excluded"))]:
                view.append(f'<div><b>{value:,}</b>{label}</div>')
            view += ['</div><details><summary>', t("文件与 SHA-256", "Files and SHA-256"), '</summary>']
            for name, info in sorted(src.index["files"].items()):
                view += ['<p>', escape(name), ' · ', str(info["size"]), ' B<br><code>', info["sha256"], '</code></p>']
            view += ['</details><small>', t("本机保存位置", "Saved locally"), ' · ', escape(str(self.library.base)),
                     '</small><p>', t("仅含诊断报告和获准的派生表、图。可能包含计算结构与预测数据。原始文件、配置和日志留站。",
                                      "Contains derived reports, tables and plots, possibly computed structures and predictions. Raw files, settings and logs stay on site."),
                     '</p><label><input id="accept" type="checkbox" autocomplete="off"> ',
                     t("我确认有权取回此版本到当前用户目录，保留至手动清理。",
                       "I am authorized to save this version privately until manual removal."),
                     '</label><footer>', button("back", "返回", "Back"),
                     button("receive", "确认取回或续传", "Download or resume", primary=True), '</footer></section>']
        elif self.step == "report":
            result = self.reader.preview()
            view += ['<section><h1></h1><code>', escape(self.reader.version), '</code>']
            if self.stats:
                view.append('<p id="stats"></p>')
            view += ['<small id="excluded"></small><div class="files">']
            for key, info in result["files"].items():
                view.append(button("file", info["name"], info["name"], key))
            view += ['</div><div id="attachment"></div><iframe id="report" sandbox="allow-scripts" title="PBS"></iframe></section>']
        view += ['</main>']
        if self.listener:
            self.listener.dispose()
        self.page.set_content("".join(view))
        self.listener = self.page.evaluate_handle(_LISTENER)
        if self.step == "report" and not busy:
            self.report_language(REPORT_PREFIX + _CLICK + _READER + result["html"])

    def report_language(self, html=None):
        t = self.t
        labels = {"title": "PBS · " + t("报告库", "Report library"),
                  "[data-do=home]": t("本地报告", "Local reports"),
                  "[data-do=language]": t("English", "中文"),
                  "h1": t("本地诊断报告", "Local diagnostic report"),
                  "#excluded": t("仅站内文件 ", "On-site only ") + str(self.reader.excluded),
                  "#truncated": t("只预览前 64 KiB", "First 64 KiB only")}
        if self.stats:
            labels["#stats"] = (t("已核验 · 本次接收 ", "Verified · received ") + str(self.stats["received"])
                                + " B · " + t("复用 ", "reused ") + str(self.stats["reused"]) + " B")
        self.page.locator("#report").evaluate(_LANGUAGE, dict(lang=t("zh", "en"), labels=labels, html=html))

    def resume_reader(self):
        self.page.evaluate("document.querySelectorAll('button').forEach(e=>e.disabled=false)")
        self.listener.dispose()
        self.listener = self.page.evaluate_handle(_LISTENER)

    def mode(self, row):
        if row["mode"] is None:
            return self.t("模式待核对 · 重新核验同版可补齐", "Mode unverified · verify this version again")
        if row["mode"] == "v62_polyol":
            return self.t("V6.2 多氢键 · NMR_fast", "V6.2 multiple H bonds · NMR_fast")
        if row["mode"] == "v62":
            return self.t("V6.2 普通 · NMR_fast", "V6.2 standard · NMR_fast")
        return self.t("构象快筛", "Quick screen") if row["mode"] == "quick" else "NMR_fast"

    def receive(self):
        src = self.remote

        def check():
            if self.stop.is_set():
                raise PermissionError("Window closed")
        src.guard = check
        self.done = 0
        src.progress = lambda total: setattr(self, "done", total)
        return self.library.save(src)

    def start(self, step, work, *args):
        self.pending = step
        self.future = self.pool.submit(work, *args)

    def finish(self):
        work, self.future = self.future, None
        value = work.result()
        if self.pending == "list":
            self.rows = value
        elif self.pending == "review":
            self.remote = value
        else:
            self.reader = self.library.open(self.remote.pin, self.proof)
            self.stats = value
        self.step = self.pending

    def act(self, op, key):
        if op == "language":
            self.english = not self.english
            if self.step == "report":
                self.report_language()
                self.resume_reader()
                return
        elif op == "home":
            self.step, self.reader, self.stats, self.remote = "home", None, None, None
        elif op == "list" and self.step == "home" and self.call:
            self.start("list", catalog, self.call, self.proof)
        elif op == "review" and self.step == "list":
            row, = [r for r in self.rows if r["pin"] == key]
            self.start("review", Remote, self.call, row)
        elif op == "back" and self.step == "review":
            self.step, self.remote = "list", None
        elif op == "receive" and self.step == "review":
            self.start("report", self.receive)
        elif op == "open" and self.step == "home":
            self.reader = self.library.open(key, self.proof)
            self.step = "report"
        elif op == "file" and self.step == "report":
            obj = self.reader.download(key)
            if obj.media == "text/csv":
                html = '<pre>' + escape(obj.content[:65536].decode("utf-8-sig", errors="replace")) + '</pre>'
                if len(obj.content) > 65536:
                    html += '<small id="truncated">' + self.t("只预览前 64 KiB", "First 64 KiB only") + '</small>'
            elif obj.media == "image/svg+xml":
                html = '<img alt="plot" src="data:image/svg+xml;base64,' + base64.b64encode(obj.content).decode() + '">'
            else:
                raise PermissionError
            self.page.locator("#attachment").evaluate("(el,t)=>{el.innerHTML=t;el.scrollIntoView()}", html)
            self.resume_reader()
            return
        else:
            raise PermissionError
        self.render()

    def tick(self):
        try:
            self.valid()
            if self.future:
                if self.future.done():
                    self.finish()
                    self.render()
                elif self.pending == "report":
                    self.page.locator("#progress").evaluate("(el,n)=>el.textContent=n", f"{self.done:,} B / {self.remote.size:,} B")
                return
            item = self.listener.evaluate("read=>read()")
            if item:
                self.valid()
                self.act(item["op"], item["key"])
        except Exception:
            if self.stop.is_set() or self.page.is_closed():
                self.close()
                return
            self.step, self.reader, self.stats, self.remote = "home", None, None, None
            try:
                self.render(error=True)
            except Exception:
                self.close()


def gui(profile=None):
    from playwright.sync_api import sync_playwright
    owner = desktop_host.identity()
    call = (lambda action, **kw: exchange(profile, action, **kw)) if profile else None

    def guard():
        if owner != desktop_host.identity():
            raise PermissionError

    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=False, args=["--disable-background-networking", "--disable-sync"])
        try:
            ctx = browser.new_context(offline=True, service_workers="block", accept_downloads=False)
            ctx.route("**/*", lambda route: route.abort())
            page = ctx.new_page()
            panel = Reports(page, guard, local_library(), call)
            try:
                while browser.is_connected() and not page.is_closed():
                    panel.tick()
                    if not page.is_closed():
                        page.wait_for_timeout(150)
            finally:
                panel.close()
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    option = parser.add_mutually_exclusive_group(required=True)
    option.add_argument("--offline", action="store_true")
    option.add_argument("--registration", type=Path)
    args = parser.parse_args()
    try:
        if args.registration:
            with args.registration.open("rb") as source:
                gui(Profile.load(source.read(8193)))
        else:
            gui()
    except Exception:
        sys.exit("Check your private PBS registration, storage and desktop dependencies.")
