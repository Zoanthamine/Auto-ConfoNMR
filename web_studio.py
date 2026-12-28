"""Local-only browser studio for building Auto-ConfoNMR projects.

The server is a plain ``ThreadingHTTPServer`` bound to 127.0.0.1.  Every feature is
also exposed as a JSON endpoint so the workflow can be exercised without a browser
(see tests/test_v4_stage2.py).  No third-party frontend framework and no external
network asset is used.
"""

from __future__ import annotations

import argparse
import base64
import io
import ipaddress
import json
import re
import shlex
import socket
import tempfile
import threading
import urllib.parse
import webbrowser
import zipfile
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import diagnostic_report
import stereo_enum
from studio_control import LocalControl
from studio_reports import Download, MAX_REPORT, Member
from studio_viewer import viewer
from studio_export import (STUDIO_EXPORT_FORMAT, STUDIO_EXPORT_OPTIONS, _atom_sites, assignment_csv,
                           build_options, peak_index, read_export, read_manifest, validate_candidates)
from protocol_options import BUDGET_PROFILES, DEFAULT_NMR_METHODS, LAYOUT, TASK_PRESETS, method_map, task_selection
from solvent_options import POLAR_HBOND_SOLVENTS, SOLVENTS

MAX_BODY = 8*1024*1024
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
REPORT_CONTENT = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                  "img-src data: blob:; base-uri 'none'; form-action 'none'")
REPORT_CSP = "sandbox allow-scripts allow-downloads; " + REPORT_CONTENT
# A srcdoc has no HTTP response. Its iframe supplies the sandbox, and this
# prefix applies the same content restrictions before any file bytes parse.
REPORT_PREFIX = ('<!doctype html><meta http-equiv="Content-Security-Policy" content="' + REPORT_CONTENT +
                 '"><meta name="referrer" content="no-referrer">')
VIEWER = viewer(REPORT_PREFIX)
FILE_PREFIX = REPORT_PREFIX + """<script>
document.addEventListener('DOMContentLoaded', () => {
  for (const link of document.querySelectorAll('a[href]')) {
    if (!link.getAttribute('href').startsWith('#')) {
      link.removeAttribute('href');
      link.setAttribute('aria-disabled','true');
    }
  }
});
</script>"""
VERSION = Path(__file__).with_name('VERSION').read_text(encoding='utf-8-sig').strip()
REPORT_ARTIFACTS = {
    'model_shift_results.csv', 'model_experiment.csv', 'model_assignments.csv',
    'ch2_experimental_peaks.csv', 'comparison_evidence.json', 'reproducibility_manifest.json',
    'module_exports/ann_pra/annpra_summary.csv', 'module_exports/spectra/spectrum_peaks.csv',
}
_DEMO_REPORT_CACHE = None
TASK_PRESET_LABELS = {
    'ann_check': 'ANN-PRA 单结构快速质检 · 04 气相',
    'dp5_check': 'DP5 单结构质检 · 02 屏蔽',
    'economy_nmr': 'NMR_fast',
    'standard_nmr': 'NMR_fast + NMR_acc',
    'full_nmr': '双档 + JHH_fast',
    'full_evidence': '双档 + JHH_fast + ECD',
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
def _readonly_structure_descriptors(structure, fmt='smiles'):
    """Return UI-only RDKit descriptors; this does not alter candidate or scoring data."""
    return _describe_molecule(stereo_enum.load_structure(structure, fmt=fmt))


def _describe_molecule(explicit):
    from rdkit.Chem import Lipinski, rdMolDescriptors

    molecule = _heavy_mol(explicit)
    # Match protocol_options.conformer_risk_warnings: count only OH/NH donors.
    donors = sum(molecule.GetAtomWithIdx(i).GetAtomicNum() in (7, 8)
                 for (i,) in molecule.GetSubstructMatches(Lipinski.HDonorSmarts))
    rotors = int(rdMolDescriptors.CalcNumRotatableBonds(molecule))
    rings = molecule.GetRingInfo().AtomRings()
    max_ring = max(map(len, rings), default=0)
    if max_ring >= 10 or rotors >= 7:
        budget, reason = 'very_flexible', '大环或至少 7 根可旋转键，建议扩大搜索以减少漏采。'
    elif rotors >= 3 or max_ring >= 7:
        budget, reason = 'flexible', '存在多根可旋转键或中等环，建议提高构象上限。'
    elif rotors == 0 and max_ring <= 6:
        budget, reason = 'ultra_rigid', '无可旋转键且无中大环，可先从小预算开始。'
    else:
        budget, reason = 'rigid', '可旋转键较少，可从常规档位开始。'
    sites = _atom_sites(explicit)
    hala = [{'atom': a.GetIntProp('_studio_index'), 'element': a.GetSymbol(), 'strong': a.GetSymbol() in ('Br', 'I')}
            for a in molecule.GetAtoms() if a.GetSymbol() in ('Br', 'I', 'Cl', 'S', 'P', 'Si')]
    in_domain = (max_ring <= 8 and rotors <= 4)
    sc_domain = {
        'in_domain': in_domain,
        'max_ring_size': max_ring,
        'rotatable_bonds': rotors,
        'label': '主力适用域（刚性/半刚性小环系）' if in_domain else '超出适用域（柔性/大环）',
        'reason': '符合 StereoCheck 单候选快筛适用域' if in_domain else f'最大环 {max_ring} 元 / 可旋转键 {rotors}，建议开启 JHH_fast 或 NOE',
    }
    return {'hbond_donors': donors, 'rotatable_bonds': rotors, 'ring_count': len(rings),
            'max_ring_size': max_ring, 'has_macrocycle': max_ring >= 10,
            'has_bridgehead': bool(rdMolDescriptors.CalcNumBridgeheadAtoms(molecule)),
            'has_spiro': bool(rdMolDescriptors.CalcNumSpiroAtoms(molecule)),
            'recommended_budget': budget, 'budget_reason': reason, 'heavy_atoms_hala': hala,
            'stereocheck_domain': sc_domain,
            'exchangeable_hs': [{'atom': idx, 'parent': site['parent'], 'kind': site['exchangeable']}
                                for idx, site in sites.items() if site['exchangeable']],
            'ch2_sites': [{'carbon': idx, 'hs': site['hs'],
                          'diastereotopic': _diastereotopic_ch2(explicit, idx-1, site['hs'][0]-1)}
                          for idx, site in sites.items()
                          if site['element'] == 'C' and len(site['hs']) == 2],
            'total_atoms': explicit.GetNumAtoms(), 'atom_sites': sites}


def _diastereotopic_ch2(mol, carbon, hydrogen):
    """Probe H substitution in the fixed input stereoisomer, not its NMR timescale."""
    from rdkit import Chem

    probe = Chem.Mol(mol)
    probe.GetAtomWithIdx(hydrogen).SetIsotope(2)
    potential = Chem.FindPotentialStereo(probe)
    for item in potential:
        if item.type != Chem.StereoType.Bond_Double:
            continue
        bond = probe.GetBondWithIdx(item.centeredOn)
        if carbon in (bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()):
            return True  # isotope substitution can create two distinct E/Z isomers
    if not any(item.type == Chem.StereoType.Atom_Tetrahedral and item.centeredOn == carbon
               for item in potential):
        return False
    center = probe.GetAtomWithIdx(carbon)
    center.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
    left = Chem.MolToSmiles(probe)
    center.InvertChirality()
    right = Chem.MolToSmiles(probe)
    for atom in probe.GetAtoms():
        if atom.GetChiralTag() in (Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW):
            atom.InvertChirality()
    return left != right and left != Chem.MolToSmiles(probe)


def _heavy_mol(mol):
    from rdkit import Chem

    copy = Chem.Mol(mol)
    for atom in copy.GetAtoms():
        atom.SetIntProp('_studio_index', atom.GetIdx()+1)
    params = Chem.RemoveHsParameters()
    params.removeIsotopes = True
    params.removeDefiningBondStereo = True
    return Chem.RemoveHs(copy, params)


def _assignment_svg(mol):
    from rdkit import Chem
    from rdkit.Chem import rdDepictor
    from rdkit.Chem.Draw import rdMolDraw2D

    work = Chem.Mol(mol)
    for atom in work.GetAtoms():
        atom.SetIntProp('_studio_orig_idx', atom.GetIdx()+1)
    draw_mol = Chem.RemoveHs(work)
    for atom in draw_mol.GetAtoms():
        orig = atom.GetIntProp('_studio_orig_idx') if atom.HasProp('_studio_orig_idx') else atom.GetIdx()+1
        atom.SetProp('atomNote', str(orig))
    rdDepictor.Compute2DCoords(draw_mol)
    drawer = rdMolDraw2D.MolDraw2DSVG(640, 400)
    drawer.drawOptions().annotationFontScale = 0.72
    drawer.DrawMolecule(draw_mol)
    targets = []
    for atom in draw_mol.GetAtoms():
        point = drawer.GetDrawCoords(atom.GetIdx())
        orig = atom.GetIntProp('_studio_orig_idx') if atom.HasProp('_studio_orig_idx') else atom.GetIdx()+1
        targets.append(f'<circle class="studio-atom" data-atom="{orig}" cx="{point.x:.2f}" '
                       f'cy="{point.y:.2f}" r="9"><title>{atom.GetSymbol()}{orig}</title></circle>')
    drawer.FinishDrawing()
    return drawer.GetDrawingText().replace('</svg>', ''.join(targets)+'</svg>')


def api_suggest_atom_map(payload):
    from rdkit import Chem
    from rdkit.Chem import rdFMCS

    source = stereo_enum.load_structure(payload.get('structure', ''), fmt=payload.get('fmt', 'smiles'))
    target = stereo_enum.load_structure(payload.get('candidate_structure', ''), fmt=payload.get('candidate_fmt', 'auto'))
    a, b = _heavy_mol(source), _heavy_mol(target)
    result = rdFMCS.FindMCS([a, b], timeout=3, ringMatchesRingOnly=True,
                           atomCompare=rdFMCS.AtomCompare.CompareElements,
                           bondCompare=rdFMCS.BondCompare.CompareOrder)
    query = Chem.MolFromSmarts(result.smartsString) if result.numAtoms else None
    heavy, attached = {}, {}
    if query is not None:
        for i, j in zip(a.GetSubstructMatch(query), b.GetSubstructMatch(query)):
            src = a.GetAtomWithIdx(i).GetIntProp('_studio_index')
            dst = b.GetAtomWithIdx(j).GetIntProp('_studio_index')
            heavy[src] = dst
            hs = sorted(n.GetIdx()+1 for n in source.GetAtomWithIdx(src-1).GetNeighbors() if n.GetAtomicNum() == 1)
            ht = sorted(n.GetIdx()+1 for n in target.GetAtomWithIdx(dst-1).GetNeighbors() if n.GetAtomicNum() == 1)
            if len(hs) == len(ht):
                attached.update(zip(hs, ht))
    return {'ok': True, 'heavy_atom_map': heavy, 'hydrogen_map': attached, 'timed_out': result.canceled,
            'matched_atoms': len(heavy), 'reference_heavy_atoms': a.GetNumAtoms(),
            'note': '按拓扑和编号预填；对称位点及 Ha/Hb 不代表立体归属，请人工核对。'}


def api_inspect(payload):
    result = stereo_enum.inspect_structure(payload.get('structure', ''),
                                           payload.get('fmt', 'smiles'),
                                           show_h_numbers=bool(payload.get('show_h_numbers', False)),
                                           show_ch_notes=bool(payload.get('show_ch_notes', False)))
    structure, fmt = payload.get('structure', ''), payload.get('fmt', 'smiles')
    mol = stereo_enum.load_structure(structure, fmt=fmt)
    result.update(_describe_molecule(mol), assignment_svg=_assignment_svg(mol))
    return result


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
    result = stereo_enum.prepare_custom_candidate(
        payload.get('name') or payload.get('id') or 'custom_01',
        payload.get('structure', ''),
        fmt=payload.get('fmt', 'auto'))
    mol = stereo_enum.load_structure(result['variant']['sdf_text'], fmt='sdf')
    descriptors = _describe_molecule(mol)
    result.update(descriptors)
    result['variant'].update(descriptors, assignment_svg=_assignment_svg(mol))
    return result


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




CLUSTER_STEPS = {
    'export': ['# 在已配置的 Auto-ConfoNMR 程序目录运行；修改以下两个集群路径',
               'EXPORT_DIR=/path/to/studio_export', 'PROJECT_DIR=/path/to/new_project',
               'bash 00_new_project.sh "$PROJECT_DIR" --from-export "$EXPORT_DIR/studio_export.json"'],
    'prepare': ['# 从在目标集群完成配置的项目目录执行', 'PROJECT_DIR=/path/to/project'],
    'submit': ['cd -- "$PROJECT_DIR"', 'bash 01_submit.sh',
               '# 等待全部计算完成；可用 bash 02_status.sh 查看状态，再运行下面的比较命令'],
}


def _cluster_commands(mode, *, unassigned):
    lines = list(CLUSTER_STEPS[mode])
    lines.extend(CLUSTER_STEPS['submit'])
    lines.append('bash 03_compare.sh'+(' --auto-assign' if unassigned else ''))
    return '\n'.join(lines)+'\n'


_BOOTSTRAP_SH = """#!/usr/bin/env bash
set -Eeuo pipefail
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "用法: bash cluster_bootstrap.sh <Auto-ConfoNMR程序目录> [新建项目目录]" >&2
  exit 2
fi
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd -- "$1" && pwd)"
PROJECT_DIR="${2:-${SCRIPT_DIR}_project}"
bash "$REPO_DIR/00_new_project.sh" "$PROJECT_DIR" --from-export "$SCRIPT_DIR/studio_export.json"
echo "建项完成: $PROJECT_DIR"
echo "下一步: cd -- \\"$PROJECT_DIR\\" && bash 01_submit.sh"
"""


def _validate_and_build_bundle(payload, *, require_directory=True):
    mode = (payload.get('mode') or 'export').lower()
    if mode not in ('prepare', 'export', 'zip'):
        raise ValueError('未知建项模式：'+mode)
    directory = None
    if require_directory:
        directory = _local_path(payload.get('directory')).resolve()
        if directory.exists() and (mode == 'prepare' or not directory.is_dir() or any(directory.iterdir())):
            raise ValueError('建项目录必须是新目录，导出也可使用空目录：'+str(directory))

    candidates = payload.get('candidates')
    if not isinstance(candidates, list) or not candidates or not all(isinstance(item, dict) for item in candidates):
        raise ValueError('至少需要一个候选结构')
    options = build_options(payload)
    assignment_rows = payload.get('assignment_rows', [])
    if not isinstance(assignment_rows, list):
        raise ValueError('assignment_rows 必须为归属行列表')
    structures_by_file = {}
    candidate_records = []
    for index, item in enumerate(candidates, 1):
        cid = item.get('id', 'candidate_{:02d}'.format(index))
        if not isinstance(cid, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', cid.strip()):
            raise ValueError('候选标号只能使用字母、数字、下划线和短横线')
        cid = cid.strip()
        pdb_text = item.get('pdb_text') or item.get('pdb')
        sdf_text = item.get('sdf_text')
        record = {'id': cid, 'input': f'inputs/{cid}.pdb'}
        structures_by_file[record['input']] = pdb_text
        if sdf_text is not None:
            record['sdf'] = f'inputs/{cid}.sdf'
            structures_by_file[record['sdf']] = sdf_text
        candidate_records.append(record)
    candidate_mols = validate_candidates(candidate_records, structures_by_file, options['charge'],
                                         with_assignments=bool(assignment_rows))
    rows = payload.get('experiment_rows', [])
    if 'experiment_text' in payload:
        rows = stereo_enum.parse_nmr_text(payload['experiment_text'])['rows']
    if not assignment_rows:
        peak_index(rows)
    experiment_text = stereo_enum.experiment_csv(rows) if rows else None
    assignments_text = assignment_csv(assignment_rows, rows, candidate_mols) if assignment_rows else None
    experiment = {'input': 'experiment.csv', 'rows': rows} if rows else None
    commands = _cluster_commands('export' if mode == 'zip' else mode,
                                 unassigned=bool(rows and not assignments_text and options['modules']['base'] == 'nmr'))
    export_manifest = {
        'format': STUDIO_EXPORT_FORMAT, 'version': 1, **options,
        'candidates': candidate_records, 'experiment': experiment,
        **({'assignments': 'assignments.csv'} if assignments_text else {}),
    }
    return {
        'mode': mode, 'directory': directory, 'structures_by_file': structures_by_file,
        'candidate_records': candidate_records, 'experiment': experiment,
        'experiment_text': experiment_text, 'assignments_text': assignments_text,
        'options': options, 'commands': commands, 'export_manifest': export_manifest,
    }


def api_prepare(payload):
    from project_console import prepare

    bundle = _validate_and_build_bundle(payload, require_directory=True)
    mode = bundle['mode']
    if mode not in ('prepare', 'export'):
        raise ValueError('未知建项模式：'+mode)
    directory = bundle['directory']
    structures_by_file = bundle['structures_by_file']
    candidate_records = bundle['candidate_records']
    experiment = bundle['experiment']
    experiment_text = bundle['experiment_text']
    assignments_text = bundle['assignments_text']
    options = bundle['options']
    commands = bundle['commands']
    written = [str(directory/path) for path in structures_by_file]
    if experiment:
        written.append(str(directory/experiment['input']))
    result = {'ok': True, 'mode': mode, 'directory': str(directory), 'inputs': written, **options,
              'cluster_commands': commands}
    if assignments_text:
        result.update(assignments='assignments.csv')
        written.append(str(directory/'assignments.csv'))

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
        assignment_path = folder/'assignments.csv'
        if assignments_text:
            assignment_path.write_text(assignments_text, encoding='utf-8')
        if mode == 'prepare':
            structures = [folder/item.get('sdf', item['input']) for item in candidate_records]
            pdb_companions = [folder/item['input'] for item in candidate_records if 'sdf' in item]
            prepare(directory, structures, experiment=experiment_path, pdb_companions=pdb_companions,
                    assignments=assignment_path if assignments_text else None,
                    studio_commands=commands if experiment_text else None, **options)
            result.update(project=str(directory), job_json=str(directory/'job.json'),
                          command='bash 01_submit.sh')
        else:
            export_path = directory/'studio_export.json'
            export_path.write_text(json.dumps(bundle['export_manifest'], ensure_ascii=False, indent=2)+'\n',
                                   encoding='utf-8')
            new_project = directory.with_name(directory.name+'_project')
            result['inputs'].append(str(export_path))
            result['command'] = shlex.join([
                'bash', '00_new_project.sh', new_project.as_posix(), '--from-export', export_path.as_posix(),
            ])
    if experiment_text:
        guide = directory/'studio_cluster_steps.txt'
        if mode == 'export':
            guide.write_text(commands, encoding='utf-8')
        written.append(str(guide))
    return result


def api_export_zip(payload):
    """Build a portable, path-independent ZIP bundle ready for any cluster or workstation."""
    bundle = _validate_and_build_bundle({**payload, 'mode': 'zip'}, require_directory=False)
    raw_name = str(payload.get('package_name') or '').strip()
    if not raw_name and payload.get('directory'):
        raw_name = Path(str(payload['directory']).strip()).name
    from pathlib import PureWindowsPath

    slug = re.sub(r'[^A-Za-z0-9_-]+', '_', raw_name).strip('_')[:250] or 'confonmr_portable'
    if PureWindowsPath(slug).is_reserved():
        slug = '_' + slug
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        def write_entry(rel_path, text):
            info = zipfile.ZipInfo(f'{slug}/{rel_path}')
            info.external_attr = (0o755 if rel_path.endswith('.sh') else 0o644) << 16
            zf.writestr(info, (text if text.endswith('\n') else text+'\n').encode('utf-8'))

        for name, content in bundle['structures_by_file'].items():
            write_entry(name, content)
        if bundle['experiment_text']:
            write_entry('experiment.csv', bundle['experiment_text'])
        if bundle['assignments_text']:
            write_entry('assignments.csv', bundle['assignments_text'])
        write_entry('studio_export.json', json.dumps(bundle['export_manifest'], ensure_ascii=False, indent=2))
        write_entry('studio_cluster_steps.txt', bundle['commands'])
        write_entry('cluster_bootstrap.sh', _BOOTSTRAP_SH)
    return {'ok': True, 'filename': f'{slug}.zip', 'bytes': buf.getvalue()}


def _effective_methods(data):
    """Older v1 manifests may omit methods or override the preset with a conformers base."""
    return task_selection(data.get('task_preset'), data.get('nmr_methods'),
                          data['modules'], data['module_analysis'])['methods']


def api_import_export(payload):
    """Load a complete portable project or explicitly import settings alone."""
    from portable_archive import MAX_ZIP_BYTES, read_zip

    if 'json_text' in payload:
        if payload.get('config_only') is not True or 'zip_base64' in payload:
            raise ValueError('单独的 studio_export.json 只能显式载入配置，完整恢复请使用 ZIP')
        data = read_manifest(payload['json_text'])
        keys = ('format', 'version', 'calibration', *STUDIO_EXPORT_OPTIONS)
        data = {key: data[key] for key in keys if key in data}
        return {'ok': True, 'config_only': True, 'has_structures': False,
                'effective_methods': _effective_methods(data),
                'manifest': data, 'candidates': [], 'assignment_rows': []}
    encoded = payload.get('zip_base64')
    if not isinstance(encoded, str) or not encoded or payload.get('config_only'):
        raise ValueError('完整恢复需要便携迁移 ZIP，不能降级为配置导入')
    if len(encoded) > 4 * ((MAX_ZIP_BYTES + 2) // 3):
        raise ValueError('ZIP 文件过大')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError('无效的 ZIP 编码数据') from exc
    files = read_zip(raw)
    manifest, assignments = read_export(files)
    candidates = []
    for item in manifest['candidates']:
        cid = item['id']
        fmt = 'sdf' if 'sdf' in item else 'pdb'
        text = files[item.get('sdf', item['input'])]
        variant = stereo_enum.prepare_custom_candidate(cid, text, fmt=fmt)['variant']
        mol = stereo_enum.load_structure(text, fmt=fmt)
        variant.update(_describe_molecule(mol), assignment_svg=_assignment_svg(mol))
        variant['id'] = cid
        candidates.append({'id': cid, 'input': item['input'], 'sdf': item.get('sdf'), 'variant': variant})
    peaks = (manifest['experiment'] or {}).get('rows', [])
    return {'ok': True, 'config_only': False, 'has_structures': True, 'manifest': manifest,
            'effective_methods': _effective_methods(manifest),
            'candidates': candidates, 'assignment_rows': assignments,
            'assignment_status': 'assigned' if assignments else 'pending' if peaks else 'no_peaks'}


ROUTES = {'/api/inspect': api_inspect, '/api/enumerate': api_enumerate,
          '/api/custom-candidate': api_custom_candidate, '/api/suggest-atom-map': api_suggest_atom_map,
          '/api/parse-nmr': api_parse_nmr, '/api/prepare': api_prepare,
          '/api/import-export': api_import_export}


def _report_artifact(name):
    return name in REPORT_ARTIFACTS or bool(re.fullmatch(r'dp5_single(?:_[A-Za-z0-9_-]+)?\.json', name))


# ------------------------------------------------------------------------ server
class Handler(BaseHTTPRequestHandler):
    server_version = 'ConfoNMRStudio/1.0'
    timeout = 10

    def log_message(self, fmt, *args):  # keep the console readable
        pass

    def _send(self, status, body, content_type, report=False, attachment=None):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(status)
        binary = self.server.control is not None and attachment
        self.send_header('Content-Type', content_type if binary else content_type+'; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if self.server.control is not None:
            policy = "default-src 'none'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
            if content_type == 'text/html':
                policy += ("; frame-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                           "img-src data: blob:; form-action 'none'")
            self.send_header('Content-Security-Policy', policy)
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        if report:
            self.send_header('Content-Security-Policy', REPORT_CSP)
            self.send_header('Referrer-Policy', 'no-referrer')
        if attachment:
            self.send_header('Content-Disposition', f'attachment; filename="{attachment}"')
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

    def _drain_rejected(self):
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

    def _reject_untrusted(self):
        self._drain_rejected()
        self._send(403, json.dumps({'ok': False, 'error': 'Host 或 Origin 未获允许'}, ensure_ascii=False),
                   'application/json')

    def _control_request(self):
        status, result = self.server.control.handle(self)
        if status >= 400 and not getattr(self, 'body_consumed', False):
            self._drain_rejected()
        if isinstance(result, str):
            return self._send(status, result, 'text/html')
        if result is None:
            return self._send(status, VIEWER, 'text/html')
        if isinstance(result, Download):
            return self._send(status, result.content, result.media, attachment=result.name)
        self._send(status, json.dumps(result), 'application/json')

    def do_GET(self):
        if self.server.control is not None:
            return self._control_request()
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
        elif path in ('/report', '/report-artifact'):
            artifact_request = path == '/report-artifact'
            params = urllib.parse.parse_qs(parsed.query)
            try:
                path = _local_path((params.get('path') or [''])[0])
                target = path
                root = self.server.report_root
                if target.suffix.lower() != '.html' or (
                        not (root in target.parents if root else target.name == '诊断报告.html')):
                    raise ValueError('报告应为诊断报告.html 或位于 --report-root 内')
                page = Member(target)
                if artifact_request:
                    name = (params.get('file') or [''])[0]
                    if not _report_artifact(name):
                        raise ValueError('报告附件类型不受支持')
                    artifact = target.parent/name
                    content = Member(artifact).read()
                else:
                    report = page.read().decode('utf-8')
                    def artifact_link(match):
                        name = match[1]
                        if not _report_artifact(name):
                            return match[0]
                        query = urllib.parse.urlencode({'path': str(target), 'file': name})
                        return 'href="/report-artifact?'+query.replace('&', '&amp;')+'"'
                    report = re.sub(r'href="([^"]+)"', artifact_link, report)
            except FileNotFoundError:
                self._send(404, json.dumps({'ok': False, 'error': '未找到报告文件'}, ensure_ascii=False), 'application/json')
                return
            except (ValueError, OSError, RuntimeError):
                self._send(400, json.dumps({'ok': False, 'error': '无法读取此报告或附件，请检查目录和文件类型。'},
                                           ensure_ascii=False), 'application/json')
                return
            if artifact_request:
                kind = 'text/csv' if artifact.suffix == '.csv' else 'application/json'
                self._send(200, content, kind, attachment=Path(name).name)
            else:
                self._send(200, report, 'text/html', report=True)
        else:
            self._send(404, json.dumps({'ok': False, 'error': '未知路径'}, ensure_ascii=False), 'application/json')

    def do_POST(self):
        if self.server.control is not None:
            return self._control_request()
        if not self._trusted_request(check_origin=True):
            self._reject_untrusted()
            return
        path = self.path.split('?')[0]
        if path == '/api/export-zip':
            try:
                payload = _json_body(self)
                zip_result = api_export_zip(payload)
            except TimeoutError:
                self.close_connection = True
                self._send(408, json.dumps({'ok': False, 'error': '读取请求体超时'}, ensure_ascii=False),
                           'application/json')
                return
            except Exception as exc:
                self._send(400, json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False),
                           'application/json')
                return
            self._send(200, zip_result['bytes'], 'application/zip', attachment=zip_result['filename'])
            return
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


class StudioServer(ThreadingHTTPServer):
    control = None

    def server_close(self):
        if self.control is not None:
            self.control.close()
        super().server_close()


class IPv6Server(StudioServer):
    address_family = socket.AF_INET6


def _browser_listener(server_cls, host, port):
    # A host's dynamic range can include browser-blocked ports (e.g. 6669).
    # Only retry OS choices. Explicit ports also serve non-browser clients.
    blocked = {1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566,
               *range(6665, 6670), 6697, 10080}
    for _ in range(16):
        server = server_cls((host, port), Handler)
        if port or (server.server_port >= 1024 and server.server_port not in blocked):
            return server
        server.server_close()
    raise OSError("Cannot allocate a browser-compatible port")


def create_server(host='127.0.0.1', port=0, *, allow_remote=False, allow_origins=(), report_root=None,
                  local_control=False):
    host = host.removeprefix('[').removesuffix(']').lower()
    if local_control and (host not in LOOPBACK_HOSTS or allow_remote or allow_origins or report_root is not None):
        raise ValueError('本机控制服务仅允许独立回环监听，不能配置远程、额外来源或报告目录')
    if host not in LOOPBACK_HOSTS and not allow_remote:
        raise ValueError('非回环地址需要显式设置 --allow-remote')
    origins = {_http_origin(value) for value in allow_origins}
    if None in origins or (not allow_remote and any(origin[1] not in LOOPBACK_HOSTS for origin in origins)):
        raise ValueError('无效的 --allow-origin')
    root = Path(report_root).expanduser().resolve() if report_root else None
    if root is not None and not root.is_dir():
        raise ValueError('--report-root 必须是有效目录')
    server_cls = IPv6Server if ':' in host else StudioServer
    if local_control and host == 'localhost':
        # Bind a literal loopback even if local name resolution is misconfigured.
        host = '127.0.0.1'
    server = _browser_listener(server_cls, host, int(port))
    server.allowed_hosts = LOOPBACK_HOSTS | {host} | {origin[1] for origin in origins}
    server.allow_ip_hosts = allow_remote and host in ('0.0.0.0', '::', '')
    server.allowed_origins = origins
    server.report_root = root
    url_host = '127.0.0.1' if host in ('0.0.0.0', '') else '::1' if host == '::' else host
    server.url = 'http://{}:{}'.format('['+url_host+']' if ':' in url_host else url_host, server.server_port)
    if local_control:
        server.url = server.url.removesuffix(':80')
        server.control = LocalControl(server.url)
    return server


def start_server(host='127.0.0.1', port=0, **options):
    server = create_server(host, port, **options)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, server.url


# -------------------------------------------------------------------------- page
PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Auto-ConfoNMR {{version}} 建项工作台</title>
<style>{{design_tokens}}
body{font-family:var(--font-ui);margin:0;background:var(--bg);color:var(--ink)}
header{background:linear-gradient(135deg,#1b2234,#273452);color:white;padding:var(--space-4) var(--space-5)}
header h1{margin:0;font-size:20px;letter-spacing:.3px}
header p{margin:var(--space-1) 0 0;color:#c2cce0;font-size:12px}
main{max-width:1240px;margin:0 auto;padding:var(--space-4)}
section{background:var(--surface);border-radius:var(--radius-card);padding:var(--space-4) var(--space-5);margin-bottom:var(--space-4);box-shadow:var(--shadow-card)}
h2{font-size:16px;margin:22px 0 var(--space-3);border-left:4px solid var(--accent);padding-left:10px;color:var(--ink)}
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
.badge.low{background:var(--ok-soft);color:var(--ok)}
.badge.warn{background:var(--warn-soft);color:var(--warn)}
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
.task-grid[hidden]{display:none}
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
/* Report preview and transient feedback */
iframe.report-frame{
  width:100%;height:70vh;min-height:420px;border:1px solid var(--border);
  border-radius:var(--radius-card);background:var(--surface);margin-top:var(--space-3)
}
iframe.report-frame.fullscreen-fallback{
  position:fixed;inset:var(--space-3);width:calc(100vw - var(--space-5));height:calc(100vh - var(--space-5));
  min-height:0;z-index:1000;box-shadow:0 0 0 200vmax rgba(15,23,42,.65)
}
iframe.report-frame:fullscreen{width:100vw;height:100vh;min-height:0;border:0;border-radius:0}
.toast-region{
  position:fixed;top:var(--space-3);right:var(--space-3);z-index:1200;display:grid;gap:var(--space-2);
  width:min(420px,calc(100vw - var(--space-5)));pointer-events:none
}
.toast{
  padding:var(--space-3);border-radius:var(--radius-sm);background:var(--ink);color:white;
  box-shadow:var(--shadow-card);font-size:13px;pointer-events:none
}
.toast.error{background:var(--danger)}
.toast.success{background:var(--ok)}
.toast.warning{background:var(--warn)}
.workflow-progress{margin:-5px 0 var(--space-4)}
.workflow-progress ol{list-style:none;padding:0;margin:0;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:var(--space-2)}
.workflow-progress li{
  display:flex;align-items:center;padding:var(--space-2) var(--space-3);border:1px solid var(--border);
  border-radius:var(--radius-card);background:var(--surface-muted);color:var(--muted);font-size:12px
}
.workflow-progress li a{display:flex;align-items:center;gap:var(--space-2);color:inherit;text-decoration:none;width:100%}
.workflow-progress li span{display:grid;place-items:center;width:26px;height:26px;flex-shrink:0;border-radius:50%;background:var(--border);font-weight:700}
.workflow-progress li[aria-current="step"]{border-color:var(--accent);background:var(--accent-soft);color:var(--accent-ink)}
.workflow-progress li[aria-current="step"] span,.workflow-progress li.done span{background:var(--accent);color:white}
.workflow-progress li.done{color:var(--accent-ink)}
.inline-feedback{font-size:12px;margin:var(--space-1) 0}
.inline-feedback.error{color:var(--danger)}
.inline-feedback.success{color:var(--ok)}
.inline-feedback.warn{color:var(--warn,#92400e)}
/* Input feedback and preparation */
.csv-preview{max-height:260px;overflow:auto}
.csv-preview table{font-size:12px;margin:var(--space-2) 0}
.csv-preview th,.csv-preview td{padding:5px var(--space-2)}
.csv-preview .csv-error{color:var(--danger);background:var(--danger-soft)}
.risk-callout{
  display:flex;justify-content:space-between;align-items:center;gap:var(--space-3);
  margin:var(--space-3) 0;padding:var(--space-3) var(--space-4);
  border:1px solid var(--border);border-left:4px solid var(--warn);border-radius:var(--radius-card);
  background:var(--warn-soft);color:var(--warn)
}
.risk-callout[hidden]{display:none}
.risk-callout p{margin:var(--space-1) 0 0;font-size:12px;line-height:1.5}
.prepare-summary{
  margin:var(--space-3) 0;padding:var(--space-3) var(--space-4);background:var(--surface-muted);
  border:1px solid var(--border);border-radius:var(--radius-card);font-size:12px;color:var(--ink)
}
.prepare-summary-head,.prepare-estimate{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:var(--space-2)}
.prepare-summary-head>b{font-size:14px}
.prepare-estimate{
  margin:var(--space-2) 0;padding:var(--space-2) var(--space-3);color:var(--accent-ink);
  background:var(--accent-soft);border-radius:var(--radius-sm)
}
.prepare-estimate strong{margin-left:auto}
.prepare-module-status{display:flex;flex-wrap:wrap;gap:var(--space-2);margin:var(--space-2) 0}
.prepare-summary p{margin:var(--space-1) 0 0;line-height:1.65;white-space:pre-line}
.advanced-controls{padding:var(--space-2) var(--space-3);border:1px dashed var(--border-strong);border-radius:var(--radius-sm);background:var(--surface-muted)}
.advanced-controls>summary{cursor:pointer;font-weight:600;color:var(--muted)}
@media(max-width:720px){
  .workflow-progress ol{grid-template-columns:repeat(2,minmax(0,1fr))}
  .risk-callout{align-items:flex-start;flex-direction:column}
}
.studio-r3{margin:12px 0;padding:14px;border:1px solid var(--border,#dbe3ef);border-radius:12px;background:var(--surface,#fff)}
.studio-r3 h3,.studio-r3 h4{margin:0 0 8px}.studio-r3 ul{padding-left:20px;margin:8px 0}
.studio-r3 li{margin:5px 0}.studio-r3 .badge{white-space:normal}.badge.stop{background:#fee2e2;color:#991b1b}
.r3-scroll{overflow:auto;max-height:460px}.r3-table{width:100%;border-collapse:collapse}.r3-table th,.r3-table td{text-align:left;padding:6px;border-bottom:1px solid var(--border,#dbe3ef)}
.r3-table th{position:sticky;top:0;background:var(--surface,#fff);z-index:1}.r3-table input:not([type=checkbox]){width:100%;min-width:6em}.r3-table .muted-row{background:var(--surface-muted,#f1f5f9);color:var(--muted,#64748b)}
.r3-table tr.active{background:#dbeafe}.r3-figures{display:grid;grid-template-columns:repeat(auto-fit,minmax(245px,1fr));gap:10px}.r3-figures figure{margin:0}.r3-figures figcaption{color:var(--muted,#475569)}
.r3-svg svg{width:100%;height:auto;display:block;max-height:420px}.studio-atom{fill:transparent;stroke:none;cursor:pointer}.studio-atom.active{fill:#60a5fa38;stroke:#1d4ed8;stroke-width:2}
.r3-frame{display:grid;grid-template-columns:minmax(240px,1fr) minmax(0,1.55fr);gap:12px;align-items:start}.r3-frame .r3-svg{position:sticky;top:10px}
#clusterCommands{white-space:pre-wrap;overflow-wrap:anywhere;user-select:all}#methodsPlan li{white-space:pre-line}
#adviceActions[hidden],#adviceCpcm[hidden],#alignmentEditor[hidden]{display:none}
.portable-bar{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;padding:10px 14px;margin-bottom:14px;border:1px solid var(--border);border-radius:var(--radius-card);background:var(--surface-muted);font-size:12px}
.portable-bar b{color:var(--ink)}.pill-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:8px;margin-top:8px}
.pill-card{background:var(--surface-muted);border:1px solid var(--border);border-radius:var(--radius-sm);padding:8px 10px;font-size:12px;line-height:1.45}
.pill-card-head{display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px}
.pill-card-head strong{font-size:12px;color:var(--ink)}
.pill-lead{margin:0 0 8px;padding:8px 10px;border-radius:var(--radius-sm);background:var(--accent-soft);color:var(--accent-ink);font-size:12px;line-height:1.5}
.pill-lead.warn{background:var(--warn-soft);color:var(--warn)}
.subtabs{display:inline-flex;gap:4px;padding:3px;border-radius:8px;background:var(--surface-muted);border:1px solid var(--border);margin-bottom:10px}
.subtabs button{background:transparent;color:var(--muted);padding:5px 12px;border-radius:6px;font-size:12px}
.subtabs button.on{background:var(--surface);color:var(--accent-ink);box-shadow:0 1px 3px rgba(15,23,42,.08);font-weight:600}
.shift-hint{display:block;font-size:11px;color:var(--warn);margin-top:2px}
input.shift-warn{border-color:var(--warn);background:var(--warn-soft)}
.dropzone{border:1.5px dashed var(--border-strong);border-radius:var(--radius-card);padding:14px;text-align:center;background:var(--surface-muted);color:var(--muted);font-size:12px;margin:10px 0;transition:border-color .15s,background .15s}
.dropzone.dragover{border-color:var(--accent);background:var(--accent-soft);color:var(--accent-ink)}
@media(max-width:800px){.r3-frame{grid-template-columns:1fr}.r3-frame .r3-svg{position:static}}
.lang-toggle{background:rgba(255,255,255,.12);color:#fff;border:1px solid rgba(255,255,255,.35);padding:6px 12px;font-size:12px;font-weight:600}
.lang-toggle:hover{background:rgba(255,255,255,.22)}
input.file-input-hidden{position:absolute;opacity:0;inset:0;width:100%!important;height:100%;cursor:pointer;z-index:1}
.file-pick-wrap{display:inline-flex;align-items:center;gap:8px;vertical-align:middle;position:relative;cursor:pointer}
.file-pick-btn{display:inline-block;padding:4px 10px;border:1px solid #cbd5e1;border-radius:6px;background:#f8fafc;color:#1e293b;font-size:12.5px;font-weight:600;line-height:1.4;cursor:pointer;white-space:nowrap}
.file-pick-wrap:hover .file-pick-btn{background:#eef2ff;border-color:#93c5fd;color:#1d4ed8}
.file-pick-wrap:focus-within .file-pick-btn{outline:2px solid #3b82f6;outline-offset:1px}
.file-pick-name{font-size:12.5px;color:#64748b;max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
header{position:relative}header .lang-toggle{position:absolute;right:24px;top:12px}@media(max-width:680px){header .lang-toggle{position:static}}
</style></head><body>
<header><h1>Auto-ConfoNMR {{version}} 建项工作台</h1>
<p>本地建项 · 跨机便携打包 · 仅监听 127.0.0.1 · 不联网不上传 · 2D 编号与导出 3D SDF/PDB 一致</p><button type="button" id="langToggle" class="lang-toggle" data-lang="zh" aria-label="Switch language">EN / 中文</button></header>
<main>
<div id="toastRegion" class="toast-region" aria-live="polite" aria-atomic="true"></div>
<div class="tabs"><button id="tab1" class="on">① 建项工作台</button><button id="tab2">② 报告查看器</button></div>
<section id="pane1">
  <div class="studio-r3" id="setup">
    <div class="toolbar">
      <b>首次使用</b>
      <span class="hint">直接添加结构即可导出。这里不会探测环境或启动计算。</span>
      <button type="button" id="openSetup" aria-controls="setupChoices" aria-expanded="false">选择运行环境</button>
      <button type="button" class="ghost" id="skipSetup">跳过，继续建模</button>
    </div>
    <div id="setupChoices" hidden>
      <div class="toolbar">
        <label for="studioTarget">交付目标</label>
        <select id="studioTarget" style="width:auto">
          <option value="model">仅建模与导出</option>
          <option value="local">本机建项</option>
          <option value="pbs">PBS 集群</option>
        </select>
        <button type="button" class="ghost" id="rememberTarget">记住本页目标</button>
        <button type="button" class="ghost" id="clearTarget">清除目标偏好</button>
      </div>
      <p class="hint" id="setupHint"></p>
      <label class="chk">练习包只载入结构与配置<input type="file" id="practiceZip" accept=".zip" onchange="importStudioBundle(this,true)"></label>
    </div>
    <div id="practiceNotice" role="status"></div>
  </div>
  <nav id="studioProgress" class="workflow-progress" aria-label="建项进度"><ol>
    <li data-step="1" aria-current="step"><a href="#studioStep1"><span>01</span><b>结构输入</b></a></li>
    <li data-step="2"><a href="#studioStep2"><span>02</span><b>候选审阅</b></a></li>
    <li data-step="3"><a href="#studioStep3"><span>03</span><b>实验峰表</b></a></li>
    <li data-step="4"><a href="#studioStep4"><span>04</span><b>计算与建项</b></a></li>
  </ol></nav>
  <div class="portable-bar" aria-label="跨电脑便携恢复">
    <div><b>跨机便携工作流</b> · 用便携 <code>.zip</code> 恢复结构与实验数据，单独的 <code>studio_export.json</code> 仅载入建项配置
      <div class="hint">练习 ZIP 请从上方「选择运行环境」载入，以排除示例峰。</div></div>
    <label class="chk">导入配置/便携包：<input id="importExportFile" type="file" accept=".json,.zip,application/json,application/zip" onchange="importStudioBundle(this)"></label>
  </div>
  <h2 id="studioStep1">1 · 输入结构与识别手性中心和 E/Z 双键</h2>
  <div class="toolbar">
    <button class="ghost" type="button" onclick="fillExample()">填入三醇示例</button>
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
      <section class="studio-r3" aria-labelledby="chemHeading">
        <h3 id="chemHeading">分子化学特征与计算建议卡</h3>
        <div id="chemicalAdvice" class="hint" aria-live="polite">请先渲染主结构。</div>
        <div id="adviceActions" class="toolbar" hidden>
          <button class="ghost" type="button" onclick="applyBudgetAdvice()">采纳推荐构象档位</button>
          <button class="ghost" id="adviceCpcm" type="button" onclick="applySolvationRecommendation()">启用多氢键优化与分层选帧</button>
          <button class="ghost" id="adviceTask" type="button" onclick="applyTaskAdvice()">采用推荐任务</button>
        </div>
      </section>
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

  <h2 id="studioStep2">2 · 枚举非对映异构体与自定义补充候选</h2>
  <div class="toolbar">
    <button type="button" onclick="enumerate()">枚举勾选的中心、联动组和双键</button>
    <button class="ghost" type="button" onclick="addReferenceCandidate()">将主结构加入候选</button>
    <button class="ghost" type="button" onclick="toggleAllVariants(true)">全选候选</button>
    <button class="ghost" type="button" onclick="toggleAllVariants(false)">取消全选</button>
    <span class="hint" id="enuminfo">所有枚举候选采用同一 2D 朝向对照</span>
  </div>
  <p class="hint">粗张力差仅来自 RDKit ETKDGv3 单构象与 MMFF94s 力场粗优化（无参数时标为 UFF）；用于剔除 &gt;40 kcal/mol 高张力不可能体，非 DFT 自由能，不作构象权重。</p>
  <div id="variants" class="variants-grid"></div>
  <p id="mixedTopology" class="hint attention" role="status" hidden>已混入不同连接方式的区域/骨架异构体。请在下方对齐器核对各候选的模型原子号，确认后再导出 <code>assignments.csv</code>。</p>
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

  <section id="alignmentEditor" class="studio-r3" hidden>
    <h3>区域/骨架异构体原子编号对齐器</h3>
    <div class="toolbar"><label for="alignCandidate">自定义候选</label><select id="alignCandidate" onchange="renderAlignment()"></select>
      <button class="ghost" type="button" onclick="suggestAtomMap()">一键 MCS 自动预对齐</button></div>
    <p id="alignFeedback" class="inline-feedback" role="status"></p>
    <p class="hint">填候选的 1-based 模型原子号；甲基 3H 用分号分隔。MCS 只提供拓扑建议，不判定对称位点及 Ha/Hb 的立体对应。</p>
    <div class="r3-figures"><figure><figcaption>主结构</figcaption><div id="alignReferenceSvg" class="r3-svg"></div></figure>
      <figure><figcaption>当前候选</figcaption><div id="alignCandidateSvg" class="r3-svg"></div></figure></div>
    <div id="alignRows" class="r3-scroll"></div>
  </section>

  <h2 id="studioStep3">3 · 可视化核磁归属填表（可选）</h2>
  <div class="toolbar" style="justify-content:space-between">
    <div class="subtabs" role="tablist" aria-label="峰表录入方式">
      <button type="button" id="subtabGrid" class="on" onclick="switchStep3Tab('grid')">可视化归属填表</button>
      <button type="button" id="subtabImport" onclick="switchStep3Tab('import')">论文 SI 文本 / CSV 快捷导入</button>
    </div>
    <div class="toolbar" style="margin:0">
      <button id="originalBundle" class="ghost" type="button" hidden onclick="downloadBlob(state.originalBundle.name,state.originalBundle)">下载原始 ZIP</button>
      <button id="downloadExperiment" class="ghost" type="button" onclick="downloadCurrentCsv('experiment')">下载 experiment.csv</button>
      <button id="downloadAssignments" class="ghost" type="button" onclick="downloadCurrentCsv('assignments')">下载 assignments.csv</button>
    </div>
  </div>
  <p id="assignmentStatus" class="inline-feedback" role="status"></p>
  <div id="assignPaneGrid" class="studio-r3">
    <div class="toolbar" style="margin-top:0">
      <label for="assignmentMode">提交方式</label>
      <select id="assignmentMode" style="width:auto" onchange="updatePrepareSummary()"><option value="assigned">按当前结构归属（双 CSV）</option>
        <option value="unassigned">独立峰表（无归属 experiment.csv）</option>
        <option value="structure">仅结构（不含实验数据）</option></select>
      <span class="hint">仅提交填有 δ 的启用行；未锁定 CH₂ 默认走 <code>shift_rank</code>，有明确 J/NOESY 证据再勾 <code>ch2_lock</code>。</span>
    </div>
    <div class="r3-frame"><div id="assignmentSvg" class="r3-svg hint">请先渲染主结构。</div><div id="assignmentTables"></div></div>
    <p id="assignmentFeedback" class="inline-feedback" role="status"></p>
  </div>
  <div id="assignPaneImport" class="studio-r3" hidden>
    <textarea id="nmr" placeholder="直接粘贴论文 SI 段落，例如：&#10;13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9&#10;1H NMR (600 MHz, CDCl3) δ 7.21 (d, J = 8.0 Hz, 1H), 1.02 (s, 9H)"></textarea>
    <div class="toolbar">
      <button type="button" onclick="parseNmr()">解析文献 SI 峰表</button>
      <button class="ghost" type="button" onclick="backfillNmr(false)">按输入顺序回填</button>
      <button class="ghost" type="button" onclick="backfillNmr(true)">按 δ 降序回填</button>
      <button class="ghost" type="button" onclick="fillNmrExample()">查看示例峰表</button>
      <label class="chk">或上传峰表 CSV：<input id="nmrCsv" type="file" accept=".csv,text/csv" onchange="loadNmrCsv(this)"></label>
    </div>
    <div class="hint" id="demoPeaks" hidden>示例仅供阅读，不写入项目。<code>13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9</code></div>
    <p id="nmrSummary" class="hint" aria-live="polite">尚未解析核磁数据</p>
    <p id="csvFeedback" class="inline-feedback" role="status"></p>
    <div id="csvPreview" class="csv-preview" aria-live="polite"></div>
    <details><summary>展开解析明细与 CSV</summary><pre id="nmrout"></pre></details>
  </div>

  <h2 id="studioStep4">4 · 导出输入或直接建项</h2>
  <div class="task-panel">
    <div class="field">
      <label for="calibration">NMR 后处理标定档</label>
      <select id="calibration" aria-describedby="calibrationHint" onchange="updatePrepareSummary()">
        <option value="orca7_stx150_schemeC" selected>ORCA 7 · 碳氢位移与十类碳标定（默认）</option>

      </select>
      <p class="hint" id="calibrationHint" aria-live="polite">ORCA 7</p>
    </div>
    <label class="chk"><input id="polyolProfile" type="checkbox" onchange="if(this.checked)applySolvationRecommendation();else updatePrepareSummary()">多氢键分层选帧</label>
    <div id="polyolOptions" class="task-grid" hidden>
      <div class="field"><label for="hbondSlots">补充构象名额</label><input id="hbondSlots" type="number" min="0" step="1" placeholder="默认总数的 1/3" oninput="updatePrepareSummary()"></div>
      <div class="field"><label for="hbondSpWindow">单点能筛选窗（kcal/mol）</label><input id="hbondSpWindow" type="number" min="0.1" step="any" placeholder="3.5" oninput="updatePrepareSummary()"></div>
    </div>
    <div class="field"><label for="task_preset">任务组合</label>
      <select id="task_preset" onchange="onTaskPresetChange()">{{task_preset_options}}</select>
    </div>
    <details><summary>展开计算方法和附加模块</summary><div class="task-grid">
      <fieldset><legend>NMR 计算方法</legend>
        <label class="chk"><input id="nmr_NMR_fast" type="checkbox" onchange="onTaskDetailChange(this.id)">NMR_fast · PBE0/pcSseg-1</label>
        <label class="chk"><input id="nmr_NMR_acc" type="checkbox" onchange="onTaskDetailChange(this.id)">NMR_acc · PBE0/pcSseg-2</label>
        <label class="chk"><input id="nmr_NMR_ctrl" type="checkbox" onchange="onTaskDetailChange(this.id)">备用档 NMR_ctrl · revTPSS/pcSseg-1</label>
        <small>常规计算只需 fast 和 acc。备用档已标定，默认关闭。</small>

      </fieldset>
      <fieldset><legend>附加模块</legend>
        <input id="mod_ann_pra" type="checkbox" hidden disabled>
        <label class="chk"><input id="mod_coupling" type="checkbox" onchange="onTaskDetailChange(this.id)">J 耦合 JHH_fast · pcJ-1</label>
        <label class="chk"><input id="mod_ecd" type="checkbox" onchange="onTaskDetailChange(this.id)">TDDFT ECD</label>
        <label class="chk"><input id="mod_spectra" type="checkbox" onchange="onTaskDetailChange(this.id)">模拟核磁谱图</label>
        <label class="chk"><input id="mod_noe" type="checkbox" checked onchange="updateTaskControls()">NOE 空间距离辅助 · 零算力</label>
        <input id="mod_dp5" type="checkbox" hidden disabled>
      </fieldset>
      <fieldset class="field"><legend>构象权重与 ECD 档位</legend>
        <label for="conformer_weight">构象权重</label>
        <select id="conformer_weight" onchange="onTaskDetailChange(this.id)">
          <option value="free_energy">DFT 精修自由能</option>
          <option value="gfn2_energy">GFN2 电子能 · 纯快速构象</option>
        </select>
        <label for="ecd_tier" style="margin-top:9px">ECD 泛函</label>
        <select id="ecd_tier" onchange="onTaskDetailChange(this.id)">
          <option value="01,02" selected>M01 + M02 双泛函 / ma-def2-TZVP</option>
          <option value="01">M01 CAM-B3LYP / ma-def2-TZVP</option>
          <option value="02">M02 PBE0 / ma-def2-TZVP</option>
          <option value="01,02,03">M01 + M02 + M03 基组对照</option>
          <option value="03">M03 CAM-B3LYP / def2-SVPD</option>
        </select>
        <label for="ecd_states">全 TDDFT 激发态数</label>
        <input id="ecd_states" type="number" min="1" step="1" value="50" onchange="onTaskDetailChange(this.id)">
        <label for="ecd_solvent">ECD 实验溶剂（独立 SMD）</label>
        <select id="ecd_solvent" onchange="onTaskDetailChange(this.id)">
          <option value="methanol">甲醇</option><option value="acetonitrile">乙腈</option>
          <option value="chloroform">氯仿</option><option value="dmso">DMSO</option><option value="water">水</option>
        </select>
      </fieldset>
    </div></details>
    <p id="taskHint" class="hint" aria-live="polite"></p>
  </div>
  <div class="form-grid">
    <div class="field" style="grid-column:span 2"><label for="dir">新项目绝对路径</label><input id="dir" placeholder="例如 E:/work/nmr_project"></div>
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

      </select>
    </div>
    <div class="field"><label for="opt_solvation">优化/频率隐式溶剂</label>
      <select id="opt_solvation"><option value="none">none · 气相</option><option value="cpcm">CPCM · 跟随所选溶剂（ORCA）</option></select>
      <span id="optFeedback" class="inline-feedback" role="status"></span>
    </div>
    <div class="field"><label for="budget">构象搜索规模档位 <span class="hint">（决定搜索多少构象、保留多大能量范围）</span></label>
      <select id="budget" onchange="onBudgetChange()">
        <option value="ultra_rigid">ultra_rigid（极刚性/快筛，窗口 4.0，上限 6）</option>
        <option value="rigid" selected>rigid（常规刚性，窗口 5.0，上限 10）</option>
        <option value="flexible">flexible（常规柔性，窗口 5.0，上限 15）</option>
        <option value="very_flexible">very_flexible（高柔性/大环，窗口 6.0，上限 25）</option>
        <option value="custom">custom（自定义上限与窗口）</option>
      </select>
    </div>
    <details class="field advanced-controls" style="grid-column:1/-1"><summary>高级采样参数（常规任务可保持默认）</summary><div class="form-grid">
      <div class="field"><label for="cap">最大 DFT 构象数（留空按档位，0=不限）</label><input id="cap" type="number" min="0" placeholder="按档位默认 (10)"></div>
      <div class="field"><label for="gfn2_win">GFN2 能量窗 kcal/mol（留空按档位）</label><input id="gfn2_win" type="number" step="0.5" min="0.5" placeholder="按档位默认 (5.0)"></div>
      <div class="field"><label for="sampling_engine">构象采样引擎</label>
        <select id="sampling_engine"><option value="crest_gff_gfn2">crest_gff_gfn2（默认：自动分档 iMTD-GC）</option><option value="crest_gfn2_quick">crest_gfn2_quick（纯 GFN2 快筛备选）</option></select>
      </div>
      <div class="field"><label for="sampling_solvation">CREST 隐式溶剂</label>
        <select id="sampling_solvation"><option value="alpb">alpb（跟随核磁溶剂，默认）</option><option value="none">none（气相采样）</option></select>
      </div>
      <div class="field"><label for="openconf_enabled">OpenConf 补充构象</label>
        <select id="openconf_enabled"><option value="true">开启：用 OpenConf 额外生成 ≤50 个构象，合并进同一构象池补漏（默认）</option><option value="false">关闭：只用 CREST 采样</option></select>
      </div>
    </div></details>
    <div class="field"><label for="mode">执行模式</label>
      <select id="mode"><option value="export">导出候选与建项配置</option><option value="prepare">直接建项（旧版 PBS）</option></select>
    </div>
  </div>
  <div id="solvationRisk" class="risk-callout" role="status" hidden>
    <div><b>极性溶剂 / 多供氢基团风险</b><p id="solvationRiskText"></p></div>
    <button class="ghost" type="button" onclick="applySolvationRecommendation()">应用多氢键方案</button>
  </div>
  <div id="prepareSummary" class="prepare-summary" aria-live="polite">
    <div class="prepare-summary-head"><b>建项前摘要</b><span id="prepareStatus" class="badge">待选择候选</span></div>
    <div class="prepare-estimate"><span>预估计算量 · 候选数 × 构象上限</span><strong id="prepareEstimate" class="numeric-cell">—</strong></div>
    <div class="prepare-module-status" aria-label="光谱模块启用状态">
      <span id="prepareSpectraStatus" class="badge">模拟核磁谱图：未启用</span>
      <span id="prepareEcdStatus" class="badge">TDDFT ECD：未启用</span>
    </div>
    <p>选择候选与计算条件后，这里显示最终提交摘要。</p>
    <div id="targetSummary" role="status"></div>
  </div>
  <div class="toolbar">
    <section class="studio-r3" style="width:100%" aria-labelledby="methodsHeading">
      <h3 id="methodsHeading">本次计算方案预览 · Methods</h3>
      <ol id="methodsPlan"><li id="planSampling"></li><li id="planOpt"></li><li id="planNmr"></li>
        <li id="planExtras"></li><li id="planFiles"></li></ol>
      <p class="hint">PBS 作业全部完成后会自动生成诊断报告。补齐实验峰表或归属后，可手动更新。</p>
      <button class="ghost" type="button" onclick="copyClusterCommands()">一键复制迁移命令</button>
      <pre id="clusterCommands"></pre>
      <details><summary>已有项目 · 补算方法或更新报告</summary>
        <p>快速档项目可用 <code>bash 01_submit.sh --append-methods NMR_acc</code> 追加精确档。</p>
        <p>更新实验表后用 <code>bash 03_compare.sh</code> 重新比较。</p>

      </details>
    </section>
    <button id="exportZipBtn" type="button" onclick="exportPortableZip()">打包下载便携迁移包 (.zip · 跨电脑/集群直接用)</button>
    <button id="prepareBtn" class="ghost" type="button" onclick="prepare()">执行导出 / 建项（本地目录）</button>
    <span class="hint">若需迁移到集群或其他电脑，推荐直接下载便携 ZIP（内含 cluster_bootstrap.sh，无需手填路径）。</span>
  </div>
  <pre id="prepareout" role="status">（尚未执行）</pre>
</section>

<section id="pane2" style="display:none">
  <h2>报告查看器</h2>
  <div class="toolbar">
    <button type="button" onclick="loadDemoReport()">加载示例诊断报告（预览 2D 残差热图）</button>
    <span class="hint">可免等计算，直接交互体验红线预警、2D 误差热图与多范式投票</span>
  </div>
  <div id="reportDropzone" class="dropzone">将诊断报告拖放到此处，或选择文件 / 填写路径预览</div>
  <p class="hint" id="reportNotice" role="status" hidden>单个 HTML 的配套附件不可用。请打开完整离线目录或已登记报告。本页内嵌的导出功能仍可使用。</p>
  <div class="form-grid">
    <div class="field" style="grid-column:span 2"><label for="report">本地诊断报告.html 绝对路径</label><input id="report" placeholder="例如 D:/project/results/comparison_xxx/sample/诊断报告.html"></div>
  </div>
  <div class="toolbar">
    <button class="ghost" type="button" onclick="embedReport()">在下方内嵌预览</button>
    <button class="ghost" type="button" onclick="openReport()">在新标签页打开</button>
    <button class="ghost" id="reportFullscreen" type="button" onclick="toggleReportFullscreen()">全屏查看</button>
    <span class="hint">生成的 诊断报告.html 本身也是 100% 离线单文件，双击文件同样可打开</span>
  </div>
  <div class="field"><label for="reportFile">选择本机 HTML 文件预览</label>
    <input id="reportFile" type="file" accept=".html,text/html" onchange="previewLocalReport(this)"></div>
  <iframe id="reportFrame" sandbox="allow-scripts allow-downloads" referrerpolicy="no-referrer" allowfullscreen class="report-frame" style="display:none" title="诊断报告预览"></iframe>
</section>
</main>
<script>
var state={structure:'',structureVersion:0,inspectRequest:0,enumRequest:0,inspected:'',preparing:false,centers:[],picked:[],linkedGroups:[],pickedBonds:[],enumVariants:[],customVariants:[],experimentRows:null,csvRows:null,structureDescriptors:null};
var taskPresets={{task_presets}};
var nmrIds={{nmr_ids}};
var polarHbondSolvents=new Set({{polar_hbond_solvents}});
var budgetProfiles={{budget_profiles}};
var moduleIds=['ann_pra','coupling','ecd','spectra','noe','dp5'];
var clusterSteps={{cluster_steps}}, nmrMethodDetails={{nmr_method_details}};
state.assignmentRows=[];state.ch2Locks=new Map();state.alignmentVersion=0;state.assignmentInput='';
state.observations=[];state.gridSource=null;state.originalBundle=null;
state.sourceVersion=0;state.importVersion=0;state.importing=false;state.readingCsv=false;
state.pendingCandidates=new Set();
function el(id){return document.getElementById(id)}
var targetHints={
  model:'仅建模与导出。无需 WSL、计算程序或实验峰。',
  pbs:'PBS · 导出后待在集群建项。请在登录节点核对下方命令。',
  local:'下载 ZIP 后，在受信宿主打开的建项确认页选择站点、检查预算与计划。'
};
function selectTarget(target){
  el('studioTarget').value=Object.hasOwn(targetHints,target)?target:'model';
  el('mode').value='export';
  el('setupHint').textContent=targetHints[el('studioTarget').value];
}
function showSetup(open){
  el('setupChoices').hidden=!open;
  el('openSetup').setAttribute('aria-expanded',String(open));
}
el('openSetup').onclick=function(){showSetup(el('setupChoices').hidden)};
el('skipSetup').onclick=function(){showSetup(false);selectTarget('model');updatePrepareSummary();el('smiles').focus()};
el('studioTarget').onchange=function(){selectTarget(this.value);updatePrepareSummary()};
var targetKey='autoconfonmr_delivery';
el('rememberTarget').onclick=function(){
  try{localStorage.setItem(targetKey,el('studioTarget').value);showToast('已记住此浏览器的交付目标。','success')}
  catch(e){showToast('浏览器未允许保存偏好。','warning')}
};
el('clearTarget').onclick=function(){
  try{localStorage.removeItem(targetKey)}catch(e){showToast('浏览器未允许保存偏好。','warning')}
  selectTarget('model');updatePrepareSummary();
};
try{selectTarget(localStorage.getItem(targetKey))}catch(e){selectTarget('model')}
function post(url,body){return fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body)}).then(function(r){return r.json()})}
function friendlyError(e){
  var s=(e==null?'':String(e));
  if(/SMILES|parse|Sanitiz|valence|Kekuliz|explicit valence/i.test(s))return '结构式无法识别：请检查 SMILES 写法（价键、括号、电荷或芳香标记可能有误）。'+(s?'原始信息：'+s:'');
  if(/charge|电荷/i.test(s))return '电荷设置可能有误，请核对后再试。'+(s?'原始信息：'+s:'');
  if(/timeout|超时/i.test(s))return '请求超时，请稍后重试。';
  if(/not found|未找到|404/i.test(s))return '未找到对应的文件或接口。';
  if(/Host|Origin|403/i.test(s))return '当前页面来源未获允许，请通过本机服务地址访问。';
  return s||'操作失败，请稍后重试或检查输入。';
}
function structure(){return document.getElementById('smiles').value}
function allVariants(){return state.enumVariants.concat(state.customVariants)}
function selectedVariants(){return allVariants().filter(function(v){return v.selected!==false})}
function showToast(message,type){
  type=type||'error';var region=el('toastRegion'),toast=document.createElement('div');toast.className='toast '+type;toast.setAttribute('role',type==='error'?'alert':'status');
  toast.textContent=String(message||'操作失败');region.appendChild(toast);
  window.setTimeout(function(){toast.classList.add('leaving');window.setTimeout(function(){toast.remove()},250)},4500);
}
function showInline(id,message,type){var node=el(id);if(!node)return;node.textContent=message||'';node.className='inline-feedback'+(type?' '+type:'')}
function renderMethodsPlan(data){
  var d=state.structureDescriptors, config=taskChoices(), m=config.modules, chosen=selectedVariants();
  renderChemicalAdvice();
  var fast=m.conformer_weight==='gfn2_energy', solvent=el('solvent').value;
  var mode=el('mode').value;
  var assigned=data.assignment_rows.length>0;
  var filled=assigned?state.assignmentRows.filter(function(row){return row.enabled&&row.ppm.trim()}):[];
  var independent=!assigned&&data.experiment_rows.length>0;
  var budget=budgetProfiles[el('budget').value]||{gfn2_energy_window_kcal:5};
  var windowValue=el('gfn2_win').value||(el('polyolProfile')?.checked?5:budget.gfn2_energy_window_kcal);
  el('planSampling').textContent='构象采样：'+el('sampling_engine').value+' · '+(el('sampling_solvation').value==='alpb'?'ALPB('+solvent+')':'气相')+
    ' · GFN2 能量窗 '+windowValue+' kcal/mol · OpenConf '+(el('openconf_enabled').value==='true'?'开启（最多 50 个补充构象）':'关闭')+
    (el('polyolProfile')?.checked?' · 约 2/3 低能保底，其余按氢键拓扑和重原子 RMSD 补齐':'');
  var engine=el('opt_engine'),cap=currentConformerCeiling();
  var ceiling=Number.isNaN(cap)?'无效':cap===Infinity?'不限':String(cap), estimate=Number.isFinite(cap)?' = 最多 '+chosen.length*cap+' 个':'';
  el('planOpt').textContent=fast?'几何优化与频率：跳过 DFT；按 GFN2 电子能加权。':
    '几何优化与频率：'+engine.options[engine.selectedIndex].text+' · '+(el('opt_solvation').value==='cpcm'?'CPCM('+solvent+')':'气相')+
    ' · 单候选 DFT 上限 '+ceiling+'，估算 '+chosen.length+' × '+ceiling+estimate;
  if(!fast&&el('polyolProfile')?.checked){
    var slots=el('hbondSlots').value||Math.floor(cap/3), spCutoff=el('hbondSpWindow').value||'3.5';
    el('planOpt').textContent+=' · 补充名额 '+slots+' · 单点能超过 '+spCutoff+' kcal/mol 跳过频率和 NMR';
  }
  var nmr=config.nmr_methods.map(function(id){
    var details=nmrMethodDetails[id], model='ORCA7 CPCM('+solvent+')';
    var kind='DP4+ / STS C';
    return id+' '+details[0]+'/'+details[1]+' · '+model+' · '+kind;
  });
  el('planNmr').textContent='NMR 屏蔽张量：'+(nmr.length?'\\n'+nmr.join('\\n'):'未启用');
  var locks=[...new Set(filled.filter(function(row){return chosen.some(function(v){return isLocked(row,v)})}).map(function(row){return 'C'+row.parent}))];
  var extras=[m.coupling?'J：JHH_fast · pcJ-1':'J：关',m.noe?'NOE：空间距离辅助':'NOE：关',
    m.spectra?'模拟谱图：启用':'模拟谱图：关',m.ecd?'TDDFT ECD：'+m.ecd_methods.map(function(id){return {'01':'CAM-B3LYP/ma-def2-TZVP','02':'PBE0/ma-def2-TZVP','03':'CAM-B3LYP/def2-SVPD'}[id]||id}).join(' / ')+' · SMD('+(m.ecd_solvent||'methanol')+') / '+(m.ecd_states||50)+' 态':'TDDFT ECD：关',
    'CH₂：shift_rank；已锁定 '+(locks.join('、')||'无')];
  el('planExtras').textContent='附加谱学与后处理：\\n'+extras.join(' · ');
  var names=chosen.flatMap(function(v){var path='inputs/'+candidateId(v);return v.sdf_text?[path+'.pdb',path+'.sdf']:[path+'.pdb']});
  if(assigned||independent)names.push('experiment.csv');
  if(assigned)names.push('assignments.csv');
  if(mode==='export')names.push('studio_export.json');else names.push('job.json','project.ini','计算方案.md','01_submit.sh / 02_status.sh / 03_compare.sh / 04_collect.sh');
  if(assigned||independent)names.push('studio_cluster_steps.txt');
  var reportHint=m.base==='conformers'?'作业完成后自动生成构象诊断报告，可查看 3D 结构、相对能量和布居。':
    (assigned||independent?'作业完成后自动生成离线诊断报告。':'实验数据未齐时，诊断报告先展示已完成的计算结果。');
  el('planFiles').textContent='集群迁移文件：'+names.join('、')+'。 '+reportHint;
  var commands=clusterSteps[mode].slice();
  commands.push(...clusterSteps.submit);
  commands.push('bash 03_compare.sh'+(independent&&m.base==='nmr'?' --auto-assign':''));
  el('clusterCommands').textContent=el('clusterCommands').dataset.zhCmd=commands.join('\\n')+'\\n';
}
async function copyClusterCommands(){
  var box=el('clusterCommands');
  try{await navigator.clipboard.writeText(box.textContent);showToast('已复制集群迁移命令。','success')}
  catch(error){var range=document.createRange(),selection=window.getSelection();range.selectNodeContents(box);selection.removeAllRanges();selection.addRange(range);showToast('命令已选中，请按 Ctrl+C 复制。','warning')}
}
function currentConformerCeiling(){
  var field=el('cap'),raw=field.value.trim();
  if(field.validity&&field.validity.badInput)return NaN;
  if(raw!==''){
    var explicit=Number(raw);
    if(!/^[+-]?[0-9]+$/.test(raw)||!Number.isSafeInteger(explicit)||explicit<0)return NaN;
    return explicit===0?Infinity:explicit;
  }
  return el('polyolProfile')?.checked?15:(budgetProfiles[el('budget').value]||{max_conformers:10}).max_conformers;
}
function updateSolvationRisk(){
  var selected=selectedVariants(),descriptors=selected.length?selected.map(function(v){
    return (v.hbond_donors!==undefined||v.rotatable_bonds!==undefined)?v:state.structureDescriptors;
  }).filter(Boolean):(state.structureDescriptors?[state.structureDescriptors]:[]);
  // The generated project switches to the custom budget when either value is overridden.
  var flexibleProfile=['flexible','very_flexible'].includes(el('budget').value)&&
    !el('cap').value.trim()&&!el('gfn2_win').value.trim();
  var riskDescriptor=descriptors.find(function(d){
    return Number(d.hbond_donors)>=2&&(flexibleProfile||Number(d.rotatable_bonds)>0);
  });
  var solvent=el('solvent').value,cap=currentConformerCeiling(),gas=el('opt_solvation').value==='none';
  var atRisk=Boolean(riskDescriptor)&&polarHbondSolvents.has(solvent)&&(gas||(cap>0&&cap<25&&!el('polyolProfile')?.checked));
  el('solvationRisk').hidden=!atRisk;
  if(atRisk){
    var capLabel=cap===Infinity?'不限':Number.isNaN(cap)?'无效':cap;
    el('solvationRiskText').textContent='N/O 供体 '+riskDescriptor.hbond_donors+' · 可旋转键 '+riskDescriptor.rotatable_bonds+
      (flexibleProfile?' · 柔性档位':'')+'；'+solvent+' 为极性溶剂，当前优化溶剂 '+el('opt_solvation').value.toUpperCase()+
      '，构象上限 '+capLabel+'。可用 ORCA CPCM 和分层选帧覆盖不同氢键拓扑。';
  }
  return atRisk;
}
function applySolvationRecommendation(){
  el('polyolProfile').checked=true;
  el('opt_engine').value='orca_b97_3c';el('opt_solvation').value='cpcm';
  if(!el('cap').value||el('cap').value==='0'){el('budget').value='flexible';el('cap').value='15';onBudgetChange();}
  el('conformer_weight').value='free_energy';
  if(el('task_preset').value!=='conformers_only'){
    el('task_preset').value='custom';el('conformer_weight').value='free_energy';
    applyTaskPreset(taskPresets.standard_nmr);
    updateTaskControls();
  }
  updateSolvationRisk();updatePrepareSummary();showToast('已启用 CPCM 和多氢键分层选帧。请核对构象上限及 NMR 方法。','success');
}
function updateOptimizationFeedback(){
  var polyol=el('polyolProfile')?.checked;
  var invalid=!polyol && taskChoices().nmr_methods.length>0 && (el('opt_engine').value!=='orca_b97_3c'||el('opt_solvation').value!=='none');
  var field=el('opt_solvation');field.setAttribute('aria-invalid',invalid?'true':'false');
  field.disabled=Boolean(polyol);el('opt_engine').disabled=Boolean(polyol);
  showInline('optFeedback',polyol?'多氢键方案采用 B97-3c / CPCM，标定属于外推。':invalid?'核磁标定需气相 B97-3c 优化。':'屏蔽使用实际溶剂 CPCM。',invalid?'error':'');
  return !invalid;
}
function experimentPayload(chosen){
  if(state.importing||state.readingCsv||state.pendingCandidates.size)throw new Error('正在读取数据，请稍候');
  var mode=el('assignmentMode').value;
  var empty={experiment_rows:[],assignment_rows:[]};
  if(mode==='structure')return empty;
  // Validate imported bindings even when switching to independent peaks.
  var text=el('nmr').value.trim(), source=state.experimentRows;
  var newSource=Boolean(text&&!source)||(source&&source!==state.gridSource);
  var typed=(mode==='assigned'||state.observations.length||!source)?assignedPayload(chosen):empty;
  if(mode==='unassigned'){
    if(text&&!source)return empty; // buildPrepareBody parses the draft before submission.
    var reuseGrid=typed.experiment_rows.length&&!newSource;
    var peaks=reuseGrid?typed.experiment_rows:source||[];
    return {experiment_rows:peaks,assignment_rows:[]};
  }
  if((!typed.experiment_rows.length||newSource)&&(source||text)){
    throw new Error('请先回填归属表，或选择独立峰表模式提交解析结果。');
  }
  return typed;
}
function experimentPreview(chosen){
  try{return experimentPayload(chosen)}
  catch(error){return {error:error.message,experiment_rows:[],assignment_rows:[]}}
}
function updatePrepareSummary(){
  el('targetSummary').textContent=el('mode').value==='prepare'?
    '目录操作将按旧版 PBS 设置建项，不提交作业。':targetHints[el('studioTarget').value];
  var chosen=selectedVariants(),data=experimentPreview(chosen),rows=data.experiment_rows;
  var busy=state.preparing||Boolean(data.error);
  el('prepareBtn').disabled=el('exportZipBtn').disabled=busy;
  el('downloadExperiment').disabled=busy||!rows.length;
  el('downloadAssignments').disabled=busy||!chosen.length||!data.assignment_rows.length;
  var structureOnly=el('assignmentMode').value==='structure';
  showInline('assignmentStatus',data.error?data.error+'。请修正归属，或明确选择仅结构。':
    structureOnly?'仅导出结构，本次不包含实验数据。':'',data.error?'error':'');
  el('originalBundle').hidden=!state.originalBundle;
  renderMethodsPlan(data);
  var summary=['候选：'+(chosen.length?chosen.map(function(v){var d=(v.hbond_donors!==undefined||v.rotatable_bonds!==undefined)?v:(state.structureDescriptors||{});return v.id+'（HBD '+(d.hbond_donors||0)+' / 可旋转键 '+(d.rotatable_bonds||0)+'）'}).join('；'):'未选择'),
    '溶剂：'+el('solvent').value+' · 几何优化溶剂：'+el('opt_solvation').value.toUpperCase()+' · 引擎：'+el('opt_engine').value,
    '构象档位：'+el('budget').value+' · 构象上限：'+(el('cap').value||'按档位默认')+' · 采样：'+el('sampling_engine').value,
    '核磁峰表：'+rows.length+' 行 · 模式：'+el('mode').value];
  if(el('calibration')&&el('calibrationHint')){
    var sol=el('solvent').value;
    summary.push('ORCA 7 · STX150 / STS C');
    var proxy=({{v5solvents}})[sol];
    el('calibrationHint').textContent='CPCM '+sol+' · STS C '+proxy+' · DP4+ STX150 氯仿误差模型。跨溶剂项仅作探索。';


  }
  el('prepareSummary').querySelector('p').textContent=summary.join('\\n');
  var validOptimization=updateOptimizationFeedback(),atRisk=updateSolvationRisk();
  var polyol=el('polyolProfile')?.checked, cap=currentConformerCeiling();
  if(el('polyolOptions'))el('polyolOptions').hidden=!polyol;
  var slots=el('hbondSlots'),spCutoff=el('hbondSpWindow');
  var invalidPolyol=polyol&&(cap===Infinity||(slots?.value!==undefined&&slots.value!==''&&
    (!/^[0-9]+$/.test(slots.value)||Number(slots.value)>=cap))||(spCutoff?.value!==undefined&&spCutoff.value!==''&&
    (!Number.isFinite(Number(spCutoff.value))||Number(spCutoff.value)<=0)));
  var invalidCap=Number.isNaN(cap)||invalidPolyol;
  var stale=chosen.some(function(v){return !v.is_custom||v.is_reference})&&structure()!==state.structure;
  var status=el('prepareStatus'),estimate=el('prepareEstimate');
  var badges=state.preparing?['正在建项','']:!chosen.length?['待选择候选','']:
    stale?['需重新枚举','warn']:data.error?['需核对实验数据','warn']:!validOptimization||invalidCap?['需修正设置','warn']:
    atRisk?['有构象风险','warn']:['可执行预检','low'];
  status.textContent=badges[0];status.className='badge'+(badges[1]?' '+badges[1]:'');
  estimate.textContent=!chosen.length||invalidCap?'—':cap===Infinity?chosen.length+' × 不限':
    chosen.length+' × '+cap+' = 最多 '+(chosen.length*cap).toLocaleString('zh-CN')+' 个构象';
  updateStudioProgress(data);
}
function updateStudioProgress(data){
  var structural=Boolean(state.inspected&&state.inspected===structure()),hasCandidates=selectedVariants().length>0;
  var hasNmr=!data.error&&(el('assignmentMode').value==='structure'||!el('nmr').value.trim()||data.experiment_rows.length>0);
  var current=!structural?1:!hasCandidates?2:!hasNmr?3:4;
  document.querySelectorAll('#studioProgress li').forEach(function(item){var step=Number(item.dataset.step);
    item.classList.toggle('done',step<current);if(step===current)item.setAttribute('aria-current','step');else item.removeAttribute('aria-current');});
}
function fillExample(){
  document.getElementById('smiles').value='C[C@H](O)[C@H](O)[C@H](O)CC';
  inspect();
}
function fillNmrExample(){
  el('demoPeaks').hidden=!el('demoPeaks').hidden;
}
function loadMolFile(el){
  var f=el.files&&el.files[0];if(!f)return;
  readCandidates(async current=>{
    var text=await f.text();
    if(current()){document.getElementById('smiles').value=text;await inspect()}
  });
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
  if(clean.length<2){showToast('联动组至少需要 2 个有效手性中心编号');return}
  var used={};state.linkedGroups.forEach(function(g){g.forEach(function(x){used[x]=true})});
  for(var i=0;i<clean.length;i++){
    if(used[clean[i]]){showToast('原子 '+clean[i]+' 已在现有联动组中');return}
  }
  state.linkedGroups.push(clean);
  renderLinkedGroups();
}
function addBridgeheadGroup(){
  if(!state.centers.length){showToast('请先渲染并识别结构');return}
  var bh=state.centers.filter(function(c){return c.is_bridgehead}).map(function(c){return c.index});
  if(bh.length<2){showToast('当前分子不足 2 个桥头手性中心，可使用右侧自定义联动组');return}
  addGroupIndices(bh);
}
function addCustomGroup(){
  var raw=document.getElementById('groupInput').value.trim();
  if(!raw){showToast('请输入原子编号，如 7,8,9,13');return}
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
function makeNode(tag,text){
  var node=document.createElement(tag);if(text!==undefined)node.textContent=text;return node;
}
function renderChemicalAdvice(){
  var d=state.structureDescriptors, box=el('chemicalAdvice');
  el('adviceActions').hidden=!d;box.replaceChildren();
  if(!d){box.textContent='请先渲染主结构。';return}
  var solvent=el('solvent').value,strong=d.heavy_atoms_hala.some(function(a){return a.strong});
  var advice=structureAdvice(d,selectedVariants().length,solvent);
  el('adviceCpcm').hidden=!advice.polyol||el('polyolProfile').checked;
  el('adviceTask').textContent=advice.button;
  var lead=makeNode('div',advice.task+(advice.polyol?' 检测到多氢键柔性体系，建议启用 '+solvent+' CPCM + 多氢键分层选帧。':''));
  lead.className='pill-lead'+(advice.polyol?' warn':'');
  box.append(lead);
  var grid=makeNode('div');grid.className='pill-grid';
  function card(status,title,text){
    var item=makeNode('div');item.className='pill-card';
    var head=makeNode('div');head.className='pill-card-head';
    var strongEl=makeNode('strong',title);
    var tag=makeNode('span',status==='stop'?'需复核':status==='warn'?'注意':'常规');
    tag.className='badge '+status;head.append(strongEl,tag);
    var body=makeNode('div',text);item.append(head,body);grid.append(item);
  }
  card(advice.polyol?'warn':'low','N/O 供体',d.hbond_donors+' 个'+(advice.polyol?'（建议 CPCM）':''));
  card(d.has_macrocycle?'warn':'low','刚柔性 · 构象档位',d.rotatable_bonds+' 可旋转键 · '+d.ring_count+' 环(最大'+d.max_ring_size+'元)'+
    (d.has_bridgehead?' · 桥头':'')+(d.has_spiro?' · 螺环':'')+(d.has_macrocycle?' · 大环':'')+' · 推荐 '+d.recommended_budget);
  card(strong?'stop':d.heavy_atoms_hala.length?'warn':'low','HALA / 杂原子',d.heavy_atoms_hala.map(function(a){
    return a.element+a.atom+(a.strong?'(强HALA)':'');}).join('、')||'未见 Br/I/Cl/S/P/Si');
  card(d.exchangeable_hs.length?'warn':'low','可交换质子',d.exchangeable_hs.map(function(a){return a.kind+' H'+a.atom+'(C/杂'+a.parent+')';}).join('、')||'无 OH/NH/SH');
  card(d.ch2_sites.length?'warn':'low','CH₂ 位点（'+d.ch2_sites.length+'）',d.ch2_sites.map(function(s){
    return 'C'+s.carbon+'('+s.hs.join(';')+')'+(s.diastereotopic?'*':'');}).join('、')||'无 CH₂');
  if(d.stereocheck_domain){
    card(d.stereocheck_domain.in_domain?'low':'warn','StereoCheck 适用域',
      d.stereocheck_domain.label+' · '+d.stereocheck_domain.reason);
  }
  box.append(grid);
}
function structureAdvice(d,candidateCount,solvent){
  var polyol=d.hbond_donors>=2&&(d.rotatable_bonds>0||d.has_macrocycle||polarHbondSolvents.has(solvent));
  return {polyol:polyol,preset:'standard_nmr',button:'采用双档核磁方案',
    task:candidateCount>1?'双档分别比较 DP4+ 和 STS C。':'单候选仅评估绝对误差。'};




}
function applyTaskAdvice(preset){
  var d=state.structureDescriptors;
  if(!d)return;
  var advice=structureAdvice(d,selectedVariants().length,el('solvent').value);
  var chosen=preset||advice.preset;
  el('task_preset').value=chosen;
  applyTaskPreset(taskPresets[chosen]);
  updateTaskControls();
  showToast('已应用推荐任务，可在第 4 步核对。','success');
}
function applyBudgetAdvice(){
  if(!state.structureDescriptors)return;
  el('budget').value=state.structureDescriptors.recommended_budget;
  el('cap').value='';el('gfn2_win').value='';onBudgetChange();
}
function defaultAssignmentRows(d){
  var rows=[];
  (d?d.ch_table:[]).forEach(function(item){
    var c=item.orig,hs=item.hs,site=d.atom_sites[c],kind=['Cq','CH','CH2','CH3'][hs.length]||'CH'+hs.length;
    function add(key,nucleus,atoms,label,detail,exchangeable){
      rows.push({key:key,nucleus:nucleus,atoms:atoms,parent:c,label:label,detail:detail,
        signal:'',ppm:'',j_hz:'',exchangeable:!!exchangeable,enabled:!exchangeable});
    }
    if(item.symbol==='C'){
      add('C'+c,'C',[c],kind,site.hetero.join('、')||'—');
      if(hs.length===2){
        add('H'+c+'a','H',[hs[0]],'CH2 Ha','原子 H'+hs[0]);
        add('H'+c+'b','H',[hs[1]],'CH2 Hb','原子 H'+hs[1]);
      }else if(hs.length){
        add('H'+c,'H',hs,kind,hs.length===3?'3H 等价兼并 · 原子 '+hs.join(';'):'原子 H'+hs.join(';'));
      }
    }else{
      hs.forEach(function(h,idx){
        var exch=d.atom_sites[h].exchangeable;
        var base=exch||item.symbol+'H';
        var key=hs.length>1?(base+'-'+c+String.fromCharCode(97+idx)):(base+'-'+c);
        add(key,'H',[h],base,exch?'可交换质子（默认不纳入打分）· 原子 H'+h:'母原子 '+item.symbol+c+' · 原子 H'+h,exch);
      });
    }
  });
  return rows;
}
function setupAssignments(d){
  state.assignmentRows=defaultAssignmentRows(d);
  state.ch2Locks.clear();state.assignmentInput=d?state.inspected:'';state.alignmentVersion++;
  renderAssignments();syncAlignmentPicker();
}
function studioTable(headers){
  var table=makeNode('table');table.className='r3-table';
  var head=table.createTHead().insertRow();headers.forEach(function(label){var th=makeNode('th',label);th.scope='col';head.append(th)});
  table.createTBody();return table;
}
function markAtoms(box,atoms){
  box.querySelectorAll('.studio-atom').forEach(function(hit){hit.classList.toggle('active',atoms.includes(Number(hit.dataset.atom)))});
}
function switchStep3Tab(tab){
  var grid=tab!=='import';
  el('assignPaneGrid').hidden=!grid;el('assignPaneImport').hidden=grid;
  el('subtabGrid').classList.toggle('on',grid);el('subtabImport').classList.toggle('on',!grid);
}
function shiftSanityWarning(nucleus,raw){
  if(!raw||!raw.trim())return '';
  var v=Number(raw);if(!Number.isFinite(v))return '';
  if(nucleus==='C'){
    if(v<-10||v>250)return '超出常规 ¹³C 范围 (-10~250)';
    if(v>=0&&v<=12)return '数值偏低，确认未误填 ¹H 位移';
  }else{
    if(v<-2||v>18)return '超出常规 ¹H 范围 (-2~18)';
  }
  return '';
}
function jSanityWarning(raw){
  if(!raw||!raw.trim())return '';
  var tokens=raw.trim().split(/\\s+/);
  for(var i=0;i<tokens.length;i++){
    var v=Number(tokens[i]);
    if(!Number.isFinite(v)||v<=0||v>35)return '请用空格分隔正数(0–35 Hz)，如 9.5 6.6';
  }
  return '';
}
function isLocked(row,v){
  // Only the pair checkbox overrides per-candidate imports. A CH in the reference
  // can correspond to a locked CH2 hydrogen in another candidate.
  if((row.label==='CH2 Ha'||row.label==='CH2 Hb')&&state.ch2Locks.has(row.parent)){
    return state.ch2Locks.get(row.parent);
  }
  return Boolean(row.bindings?.get(v)?.locked);
}
function renderAssignments(){
  var box=el('assignmentTables'), figure=el('assignmentSvg');box.replaceChildren();
  figure.innerHTML=state.structureDescriptors?state.structureDescriptors.assignment_svg:'';
  if(!state.assignmentRows.length){if(!state.structureDescriptors)figure.textContent='请先渲染主结构。';return}
  ['C','H'].forEach(function(nucleus){
    box.append(makeNode('h4',nucleus==='C'?'¹³C 碳谱填表':'¹H 氢谱填表'));
    var wrap=makeNode('div'),cols=nucleus==='H'
      ?['模型信号','类型 / 编号或杂原子','文献信号名（可选）','δ (ppm)','J (Hz，空格分隔，可选)','选项']
      :['模型信号','类型 / 编号或杂原子','文献信号名（可选）','δ (ppm)','选项'];
    var table=studioTable(cols);
    wrap.className='r3-scroll';wrap.append(table);box.append(wrap);
    state.assignmentRows.filter(function(row){return row.nucleus===nucleus}).forEach(function(row){
      var tr=table.tBodies[0].insertRow();tr.dataset.site=row.key;tr.tabIndex=0;
      tr.insertCell().textContent=row.key;tr.insertCell().textContent=row.label+' · '+row.detail;
      function inputFor(key,type,label,placeholder){
        var td=tr.insertCell(),input=makeNode('input');input.type=type;input.setAttribute('aria-label',row.key+' '+label);
        if(placeholder)input.placeholder=placeholder;
        if(type==='number')input.step='any';input.value=row[key]||'';input.disabled=!row.enabled;
        var warnEl=(key==='ppm'||key==='j_hz')?makeNode('span'):null;
        if(warnEl)warnEl.className='shift-hint';
        function syncWarn(){
          if(!warnEl)return;
          var msg=row.enabled?(key==='ppm'?shiftSanityWarning(row.nucleus,input.value):jSanityWarning(input.value)):'';
          warnEl.textContent=msg;input.classList.toggle('shift-warn',Boolean(msg));
        }
        input.oninput=function(){row[key]=input.value;if(type==='number')row.badInput=input.validity.badInput;syncWarn();updatePrepareSummary()};
        td.append(input);if(warnEl){td.append(warnEl);syncWarn()}return input;
      }
      var signal=inputFor('signal','text','文献信号名'),ppm=inputFor('ppm','number','实测 δ');
      var jInput=nucleus==='H'?inputFor('j_hz','text','耦合常数 J (Hz)','如 9.5 6.6'):null;
      var cell=tr.insertCell();
      if(row.exchangeable||row.label==='CH2 Ha'){
        var check=makeNode('input'),label=makeNode('label');check.type='checkbox';label.className='chk';cell.append(label);
        if(row.exchangeable){
          check.checked=row.enabled;label.append(check,' 纳入');tr.classList.toggle('muted-row',!row.enabled);
          check.onchange=function(){row.enabled=check.checked;signal.disabled=ppm.disabled=!row.enabled;if(jInput)jInput.disabled=!row.enabled;tr.classList.toggle('muted-row',!row.enabled);updatePrepareSummary()};
        }else{
          var pair=state.assignmentRows.filter(function(r){return r.parent===row.parent&&r.nucleus==='H'});
          var locks=allVariants().flatMap(function(v){return pair.map(function(r){return isLocked(r,v)})});
          check.checked=state.ch2Locks.get(row.parent)??(locks.length>0&&locks.every(Boolean));
          check.indeterminate=!check.checked&&locks.some(Boolean);
          label.append(check,' ch2_lock（成对）');
          if(check.indeterminate)check.title='保留各候选原锁定状态，点击后统一设置';
          check.onchange=function(){state.ch2Locks.set(row.parent,check.checked);check.title='';updatePrepareSummary()};
        }
      }
      function highlight(){
        box.querySelectorAll('tr.active').forEach(function(other){other.classList.remove('active')});
        tr.classList.add('active');markAtoms(figure,row.nucleus==='H'?[row.parent]:row.atoms);
      }
      tr.addEventListener('focusin',highlight);tr.addEventListener('click',highlight);
    });
  });
  figure.onclick=function(event){
    var hit=event.target.closest('[data-atom]');if(!hit)return;
    var row=state.assignmentRows.find(function(row){return row.atoms.includes(Number(hit.dataset.atom))});
    var target=row&&Array.from(box.querySelectorAll('[data-site]')).find(function(tr){return tr.dataset.site===row.key});
    if(target){target.focus();target.scrollIntoView({block:'nearest'})}
  };
}
function candidateId(v){return v.is_custom?v.id:v.id+'_'+v.label.replace(/,/g,'_')}
function mapCandidates(){return state.customVariants.filter(function(v){return !v.is_reference})}
function syncAlignmentPicker(){
  var select=el('alignCandidate'), old=select.value;
  select.replaceChildren();mapCandidates().forEach(function(v,index){var opt=makeNode('option',v.id+(v.selected?'':'（未选）'));opt.value=index;select.append(opt)});
  if(Array.from(select.options).some(function(option){return option.value===old}))select.value=old;
  renderAlignment();
}
function alignedAtoms(row,v){
  if(!v.is_custom||v.is_reference)return row.atoms.slice();
  if(v.mappingVersion!==state.alignmentVersion)return [];
  var text=(v.atomMap||{})[row.key]||'';
  return /^[1-9][0-9]{0,5}(;[1-9][0-9]{0,5})*$/.test(text)?text.split(';').map(Number):[];
}
function mappingIssue(row,atoms,sites){
  if(atoms.length!==row.atoms.length||new Set(atoms).size!==atoms.length)return '数量不符或存在重复';
  if(atoms.some(function(id){return !sites[id]||sites[id].element!==row.nucleus}))return '编号越界或核种不符';
  if(row.nucleus==='H'){
    var h=sites[atoms[0]],c=sites[h.parent];
    if(Boolean(h.exchangeable)!==row.exchangeable)return '可交换质子与碳氢不能混配';
    if(row.label==='CH3'&&(!c||c.element!=='C'||c.hs.length!==3||atoms.some(function(id){return !c.hs.includes(id)})))return '甲基三氢须来自同一 CH3';
    if(row.label.startsWith('CH2')&&(!c||c.element!=='C'||c.hs.length!==2||atoms.some(function(id){return !c.hs.includes(id)})))return '须对应同一 CH2 的氢';
  }
  return '';
}
function alignmentIssues(v){
  var seen=new Map(),errors=new Map(),sites=v.atom_sites;
  state.assignmentRows.forEach(function(row){
    if(!v.atomMap[row.key])return;
    var atoms=alignedAtoms(row,v),problem=mappingIssue(row,atoms,sites);
    if(problem)errors.set(row.key,problem);
    atoms.forEach(function(atom){
      if(seen.has(atom)){errors.set(row.key,'编号被多个位点使用');errors.set(seen.get(atom),'编号被多个位点使用')}
      seen.set(atom,row.key);
    });
    if(row.label==='CH2 Hb'){
      var key='H'+row.parent+'a', pair=sites[Number(v.atomMap[key])],current=sites[atoms[0]];
      if(pair&&current&&current.parent!==pair.parent){errors.set(row.key,'Ha/Hb 须来自同一 CH2');errors.set(key,'Ha/Hb 须来自同一 CH2')}
    }
  });
  return errors;
}
function checkAlignment(v){
  var errors=alignmentIssues(v);
  el('alignRows').querySelectorAll('input').forEach(function(input){var issue=errors.get(input.dataset.site)||'';
    input.setCustomValidity(issue);input.setAttribute('aria-invalid',issue?'true':'false');input.title=issue});
  showInline('alignFeedback',errors.size?'对齐需修正：'+Array.from(errors).map(function(item){return item.join(' · ')}).join('；'):'已填编号通过检查；空白位点需在导出该信号前补齐。',errors.size?'error':'');
}
function renderAlignment(){
  var v=mapCandidates()[Number(el('alignCandidate').value)], box=el('alignRows');box.replaceChildren();
  el('alignmentEditor').hidden=!v||!state.assignmentRows.length||structure()!==state.assignmentInput;
  if(el('alignmentEditor').hidden)return;
  var ref=el('alignReferenceSvg'),candidate=el('alignCandidateSvg');
  ref.innerHTML=state.structureDescriptors.assignment_svg;candidate.innerHTML=v.assignment_svg;
  var table=studioTable(['主结构信号','主结构原子号','候选模型原子号']);box.append(table);
  if(!v.atomMap||v.mappingVersion!==state.alignmentVersion){v.atomMap={};v.mappingVersion=state.alignmentVersion}
  state.assignmentRows.forEach(function(row){
    var tr=table.tBodies[0].insertRow(),input=makeNode('input');
    tr.insertCell().textContent=row.key;tr.insertCell().textContent=row.atoms.join(';');tr.insertCell().append(input);
    input.dataset.site=row.key;input.value=v.atomMap[row.key]||'';input.placeholder=row.atoms.length>1?'例如 4;5;6':'1-based';
    input.setAttribute('aria-label',v.id+' '+row.key+' 的模型原子号');
    function highlight(){
      markAtoms(ref,row.nucleus==='H'?[row.parent]:row.atoms);
      var candAtoms=alignedAtoms(row,v).map(function(a){return (v.atom_sites&&v.atom_sites[a]&&v.atom_sites[a].parent)||a});
      markAtoms(candidate,candAtoms);
    }
    input.onfocus=highlight;input.oninput=function(){v.atomMap[row.key]=input.value.trim();highlight();checkAlignment(v);updatePrepareSummary()};
  });
  checkAlignment(v);
}
async function suggestAtomMap(){
  var v=mapCandidates()[Number(el('alignCandidate').value)],source=state.assignmentInput, version=state.alignmentVersion;
  if(!v||source!==structure())return;
  showInline('alignFeedback','正在匹配最大公共子结构…');
  try{
    var d=await post('/api/suggest-atom-map',{structure:source,candidate_structure:v.sdf_text,candidate_fmt:'sdf'});
    if(d.ok===false)throw new Error(d.error);
    if(version!==state.alignmentVersion||source!==structure()||v!==mapCandidates()[Number(el('alignCandidate').value)])return;
    var filled=0;
    state.assignmentRows.forEach(function(row){
      var map=row.nucleus==='C'?d.heavy_atom_map:d.hydrogen_map,atoms=row.atoms.map(function(atom){return map[atom]});
      if(!v.atomMap[row.key]&&!mappingIssue(row,atoms,v.atom_sites)){v.atomMap[row.key]=atoms.join(';');filled++}
    });
    renderAlignment();updatePrepareSummary();
    showToast((d.timed_out?'MCS 超时 · ':'')+'匹配 '+d.matched_atoms+'/'+d.reference_heavy_atoms+' 个重原子，新增 '+filled+' 处建议；请人工复核。','warning');
  }catch(error){showInline('alignFeedback',error.message,'error')}
}
async function backfillNmr(sorted){
  if(!state.assignmentRows.length||structure()!==state.assignmentInput){showToast('请先渲染当前主结构');return}
  var input=el('nmr').value,version=state.alignmentVersion;
  try{
    var peaks=input.trim()?await readNmr(input):(state.csvRows||[]);
    if(input!==el('nmr').value||version!==state.alignmentVersion||structure()!==state.assignmentInput)return;
    if(!peaks.length)throw new Error('请先粘贴 SI 文本或上传 experiment.csv');
    if(peaks===state.gridSource&&state.observations.some(function(obs){return obs.bindings})&&
       state.observations.every(function(obs){return !obs.row||state.assignmentRows.includes(obs.row)})){
      switchStep3Tab('grid');return;
    }
    var fresh=defaultAssignmentRows(state.structureDescriptors);
    fresh.forEach(function(row){
      var old=state.assignmentRows.find(function(item){return item.key===row.key});
      if(row.exchangeable&&old)row.enabled=old.enabled;
    });
    var pairs=['C','H'].map(function(nucleus){
      var rows=fresh.filter(function(row){return row.nucleus===nucleus&&row.enabled});
      var selected=peaks.filter(function(peak){return peak.nucleus===nucleus});
      if(selected.length>rows.length)throw new Error(nucleus+' 峰数超过可填位点；请核对重叠/可交换峰，或使用独立峰表模式');
      if(sorted)selected.sort(function(a,b){return Number(b.ppm)-Number(a.ppm)});
      return [rows,selected];
    });
    var bound=new Map();
    pairs.forEach(function(pair){pair[1].forEach(function(peak,i){
      var row=pair[0][i];bound.set(peak,row);
      row.signal=peak.signal;row.ppm=String(peak.ppm_text??peak.ppm);
      row.j_hz=(row.nucleus==='H'&&peak.j_hz)?String(peak.j_hz):'';row.badInput=false;
    })});
    state.assignmentRows=fresh;state.ch2Locks.clear();state.gridSource=peaks;
    state.observations=peaks.map(function(peak){return {peak:peak,row:bound.get(peak)}});
    state.alignmentVersion++;
    mapCandidates().forEach(function(v){
      var old=v.mappingVersion===version?v.atomMap||{}:{};
      v.atomMap={};
      bound.forEach(function(row){if(old[row.key])v.atomMap[row.key]=old[row.key]});
      v.mappingVersion=state.alignmentVersion;
    });
    el('assignmentMode').value='assigned';renderAssignments();syncAlignmentPicker();switchStep3Tab('grid');updatePrepareSummary();
    showInline('assignmentFeedback','已回填 '+peaks.length+' 条峰；仅作录入起点，请逐一核对归属。','success');
  }catch(error){showInline('assignmentFeedback',error.message,'error')}
}
function atomSetKey(atoms){
  return atoms.slice().sort(function(a,b){return a-b}).join(';');
}
function restoreAssignments(peaks,assignments,variants){
  // Bind observations in file order. Site rows are editable views of those bindings.
  var observations=new Map(peaks.map(function(peak){
    return [peak.signal,{peak:peak,bindings:new Map()}];
  }));
  var candidates=new Map(variants.map(function(v){return [v.id,v]}));
  assignments.forEach(function(a,index){
    var binding={atoms:a.atoms,index:index,locked:/^(true|1|yes|locked)$/i.test(a.ch2_lock||'')};
    observations.get(a.signal).bindings.set(candidates.get(a.candidate),binding);
  });
  state.observations=Array.from(observations.values());
  var reference=variants[0], sites=reference.atom_sites;
  var byAtoms=new Map(state.assignmentRows.map(function(row){return [atomSetKey(row.atoms),row]}));
  variants.slice(1).forEach(function(v){v.atomMap={};v.mappingVersion=state.alignmentVersion});
  state.observations.forEach(function(observation){
    var peak=observation.peak, binding=observation.bindings.get(reference);
    var atoms=binding.atoms.split(';').map(Number), key=atomSetKey(atoms), row=byAtoms.get(key);
    if(!row&&peak.nucleus==='H'&&atoms.length===2){
      var parent=sites[atoms[0]].parent, carbon=sites[parent];
      if(carbon&&carbon.element==='C'&&atomSetKey(carbon.hs)===key){
        // Replace the two free sites with ONE observation. Do not change its atom order.
        var first=byAtoms.get(String(atoms[0])), second=byAtoms.get(String(atoms[1]));
        row={...first,key:'H'+parent,label:'CH2',detail:'2H · '+binding.atoms};
        state.assignmentRows=state.assignmentRows.filter(function(r){return r!==first&&r!==second});
        state.assignmentRows.push(row);
      }
    }
    if(!row)return;
    row.atoms=atoms;
    row.signal=peak.signal;row.enabled=true;
    row.ppm=String(peak.ppm_text??peak.ppm);row.j_hz=String(peak.j_hz??'');
    row.bindings=observation.bindings;
    observation.row=row;
    variants.slice(1).forEach(function(v){
      v.atomMap[row.key]=observation.bindings.get(v).atoms;
    });
  });
  renderAssignments();renderAlignment();
}
function observationRows(){
  var bound=state.observations.map(function(obs){
    if(!obs.row||!state.assignmentRows.includes(obs.row)||!obs.row.enabled||!obs.row.ppm.trim()){
      throw new Error(obs.peak.signal+' 的归属未能完整回填');
    }
    return obs.row;
  });
  var used=new Set(bound);
  return bound.concat(state.assignmentRows.filter(function(row){
    return !used.has(row)&&row.enabled&&(row.ppm.trim()||row.badInput);
  }));
}
function assignedPayload(chosen){
  var rows=observationRows();
  if(!rows.length)return {experiment_rows:[],assignment_rows:[]};
  if(structure()!==state.assignmentInput)throw new Error('结构文本已修改，请重新渲染，不可导出旧归属');
  var usedSignals=new Set(),candidateIds=new Set(),assignments=[];
  var peaks=rows.map(function(row,index){
    var signal=row.signal.trim()||row.key;
    if(usedSignals.has(signal))throw new Error('重复文献信号名：'+signal);usedSignals.add(signal);
    if(row.badInput||!Number.isFinite(Number(row.ppm)))throw new Error(row.key+' 的 δ 不是有限数字');
    var peak={...state.observations[index]?.peak,signal:signal,nucleus:row.nucleus,ppm:row.ppm,ppm_text:row.ppm};
    delete peak.j_hz;
    if(row.nucleus==='H'&&row.j_hz&&row.j_hz.trim()){
      var jErr=jSanityWarning(row.j_hz);
      if(jErr)throw new Error(row.key+' 的 J：'+jErr);
      peak.j_hz=row.j_hz.trim().split(/\\s+/).join(' ');
    }
    return peak;
  });
  chosen.forEach(function(v){
    var cid=candidateId(v),sites=(v.is_custom&&!v.is_reference)?v.atom_sites:state.structureDescriptors.atom_sites;
    if(candidateIds.has(cid.toLowerCase()))throw new Error('候选 ID 重复：'+cid);
    candidateIds.add(cid.toLowerCase());
    if(v.is_custom&&!v.is_reference&&v.atomMap){
      var issues=alignmentIssues(v);
      if(issues.size)throw new Error(cid+' / '+Array.from(issues.entries())[0].join('：'));
    }
    var seen=new Set(),mapped=new Map();
    rows.forEach(function(row,index){
      var atoms=alignedAtoms(row,v),problem=mappingIssue(row,atoms,sites);
      if(problem||atoms.some(function(atom){return seen.has(atom)}))throw new Error(cid+' / '+row.key+'：'+(problem||'编号重复')+'，请检查候选对齐器');
      atoms.forEach(function(atom){seen.add(atom)});mapped.set(row.key,atoms);
      var site=sites[atoms[0]], locked=isLocked(row,v), carbon=sites[site.parent];
      if(locked&&(!carbon||carbon.element!=='C'||carbon.hs.length!==2||atoms.length!==1)){
        throw new Error(cid+' / '+row.key+'：锁定的氢须属于 CH2');
      }
      assignments.push({order:row.bindings?.get(v)?.index??Infinity,
        data:{candidate:cid,signal:peaks[index].signal,atoms:atoms.join(';'),
          hybridization:site.hybridization,carbon_type:site.carbon_type,heavy_atom:site.heavy_atom,ch2_lock:locked}});
    });
    rows.filter(function(row){return row.label==='CH2 Hb'}).forEach(function(row){
      var a=mapped.get('H'+row.parent+'a'),b=mapped.get(row.key);
      if(a&&sites[a[0]].parent!==sites[b[0]].parent)throw new Error(cid+' / C'+row.parent+'：Ha/Hb 须来自同一候选 CH2');
    });
  });
  // The assignment file can be interleaved independently of the peak table.
  assignments.sort(function(a,b){return a.order-b.order});
  return {experiment_rows:peaks,assignment_rows:assignments.map(function(a){return a.data})};
}
function applyInspection(input,d,sameStructure){
  state.structure=structure();state.centers=d.centers;
  state.structureDescriptors=d;
  if(!sameStructure){state.picked=[];state.linkedGroups=[];state.pickedBonds=[];}
  if(state.inspected!==input&&d.formal_charge!==undefined)el('charge').value=d.formal_charge;
  state.inspected=input;
  if(state.assignmentInput!==input)setupAssignments(d);
  document.getElementById('svgbox').innerHTML=d.svg;
  renderChTable(el('chbox'),d.ch_table);
  renderDoubleBonds(d.double_bonds);
  document.getElementById('info').className='hint';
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
  renderLinkedGroups();updatePrepareSummary();
}
function inspect(){
  var input=structure();
  var request=++state.inspectRequest;
  var sameStructure=(input===state.structure);
  if(!sameStructure){
    state.structure=input;state.structureVersion++;state.enumVariants=[];state.inspected='';
    state.structureDescriptors=null;setupAssignments(null);
    state.customVariants=state.customVariants.filter(function(v){return !v.is_reference});
    state.centers=[];state.picked=[];state.linkedGroups=[];state.pickedBonds=[];
    renderVariants();renderLinkedGroups();renderDoubleBonds([]);
  }
  var version=state.structureVersion;
  var showH=document.getElementById('showh').checked;
  var showCH=document.getElementById('showch').checked;
  return post('/api/inspect',{structure:input,show_h_numbers:showH,show_ch_notes:showCH}).then(function(d){
    if(request!==state.inspectRequest||version!==state.structureVersion||input!==structure())return;
    if(d.ok===false){showToast(friendlyError(d.error));showInline('info',friendlyError(d.error),'error');return}
    applyInspection(input,d,sameStructure);
  }).catch(function(error){
    if(request===state.inspectRequest){el('info').textContent='结构检查失败：'+error.message;showToast(friendlyError(error.message),'error')}
  });
}
function pickNonBridgehead(){
  if(!state.centers.length){showToast('请先渲染并识别结构');return}
  var grouped={};state.linkedGroups.forEach(function(g){g.forEach(function(idx){grouped[idx]=true})});
  state.picked=state.centers.filter(function(c){return !c.is_bridgehead&&!grouped[c.index]}).map(function(c){return c.index});
  syncCenterCards();
}
function updateMixedTopology(){
  var selected=selectedVariants();
  var main=selected.filter(function(v){return !v.is_custom||v.is_reference});
  el('mixedTopology').hidden=!main.length||!selected.some(function(v){
    return v.is_custom&&(v.formula!==main[0].formula||v.topology_smiles!==main[0].topology_smiles);
  });
}
function renderVariants(){
  syncAlignmentPicker();
  var box=document.getElementById('variants');box.innerHTML='';
  allVariants().forEach(function(v){
    if(v.selected===undefined)v.selected=!v.duplicate_of;
    var div=document.createElement('div');div.className='card'+(v.selected?' on':'');
    var badge=v.is_custom
      ?'<span class="badge custom">'+(v.is_reference?'主结构原样':'手工/区域异构体')+'</span>'
      :'<span class="badge'+(v.relative_kcal<0.05?' low':'')+'">'+(v.forcefield==='UFF'?'UFF':'MMFF94s')+' 粗张力差 '+v.relative_kcal.toFixed(2)+' kcal/mol</span>';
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
      updateTaskControls();updatePrepareSummary();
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
  updateTaskControls();updatePrepareSummary();
}
function enumerate(){
  if(!state.picked.length&&!state.linkedGroups.length&&!state.pickedBonds.length){
    showToast('请勾选存疑手性中心或 E/Z 双键，或添加联动翻转组');return
  }
  var version=state.structureVersion;
  if(structure()!==state.structure){showToast('请先检查新结构');return}
  var request=++state.enumRequest;
  post('/api/enumerate',{structure:state.structure,centers:state.picked,linked_groups:state.linkedGroups,
    double_bonds:state.pickedBonds}).then(function(d){
    if(request!==state.enumRequest||version!==state.structureVersion||structure()!==state.structure)return;
    if(d.ok===false){showToast(friendlyError(d.error));return}
    state.enumVariants=d.variants.map(function(v){v.selected=!v.duplicate_of;return v});
    renderVariants();
    var strained=(d.filtered_strained&&d.filtered_strained.length)?('；已过滤 '+d.filtered_strained.length+' 个高张力/不可能构型'):'';
    document.getElementById('enuminfo').innerText='生成 '+d.variants.length+' 个合理非对映异构体'+strained;
  }).catch(function(error){
    if(request===state.enumRequest)el('enuminfo').textContent='候选生成失败：'+error.message;
  });
}
async function addReferenceCandidate(){
  var source=structure(),version=state.structureVersion;
  if(!source||source!==state.inspected){showToast('请先渲染当前主结构');return}
  if(state.customVariants.some(function(v){return v.is_reference}))return;
  try{
    var id='reference',n=1;while(allVariants().some(function(v){return candidateId(v).toLowerCase()===id}))id='reference_'+(++n);
    var result=await post('/api/custom-candidate',{name:id,structure:source});
    if(result.ok===false)throw new Error(result.error);
    if(source!==structure()||version!==state.structureVersion||state.customVariants.some(function(v){return v.is_reference}))return;
    result.variant.is_reference=true;state.customVariants.unshift(result.variant);renderVariants();
  }catch(error){showToast(friendlyError(error.message),'error')}
}
// A full ZIP replacement starts a new set. Old reads cannot append candidates
// to that set, clear its fields, or re-enable export during another upload.
async function readCandidates(read){
  var pending=state.pendingCandidates, key={};
  pending.add(key);updatePrepareSummary();
  var current=()=>state.pendingCandidates===pending;
  try{await read(current)}
  catch(error){if(current())showToast(friendlyError(error.message),'error')}
  finally{pending.delete(key);if(current())updatePrepareSummary()}
}
function addCustomCandidate(){
  var name=document.getElementById('customName').value.trim()||('custom_'+(state.customVariants.length+1));
  var text=document.getElementById('customStruct').value;
  if(!text.trim()){showToast('请填写自定义结构的 SMILES 或 PDB/MOL 文本');return}
  readCandidates(async current=>{
    var d=await post('/api/custom-candidate',{name:name,structure:text});
    if(!current())return;
    if(d.ok===false){showToast(friendlyError(d.error));return}
    state.customVariants.push(d.variant);
    renderVariants();
    document.getElementById('customName').value='';
    document.getElementById('customStruct').value='';
  });
}
function uploadCustomFiles(el){
  var files=Array.prototype.slice.call(el.files||[]);
  if(!files.length)return;
  el.value='';
  readCandidates(async current=>{
    var batch=[];
    for(var file of files){
      var stem=file.name.replace(/\\.[^.]+$/,''), text=await file.text();
      if(!current())return;
      var d=await post('/api/custom-candidate',{name:stem,structure:text});
      if(!current())return;
      if(d.ok===false)throw new Error(file.name+'：'+d.error);
      batch.push(d.variant);
    }
    state.customVariants.push(...batch);renderVariants();
  });
}
function toggleAllVariants(flag){
  allVariants().forEach(function(v){v.selected=flag});
  renderVariants();
}
function parseCsvRows(text){
  var matrix=[],row=[],cell='',quoted=false;
  for(var i=0;i<text.length;i++){
    var ch=text[i];
    if(ch==='"'&&quoted&&text[i+1]==='"'){cell+='"';i++;continue}
    if(ch==='"'){quoted=!quoted;continue}
    if(ch===','&&!quoted){row.push(cell);cell='';continue}
    if((ch==='\\n'||ch==='\\r')&&!quoted){row.push(cell);matrix.push(row);row=[];cell='';if(ch==='\\r'&&text[i+1]==='\\n')i++;continue}
    cell+=ch;
  }
  if(cell.length||row.length){row.push(cell);matrix.push(row)}
  matrix=matrix.filter(function(line){return line.some(function(value){return value.trim()})});
  if(!matrix.length)throw new Error('CSV 文件为空');
  var headers=matrix[0].map(function(value){var header=value.trim().toLowerCase();return header.charCodeAt(0)===65279?header.slice(1):header});
  var signalCol=headers.indexOf('signal'),nucleusCol=headers.indexOf('nucleus'),ppmCol=headers.indexOf('ppm'),jCol=headers.indexOf('j_hz');
  if(signalCol<0||nucleusCol<0||ppmCol<0)throw new Error('CSV 必须包含 signal、nucleus、ppm 三列');
  var seen=new Set(),rows=[];
  matrix.slice(1).forEach(function(line,index){
    var signal=(line[signalCol]||'').trim(),nucleus=(line[nucleusCol]||'').trim().toUpperCase(),raw=(line[ppmCol]||'').trim();
    var jRaw=jCol>=0?(line[jCol]||'').trim():'';
    var ppm=Number(raw),key=signal;
    if(!signal||['C','H'].indexOf(nucleus)<0||!raw||!Number.isFinite(ppm))throw new Error('第 '+(index+2)+' 行需要有效信号名、C/H 核种和有限 ppm 数值');
    if(jRaw){var jErr=nucleus!=='H'?'仅 ¹H 信号支持填写 j_hz':jSanityWarning(jRaw);if(jErr)throw new Error('第 '+(index+2)+' 行 J 无效：'+jErr);}
    if(seen.has(key))throw new Error('信号编号重复：'+signal+' ('+nucleus+')');seen.add(key);
    var rec={signal:signal,nucleus:nucleus,ppm:raw};if(jRaw)rec.j_hz=jRaw.split(/\\s+/).join(' ');
    rows.push(rec);
  });
  if(!rows.length)throw new Error('CSV 中没有峰表数据行');return rows;
}
function renderCsvPreview(rows){
  var box=el('csvPreview');box.textContent='';if(!rows||!rows.length)return;
  var table=document.createElement('table'),thead=document.createElement('thead'),head=document.createElement('tr');
  var hasJ=rows.some(function(item){return item.j_hz});
  (hasJ?['信号名/归属号','核种','ppm','J (Hz)']:['信号名/归属号','核种','ppm']).forEach(function(label){var th=document.createElement('th');th.textContent=label;head.appendChild(th)});
  thead.appendChild(head);table.appendChild(thead);var body=document.createElement('tbody');
  rows.slice(0,250).forEach(function(item){var tr=document.createElement('tr');
    var values=[item.signal,item.nucleus,item.ppm_text??item.ppm];
    if(hasJ)values.push(item.j_hz||'');
    tr.setAttribute('data-no-i18n','1');
    values.forEach(function(value){var td=document.createElement('td');td.textContent=value;tr.appendChild(td)});
    body.appendChild(tr);
  });
  table.appendChild(body);box.appendChild(table);
  if(rows.length>250){var note=document.createElement('p');note.className='hint';note.textContent='预览前 250 行；提交仍包含 '+rows.length+' 行。';box.appendChild(note)}
}
async function loadNmrCsv(input){
  var file=input.files&&input.files[0];if(!file)return;
  var request=++state.sourceVersion;
  state.readingCsv=true;updatePrepareSummary();
  try{
    var rows=parseCsvRows(await file.text());
    if(request!==state.sourceVersion)return;
    state.csvRows=rows;state.experimentRows=rows;el('nmr').value='';
    renderCsvPreview(rows);showInline('csvFeedback','校验通过：'+rows.length+' 条峰表记录。','success');
    el('nmrSummary').textContent='CSV 峰表 '+rows.filter(function(row){return row.nucleus==='C'}).length+' 个 ¹³C · '+rows.filter(function(row){return row.nucleus==='H'}).length+' 个 ¹H';
    el('nmrout').textContent=experimentCsv(rows);
    showToast('CSV 峰表已载入并通过结构校验。','success');
  }catch(error){
    if(request===state.sourceVersion){showInline('csvFeedback',error.message,'error');showToast(error.message,'error')}
  }finally{
    if(request===state.sourceVersion){input.value='';state.readingCsv=false;updatePrepareSummary()}
  }
}
async function readNmr(text){
  var request=++state.sourceVersion;state.readingCsv=false;
  var out=el('nmrout');
  try{
    var d=await post('/api/parse-nmr',{text:text});
    if(request!==state.sourceVersion)throw new Error('核磁输入已变更');
    if(d.ok===false)throw new Error(d.error);
    var warnings=d.warnings||[];
    var heading=warnings.length?'解析提示\\n'+warnings.join('\\n')+'\\n\\n':'';
    out.classList.toggle('attention',warnings.length>0);
    el('nmrSummary').textContent='¹³C '+d.carbons+' 条 · ¹H '+d.protons+' 条'+(warnings.length?' · '+warnings.length+' 条提示':'');
    out.textContent=heading+'13C '+d.carbons+' 条 · 1H '+d.protons+' 条\\n\\n'+d.csv;
    state.experimentRows=d.rows;state.csvRows=null;renderCsvPreview([]);showInline('csvFeedback','文本峰表解析通过。','success');
    updatePrepareSummary();return d.rows;
  }catch(error){
    if(request!==state.sourceVersion)throw error;
    out.classList.add('attention');state.experimentRows=null;
    el('nmrSummary').textContent='解析失败：'+error.message;
    out.textContent='解析失败，请修正核磁文本\\n'+error.message;
    showInline('csvFeedback',friendlyError(error.message),'error');updatePrepareSummary();throw error;
  }
}
async function parseNmr(){
  try{await readNmr(el('nmr').value)}
  catch(error){showToast(friendlyError(error.message),'error')}
}
function taskChoices(){
  var methods=nmrIds.filter(function(id){return el('nmr_'+id).checked});
  var modules={base:methods.length?'nmr':'conformers',conformer_weight:el('conformer_weight').value,
    ecd_states:Number(el('ecd_states').value),ecd_solvent:el('ecd_solvent').value,ecd_methods:el('ecd_tier').value.split(',')};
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


    el('task_preset').value='custom';
  }
  updateTaskControls();
}
function updateTaskControls(){
  var dp5=el('mod_dp5');
  dp5.disabled=true;
  if(dp5.disabled)dp5.checked=false;
  var config=taskChoices(), modules=config.modules;
  var fast=modules.conformer_weight==='gfn2_energy';
  var components=[fast?'GFN2 快速构象':'DFT 构象精修'];
  var extraLabels={ann_pra:'ANN-PRA',coupling:'J 耦合',ecd:'ECD '+modules.ecd_methods.join('/'),
    spectra:'模拟核磁谱图',noe:'NOE 空间距离',dp5:'DP5'};
  nmrIds.map(function(id){return 'nmr_'+id}).concat(['mod_ann_pra','mod_coupling','mod_ecd'])
    .forEach(function(id){el(id).disabled=fast});
  el('ecd_states').disabled=el('ecd_solvent').disabled=el('ecd_tier').disabled=fast||!modules.ecd;
  el('mod_spectra').disabled=modules.base!=='nmr';
  if(el('mod_spectra').disabled)el('mod_spectra').checked=false;
  [['prepareSpectraStatus','模拟核磁谱图',modules.base==='nmr'&&modules.spectra],
   ['prepareEcdStatus','TDDFT ECD',!fast&&modules.ecd]].forEach(function(item){
    var badge=el(item[0]);
    badge.textContent=item[1]+'：'+(item[2]?'已启用':'未启用');
    badge.className='badge'+(item[2]?' low':'');
  });

  if(config.nmr_methods.length)components.push('NMR '+config.nmr_methods.join('/'));
  moduleIds.forEach(function(id){if(el('mod_'+id).checked)components.push(extraLabels[id])});
  var lines=['当前将运行 '+components.join(' · ')+
    '。已完成项目可在复用的底座支持下无损追加计算。'];
  if(config.nmr_methods.length)lines.push('每档屏蔽同时用于 DP4+ 和 STS C，分别报告。');




  if(config.task_preset==='conformers_only'&&!fast)lines.push('保留 DFT 精修时，可按需单独加选 J 或 ECD。');
  var count=selectedVariants().length;
  if(count===1)lines.push('单候选不进行相对排名。');
  if(count>=6)lines.push('可先用 NMR_fast 初筛，再追加 NMR_acc。');
  updatePrepareSummary();
  el('taskHint').textContent=lines.join('\\n');
}
function onBudgetChange(){
  var defaults=budgetProfiles[el('budget').value];
  var capEl=el('cap'), winEl=el('gfn2_win');
  if(defaults){
    capEl.placeholder='按档位默认 ('+defaults.max_conformers+')';
    winEl.placeholder='按档位默认 ('+defaults.gfn2_energy_window_kcal.toFixed(1)+')';
  }else{
    capEl.placeholder='请输入最大 DFT 构象数（0=不限）';
    winEl.placeholder='请输入 GFN2 窗口 (kcal/mol)';
    if(!capEl.value){capEl.focus();}
  }
  updatePrepareSummary();
}
function downloadTextFile(filename,text){
  downloadBlob(filename,new Blob([text],{type:'text/csv;charset=utf-8'}));
}
function downloadBlob(filename,blob){
  var link=document.createElement('a');
  link.href=URL.createObjectURL(blob);link.download=filename;link.click();
  setTimeout(function(){URL.revokeObjectURL(link.href)},1000);
}
function csvEscape(v){
  var s=String(v==null?'':v);
  return /[",\\r\\n]/.test(s)?'"'+s.replace(/"/g,'""')+'"':s;
}
function experimentCsv(rows){
  var hasJ=rows.some(function(r){return r.j_hz});
  var lines=[hasJ?'signal,nucleus,ppm,j_hz':'signal,nucleus,ppm'].concat(rows.map(function(r){
    var cells=[r.signal,r.nucleus,r.ppm_text??r.ppm];
    if(hasJ)cells.push(r.j_hz||'');
    return cells.map(csvEscape).join(',');
  }));
  return lines.join('\\n')+'\\n';
}
function downloadCurrentCsv(kind){
  try{
    var chosen=selectedVariants(), payload=experimentPayload(chosen);
    if(kind==='assignments'){
      if(!chosen.length)throw new Error('请先枚举或至少选中一个候选后再导出 assignments.csv');
      if(!payload.assignment_rows.length)throw new Error('请先在可视化填表中至少填写一条实测 δ');
      var head='candidate,signal,atoms,hybridization,carbon_type,heavy_atom,ch2_lock';
      var lines=[head].concat(payload.assignment_rows.map(function(r){
        return [r.candidate,r.signal,r.atoms,r.hybridization,r.carbon_type,r.heavy_atom,r.ch2_lock?'true':''].map(csvEscape).join(',');
      }));
      downloadTextFile('assignments.csv',lines.join('\\n')+'\\n');
      showToast('已导出 assignments.csv（'+payload.assignment_rows.length+' 行）。','success');
    }else{
      var rows=payload.experiment_rows;
      if(!rows.length)throw new Error('当前没有可导出的实验峰表记录');
      downloadTextFile('experiment.csv',experimentCsv(rows));
      showToast('已导出 experiment.csv（'+rows.length+' 条）。','success');
    }
  }catch(error){showToast(error.message,'error')}
}
async function buildPrepareBody(requireDir){
  if(state.pendingCandidates.size)throw new Error('正在读取数据，请稍候');
  var chosen=selectedVariants();
  if(!chosen.length)throw new Error('请先加入主结构、枚举异构体或添加自定义候选');
  if(chosen.some(function(v){return !v.is_custom||v.is_reference})&&structure()!==state.structure){
    throw new Error('结构文本已修改，请重新渲染并枚举候选后再导出或建项');
  }
  if(!updateOptimizationFeedback())throw new Error('当前优化器不支持 CPCM，请修正溶剂设置。');
  var candidates=chosen.map(function(v){return {id:candidateId(v),pdb_text:v.pdb_text,sdf_text:v.sdf_text}});
  var nmrText=el('nmr').value;
  if(el('assignmentMode').value==='unassigned'&&nmrText.trim()&&!state.experimentRows)await readNmr(nmrText);
  var typed=experimentPayload(chosen),rows=typed.experiment_rows;
  if(el('nmr').value!==nmrText)throw new Error('核磁文本已修改，请重新执行导出或建项');
  if(chosen.some(function(v){return !v.is_custom||v.is_reference})&&structure()!==state.structure){
    throw new Error('结构文本已修改，请重新渲染并枚举候选后再导出或建项');
  }
  var capRaw=document.getElementById('cap').value.trim(), winRaw=document.getElementById('gfn2_win').value.trim();
  var body={directory:requireDir?document.getElementById('dir').value:'',candidates:candidates,
    experiment_rows:rows,assignment_rows:typed.assignment_rows,
    solvent:document.getElementById('solvent').value,
    charge:document.getElementById('charge').value||'0',
    multiplicity:document.getElementById('multiplicity').value||'1',
    opt_engine:document.getElementById('opt_engine').value,
    opt_solvation:document.getElementById('opt_solvation').value,
    calibration:el('calibration')?.value||'orca7_stx150_schemeC',
    hbond_profile:el('polyolProfile')?.checked?'polyol':'off',
    budget_profile:document.getElementById('budget').value,
    sampling_engine:document.getElementById('sampling_engine').value,
    sampling_solvation:document.getElementById('sampling_solvation').value,
    openconf_enabled:document.getElementById('openconf_enabled').value==='true',
    mode:requireDir?document.getElementById('mode').value:'zip'};
  Object.assign(body,taskChoices());
  if(body.hbond_profile==='polyol'){
    if(el('hbondSlots').value!=='')body.hbond_reserve_slots=el('hbondSlots').value;
    if(el('hbondSpWindow').value!=='')body.sp_freq_window_kcal=el('hbondSpWindow').value;
  }
  if(capRaw!==''){body.cap=capRaw;}
  if(winRaw!==''){body.gfn2_energy_window_kcal=winRaw;}
  return body;
}
async function prepare(){
  if(state.preparing)return;
  var out=el('prepareout');updatePrepareSummary();
  state.preparing=true;el('prepareBtn').disabled=true;el('exportZipBtn').disabled=true;updatePrepareSummary();
  out.textContent='正在检查输入并生成项目文件…';
  try{
    var body=await buildPrepareBody(true);
    var result=await post('/api/prepare',body);
    if(result.ok===false)throw new Error(result.error);
    out.textContent='完成：'+result.directory+'\\n后续命令：'+result.command+'\\n\\n'+(result.inputs||[]).join('\\n');
    if(result.cluster_commands){
      out.textContent+='\\n\\n本次生成包的完整集群执行清单：\\n'+result.cluster_commands;
    }
    showToast('导出 / 建项配置已完成。','success');
  }catch(error){
    out.textContent='失败：'+error.message;showToast(friendlyError(error.message),'error');
  }finally{
    state.preparing=false;el('prepareBtn').disabled=false;el('exportZipBtn').disabled=false;updatePrepareSummary();
  }
}
async function exportPortableZip(){
  if(state.preparing)return;
  var out=el('prepareout');updatePrepareSummary();
  state.preparing=true;el('prepareBtn').disabled=true;el('exportZipBtn').disabled=true;updatePrepareSummary();
  out.textContent='正在打包跨机便携迁移包 (.zip)…';
  try{
    var body=await buildPrepareBody(false);
    var dirVal=el('dir').value.trim();
    if(dirVal)body.package_name=dirVal.split(/[\\\\/]+/).filter(Boolean).pop()||'';
    var resp=await fetch('/api/export-zip',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!resp.ok){
      var err=await resp.json().catch(function(){return {error:'打包失败'}});
      throw new Error(err.error||'打包失败');
    }
    var disp=resp.headers.get('Content-Disposition')||'', m=disp.match(/filename="([^"]+)"/);
    var fname=(m&&m[1])||'confonmr_portable.zip';
    downloadBlob(fname,await resp.blob());
    out.textContent='已生成跨机便携迁移包：'+fname+'\\n'+targetHints[el('studioTarget').value];
    showToast('已开始下载便携迁移包 '+fname,'success');
  }catch(error){
    out.textContent='打包失败：'+error.message;showToast(friendlyError(error.message),'error');
  }finally{
    state.preparing=false;el('prepareBtn').disabled=false;el('exportZipBtn').disabled=false;updatePrepareSummary();
  }
}
async function importStudioBundle(input,practice=false){
  var file=input.files&&input.files[0];if(!file)return;
  if(practice&&!/\\.zip$/i.test(file.name)){input.value='';showToast('请选择练习 ZIP。','warning');return}
  var request=++state.importVersion;
  state.importing=true;updatePrepareSummary();
  try{
    var body={};
    if(/\\.zip$/i.test(file.name)){
      var buf=await file.arrayBuffer(), bytes=new Uint8Array(buf), bin='';
      for(var i=0;i<bytes.length;i++)bin+=String.fromCharCode(bytes[i]);
      body.zip_base64=btoa(bin);
    }else{
      if(!confirm('仅载入建项配置？当前结构、峰表与归属将保持不变。完整恢复请选择 ZIP。'))return;
      body.config_only=true;
      body.json_text=await file.text();
    }
    var d=await post('/api/import-export',body);
    if(request!==state.importVersion)return;
    if(d.ok===false)throw new Error(d.error);
    var m=d.manifest||{};
    if(d.effective_methods.some(function(id){return !nmrIds.includes(id)}))throw new Error('Unknown V5 NMR method.');
    // Inspect first so an invalid reference cannot replace a working experiment.
    if(!d.config_only){
      var variants=d.candidates.map(function(c){return c.variant}), first=variants[0];
      var source=first.sdf_text||first.pdb_text||first.smiles;
      var inspection=await post('/api/inspect',{structure:source,show_h_numbers:el('showh').checked,show_ch_notes:el('showch').checked});
      if(request!==state.importVersion)return;
      if(inspection.ok===false)throw new Error(inspection.error);
    }
    if(m.solvent)el('solvent').value=m.solvent;
    if(m.charge!==undefined)el('charge').value=m.charge;
    if(m.multiplicity!==undefined)el('multiplicity').value=m.multiplicity;
    if(m.opt_engine)el('opt_engine').value=m.opt_engine;
    if(m.opt_solvation)el('opt_solvation').value=m.opt_solvation;
    if(m.budget_profile){el('budget').value=m.budget_profile;onBudgetChange();}
    el('cap').value=m.cap!=null?m.cap:'';
    el('gfn2_win').value=m.gfn2_energy_window_kcal!=null?m.gfn2_energy_window_kcal:'';
    if(m.sampling_engine)el('sampling_engine').value=m.sampling_engine;
    if(m.sampling_solvation)el('sampling_solvation').value=m.sampling_solvation;
    if(m.openconf_enabled!==undefined)el('openconf_enabled').value=String(Boolean(m.openconf_enabled));
    if(el('calibration'))el('calibration').value=m.calibration||'orca7_stx150_schemeC';
    if(el('polyolProfile'))el('polyolProfile').checked=m.hbond_profile==='polyol';
    if(el('hbondSlots'))el('hbondSlots').value=m.hbond_reserve_slots!=null?m.hbond_reserve_slots:'';
    if(el('hbondSpWindow'))el('hbondSpWindow').value=m.sp_freq_window_kcal!=null?m.sp_freq_window_kcal:'';
    if(m.task_preset&&taskPresets[m.task_preset]){
      el('task_preset').value=m.task_preset;applyTaskPreset(taskPresets[m.task_preset]);
    }else{el('task_preset').value='custom'}
    if(m.modules){
      nmrIds.forEach(function(id){el('nmr_'+id).checked=d.effective_methods.includes(id)});
      moduleIds.forEach(function(id){if(el('mod_'+id))el('mod_'+id).checked=Boolean(m.modules[id])});
      if(m.modules.conformer_weight)el('conformer_weight').value=m.modules.conformer_weight;
      if(m.modules.ecd_states)el('ecd_states').value=m.modules.ecd_states;
      if(m.modules.ecd_solvent)el('ecd_solvent').value=m.modules.ecd_solvent;
      if(m.modules.ecd_methods)el('ecd_tier').value=m.modules.ecd_methods.join(',');
    }
    updateTaskControls();
    if(d.config_only){
      updatePrepareSummary();
      showToast('已仅载入建项配置，未恢复结构、峰表或归属。','success');
      return;
    }
    state.sourceVersion++;state.structureVersion++;state.inspectRequest++;
    state.pendingCandidates=new Set();
    el('customName').value=el('customStruct').value=el('molfile').value='';
    state.readingCsv=false;state.gridSource=null;state.observations=[];
    state.originalBundle=practice?null:new File([buf],file.name,{type:'application/zip'});
    el('demoPeaks').hidden=true;
    state.enumVariants=[];state.customVariants=[];
    el('smiles').value=source;state.assignmentInput='';
    applyInspection(structure(),inspection,false);
    state.customVariants=variants.map(function(v,idx){v.selected=true;v.is_reference=idx===0;return v});
    el('charge').value=m.charge;renderVariants();
    el('assignmentMode').value='assigned';switchStep3Tab('grid');
    el('nmrout').textContent='';el('nmrCsv').value='';
    showInline('assignmentFeedback','');showInline('csvFeedback','');
    state.csvRows=null;state.experimentRows=null;el('nmr').value='';renderCsvPreview([]);
    el('nmrSummary').textContent='未提供实验峰';
    var expRows=(m.experiment&&m.experiment.rows)||[];
    el('practiceNotice').textContent=practice?'练习包已排除实验峰数 · '+expRows.length:'';
    if(practice)expRows=[];
    if(expRows.length){
      state.csvRows=expRows;state.experimentRows=expRows;renderCsvPreview(expRows);
      el('nmrSummary').textContent='已恢复 '+expRows.length+' 条实验峰'+(d.assignment_status==='pending'?'，待配对':'');
      if(d.assignment_rows.length){
        el('assignmentMode').value='assigned';
        state.gridSource=expRows;
        restoreAssignments(expRows,d.assignment_rows,variants);
      }else{
        el('assignmentMode').value='unassigned';
      }
    }
    updatePrepareSummary();
    state.importing=false;
    var result=experimentPreview(selectedVariants());
    if(!result.error)showToast('已从 '+(file.name||'导出包')+' 恢复建项配置。','success');
  }catch(error){
    if(request===state.importVersion)showToast('导入恢复失败：'+error.message,'error');
  }finally{
    if(request===state.importVersion){input.value='';state.importing=false;updatePrepareSummary()}
  }
}
function _reportUrl(){
  var path=document.getElementById('report').value.trim();
  if(!path){showToast('请填写诊断报告.html 的绝对路径');return null}
  return '/report?path='+encodeURIComponent(path);
}
function embedReport(){
  var url=_reportUrl();if(!url)return;
  el('reportNotice').hidden=true;
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src=url;f.style.display='block';
}
function openReport(){
  var url=_reportUrl();if(!url)return;
  window.open(url,'_blank','noopener');
}
function loadDemoReport(){
  el('reportNotice').hidden=true;
  var f=document.getElementById('reportFrame');f.removeAttribute('srcdoc');f.src='/demo-report';f.style.display='block';
}
function previewReportFileObject(file){
  if(!file)return;
  if(!/\\.html$/i.test(file.name)||file.size>32*1024*1024){showToast('请选择 32 MiB 以内的 HTML 文件');return}
  var reader=new FileReader();
  reader.onload=function(){
    var f=document.getElementById('reportFrame');
    el('reportNotice').hidden=false;
    f.removeAttribute('src');f.srcdoc={{report_prefix}}+reader.result;f.style.display='block';
    showToast('已载入离线报告：'+file.name,'success');
  };
  reader.onerror=function(){showToast('无法读取本机报告文件')};
  reader.readAsText(file,'UTF-8');
}
function previewLocalReport(input){
  previewReportFileObject(input.files&&input.files[0]);
}
var reportDrop=el('reportDropzone');
if(reportDrop){
  ['dragenter','dragover'].forEach(function(ev){reportDrop.addEventListener(ev,function(e){e.preventDefault();reportDrop.classList.add('dragover')})});
  ['dragleave','drop'].forEach(function(ev){reportDrop.addEventListener(ev,function(e){e.preventDefault();reportDrop.classList.remove('dragover')})});
  reportDrop.addEventListener('drop',function(e){
    var file=e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files[0];
    previewReportFileObject(file);
  });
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
function toggleReportFullscreen(){
  var frame=el('reportFrame');if(!frame.src&&!frame.srcdoc){showToast('请先加载或选择一份诊断报告。','warning');return}
  if(document.fullscreenElement===frame){document.exitFullscreen();return}
  if(frame.classList.contains('fullscreen-fallback')){frame.classList.remove('fullscreen-fallback');return}
  if(frame.requestFullscreen){frame.requestFullscreen().catch(function(){frame.classList.add('fullscreen-fallback')})}
  else frame.classList.add('fullscreen-fallback');
}
document.addEventListener('fullscreenchange',function(){el('reportFullscreen').textContent=document.fullscreenElement===el('reportFrame')?'退出全屏':'全屏查看'});
document.addEventListener('keydown',function(event){if(event.key==='Escape')el('reportFrame').classList.remove('fullscreen-fallback')});
window.addEventListener('message',function(event){
  var frame=el('reportFrame'),message=event.data||{};
  if(event.source!==frame.contentWindow||message.type!=='autoconfonmr-report-height')return;
  var height=Number(message.height);if(Number.isFinite(height))frame.style.height=Math.max(420,Math.min(60000,height+12))+'px';
});
['input','change'].forEach(function(eventName){document.querySelectorAll('#pane1 input,#pane1 select,#pane1 textarea').forEach(function(field){
  field.addEventListener(eventName,function(){
    if(field.id==='nmr'&&eventName==='input'){
      state.sourceVersion++;state.readingCsv=false;
      // A draft temporarily hides the last accepted CSV. Clearing it restores that source.
      state.experimentRows=field.value.trim()?null:state.csvRows;
      renderCsvPreview(state.experimentRows||[]);showInline('csvFeedback','');
    }
    updatePrepareSummary();
  });
})});
el('smiles').addEventListener('input',function(){renderAlignment();updatePrepareSummary()});
applyTaskPreset(taskPresets.custom);
updateTaskControls();updatePrepareSummary();
var STUDIO_ZH_EN={
  '首次使用':'Getting started',
  '直接添加结构即可导出。这里不会探测环境或启动计算。':'Add structures to export. No environment checks or calculations run here.',
  '选择运行环境':'Choose environment','跳过，继续建模':'Skip to modeling',
  '交付目标':'Destination','仅建模与导出':'Model and export','本机建项':'Local project','PBS 集群':'PBS cluster',
  '记住本页目标':'Remember destination','清除目标偏好':'Clear preference',
  '已记住此浏览器的交付目标。':'Destination saved in this browser.',
  '浏览器未允许保存偏好。':'Browser storage unavailable.',
  '仅建模与导出。无需 WSL、计算程序或实验峰。':'Model and export without WSL, calculation tools or experimental peaks.',
  'PBS · 导出后待在集群建项。请在登录节点核对下方命令。':'PBS · After export, review the commands below on the login node to create the project.',
  '下载 ZIP 后，在受信宿主打开的建项确认页选择站点、检查预算与计划。':'Download the ZIP. Choose a site and check the budget and plan in the project wizard opened by your trusted host.',
  '练习包只载入结构与配置':'Practice ZIP · structures and settings only',
  '练习 ZIP 请从上方「选择运行环境」载入，以排除示例峰。':'For practice ZIPs, use Choose environment above to exclude example peaks.',
  '目录操作将按旧版 PBS 设置建项，不提交作业。':'Directory creation uses legacy PBS settings. No jobs are submitted.',
  '正在读取数据，请稍候':'Reading inputs. Please wait.',
  '请选择练习 ZIP。':'Choose a practice ZIP.',
  '查看示例峰表':'View example peaks','示例仅供阅读，不写入项目。':'Read-only example, excluded from your project.',
  '将诊断报告拖放到此处，或选择文件 / 填写路径预览':'Drop the HTML report here, choose a file or enter its path.',
  '单个 HTML 的配套附件不可用。请打开完整离线目录或已登记报告。本页内嵌的导出功能仍可使用。':'Attachments are unavailable for a single HTML file. Open the full offline folder or a registered report. Embedded exports still work.',
  '备用档 NMR_ctrl · revTPSS/pcSseg-1':'Optional NMR_ctrl · revTPSS/pcSseg-1',
  '常规计算只需 fast 和 acc。备用档已标定，默认关闭。':'Use fast and acc for routine work. The calibrated control is off by default.',
  '① 建项工作台':'① Project Studio','② 报告查看器':'② Report Viewer',
  '结构输入':'Structure Input','候选审阅':'Candidates','实验峰表':'NMR Table','计算与建项':'Compute & Build',
  '跨机便携工作流':'Portable Workflow','导入配置/便携包：':'Import config / ZIP: ',
  '1 · 输入结构与识别手性中心和 E/Z 双键':'1 · Input Structure & Detect Stereocenters / E-Z Bonds',
  '填入三醇示例':'Load Triol Example','或加载本地结构文件：':'Or load local file: ',
  '图上标出 C/H 氢号':'Show C/H Labels','显示全部氢原子编号':'Show All H IDs',
  '渲染并识别立体位点':'Render & Detect Stereocenters','一键勾选非桥头中心':'Select Non-Bridgehead',
  '一键添加桥头联动组（整体同翻）':'Group Bridgehead Centers',
  '分子化学特征与计算建议卡':'Chemical Features & Protocol Advice',
  '请先渲染主结构。':'Render the primary structure first.',
  '采纳推荐构象档位':'Apply Budget Advice','启用多氢键优化与分层选帧':'Enable H-Bond Profile',
  '采用推荐任务':'Apply Task Advice','选用 DP5 单结构质检':'Use DP5 Single Check',
  '添加联动组':'Add Linked Group','（暂无联动组）':'(No linked groups)',
  '可立体翻转双键（E/Z 顺反异构）':'Flippable Double Bonds (E/Z)',
  '请先渲染结构':'Render structure first',
  '2 · 枚举非对映异构体与自定义补充候选':'2 · Enumerate Diastereomers & Custom Candidates',
  '枚举勾选的中心、联动组和双键':'Enumerate Selected Sites','将主结构加入候选':'Add Reference Structure',
  '全选候选':'Select All','取消全选':'Clear Selection',
  '区域/骨架异构体原子编号对齐器':'Regio/Scaffold Atom Alignment Editor',
  '自定义候选':'Custom Candidate','一键 MCS 自动预对齐':'Auto MCS Pre-align','主结构':'Reference','当前候选':'Candidate',
  '候选 ID':'Candidate ID','区域异构体 SMILES 或 3D PDB/MOL 文本':'Regioisomer SMILES or 3D PDB/MOL text',
  '添加自定义候选':'Add Custom Candidate','批量导入本地 3D/2D 结构文件：':'Batch import 3D/2D files: ',
  '3 · 可视化核磁归属填表（可选）':'3 · Visual NMR Assignment Table (Optional)',
  '可视化归属填表':'Visual Assignment Grid','论文 SI 文本 / CSV 快捷导入':'SI Text / CSV Import',
  '下载 experiment.csv':'Download experiment.csv','下载 assignments.csv':'Download assignments.csv',
  '提交方式':'Submission Mode','按当前结构归属（双 CSV）':'Assigned to structure (dual CSV)',
  '独立峰表（无归属 experiment.csv）':'Unassigned peak list (experiment.csv)',
  '仅结构（不含实验数据）':'Structure only (omit experimental data)',
  '仅导出结构，本次不包含实验数据。':'Export structures only. Experimental data will be omitted.',
  '下载原始 ZIP':'Download original ZIP','需核对实验数据':'Check experimental data',
  '保留各候选原锁定状态，点击后统一设置':'Mixed locks. Click to apply one setting to all candidates.',
  '未提供实验峰':'No experimental peaks',
  '解析文献 SI 峰表':'Parse SI Peak List','按输入顺序回填':'Fill in Input Order','按 δ 降序回填':'Fill by Descending δ',
  '填入示例峰表':'Load Example Peaks','或上传峰表 CSV：':'Or upload CSV: ','尚未解析核磁数据':'No NMR data parsed yet',
  '展开解析明细与 CSV':'Expand Parsed Details & CSV',
  '4 · 导出输入或直接建项':'4 · Export Inputs or Create Project',
  'NMR 后处理标定档':'NMR Postprocess Calibration Profile',
  '自标定 · B97-3c / STX150（默认）':'Self-calibrated · B97-3c / STX150 (Default)',
  '官方参数 · Official':'Official Parameters · Official',
  '多氢键分层选帧':'Stratified H-Bond Selection','补充构象名额':'Reserved H-Bond Slots',
  '单点能筛选窗（kcal/mol）':'SP Energy Window (kcal/mol)','任务组合':'Task Preset',
  '展开计算方法和附加模块':'Expand Methods & Modules','NMR 计算方法':'NMR Methods','附加模块':'Optional Modules',
  '构象权重与 ECD 档位':'Conformer Weight & ECD Tier','构象权重':'Conformer Weight',
  'DFT 精修自由能':'DFT Gibbs Free Energy','GFN2 电子能 · 纯快速构象':'GFN2 Electronic Energy · Fast Conformers',
  'ECD 泛函':'ECD Functionals','ECD 引擎':'ECD Engine','ECD 激发态数':'ECD Excited States',
  'ORCA 7（推荐 / 默认）':'ORCA 7 (Recommended / Default)','Gaussian（兼容模式）':'Gaussian (Legacy)',
  '01/02 推荐双泛函（ORCA: CAM-B3LYP + PBE0 / ma-def2-TZVP）':'01/02 Recommended (ORCA: CAM-B3LYP + PBE0 / ma-def2-TZVP)',
  '01 快速单泛函':'01 Single Functional','02 快速单泛函':'02 Single Functional','新项目绝对路径':'New Project Absolute Path','核磁溶剂':'NMR Solvent',
  '分子总电荷':'Total Charge','自旋多重度':'Spin Multiplicity','几何优化与频率':'Geometry Opt & Freq',
  '优化/频率隐式溶剂':'Opt/Freq Implicit Solvent','none · 气相':'none · Gas Phase',
  'CPCM · 跟随所选溶剂（ORCA）':'CPCM · Follow NMR Solvent (ORCA)',
  '高级采样参数（常规任务可保持默认）':'Advanced Sampling Controls',
  '最大 DFT 构象数（留空按档位，0=不限）':'Max DFT Conformers (blank=preset, 0=unlimited)',
  'GFN2 能量窗 kcal/mol（留空按档位）':'GFN2 Energy Window kcal/mol (blank=preset)',
  '构象采样引擎':'Conformer Sampling Engine','CREST 隐式溶剂':'CREST Implicit Solvent',
  'OpenConf 补充构象':'OpenConf Extra Conformers','执行模式':'Execution Mode',
  '导出候选与建项配置':'Export Candidates & Config','直接建项（旧版 PBS）':'Create project (legacy PBS)',
  '极性溶剂 / 多供氢基团风险':'Polar Solvent / Multi-H-Bond Donor Risk','应用多氢键方案':'Apply H-Bond Profile',
  '建项前摘要':'Pre-build Summary','待选择候选':'No Candidates Selected','可执行预检':'Ready for Preflight',
  '有构象风险':'Conformer Risk','需修正设置':'Fix Settings','需重新枚举':'Re-enumerate Needed','正在建项':'Building Project',
  '预估计算量 · 候选数 × 构象上限':'Estimated Load · Candidates × Cap',
  '本次计算方案预览 · Methods':'Calculation Plan Preview · Methods',
  '首次迁移 · 选择站点后端并检查环境':'First-Time Migration · Backend Setup & Doctor',
  '一键复制迁移命令':'Copy Migration Commands','已有项目 · 补算方法或更新报告':'Existing Project · Append Methods or Rebuild Report',
  '打包下载便携迁移包 (.zip · 跨机建项)':'Download Portable ZIP (Cross-Machine)',
  '执行导出 / 建项（本地目录）':'Export / Build Locally','（尚未执行）':'(Not executed yet)',
  '报告查看器':'Report Viewer','加载示例诊断报告（预览 2D 残差热图）':'Load Demo Report (2D Error Map)',
  '全屏查看':'Fullscreen','退出全屏':'Exit Fullscreen','未确认':'Unconfirmed',
  '本地建项 · 多调度器/本地 Linux 便携打包 · 仅监听 127.0.0.1 · 不联网不上传 · 2D 编号与导出 3D SDF/PDB 一致':'Local builder · Multi-scheduler / Local Linux portable bundle · 127.0.0.1 only · Offline · 2D labels match 3D SDF/PDB',
  'ANN-PRA 质检':'ANN-PRA Check','J 耦合 Bally–Rablen + DU4':'J Coupling Bally–Rablen + DU4','TDDFT ECD':'TDDFT ECD',
  '模拟核磁谱图':'Simulated NMR Spectra','NOE 空间距离辅助 · 零算力':'NOE Distances · Zero DFT Cost',
  'DP5 自动体检（方法 02 · 出报告前执行 · 不重算量化）':'DP5 Auto Check (Method 02 · Pre-report · No re-DFT)',
  '01 快速单泛函 PBE0':'01 Fast Single-Func PBE0','01/02/03 标准三泛函':'01/02/03 Standard Trio',
  '02 快速单泛函 CAM-B3LYP':'02 Fast Single-Func CAM-B3LYP',
  '02 mPW1PW91/6-311+G** · 高耗':'02 mPW1PW91/6-311+G** · Expensive',
  '04 气相 mPW1PW91/6-31G* · 联动 ANN-PRA':'04 Gas mPW1PW91/6-31G* · ANN-PRA',
  '7 元及以下小环中的双键不直接翻转。':'Double bonds in ≤7-membered rings are not flipped.',
  'ANN-PRA 单结构快速质检 · 04 气相':'ANN-PRA Single-Structure Check · 04 Gas',
  'CPCM 仅适用于 ORCA；Gaussian 路线需保持 none。':'CPCM applies to ORCA only; keep none for Gaussian.',
  'DP5 单结构质检 · 02 屏蔽':'DP5 Single-Structure Check · 02 Shieldings',
  '经济双范式初筛 · 01 DP4+ + 03 STS':'Economy Screen · 01 DP4+ + 03 STS',
  '精准主力 · 02 DP4+ + 03 STS + 04 ANN-PRA':'Standard Core · 02 DP4+ + 03 STS + 04 ANN-PRA',
  '全套常规核磁 · 01–04 + ANN-PRA + J + DP5':'Full Routine NMR · 01–04 + ANN-PRA + J + DP5',
  '全证据发表级 · 01–04 + ANN-PRA + J + DP5 + ECD':'Full Evidence · 01–04 + ANN-PRA + J + DP5 + ECD',
  '纯构象 / 专项谱 · 仅构象底座':'Conformers Only · Ensemble Base',
  '自定义 · 逐项勾选':'Custom · Pick Manually',
  'acetone (丙酮)':'acetone (Acetone)','acetonitrile (乙腈)':'acetonitrile (MeCN)',
  'benzene (苯)':'benzene (Benzene)','chloroform (氯仿)':'chloroform (Chloroform)',
  'dichloromethane (二氯甲烷)':'dichloromethane (DCM)','methanol (MeOH / 甲醇)':'methanol (MeOH)',
  'pyridine (吡啶)':'pyridine (Pyridine)','thf (THF / 四氢呋喃)':'thf (THF)','water (水)':'water (Water)',
  'alpb（跟随核磁溶剂，默认）':'alpb (Follow NMR solvent, default)','none（气相采样）':'none (Gas phase)',
  'crest_gff_gfn2（默认：自动分档 iMTD-GC）':'crest_gff_gfn2 (Default: auto-tiered iMTD-GC)',
  'crest_gfn2_quick（纯 GFN2 快筛备选）':'crest_gfn2_quick (Pure GFN2 fast option)',
  'ultra_rigid（极刚性/快筛，窗口 4.0，上限 6）':'ultra_rigid (Ultra-rigid/fast, win 4.0, cap 6)',
  'rigid（常规刚性，窗口 5.0，上限 10）':'rigid (Standard rigid, win 5.0, cap 10)',
  'flexible（常规柔性，窗口 5.0，上限 15）':'flexible (Standard flexible, win 5.0, cap 15)',
  'very_flexible（高柔性/大环，窗口 6.0，上限 25）':'very_flexible (Very flexible/macrocycle, win 6.0, cap 25)',
  'custom（自定义上限与窗口）':'custom (Custom cap & window)',
  '开启：用 OpenConf 额外生成 ≤50 个构象，合并进同一构象池补漏（默认）':'On: add ≤50 OpenConf conformers to pool (default)',
  '关闭：只用 CREST 采样':'Off: CREST sampling only',
  '按档位默认 (10)':'Preset default (10)','按档位默认 (5.0)':'Preset default (5.0)',
  '默认总数的 1/3':'Default 1/3 of cap','构象搜索规模档位':'Conformer Budget Preset',
  '（决定搜索多少构象、保留多大能量范围）':' (controls conformer count and energy window)',
  '建项进度':'Build Progress','跨电脑便携恢复':'Portable Cross-Machine Restore',
  '· 可在任意电脑恢复上次导出的':'· Restore your last exported',
  '或便携':'or portable','继续编辑':'to continue editing on any PC',
  '峰表录入方式':'Peak Input Mode','光谱模块启用状态':'Spectra Module Status',
  '渲染后显示带编号的 2D 结构，蓝色光晕标出手性中心':'Renders numbered 2D structure with blue halos on stereocenters',
  '勾选独立存疑中心；桥头/稠环碳请通过下方联动组整体同步翻转：':'Check independent stereocenters; link bridgehead/fused carbons below:',
  '联动翻转组（桥头或环连接碳绑定同步正反翻转）':'Linked Flip Groups (sync bridgehead/ring carbons)',
  '输入原子编号，如 7,8,9,13':'Enter atom IDs, e.g. 7,8,9,13',
  '所有枚举候选采用同一 2D 朝向对照':'All enumerated candidates share one 2D orientation',
  '粗张力差仅来自 RDKit ETKDGv3 单构象与 MMFF94s 力场粗优化（无参数时标为 UFF）；用于剔除 >40 kcal/mol 高张力不可能体，非 DFT 自由能，不作构象权重。':'Rough strain comes from single-conformer RDKit ETKDGv3 + MMFF94s (or UFF) optimization to prune >40 kcal/mol implausible geometries; not DFT free energies.',
  '已混入不同连接方式的区域/骨架异构体。请在下方对齐器核对各候选的模型原子号，确认后再导出':'Mixed regio/scaffold isomers detected. Verify model atom IDs below before exporting',
  '补充自定义候选（区域选择性异构体 / 骨架异构体 / 直接提交外部 3D PDB·SDF·MOL 文件）':'Add custom candidates (regioisomers / scaffold isomers / external 3D PDB·SDF·MOL)',
  '例如 regio_B':'e.g. regio_B','粘贴 SMILES 或 PDB/MOL 文本':'Paste SMILES or PDB/MOL text',
  '粘贴 SMILES，或粘贴 MOL/SDF/PDB 结构文本':'Paste SMILES or MOL/SDF/PDB structure text',
  '例如 E:/work/nmr_project':'e.g. E:/work/nmr_project',
  '例如 E:/AI/project/results/comparison_xxx/sample/诊断报告.html':'e.g. E:/AI/project/results/comparison_xxx/sample/report.html',
  '填候选的 1-based 模型原子号；甲基 3H 用分号分隔。MCS 只提供拓扑建议，不判定对称位点及 Ha/Hb 的立体对应。':'Enter 1-based candidate atom IDs (semicolon-separate methyl 3H). MCS suggests topology only—not symmetry or Ha/Hb stereochemistry.',
  '仅提交填有 δ 的启用行；未锁定 CH₂ 默认走':'Submits enabled rows with δ only; unlocked CH₂ uses',
  '，有明确 J/NOESY 证据再勾':'by default; check only with J/NOESY proof',
  '直接粘贴论文 SI 段落，例如：\\n13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9\\n1H NMR (600 MHz, CDCl3) δ 7.21 (d, J = 8.0 Hz, 1H), 1.02 (s, 9H)':'Paste paper SI NMR text, e.g.:\\n13C NMR (150 MHz, CDCl3) δ 142.1, 125.6, 84.3, 72.1, 25.9\\n1H NMR (600 MHz, CDCl3) δ 7.21 (d, J = 8.0 Hz, 1H), 1.02 (s, 9H)',
  '适用于方法 01、02、04 的 DP4+ 和方法 04 的 ANN-PRA 参考。切换无需重算构象。':'Applies to DP4+ (01/02/04) and ANN-PRA (04) reference. Switching requires no conformer re-run.',
  '选择候选与计算条件后，这里显示最终提交摘要。':'Final submission summary appears here once candidates and options are selected.',
  '作业全部完成后会自动生成诊断报告。补齐实验峰表或归属后，可手动更新。':'Diagnostic report is generated automatically after all jobs finish; update manually once NMR inputs are complete.',
  '当前 Studio 安装的站点后端：':'Configured backend for this Studio install: ',
  '。仅显示配置声明，不查询队列；跨机以目标站点配置为准，已有项目继续使用其冻结配置。':'. Shows declared config only (no queue query); target machine config governs execution, and existing projects keep frozen configs.',
  '在目标机的 Auto-ConfoNMR 程序目录操作：Slurm 使用':'On the target Auto-ConfoNMR directory: for Slurm use',
  '，PBS 使用':'and for PBS use',
  '作为':'as',
  '的模板；已有有效配置无需替换。':'template; no need to replace a valid config.',
  '首次配置纯 Linux（含 WSL2 或 Linux 容器）可手动运行':'For first-time local Linux (incl. WSL2/container), run',
  '生成候选配置，或参考':'to generate a candidate config, or copy from',
  '手工填写。初始化写入':'manually. Writes to',
  '，默认不覆盖；使用前请核对软件和资源路径。':', no overwrite by default; verify software & resource paths before use.',
  '在目标机手动运行':'On target host, run',
  '确认后端，运行':'to check backend, then run',
  '检查环境（会加载受信任的站点环境脚本，不提交作业、不改项目）。Studio 不执行这些命令。把报告交给 AI 排错前请核查敏感信息；参见':'to inspect environment (loads trusted site env scripts; no jobs submitted). Studio never executes these commands. Scrub secrets before sharing; see',
  '进入已有项目目录。构象和 01 已算好时，':'Inside an existing project with conformers & 01 done,',
  '会保留 01 并提交缺少的 02。需要同时启用 DP5 时加':'keeps 01 and submits missing 02; add DP5 with',
  '方法已算完、只更新实验数据或报告时，运行':'To refresh experimental data or reports without re-running DFT, run',
  '。已算 02 时可用':'or temporarily enable DP5 with',
  '临时启用 DP5 后处理。':'for postprocessing.',
  '旧项目如无追加命令，可在':'For legacy projects without append flags, in',
  '的':'section',
  '保留原方法并添加 02，例如':'keep existing methods and add 02, e.g.',
  '，再运行原项目的':'then re-run',
  '跨机可下载便携 ZIP。先配置目标站点，再使用包内':'Download portable ZIP for cross-machine use. Configure target site, then run',
  '建项。':'to build.',
  '可免等计算，直接交互体验红线预警、2D 误差热图与多范式投票':'Preview red-line alerts, 2D error maps, and multi-paradigm voting instantly',
  '诊断报告预览':'Diagnostic Report Preview',
  '将任意电脑拷来的':'Drop any offline',
  '拖放到此处，或从下方选择文件 / 填写路径预览':'here, or choose a file / enter path below',
  '选择本机 HTML 文件预览':'Choose local HTML file to preview',
  '本地诊断报告.html 绝对路径':'Absolute path to local diagnostic report HTML',
  '在下方内嵌预览':'Preview Inline','在新标签页打开':'Open in New Tab',
  '生成的 诊断报告.html 本身也是 100% 离线单文件，双击文件同样可打开':'Generated diagnostic reports are 100% offline single files and can be opened directly anywhere',
  '适用 B97-3c 优化。更新方法 01、02、04 的 DP4+ 和 04 的 ANN-PRA 自动参考。不改变 DP5 模型，切换无需重算构象。':'Recommended for B97-3c optimization. Updates DP4+ (01/02/04) and ANN-PRA (04) reference. Leaves DP5 unchanged; no conformer re-run needed.',
  '当前优化方法与自标定条件不同，请留意外推风险。更新方法 01、02、04 的 DP4+ 和 04 的 ANN-PRA 自动参考。不改变 DP5 模型，切换无需重算构象。':'Optimization engine differs from calibration set—mind extrapolation risk. Updates DP4+ (01/02/04) and ANN-PRA (04) reference. Leaves DP5 unchanged.',
  '使用官方位移参数与原有 ANN-PRA 参考规则。不改变 DP5 模型，切换无需重算构象。':'Uses official shift parameters and default ANN-PRA reference rules. Leaves DP5 unchanged; no conformer re-run needed.',
  '未知或无效的标定档，请重新选择。':'Unknown or invalid calibration profile; please re-select.',
  'C ↔ H 原子标号对照（与导出 PDB 一致）':'C ↔ H Atom Numbering Reference (matches exported PDB)',
  '* 甲基 3H 等价兼并，仅列 1 个代表氢标号；亚甲基均列双氢；蓝色框为手性中心':'* Methyl 3H merged (1 representative H shown); both CH₂ protons shown; blue = stereocenter',
  'N/O 供体':'N/O Donors','刚柔性 · 构象档位':'Flexibility · Budget Preset',
  'HALA / 杂原子':'HALA / Heteroatoms','可交换质子':'Exchangeable H','DP5 适用性':'DP5 Applicability',
  '注意':'Caution','常规':'Normal','风险':'Risk',
  '未见 Br/I/Cl/S/P/Si':'No Br/I/Cl/S/P/Si detected',
  '采用 ANN-PRA 快速质检':'Use ANN-PRA Fast QC',
  '链上':'Acyclic','环内':'Ring','桥头':'Bridgehead',
  '勾选为存疑中心':'Mark as uncertain center',
  '当前结构无可翻转双键':'No flippable E/Z double bonds detected',
  '¹³C 碳谱填表':'¹³C NMR Table','¹H 氢谱填表':'¹H NMR Table',
  '模型信号':'Model Signal','类型 / 编号或杂原子':'Type / Atom ID or Heteroatom',
  '文献信号名（可选）':'Lit. Signal Name (optional)','选项':'Options',
  '纳入':'Include','ch2_lock（成对）':'ch2_lock (paired)',
  '选择文件':'Choose File','未选择任何文件':'No file chosen',
  '# 在目标站点的 Auto-ConfoNMR 程序目录分步执行；已有站点配置请保留。':'# Run step by step in the target Auto-ConfoNMR directory; keep any existing site config.',
  '# 配置 Slurm 或 PBS 时，参阅相应模板 config/cluster.slurm.example.json 或 config/cluster.example.json。':'# For Slurm or PBS, refer to config/cluster.slurm.example.json or config/cluster.example.json.',
  '# 仅首次配置纯 Linux 时手动执行：python cluster_config.py init-local（生成候选配置，默认不覆盖）。':'# First-time local Linux setup: run python cluster_config.py init-local (writes candidate config, no overwrite).',
  '# 如需手工配置纯 Linux，参考 config/cluster.local.example.json。':'# For manual local Linux setup, refer to config/cluster.local.example.json.',
  '# 核对 config/cluster.json 后，运行 python cluster_config.py scheduler-type 确认后端。':'# After verifying config/cluster.json, run python cluster_config.py scheduler-type to confirm backend.',
  '# 用 python cluster_config.py doctor --json 检查受信任的站点环境，不提交作业。':'# Run python cluster_config.py doctor --json to inspect the trusted site environment (submits no jobs).',
  '# 环境就绪后修改以下两个目标站点路径，再建项。':'# Once ready, update the two target-site paths below before creating the project.',
  '# 从目标站点的已建项目目录分步执行；已有项目继续使用冻结的站点配置。':'# Run step by step from the existing project directory; existing projects keep their frozen site config.',
  '# 仅当项目使用支持前台模式的 Local Linux 后端，可将下一行替换为 bash 01_submit.sh --foreground。':'# Only for Local Linux backend supporting foreground mode: optionally use bash 01_submit.sh --foreground.',
  '# 等待全部计算完成；可用 bash 02_status.sh 查看状态，再运行下面的比较命令':'# Wait for all jobs to finish (check with bash 02_status.sh), then run the comparison command below.',
  '# 03 出报告前自动运行 DP5；请在目标站点预先配置受信任的运行环境':'# DP5 runs automatically before step 03 report generation; configure the trusted runtime on target host:'
};
Object.assign(STUDIO_ZH_EN,{"本地建项 · 跨机便携打包 · 仅监听 127.0.0.1 · 不联网不上传 · 2D 编号与导出 3D SDF/PDB 一致": "Local projects and portable exports · Loopback only · Consistent numbering across 2D and 3D structures", "无 CH₂": "No CH₂", "采用双档核磁方案": "Use both NMR methods", "手工/区域异构体": "Imported isomer", "纳入计算候选": "Include in calculation", "移除": "Remove", "查看原子编号与 C↔H 对照": "Atom numbers and C↔H mapping", "已填编号通过检查；空白位点需在导出该信号前补齐。": "Entered IDs passed validation. Complete missing sites before exporting their signals.", "主结构信号": "Reference signal", "主结构原子号": "Reference atom", "候选模型原子号": "Candidate atom", "双档 + JHH_fast": "Both NMR methods + JHH_fast", "双档 + JHH_fast + ECD": "Both NMR methods + JHH_fast + ECD", "J 耦合 JHH_fast · pcJ-1": "JHH_fast couplings · pcJ-1", "M01 + M02 双泛函 / ma-def2-TZVP": "M01 + M02 / ma-def2-TZVP", "M01 + M02 + M03 基组对照": "M01 + M02 + M03 basis comparison", "全 TDDFT 激发态数": "Excited states (full TDDFT)", "ECD 实验溶剂（独立 SMD）": "ECD solvent (SMD)", "甲醇": "Methanol", "氯仿": "Chloroform", "乙腈": "Acetonitrile", "水": "Water", "每档屏蔽同时用于 DP4+ 和 STS C，分别报告。": "Each method supplies both DP4+ and STS C. Scores are reported separately.", "屏蔽使用实际溶剂 CPCM。": "Shielding uses CPCM for the target solvent.", "ORCA 7 · 碳氢位移与十类碳标定（默认）": "ORCA 7 · Carbon and proton shifts plus ten carbon environments (default)"});
Object.assign(STUDIO_ZH_EN,{
 '打包下载便携迁移包 (.zip · 跨电脑/集群直接用)':'Download portable project (.zip)',
 'PBS 作业全部完成后会自动生成诊断报告。补齐实验峰表或归属后，可手动更新。':'The report is generated when all jobs finish. Update it after adding experimental data.',
 '若需迁移到集群或其他电脑，推荐直接下载便携 ZIP（内含 cluster_bootstrap.sh，无需手填路径）。':'Transfer the ZIP with cluster_bootstrap.sh to another computer or cluster.',
 '# 在已配置的 Auto-ConfoNMR 程序目录运行；修改以下两个集群路径':'# Run from the configured Auto-ConfoNMR folder after editing both paths.'
});
Object.assign(STUDIO_ZH_EN,{
  "(季碳/无氢): –": "(C without H): –",
  "CSV 峰表已载入并通过结构校验。": "CSV peak list loaded and validated.",
  "例如 4;5;6": "e.g. 4;5;6",
  "例如 D:/project/results/comparison_xxx/sample/诊断报告.html": "e.g. D:/project/results/comparison_xxx/sample/report.html",
  "信号名/归属号": "Signal / assignment",
  "多氢键方案采用 B97-3c / CPCM，标定属于外推。": "B97-3c / CPCM geometries extend beyond the calibration set.",
  "已启用 CPCM 和多氢键分层选帧。请核对构象上限及 NMR 方法。": "CPCM and hydrogen-bond sampling enabled. Check the conformer limit and NMR methods.",
  "快速档项目可用": "For a fast-only project, use",
  "更新实验表后用": "After updating the experiments, use",
  "核种": "Nucleus",
  "追加精确档。": "to add the accurate method.",
  "重新比较。": "to rerun the comparison.",
  "导出 / 建项配置已完成。": "Project configuration exported.",
  "已复制集群迁移命令。": "Cluster commands copied.",
  "命令已选中，请按 Ctrl+C 复制。": "Press Ctrl+C to copy the selected commands.",
  "正在检查输入并生成项目文件…": "Validating input and creating project files…",
  "正在打包跨机便携迁移包 (.zip)…": "Preparing portable ZIP…",
  "解压后在任意有 Auto-ConfoNMR 程序的电脑或集群运行：": "Extract the ZIP and run on a computer or cluster with Auto-ConfoNMR installed:",
  "本次生成包的完整集群执行清单：": "Cluster commands for this export:",
  "请先渲染并识别结构": "Render the structure first.",
  "# 从在目标集群完成配置的项目目录执行": "# Run in the configured project directory.",
  "# 等待全部计算完成；可用 bash 02_status.sh 查看状态，再运行下面的比较命令": "# Wait for completion. Check with bash 02_status.sh before comparing."
});
var STUDIO_PATTERNS=[
  [/^已恢复 (\\d+) 条实验峰，待配对$/,'Restored $1 experimental peaks, awaiting assignment'],
  [/^(.+) 的归属未能完整回填。请修正归属，或明确选择仅结构。$/,'Cannot restore $1. Check assignments or select structure only.'],
  [/^(.+)。请修正归属，或明确选择仅结构。$/,function(_,issue){
    var where=issue.split('：')[0];
    return 'Check assignments'+(/[一-龥]/.test(where)?'':' for '+where)+' or select structure only.';
  }],
  [/^CSV 峰表 (\\d+) 个 ¹³C · (\\d+) 个 ¹H$/,'CSV peaks: $1 ¹³C · $2 ¹H'],
  [/^校验通过：(\\d+) 条峰表记录。$/,'Validated $1 peak records.'],
  [/^(.+) 的模型原子号$/,'$1 model atom ID'],
  [/^已从 (.+) 恢复建项配置。$/,'Restored project settings from $1.'],
  [/^已恢复 (\\d+) 条实验峰$/,'Restored $1 experimental peaks'],
  [/^已开始下载便携迁移包 (.+)$/,'Downloading $1'],
  [/^已生成跨机便携迁移包：/,'Portable archive: '],
  [/^后续命令：/,'Next command: '],
  [/^完成：/,'Created: '],
  [/^失败：/,'Failed: '],
  [/^打包失败：/,'Packaging failed: '],
  [/^集群迁移文件：([^。]+)。.*$/,function(_,files){return 'Files for transfer: '+files.replace(/、/g,', ').replace('计算方案.md','calculation plan (Markdown)')+'. Check assignments before submission.'}],
  [/^CPCM (.+) · STS C (.+) · DP4[+] STX150 氯仿误差模型。跨溶剂项仅作探索。$/,function(_,a,b){return 'CPCM '+a+' · STS C '+b+' · DP4+ errors from 150 molecules in chloroform. Solvent transfer is exploratory.'}],
  [/^双档分别比较 DP4[+] 和 STS C。(.+)$/,function(){return 'Compare DP4+ and STS C separately. Consider the hydrogen-bond sampling preset for flexible structures with several donors.'}],

  [/^按档位默认 \\(([\\d.]+)\\)$/,'Preset default ($1)'],
  [/^Auto-ConfoNMR (\\S+) 建项工作台$/,'Auto-ConfoNMR $1 Project Studio'],
  [/^(.+?) · 重原子 (\\d+)（总原子 (\\d+)）· 手性中心 (\\d+)(?: · 双键 (\\d+))?$/,function(_,f,h,t,c,d){return f+' · '+h+' heavy atoms ('+t+' total) · '+c+' stereocenters'+(d?' · '+d+' double bonds':'');}],
  [/^CH₂ 位点（(\\d+)）$/,'CH₂ Sites ($1)'],
  [/^(\\d+) 个（建议 CPCM）$/,'$1 (CPCM recommended)'],
  [/^(\\d+) 个$/,'$1'],
  [/^(\\d+) 可旋转键 · (\\d+) 环\\(最大(\\d+)元\\) · 推荐 (\\S+)$/,'$1 RotB · $2 rings (max $3-membered) · rec. $4'],
  [/^(\\d+) 显式原子（上限 < (\\d+)）$/,'$1 explicit atoms (limit < $2)'],
  [/^(?:OH|NH|SH) H\\d+\\(C\\/杂\\d+\\).*$/,function(m){return m.replace(/C\\/杂/g,'C/Het').replace(/、/g,', ');}],
  [/^单结构初筛可选 ([\\s\\S]+)$/,function(_,b){return 'Single-structure screen: '+b.replace(/需要独立 DP5 体检时，可单选方法 02，并提供独立 ¹³C 归属。/g,'For standalone DP5 check, select Method 02 with independent ¹³C assignments.').replace(/检测到多氢键柔性体系，建议启用 (\\S+) CPCM \\+ 多氢键分层选帧。/g,'Flexible multi-HBD system detected; enable $1 CPCM + H-bond stratified sampling.').replace(/多候选比较建议/g,'Multi-candidate comparison: ').replace(/。/g,'. ');}],
  [/^检测到多氢键柔性体系，建议启用 (\\S+) CPCM \\+ 多氢键分层选帧。$/,'Flexible multi-HBD system detected; enable $1 CPCM + H-bond stratified sampling.'],
  [/^采用 (.+)$/,'Use $1'],
  [/^原子 (\\d+) · (.+)$/,'Atom $1 · $2'],
  [/^环内：(是|否) ｜ 桥头：(是|否)$/,function(_,r,b){return 'In ring: '+(r==='是'?'Yes':'No')+' | Bridgehead: '+(b==='是'?'Yes':'No');}],
  [/^(.+?) · 3H 等价兼并 · 原子 (.+)$/,'$1 · 3H merged · atoms $2'],
  [/^(.+?) · 可交换质子（默认不纳入打分）· 原子 (.+)$/,'$1 · exchangeable H (excluded by default) · atom $2'],
  [/^(.+?) · 原子 (.+)$/,'$1 · atom $2'],
  [/^(\\S+) 文献信号名$/,'$1 literature label'],
  [/^(\\S+) 实测 δ$/,'$1 experimental δ'],
  [/^当前将运行 ([\\s\\S]+)$/,function(_,b){return 'Will run '+b.replace(/保留 DFT 精修时，可按需单独加选 J 或 ECD。/g,'With DFT refinement, J or ECD can be added independently.').replace(/每档屏蔽同时用于 DP4[+] 和 STS C，分别报告。/g,'Each method supplies both DP4+ and STS C. Scores are reported separately.').replace(/DFT 构象精修/g,'DFT refinement').replace(/GFN2 快速预筛/g,'GFN2 fast screen').replace(/模拟核磁谱图/g,'Simulated NMR').replace(/NOE 空间距离/g,'NOE distances').replace(/J 耦合/g,'J coupling').replace(/已完成项目可在复用的底座支持下无损追加计算。/g,'Add methods later if the ensemble is unchanged.').replace(/请先勾选至少一项计算内容。/g,'Select at least one computation.').replace(/。/g,'. ').trim();}],
  [/^迁移与建项文件：([\\s\\S]+)$/,function(_,b){return 'Export & build files: '+b.replace(/实验数据未齐时，诊断报告先展示已完成的计算结果。/g,'If experimental data is incomplete, the report shows finished calculations first.').replace(/已填实验数据，完成后自动生成完整诊断报告。/g,'Experimental data provided; full report builds automatically on completion.').replace(/、/g,', ').replace(/。/g,'.');}],
  [/^模拟核磁谱图：(.+)$/,function(_,s){return 'Simulated NMR: '+(s==='已启用'?'On':'Off');}],
  [/^TDDFT ECD：(.+)$/,function(_,s){return 'TDDFT ECD: '+(s==='已启用'?'On':'Off');}],
  [/^(\\d+) × (\\d+) = 最多 ([\\d,]+) 个构象$/,'$1 × $2 = up to $3 conformers'],
  [/^(\\d+) × 不限$/,'$1 × unlimited'],
  [/^构象采样：([\\s\\S]+)$/,function(_,b){return 'Sampling: '+b.replace(/气相/g,'Gas phase').replace(/开启（最多 50 个补充构象）/g,'On (≤50 extra)').replace(/关闭/g,'Off').replace(/GFN2 能量窗/g,'GFN2 window').replace(/约 2\\/3 低能保底，其余按氢键拓扑和重原子 RMSD 补齐/g,'~2/3 low-energy floor + H-bond/RMSD stratified');}],
  [/^几何优化与频率：([\\s\\S]+)$/,function(_,b){return 'Opt & Freq: '+b.replace(/跳过 DFT；按 GFN2 电子能加权。/g,'Skip DFT; GFN2 electronic weights.').replace(/气相/g,'Gas phase').replace(/单候选 DFT 上限/g,'Per-candidate DFT cap').replace(/估算/g,'est.').replace(/最多/g,'up to').replace(/个/g,'').replace(/不限/g,'unlimited').replace(/无效/g,'invalid').replace(/补充名额/g,'reserved slots').replace(/单点能超过/g,'SP window >').replace(/跳过频率和 NMR/g,'skip freq & NMR');}],
  [/^NMR 屏蔽张量：([\\s\\S]+)$/,function(_,b){return 'NMR Shieldings: '+b.replace(/气相/g,'Gas phase').replace(/未启用/g,'Disabled').replace(/已启用/g,'Enabled').replace(/仅 ¹³C/g,'¹³C only');}],
  [/^附加谱学与后处理：([\\s\\S]+)$/,function(_,b){return 'Extras & Postprocessing: '+b.replace(/空间距离辅助/g,'distances').replace(/模拟谱图：启用/g,'Spectra: On').replace(/模拟谱图：关/g,'Spectra: Off').replace(/J：关/g,'J: Off').replace(/NOE：关/g,'NOE: Off').replace(/DP5：关/g,'DP5: Off').replace(/TDDFT ECD：关/g,'TDDFT ECD: Off').replace(/DP5：复用方法 02，比较完成后独立执行/g,'DP5: reuses 02, runs post-comparison').replace(/已锁定/g,'locked').replace(/无/g,'none').replace(/标定：/g,'Calibration: ').replace(/可交换 H：默认剔除非螯合，保留螯合酚羟基\\(≥80%\\)/g,'Exchangeable H: exclude non-chelated, retain chelated phenols (≥80%)').replace(/甲醇/g,'MeOH').replace(/态/g,' states');}],
  [/^候选：([\\s\\S]+)$/,function(_,b){return 'Candidates: '+b.replace(/未选择/g,'None').replace(/可旋转键/g,'RotB').replace(/几何优化溶剂：/g,'Opt solv: ').replace(/溶剂：/g,'Solvent: ').replace(/引擎：/g,'Engine: ').replace(/构象档位：/g,'Budget: ').replace(/构象上限：/g,'Cap: ').replace(/按档位默认/g,'preset default').replace(/采样：/g,'Sampling: ').replace(/核磁峰表：/g,'NMR peaks: ').replace(/行/g,'rows').replace(/模式：/g,'Mode: ').replace(/标定档：/g,'Calibration: ').replace(/自标定 B97-3c \\/ STX150/g,'Self-calibrated B97-3c / STX150').replace(/官方参数 Official/g,'Official');}]
];
var _sZhText=new WeakMap(),_sZhAttr=new WeakMap();
function setStudioAttr(node,attr,zh){
  if(!node)return;
  var store=_sZhAttr.get(node)||{};
  store[attr]=zh;
  _sZhAttr.set(node,store);
  node.setAttribute(attr,(typeof window!=='undefined'&&window._studioLang==='en')?translateStudioText(zh):zh);
}
function translateStudioText(raw){
  if(!raw)return raw;
  if(raw.startsWith('练习包已排除实验峰数 · '))return raw.replace('练习包已排除实验峰数','Practice peaks excluded');
  var lead=raw.match(/^\\s*/)[0],trail=raw.match(/\\s*$/)[0],core=raw.slice(lead.length,raw.length-trail.length);
  if(!core)return raw;
  if(Object.prototype.hasOwnProperty.call(STUDIO_ZH_EN,core))return lead+STUDIO_ZH_EN[core]+trail;
  for(var i=0;i<STUDIO_PATTERNS.length;i++){
    var rule=STUDIO_PATTERNS[i];
    if(rule[0].test(core))return lead+core.replace(rule[0],rule[1])+trail;
  }
  return raw;
}
function formatClusterCommands(raw,lang){
  if(!raw)return raw;
  if(lang!=='en')return raw;
  return raw.split('\\n').map(function(line){
    return /^# /.test(line)?translateStudioText(line):line;
  }).join('\\n');
}
function enhanceFileInputs(){
  document.querySelectorAll('input[type="file"]').forEach(function(input){
    if(input.dataset.styledFile==='1')return;
    input.dataset.styledFile='1';
    var wrap=document.createElement('span');wrap.className='file-pick-wrap';
    var btn=document.createElement('span');btn.className='file-pick-btn';btn.textContent='选择文件';
    var name=document.createElement('span');name.className='file-pick-name';name.textContent='未选择任何文件';
    input.parentNode.insertBefore(wrap,input);
    input.classList.add('file-input-hidden');
    wrap.appendChild(input);wrap.appendChild(btn);wrap.appendChild(name);
    var inLabel=Boolean(wrap.closest('label'));
    if(!inLabel){
      wrap.addEventListener('click',function(e){if(e.target!==input)input.click();});
    }
    input.addEventListener('change',function(){
      var files=input.files;
      if(files&&files.length){
        name.setAttribute('data-no-i18n','1');
        name.textContent=files.length===1?files[0].name:(files.length+' files');
      }else{
        name.removeAttribute('data-no-i18n');
        var zh='未选择任何文件';
        _sZhText.set(name.firstChild||name,zh);
        name.textContent=(typeof window!=='undefined'&&window._studioLang==='en')?translateStudioText(zh):zh;
      }
    });
  });
}
function syncReportFrameLang(lang){
  var frame=el('reportFrame');
  if(frame&&frame.contentWindow){try{frame.contentWindow.postMessage({type:'autoconfonmr-set-lang',lang:lang},'*');}catch(e){}}
}
function applyStudioLang(lang,opts){
  lang=(lang==='en')?'en':'zh';
  var prev=window._studioLang;
  window._studioLang=lang;
  document.documentElement.lang=lang==='en'?'en':'zh-CN';
  var btn=el('langToggle');
  if(btn){btn.dataset.lang=lang;btn.textContent=lang==='en'?'中文 / EN':'EN / 中文';btn.setAttribute('aria-label',lang==='en'?'Switch to Chinese':'切换到英文');}
  var walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,{
    acceptNode:function(node){
      var p=node.parentElement;
      if(!p||p.id==='langToggle'||p.id==='clusterCommands'||p.id==='prepareout'||p.tagName==='OPTION'||p.tagName==='TITLE')return NodeFilter.FILTER_REJECT;
      if(/^(SCRIPT|STYLE|CODE|PRE)$/i.test(p.tagName)||p.closest('svg,script,style,code,pre,#clusterCommands,#prepareout,[data-no-i18n]'))return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    }
  });
  var node;
  while((node=walker.nextNode())){
    if(!_sZhText.has(node))_sZhText.set(node,node.nodeValue);
    var orig=_sZhText.get(node);
    node.nodeValue=lang==='en'?translateStudioText(orig):orig;
  }
  document.querySelectorAll('title,option,[placeholder],[title],[aria-label]').forEach(function(item){
    if(item.id==='langToggle'||item.closest('svg,[data-no-i18n]'))return;
    if(item.tagName==='TITLE'||item.tagName==='OPTION'){
      if(!_sZhText.has(item))_sZhText.set(item,item.textContent);
      var tOrig=_sZhText.get(item);
      item.textContent=lang==='en'?translateStudioText(tOrig):tOrig;
    }
    ['placeholder','title','aria-label'].forEach(function(attr){
      if(!item.hasAttribute(attr))return;
      var store=_sZhAttr.get(item);if(!store){store={};_sZhAttr.set(item,store);}
      if(!Object.prototype.hasOwnProperty.call(store,attr))store[attr]=item.getAttribute(attr);
      item.setAttribute(attr,lang==='en'?translateStudioText(store[attr]):store[attr]);
    });
  });
  var cmdBox=el('clusterCommands');
  if(cmdBox){
    if(!cmdBox.dataset.zhCmd)cmdBox.dataset.zhCmd=cmdBox.textContent;
    cmdBox.textContent=formatClusterCommands(cmdBox.dataset.zhCmd,lang);
  }
  var prepOut=el('prepareout');
  if(prepOut&&prepOut.firstChild){
    var text=prepOut.firstChild;
    if(!_sZhText.has(text))_sZhText.set(text,text.nodeValue);
    var original=_sZhText.get(text);
    text.nodeValue=lang==='en'?original.split('\\n').map(translateStudioText).join('\\n').replace('[新项目名]','[project_name]'):original;
  }
  if(!opts?.skipSave&&prev!==lang){try{localStorage.setItem('autoconfonmr_lang',lang);}catch(e){}}
  if((opts&&opts.forceSync)||prev!==lang)syncReportFrameLang(lang);
}
window.applyStudioLang=applyStudioLang;
(function(){
  var btn=el('langToggle');
  if(btn)btn.addEventListener('click',function(){applyStudioLang(window._studioLang==='en'?'zh':'en')});
  var frame=el('reportFrame');
  if(frame)frame.addEventListener('load',function(){if(window._studioLang)syncReportFrameLang(window._studioLang)});
  enhanceFileInputs();
  var saved='zh';try{saved=localStorage.getItem('autoconfonmr_lang')||'zh';}catch(e){}
  if(saved==='en')applyStudioLang('en',{skipSave:true,forceSync:true});else window._studioLang='zh';
})();

var languageObserver=new MutationObserver(function(changes){
  if(window._studioLang!=='en'||!changes.some(function(c){return Array.from(c.addedNodes).some(function(n){return n.nodeType===1||/[一-龥]/.test(n.textContent)})}))return;
  languageObserver.disconnect();
  try{applyStudioLang('en',{skipSave:true})}finally{watchStudioText()}
});
function watchStudioText(){languageObserver.observe(document.body,{childList:true,subtree:true})}
watchStudioText();
</script></body></html>
""".replace('{{solvent_options}}', ''.join(
    '<option value="{}">{} ({})</option>'.format(name, name, label)
    for name, (label, *_) in SOLVENTS.items()
)).replace('{{task_preset_options}}', ''.join(
    '<option value="{}"{}>{}</option>'.format(name, ' selected' if name == 'custom' else '',
                                              TASK_PRESET_LABELS[name])
    for name in (*TASK_PRESETS, 'custom')
)).replace('{{v5solvents}}', json.dumps(__import__('orca7').REG['solvent_transfer'])).replace('{{task_presets}}', json.dumps({
    name: task_selection(name) for name in (*TASK_PRESETS, 'custom')
})).replace('{{nmr_ids}}', json.dumps([*DEFAULT_NMR_METHODS, 'NMR_ctrl'])).replace(
    '{{polar_hbond_solvents}}', json.dumps(sorted(POLAR_HBOND_SOLVENTS))
).replace('{{budget_profiles}}', json.dumps(BUDGET_PROFILES)).replace(
    '{{cluster_steps}}', json.dumps(CLUSTER_STEPS, ensure_ascii=False)
).replace('{{nmr_method_details}}', json.dumps(method_map({'method_layout': LAYOUT}))).replace(
    '{{design_tokens}}', diagnostic_report.DESIGN_TOKENS
).replace('{{version}}', VERSION).replace('{{report_prefix}}', json.dumps(FILE_PREFIX).replace('</', '<\\/'))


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
