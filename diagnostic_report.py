"""Single-file offline HTML diagnostic report for 03_compare output.

The report is deliberately dependency free at view time: CSS, JavaScript and SVG
are inlined and no external URL is referenced, so it opens from a USB stick or a
file share without network access.  When RDKit or the exported geometries are
missing the heat map degrades to a plain residual table instead of failing.
"""

from __future__ import annotations

import csv
import html
import json
import math
import re
from datetime import datetime
from pathlib import Path

HEAT_C = 6.0
HEAT_H = 0.60
CLUSTER_LIMIT = 2


# ------------------------------------------------------------------------ helpers
def _read_csv(path):
    if not Path(path).is_file():
        return []
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _colour(value, ceiling):
    if ceiling <= 0:
        ceiling = 1.0
    ratio = min(1.0, max(0.0, abs(float(value))/ceiling))
    low = (255, 235, 160)
    high = (214, 40, 40)
    mixed = tuple(int(low[i]+(high[i]-low[i])*ratio) for i in range(3))
    return mixed  # 0-255 RGB, converted to 0-1 floats by the drawer


def _fmt(value, digits=2):
    try:
        return format(float(value), '.'+str(digits)+'f')
    except (TypeError, ValueError):
        return '–'


def _geometry(path):
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    atoms = []
    for line in lines[2:]:
        parts = line.split()
        if len(parts) >= 4:
            atoms.append([parts[0], float(parts[1]), float(parts[2]), float(parts[3])])
    return atoms


def _mol_from_geometry(atoms):
    try:
        from rdkit import Chem
        from rdkit.Chem import rdDetermineBonds
    except Exception:
        return None
    block = [str(len(atoms)), 'exported']
    block += ['{} {:.6f} {:.6f} {:.6f}'.format(*atom) for atom in atoms]
    mol = Chem.MolFromXYZBlock('\n'.join(block)+'\n')
    if mol is None:
        return None
    try:
        rdDetermineBonds.DetermineBonds(mol, charge=0)
    except Exception:
        try:
            rdDetermineBonds.DetermineConnectivity(mol)
        except Exception:
            return None
    try:
        Chem.SanitizeMol(mol, Chem.SanitizeFlags.SANITIZE_ALL ^ Chem.SanitizeFlags.SANITIZE_PROPERTIES)
    except Exception:
        pass
    return mol


def _neighbours(mol):
    return {atom.GetIdx(): [n.GetIdx() for n in atom.GetNeighbors()] for atom in mol.GetAtoms()}


def _clusters(atoms, neighbours, limit=CLUSTER_LIMIT):
    """Group hot atoms whose topological distance is within ``limit`` bonds."""
    hot = set(atoms)
    groups = []
    for start in sorted(hot):
        if not any(start in group for group in groups):
            group, frontier = {start}, [start]
            for _ in range(limit):
                nxt = []
                for index in frontier:
                    for neighbour in neighbours.get(index, []):
                        if neighbour in hot and neighbour not in group:
                            group.add(neighbour)
                            nxt.append(neighbour)
                frontier = nxt
            groups.append(group)
    return [sorted(group) for group in groups]


def _inline_svg(svg):
    """Drop the XML prolog and namespace URLs so the report never references the web."""
    if not svg:
        return svg
    text = re.sub(r"<\?xml[^>]*\?>", "", svg)
    text = re.sub(r"\sxmlns(:[\w-]+)?=('[^']*'|\"[^\"]*\")", "", text)
    return text.strip()


def _heat_svg(atoms, mapping, threshold):
    """Draw the molecule with per-atom residual colours; return (svg, drawn_atoms)."""
    mol = _mol_from_geometry(atoms)
    if mol is None:
        return None, []
    try:
        from rdkit.Chem import rdDepictor
        from rdkit.Chem.Draw import rdMolDraw2D
        rdDepictor.SetPreferCoordGen(True)
        rdDepictor.Compute2DCoords(mol)
        highlights, colours, notes = [], {}, {}
        for index, residual in mapping.items():
            if index >= mol.GetNumAtoms():
                continue
            highlights.append(index)
            red, green, blue = _colour(residual, threshold)
            colours[index] = (red/255.0, green/255.0, blue/255.0)
            notes[index] = '{:+.2f}'.format(residual)
        drawer = rdMolDraw2D.MolDraw2DSVG(520, 400)
        drawer.drawOptions().addAtomIndices = True
        drawer.drawOptions().annotationFontScale = 0.55
        for index, text in notes.items():
            mol.GetAtomWithIdx(index).SetProp('atomNote', text)
        rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol, highlightAtoms=highlights,
                                           highlightAtomColors=colours)
        drawer.FinishDrawing()
        return _inline_svg(drawer.GetDrawingText()), highlights
    except Exception:
        return None, []


# --------------------------------------------------------------------------- data
def collect(destination, residuals=None, report=None, warnings=None):
    destination = Path(destination)
    result = _read_json(destination/'comparison_results.json')
    data = {'title': (report or {}).get('sample') or destination.name,
            'generated': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'source': str(destination),
            'assignment_mode': result.get('assignment_mode', 'unknown'),
            'warnings': list(warnings or []),
            'red_lines': list((result.get('absolute_quality') or {}).get('warnings') or []),
            'absolute': result.get('absolute_quality') or {},
            'statistics': result.get('statistics') or {},
            'descriptive': result.get('descriptive_fits') or {},
            'hala': result.get('hala_warnings') or [],
            'exchangeable': result.get('exchangeable_protons') or {},
            'swaps': result.get('diastereotopic_swaps') or {},
            'candidates': [], 'methods': [], 'panels': [], 'residuals': residuals or [],
            'coupling': result.get('coupling') or {},
            'ecd': result.get('ecd') or {}}
    for entry in data['statistics'].values():
        if not isinstance(entry, dict):
            continue
        for key in ('probabilities_percent', 'probabilities'):
            values = entry.get(key) or {}
            for metric, per in values.items():
                if isinstance(per, dict):
                    for candidate in per:
                        if candidate not in data['candidates']:
                            data['candidates'].append(candidate)
    for method in data['descriptive']:
        if method not in data['methods']:
            data['methods'].append(method)
    data['candidates'].sort()
    data['methods'].sort()
    data['ann_pra'] = _ann_pra(destination)
    data['coupling_rows'] = _coupling(destination)
    data['snapshot'] = {(row['candidate'], row['signal']): row
                        for row in _read_csv(destination/'assignment_snapshot.csv')}
    data['inputs'] = {method: _read_csv(destination/('method'+method+'_comparison_input.csv'))
                      for method in data['methods']}
    data['geometries'] = {}
    folder = destination/'geometries'
    if folder.is_dir():
        for path in sorted(folder.glob('*.xyz')):
            data['geometries'][path.stem] = _geometry(path)
    if residuals is None:
        data['residuals'] = _recompute_residuals(data)
    return data


def _recompute_residuals(data):
    rows = []
    for method, entries in data['descriptive'].items():
        for candidate, nuclei in entries.items():
            for nucleus, fit in nuclei.items():
                for row in data['inputs'].get(method, []):
                    if row['nucleus'] != nucleus:
                        continue
                    fitted = fit['slope']*float(row[candidate])+fit['intercept']
                    rows.append({'method': method, 'candidate': candidate, 'signal': row['signal'],
                                 'nucleus': nucleus, 'experimental_ppm': float(row['experimental_ppm']),
                                 'fitted_ppm': fitted, 'residual_ppm': fitted-float(row['experimental_ppm'])})
    return rows


def _ann_pra(destination):
    folder = destination/'module_exports'/'ann_pra'
    if not folder.is_dir():
        return None
    for name in ('ann_pra_results.json', 'ann_pra.json', 'results.json'):
        data = _read_json(folder/name)
        if data:
            return data
    return {'raw': sorted(path.name for path in folder.glob('*.json'))}


def _coupling(destination):
    rows = []
    folder = destination/'module_exports'
    if not folder.is_dir():
        return rows
    for path in sorted(folder.glob('coupling*.csv')):
        rows.extend(_read_csv(path))
    return rows


# ------------------------------------------------------------------------- render
def _step1(data, escape):
    cards = []
    suspect = bool(data['absolute'].get('candidate_set_suspect'))
    lamp = 'red' if suspect else 'green'
    cards.append('<div class="lamp {0}"><b>LIT-02 全局怀疑灯：{1}</b>'
                 '<p>{2}</p></div>'.format(lamp, '亮起（候选集很可能不含真实结构）' if suspect else '未触发',
                                           escape('；'.join(data['red_lines']) or '赢家候选的绝对偏差均在阈值内')))
    branches = data['absolute'].get('branches') or {}
    if branches:
        head = ('<table><thead><tr><th>分支</th><th>赢家</th><th>C CM AE</th><th>C CMaxErr</th>'
                '<th>H CM AE</th><th>H CMaxErr</th><th>红线</th></tr></thead><tbody>')
        body = []
        for key, record in branches.items():
            body.append('<tr><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td><td>{4}</td><td>{5}</td>'
                        '<td>{6}</td></tr>'.format(
                            escape(key), escape(str(record.get('winner'))), _fmt(record.get('C_CMAE')),
                            _fmt(record.get('C_CMaxErr')), _fmt(record.get('H_CMAE')), _fmt(record.get('H_CMaxErr')),
                            '是' if record.get('red_line_triggered') else '否'))
        cards.append(head+'</tbody>'+''.join(body)+'</table>')
    checks = []
    checks.append(('HALA 卤素-氢异常', data['hala']))
    checks.append(('可交换质子', data['exchangeable'].get('warnings') or []))
    checks.append(('CH2 非对映交换', [str(item) for item in (data['swaps'].get('warnings') or [])]))
    for label, items in checks:
        if items:
            cards.append('<div class="note warn"><b>{0}</b><ul>{1}</ul></div>'.format(
                escape(label), ''.join('<li>'+escape(str(item))+'</li>' for item in items)))
    if data['ann_pra']:
        cards.append('<div class="note"><b>ANN-PRA</b><pre>'+escape(
            json.dumps(data['ann_pra'], ensure_ascii=False, indent=1)[:4000])+'</pre></div>')
    return '<section id="step1"><h2>第 1 步 · 绝对红线与预警灯</h2>'+''.join(cards)+'</section>'


def _residual_rows(data, method, candidate):
    rows = [row for row in data['residuals']
            if row['method'] == method and row['candidate'] == candidate]
    return sorted(rows, key=lambda row: abs(row['residual_ppm']), reverse=True)


def _step2(data, escape):
    panels, buttons = [], []
    for candidate in data['candidates'] or ['candidate']:
        for method in data['methods'] or ['01']:
            rows = _residual_rows(data, method, candidate)
            key = 'p_'+re.sub(r'\W', '_', str(candidate))+'_'+str(method)
            buttons.append('<button data-target="{0}" class="tab">{1} / 方法 {2}</button>'.format(
                key, escape(str(candidate)), escape(str(method))))
            mapping, hot = {}, []
            for row in rows:
                entry = data['snapshot'].get((candidate, row['signal']))
                if not entry:
                    continue
                threshold = HEAT_C if row['nucleus'] == 'C' else HEAT_H
                for atom in str(entry.get('atoms', '')).split(';'):
                    if not atom.strip():
                        continue
                    mapping[int(atom)-1] = row['residual_ppm']
                    if abs(row['residual_ppm']) > threshold:
                        hot.append(int(atom)-1)
            geometry = data['geometries'].get(candidate)
            svg, drawn = (None, [])
            if geometry:
                svg, drawn = _heat_svg(geometry, mapping, HEAT_C)
            hint = _lesion_hint(data, candidate, method, geometry, mapping, hot, rows, escape)
            table = ['<table class="sortable"><thead><tr><th>信号</th><th>核种</th><th>实验 δ</th>'
                     '<th>拟合 δ</th><th>误差 ppm</th><th>原子</th></tr></thead><tbody>']
            for row in rows:
                entry = data['snapshot'].get((candidate, row['signal']))
                atoms = escape(entry.get('atoms', '') if entry else '')
                table.append('<tr><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td><td>{4}</td><td>{5}</td></tr>'.format(
                    escape(row['signal']), escape(row['nucleus']), _fmt(row['experimental_ppm']),
                    _fmt(row['fitted_ppm']), '{:+.3f}'.format(row['residual_ppm']), atoms))
            table.append('</tbody></table>')
            panels.append('<div class="panel" id="{0}" style="display:none"><div class="flex">{1}'
                          '<div>{2}</div></div>{3}</div>'.format(
                              key, svg or '<p class="note warn">无 2D 结构（缺少 RDKit 或几何文件），仅显示残差表。</p>',
                              hint, ''.join(table)))
    if not panels:
        return '<section id="step2"><h2>第 2 步 · 2D 原子残差热力图</h2><p>没有可用的比较结果。</p></section>'
    return ('<section id="step2"><h2>第 2 步 · 交互式 2D 原子残差热力图</h2>'
            '<p class="note">颜色越红表示 |拟合 δ − 实验 δ| 越大；阈值 C {0} ppm、H {1} ppm。'
            '热力图只提示排查方向，不构成结构判定。</p><div class="tabs">{2}</div>{3}</section>').format(
                HEAT_C, HEAT_H, ''.join(buttons), ''.join(panels))


def _lesion_hint(data, candidate, method, geometry, mapping, hot, rows, escape):
    if not hot or not geometry:
        return ''
    mol = _mol_from_geometry(geometry)
    if mol is None:
        return ''
    groups = _clusters(hot, _neighbours(mol))
    texts = []
    for group in groups[:5]:
        labels = []
        for index in group:
            signal = next((row['signal'] for row in rows
                           if data['snapshot'].get((candidate, row['signal']))
                           and str(index+1) in str(data['snapshot'][(candidate, row['signal'])]['atoms']).split(';')),
                          '?')
            labels.append('原子 {}({})'.format(index+1, signal))
        texts.append('、'.join(labels)+'（相距 ≤2 键，可能同一处归属/构象病灶）')
    return '<div class="note warn"><b>病灶提示</b><ul>'+''.join(
        '<li>'+escape(text)+'</li>' for text in texts)+'</ul></div>'


def _step3(data, escape):
    rows = []
    for key, entry in sorted(data['statistics'].items()):
        if not isinstance(entry, dict):
            continue
        values = entry.get('probabilities_percent') or entry.get('probabilities') or {}
        if not values:
            for candidate, detail in (entry.get('result') or {}).items():
                if isinstance(detail, dict) and 'Prel_percent' in detail:
                    values = {'Prel_percent': {candidate: detail['Prel_percent']}}
                    break
        for metric, per in values.items():
            if not isinstance(per, dict):
                continue
            ordered = sorted(per.items(), key=lambda item: -float(item[1] or 0))
            leader = ordered[0] if ordered else ('–', 0)
            rows.append('<tr><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td><td>{4}</td></tr>'.format(
                escape(key), escape(metric), escape(str(leader[0])), _fmt(leader[1]),
                escape(' / '.join('{}:{}'.format(k, _fmt(v, 1)) for k, v in ordered[:4]))))
    ann = data['ann_pra']
    ann_text = '未启用或未生成' if not ann else '已生成（见第 1 步）'
    coupling = data['coupling_rows']
    if coupling:
        errors = []
        for row in coupling:
            value = row.get('error_hz') or row.get('abs_error_hz') or row.get('delta_hz')
            if value not in (None, ''):
                try:
                    errors.append(abs(float(value)))
                except ValueError:
                    continue
        coupling_text = ('已生成，平均 |ΔJ| = {:.2f} Hz（{} 条）'.format(sum(errors)/len(errors), len(errors))
                         if errors else '已生成 {} 条记录'.format(len(coupling)))
    else:
        coupling_text = '未启用或未生成'
    ecd = data['ecd']
    ecd_text = '未启用或未生成' if not ecd else '已生成（详见 module_exports/ecd）'
    table = ('<table><thead><tr><th>分支</th><th>指标</th><th>第一名</th><th>概率/得分</th>'
             '<th>排序（前四）</th></tr></thead><tbody>'+''.join(rows)+
             '</tbody></table>') if rows else '<p>没有可用的概率统计。</p>'
    summary = ('<ul><li>ANN-PRA：{0}</li><li>Bally / DU4 耦合：{1}</li><li>ECD：{2}</li></ul>'.format(
        escape(ann_text), escape(coupling_text), escape(ecd_text)))
    return ('<section id="step3"><h2>第 3 步 · 多范式正交投票板</h2>'
            '<p class="note">不同范式基于不同物理量，排序冲突时先核查实验归属与计算质量，再谈结构结论。</p>'
            + table+summary+'</section>')


def render(data):
    escape = lambda text: html.escape(str(text))
    css = """
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;margin:0;background:#f6f7fb;color:#20242c}
header{background:#1d2433;color:#fff;padding:22px 28px}
header h1{margin:0 0 6px;font-size:22px}
header p{margin:2px 0;color:#b9c2d4;font-size:13px}
main{max-width:1180px;margin:0 auto;padding:22px}
section{background:#fff;border-radius:10px;padding:18px 22px;margin-bottom:18px;box-shadow:0 1px 4px rgba(15,23,42,.08)}
h2{margin:0 0 12px;font-size:18px;border-left:4px solid #3b5bdb;padding-left:10px}
table{border-collapse:collapse;width:100%;font-size:13px;margin:10px 0}
th,td{border-bottom:1px solid #e6e9f0;padding:6px 8px;text-align:left}
th{background:#f0f3fa;cursor:pointer}
.lamp{background:#e7f7ec;border-left:5px solid #2f9e44;padding:10px 14px;border-radius:6px;margin:8px 0}
.lamp.red{background:#fdecec;border-left-color:#d6336c}
.note{background:#eef2ff;border-radius:6px;padding:10px 14px;margin:8px 0;font-size:13px}
.note.warn{background:#fff4e6}
.tabs{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}
.tab{border:1px solid #c7d2fe;background:#eef2ff;border-radius:16px;padding:5px 12px;cursor:pointer;font-size:12px}
.tab.on{background:#3b5bdb;color:#fff;border-color:#3b5bdb}
.flex{display:flex;gap:18px;align-items:flex-start;flex-wrap:wrap}
pre{white-space:pre-wrap;font-size:12px}
"""
    script = """
document.querySelectorAll('.tab').forEach(function(button){
  button.addEventListener('click',function(){
    document.querySelectorAll('.tab').forEach(function(other){other.classList.remove('on')});
    document.querySelectorAll('.panel').forEach(function(panel){panel.style.display='none'});
    button.classList.add('on');
    var target=document.getElementById(button.dataset.target);
    if(target){target.style.display='block'}
  });
});
var first=document.querySelector('.tab'); if(first){first.click()}
document.querySelectorAll('table.sortable th').forEach(function(head,index){
  head.addEventListener('click',function(){
    var body=head.closest('table').tBodies[0];
    var rows=Array.prototype.slice.call(body.rows);
    var asc=head.dataset.asc!=='1'; head.dataset.asc=asc?'1':'0';
    rows.sort(function(a,b){
      var x=a.cells[index].innerText.trim(), y=b.cells[index].innerText.trim();
      var nx=parseFloat(x.replace('+','')), ny=parseFloat(y.replace('+',''));
      if(!isNaN(nx)&&!isNaN(ny)){return asc?nx-ny:ny-nx}
      return asc?x.localeCompare(y):y.localeCompare(x);
    });
    rows.forEach(function(row){body.appendChild(row)});
  });
});
"""
    body = (_step1(data, escape)+_step2(data, escape)+_step3(data, escape))
    warnings = data['warnings']
    extra = ''
    if warnings:
        extra = ('<section><h2>输入与流程提示</h2><ul>'+
                 ''.join('<li>'+escape(item)+'</li>' for item in warnings)+'</ul></section>')
    return ('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>诊断报告 · '+escape(data['title'])+'</title><style>'+css+'</style></head><body>'
            '<header><h1>Auto-ConfoNMR 诊断报告 · '+escape(data['title'])+'</h1>'
            '<p>生成时间：'+escape(data['generated'])+' ｜ 归属模式：'+escape(data['assignment_mode'])+'</p>'
            '<p>结果目录：'+escape(data['source'])+'</p></header><main>'
            +body+extra+'</main><script>'+script+'</script></body></html>')


def build(destination, report=None, residuals=None, warnings=None):
    """Write 诊断报告.html next to the comparison outputs and return its path."""
    destination = Path(destination)
    data = collect(destination, residuals=residuals, report=report, warnings=warnings)
    path = destination/'诊断报告.html'
    path.write_text(render(data), encoding='utf-8')
    return path


def main(argv=None):  # pragma: no cover - manual regeneration
    import argparse
    parser = argparse.ArgumentParser(description='从比较结果目录重新生成离线诊断报告')
    parser.add_argument('destination')
    args = parser.parse_args(argv)
    print(build(args.destination))


if __name__ == '__main__':  # pragma: no cover
    main()
