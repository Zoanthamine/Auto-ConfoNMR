"""Offline task receipt view. No control routes, external resources or persistence."""
from html import escape

from task_query import Observation


_SOURCE = {"native": "本机台账", "memory": "内存替身"}
_STATUS = {
    "available": ("记录可用", "可查看该请求的回执。计算结果和报告仍需单独核验。"),
    "unknown": ("未核实", "回执不完整或读取失败。保留原请求，等待核对。"),
    "missing": ("未找到记录", "本次查找没有匹配项，受理情况未核实。"),
    "stale": ("历史记录", "确认时间超过五分钟，当前状态未核实。"),
    "rejected": ("有批次被拒绝", "请逐批核对已有回执。原先受理的批次仍需保留。"),
    "denied": ("查询被拒绝", "权限、身份或通道不匹配，受理情况未核实。"),
}
_BATCH = {"recorded": "已受理", "unconfirmed": "待核实", "rejected": "已拒绝", "unsent": "未发送"}
_STATE = {"queued": "排队中", "reserved": "已预留资源", "registered": "已登记",
          "permitted": "已获许可，启动待核实", "consumed": "许可已使用，运行情况待核实",
          "exited": "已退出，结果待核验"}
_STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f3f6f6;color:#183136;font:16px/1.6 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:880px;margin:6vh auto;padding:0 24px}
header,section{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
header{border-bottom:1px solid #cedbda;padding-bottom:14px;font-size:14px}
header b{letter-spacing:.04em}
header span{color:#086660}
h1{font-size:30px;line-height:1.3;margin:28px 0 18px}
h2{font-size:18px;margin:28px 0 10px}
aside{border-left:4px solid #a65c16;background:#fff3de;padding:14px 18px;border-radius:4px}
aside.available{border-color:#087669;background:#ddf3ed}
aside b{font-size:18px}
aside p{margin:4px 0 0}
dl,article{background:white;padding:20px;border:1px solid #dae4e4;border-radius:12px}
dl{display:grid;grid-template-columns:6em 1fr;gap:8px 12px}
dt,footer,small{color:#516568}
dd{margin:0;min-width:0}
code{font:14px/1.6 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
article{margin:10px 0}
article div{margin-top:14px;padding-top:12px;border-top:1px solid #e0e9e9}
article strong{color:#125a55}
footer{font-size:14px;margin-top:24px}
@media(max-width:480px){main{padding:0 14px;margin-top:20px}dl{display:block}dd{margin-bottom:10px}}
"""


def render(view: Observation) -> str:
    title, detail = _STATUS[view.status]
    req = view.request
    identity = ""
    if view.status != "denied":
        identity = f"""<dl>
<dt>站点</dt><dd>{escape(req.site)}</dd>
<dt>主体代号</dt><dd>{escape(req.subject)}</dd>
<dt>请求标识</dt><dd><code>{escape(req.request)}</code></dd>
<dt>最后确认</dt><dd>{escape(view.confirmed_at or "暂无确认时间")}</dd></dl>"""
    cards = []
    for index, batch in enumerate(view.batches, start=1):
        parts = [f"""<article><section><b>第 {index} 批</b><strong>{_BATCH[batch.status]}</strong></section>
<small>批次标识</small> <code>{escape(batch.batch)}</code>"""]
        for item in batch.attempts:
            state = "待核实" if item.uncertain else _STATE[item.state]
            parts.append(f"""<div><section><b>候选 {escape(item.candidate)}</b><span>{state}</span></section>
<small>尝试标识</small> <code>{escape(item.attempt)}</code></div>""")
        cards.append("".join(parts) + "</article>")
    heading = f"<h2>批次回执 · {len(cards)}</h2>" if cards else ""
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>任务回执 · Auto-ConfoNMR</title><style>{_STYLE}</style>
<main><header><b>Auto-ConfoNMR</b><span>只读查询 · {_SOURCE[view.source]}</span></header>
<h1>任务回执</h1>
<aside class="{view.status}"><b>{title}</b><p>{detail}</p></aside>
{identity}{heading}{"".join(cards)}
<footer>本页只显示已有记录。不要据此重发请求、取消任务或清除锁。</footer>
</main></html>
"""
