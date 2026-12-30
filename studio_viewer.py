"""Static control-origin viewer. Never interpolate report bytes or a session into this document."""
import json


# Both trusted documents use this static formatter. Only textContent receives
# the local sample name, release ID and whitelisted pairing labels.
REPORT_SUMMARY = """
  function reportSummary(info) {
    const shifts = {
      paired_experiment:t('按归属表配对','Paired by assignment table'),
      auto_sorted_unassigned:t('自动排序配对，未归属','Auto-sorted pairing, unassigned'),
      assignment_required:t('未配对，缺少归属表','Unpaired, assignment table required'),
      theory_only:t('未配对，仅理论值','Unpaired, theory only'),
      disabled:t('未启用','Disabled')
    };
    const modules = {
      paired_experiment:t('已配对','Paired'), unpaired_for_sample:t('本样品未配对','Unpaired for this sample'),
      theory_only:t('仅理论值','Theory only')
    };
    const parts = [t('样品','Sample') + ' · ' + info.sample, t('版本','Version') + ' · ' + info.version];
    if (info.prediction === true) parts.push(t('仅预测','Prediction only'));
    parts.push(t('化学位移','Chemical shifts') + ' · ' +
      (shifts[info.shift_status] || t('配对状态未知','Pairing unknown')));
    for (const kind of ['j','noe','ecd']) {
      const label = modules[info.module_status?.[kind]];
      if (label) parts.push(kind.toUpperCase() + ' · ' + label);
    }
    return parts.join(' / ');
  }
"""


# Keep the sandbox opaque. It can identify a clicked link but receives no
# credentials, authenticated response or path on the host.
_CLICK = """<script>
document.addEventListener('click', event => {
  const anchor = event.target.closest('a[data-file-key]');
  if (!anchor) return;
  event.preventDefault();
  if (event.isTrusted && anchor.hash === '#download-' + anchor.dataset.fileKey)
    parent.postMessage({type:'studio-attachment', key:anchor.dataset.fileKey}, '*');
}, true);
</script>"""


def viewer(prefix):
    # The prefix is a server constant. Escape the closing script tag for
    # the outer HTML parser before using the literal inside JavaScript.
    literal = json.dumps(prefix + _CLICK).replace("</", "<\\/")
    return _VIEWER.replace("{{prefix}}", literal).replace("{{report_summary}}", REPORT_SUMMARY)


_VIEWER = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Auto-ConfoNMR · 已登记报告</title>
<style>
body{margin:0;background:#f4f7fb;color:#18324c;font:15px/1.55 system-ui,sans-serif}
main{height:100vh;height:100dvh;display:flex;flex-direction:column}
header{display:flex;align-items:baseline;flex-wrap:wrap;gap:.35rem 1.2rem;padding:.85rem 1.5rem;
 box-sizing:border-box;max-height:50%;overflow:auto;overflow-wrap:anywhere;flex:none;
 background:#fff;border-bottom:1px solid #d6e0ea}
h1{font-size:1rem;margin:0}#status{color:#305f61}#status.error{color:#9c341d}
#reportSummary{flex-basis:100%}#reportSummary:empty{display:none}
iframe{border:0;width:100%;min-height:0;flex:1}
@media screen and (max-width:520px), screen and (max-height:480px){
 header{gap:.2rem .75rem;padding:.5rem .75rem}
}
</style></head><body><main>
<header><h1>Auto-ConfoNMR · 已登记报告</h1>
<span id="reportSummary"></span>
<span role="status" id="status">请从本机受信应用打开报告。</span></header>
<iframe id="preview" title="已登记报告预览" sandbox="allow-scripts allow-downloads"
 referrerpolicy="no-referrer"></iframe></main>
<script>
(() => {
  const status = document.getElementById('status');
  const summary = document.getElementById('reportSummary');
  let english = false;
  const t = (zh,en) => english ? en : zh;
{{report_summary}}
  let frame = document.getElementById('preview');
  let active;
  function show(text, error=false) {
    status.textContent = text;
    status.classList.toggle('error', error);
  }
  async function read(url, token) {
    const reply = await fetch(url, {headers:{Authorization:'Bearer ' + token},
      credentials:'omit', redirect:'error', cache:'no-store'});
    if (!reply.ok) throw Error();
    return reply;
  }
  window.openReport = async (id, token, inEnglish=false) => {
    const current = active = {};
    english = inEnglish === true;
    document.documentElement.lang = t('zh-CN','en');
    document.title = document.querySelector('h1').textContent = 'Auto-ConfoNMR · ' + t('已登记报告','Registered report');
    summary.textContent = '';
    const next = frame.cloneNode(false);
    next.title = t('已登记报告预览','Registered report preview');
    next.removeAttribute('srcdoc');
    frame.replaceWith(next);
    frame = next;
    show(t('正在核对报告…','Checking report…'));
    try {
      if (!/^[0-9a-f]{32}$/.test(id)) throw Error();
      const root = '/api/reports/' + id;
      const preview = await (await read(root, token)).json();
      if (current !== active) return;
      const files = new Map(Object.entries(preview.files));
      if (preview.context) {
        summary.textContent = reportSummary(preview.context);
        document.title = [preview.context.sample,preview.context.version,document.title].join(' · ');
      }
      current.save = async key => {
        if (!files.has(key) || current.busy) return;
        const item = files.get(key);
        const path = preview.paths?.[key];
        current.busy = true;
        show(t('正在核对 ','Checking ') + (path || item.name));
        try {
          const reply = await read(root + '/files/' + key, token);
          if (reply.headers.get('Content-Type') !== item.type ||
              reply.headers.get('Content-Disposition') !== 'attachment; filename="' + item.name + '"')
            throw Error();
          const file = await reply.blob();
          const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
          const hex = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2,'0')).join('');
          if (item.size !== file.size || item.sha256 !== hex) throw Error();
          if (current !== active) return;
          const link = document.createElement('a');
          link.download = item.name;
          link.href = URL.createObjectURL(file);
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 30000);
          show(t('已核验 ','Verified ') + (path ? path + ' · SHA-256 ' + hex : item.name));
        } catch {
          if (current === active) show(t('附件不可用。请核对已发布版本和会话。',
            'Attachment unavailable. Check the published version and session.'), true);
        } finally {
          current.busy = false;
        }
      };
      frame.srcdoc = {{prefix}} + preview.html;
      show(files.size ? t('可下载 ' + files.size + ' 份附件','Available downloads · ' + files.size)
        : t('此报告未声明可下载的附件。','No downloads listed for this report.'));
    } catch {
      if (current === active) show(t('无法打开报告。请从本机应用确认版本和会话。',
        'Cannot open report. Check the version and session in the local application.'), true);
    }
  };
  window.addEventListener('message', event => {
    if (event.source === frame.contentWindow && event.origin === 'null' &&
        event.data?.type === 'studio-attachment' && navigator.userActivation.isActive)
      active?.save?.(event.data.key);
  });
})();
</script></body></html>"""
