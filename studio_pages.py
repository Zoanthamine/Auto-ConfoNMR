"""Compose offline documents from desktop-only resources and reviewed option tables."""

import json
from pathlib import Path
import re
import tempfile
import sys

import diagnostic_report
from studio_viewer import viewer
from protocol_options import BUDGET_PROFILES, DEFAULT_NMR_METHODS, LAYOUT, TASK_PRESETS, method_map, task_selection
from solvent_options import POLAR_HBOND_SOLVENTS, SOLVENTS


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


_ASSETS = Path(__file__).with_name("studio_assets")
_INCLUDE = re.compile(r"\{\{([a-z-]+\.(?:css|html|js))\}\}")


def asset(name):
    """Includes are resolved from the installed templates only, never HTTP input."""
    if not _INCLUDE.fullmatch("{{" + name + "}}"):
        raise ValueError("Invalid Studio resource name")
    template = (_ASSETS / name).read_text(encoding="utf-8")
    return _INCLUDE.sub(lambda match: asset(match[1]), template)


def workbench(cluster_steps):
    return asset("workbench.html").replace(
        "{{platform}}", "windows" if sys.platform == "win32" else "linux" if sys.platform == "linux" else "other"
    ).replace('{{solvent_options}}', ''.join(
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
        '{{cluster_steps}}', json.dumps(cluster_steps, ensure_ascii=False)
    ).replace('{{nmr_method_details}}', json.dumps(method_map({'method_layout': LAYOUT}))).replace(
        '{{design_tokens}}', diagnostic_report.DESIGN_TOKENS
    ).replace('{{version}}', VERSION).replace('{{report_prefix}}', json.dumps(FILE_PREFIX).replace('</', '<\\/'))
