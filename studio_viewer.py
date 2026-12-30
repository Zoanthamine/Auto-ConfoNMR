"""Static control-origin viewer. Never interpolate report bytes or a session into this document."""
import json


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
    return _VIEWER.replace("{{prefix}}", literal)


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
iframe{border:0;width:100%;min-height:0;flex:1}
@media screen and (max-width:520px), screen and (max-height:480px){
 header{gap:.2rem .75rem;padding:.5rem .75rem}
}
</style></head><body><main>
<header><h1>Auto-ConfoNMR · 已登记报告</h1>
<span role="status" id="status">请从本机受信应用打开报告。</span></header>
<iframe id="preview" title="已登记报告预览" sandbox="allow-scripts allow-downloads"
 referrerpolicy="no-referrer"></iframe></main>
<script>
(() => {
  const status = document.getElementById('status');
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
  window.openReport = async (id, token) => {
    const current = active = {};
    const next = frame.cloneNode(false);
    next.removeAttribute('srcdoc');
    frame.replaceWith(next);
    frame = next;
    show('正在核对报告…');
    try {
      if (!/^[0-9a-f]{32}$/.test(id)) throw Error();
      const root = '/api/reports/' + id;
      const preview = await (await read(root, token)).json();
      if (current !== active) return;
      const files = new Map(Object.entries(preview.files));
      current.save = async key => {
        if (!files.has(key) || current.busy) return;
        const item = files.get(key);
        current.busy = true;
        show('正在核对 ' + item.name);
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
          show('已核验 ' + item.name);
        } catch {
          if (current === active) show('附件不可用。请核对已发布版本和会话。', true);
        } finally {
          current.busy = false;
        }
      };
      frame.srcdoc = {{prefix}} + preview.html;
      show(files.size ? '可下载 ' + files.size + ' 份附件' : '此报告未声明可下载的附件。');
    } catch {
      if (current === active) show('无法打开报告。请从本机应用确认版本和会话。', true);
    }
  };
  window.addEventListener('message', event => {
    if (event.source === frame.contentWindow && event.origin === 'null' &&
        event.data?.type === 'studio-attachment' && navigator.userActivation.isActive)
      active?.save?.(event.data.key);
  });
})();
</script></body></html>"""
