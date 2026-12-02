"""Local-only browser studio for building Auto-ConfoNMR projects.

The server is a plain ``ThreadingHTTPServer`` bound to 127.0.0.1.  Every feature is
also exposed as a JSON endpoint so the workflow can be exercised without a browser
(see tests/test_v4_stage2.py).  No third-party frontend framework and no external
network asset is used.
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import diagnostic_report
import stereo_enum

MAX_BODY = 8*1024*1024


def _json_body(handler):
    length = int(handler.headers.get('Content-Length') or 0)
    if length <= 0:
        return {}
    if length > MAX_BODY:
        raise ValueError('请求体过大')
    payload = handler.rfile.read(length)
    try:
        return json.loads(payload.decode('utf-8'))
    except ValueError as exc:
        raise ValueError('请求体不是合法 JSON：'+str(exc))


# ------------------------------------------------------------------ api handlers
def api_inspect(payload):
    return stereo_enum.inspect_structure(payload.get('structure', ''),
                                         payload.get('fmt', 'smiles'))


def api_enumerate(payload):
    centers = payload.get('centers') or []
    if isinstance(centers, str):
        centers = [int(value) for value in centers.replace('，', ',').split(',') if value.strip()]
    return stereo_enum.enumerate_diastereomers(
        payload.get('structure', ''), centers, fmt=payload.get('fmt', 'smiles'),
        max_variants=int(payload.get('max_variants') or 32),
        energy_filter_kcal=float(payload.get('energy_filter_kcal') or 40.0))


def api_parse_nmr(payload):
    parsed = stereo_enum.parse_nmr_text(payload.get('text', ''))
    parsed['csv'] = stereo_enum.experiment_csv(parsed['rows'])
    return parsed


def _modules(payload):
    base = payload.get('modules') or {}
    from module_options import DEFAULT_MODULES, DEFAULT_ANALYSIS
    modules = dict(DEFAULT_MODULES)
    analysis = dict(DEFAULT_ANALYSIS)
    for key in modules:
        if key in base:
            modules[key] = bool(base[key])
    for key in analysis:
        if key in (payload.get('module_analysis') or {}):
            analysis[key] = bool(payload['module_analysis'][key])
    return modules, analysis


def api_prepare(payload):
    directory = Path(payload.get('directory') or '').expanduser()
    if not str(directory):
        raise ValueError('缺少建项目录')
    if directory.exists() and any(directory.iterdir()):
        raise ValueError('建项目录必须不存在或为空：'+str(directory))
    candidates = payload.get('candidates') or []
    if not candidates:
        raise ValueError('至少需要一个候选结构')
    mode = (payload.get('mode') or 'export').lower()
    inputs = directory/'inputs'
    inputs.mkdir(parents=True, exist_ok=True)
    structures, written = [], []
    for index, item in enumerate(candidates, 1):
        cid = str(item.get('id') or 'candidate_{:02d}'.format(index)).strip()
        text = item.get('pdb_text') or item.get('pdb') or ''
        if not text.strip():
            raise ValueError(cid+': 缺少 PDB 文本')
        path = inputs/(cid+'.pdb')
        path.write_text(text if text.endswith('\n') else text+'\n', encoding='utf-8')
        structures.append(path)
        written.append(str(path))
    rows = payload.get('experiment_rows') or []
    if not rows and payload.get('experiment_text'):
        rows = stereo_enum.parse_nmr_text(payload['experiment_text'])['rows']
    if rows:
        path = directory/'experiment.csv'
        path.write_text(stereo_enum.experiment_csv(rows), encoding='utf-8')
        written.append(str(path))
    result = {'ok': True, 'mode': mode, 'directory': str(directory), 'inputs': written,
              'command': 'bash 01_submit.sh'}
    if mode == 'prepare':
        import project_console
        modules, analysis = _modules(payload)
        project_console.prepare(
            directory, structures, charge=int(payload.get('charge') or 0),
            multiplicity=int(payload.get('multiplicity') or 1),
            nmr_profile=payload.get('nmr_profile') or 'legacy_pcm_g09',
            clustering_profile=payload.get('clustering_profile') or 'coarse',
            modules=modules, module_analysis=analysis,
            solvent=payload.get('solvent') or 'chloroform',
            budget_profile=payload.get('budget_profile') or 'rigid',
            opt_engine=payload.get('opt_engine') or 'orca_b97_3c',
            opt_solvation=payload.get('opt_solvation') or 'none')
        result['project'] = str(directory)
        result['job_json'] = str(directory/'job.json')
    else:
        result['note'] = ('已导出 PDB 与 experiment.csv；请在该目录运行 '
                          '00_new_project.sh 或 project_console.py prepare 完成建项')
    return result


ROUTES = {'/api/inspect': api_inspect, '/api/enumerate': api_enumerate,
          '/api/parse-nmr': api_parse_nmr, '/api/prepare': api_prepare}


# ------------------------------------------------------------------------ server
class Handler(BaseHTTPRequestHandler):
    server_version = 'ConfoNMRStudio/1.0'

    def log_message(self, fmt, *args):  # keep the console readable
        pass

    def _send(self, status, body, content_type):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(status)
        self.send_header('Content-Type', content_type+'; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split('?')[0]
        if path in ('/', '/index.html'):
            self._send(200, PAGE, 'text/html')
        else:
            self._send(404, json.dumps({'ok': False, 'error': '未知路径'}), 'application/json')

    def do_POST(self):
        path = self.path.split('?')[0]
        handler = ROUTES.get(path)
        if handler is None:
            self._send(404, json.dumps({'ok': False, 'error': '未知接口'}, ensure_ascii=False),
                       'application/json')
            return
        try:
            payload = _json_body(self)
            result = handler(payload)
            status = 200
        except Exception as exc:
            result = {'ok': False, 'error': str(exc)}
            status = 400
        self._send(status, json.dumps(result, ensure_ascii=False), 'application/json')


def create_server(host='127.0.0.1', port=0):
    return ThreadingHTTPServer((host, int(port)), Handler)


def start_server(host='127.0.0.1', port=0):
    server = create_server(host, port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, 'http://{}:{}'.format(host, server.server_address[1])


def _free_port(host='127.0.0.1'):
    with socket.socket() as probe:
        probe.bind((host, 0))
        return probe.getsockname()[1]


# -------------------------------------------------------------------------- page
PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Auto-ConfoNMR 建项工作台</title>
<style>
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;margin:0;background:#f5f6fa;color:#1f2430}
header{background:#1d2433;color:#fff;padding:18px 26px}
header h1{margin:0;font-size:20px}
header p{margin:4px 0 0;color:#b9c2d4;font-size:12px}
main{max-width:1180px;margin:0 auto;padding:20px}
section{background:#fff;border-radius:10px;padding:18px 22px;margin-bottom:16px;box-shadow:0 1px 4px rgba(15,23,42,.08)}
h2{font-size:17px;margin:0 0 12px;border-left:4px solid #3b5bdb;padding-left:10px}
textarea,input,select{font:inherit;border:1px solid #cbd3e1;border-radius:6px;padding:6px 8px;width:100%;box-sizing:border-box}
textarea{min-height:88px;font-family:Consolas,monospace;font-size:12px}
button{border:0;border-radius:6px;background:#3b5bdb;color:#fff;padding:7px 14px;cursor:pointer;font-size:13px}
button.ghost{background:#eef2ff;color:#3b5bdb}
.row{display:flex;gap:10px;flex-wrap:wrap;margin:8px 0}
.row>*{flex:1 1 180px}
.grid{display:flex;gap:16px;flex-wrap:wrap}
.card{border:1px solid #e3e8f2;border-radius:8px;padding:10px;width:220px;font-size:12px}
.card.on{border-color:#3b5bdb;background:#f2f5ff}
.hint{font-size:12px;color:#5b6478}
pre{background:#f3f5fa;padding:10px;border-radius:6px;font-size:12px;overflow:auto;max-height:320px}
.tabs{display:flex;gap:8px;margin-bottom:14px}
.tabs button{background:#e7ebf6;color:#26314a}
.tabs button.on{background:#3b5bdb;color:#fff}
svg{max-width:100%;height:auto}
</style></head><body>
<header><h1>Auto-ConfoNMR 建项工作台</h1>
<p>本地运行 · 仅监听 127.0.0.1 · 不联网、不上传结构</p></header>
<main>
<div class="tabs"><button id="tab1" class="on">① 建项工作台</button><button id="tab2">② 报告查看器</button></div>
<section id="pane1">
  <h2>1 · 结构与手性中心</h2>
  <div class="row"><textarea id="smiles" placeholder="粘贴 SMILES，或粘贴 MOL/PDB 文本">C[C@H](O)[C@@H](C)CC</textarea></div>
  <div class="row"><button onclick="inspect()">渲染并识别手性中心</button>
  <span class="hint" id="info"></span></div>
  <div id="svgbox"></div><div id="centers" class="grid"></div>
  <h2>2 · 枚举非对映异构体</h2>
  <div class="row"><button onclick="enumerate()">只翻转勾选中心</button>
  <span class="hint">相对能量仅用于排除几何不可能体</span></div>
  <div id="variants" class="grid"></div>
  <h2>3 · 实验核磁文本</h2>
  <div class="row"><textarea id="nmr" placeholder="13C NMR (150 MHz, CDCl3) δ 172.3, ...&#10;1H NMR (600 MHz, CDCl3) δ 7.21 (d, J = 8.0 Hz, 1H), ..."></textarea></div>
  <div class="row"><button onclick="parseNmr()">解析为 experiment.csv</button></div>
  <pre id="nmrout">（尚未解析）</pre>
  <h2>4 · 导出或直接建项</h2>
  <div class="row">
    <input id="dir" placeholder="新项目绝对路径，例如 D:/work/hjx_new">
    <input id="solvent" value="chloroform">
    <input id="charge" value="0">
  </div>
  <div class="row">
    <select id="budget"><option value="rigid">rigid（刚性）</option><option value="flexible">flexible（柔性）</option></select>
    <select id="mode"><option value="export">只导出 PDB + experiment.csv</option><option value="prepare">直接调用 prepare 建项</option></select>
    <button onclick="prepare()">执行</button>
  </div>
  <pre id="prepareout">（尚未执行）</pre>
</section>
<section id="pane2" style="display:none">
  <h2>报告查看器</h2>
  <div class="row"><input id="report" placeholder="诊断报告.html 的绝对路径"></div>
  <div class="row"><button onclick="openReport()">在新标签页打开</button>
  <span class="hint">报告为 100% 离线单文件，可直接双击打开</span></div>
</section>
</main>
<script>
var state={structure:'',centers:[],picked:[],variants:[]};
function post(url,body){return fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body)}).then(function(r){return r.json()})}
function structure(){return document.getElementById('smiles').value}
function inspect(){
  post('/api/inspect',{structure:structure()}).then(function(d){
    if(d.ok===false){alert(d.error);return}
    state.structure=structure();state.centers=d.centers;state.picked=[];
    document.getElementById('svgbox').innerHTML=d.svg;
    document.getElementById('info').innerText=d.formula+' · 重原子 '+d.heavy_atoms+' · 手性中心 '+d.centers.length;
    var box=document.getElementById('centers');box.innerHTML='';
    d.centers.forEach(function(c){
      var div=document.createElement('div');div.className='card';
      div.innerHTML='<b>原子 '+c.index+' · '+c.cip+'</b><br>环内：'+(c.in_ring?'是':'否')+
        ' ｜ 桥头：'+(c.is_bridgehead?'是':'否')+'<br><input type="checkbox"> 存疑';
      div.querySelector('input').addEventListener('change',function(e){
        if(e.target.checked){state.picked.push(c.index)}else{
          state.picked=state.picked.filter(function(x){return x!==c.index})}
        div.className='card'+(e.target.checked?' on':'');
      });
      box.appendChild(div);
    });
  });
}
function enumerate(){
  if(!state.picked.length){alert('请先勾选存疑手性中心');return}
  post('/api/enumerate',{structure:structure(),centers:state.picked}).then(function(d){
    if(d.ok===false){alert(d.error);return}
    state.variants=d.variants;
    var box=document.getElementById('variants');box.innerHTML='';
    d.variants.forEach(function(v){
      var div=document.createElement('div');div.className='card on';
      div.innerHTML='<b>'+v.id+' · '+v.label+'</b><br>相对能 '+v.relative_kcal.toFixed(2)+' kcal/mol'+
        '<br><input type="checkbox" checked> 选择计算';
      div.insertAdjacentHTML('afterbegin',v.svg);
      div.querySelector('input').addEventListener('change',function(e){v.selected=e.target.checked});
      box.appendChild(div);
    });
    if(d.filtered_strained&&d.filtered_strained.length){
      box.insertAdjacentHTML('beforeend','<p class="hint">已过滤 '+d.filtered_strained.length+
        ' 个几何不可能体</p>');
    }
  });
}
function parseNmr(){
  post('/api/parse-nmr',{text:document.getElementById('nmr').value}).then(function(d){
    if(d.ok===false){alert(d.error);return}
    document.getElementById('nmrout').innerText='13C '+d.carbons+' 条 · 1H '+d.protons+' 条\\n\\n'+d.csv;
  });
}
function prepare(){
  var chosen=state.variants.filter(function(v){return v.selected!==false});
  if(!chosen.length){alert('请先枚举并选择候选');return}
  var candidates=chosen.map(function(v){return {id:v.id+'_'+v.label.replace(/,/g,'_'),pdb_text:v.pdb_text}});
  var rows=[];var out=document.getElementById('nmrout').innerText;
  post('/api/parse-nmr',{text:document.getElementById('nmr').value}).then(function(d){
    var body={directory:document.getElementById('dir').value,candidates:candidates,
      experiment_rows:(d.ok===false?[]:d.rows),solvent:document.getElementById('solvent').value,
      charge:parseInt(document.getElementById('charge').value||'0'),
      budget_profile:document.getElementById('budget').value,
      mode:document.getElementById('mode').value};
    return post('/api/prepare',body);
  }).then(function(d){
    document.getElementById('prepareout').innerText=(d.ok===false?('失败：'+d.error):
      ('完成：'+d.directory+'\\n后续命令：'+d.command+'\\n\\n'+(d.inputs||[]).join('\\n')));
  });
}
function openReport(){
  var path=document.getElementById('report').value.trim();
  if(!path){alert('请填写报告路径');return}
  window.open('file:///'+path.replace(/\\\\/g,'/'),'_blank');
}
document.getElementById('tab1').onclick=function(){
  document.getElementById('pane1').style.display='block';
  document.getElementById('pane2').style.display='none';
  this.classList.add('on');document.getElementById('tab2').classList.remove('on');
};
document.getElementById('tab2').onclick=function(){
  document.getElementById('pane1').style.display='none';
  document.getElementById('pane2').style.display='block';
  this.classList.add('on');document.getElementById('tab1').classList.remove('on');
};
</script></body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description='Auto-ConfoNMR 本地建项工作台')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--host', default='127.0.0.1')
    args = parser.parse_args(argv)
    server, _thread, url = start_server(args.host, args.port)
    print('建项工作台已启动：'+url)
    print('按 Ctrl+C 结束；所有计算仍由 project_console.py / 01_submit.sh 负责。')
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == '__main__':  # pragma: no cover
    main()
