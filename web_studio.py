"""Local-only browser studio for building Auto-ConfoNMR projects.

The server is a plain ``ThreadingHTTPServer`` bound to 127.0.0.1.  Every feature is
also exposed as a JSON endpoint so the workflow can be exercised without a browser
(see tests/test_v4_stage2.py).  No third-party frontend framework and no external
network asset is used.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import math
import re
import shlex
import socket
import tempfile
import threading
import urllib.parse
import webbrowser
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import diagnostic_report
import stereo_enum
from protocol_options import DEFAULT_NMR_METHODS, TASK_PRESETS, task_selection
from solvent_options import SOLVENTS, canonical_solvent

MAX_BODY = 8*1024*1024
MAX_REPORT = 32*1024*1024
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
REPORT_CSP = "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:"
_DEMO_REPORT_CACHE = None
TASK_PRESET_LABELS = {
    'ann_check': 'ANN-PRA 单结构快速质检 · 04 气相 + ANN-PRA',
    'economy_nmr': '经济双范式初筛 · 01 DP4+ + 03 STS',
    'standard_nmr': '精准主力 · 02 DP4+ + 03 STS + 04 ANN-PRA',
    'full_nmr': '全套常规核磁 · 01–04 + ANN-PRA + J',
    'full_evidence': '全证据发表级 · 01–04 + ANN-PRA + J + ECD',
    'conformers_only': '纯构象 / 专项谱 · 仅构象底座',
    'custom': '自定义 · 逐项勾选',
}


def _demo_report_html():
    """Build and cache an in-memory offline diagnostic report preview."""
    global _DEMO_REPORT_CACHE
    if _DEMO_REPORT_CACHE is not None:
        return _DEMO_REPORT_CACHE
    from rdkit import Chem
    from rdkit.Chem import AllChem
    mols, h_anchors = {}, {}
    for cid, smi in (('candidate_A', 'CC12CCC(C1(C)C)[C@@H](O)C2'),
                     ('candidate_B', 'CC12CCC(C1(C)C)[C@H](O)C2')):
        mol = Chem.AddHs(Chem.MolFromSmiles(smi))
        AllChem.EmbedMolecule(mol, AllChem.ETKDGv3())
        AllChem.MMFFOptimizeMolecule(mol)
        conf = mol.GetConformer()
        lines = [str(mol.GetNumAtoms()), cid]
        for atom in mol.GetAtoms():
            pt = conf.GetAtomPosition(atom.GetIdx())
            lines.append('{} {:.6f} {:.6f} {:.6f}'.format(atom.GetSymbol(), pt.x, pt.y, pt.z))
        mols[cid] = '\n'.join(lines) + '\n'
        h_anchors[cid] = {
            'H_c9': next(n.GetIdx()+1 for n in mol.GetAtomWithIdx(8).GetNeighbors() if n.GetAtomicNum() == 1),
            'H_c5': next(n.GetIdx()+1 for n in mol.GetAtomWithIdx(4).GetNeighbors() if n.GetAtomicNum() == 1),
            'H_c11': sorted(n.GetIdx()+1 for n in mol.GetAtomWithIdx(10).GetNeighbors() if n.GetAtomicNum() == 1),
            'H_c1': sorted(n.GetIdx()+1 for n in mol.GetAtomWithIdx(0).GetNeighbors() if n.GetAtomicNum() == 1),
        }
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root/'geometries').mkdir()
        for cid, xyz in mols.items():
            (root/'geometries'/(cid+'.xyz')).write_text(xyz, encoding='utf-8')
        # Representative signals spanning low (green), moderate (amber) and hotspot (red) carbons & protons
        # plus diastereotopic CH2 (H3a/H3b on C11) and symmetry-merged CH3 (H4 on C1)
        (root/'method01_comparison_input.csv').write_text(
            'signal,nucleus,experimental_ppm,candidate_A,candidate_B\n'
            'C1,C,49.5,140.4,140.2\n'
            'C2,C,45.1,144.8,144.2\n'
            'C3,C,77.3,112.5,105.1\n'
            'C4,C,39.0,151.1,157.8\n'
            'C5,C,28.3,161.6,158.7\n'
            'C6,C,13.3,176.6,176.5\n'
            'H1,H,4.01,28.18,28.86\n'
            'H2,H,1.68,30.50,30.20\n'
            'H3a,H,2.27,29.91,29.55\n'
            'H3b,H,1.89,30.31,30.28\n'
            'H4,H,0.85,31.34,31.32\n', encoding='utf-8')
        snap_lines = ['candidate,signal,atoms,nucleus']
        for cid in ('candidate_A', 'candidate_B'):
            snap_lines.extend([
                '{},C1,2,C'.format(cid), '{},C2,5,C'.format(cid),
                '{},C3,9,C'.format(cid), '{},C4,11,C'.format(cid),
                '{},C5,4,C'.format(cid), '{},C6,1,C'.format(cid),
                '{},H1,{},H'.format(cid, h_anchors[cid]['H_c9']),
                '{},H2,{},H'.format(cid, h_anchors[cid]['H_c5']),
                '{},H3a,{},H'.format(cid, h_anchors[cid]['H_c11'][0]),
                '{},H3b,{},H'.format(cid, h_anchors[cid]['H_c11'][1]),
                '{},H4,{},H'.format(cid, ';'.join(str(x) for x in h_anchors[cid]['H_c1'])),
            ])
        (root/'assignment_snapshot.csv').write_text('\n'.join(snap_lines)+'\n', encoding='utf-8')
        (root/'comparison_results.json').write_text(json.dumps({
            'assignment_mode': 'demo_preview',
            'statistics': {
                'dp4plus_01': {'status': 'exploratory_custom_protocol',
                               'probabilities_percent': {'all_combined': {'candidate_A': 96.4, 'candidate_B': 3.6}}},
                'sts_03': {'status': 'exploratory_custom_protocol',
                           'result': {'candidate_A': {'Prel_percent': 92.8}, 'candidate_B': {'Prel_percent': 7.2}}},
                'ann_pra': {'candidate_A': {'verdict': 'correct', 'probability': 0.91},
                            'candidate_B': {'verdict': 'incorrect', 'probability': 0.18}},
            },
            'descriptive_fits': {
                '01': {
                    'candidate_A': {'C': {'slope': -1.0, 'intercept': 190.0, 'fitted_MAE': 0.12, 'fitted_RMSE': 0.13},
                                    'H': {'slope': -1.0, 'intercept': 32.19, 'fitted_MAE': 0.01, 'fitted_RMSE': 0.01}},
                    'candidate_B': {'C': {'slope': -1.0, 'intercept': 190.0, 'fitted_MAE': 3.10, 'fitted_RMSE': 4.34},
                                    'H': {'slope': -1.0, 'intercept': 32.19, 'fitted_MAE': 0.28, 'fitted_RMSE': 0.37}},
                }
            },
            'absolute_quality': {
                'candidate_set_suspect': False,
                'warnings': [],
                'branches': {'dp4plus_01': {'winner': 'candidate_A', 'C_CMAE': 0.15, 'C_CMaxErr': 0.30,
                                            'H_CMAE': 0.01, 'H_CMaxErr': 0.01, 'red_line_triggered': False}},
            },
            'hala_warnings': [], 'diastereotopic_swaps': {'warnings': [], 'swaps': []},
        }, ensure_ascii=False), encoding='utf-8')
        path = diagnostic_report.build(root, {'sample': 'demo_borneol_vs_isoborneol'})
        _DEMO_REPORT_CACHE = path.read_text(encoding='utf-8')
    return _DEMO_REPORT_CACHE


def _json_body(handler):
    sizes = handler.headers.get_all('Content-Length', [])
    if len(sizes) != 1 or handler.headers.get('Transfer-Encoding'):
        raise ValueError('需要明确的请求体长度')
    if handler.headers.get_content_type() != 'application/json':
        raise ValueError('请求体必须为 application/json')
    length = int(sizes[0])
    if length <= 0:
        raise ValueError('请求体为空')
    if length > MAX_BODY:
        raise ValueError('请求体过大')
    payload = handler.rfile.read(length)
    if len(payload) != length:
        raise ValueError('请求体未接收完整')
    try:
        result = json.loads(payload.decode('utf-8'))
    except ValueError as exc:
        raise ValueError('请求体不是合法 JSON：'+str(exc))
    if not isinstance(result, dict):
        raise ValueError('请求体必须是 JSON 对象')
    return result


# ------------------------------------------------------------------ api handlers
def api_inspect(payload):
    return stereo_enum.inspect_structure(payload.get('structure', ''),
                                         payload.get('fmt', 'smiles'),
                                         show_h_numbers=bool(payload.get('show_h_numbers', False)),
                                         show_ch_notes=bool(payload.get('show_ch_notes', False)))


def api_enumerate(payload):
    centers = payload.get('centers') or []
    if isinstance(centers, str):
        centers = [int(value) for value in centers.replace('，', ',').split(',') if value.strip()]
    raw_groups = payload.get('linked_groups') or []
    groups = []
    for item in raw_groups:
        if isinstance(item, str):
            grp = [int(v) for v in item.replace('，', ',').split(',') if v.strip()]
        else:
            grp = [int(v) for v in item]
        if grp:
            groups.append(grp)
    maximum = int(payload.get('max_variants') or 32)
    if not 1 <= maximum <= 128:
        raise ValueError('max_variants 必须在 1–128 之间')
    return stereo_enum.enumerate_diastereomers(
        payload.get('structure', ''), centers, fmt=payload.get('fmt', 'smiles'),
        max_variants=maximum,
        energy_filter_kcal=float(payload.get('energy_filter_kcal') or 40.0),
        linked_groups=groups, suspect_double_bonds=payload.get('double_bonds'))


def api_custom_candidate(payload):
    return stereo_enum.prepare_custom_candidate(
        payload.get('name') or payload.get('id') or 'custom_01',
        payload.get('structure', ''),
        fmt=payload.get('fmt', 'auto'))


def api_parse_nmr(payload):
    parsed = stereo_enum.parse_nmr_text(payload.get('text', ''))
    parsed['csv'] = stereo_enum.experiment_csv(parsed['rows'])
    return parsed


def _local_path(raw):
    if not isinstance(raw, str) or not raw.strip() or re.search(r'[\x00-\x1f\x7f]', raw):
        raise ValueError('需要合法的本地绝对路径')
    path = Path(raw.strip()).expanduser()
    if (not path.is_absolute() or '..' in path.parts or path.drive.startswith('\\\\')
            or (path.drive and any(':' in part for part in path.parts[1:]))):
        raise ValueError('需要本地绝对路径，不能使用 ..、网络共享或数据流')
    return path


def _modules(payload, multiplicity=1):
    from module_options import DEFAULT_ANALYSIS, DEFAULT_MODULES, validate
    from protocol_options import add_ann_pra_branch

    for key, defaults in [('modules', DEFAULT_MODULES), ('module_analysis', DEFAULT_ANALYSIS)]:
        supplied = payload.get(key, {})
        if not isinstance(supplied, dict) or supplied.keys() - defaults.keys():
            raise ValueError('无效模块配置：'+key)
        for name, value in supplied.items():
            expected = (float, int) if type(defaults[name]) is float else (type(defaults[name]),)
            if type(value) not in expected:
                raise ValueError('无效模块参数类型：'+name)
    cfg = task_selection(payload.get('task_preset'), payload.get('nmr_methods'),
                         payload.get('modules'), payload.get('module_analysis'))
    cfg.update(postprocessing=[], multiplicity=multiplicity)
    if cfg['modules']['ann_pra']:
        add_ann_pra_branch(cfg)
    validate(cfg)
    return cfg['modules'], cfg['module_analysis']


def _integer(value, name):
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]+', value)):
        return int(value)
    raise ValueError(name+' 必须为整数')


def api_prepare(payload):
    from nmrflow import validate_optimization
    from project_console import STUDIO_EXPORT_FORMAT, prepare

    directory = _local_path(payload.get('directory')).resolve()
    mode = (payload.get('mode') or 'export').lower()
    if mode not in ('prepare', 'export'):
        raise ValueError('未知建项模式：'+mode)
    if directory.exists() and (mode == 'prepare' or not directory.is_dir() or any(directory.iterdir())):
        raise ValueError('建项目录必须是新目录，导出也可使用空目录：'+str(directory))

    candidates = payload.get('candidates')
    if not isinstance(candidates, list) or not candidates or not all(isinstance(item, dict) for item in candidates):
        raise ValueError('至少需要一个候选结构')
    charge = _integer(payload.get('charge', 0), 'charge')
    structures_by_file, seen_ids = {}, set()
    candidate_records = []
    for index, item in enumerate(candidates, 1):
        cid = item.get('id', 'candidate_{:02d}'.format(index))
        if not isinstance(cid, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', cid.strip()):
            raise ValueError('候选标号只能使用字母、数字、下划线和短横线')
        cid = cid.strip()
        if cid.casefold() in seen_ids:
            raise ValueError(cid+': 候选标号重复')
        seen_ids.add(cid.casefold())
        pdb_text = item.get('pdb_text') or item.get('pdb')
        sdf_text = item.get('sdf_text')
        stereo_enum.validate_candidate_blocks(cid, pdb_text, sdf_text, charge)
        record = {'id': cid, 'input': f'inputs/{cid}.pdb'}
        structures_by_file[record['input']] = pdb_text
        if sdf_text is not None:
            record['sdf'] = f'inputs/{cid}.sdf'
            structures_by_file[record['sdf']] = sdf_text
        candidate_records.append(record)
    rows = payload.get('experiment_rows') or []
    if 'experiment_text' in payload:
        rows = stereo_enum.parse_nmr_text(payload['experiment_text'])['rows']
    if not isinstance(rows, list):
        raise ValueError('experiment_rows 必须为峰表行列表')
    experiment_text = stereo_enum.experiment_csv(rows) if rows else None
    cap = payload.get('cap')
    if cap not in (None, ''):
        cap = _integer(cap, 'cap')
        if cap < 0:
            raise ValueError('cap 必须大于或等于 0')
    window = payload.get('gfn2_energy_window_kcal')
    if window not in (None, ''):
        if type(window) not in (str, float, int):
            raise ValueError('gfn2_energy_window_kcal 必须为有限正数')
        window = float(window)
        if not math.isfinite(window) or window <= 0:
            raise ValueError('gfn2_energy_window_kcal 必须为有限正数')
    multiplicity = _integer(payload.get('multiplicity', 1), 'multiplicity')
    if multiplicity < 1:
        raise ValueError('multiplicity 必须大于或等于 1')
    modules, analysis = _modules(payload, multiplicity)
    openconf = payload.get('openconf_enabled')
    options = {
        'solvent': canonical_solvent(payload.get('solvent') or 'chloroform'),
        'charge': charge,
        'multiplicity': multiplicity,
        'budget_profile': payload.get('budget_profile') or 'rigid',
        'cap': None if cap == '' else cap,
        'gfn2_energy_window_kcal': None if window == '' else window,
        'sampling_engine': payload.get('sampling_engine') or 'crest_gff_gfn2',
        'sampling_solvation': payload.get('sampling_solvation') or 'alpb',
        'openconf_enabled': True if openconf is None else bool(openconf),
        'opt_engine': payload.get('opt_engine') or 'orca_b97_3c',
        'opt_solvation': payload.get('opt_solvation') or 'none',
        'modules': modules,
        'module_analysis': analysis,
        'nmr_profile': payload.get('nmr_profile') or 'legacy_pcm_g09',
        'clustering_profile': payload.get('clustering_profile') or 'coarse',
    }
    options.update({key: payload[key] for key in ('task_preset', 'nmr_methods') if key in payload})
    validate_optimization(options)
    experiment = {'input': 'experiment.csv', 'rows': rows} if rows else None
    written = [str(directory/path) for path in structures_by_file]
    if experiment:
        written.append(str(directory/experiment['input']))
    result = {'ok': True, 'mode': mode, 'directory': str(directory), 'inputs': written, **options}

    staging = tempfile.TemporaryDirectory(prefix='confonmr_studio_') if mode == 'prepare' else nullcontext(directory)
    with staging as location:
        folder = Path(location).resolve()
        (folder/'inputs').mkdir(parents=True)
        for name, content in structures_by_file.items():
            path = (folder/name).resolve()
            if folder not in path.parents:
                raise ValueError('候选结构路径超出建项或暂存目录')
            with path.open('x', encoding='utf-8') as handle:
                handle.write(content if content.endswith('\n') else content+'\n')
        experiment_path = folder/experiment['input'] if experiment else None
        if experiment_path is not None:
            experiment_path.write_text(experiment_text, encoding='utf-8')
        if mode == 'prepare':
            structures = [folder/item.get('sdf', item['input']) for item in candidate_records]
            pdb_companions = [folder/item['input'] for item in candidate_records if 'sdf' in item]
            prepare(directory, structures, experiment=experiment_path, pdb_companions=pdb_companions, **options)
            result.update(project=str(directory), job_json=str(directory/'job.json'),
                          command='bash 01_submit.sh')
        else:
            export_path = directory/'studio_export.json'
            export_path.write_text(json.dumps({
                'format': STUDIO_EXPORT_FORMAT, 'version': 1, **options,
                'candidates': candidate_records, 'experiment': experiment,
            }, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
            new_project = directory.with_name(directory.name+'_project')
            result['inputs'].append(str(export_path))
            result['command'] = shlex.join([
                'bash', '00_new_project.sh', new_project.as_posix(), '--from-export', export_path.as_posix(),
            ])
    return result

ROUTES = {'/api/inspect': api_inspect, '/api/enumerate': api_enumerate,
          '/api/custom-candidate': api_custom_candidate,
          '/api/parse-nmr': api_parse_nmr, '/api/prepare': api_prepare}


# ------------------------------------------------------------------------ server
class Handler(BaseHTTPRequestHandler):
    server_version = 'ConfoNMRStudio/1.0'
    timeout = 10

    def log_message(self, fmt, *args):  # keep the console readable
        pass

    def _send(self, status, body, content_type, report=False):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(status)
        self.send_header('Content-Type', content_type+'; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if report:
            self.send_header('Content-Security-Policy', REPORT_CSP)
        self.end_headers()
        self.wfile.write(data)

    def _trusted_request(self, check_origin=False):
        hosts = self.headers.get_all('Host', [])
        origins = self.headers.get_all('Origin', [])
        if len(hosts) != 1 or (check_origin and len(origins) > 1):
            return False
        host = _http_origin('http://'+hosts[0])
        if host is None or host[2] != self.server.server_port:
            return False
        if host[1] not in self.server.allowed_hosts:
            if not self.server.allow_ip_hosts:
                return False
            try:
                ipaddress.ip_address(host[1])
            except ValueError:
                return False
        if check_origin and origins:
            origin = _http_origin(origins[0])
            return origin is not None and (origin == host or origin in self.server.allowed_origins)
        return True

    def _reject_untrusted(self):
        # Drain a small body without parsing it so Windows can deliver the 403 before closing.
        size = self.headers.get('Content-Length', '')
        if self.command == 'POST' and re.fullmatch(r'[0-9]{1,4}', size) and int(size) <= 8192:
            self.connection.settimeout(0.5)
            try:
                self.rfile.read(int(size))
            except OSError:
                pass
            finally:
                self.connection.settimeout(self.timeout)
        self._send(403, json.dumps({'ok': False, 'error': 'Host 或 Origin 未获允许'}, ensure_ascii=False),
                   'application/json')

    def do_GET(self):
        if not self._trusted_request():
            self._reject_untrusted()
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path in ('/', '/index.html'):
            self._send(200, PAGE, 'text/html')
        elif path == '/demo-report':
            try:
                self._send(200, _demo_report_html(), 'text/html', report=True)
            except Exception as exc:
                self._send(500, json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False), 'application/json')
        elif path == '/report':
            params = urllib.parse.parse_qs(parsed.query)
            try:
                path = _local_path((params.get('path') or [''])[0])
                target = path.resolve()
                root = self.server.report_root
                if target.suffix.lower() != '.html' or (
                        not (root in target.parents if root else target.name == path.name == '诊断报告.html')):
                    raise ValueError('报告应为诊断报告.html 或位于 --report-root 内')
                if target.stat().st_size > MAX_REPORT or not target.is_file():
                    raise ValueError('报告不是可预览的 HTML 文件，或文件过大')
                report = target.read_text(encoding='utf-8')
            except FileNotFoundError:
                self._send(404, json.dumps({'ok': False, 'error': '未找到报告文件'}, ensure_ascii=False), 'application/json')
                return
            except (ValueError, OSError, RuntimeError) as exc:
                self._send(400, json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False), 'application/json')
                return
            self._send(200, report, 'text/html', report=True)
        else:
            self._send(404, json.dumps({'ok': False, 'error': '未知路径'}, ensure_ascii=False), 'application/json')

    def do_POST(self):
        if not self._trusted_request(check_origin=True):
            self._reject_untrusted()
            return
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
        except TimeoutError:
            self.close_connection = True
            result, status = {'ok': False, 'error': '读取请求体超时'}, 408
        except Exception as exc:
            result = {'ok': False, 'error': str(exc)}
            status = 400
        self._send(status, json.dumps(result, ensure_ascii=False), 'application/json')


def _http_origin(value):
    if not value or re.search(r'[\s\\,/?#@]', value.split('://', 1)[-1]):
        return None
    try:
        url = urllib.parse.urlsplit(value)
        if url.scheme in ('http', 'https') and url.hostname and url.netloc:
            return url.scheme, url.hostname.lower(), url.port or (443 if url.scheme == 'https' else 80)
    except ValueError:
        pass
    return None


class IPv6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def create_server(host='127.0.0.1', port=0, *, allow_remote=False, allow_origins=(), report_root=None):
    host = host.removeprefix('[').removesuffix(']').lower()
    if host not in LOOPBACK_HOSTS and not allow_remote:
        raise ValueError('非回环地址需要显式设置 --allow-remote')
    origins = {_http_origin(value) for value in allow_origins}
    if None in origins or (not allow_remote and any(origin[1] not in LOOPBACK_HOSTS for origin in origins)):
        raise ValueError('无效的 --allow-origin')
    root = Path(report_root).expanduser().resolve() if report_root else None
    if root is not None and not root.is_dir():
        raise ValueError('--report-root 必须是有效目录')
    server_cls = IPv6Server if ':' in host else ThreadingHTTPServer
    server = server_cls((host, int(port)), Handler)
    server.allowed_hosts = LOOPBACK_HOSTS | {host} | {origin[1] for origin in origins}
    server.allow_ip_hosts = allow_remote and host in ('0.0.0.0', '::', '')
    server.allowed_origins = origins
    server.report_root = root
    url_host = '127.0.0.1' if host in ('0.0.0.0', '') else '::1' if host == '::' else host
    server.url = 'http://{}:{}'.format('['+url_host+']' if ':' in url_host else url_host, server.server_port)
    return server


def start_server(host='127.0.0.1', port=0, **options):
    server = create_server(host, port, **options)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, server.url


# -------------------------------------------------------------------------- page
PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Auto-ConfoNMR V4.2 建项工作台</title>
<style>
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;margin:0;background:#f4f6fb;color:#1f2430}
header{background:linear-gradient(135deg,#1b2234,#273452);color:#fff;padding:18px 26px}
header h1{margin:0;font-size:20px;letter-spacing:.3px}
header p{margin:5px 0 0;color:#c2cce0;font-size:12px}
main{max-width:1240px;margin:0 auto;padding:20px}
section{background:#fff;border-radius:12px;padding:20px 24px;margin-bottom:18px;box-shadow:0 2px 8px rgba(15,23,42,.06)}
h2{font-size:16px;margin:22px 0 12px;border-left:4px solid #3b5bdb;padding-left:10px;color:#1e293b}
h2:first-child{margin-top:0}
textarea,input,select{font:inherit;border:1px solid #cbd3e1;border-radius:7px;padding:7px 10px;width:100%;box-sizing:border-box;background:#fff;transition:border-color .15s}
textarea:focus,input:focus,select:focus{outline:none;border-color:#3b5bdb}
input[type="checkbox"],input[type="file"]{width:auto;padding:0;border:0}
input[type="checkbox"]{margin:0;accent-color:#3b5bdb;cursor:pointer;transform:scale(1.08)}
textarea{min-height:84px;font-family:Consolas,monospace;font-size:12px;line-height:1.45}
button{border:0;border-radius:7px;background:#3b5bdb;color:#fff;padding:8px 16px;cursor:pointer;font-size:13px;font-weight:500;white-space:nowrap;flex:0 0 auto}
button:hover{background:#324fc7}
button.ghost{background:#eef2ff;color:#2f49b5}
button.ghost:hover{background:#dfe7ff}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:10px 0}
.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin:10px 0;align-items:end}
.field label{display:block;font-size:12px;color:#475569;margin-bottom:4px;font-weight:600}
.inspect-layout{display:grid;grid-template-columns:minmax(380px,1.25fr) 1fr;gap:18px;align-items:start;margin-top:12px}
@media(max-width:900px){.inspect-layout{grid-template-columns:1fr}}
.svg-panel{border:1px solid #e2e8f0;border-radius:10px;padding:12px;background:#fafbfe;text-align:center;min-height:220px;display:flex;align-items:center;justify-content:center}
.svg-panel svg{max-width:100%;height:auto}
.centers-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(175px,1fr));gap:10px}
.variants-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(255px,1fr));gap:14px;margin-top:10px}
.card{border:1px solid #dce3ef;border-radius:10px;padding:12px;font-size:12px;background:#fff;transition:all .15s}
.card.on{border-color:#3b5bdb;background:#f5f7ff;box-shadow:0 0 0 1px rgba(59,91,219,.15)}
.card-head{display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px}
.card-meta{color:#526075;margin:4px 0 8px;line-height:1.45}
.thumb{border:1px solid #edf1f8;border-radius:8px;background:#fff;padding:4px;margin-bottom:8px;text-align:center}
.thumb svg{max-width:100%;height:auto}
.badge{display:inline-block;padding:2px 7px;border-radius:12px;font-size:11px;font-weight:600;background:#eef2ff;color:#3b5bdb;white-space:nowrap;flex-shrink:0}
.badge.low{background:#e6f6ec;color:#1e7e44}
.badge.warn{background:#fff4e5;color:#b45309}
.badge.custom{background:#f3e8ff;color:#6b21a8}
.chip{display:inline-flex;align-items:center;gap:6px;background:#fff4e5;color:#9a3412;border:1px solid #fed7aa;border-radius:14px;padding:3px 10px;font-size:12px;font-weight:600}
.chip button{background:transparent;color:#9a3412;padding:0 2px;font-size:13px;line-height:1}
.box-sub{border:1px dashed #cbd5e1;border-radius:10px;padding:12px 14px;margin-top:14px;background:#f8fafc}
.ch-box{border:1px solid #e2e8f0;border-radius:10px;padding:10px 12px;margin-top:10px;background:#f8fafc}
.ch-box-title{font-size:12px;font-weight:700;color:#334155;margin-bottom:6px}
.ch-grid{display:flex;flex-wrap:wrap;gap:6px}
.ch-tag{font-size:11px;background:#fff;border:1px solid #cbd5e1;border-radius:6px;padding:3px 8px;color:#1e293b}
.ch-tag.chiral{border-color:#93c5fd;background:#eff6ff}
.variants-grid>.card:has(.candidate-numbering[open]){grid-column:1/-1}
.candidate-numbering{margin-top:10px}
.candidate-numbering summary{cursor:pointer;color:#263f91;font-weight:600}
.candidate-numbering .svg-panel{margin-top:8px;min-height:0}
#mixedTopology{padding:8px 10px;border-radius:7px;background:#fff7e8;color:#854000}
label.chk{display:inline-flex;align-items:center;gap:6px;cursor:pointer;user-select:none;font-size:12px;color:#1e293b}
.hint{font-size:12px;color:#5b6478}
.task-panel{margin:12px 0;padding:14px 16px;border:1px solid #cfdaf5;border-radius:10px;background:#f8faff}
.task-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr));gap:12px;margin:12px 0}
.task-grid fieldset{min-width:0;margin:0;padding:9px 10px;border:1px solid #dce3ef;border-radius:7px;background:#fff}
.task-grid legend{font-size:12px;font-weight:600;color:#334155}
.task-grid .chk{display:flex;margin:5px 0 9px}
.task-grid input:disabled{cursor:default}
.task-grid label:has(input:disabled){color:#687388;cursor:default}
.task-grid select:disabled{background:#f3f5fa;color:#687388}
#taskHint{padding:8px 10px;margin:0;background:#eef2ff;color:#253970;border-radius:7px;line-height:1.6;white-space:pre-line}
pre{background:#f3f5fa;padding:12px;border-radius:8px;font-size:12px;overflow:auto;max-height:280px;border:1px solid #e6ebf4}
pre.attention{border-color:#f4be69;background:#fff7e8;color:#854000}
@media(max-width:560px){
  main{padding:10px}section{padding:14px}.form-grid{grid-template-columns:minmax(0,1fr)}
  .form-grid .field{grid-column:auto!important}
  .variants-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,255px),1fr))}
}
.tabs{display:flex;gap:8px;margin-bottom:14px}
.tabs button{background:#e7ebf6;color:#26314a}
.tabs button.on{background:#3b5bdb;color:#fff}
iframe.report-frame{width:100%;height:780px;border:1px solid #dbe2ef;border-radius:10px;background:#fff;margin-top:12px}
</style></head><body>
<header><h1>Auto-ConfoNMR V4.2 建项工作台</h1>
<p>本地运行 · 仅监听 127.0.0.1 · 不联网、不上传结构 · 2D 原子编号与导出 3D SDF/PDB 一致</p></header>
<main>
<div class="tabs"><button id="tab1" class="on">① 建项工作台</button><button id="tab2">② 报告查看器</button></div>
<section id="pane1">
  <h2>1 · 输入结构与识别手性中心和 E/Z 双键</h2>
  <div class="toolbar">
    <button class="ghost" type="button" onclick="fillExample()">填入 hjx-1 示例</button>
    <label class="chk">或加载本地结构文件：<input id="molfile" type="file" accept=".mol,.sdf,.pdb,.smi,.txt" onchange="loadMolFile(this)"></label>
    <label class="chk" style="margin-left:auto"><input id="showch" type="checkbox" onchange="if(state.structure)inspect()"> 图上标出 C/H 氢号</label>
    <label class="chk"><input id="showh" type="checkbox" onchange="if(state.structure)inspect()"> 显示全部氢原子编号</label>
  </div>
  <textarea id="smiles" placeholder="粘贴 SMILES，或粘贴 MOL/SDF/PDB 结构文本">C[C@H](O)[C@@H](C)CC</textarea>
  <div class="toolbar">
    <button type="button" onclick="inspect()">渲染并识别立体位点</button>
    <button class="ghost" type="button" onclick="pickNonBridgehead()">一键勾选非桥头中心</button>
    <button class="ghost" type="button" onclick="addBridgeheadGroup()">一键添加桥头联动组（整体同翻）</button>
    <span class="hint" id="info"></span>
  </div>
  <div class="inspect-layout">
    <div>
      <div id="svgbox" class="svg-panel"><span class="hint">渲染后显示带编号的 2D 结构，蓝色光晕标出手性中心</span></div>
      <div id="chbox" class="ch-box" style="display:none"></div>
    </div>
    <div>
      <div class="hint" style="margin-bottom:8px">勾选独立存疑中心；桥头/稠环碳请通过下方联动组整体同步翻转：</div>
      <div id="centers" class="centers-grid"></div>
      <div class="box-sub">
        <div class="hint" style="font-weight:600;color:#1e293b;margin-bottom:6px">联动翻转组（桥头或环连接碳绑定同步正反翻转）</div>
        <div class="toolbar" style="margin:4px 0">
          <input id="groupInput" style="flex:1 1 160px" placeholder="输入原子编号，如 7,8,9,13">
          <button class="ghost" type="button" onclick="addCustomGroup()">添加联动组</button>
        </div>
        <div id="linkedList" class="toolbar" style="margin:4px 0 0"><span class="hint">（暂无联动组）</span></div>
      </div>
      <div class="box-sub">
        <div class="ch-box-title">可立体翻转双键（E/Z 顺反异构）</div>
        <div id="doubleBonds" class="centers-grid"><span class="hint">请先渲染结构</span></div>
        <div class="hint" style="margin-top:6px">7 元及以下小环中的双键不直接翻转。</div>
      </div>
    </div>
  </div>

  <h2>2 · 枚举非对映异构体与自定义补充候选</h2>
  <div class="toolbar">
    <button type="button" onclick="enumerate()">枚举勾选的中心、联动组和双键</button>
    <button class="ghost" type="button" onclick="toggleAllVariants(true)">全选候选</button>
    <button class="ghost" type="button" onclick="toggleAllVariants(false)">取消全选</button>
    <span class="hint" id="enuminfo">所有枚举候选采用同一 2D 朝向对照；相对 MMFF 能量仅用于排除高张力不可能体</span>
  </div>
  <div id="variants" class="variants-grid"></div>
  <p id="mixedTopology" class="hint attention" role="status" hidden>已混入不同连接方式的区域/骨架异构体。提交 <code>assignments.csv</code> 时请按各候选各自的 <code>atom_map</code> 核对编号。</p>
  <div class="box-sub">
    <div class="hint" style="font-weight:600;color:#1e293b;margin-bottom:6px">补充自定义候选（区域选择性异构体 / 骨架异构体 / 直接提交外部 3D PDB·SDF·MOL 文件）</div>
    <div class="toolbar">
      <label class="chk">批量导入本地 3D/2D 结构文件：<input id="customFiles" type="file" multiple accept=".pdb,.sdf,.mol,.smi,.txt" onchange="uploadCustomFiles(this)"></label>
    </div>
    <div class="form-grid" style="margin:6px 0">
      <div class="field"><label for="customName">候选 ID</label><input id="customName" placeholder="例如 regio_B"></div>
      <div class="field" style="grid-column:span 2"><label for="customStruct">区域异构体 SMILES 或 3D PDB/MOL 文本</label><textarea id="customStruct" rows="2" placeholder="粘贴 SMILES 或 PDB/MOL 文本"></textarea></div>
      <div><button class="ghost" type="button" onclick="addCustomCandidate()">添加自定义候选</button></div>
    </div>
  </div>

  <h2>3 · 实验核磁文本解析（可选）</h2>
  <textarea id="nmr" placeholder="直接粘贴论文 SI 段落，例如：&#10;13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9&#10;1H NMR (600 MHz, CDCl3) δ 7.21 (d, J = 8.0 Hz, 1H), 1.02 (s, 9H)"></textarea>
  <div class="toolbar">
    <button type="button" onclick="parseNmr()">解析为 experiment.csv</button>
    <button class="ghost" type="button" onclick="fillNmrExample()">填入示例峰表</button>
  </div>
  <pre id="nmrout" aria-live="polite">（尚未解析）</pre>

  <h2>4 · 导出输入或直接建项</h2>
  <div class="task-panel">
    <div class="field"><label for="task_preset">任务组合</label>
      <select id="task_preset" onchange="onTaskPresetChange()">{{task_preset_options}}</select>
    </div>
    <div class="task-grid">
      <fieldset><legend>NMR 计算方法</legend>
        <label class="chk"><input id="nmr_01" type="checkbox" onchange="onTaskDetailChange(this.id)">01 B3LYP/6-31G*</label>
        <label class="chk"><input id="nmr_02" type="checkbox" onchange="onTaskDetailChange(this.id)">02 mPW1PW91/6-311+G** · 高耗</label>
        <label class="chk"><input id="nmr_03" type="checkbox" onchange="onTaskDetailChange(this.id)">03 wB97XD/6-31G* STS</label>
        <label class="chk"><input id="nmr_04" type="checkbox" onchange="onTaskDetailChange(this.id)">04 气相 mPW1PW91/6-31G* · 联动 ANN-PRA</label>
      </fieldset>
      <fieldset><legend>附加模块</legend>
        <label class="chk"><input id="mod_ann_pra" type="checkbox" onchange="onTaskDetailChange(this.id)">ANN-PRA 质检</label>
        <label class="chk"><input id="mod_coupling" type="checkbox" onchange="onTaskDetailChange(this.id)">J 耦合 Bally–Rablen + DU4</label>
        <label class="chk"><input id="mod_ecd" type="checkbox" onchange="onTaskDetailChange(this.id)">TDDFT ECD</label>
        <label class="chk"><input id="mod_spectra" type="checkbox" onchange="onTaskDetailChange(this.id)">模拟核磁谱图</label>
        <label class="chk"><input id="mod_noe" type="checkbox" checked onchange="updateTaskControls()">NOE 空间距离辅助 · 零算力</label>
      </fieldset>
      <fieldset class="field"><legend>构象权重与 ECD 档位</legend>
        <label for="conformer_weight">构象权重</label>
        <select id="conformer_weight" onchange="onTaskDetailChange(this.id)">
          <option value="free_energy">DFT 精修自由能</option>
          <option value="gfn2_energy">GFN2 电子能 · 纯快速构象</option>
        </select>
        <label for="ecd_tier" style="margin-top:9px">ECD 泛函</label>
        <select id="ecd_tier" onchange="onTaskDetailChange(this.id)">
          <option value="02">02 快速单泛函 CAM-B3LYP</option>
          <option value="01">01 快速单泛函 PBE0</option>
          <option value="01,02,03" selected>01/02/03 标准三泛函</option>
        </select>
      </fieldset>
    </div>
    <p id="taskHint" class="hint" aria-live="polite"></p>
  </div>
  <div class="form-grid">
    <div class="field" style="grid-column:span 2"><label for="dir">新项目绝对路径</label><input id="dir" placeholder="例如 E:/work/hjx_new"></div>
    <div class="field"><label for="solvent">核磁溶剂</label>
      <select id="solvent">{{solvent_options}}</select>
    </div>
    <div class="field"><label for="charge">分子总电荷</label><input id="charge" type="number" value="0"></div>
    <div class="field"><label for="multiplicity">自旋多重度</label><input id="multiplicity" type="number" min="1" step="1" value="1"></div>
    <div class="field"><label for="opt_engine">几何优化与频率</label>
      <select id="opt_engine">
        <option value="orca_b97_3c">ORCA B97-3c</option>
        <option value="orca_r2scan_svp">ORCA r2SCAN/def2-SVP-D4</option>
        <option value="orca_r2scan3c">ORCA r2SCAN-3c</option>
        <option value="gaussian">Gaussian B3LYP-D3BJ/6-31G*</option>
      </select>
    </div>
    <div class="field"><label for="budget">构象预算档位</label>
      <select id="budget" onchange="onBudgetChange()">
        <option value="ultra_rigid">ultra_rigid（极刚性/快筛，窗口 4.0，上限 6）</option>
        <option value="rigid" selected>rigid（常规刚性，窗口 5.0，上限 10）</option>
        <option value="flexible">flexible（常规柔性，窗口 5.0，上限 15）</option>
        <option value="very_flexible">very_flexible（高柔性/大环，窗口 6.0，上限 25）</option>
        <option value="custom">custom（自定义上限与窗口）</option>
      </select>
    </div>
    <div class="field"><label for="cap">最大 DFT 构象数（留空按档位，0=不限）</label><input id="cap" type="number" min="0" placeholder="按档位默认 (10)"></div>
    <div class="field"><label for="gfn2_win">GFN2 能量窗 kcal/mol（留空按档位）</label><input id="gfn2_win" type="number" step="0.5" min="0.5" placeholder="按档位默认 (5.0)"></div>
    <div class="field"><label for="sampling_engine">构象采样引擎</label>
      <select id="sampling_engine"><option value="crest_gff_gfn2">crest_gff_gfn2（默认：自动分档 iMTD-GC）</option><option value="crest_gfn2_quick">crest_gfn2_quick（纯 GFN2 快筛备选）</option></select>
    </div>
    <div class="field"><label for="sampling_solvation">CREST 隐式溶剂</label>
      <select id="sampling_solvation"><option value="alpb">alpb（跟随核磁溶剂，默认）</option><option value="none">none（气相采样）</option></select>
    </div>
    <div class="field"><label for="openconf_enabled">OpenConf 轻量并池</label>
      <select id="openconf_enabled"><option value="true">开启 ≤50 帧异源补漏（默认）</option><option value="false">关闭（纯 CREST）</option></select>
    </div>
    <div class="field"><label for="mode">执行模式</label>
      <select id="mode"><option value="export">导出候选与建项配置</option><option value="prepare">直接建项</option></select>
    </div>
  </div>
  <div class="toolbar">
    <button type="button" onclick="prepare()">执行导出 / 建项</button>
  </div>
  <pre id="prepareout">（尚未执行）</pre>
</section>

<section id="pane2" style="display:none">
  <h2>报告查看器（合成前三步排雷闭环）</h2>
  <div class="toolbar">
    <button type="button" onclick="loadDemoReport()">加载示例诊断报告（预览 2D 残差热图）</button>
    <span class="hint">可免等计算，直接交互体验红线预警、2D 误差热图与多范式投票</span>
  </div>
  <div class="form-grid">
    <div class="field" style="grid-column:span 2"><label for="report">本地诊断报告.html 绝对路径</label><input id="report" placeholder="例如 E:/AI/project/results/comparison_xxx/sample/诊断报告.html"></div>
  </div>
  <div class="toolbar">
    <button class="ghost" type="button" onclick="embedReport()">在下方内嵌预览</button>
    <button class="ghost" type="button" onclick="openReport()">在新标签页打开</button>
    <span class="hint">生成的 诊断报告.html 本身也是 100% 离线单文件，双击文件同样可打开</span>
  </div>
  <div class="field"><label for="reportFile">选择本机 HTML 文件预览</label>
    <input id="reportFile" type="file" accept=".html,text/html" onchange="previewLocalReport(this)"></div>
  <iframe id="reportFrame" sandbox="allow-scripts" class="report-frame" style="display:none" title="诊断报告预览"></iframe>
</section>
</main>
<script>
var state={structure:'',structureVersion:0,centers:[],picked:[],linkedGroups:[],pickedBonds:[],enumVariants:[],customVariants:[]};
var taskPresets={{task_presets}};
var nmrIds={{nmr_ids}};
var moduleIds=['ann_pra','coupling','ecd','spectra','noe'];
function el(id){return document.getElementById(id)}
function post(url,body){return fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body)}).then(function(r){return r.json()})}
function structure(){return document.getElementById('smiles').value}
function allVariants(){return state.enumVariants.concat(state.customVariants)}
function selectedVariants(){return allVariants().filter(function(v){return v.selected!==false})}
function fillExample(){
  document.getElementById('smiles').value='COCO[C@@H]1C[C@H]2[C@H]3[C@@H]1C(C)=C[C@@]3(CO[Si](C)(C)C(C)(C)C)O[C@@]2(C)CO';
  inspect();
}
function fillNmrExample(){
  document.getElementById('nmr').value='13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9';
  parseNmr();
}
function loadMolFile(el){
  var f=el.files&&el.files[0];if(!f)return;
  var r=new FileReader();r.onload=function(){document.getElementById('smiles').value=r.result;inspect();};r.readAsText(f);
}
function syncCenterCards(){
  var grouped={};
  state.linkedGroups.forEach(function(g){g.forEach(function(idx){grouped[idx]=true})});
  document.querySelectorAll('#centers .card').forEach(function(div){
    var idx=parseInt(div.dataset.idx,10);
    var inGrp=Boolean(grouped[idx]);
    if(inGrp){state.picked=state.picked.filter(function(x){return x!==idx})}
    var on=state.picked.indexOf(idx)>=0;
    div.className='card'+((on||inGrp)?' on':'');
    var cb=div.querySelector('input[type="checkbox"]');
    if(cb){cb.checked=on;cb.disabled=inGrp;}
  });
}
function renderLinkedGroups(){
  var box=document.getElementById('linkedList');box.innerHTML='';
  if(!state.linkedGroups.length){box.innerHTML='<span class="hint">（暂无联动组）</span>';return}
  state.linkedGroups.forEach(function(grp,i){
    var span=document.createElement('span');span.className='chip';
    span.innerHTML='联动组 ['+grp.join(',')+'] <button type="button" title="移除">×</button>';
    span.querySelector('button').onclick=function(){
      state.linkedGroups.splice(i,1);renderLinkedGroups();syncCenterCards();
    };
    box.appendChild(span);
  });
  syncCenterCards();
}
function addGroupIndices(nums){
  var known={};state.centers.forEach(function(c){known[c.index]=true});
  var clean=[];nums.forEach(function(n){if(!isNaN(n)&&known[n]&&clean.indexOf(n)<0)clean.push(n)});
  if(clean.length<2){alert('联动组至少需要 2 个有效手性中心编号');return}
  var used={};state.linkedGroups.forEach(function(g){g.forEach(function(x){used[x]=true})});
  for(var i=0;i<clean.length;i++){
    if(used[clean[i]]){alert('原子 '+clean[i]+' 已在现有联动组中');return}
  }
  state.linkedGroups.push(clean);
  renderLinkedGroups();
}
function addBridgeheadGroup(){
  if(!state.centers.length){alert('请先渲染并识别结构');return}
  var bh=state.centers.filter(function(c){return c.is_bridgehead}).map(function(c){return c.index});
  if(bh.length<2){alert('当前分子不足 2 个桥头手性中心，可使用右侧自定义联动组');return}
  addGroupIndices(bh);
}
function addCustomGroup(){
  var raw=document.getElementById('groupInput').value.trim();
  if(!raw){alert('请输入原子编号，如 7,8,9,13');return}
  var nums=raw.replace(/，/g,',').split(',').map(function(s){return parseInt(s.trim(),10)});
  addGroupIndices(nums);
  document.getElementById('groupInput').value='';
}
function renderDoubleBonds(bonds){
  var box=el('doubleBonds');box.innerHTML='';
  var eligible=(bonds||[]).filter(function(bond){return bond.is_stereogenic});
  if(!eligible.length){box.innerHTML='<span class="hint">当前结构无可翻转双键</span>';return}
  eligible.forEach(function(bond){
    var label=document.createElement('label');label.className='card chk';
    var cb=document.createElement('input');cb.type='checkbox';
    cb.checked=state.pickedBonds.some(function(pair){return pair.join(',')===bond.atoms.join(',')});
    label.classList.toggle('on',cb.checked);
    cb.onchange=function(){
      if(cb.checked)state.pickedBonds.push(bond.atoms);
      else state.pickedBonds=state.pickedBonds.filter(function(pair){return pair.join(',')!==bond.atoms.join(',')});
      label.classList.toggle('on',cb.checked);
    };
    var stereo=bond.stereo==='unassigned'?'未指定':bond.stereo;
    label.append(cb,' '+bond.atoms.join('–')+' · '+stereo+(bond.ring_size?' · '+bond.ring_size+' 元环':''));
    box.appendChild(label);
  });
}
function renderChTable(box,list,full){
  var rows=(list||[]).filter(function(item){return full||(item.hs&&item.hs.length)});
  if(!rows.length){box.style.display='none';box.innerHTML='';return}
  var hasMerged=false;
  var tags=rows.map(function(item){
    if(item.merged)hasMerged=true;
    var hText=full?(item.hs.map(function(h){return 'H'+h}).join(', ')||'–')
      :(item.merged?('H'+item.rep_h+'*'):item.display_h);
    var cls='ch-tag'+(item.is_chiral?' chiral':'');
    return '<span class="'+cls+'"><b>'+item.symbol+item.orig+'</b>('+item.kind+'): '+hText+'</span>';
  }).join('');
  var foot=full?'':hasMerged?'<div class="hint" style="margin-top:6px">* 甲基 3H 等价兼并，仅列 1 个代表氢标号；亚甲基均列双氢；蓝色框为手性中心</div>'
    :'<div class="hint" style="margin-top:6px">亚甲基均列双氢标号，与导出 PDB 顺序严格 1-based 一致</div>';
  box.innerHTML='<div class="ch-box-title">C ↔ H 原子标号对照（与导出 PDB 一致）</div><div class="ch-grid">'+tags+'</div>'+foot;
  box.style.display='block';
}
function inspect(){
  var input=structure();
  var sameStructure=(input===state.structure);
  if(!sameStructure){
    state.structure=input;state.structureVersion++;state.enumVariants=[];
    state.centers=[];state.picked=[];state.linkedGroups=[];state.pickedBonds=[];
    renderVariants();renderLinkedGroups();renderDoubleBonds([]);
  }
  var version=state.structureVersion;
  var showH=document.getElementById('showh').checked;
  var showCH=document.getElementById('showch').checked;
  post('/api/inspect',{structure:input,show_h_numbers:showH,show_ch_notes:showCH}).then(function(d){
    if(version!==state.structureVersion||input!==structure())return;
    if(d.ok===false){alert(d.error);return}
    state.structure=structure();state.centers=d.centers;
    if(!sameStructure){state.picked=[];state.linkedGroups=[];state.pickedBonds=[];}
    el('charge').value=d.formal_charge;
    document.getElementById('svgbox').innerHTML=d.svg;
    renderChTable(el('chbox'),d.ch_table);
    renderDoubleBonds(d.double_bonds);
    document.getElementById('info').innerText=d.formula+' · 重原子 '+d.heavy_atoms+'（总原子 '+d.atoms+'）· 手性中心 '+d.centers.length;
    var box=document.getElementById('centers');box.innerHTML='';
    d.centers.forEach(function(c){
      var div=document.createElement('div');div.className='card';div.dataset.idx=c.index;
      var ringTag=c.is_bridgehead?'<span class="badge warn">桥头</span>':'<span class="badge">'+(c.in_ring?'环内':'链上')+'</span>';
      div.innerHTML='<div class="card-head"><b>原子 '+c.index+' · '+c.cip+'</b>'+ringTag+'</div>'+
        '<div class="card-meta">环内：'+(c.in_ring?'是':'否')+' ｜ 桥头：'+(c.is_bridgehead?'是':'否')+'</div>'+
        '<label class="chk"><input type="checkbox"> 勾选为存疑中心</label>';
      div.querySelector('input').addEventListener('change',function(e){
        if(e.target.checked){if(state.picked.indexOf(c.index)<0)state.picked.push(c.index)}
        else{state.picked=state.picked.filter(function(x){return x!==c.index})}
        div.className='card'+(e.target.checked?' on':'');
      });
      box.appendChild(div);
    });
    renderLinkedGroups();
  });
}
function pickNonBridgehead(){
  if(!state.centers.length){alert('请先渲染并识别结构');return}
  var grouped={};state.linkedGroups.forEach(function(g){g.forEach(function(idx){grouped[idx]=true})});
  state.picked=state.centers.filter(function(c){return !c.is_bridgehead&&!grouped[c.index]}).map(function(c){return c.index});
  syncCenterCards();
}
function updateMixedTopology(){
  var selected=selectedVariants();
  var main=selected.filter(function(v){return !v.is_custom});
  el('mixedTopology').hidden=!main.length||!selected.some(function(v){
    return v.is_custom&&(v.formula!==main[0].formula||v.topology_smiles!==main[0].topology_smiles);
  });
}
function renderVariants(){
  var box=document.getElementById('variants');box.innerHTML='';
  allVariants().forEach(function(v){
    if(v.selected===undefined)v.selected=!v.duplicate_of;
    var div=document.createElement('div');div.className='card'+(v.selected?' on':'');
    var badge=v.is_custom
      ?'<span class="badge custom">手工/区域异构体</span>'
      :'<span class="badge'+(v.relative_kcal<0.05?' low':'')+'">相对能 '+v.relative_kcal.toFixed(2)+' kcal/mol</span>';
    var sub=v.is_custom
      ?('<div class="card-meta">'+(v.formula||'')+' · '+v.source_kind+' · '+v.label+'</div>')
      :(v.duplicate_of?'<div class="card-meta"><span class="badge warn">与 '+v.duplicate_of+' 重复，默认未选</span></div>':'');
    var extra=v.is_custom?' <button class="ghost" type="button" style="padding:2px 8px;font-size:11px;margin-left:auto">移除</button>':'';
    div.innerHTML='<div class="thumb">'+v.svg+'</div>'+
      '<div class="card-head"><b>'+v.id+' · '+v.label+'</b>'+badge+'</div>'+sub+
      '<div class="card-head" style="margin-bottom:0"><label class="chk"><input type="checkbox"'+(v.selected?' checked':'')+'> 纳入计算候选</label>'+extra+'</div>';
    div.querySelector('input').addEventListener('change',function(e){
      v.selected=e.target.checked;div.className='card'+(v.selected?' on':'');
      updateMixedTopology();
      updateTaskControls();
    });
    if(v.is_custom){
      div.querySelector('button').onclick=function(){
        state.customVariants=state.customVariants.filter(function(item){return item!==v});
        renderVariants();
      };
      var details=document.createElement('details');details.className='candidate-numbering';
      details.innerHTML='<summary>查看原子编号与 C↔H 对照</summary><div class="svg-panel">'+v.numbered_svg+
        '</div><div class="ch-box"></div>';
      renderChTable(details.querySelector('.ch-box'),v.ch_table,true);
      div.appendChild(details);
    }
    box.appendChild(div);
  });
  updateMixedTopology();
  updateTaskControls();
}
function enumerate(){
  if(!state.picked.length&&!state.linkedGroups.length&&!state.pickedBonds.length){
    alert('请勾选存疑手性中心或 E/Z 双键，或添加联动翻转组');return
  }
  var version=state.structureVersion;
  if(structure()!==state.structure){alert('请先检查新结构');return}
  post('/api/enumerate',{structure:state.structure,centers:state.picked,linked_groups:state.linkedGroups,
    double_bonds:state.pickedBonds}).then(function(d){
    if(version!==state.structureVersion||structure()!==state.structure)return;
    if(d.ok===false){alert(d.error);return}
    state.enumVariants=d.variants.map(function(v){v.selected=!v.duplicate_of;return v});
    renderVariants();
    var strained=(d.filtered_strained&&d.filtered_strained.length)?('；已过滤 '+d.filtered_strained.length+' 个高张力/不可能构型'):'';
    document.getElementById('enuminfo').innerText='生成 '+d.variants.length+' 个合理非对映异构体'+strained;
  });
}
function addCustomCandidate(){
  var name=document.getElementById('customName').value.trim()||('custom_'+(state.customVariants.length+1));
  var text=document.getElementById('customStruct').value;
  if(!text.trim()){alert('请填写自定义结构的 SMILES 或 PDB/MOL 文本');return}
  post('/api/custom-candidate',{name:name,structure:text}).then(function(d){
    if(d.ok===false){alert(d.error);return}
    state.customVariants.push(d.variant);
    renderVariants();
    document.getElementById('customName').value='';
    document.getElementById('customStruct').value='';
  });
}
function uploadCustomFiles(el){
  var files=Array.prototype.slice.call(el.files||[]);
  if(!files.length)return;
  files.forEach(function(file){
    var stem=file.name.replace(/\\.[^.]+$/,'');
    var reader=new FileReader();
    reader.onload=function(){
      post('/api/custom-candidate',{name:stem,structure:reader.result}).then(function(d){
        if(d.ok===false){alert(file.name+': '+d.error);return}
        state.customVariants.push(d.variant);
        renderVariants();
      });
    };
    reader.readAsText(file);
  });
  el.value='';
}
function toggleAllVariants(flag){
  allVariants().forEach(function(v){v.selected=flag});
  renderVariants();
}
async function readNmr(text){
  var out=el('nmrout');
  try{
    var d=await post('/api/parse-nmr',{text:text});
    if(d.ok===false)throw new Error(d.error);
    var warnings=d.warnings||[];
    var heading=warnings.length?'解析提示\\n'+warnings.join('\\n')+'\\n\\n':'';
    out.classList.toggle('attention',warnings.length>0);
    out.textContent=heading+'13C '+d.carbons+' 条 · 1H '+d.protons+' 条\\n\\n'+d.csv;
    return d.rows;
  }catch(error){
    out.classList.add('attention');
    out.textContent='解析失败，请修正核磁文本\\n'+error.message;
    throw error;
  }
}
async function parseNmr(){
  try{await readNmr(el('nmr').value)}
  catch(error){alert(error.message)}
}
function taskChoices(){
  var methods=nmrIds.filter(function(id){return el('nmr_'+id).checked});
  var modules={base:methods.length?'nmr':'conformers',conformer_weight:el('conformer_weight').value,
    ecd_methods:el('ecd_tier').value.split(',')};
  moduleIds.forEach(function(id){modules[id]=el('mod_'+id).checked});
  return {task_preset:el('task_preset').value,nmr_methods:methods,modules:modules};
}
function applyTaskPreset(preset){
  nmrIds.forEach(function(id){el('nmr_'+id).checked=preset.methods.indexOf(id)>=0});
  moduleIds.forEach(function(id){el('mod_'+id).checked=preset.modules[id]});
  el('conformer_weight').value=preset.modules.conformer_weight;
  el('ecd_tier').value=preset.modules.ecd_methods.join(',');
}
function onTaskPresetChange(){
  var name=el('task_preset').value;
  if(name!=='custom')applyTaskPreset(taskPresets[name]);
  else el('conformer_weight').value='free_energy';
  updateTaskControls();
}
function onTaskDetailChange(id){
  if(el('conformer_weight').value==='gfn2_energy'){
    applyTaskPreset(taskPresets.conformers_only);
    el('conformer_weight').value='gfn2_energy';
    el('task_preset').value='conformers_only';
  }else{
    if(id==='mod_ann_pra')el('nmr_04').checked=el(id).checked;
    if(id==='nmr_04')el('mod_ann_pra').checked=el(id).checked;
    el('task_preset').value='custom';
  }
  updateTaskControls();
}
function updateTaskControls(){
  var config=taskChoices(), modules=config.modules;
  var fast=modules.conformer_weight==='gfn2_energy';
  var components=[fast?'GFN2 快速构象':'DFT 构象精修'];
  var extraLabels={ann_pra:'ANN-PRA',coupling:'J 耦合',ecd:'ECD '+modules.ecd_methods.join('/'),
    spectra:'模拟核磁谱图',noe:'NOE 空间距离'};
  nmrIds.map(function(id){return 'nmr_'+id}).concat(['mod_ann_pra','mod_coupling','mod_ecd'])
    .forEach(function(id){el(id).disabled=fast});
  el('ecd_tier').disabled=fast||!modules.ecd;
  el('mod_spectra').disabled=modules.base!=='nmr';
  if(el('mod_spectra').disabled)el('mod_spectra').checked=false;

  if(config.nmr_methods.length)components.push('NMR '+config.nmr_methods.join('/'));
  moduleIds.forEach(function(id){if(el('mod_'+id).checked)components.push(extraLabels[id])});
  var lines=['当前将运行 '+components.join(' · ')+
    '。已完成项目可在复用的底座支持下无损追加计算。'];
  if(config.task_preset==='ann_check')lines.push('仅 04 气相与 ANN-PRA 质检，核磁耗时约为全套的 10–15%。');
  if(config.task_preset==='economy_nmr')lines.push('用 01 DP4+ 和 03 STS 初筛，可节省高耗的 02。');
  if(config.task_preset==='standard_nmr')lines.push('02 DP4+ 和 03 STS 比较候选，04 ANN-PRA 辅助识别候选中可能缺少正确结构的情况。');
  if(config.task_preset==='full_nmr')lines.push('运行 01–04 四套位移、ANN-PRA 质检和 J 耦合。');
  if(config.task_preset==='conformers_only'&&!fast)lines.push('保留 DFT 精修时，可按需单独加选 J 或 ECD。');
  var count=selectedVariants().length;
  if(count===1)lines.push('当前仅 1 个候选，推荐 ann_check（ANN-PRA 单结构快速排雷），可按需加选 J/ECD。');
  if(count>=6)lines.push('候选较多（≥6 个），算力有限时可先用 economy_nmr（01+03）初筛，后续可在同一项目内无损追加 02 / J / ECD。');
  el('taskHint').textContent=lines.join('\\n');
}
function onBudgetChange(){
  var defaults={ultra_rigid:[6,'4.0'],rigid:[10,'5.0'],flexible:[15,'5.0'],very_flexible:[25,'6.0']};
  var tier=document.getElementById('budget').value;
  var capEl=document.getElementById('cap'), winEl=document.getElementById('gfn2_win');
  if(defaults[tier]){
    capEl.placeholder='按档位默认 ('+defaults[tier][0]+')';
    winEl.placeholder='按档位默认 ('+defaults[tier][1]+')';
  }else{
    capEl.placeholder='请输入最大 DFT 构象数（0=不限）';
    winEl.placeholder='请输入 GFN2 窗口 (kcal/mol)';
    if(!capEl.value){capEl.focus();}
  }
}
async function prepare(){
  var chosen=selectedVariants();
  if(!chosen.length){alert('请先枚举或添加自定义候选结构');return}
  if(chosen.some(function(v){return !v.is_custom})&&structure()!==state.structure){
    alert('结构文本已修改，请重新渲染并枚举候选后再导出或建项');return;
  }
  var candidates=chosen.map(function(v){
    var cid=v.is_custom?v.id:(v.id+'_'+v.label.replace(/,/g,'_'));
    return {id:cid,pdb_text:v.pdb_text,sdf_text:v.sdf_text};
  });
  var nmrText=el('nmr').value;
  var out=el('prepareout');
  try{
    var rows=nmrText?await readNmr(nmrText):[];
    if(el('nmr').value!==nmrText)throw new Error('核磁文本已修改，请重新执行导出或建项');
    var capRaw=document.getElementById('cap').value.trim();
    var winRaw=document.getElementById('gfn2_win').value.trim();
    var body={directory:document.getElementById('dir').value,candidates:candidates,
      experiment_rows:rows,solvent:document.getElementById('solvent').value,
      charge:document.getElementById('charge').value||'0',
      multiplicity:document.getElementById('multiplicity').value||'1',
      opt_engine:document.getElementById('opt_engine').value,
      budget_profile:document.getElementById('budget').value,
      sampling_engine:document.getElementById('sampling_engine').value,
      sampling_solvation:document.getElementById('sampling_solvation').value,
      openconf_enabled:document.getElementById('openconf_enabled').value==='true',
      mode:document.getElementById('mode').value};
    Object.assign(body,taskChoices());
    if(capRaw!==''){body.cap=capRaw;}
    if(winRaw!==''){body.gfn2_energy_window_kcal=winRaw;}
    var result=await post('/api/prepare',body);
    if(result.ok===false)throw new Error(result.error);
    out.textContent='完成：'+result.directory+'\\n后续命令：'+result.command+'\\n\\n'+(result.inputs||[]).join('\\n');
  }catch(error){
    out.textContent='失败：'+error.message;
  }
}
function _reportUrl(){
  var path=document.getElementById('report').value.trim();
  if(!path){alert('请填写诊断报告.html 的绝对路径');return null}
  return '/report?path='+encodeURIComponent(path);
}
function embedReport(){
  var url=_reportUrl();if(!url)return;
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src=url;f.style.display='block';
}
function openReport(){
  var url=_reportUrl();if(!url)return;
  window.open(url,'_blank','noopener');
}
function loadDemoReport(){
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src='/demo-report';f.style.display='block';
}
function previewLocalReport(input){
  var file=input.files[0];
  if(!file)return;
  if(!/\\.html$/i.test(file.name)||file.size>32*1024*1024){alert('请选择 32 MiB 以内的 HTML 文件');return}
  var reader=new FileReader();
  reader.onload=function(){
    if(input.files[0]!==file)return;
    var f=document.getElementById('reportFrame');
    f.removeAttribute('src');f.srcdoc=reader.result;f.style.display='block';
  };
  reader.onerror=function(){alert('无法读取本机报告文件')};
  reader.readAsText(file,'UTF-8');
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
applyTaskPreset(taskPresets.custom);
updateTaskControls();
</script></body></html>
""".replace('{{solvent_options}}', ''.join(
    '<option value="{}">{} ({})</option>'.format(name, name, label)
    for name, (label, *_) in SOLVENTS.items()
)).replace('{{task_preset_options}}', ''.join(
    '<option value="{}"{}>{}</option>'.format(name, ' selected' if name == 'custom' else '',
                                              TASK_PRESET_LABELS[name])
    for name in (*TASK_PRESETS, 'custom')
)).replace('{{task_presets}}', json.dumps({
    name: task_selection(name) for name in (*TASK_PRESETS, 'custom')
})).replace('{{nmr_ids}}', json.dumps([*DEFAULT_NMR_METHODS, '04']))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Auto-ConfoNMR 本地建项工作台')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--allow-remote', action='store_true', help='显式允许绑定非回环地址')
    parser.add_argument('--allow-origin', action='append', default=[], help='额外允许的完整 Origin，可重复指定')
    parser.add_argument('--report-root', type=Path, help='把服务端报告预览限制在此目录下的 .html')
    args = parser.parse_args(argv)
    try:
        server = create_server(args.host, args.port, allow_remote=args.allow_remote,
                               allow_origins=args.allow_origin, report_root=args.report_root)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    url = server.url
    print('建项工作台已启动：'+url)
    print('按 Ctrl+C 结束；所有计算仍由 project_console.py / 01_submit.sh 负责。')
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':  # pragma: no cover
    main()
