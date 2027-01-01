"""Single-file offline HTML diagnostic report for 03_compare output.

The report is deliberately dependency free at view time: CSS, JavaScript and SVG
are inlined and no external URL is referenced, so it opens from a USB stick or a
file share without network access.  When RDKit or the exported geometries are
missing the heat map degrades to a plain residual table instead of failing.
"""

from __future__ import annotations

import csv
import hashlib
import html
import json
import math
import re
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from science_config import select_primary_method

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
    low, mid, high = (34, 197, 94), (245, 158, 11), (239, 68, 68)
    if ratio <= 0.5:
        t = ratio*2.0
        a, b = low, mid
    else:
        t = (ratio-0.5)*2.0
        a, b = mid, high
    return tuple(int(a[i]+(b[i]-a[i])*t) for i in range(3))


def _halo_rgba(ratio):
    clamped = min(1.0, max(0.0, float(ratio)))
    red, green, blue = _colour(clamped, 1.0)
    alpha = 0.28 + 0.26*clamped
    return (red/255.0, green/255.0, blue/255.0, alpha)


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


def _mol_from_geometry(atoms, charge=0):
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
        perceived = Chem.Mol(mol)
        rdDetermineBonds.DetermineBonds(perceived, charge=charge)
        mol = perceived
    except Exception:
        try:
            rdDetermineBonds.DetermineConnectivity(mol)
        except Exception:
            return None
    try:
        Chem.SanitizeMol(mol, Chem.SanitizeFlags.SANITIZE_ALL ^ Chem.SanitizeFlags.SANITIZE_PROPERTIES)
    except Exception:
        pass
    try:
        Chem.AssignStereochemistryFrom3D(mol)
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    except Exception:
        pass
    return mol


def _neighbours(mol):
    return {atom.GetIdx(): [n.GetIdx() for n in atom.GetNeighbors()] for atom in mol.GetAtoms()}


def _clusters(atoms, neighbours, limit=CLUSTER_LIMIT):
    """Find components in which successive hotspots are at most limit bonds apart."""
    remaining = set(atoms)
    groups = []
    while remaining:
        start = min(remaining)
        remaining.remove(start)
        group, pending = [start], [start]
        while pending:
            current = pending.pop()
            nearby = {current}
            frontier = nearby
            for _ in range(limit):
                frontier = {n for i in frontier for n in neighbours.get(i, ())} - nearby
                nearby = nearby | frontier
            reached = nearby & remaining
            remaining -= reached
            pending.extend(reached)
            group.extend(reached)
        groups.append(sorted(group))
    return groups


def _inline_svg(svg):
    """Drop the XML prolog and namespace URLs so the report never references the web."""
    if not svg:
        return svg
    text = re.sub(r"<\?xml[^>]*\?>", "", svg)
    text = re.sub(r"\sxmlns(:[\w-]+)?=('[^']*'|\"[^\"]*\")", "", text)
    return text.strip()


def _depict_mol(mol):
    """Keep heavy atoms plus explicit H atoms on chiral/E-Z stereocentres."""
    from rdkit import Chem
    work = Chem.Mol(mol)
    stereo_parents = set()
    ez_tags = (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ,
               Chem.BondStereo.STEREOTRANS, Chem.BondStereo.STEREOCIS)
    for bond in work.GetBonds():
        if bond.GetBondType() == Chem.BondType.DOUBLE and bond.GetStereo() in ez_tags:
            stereo_parents.add(bond.GetBeginAtomIdx())
            stereo_parents.add(bond.GetEndAtomIdx())
    for atom in work.GetAtoms():
        atom.SetIntProp('_orig_idx', atom.GetIdx()+1)
    try:
        if work.GetNumConformers() > 0:
            Chem.AssignStereochemistryFrom3D(work)
        Chem.AssignStereochemistry(work, cleanIt=True, force=True)
    except Exception:
        pass
    stereo_parents.update(idx for idx, _ in Chem.FindMolChiralCenters(
        work, includeUnassigned=True, useLegacyImplementation=False))
    for bond in work.GetBonds():
        if bond.GetBondType() == Chem.BondType.DOUBLE and bond.GetStereo() in ez_tags:
            stereo_parents.add(bond.GetBeginAtomIdx())
            stereo_parents.add(bond.GetEndAtomIdx())
    sentinel = 9999
    prev_maps = {}
    for atom in work.GetAtoms():
        if atom.GetAtomicNum() == 1:
            nbrs = [n.GetIdx() for n in atom.GetNeighbors()]
            if len(nbrs) == 1 and nbrs[0] in stereo_parents:
                prev_maps[atom.GetIntProp('_orig_idx')] = atom.GetAtomMapNum()
                atom.SetAtomMapNum(sentinel)
    params = Chem.RemoveHsParameters()
    params.removeMapped = False
    depict = Chem.RemoveHs(work, params)
    for atom in depict.GetAtoms():
        if atom.GetAtomMapNum() == sentinel:
            atom.SetAtomMapNum(prev_maps.get(atom.GetIntProp('_orig_idx'), 0))
    return depict


def _layout_score(mol):
    if mol.GetNumConformers() == 0:
        return -1.0
    conf = mol.GetConformer()
    blens = [
        (conf.GetAtomPosition(b.GetBeginAtomIdx())-conf.GetAtomPosition(b.GetEndAtomIdx())).Length()
        for b in mol.GetBonds()]
    if not blens:
        return 0.0
    mean_b = sum(blens)/len(blens)
    if mean_b <= 1e-6:
        return -1.0
    min_b = min(blens)/mean_b
    bonded = {(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()}
    bonded |= {(j, i) for i, j in bonded}
    min_nb = 1.0
    n_atoms = mol.GetNumAtoms()
    for i in range(n_atoms):
        pi = conf.GetAtomPosition(i)
        for j in range(i+1, n_atoms):
            if (i, j) not in bonded:
                dist = (pi-conf.GetAtomPosition(j)).Length()/mean_b
                if dist < min_nb:
                    min_nb = dist
    return min(min_nb, 0.85)+0.6*min(min_b, 0.85)


def _compute_best_2d(depict):
    from rdkit import Chem
    from rdkit.Chem import rdDepictor
    best_mol, best_score = None, -2.0
    for prefer_cg in (False, True):
        trial = Chem.Mol(depict)
        trial.RemoveAllConformers()
        try:
            rdDepictor.SetPreferCoordGen(prefer_cg)
            rdDepictor.Compute2DCoords(trial)
            score = _layout_score(trial)
            if score > best_score:
                best_mol, best_score = trial, score
        except Exception:
            continue
    if best_mol is not None and best_mol.GetNumConformers() > 0:
        depict.RemoveAllConformers()
        depict.AddConformer(Chem.Conformer(best_mol.GetConformer()), assignId=True)
    else:
        depict.RemoveAllConformers()
        rdDepictor.SetPreferCoordGen(False)
        rdDepictor.Compute2DCoords(depict)
    return depict


def _heavy_template(mol):
    if mol is None:
        return None
    try:
        depict = _depict_mol(mol)
        return _compute_best_2d(depict)
    except Exception:
        return None


def _depict_target_map(mol):
    """Map 0-based atom index -> 1-based depicted atom index (keeping stereo Hs intact)."""
    depict = _depict_mol(mol)
    kept_orig = {atom.GetIntProp('_orig_idx') for atom in depict.GetAtoms()}
    kept_h = {atom.GetIntProp('_orig_idx') for atom in depict.GetAtoms() if atom.GetAtomicNum() == 1}
    mapping = {}
    for atom in mol.GetAtoms():
        idx = atom.GetIdx()
        orig = idx+1
        if orig in kept_orig:
            mapping[idx] = orig
        else:
            heavy = next((n.GetIdx()+1 for n in atom.GetNeighbors() if n.GetAtomicNum() > 1), None)
            if heavy is not None:
                mapping[idx] = heavy
    return kept_h, mapping


def _ch_correspondence(mol, kept_h_orig=None):
    """Build C <-> H atom correspondence (both Hs for CH2, 1 representative H for CH3)."""
    kept_h = set(kept_h_orig or ())
    heavy_info, h_to_parent = {}, {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() <= 1:
            continue
        orig = atom.GetIdx()+1
        sym = atom.GetSymbol()
        hs = sorted(n.GetIdx()+1 for n in atom.GetNeighbors() if n.GetAtomicNum() == 1)
        merged = False
        explicit_h = False
        if not hs:
            kind = '季碳/无氢' if sym == 'C' else sym
            display_h, rep_h = '–', None
        elif len(hs) == 1:
            kind = 'CH' if sym == 'C' else sym+'H'
            display_h, rep_h = 'H{}'.format(hs[0]), hs[0]
            explicit_h = hs[0] in kept_h
        elif len(hs) == 2:
            kind = 'CH₂' if sym == 'C' else sym+'H₂'
            display_h, rep_h = 'H{}, H{}'.format(hs[0], hs[1]), hs[0]
        else:
            kind = 'CH₃' if sym == 'C' else '{}H{}'.format(sym, len(hs))
            display_h, rep_h = 'H{} ({}H兼并)'.format(hs[0], len(hs)), hs[0]
            merged = True
        heavy_info[orig] = {
            'orig': orig, 'symbol': sym, 'kind': kind, 'hs': hs,
            'display_h': display_h, 'rep_h': rep_h, 'merged': merged, 'explicit_h': explicit_h,
        }
        for h_orig in hs:
            h_to_parent[h_orig] = orig
    return heavy_info, h_to_parent


def _draw_heavy_svg(mol, highlights_by_orig, notes_by_orig, width=560, height=390, template_2d=None):
    try:
        from rdkit.Chem import rdDepictor
        from rdkit.Chem.Draw import rdMolDraw2D
        depict = _depict_mol(mol)
        depict.RemoveAllConformers()
        if template_2d is not None:
            try:
                rdDepictor.SetPreferCoordGen(False)
                rdDepictor.GenerateDepictionMatching2DStructure(depict, template_2d)
            except Exception:
                _compute_best_2d(depict)
        else:
            _compute_best_2d(depict)
        hl_ids, hl_colors = [], {}
        for atom in depict.GetAtoms():
            orig = atom.GetIntProp('_orig_idx')
            if orig in notes_by_orig:
                atom.SetProp('atomNote', str(notes_by_orig[orig]))
            if orig in highlights_by_orig:
                idx = atom.GetIdx()
                hl_ids.append(idx)
                hl_colors[idx] = highlights_by_orig[orig]
        drawer = rdMolDraw2D.MolDraw2DSVG(int(width), int(height))
        options = drawer.drawOptions()
        options.addAtomIndices = False
        options.bondLineWidth = 2.0
        options.annotationFontScale = 0.54
        options.padding = 0.16
        if hasattr(options, 'minFontSize'):
            options.minFontSize = 11
        if hasattr(options, 'maxFontSize'):
            options.maxFontSize = 18
        if hasattr(options, 'highlightRadius'):
            options.highlightRadius = 0.30
        if hl_ids:
            rdMolDraw2D.PrepareAndDrawMolecule(
                drawer, depict, highlightAtoms=hl_ids,
                highlightAtomColors=hl_colors, highlightBonds=[])
        else:
            rdMolDraw2D.PrepareAndDrawMolecule(drawer, depict)
        drawer.FinishDrawing()
        svg = drawer.GetDrawingText()
        model_atoms = {atom.GetIdx(): atom.GetIntProp('_orig_idx') for atom in depict.GetAtoms()}
        tag = re.compile(r'<(?P<name>[A-Za-z][\w:.-]*)(?P<attrs>[^>]*)>')

        def add_atom_number(match):
            attrs = match.group('attrs')
            classes = re.search(r"""class=([\"'])([^\"']+)[\"']""", attrs)
            if not classes or 'data-model-atom=' in attrs or 'data-model-atoms=' in attrs:
                return match.group(0)
            class_names = classes.group(2).split()
            atom_classes = [item for item in class_names if re.fullmatch(r'atom-\d+', item)]
            model_numbers = [model_atoms.get(int(item.split('-', 1)[1])) for item in atom_classes]
            model_numbers = [number for number in model_numbers if number is not None]
            if len(model_numbers) == 1:
                attrs = attrs.rstrip()
                self_closing = attrs.endswith('/')
                if self_closing:
                    attrs = attrs[:-1].rstrip()
                return '<{}{} data-model-atom="{}" data-atoms="{}"{}>'.format(
                    match.group('name'), attrs, model_numbers[0], model_numbers[0], ' /' if self_closing else '')
            if len(model_numbers) > 1 and any(item.startswith('bond-') for item in class_names):
                numbers = ' '.join(str(number) for number in model_numbers)
                attrs = attrs.rstrip()
                self_closing = attrs.endswith('/')
                if self_closing:
                    attrs = attrs[:-1].rstrip()
                return '<{}{} data-model-atoms="{}" data-atoms="{}"{}>'.format(
                    match.group('name'), attrs, numbers, numbers, ' /' if self_closing else '')
            return match.group(0)

        svg = tag.sub(add_atom_number, svg)
        depicted = set(model_atoms.values())
        folded_hydrogens = {}
        for atom in mol.GetAtoms():
            original = atom.GetIdx()+1
            if original not in depicted and atom.GetAtomicNum() == 1:
                for neighbor in atom.GetNeighbors():
                    if neighbor.GetIdx()+1 in depicted:
                        folded_hydrogens.setdefault(neighbor.GetIdx()+1, []).append(original)
        rings = []
        for index, original in model_atoms.items():
            position = drawer.GetDrawCoords(index)
            linked = ' '.join(str(atom) for atom in [original, *folded_hydrogens.get(original, [])])
            rings.append(f'<circle class="atom-halo" cx="{position.x:.2f}" cy="{position.y:.2f}" r="9" '
                         f'fill="transparent" data-model-atom="{original}" data-atoms="{original}" '
                         f'data-highlight-atoms="{linked}"/>')
        return _inline_svg(svg.replace('</svg>', ''.join(rings)+'</svg>'))
    except Exception:
        return None


def _heat_svg(atoms, mapping, threshold, template_2d=None, *, charge=0):
    """Draw the 2D molecule (with stereo Hs) and per-atom residual colours; return (svg, drawn_atoms)."""
    mol = _mol_from_geometry(atoms, charge)
    if mol is None:
        return None, []
    _, target_map = _depict_target_map(mol)
    folded = {}
    for index, residual in mapping.items():
        if index >= mol.GetNumAtoms():
            continue
        target = target_map.get(index)
        if target is None:
            continue
        if target not in folded or abs(residual) > abs(folded[target]):
            folded[target] = residual
    ceiling = threshold if threshold > 0 else 1.0
    highlights, notes = {}, {}
    for target, residual in folded.items():
        highlights[target] = _halo_rgba(abs(residual)/ceiling)
        notes[target] = '{:+.2f}'.format(residual)
    svg = _draw_heavy_svg(mol, highlights, notes, template_2d=template_2d)
    if svg is None:
        return None, []
    return svg, sorted(folded)


def _heat_views(mol, c_map, h_map, kept_h_orig=None, h_labels=None, ch_info=None, template_2d=None,
                site_labels=None):
    """Render aligned 2D views (combined, 13C, 1H, and full C/H atom numbering)."""
    views = []
    kept_h = set(kept_h_orig or ())
    h_tag = dict(h_labels or {})
    atom_label = (lambda n: site_labels.get(n) or str(n)) if site_labels else str
    if ch_info is None:
        ch_info, _ = _ch_correspondence(mol, kept_h)
    all_orig = sorted(set(c_map) | set(h_map))
    comb_hl, comb_notes = {}, {}
    for orig in all_orig:
        c_val = c_map.get(orig)
        h_val = h_map.get(orig)
        c_ratio = abs(c_val)/HEAT_C if c_val is not None else -1.0
        h_ratio = abs(h_val)/HEAT_H if h_val is not None else -1.0
        comb_hl[orig] = _halo_rgba(max(c_ratio, h_ratio, 0.0))
        if orig in kept_h and h_val is not None:
            comb_notes[orig] = '{}:{:+.2f}'.format(atom_label(orig), h_val)
        elif c_val is not None and (h_val is None or c_ratio >= h_ratio):
            comb_notes[orig] = '{}:{:+.1f}'.format(atom_label(orig), c_val)
        elif h_val is not None:
            lbl = h_tag.get(orig, 'H')
            comb_notes[orig] = '{}:{:+.2f}'.format(lbl, h_val)
    if all_orig:
        svg = _draw_heavy_svg(mol, comb_hl, comb_notes, template_2d=template_2d)
        if svg:
            key, label = ('combined', '综合残差') if c_map and h_map else (
                ('c13', '¹³C 残差') if c_map else ('h1', '¹H 残差'))
            views.append((key, label, svg))
    if c_map and h_map:
        c_hl = {orig: _halo_rgba(abs(val)/HEAT_C) for orig, val in c_map.items()}
        c_notes = {orig: '{}:{:+.1f}'.format(atom_label(orig), val) for orig, val in c_map.items()}
        c_svg = _draw_heavy_svg(mol, c_hl, c_notes, template_2d=template_2d)
        if c_svg:
            views.append(('c13', '仅 ¹³C', c_svg))
        h_hl = {orig: _halo_rgba(abs(val)/HEAT_H) for orig, val in h_map.items()}
        h_notes = {}
        for orig, val in h_map.items():
            lbl = atom_label(orig) if orig in kept_h else h_tag.get(orig, 'H')
            h_notes[orig] = '{}:{:+.2f}'.format(lbl, val)
        h_svg = _draw_heavy_svg(mol, h_hl, h_notes, template_2d=template_2d)
        if h_svg:
            views.append(('h1', '仅 ¹H', h_svg))
    depict = _depict_mol(mol)
    idx_notes = {}
    for atom in depict.GetAtoms():
        orig = atom.GetIntProp('_orig_idx')
        if site_labels:
            names = [atom_label(orig)]
            names.extend(atom_label(h) for h in ch_info.get(orig, {}).get('hs', ()) if h not in kept_h)
            idx_notes[orig] = '/'.join(dict.fromkeys(name for name in names if name))
            continue
        if orig in kept_h:
            idx_notes[orig] = 'H{}'.format(orig)
            continue
        info = ch_info.get(orig)
        hs = info['hs'] if info else []
        if len(hs) == 2:
            idx_notes[orig] = '{}/H{},{}'.format(orig, hs[0], hs[1])
        elif len(hs) >= 3:
            idx_notes[orig] = '{}/H{}'.format(orig, hs[0])
        elif len(hs) == 1 and hs[0] not in kept_h:
            idx_notes[orig] = '{}/H{}'.format(orig, hs[0])
        else:
            idx_notes[orig] = str(orig)
    idx_hl = {}
    for orig in all_orig:
        c_ratio = abs(c_map[orig])/HEAT_C if orig in c_map else 0.0
        h_ratio = abs(h_map[orig])/HEAT_H if orig in h_map else 0.0
        idx_hl[orig] = (0.94, 0.27, 0.27, 0.32) if max(c_ratio, h_ratio) >= 1.0 else (0.23, 0.36, 0.86, 0.16)
    idx_svg = _draw_heavy_svg(mol, idx_hl, idx_notes, template_2d=template_2d)
    if idx_svg:
        views.append(('idx', '原子与氢标号', idx_svg))
    return views


# --------------------------------------------------------------------------- data
def _can_export_rankings(data):
    return len(data["candidates"]) > 1 and any(
        _rankings(entry) for entry in data["statistics"].values())


def _rankings(entry):
    if not isinstance(entry, dict):
        return {}
    result = entry.get('result')
    if not isinstance(result, dict):
        result = {}
    probabilities = (result.get('probabilities_percent') or entry.get('probabilities_percent')
                     or entry.get('probabilities'))
    if probabilities:
        return probabilities
    scores = {cid: detail['Prel_percent'] for cid, detail in result.items()
              if isinstance(detail, dict) and detail.get('Prel_percent') is not None}
    return {'Prel_percent': scores} if scores else {}


def _candidate_charge(destination, result, candidate):
    for charge in ((result.get('candidate_charges') or {}).get(candidate), result.get('charge'),
                   (result.get('config') or {}).get('charge')):
        if type(charge) is int:
            return charge
    batch_config = _read_json(destination.parent/('_inputs_'+destination.name)/'job_post.json')
    if type(batch_config.get('charge')) is int:
        return batch_config['charge']
    for folder in (destination/candidate, destination.parent/candidate, destination):
        state = _read_json(folder/'state.json')
        manifest = _read_json(folder/'conformers.json')
        for cfg in ((state.get('identity') or {}).get('config'), state.get('config'), manifest.get('config')):
            if isinstance(cfg, dict) and type(cfg.get('charge')) is int:
                return cfg['charge']
    return 0


def _scope_warnings(modules, status, ecd):
    """Show the denominator of coverage and the limits of the plotted spectra."""
    summaries = _read_json(modules/'conformers/summary.json')
    for row in status.get('provenance', []):
        cid = row.get('candidate')
        size = summaries.get(cid, {}).get('ensemble_size')
        if size is not None and 'ensemble_total' in row and 'dft_selected' in row:
            yield (f'{cid} 采样 {row["ensemble_total"]}，入选精修 {row["dft_selected"]}，'
                   f'合格构象 {size}。性质覆盖率仅针对合格集合。')
    spectra = _read_json(modules/'spectra/spectrum_protocol.json')
    strong = [item for item in spectra.get('warnings', [])
              if isinstance(item, dict) and item.get('kind') == 'strong_coupling_possible']
    if strong:
        yield f'{len(strong)} 组候选与方法存在强耦合风险，一级近似谱可能不准确。'
    settings = ecd.get('settings', {})
    if 'ecd_min_nm' in settings and 'ecd_max_nm' in settings:
        low, high = settings['ecd_min_nm'], settings['ecd_max_nm']
        centers = [float(row['wavelength_nm']) for table in (modules/'ecd').glob('*/method*/transitions.csv')
                   for row in _read_csv(table)]
        if centers and not any(low <= nm <= high for nm in centers):
            yield (f'ECD 的 {len(centers)} 个原始跃迁中心均在 {low:g}–{high:g} nm 窗口外。'
                   '窗口内曲线可能来自展宽尾部。')


def _prediction_only(preview):
    # Earlier publications only recorded this message, without an intent flag.
    return preview.get('prediction') is True or (
        'prediction' not in preview and preview.get('waiting') == '已选择纯预测，未读取实验资料。')


def _report_mode(data):
    """Return a display label, never infer a comparison from a missing assignment."""
    if data.get('conformers_only'):
        return '纯构象任务'
    preview = data.get('prediction_status')
    if preview:
        waiting = preview.get('waiting') if not preview.get('shift_status') else None
        if _prediction_only(preview):
            return '纯预测'
        status = preview.get('shift_status')
        if status == 'disabled':
            return '未启用位移比较'
        if status == 'assignment_required' or waiting == '已有实验峰表，尚缺原子归属。':
            return '待补归属'
        if status == 'theory_only' or waiting == '未找到实验核磁位移表。':
            return '未提供实验位移'
        return '位移比较未完成'
    mode = data.get('assignment_mode')
    if not mode or mode == 'unknown':
        return '归属模式未记录'
    return {'explicit_assignments': '已提供归属', 'auto_sorted_unassigned': '自动排序（免归属）',
            'demo_preview': '演示预览'}.get(mode, '归属模式：' + str(mode))


def collect(destination, residuals=None, report=None, warnings=None):
    destination = Path(destination)
    result = _read_json(destination/'comparison_results.json')
    data = {'title': (report or {}).get('sample') or destination.name,
            'generated': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'source': (report or {}).get('source') or str(destination),
            'assignment_mode': result.get('assignment_mode', 'unknown'),
            'warnings': list(warnings or []),
            'red_lines': list((result.get('absolute_quality') or {}).get('warnings') or []),
            'absolute': result.get('absolute_quality') or {},
            'statistics': result.get('statistics') or {},
            'polyol': result.get('polyol') or {},
            'v62': result.get('v62') or _read_json(destination/'comparison_status.json').get('v62') or {},
            'descriptive': result.get('descriptive_fits') or {},
            'hala': result.get('hala_warnings') or [],
            'calibration': result.get('calibration', 'official'),
            'exchangeable': result.get('exchangeable_protons') or {},
            'swaps': result.get('diastereotopic_swaps') or {},
            'candidates': [], 'methods': [], 'residuals': residuals or [], 'sts_residuals': {},
            'coupling': _read_json(destination/'module_exports/coupling/comparison_status.json')
                        or result.get('coupling') or {},
            'ecd': {}}
    modules = destination/'module_exports'
    ecd_metadata = _read_json(modules/'ecd/metadata.json')
    data['ecd'] = next((entry for entry in (ecd_metadata, result.get('ecd')) if isinstance(entry, dict) and entry), {})
    # Both the inline figures and any published downloads use the same final views.
    data['spectra_plots'] = _enhance_spectra_plots(_nmr_plots(modules/'spectra'), html.escape)
    data['ecd_plots'] = _ecd_plots(modules/'ecd', data['ecd'])
    data['has_spectrum_peaks'] = (destination/_SPECTRUM_PEAKS).is_file()
    status = result or _read_json(destination/'comparison_status.json')
    # An offline rebuild may find an old preview marker beside completed results.
    data['prediction_status'] = {} if result else _read_json(destination/'prediction_status.json')
    coverage = status.get('coverage_warnings') or []
    conformer_risks = status.get('conformer_risk_warnings') or []
    data['conformer_risk_warnings'] = list(conformer_risks)
    data['warnings'] = list(dict.fromkeys([*coverage, *conformer_risks, *data['warnings'],
                                           *_scope_warnings(modules, status, data['ecd'])]))
    candidates = {cid for entries in data['descriptive'].values() for cid in entries}
    candidates.update(row['candidate'] for row in status.get('provenance', []) if 'candidate' in row)
    for key, entry in data['statistics'].items():
        if not isinstance(entry, dict):
            continue
        for scores in _rankings(entry).values():
            if isinstance(scores, dict):
                candidates.update(scores)
        branch_result = entry.get('result')
        if key.startswith('sts_') and isinstance(branch_result, dict):
            for cid, detail in branch_result.items():
                if not isinstance(detail, dict):
                    continue
                rows = [row for row in detail.get('calibrated_residuals', []) if row['nucleus'] == 'C']
                if rows:
                    data['sts_residuals'][key, cid] = rows
    data['candidates'] = sorted(candidates)
    data['methods'] = result.get('methods', sorted(data['descriptive']))
    data['v5_candidates'] = [] if data['prediction_status'] else _read_csv(destination/'v5_candidates.csv')
    data['v5_signals'] = [] if data['prediction_status'] else _read_csv(destination/'v5_signals.csv')
    data['ann_pra'] = _ann_pra(destination)
    data['coupling_rows'] = _coupling(destination)
    data['j_signal_rows'] = _read_csv(destination/'module_exports/coupling/J_signal_comparison.csv')
    data['population'] = _read_json(destination/'module_exports/population/summary.json')
    data['stereocheck'] = _read_json(destination/'module_exports/stereocheck/stereocheck_results.json')
    data['du4_rows'] = [row for row in _read_csv(destination/'module_exports/coupling/DU4_comparison.csv')
                        if row.get('status') != 'unpaired_for_sample']
    module_dir = destination/'module_exports'
    data['noe'] = _read_json(module_dir/'noe/noe_summary.json')
    data['noe_references'] = _read_csv(module_dir/'noe/noe_reference_candidates.csv')
    data['noe_pairs'] = _read_csv(module_dir/'noe/noe_diagnostic_pairs.csv')
    data['noe_comparison'] = _read_csv(module_dir/'noe/noe_comparison.csv')
    data['j_pairs'] = _read_csv(module_dir/'coupling/J_diagnostic_pairs.csv')
    data['ch2_experimental_peaks'] = _read_csv(destination/'ch2_experimental_peaks.csv')
    data['ch2_audit'] = _read_csv(destination/'ch2_shift_audit.csv')
    data['comparison_evidence'] = _read_json(destination/'comparison_evidence.json')
    dp5_files = [destination/'dp5_single.json', *sorted(destination.glob('dp5_single_*.json'))]
    dp5_scores = {}
    dp5_status = _read_json(destination/'dp5_batch_status.json')
    data['dp5_status'] = dp5_status
    sources = [('per_conformer_shielding.csv', 'shielding_table_sha256'),
               ('assignment_snapshot.csv', 'assignment_sha256')]
    if any(path.is_file() for path in dp5_files):
        from science_runtime import digest
        hashes = {key: digest(destination/name) for name, key in sources if (destination/name).is_file()}
        for path in dp5_files:
            dp5 = _read_json(path)
            if not dp5 or dp5.get('schema_version') != 1:
                continue
            cid = dp5.get('candidate')
            attempt = dp5_status.get(cid)
            if attempt and (attempt.get('status') != 'scored' or attempt.get('file') != path.name):
                continue
            method_path = destination/'method02_comparison_input.csv'
            method_ok = ('method_input_sha256' not in dp5 or
                         (method_path.is_file() and dp5['method_input_sha256'] == digest(method_path)))
            manifest_ok = ('manifest_sha256' not in dp5 or any(
                row.get('candidate') == cid and row.get('manifest_sha256') == dp5['manifest_sha256']
                for row in result.get('provenance', [])))
            if (cid in candidates and method_ok and manifest_ok and len(hashes) == len(sources)
                    and all(dp5.get(k) == v for k, v in hashes.items())):
                score = dp5.get('dp5_score')
                if isinstance(score, (int, float)) and math.isfinite(score):
                    dp5_scores[cid] = {'score': score, 'file': path.name}
                else:
                    data['warnings'].append(f'{path.name} 的 DP5 得分缺失或不是有限数值，未显示。')
            else:
                data['warnings'].append(f'{path.name} 的候选或输入指纹与本次比较不符，未显示该得分。')
    data['dp5_scores'] = dp5_scores
    data['input_hydrogen_alignment'] = _read_json(destination/'input_hydrogen_alignment.json')
    data['snapshot'] = {(row.get('method') or None, row['candidate'], row['signal']): row
                        for row in _read_csv(destination/'assignment_snapshot.csv')}
    reference = next((row['candidate'] for row in result.get('provenance', [])
                      if row.get('candidate') in candidates), None)
    numbering = _read_json(destination/'model_numbering.json')
    reference = (numbering.get('reference_candidate') or reference
                 or data['input_hydrogen_alignment'].get('reference_candidate')
                 or next(iter(data['candidates']), None))
    data['model_hydrogen_labels'] = (numbering.get('model_hydrogen_labels') or
                                     data['noe'].get('model_hydrogen_labels') or
                                     (data['coupling'].get('j_diagnostic_pairs') or {}).get('model_hydrogen_labels') or {})
    data['ch2_crossings'] = numbering.get('ch2_crossings') or []
    data['ch2_pairing'] = numbering.get('ch2_pairing') or ''
    data['locked_ch2_carbons'] = numbering.get('locked_ch2_carbons') or []
    data['ch2_site_meta'] = numbering.get('ch2_site_meta') or {}
    data['per_method_shift_rank'] = bool(numbering.get('per_method_shift_rank'))
    hydrogen_names = {tuple(sorted(mapping[reference])): name
                      for name, mapping in data['model_hydrogen_labels'].items() if reference in mapping}
    display = {}
    for (method, cid, signal), row in data['snapshot'].items():
        if cid == reference:
            atoms = [int(atom) for atom in row['atoms'].split(';') if atom.isdecimal()]
            if atoms:
                name = signal if numbering.get('normalized_snapshots') else f'{row["nucleus"]}{min(atoms)}'
                display[method, signal] = hydrogen_names.get(tuple(sorted(atoms)), name) if row['nucleus'] == 'H' else name
    data['display_signals'] = display
    labels = {(cid, int(row['atoms'])): display.get((method, signal), signal)
              for (method, cid, signal), row in data['snapshot'].items()
              if row['nucleus'] == 'C' and row['atoms'].isdecimal()}
    data['carbon_signals'] = labels
    data['inputs'] = {method: _read_csv(destination/('method'+method+'_comparison_input.csv'))
                      for method in data['methods']}
    from report_structure3d import collect as collect_structures, weighted_geometries

    ensembles = _read_json(destination/'structure_ensembles.json')
    if not isinstance(ensembles, dict) or not isinstance(ensembles.get('candidates'), dict):
        ensembles = {'candidates': {}}
    data['conformers_only'] = ensembles.get('mode') == 'conformers_only'
    root = modules/'conformers'
    summaries = _read_json(root/'summary.json')
    data['conformer_populations'] = {
        cid: (summaries[cid], _read_csv(root/cid/'populations.csv'))
        for cid in ensembles['candidates'] if cid in summaries}
    if data['conformers_only']:
        status = ensembles
    geometries = data['geometries'] = {}
    for path in sorted((destination/'geometries').glob('*.xyz')):
        atoms = _geometry(path)
        if atoms:
            geometries[path.stem] = atoms
    for cid, entry in ensembles['candidates'].items():
        if cid not in geometries:
            top = max(weighted_geometries(entry), key=lambda item: item[1], default=None)
            if top is not None:
                geometries[cid] = top[2]
    data['charges'] = {cid: _candidate_charge(destination, status, cid) for cid in geometries}

    def infer_bonds(geometry, cid):
        mol = _mol_from_geometry(geometry, data['charges'].get(cid, 0))
        return [[b.GetBeginAtomIdx()+1,b.GetEndAtomIdx()+1] for b in mol.GetBonds()] if mol is not None else []

    structure_candidates = list(dict.fromkeys([*data['candidates'], *ensembles['candidates']]))
    data['structures_3d'] = collect_structures(
        ensembles, geometries, data['model_hydrogen_labels'], labels, structure_candidates, infer_bonds)
    data['has_model_inputs'] = (destination/'model_experiment.csv').is_file() and (destination/'model_assignments.csv').is_file()
    if residuals is None:
        data['residuals'] = _recompute_residuals(data)
    data['model_shift_rows'] = [
        dict(row, signal=display.get((row['method'], row['signal']), row['signal']))
        for row in data['residuals']
    ]
    shift_labels = (numbering.get('shift_labels') or data['noe'].get('shift_labels') or
                    (data['coupling'].get('j_diagnostic_pairs') or {}).get('shift_labels') or {})
    data['shift_labels'] = shift_labels
    if shift_labels:
        weighted = [r for r in _read_csv(destination/'weighted_shielding.csv') if r['element'] == 'H']
        methods = sorted({r['method'] for r in weighted})
        if methods:
            method = select_primary_method(methods)
            shielding = {(r['candidate'], int(r['atom'])): float(r['shielding_ppm'])
                         for r in weighted if r['method'] == method}
            exp = {r['signal']: float(r['ppm']) for r in data['ch2_experimental_peaks']}
            existing = {(row['method'], row['candidate'], row['signal']) for row in data['model_shift_rows']}
            for signal, mapping in shift_labels.items():
                for cid, atom in mapping.items():
                    if (method, cid, signal) in existing:
                        continue
                    fit = data['descriptive'].get(method, {}).get(cid, {}).get('H', {})
                    val = shielding.get((cid, atom))
                    fitted = fit['slope']*val + fit['intercept'] if val is not None and fit.get('slope', 0) < 0 else None
                    observed = exp.get(signal)
                    data['model_shift_rows'].append(dict(
                        method=method, candidate=cid, signal=signal, nucleus='H',
                        experimental_ppm=observed, fitted_ppm=fitted,
                        residual_ppm=fitted-observed if fitted is not None and observed is not None else None))
    return data


_SVG_NS = 'http://www.w3.org/2000/svg'
_SVG_TAGS = frozenset('svg g defs clipPath mask path line rect circle ellipse polygon polyline text tspan title desc use symbol linearGradient radialGradient stop'.split())
_SVG_STYLE = frozenset('fill fill-opacity fill-rule stroke stroke-width stroke-opacity stroke-linejoin stroke-linecap stroke-dasharray stroke-dashoffset opacity clip-path clip-rule mask color font font-family font-size font-style font-weight text-anchor dominant-baseline stop-color stop-opacity'.split())
_SVG_ATTRS = _SVG_STYLE | frozenset('width height viewBox preserveAspectRatio x y x1 y1 x2 y2 dx dy cx cy fx fy fr r rx ry d points transform gradientTransform gradientUnits clipPathUnits maskUnits spreadMethod offset'.split())
_SPECTRUM_PEAKS = 'module_exports/spectra/spectrum_peaks.csv'


def _offline_plot_svg(source, prefix, *, standalone=False):
    """Keep static plot elements and local references only."""
    if re.search(r'<!ENTITY', source, re.IGNORECASE):
        return ''
    try:
        root = ET.fromstring(source)
    except (ET.ParseError, ValueError):
        return ''
    if root.tag not in ('svg', '{'+_SVG_NS+'}svg'):
        return ''
    ids = {node.get('id'): f'{prefix}-{i}' for i, node in enumerate(root.iter()) if node.get('id')}

    def value(raw):
        if re.fullmatch(r'[-\w\s.,%#+()]*', raw) is None:
            return None
        if re.search(r'url\s*\(', raw, re.IGNORECASE):
            match = re.fullmatch(r'url\(\s*#([^()\s]+)\s*\)', raw, re.IGNORECASE)
            return f'url(#{ids[match[1]]})' if match and match[1] in ids else None
        return raw

    def clean(node):
        tag = node.tag.removeprefix('{'+_SVG_NS+'}')
        if tag not in _SVG_TAGS:
            return None
        out = ET.Element(tag)
        for key, raw in node.attrib.items():
            if key == 'id':
                if raw in ids:
                    out.set(key, ids[raw])
            elif key in ('href', '{http://www.w3.org/1999/xlink}href'):
                if tag == 'use' and raw.startswith('#') and raw[1:] in ids:
                    out.set('href', '#'+ids[raw[1:]])
            elif key == 'style':
                declarations = []
                for rule in raw.split(';'):
                    prop, _, val = rule.partition(':')
                    prop, val = prop.strip(), val.strip()
                    if prop in _SVG_STYLE:
                        # Matplotlib may quote local font family names.
                        safe = value(val.replace('"', '').replace("'", ''))
                        if safe is not None:
                            declarations.append(f'{prop}:{safe}')
                if declarations:
                    out.set('style', ';'.join(declarations))
            elif key in _SVG_ATTRS:
                safe = value(raw)
                if safe is not None:
                    out.set(key, safe)
        out.text, out.tail = node.text, node.tail
        for child in node:
            safe = clean(child)
            if safe is not None:
                out.append(safe)
        return out

    try:
        cleaned = clean(root)
    except RecursionError:
        return ''
    if not list(cleaned):
        return ''
    cleaned.set('role', 'img')
    if standalone:
        cleaned.set('xmlns', _SVG_NS)
    return ET.tostring(cleaned, encoding='unicode')


def _plot_files(folder, patterns):
    """Only read files inside the module's own directory, including when symlinked."""
    try:
        root = folder.resolve()
        if root != folder.parent.resolve()/folder.name:
            return
    except (OSError, RuntimeError):
        return
    files = {path for pattern in patterns for path in folder.glob(pattern)}
    for path in sorted(files):
        try:
            if path.resolve().is_relative_to(root) and path.is_file():
                yield path
        except (OSError, RuntimeError):
            continue


def _read_plot(path, prefix):
    try:
        return _offline_plot_svg(path.read_text(encoding='utf-8-sig'), prefix)
    except (OSError, UnicodeError):
        return ''


def _nmr_plots(folder):
    plots = []
    for path in _plot_files(folder, ('*.svg',)):
        candidate = method = nucleus = ''
        kind, label = 'other:'+path.stem, path.stem
        if match := re.fullmatch(r'([A-Za-z0-9_-]+)_(13C|1H)_comparison', path.stem):
            method, nucleus = match.groups()
            kind, label = 'comparison', '对比图'
        elif match := re.fullmatch(r'(13C|1H)_experimental', path.stem):
            nucleus = match[1]
            kind, label = 'experiment', '实验谱'
        elif match := re.fullmatch(r'(.+)_(NMR_fast|NMR_acc|NMR_ctrl|M\d+|\d+)_(13C|1H)_simulated', path.stem):
            candidate, method, nucleus = match.groups()
            kind, label = 'simulation', '单候选模拟谱'
        svg = _read_plot(path, f'nmr-{len(plots)}')
        if svg:
            plots.append(dict(kind=kind, label=label, method=method, nucleus=nucleus,
                              candidate=candidate, name=path.stem, svg=svg))
    order = {'comparison': 0, 'experiment': 1, 'simulation': 2, 'other': 3}
    return sorted(plots, key=lambda plot: (order.get(plot['kind'], 3), plot['method'],
                                            plot['nucleus'] != '13C', plot['candidate'], plot['name']))


def _ecd_points_svg(points, candidate, method, normalized=False):
    """Plot saved curve samples only; no electronic-structure calculation or fitting."""
    clean = []
    for pair in points:
        try:
            x, y = map(float, pair)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(x) and x > 0 and math.isfinite(y):
            clean.append((x, y))
    clean.sort()
    if len(clean) < 2 or clean[0][0] == clean[-1][0]:
        return ''
    xmin, xmax = clean[0][0], clean[-1][0]
    ymin, ymax = min(0, min(y for _, y in clean)), max(0, max(y for _, y in clean))
    if ymin == ymax:
        ymin, ymax = -1, 1
    if not math.isfinite(ymax-ymin):
        return ''
    # Translate only to plot coordinates. Exported science values are untouched.
    def sy(y):
        return 318-278*((y-ymin)/(ymax-ymin))

    coordinates = ' '.join(f'{88+638*((x-xmin)/(xmax-xmin)):.2f},{sy(y):.2f}' for x, y in clean)
    title = html.escape(f'{candidate} · ECD {method} · 已保存数值（不叠加实验谱）')
    ylabel = 'Normalized ECD / a.u.' if normalized else 'Δε / L mol⁻¹ cm⁻¹'
    axes = (f'<rect x="88" y="40" width="638" height="278" fill="none" stroke="#526075"/>'
            f'<line x1="88" x2="726" y1="{sy(0):.2f}" y2="{sy(0):.2f}" stroke="#94a3b8"/>'
            f'<text x="88" y="339">{xmin:g}</text><text x="726" y="339" text-anchor="end">{xmax:g}</text>'
            f'<text x="81" y="47" text-anchor="end">{ymax:.4g}</text>'
            f'<text x="81" y="318" text-anchor="end">{ymin:.4g}</text>')
    return ('<svg width="760" height="382" viewBox="0 0 760 382" role="img">'
            '<rect width="100%" height="100%" fill="white"/><g font-family="sans-serif" fill="#1e293b">'
            f'<title>{title}</title><text x="88" y="23">{title}</text>{axes}'
            '<text x="407" y="366" text-anchor="middle">Wavelength / nm</text>'
            f'<text x="19" y="180" transform="rotate(-90 19 180)" text-anchor="middle">{ylabel}</text>'
            f'</g><polyline points="{coordinates}" fill="none" stroke="#3b5bdb" stroke-width="2"/></svg>')


def _ecd_metadata_curves(metadata):
    """Accept sampled series as records or as method → candidate → series objects."""
    curves = metadata.get('curves')
    if isinstance(curves, dict):
        curves = [dict(record, method=method, candidate=candidate)
                  for method, candidates in curves.items() if isinstance(candidates, dict)
                  for candidate, record in candidates.items() if isinstance(record, dict)]
    for record in curves if isinstance(curves, list) else ():
        if not isinstance(record, dict) or not record.get('candidate') or not record.get('method'):
            continue
        x = record.get('wavelength_nm', metadata.get('wavelength_nm'))
        if not isinstance(x, list):
            continue
        for kind, key in (('raw', 'raw_delta_epsilon'), ('display', 'display_delta_epsilon'),
                          ('normalized', 'normalized_delta_epsilon')):
            y = record.get(key)
            if isinstance(y, list) and len(y) == len(x):
                yield str(record['method']), str(record['candidate']), kind, zip(x, y)


def _ecd_plots(folder, metadata):
    labels = {'comparison': '候选叠图', 'raw': '原始谱', 'display': '显示校正谱', 'normalized': '归一化谱'}
    plots, seen = [], set()

    def append(method, candidate, kind, svg):
        key = (method, candidate, kind)
        if svg and key not in seen:
            seen.add(key)
            plots.append(dict(kind=kind, label=labels[kind], method=method, nucleus='', candidate=candidate,
                              name='-'.join(filter(None, ('ecd', method, candidate, kind))), svg=svg))

    for path in _plot_files(folder, ('all_candidates_method*.svg', '*/method*/ecd_*.svg')):
        relative = path.relative_to(folder).parts
        if len(relative) == 1:
            match = re.fullmatch(r'all_candidates_method([\w-]+)', path.stem)
            if match:
                append(match[1], '', 'comparison', _read_plot(path, f'ecd-{len(plots)}'))
        else:
            candidate, method_dir, _ = relative
            kind = path.stem.removeprefix('ecd_')
            if kind in ('raw', 'display', 'normalized') and len(method_dir) > 6:
                append(method_dir[6:], candidate, kind, _read_plot(path, f'ecd-{len(plots)}'))

    for path in _plot_files(folder, ('*/ecd_methods.svg',)):
        append('TDDFT',path.parent.name,'normalized' if metadata.get('settings',{}).get('ecd_normalize') else 'display',_read_plot(path,f'ecd-{len(plots)}'))
    # ecd.py writes numeric samples to curves.csv; metadata alone may also carry them.
    for method, candidate, kind, points in _ecd_metadata_curves(metadata):
        if (method, candidate, kind) not in seen:
            append(method, candidate, kind, _ecd_points_svg(points, candidate, method, kind == 'normalized'))
    for path in _plot_files(folder, ('*/method*/curves.csv',)):
        candidate, method_dir, _ = path.relative_to(folder).parts
        method = method_dir[6:]
        if not method or (method, candidate, 'raw') in seen:
            continue
        try:
            rows = _read_csv(path)
        except (OSError, UnicodeError, csv.Error):
            continue
        points = ((row.get('wavelength_nm'), row.get('raw_delta_epsilon')) for row in rows)
        append(method, candidate, 'raw', _ecd_points_svg(points, candidate, method))
    rank = {kind: index for index, kind in enumerate(labels)}
    return sorted(plots, key=lambda plot: (rank[plot['kind']], plot['method'], plot['candidate']))


def _recompute_residuals(data):
    rows = []
    for method, entries in data['descriptive'].items():
        for candidate, nuclei in entries.items():
            for nucleus, fit in nuclei.items():
                if 'slope' not in fit:
                    continue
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
    status = _read_json(folder/'annpra_status.json')
    summary = _read_csv(folder/'annpra_summary.csv') or _read_csv(folder/'ann_pra_table.csv')
    if status or summary:
        return {**status, 'summary': summary}
    for name in ('ann_pra_results.json', 'ann_pra.json', 'results.json'):
        data = _read_json(folder/name)
        if data:
            return data
    return {'raw': sorted(path.name for path in folder.glob('*.json'))}


def _coupling(destination):
    rows = []
    folder = destination/'module_exports'
    for name in ('J_comparison_bally.csv', 'dJ_DP4_errors.csv'):
        rows = _read_csv(folder/'coupling'/name)
        if rows:
            return rows
    for path in sorted(folder.glob('coupling*.csv')):
        rows.extend(_read_csv(path))
    return rows


def _coupling_summary(rows):
    errors = []
    for row in rows:
        value = next((row[key] for key in ('error_hz', 'abs_error_hz', 'delta_hz', 'max_abs_err_hz', 'mae_hz')
                      if row.get(key) not in (None, '')), None)
        if value is not None:
            try:
                errors.append(abs(float(value)))
            except ValueError:
                continue
    if errors:
        return '平均 |ΔJ| = {:.2f} Hz（{} 条）'.format(sum(errors)/len(errors), len(errors))
    return '{} 条记录'.format(len(rows))


# ------------------------------------------------------------------------- render
def _details(label, content, escape):
    return '<details class="report-details"><summary>'+escape(label)+'</summary>'+content+'</details>'


def _compact_table(headers, rows, escape, limit=6, row_classes=None):
    if not rows:
        return ''
    headings = ''.join('<th>'+escape(h)+'</th>' for h in headers)
    start = '<div class="aux-table"><table><thead><tr>'+headings+'</tr></thead><tbody>'
    row_classes = row_classes or ['' for _ in rows]
    cells = [
        ('<tr class="'+escape(cls)+'">' if cls else '<tr>')
        + ''.join('<td>'+escape(value)+'</td>' for value in row) + '</tr>'
        for row, cls in zip(rows, row_classes)
    ]
    def draw(items):
        return start+''.join(items)+'</tbody></table></div>'
    overview = draw(cells[:limit])
    if len(cells) <= limit:
        return overview
    return overview+_details(f'展开其余 {len(cells)-limit} 条', draw(cells[limit:]), escape)


def _conformer_section(data, escape):
    from urllib.parse import quote

    populations = data['conformer_populations']
    conformers_only = data.get('conformers_only', False)
    summary_rows, detail_panels = [], []
    for cid, (summary, population) in populations.items():
        electronic = summary['weight_model'] == 'electronic_energy_hartree'
        model = 'GFN2 电子能（未含热校正）' if electronic else 'DFT 自由能'
        if not electronic:
            if summary.get('optimization_solvation') == 'cpcm':
                model += ' · 优化 CPCM/' + str(summary['optimization_solvent'])
            elif summary.get('optimization_solvation') == 'none':
                model += ' · 气相优化'
            sp = (summary.get('orca_solvation') or {}).get('model')
            if sp == 'CPCM' and summary.get('orca_solvent'):
                model += ' · 单点 CPCM/' + str(summary['orca_solvent'])
            elif sp == 'gas':
                model += ' · 气相单点'
        root = 'module_exports/conformers/' + quote(cid, safe='') + '/'
        coverage_pct = f'{100*summary["selected_coverage"]:.1f}%'
        summary_rows.append([
            cid,
            str(summary['ensemble_size']),
            coverage_pct,
            model,
            f'{summary["exported"]} XYZ',
        ])
        rows = [[row['conformer'], f"{float(row['relative_energy_kcal_mol']):.2f}",
                 f"{float(row['full_ensemble_percent']):.1f}", _fmt(row.get('property_weight_percent')),
                 '是' if row.get('exported') == 'True' else '否'] for row in population]
        block = (f'<h3>{escape(cid)}</h3><p>{escape(model)} · {summary["temperature_K"]:.1f} K · '
                 f'{summary["ensemble_size"]} 个构象 · 已导出 {summary["exported"]} 个 XYZ，'
                 f'覆盖已计算系综布居 {coverage_pct}</p>'
                 + _compact_table(['构象', '相对能量（kcal/mol）', '系综布居（%）', '性质权重（%）', '导出 XYZ'], rows, escape)
                 + f'<p><a href="{root}populations.csv">下载完整布居表</a> · '
                 f'<a href="{root}top_conformers.xyz">下载已导出构象的 XYZ</a></p>')
        if summary.get('property_coverage') is not None:
            block += f"<p>性质计算覆盖已计算系综的 {summary['property_coverage']:.1%}。NOE 使用完整系综权重。</p>"
        if summary.get('exclusions'):
            audit = [[str(r.get('id', '')), str(r.get('attempt', '–')), str(r.get('reason', ''))] for r in summary['exclusions']]
            block += _details('筛选与重试记录', _compact_table(['构象', '尝试', '原因'], audit, escape), escape)
        detail_panels.append(block)
    head = ('<section id="conformers"><h2>构象能量与布居</h2>'
            '<p>各候选独立计算相对能量与布居，百分比以该候选已计算系综为基准。</p>')
    if conformers_only or not summary_rows:
        return head + ''.join(detail_panels) + '</section>'
    links = ' · '.join(
        f'<a href="module_exports/conformers/{quote(cid, safe="")}/populations.csv">{escape(cid)} 布居 CSV</a>'
        for cid in populations
    )
    compact = _compact_table(['候选', '有效构象数', '覆盖布居', '能量模型', '已导出'], summary_rows, escape, limit=12)
    details = _details(f'展开各候选构象能量与布居明细（共 {len(detail_panels)} 个候选）', ''.join(detail_panels), escape)
    return head + compact + (f'<p class="note">{links}</p>' if links else '') + details + '</section>'


def _ann_section(data, escape):
    ann = data['ann_pra']
    if not ann:
        return ''
    summary = ann.get('summary') or []
    if not summary:
        return ('<section id="ann-pra"><h2>ANN-PRA 结构质检</h2>'
                '<p>本次没有可显示的逐候选评分。</p></section>')
    rows = []
    classes = {'correct': '符合模型判据', 'incorrect': '模型判为存疑'}
    for entry in summary:
        state = classes.get(entry.get('annpra_classification'), '仅计算残差')
        if entry.get('outside_training_range'):
            state += ' · 有指标超出训练范围'
        cells = [entry.get('candidate', '—'), state, _fmt(entry.get('annpra_correct_class_score'), 3),
                 _fmt(entry.get('MAE_ppm')), entry.get('C_signals') or '—']
        rows.append('<tr>'+''.join('<td>'+escape(value)+'</td>' for value in cells)+'</tr>')
    table = ('<div class="aux-table"><table><thead><tr><th>候选</th><th>判读</th>'
             '<th>判为正确结构的得分</th><th>¹³C 平均误差（ppm）</th><th>信号数</th></tr></thead>'
             '<tbody>'+''.join(rows)+'</tbody></table></div>')
    note = ('<p>ANN-PRA 用 ¹³C 位移残差逐个检查候选。「判为正确结构的得分」越高，'
            '模型越认为该候选与实测谱相符；它只作结构质检参考，不是最终结论。</p>')
    return ('<section id="ann-pra"><h2>ANN-PRA 结构质检</h2>'+note+table+
            '<a href="module_exports/ann_pra/annpra_summary.csv">下载完整 ANN-PRA 数据</a></section>')


def _dp5_section(data, escape):
    scores = data.get('dp5_scores') or {}
    statuses = data.get('dp5_status') or {}
    if not scores and not statuses:
        return ''  # The legacy unevaluated state and anchor are in the summary card.
    labels = {'disabled': '本项目未启用 DP5', 'ineligible': '不适用', 'not_configured': '运行环境未配置', 'failed': '评分失败',
              'unavailable': '未能评分', 'scored': '结果文件缺失或核验未通过'}
    rows = []
    for cid in data['candidates']:
        entry = scores.get(cid)
        attempt = statuses.get(cid) or {}
        note = labels.get(attempt.get('status'), '无评分记录')
        if attempt.get('reason'):
            note += '：'+attempt['reason']
        value = (f'<a href="{escape(entry["file"])}">{entry["score"]:.3f}</a>'
                 if entry else escape(note))
        rows.append('<tr><td>'+escape(cid)+'</td><td>'+value+'</td></tr>')
    return ('<section id="dp5"><h2>DP5 单候选核对</h2>'
            '<p>各候选独立打分。这是探索性相容得分，不是概率，也没有通用的合格阈值；'
            '当前NMR_acc 的得分用于对照和查找可疑碳位点。</p>'
            '<table><thead><tr><th>候选</th><th>得分与逐碳结果</th></tr></thead><tbody>'
            +''.join(rows)+'</tbody></table></section>')


def _executive_summary(data, escape):
    def top_three(methods, priorities):
        for method in methods:
            scores = _rankings(data.get('statistics', {}).get(method) or {})
            for metric in dict.fromkeys((*priorities, *scores)):
                ranked = scores.get(metric)
                if not isinstance(ranked, dict):
                    continue
                numeric = []
                for candidate, value in ranked.items():
                    try:
                        number = float(value)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if math.isfinite(number):
                        numeric.append((candidate, number))
                if numeric:
                    return method, metric, sorted(numeric, key=lambda item: -item[1])[:3]
        return '', '', []

    dp4 = top_three(('dp4plus_NMR_acc', 'dp4plus_NMR_fast', 'dp4plus_NMR_ctrl'), ('all_combined', 'C_combined', 'H_combined'))
    sts = top_three(('sts_NMR_acc', 'sts_NMR_fast', 'sts_NMR_ctrl'), ('combined', 'C', 'C_combined'))
    probability_cards = []
    for label, (method, metric, ranked) in (('DP4+', dp4), ('STS', sts)):
        bars = []
        for rank, (candidate, probability) in enumerate(ranked, 1):
            width = min(100.0, max(0.0, probability))
            bars.append('<li class="prob-row"><span>{} · {}</span><span class="prob-track" aria-hidden="true">'
                        '<i style="width:{:.2f}%"></i></span><strong class="numeric-cell">{:.1f}%</strong></li>'.format(
                            rank, escape(candidate), width, probability))
        body = ('<span class="prob-source">方法 {} · {}</span><ol class="prob-list">{}</ol>'.format(
            escape(method.split('_', 1)[-1]), escape(metric), ''.join(bars)) if bars else '<p>暂无可用排名</p>')
        probability_cards.append('<div class="executive-metric probability-card"><b>{}</b>{}</div>'.format(
            escape(label), body))

    # The same candidate can lead several branches with different errors.
    branch, metric, leading = dp4 if dp4[2] else sts
    lead = leading[0] if leading else None
    branches = (data.get('absolute') or {}).get('branches') or {}
    absolute = branches.get(branch, {})
    if not lead or absolute.get('winner') != lead[0] or absolute.get('metric', metric) != metric:
        absolute = {}
    errors = []
    for nucleus, label in (('C', '¹³C'), ('H', '¹H')):
        mean = absolute.get(nucleus+'_CMAE')
        maximum = absolute.get(nucleus+'_CMaxErr')
        errors.append('<div class="executive-metric"><b>{}</b><p>MAE {} ppm · MaxErr {} ppm</p></div>'.format(
            escape(label), escape(_fmt(mean) if mean is not None else '—'),
            escape(_fmt(maximum) if maximum is not None else '—')))

    evaluated = [item for item in branches.values()
                 if item.get('status', 'evaluated' if 'red_line_triggered' in item else 'not_evaluated') == 'evaluated']
    if (data.get('absolute') or {}).get('candidate_set_suspect'):
        lit_status, lit_class = '触发红线', 'red'
    elif not evaluated:
        lit_status, lit_class = '尚未评估', 'neutral'
    elif len(evaluated) < len(branches):
        lit_status, lit_class = '部分评估', 'neutral'
    else:
        lit_status, lit_class = '赢家候选的绝对偏差均在阈值内', 'green'

    ann = data.get('ann_pra') or {}
    ann_rows = ann.get('summary') or []
    ann_text = '未评估'
    if ann_rows:
        ann_parts = []
        for item in ann_rows:
            cid = item.get('candidate') or ''
            score = _fmt(item.get('annpra_correct_class_score'))
            classification = item.get('annpra_classification')
            prefix = f'{cid}: ' if cid and len(ann_rows) > 1 else ''
            if classification and score != '–':
                ann_parts.append(f'{prefix}{classification} · 得分 {score} · MAE {_fmt(item.get("MAE_ppm"))} ppm')
            else:
                ann_parts.append(f'{prefix}仅计算残差 · MAE {_fmt(item.get("MAE_ppm"))} ppm')
        ann_text = ' ｜ '.join(ann_parts)
    dp5 = data.get('dp5_scores') or {}
    dp5_scored = sorted(
        ((cid, item['score']) for cid, item in dp5.items()
         if isinstance(item.get('score'), (int, float)) and math.isfinite(item['score'])),
        key=lambda pair: -pair[1],
    )
    dp5_status = data.get('dp5_status') or {}
    dp5_disabled = bool(dp5_status) and all(item.get('status') == 'disabled' for item in dp5_status.values())
    dp5_text = (' ｜ '.join(f'{cid}: {score:.3f}' for cid, score in dp5_scored) if dp5_scored else
                '未启用' if dp5_disabled else '无得分 · 见原因' if dp5_status else '历史报告未记录')

    red_lines = data.get('red_lines') or []
    if lit_class == 'red' and not red_lines:
        red_lines = ['至少一个分支的赢家触发绝对偏差红线，候选集可能不含真实结构。']
    risk_groups = [
        ('LIT-02', red_lines),
        ('构象风险', data.get('conformer_risk_warnings') or []),
        ('多氢键权重', (data.get('polyol', {}).get('weight_robustness') or {}).get('flags') or []),
        ('HALA', data.get('hala') or []),
        ('可交换质子', (data.get('exchangeable') or {}).get('warnings') or []),
        ('CH₂ 翻转', (data.get('swaps') or {}).get('warnings') or []),
    ]
    if data.get('prediction_status'):
        # Unpaired shifts have no leading candidate. Keep module caveats visible
        # and include them in the same list used by the copy-summary action.
        messages = dict.fromkeys(str(m) for _, group in risk_groups for m in group)
        messages.update(dict.fromkeys(map(str, data.get('warnings', []))))
        if not messages:
            return ''
        items = ''.join(f'<li>{escape(message)}</li>' for message in messages)
        return f'<div class="priority-risks"><ul>{items}</ul></div>'
    risk_count = sum(len(items) for _, items in risk_groups)
    risk_badges = ''.join('<li><b>{}</b><span>{}</span></li>'.format(
        escape(label), escape(str(message))) for label, items in risk_groups for message in items)
    risk_html = (
        f'<details class="report-details risk-details"><summary>高优先级风险提示（{risk_count} 条，点击展开）</summary>'
        '<div class="priority-risks"><ul>'+risk_badges+'</ul></div></details>'
        if risk_badges else '<div class="priority-risks clear"><b>高优先级风险提示</b><span>当前未发现置顶风险记录。</span></div>'
    )
    lead_label = ('领跑候选：' + escape(lead[0])) if lead else '暂无可用排名'
    if len(data.get('candidates', [])) == 1:
        lead_label = '单候选不做相对排名'
        probability_cards.clear()
        errors.clear()
    checks = ''
    if ann_rows:
        checks += '<div class="executive-metric"><b>ANN-PRA</b><p>'+escape(ann_text)+'</p></div>'
    if dp5:
        checks += '<div class="executive-metric"><b>DP5</b><p>'+escape(dp5_text)+'</p></div>'
    return ('<div class="executive-summary"><div class="executive-heading"><div><span class="eyebrow">EXECUTIVE SUMMARY</span>'
            '<h3>核心结论总览</h3><p>标定档 {} · 仅汇总已生成的评分与诊断数据。</p></div>'
            '<span class="lead-pill">{}</span></div>'
            '<div class="prob-grid">{}</div><div class="executive-grid">{}'
            '<div class="executive-metric lit-summary"><span class="lamp {}">整体可靠性提示（LIT-02）：{}</span></div>'
            '{}</div>{}</div>').format(
                escape(data.get('calibration', 'official')), lead_label, ''.join(probability_cards), ''.join(errors), lit_class, escape(lit_status),
                checks, risk_html)


def _step1(data, escape):
    cards = []
    branches = data['absolute'].get('branches') or {}
    statuses = {'not_evaluated': '尚未评估', 'no_ranking_available': '尚未评估（无可用排名）'}
    if branches:
        head = ('<table><thead><tr><th>分支</th><th>赢家</th><th>碳平均误差</th><th>碳最大误差</th>'
                '<th>氢平均误差</th><th>氢最大误差</th><th>是否超红线</th></tr></thead><tbody>'
                '<tr><td colspan="7" class="hint">误差均为定标后残差，单位 ppm；红线是预设的最大允许偏差。</td></tr>')
        body = []
        for key, record in branches.items():
            outcome = statuses.get(record.get('status'), '是' if record.get('red_line_triggered') else '否')
            body.append('<tr><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td><td>{4}</td><td>{5}</td>'
                        '<td>{6}</td></tr>'.format(
                            escape(key), escape(record.get('winner', '–')), _fmt(record.get('C_CMAE')),
                            _fmt(record.get('C_CMaxErr')), _fmt(record.get('H_CMAE')), _fmt(record.get('H_CMaxErr')),
                            outcome))
        cards.append(_details(f'查看各方法阈值检查（{len(body)} 条）',
                              head+''.join(body)+'</tbody></table>', escape))
    checks = []
    checks.append(('卤素相邻碳偏差（HALA 效应）', data['hala']))
    checks.append(('可交换质子', data['exchangeable'].get('warnings') or []))
    checks.append(('同碳两氢（CH2）高低配对提示', [str(item) for item in (data['swaps'].get('warnings') or [])]))
    for label, items in checks:
        if items:
            cards.append(_details(f'{label}（{len(items)} 条）',
                                  '<ul>'+''.join('<li>'+escape(str(item))+'</li>' for item in items)+'</ul>', escape))
    summary = _executive_summary(data, escape)
    return '<section id="step1"><h2>结果概览与预警</h2>'+summary+''.join(cards)+'</section>'


def _summary_card(rows):
    cards = []
    for nucleus, label in [('C', '¹³C'), ('H', '¹H')]:
        errs = [abs(row['residual_ppm']) for row in rows if row['nucleus'] == nucleus]
        if not errs:
            continue
        cards.append(('<div class="stat-item"><span class="stat-k">{0} MAE（{1} 信号）</span><b>{2} ppm</b></div>'
                      '<div class="stat-item"><span class="stat-k">{0} 最大偏差</span><b>{3} ppm</b></div>')
                     .format(label, len(errs), _fmt(sum(errs)/len(errs)), _fmt(max(errs))))
    return '<div class="stat-grid">'+''.join(cards)+'</div>'


def _ch_strip(heavy_info, escape):
    chips = []
    has_merged = False
    for orig in sorted(heavy_info):
        info = heavy_info[orig]
        if not info['hs']:
            continue
        if info['merged']:
            has_merged = True
        mark = '*' if info['merged'] else ''
        h_text = ('H{}'.format(info['rep_h']) if info['merged'] else info['display_h'].replace(' ', ''))
        chips.append('<span class="ch-chip"><b>{0}{1}</b>({2}): {3}{4}</span>'.format(
            escape(info['symbol']), orig, escape(info['kind']), escape(h_text), mark))
    if not chips:
        return ''
    tail = '<span class="ch-note">* 甲基 3H 兼并，仅列 1 个代表氢；亚甲基均列双氢</span>' if has_merged else '<span class="ch-note">亚甲基均列双氢，重原子与 PDB 顺序同为 1-based</span>'
    return '<div class="ch-strip"><div class="ch-title">C ↔ H 原子标号对照</div><div class="ch-chips">{0}</div>{1}</div>'.format(
        ''.join(chips), tail)


def _format_atom_cell(atoms_raw, nucleus, heavy_info, h_to_parent):
    ids = []
    for token in str(atoms_raw or '').split(';'):
        if token.strip():
            try:
                ids.append(int(token.strip()))
            except ValueError:
                pass
    if not ids:
        return str(atoms_raw or '')
    if not heavy_info:
        return ';'.join(str(i) for i in ids)
    if nucleus == 'C':
        return ' / '.join('C{}'.format(i) for i in ids)
    grouped, orphan = [], []
    by_parent = {}
    for atom_id in ids:
        parent = h_to_parent.get(atom_id)
        if parent and parent in heavy_info:
            if parent not in by_parent:
                by_parent[parent] = []
                grouped.append(parent)
            by_parent[parent].append(atom_id)
        else:
            orphan.append(atom_id)
    if grouped:
        parts = []
        for parent in grouped:
            info = heavy_info[parent]
            sub = by_parent[parent]
            if info['merged'] and len(sub) >= 3:
                parts.append('H{}（连 {}{}-{}，{}H兼并）'.format(sub[0], info['symbol'], parent, info['kind'], len(sub)))
            else:
                parts.append('{}（连 {}{}-{}）'.format('/'.join('H{}'.format(i) for i in sub), info['symbol'], parent, info['kind']))
        if orphan:
            parts.append(' / '.join('H{}'.format(i) for i in orphan))
        return '；'.join(parts)
    return ' / '.join('H{}'.format(i) for i in ids)


def _step2(data, escape):
    panels, buttons = [], []
    cand_list, method_list, has_sts = [], [], False
    descriptive = {}
    for row in data['residuals']:
        descriptive.setdefault((row['method'], row['candidate']), []).append(row)
    template_2d = None
    charges = data.get('charges', {})
    shift_labels = (data.get('shift_labels') or (data.get('noe') or {}).get('shift_labels') or
                    ((data.get('coupling') or {}).get('j_diagnostic_pairs') or {}).get('shift_labels') or {})
    display = data.get('display_signals', {})
    if (data.get('swaps') or {}).get('enabled') and not shift_labels:
        display = {}
    for candidate, geom in data['geometries'].items():
        template_2d = _heavy_template(_mol_from_geometry(geom, charges.get(candidate, 0)))
        if template_2d is not None:
            break
    for candidate in data['candidates']:
        entries = [(method, descriptive.get((method, candidate)), False) for method in data['methods']]
        entries += [(key, rows, True) for (key, cid), rows in data['sts_residuals'].items() if cid == candidate]
        for method, rows, is_sts in entries:
            if not rows:
                continue
            rows = sorted(rows, key=lambda row: abs(row['residual_ppm']), reverse=True)
            key = 'p_'+re.sub(r'\W', '_', str(candidate))+'_'+str(method)
            label = 'STS / 方法 '+method[4:] if is_sts else '方法 '+method
            buttons.append('<option value="{0}">{1} / {2}</option>'.format(
                escape(key), escape(candidate), escape(label)))
            geometry = data['geometries'].get(candidate)
            mol = _mol_from_geometry(geometry, charges.get(candidate, 0)) if geometry else None
            kept_h, target_map = _depict_target_map(mol) if mol is not None else (set(), {})
            heavy_info, h_to_parent = _ch_correspondence(mol, kept_h) if mol is not None else ({}, {})
            snapshot_method = method[4:] if is_sts else method
            if candidate not in cand_list:
                cand_list.append(candidate)
            if snapshot_method not in method_list:
                method_list.append(snapshot_method)
            if is_sts:
                has_sts = True
            atoms_by_signal = {
                row['signal']: (data['snapshot'].get((snapshot_method, candidate, row['signal']))
                                or data['snapshot'].get((None, candidate, row['signal'])) or {}).get('atoms', '')
                for row in rows}
            site_labels = {}
            if display:
                site_labels = {atom: name for (cid, atom), name in data['carbon_signals'].items()
                               if cid == candidate}
                site_labels.update({atom: name for name, mapping in data.get('model_hydrogen_labels', {}).items()
                                    for atom in mapping.get(candidate, ())})
                site_labels.update({mapping[candidate]: label for label, mapping in shift_labels.items()
                                    if candidate in mapping})
                # Method-specific snapshots take precedence over the baseline label mapping.
                site_labels.update({int(atom): display.get((snapshot_method, name), name)
                                    for name, atoms in atoms_by_signal.items()
                                    for atom in atoms.split(';') if atom.isdecimal()})
            hot, c_map, h_map, h_labels = [], {}, {}, {}
            for row in rows:
                threshold = HEAT_C if row['nucleus'] == 'C' else HEAT_H
                res_val = row['residual_ppm']
                atom_tokens = [int(a) for a in atoms_by_signal[row['signal']].split(';') if a.strip()]
                for orig_a in atom_tokens:
                    idx0 = orig_a-1
                    if abs(res_val) >= threshold:
                        hot.append(idx0)
                    if mol is not None:
                        target = target_map.get(idx0)
                        if target is not None:
                            bucket = c_map if row['nucleus'] == 'C' else h_map
                            if target not in bucket or abs(res_val) > abs(bucket[target]):
                                bucket[target] = res_val
                                if row['nucleus'] == 'H':
                                    h_labels[target] = site_labels.get(orig_a, row['signal']) if site_labels else (
                                        str(orig_a) if orig_a in kept_h else 'H{}'.format(orig_a))
            views = _heat_views(
                mol, c_map, h_map, kept_h_orig=kept_h, h_labels=h_labels,
                ch_info=heavy_info, template_2d=template_2d, site_labels=site_labels) if mol is not None else []
            if views:
                vbtns = ''.join(
                    '<button type="button" class="vbtn{0}" data-view="{1}">{2}</button>'.format(
                        ' on' if idx == 0 else '', vkey, escape(vlabel))
                    for idx, (vkey, vlabel, _) in enumerate(views))
                vstages = ''.join(
                    '<div class="svg-view" data-view="{0}"{1} data-view-label="{2}">{3}</div>'.format(
                        vkey, '' if idx == 0 else ' style="display:none"', escape(vlabel), vsvg)
                    for idx, (vkey, vlabel, vsvg) in enumerate(views))
                strip = _ch_strip(heavy_info, escape) if not site_labels else ''
                nuclei = {row['nucleus'] for row in rows}
                thresholds = ' ｜ '.join('{} 阈值 {} ppm'.format(label, value)
                                        for element, label, value in [('C', '¹³C', HEAT_C), ('H', '¹H', HEAT_H)]
                                        if element in nuclei)
                svg_card = (
                    '<div class="svg-card">'
                    '<div class="view-bar">{0}<span class="svg-export-tools">'
                    '<button type="button" class="export-svg" data-export="svg">导出 SVG</button>'
                    '<button type="button" class="export-svg" data-export="png">导出高清 PNG</button></span></div>'
                    '<div class="svg-stage">{1}</div>'
                    '<div class="legend"><div class="legend-bar"></div>'
                    '<div class="legend-labels"><span>0% 吻合</span><span>50% 关注</span><span>≥100% 达到阈值</span></div>'
                    '<div class="legend-cap">{2} · 标签为「原子标号:误差」；立体氢直标于 H，亚甲基列双氢，甲基仅列 1 代表氢</div>'
                    '</div>{3}</div>'
                ).format(vbtns, vstages, thresholds, strip)
            else:
                svg_card = '<p class="note warn">无 2D 结构（缺少 RDKit 或几何文件），仅显示残差表。</p>'
            hint = _lesion_hint(mol, atoms_by_signal, hot, escape, site_labels)
            if not hint:
                exceeds = any(abs(row['residual_ppm']) >= (HEAT_C if row['nucleus'] == 'C' else HEAT_H)
                              for row in rows)
                hint = ('<div class="note warn">有信号达到残差阈值，详见下表。</div>' if exceeds else
                        '<div class="note ok"><b>残差健康</b><p>当前候选的信号偏差均低于残差阈值。</p></div>')
            side = '<div class="diag-side">{0}{1}</div>'.format(_summary_card(rows), hint)
            table = ['<table class="sortable residual-table"><thead><tr><th>关注</th><th>信号名/归属号</th>'
                     '<th>核种</th><th>实验 δ</th><th>拟合 δ</th><th>误差 ppm</th>'
                     '<th>原子（C/H 对应标号）</th><th>模型原子号</th></tr></thead><tbody>']
            for row in rows:
                raw_atoms = atoms_by_signal[row['signal']]
                atom_ids = [int(atom) for atom in raw_atoms.split(';') if atom.strip().isdecimal()]
                atom_attr = escape(' '.join(str(atom) for atom in atom_ids))
                atom_numbers = escape('、'.join('{}{}'.format(row['nucleus'], atom) for atom in atom_ids) or '—')
                atoms_fmt = escape(_format_atom_cell(raw_atoms, row['nucleus'], heavy_info, h_to_parent))
                row_thr = HEAT_C if row['nucleus'] == 'C' else HEAT_H
                err = abs(row['residual_ppm'])
                row_cls = 'hot-row' if err >= row_thr else ('mid-row' if err >= 0.5*row_thr else '')
                table.append('<tr class="peak-row {0}" data-atoms="{1}" data-nucleus="{2}" data-hot="{3}" '
                             'data-candidate="{4}" data-signal="{5}"><td><button type="button" class="focus-toggle" '
                             'aria-label="关注峰" aria-pressed="false">☆</button></td><td>{6}</td><td>{2}</td>'
                             '<td>{7}</td><td>{8}</td><td>{9}</td><td>{10}</td><td>{11}</td></tr>'.format(
                    row_cls, atom_attr, escape(row['nucleus']), 'true' if err >= row_thr else 'false',
                    escape(candidate), escape(row['signal']),
                    escape(display.get((snapshot_method, row['signal']), row['signal'])),
                    _fmt(row['experimental_ppm']), _fmt(row['fitted_ppm']),
                    '{:+.2f}'.format(row['residual_ppm']), atoms_fmt, atom_numbers))
            table.append('</tbody></table>')
            filters = ('<div class="residual-tools" data-filter-panel="{0}" role="group" aria-label="逐峰筛选">'
                       '<button type="button" data-filter="all" class="on">全部</button>'
                       '<button type="button" data-filter="C">仅 ¹³C</button>'
                       '<button type="button" data-filter="H">仅 ¹H</button>'
                       '<button type="button" data-filter="hot">仅超阈值热点</button>'
                       '<button type="button" data-filter="focus">关注峰</button>'
                       '<label>搜索 <input type="search" data-peak-search placeholder="信号名或原子号"></label>'
                       '<span class="filter-count" aria-live="polite">{1} 条</span>'
                       '<button type="button" class="export-csv-btn" data-export-table="residuals">导出残差 CSV</button>'
                       '<span class="residual-link-status" aria-live="polite"></span></div>').format(
                           escape(key), len(rows))
            peak_details = ('<details class="report-details peak-details"><summary>展开逐峰残差（{} 条）</summary>'
                            .format(len(rows))+filters+'<div class="peak-scroll">'+''.join(table)+'</div></details>')
            panels.append(('<div class="panel" id="{}" data-candidate="{}" data-method="{}" data-branch="{}" data-label="{}"{}>'
                           '<p class="si-only panel-caption">{} / {}</p>'
                           '<div class="flex">{}<div class="diag-evidence">{}{}</div></div></div>').format(
                escape(key), escape(candidate), escape(snapshot_method), 'sts' if is_sts else 'dp4',
                escape(label), ' style="display:none"' if panels else '',
                escape(candidate), escape(label), svg_card, side, peak_details))
    if not panels:
        return '<section id="step2"><h2>第 2 步 · 2D 原子残差热力图</h2><p>没有可用的比较结果。</p></section>'
    cand_opts = ''.join(f'<option value="{escape(c)}">{escape(c)}</option>' for c in cand_list)
    method_opts = ''.join(f'<option value="{escape(m)}">{escape(m)}</option>' for m in method_list)
    branch_ctrl = (
        '<label class="report-picker">标定 <select id="step2-branch">'
        '<option value="dp4">DP4+ 拟合</option><option value="sts">STS</option></select></label>'
    ) if has_sts else ''
    if len(cand_list) > 1:
        compare_picker = f'<label class="report-picker compare-picker" id="compare-picker" hidden>对比候选 <select id="step2-compare-cand">{cand_opts}</select></label>'
    else:
        compare_picker = f'<label class="report-picker compare-picker" id="compare-picker" hidden>对比方法 <select id="step2-compare-method">{method_opts}</select></label>'
    compare_ctrl = (
        '<label class="chk compare-toggle"><input type="checkbox" id="compare-toggle"> 并排对比</label>'
        + compare_picker
        + '<select id="residual-panel-compare" hidden>{0}</select>'.format(''.join(buttons))
    ) if len(buttons) > 1 else ''
    return ('<section id="step2"><h2>2D 位点误差</h2>'
            '<p class="note">可切换综合、¹³C、¹H 和结构标号视图；开启「并排对比」可同屏对照两个候选或方法。'
            '热力图用于定位误差。</p><div class="step2-controls">'
            '<label class="report-picker">候选 <select id="step2-cand">{1}</select></label>'
            '<label class="report-picker">方法 <select id="step2-method">{2}</select></label>'
            '{3}{4}<select id="residual-panel" hidden>{0}</select></div>'
            '<div class="panel-stage" id="panel-stage"><div class="panel-primary">{5}</div>'
            '<div class="panel-compare" id="compare-slot" hidden></div></div></section>').format(
                ''.join(buttons), cand_opts, method_opts, branch_ctrl, compare_ctrl, ''.join(panels))


def _lesion_hint(mol, atoms_by_signal, hot, escape, site_labels=None):
    if not hot or mol is None:
        return ''
    groups = _clusters(hot, _neighbours(mol))
    texts = []
    for group in groups[:5]:
        labels = []
        for index in group:
            signal = next((name for name, atoms in atoms_by_signal.items() if str(index+1) in atoms.split(';')),
                          '?')
            labels.append(site_labels.get(index+1, signal) if site_labels else '原子 {}({})'.format(index+1, signal))
        texts.append('、'.join(labels)+'（相邻热点间隔 ≤2 键，可能属于同一处归属/构象异常）')
    return (
        f'<details class="report-details warn-details lesion-details">'
        f'<summary>可疑位置提示（{len(texts)} 处相邻热点，点击展开）</summary>'
        '<div class="note warn"><ul>'+''.join('<li>'+escape(text)+'</li>' for text in texts)+'</ul></div></details>'
    )


def _consensus_svg(data, escape):
    """Render an inline 2D consensus plot comparing DP4+ and STS candidate probabilities."""
    def pick(methods, priorities):
        for method in methods:
            scores = _rankings(data.get('statistics', {}).get(method) or {})
            for metric in dict.fromkeys((*priorities, *scores)):
                ranked = scores.get(metric)
                if not isinstance(ranked, dict):
                    continue
                vals = {}
                for cid, val in ranked.items():
                    try:
                        num = float(val)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if math.isfinite(num):
                        vals[cid] = num
                if vals:
                    return method.split('_', 1)[-1], metric, vals
        return '', '', {}

    dp_m, dp_k, dp_vals = pick(('dp4plus_NMR_acc', 'dp4plus_NMR_fast', 'dp4plus_NMR_ctrl'), ('all_combined', 'C_combined', 'H_combined'))
    st_m, st_k, st_vals = pick(('sts_NMR_acc', 'sts_NMR_fast', 'sts_NMR_ctrl'), ('combined', 'C', 'C_combined'))
    shared = [cid for cid in data.get('candidates', []) if cid in dp_vals and cid in st_vals]
    if len(shared) < 2:
        return ''
    w, h, pad_l, pad_r, pad_t, pad_b = 380, 220, 44, 24, 18, 34
    pw, ph = w-pad_l-pad_r, h-pad_t-pad_b
    px = lambda val: pad_l + min(100.0, max(0.0, val))/100.0*pw
    py = lambda val: pad_t + ph - min(100.0, max(0.0, val))/100.0*ph
    grid = []
    for tick in (0, 25, 50, 75, 100):
        x, y = px(tick), py(tick)
        grid.append(f'<line x1="{x:.1f}" y1="{pad_t}" x2="{x:.1f}" y2="{pad_t+ph}" stroke="#e2e8f0" stroke-width="1"/>')
        grid.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l+pw}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        grid.append(f'<text x="{x:.1f}" y="{pad_t+ph+13}" font-size="9" fill="#64748b" text-anchor="middle">{tick}</text>')
        grid.append(f'<text x="{pad_l-6}" y="{y+3:.1f}" font-size="9" fill="#64748b" text-anchor="end">{tick}</text>')
    top_x, top_y = px(70), py(100)
    dots = []
    winner = max(shared, key=lambda cid: dp_vals[cid]+st_vals[cid])
    for cid in shared:
        cx, cy = px(dp_vals[cid]), py(st_vals[cid])
        is_top = cid == winner
        fill = '#3b5bdb' if is_top else '#64748b'
        r = 5.5 if is_top else 4.0
        dx = -8 if dp_vals[cid] > 78 else 8
        anchor = 'end' if dp_vals[cid] > 78 else 'start'
        dy = 13 if st_vals[cid] > 88 else -6
        dots.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="{fill}" stroke="#fff" stroke-width="1.4">'
            f'<title>{escape(cid)}: DP4+ {dp_vals[cid]:.1f}% / STS {st_vals[cid]:.1f}%</title></circle>'
            f'<text x="{cx+dx:.1f}" y="{cy+dy:.1f}" font-size="10" font-weight="{"700" if is_top else "500"}" '
            f'fill="{fill}" text-anchor="{anchor}">{escape(cid)}</text>'
        )
    svg = (
        f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="DP4+ 与 STS 概率一致性对照">'
        f'<rect x="{top_x:.1f}" y="{top_y:.1f}" width="{px(100)-top_x:.1f}" height="{py(70)-top_y:.1f}" fill="#eef2ff" opacity=".7"/>'
        f'{"".join(grid)}'
        f'<line x1="{px(0):.1f}" y1="{py(0):.1f}" x2="{px(100):.1f}" y2="{py(100):.1f}" stroke="#94a3b8" stroke-dasharray="4 3"/>'
        f'{"".join(dots)}'
        f'<text x="{pad_l+pw/2:.1f}" y="{h-4}" font-size="10" fill="#334155" text-anchor="middle" data-en="DP4+ ({escape(dp_m)} · {escape(dp_k)}) %">DP4+ (方法 {escape(dp_m)} · {escape(dp_k)}) %</text>'
        f'<text x="12" y="{pad_t+ph/2:.1f}" font-size="10" fill="#334155" text-anchor="middle" transform="rotate(-90 12 {pad_t+ph/2:.1f})" data-en="STS ({escape(st_m)} · {escape(st_k)}) %">STS (方法 {escape(st_m)} · {escape(st_k)}) %</text>'
        f'</svg>'
    )
    return ('<div class="consensus-box"><h4>双范式共识对照（DP4+ vs STS）</h4>'
            '<p class="hint">虚线为两套概率完全一致；右上浅蓝区表示双重高支持区间。</p>'+svg+'</div>')


def _step3(data, escape):
    rows = []
    for key, entry in sorted(data['statistics'].items()):
        if not isinstance(entry, dict):
            continue
        if entry.get('status') == 'insufficient_signals':
            rows.append('<tr><td>{}</td><td colspan="4">{}</td></tr>'.format(
                escape(key), escape(entry.get('note') or '信号不足，本分支已跳过。')))
        for nucleus, state in entry.get('nuclei', {}).items():
            if state['status'] != 'scoreable' and any(r['signal_count'] for r in state['candidates'].values()):
                label = {'insufficient_signals': '信号不足', 'degenerate_zero_variance': '零方差',
                         'degenerate_zero_slope': '回归斜率为零'}.get(state['status'], '部分候选无法拟合')
                rows.append('<tr><td>{}</td><td colspan="4">{}</td></tr>'.format(
                    escape(key), escape(nucleus+' 核种未参与评分（'+label+'）')))
        for metric, per in _rankings(entry).items():
            if not isinstance(per, dict) or not per:
                continue
            ordered = sorted(per.items(), key=lambda item: -float(item[1] or 0))
            leader = ordered[0]
            rows.append('<tr><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td><td>{4}</td></tr>'.format(
                escape(key), escape(metric), escape(str(leader[0])), _fmt(leader[1]),
                escape(' / '.join('{}:{}'.format(k, _fmt(v, 1)) for k, v in ordered))))
    bally_label = '历史 dJ' if data['coupling'].get('coupling_mode') == 'legacy_dj' else 'Bally–Rablen'
    coupling_text = ' ｜ '.join(label+' '+_coupling_summary(entries)
                               for label, entries in [(bally_label, data['coupling_rows']), ('DU4', data['du4_rows'])]
                               if entries)
    pairing_labels = {'paired_experiment': '已配对实验', 'unpaired_for_sample': '多样品未配对实验',
                      'theory_only': '仅理论计算'}
    coupling = data['coupling']
    pairing = coupling.get('experiment_status', coupling.get('status'))
    coupling_state = pairing_labels.get(pairing, '已配对实验' if coupling_text else
                                        '仅理论计算' if coupling else '未启用或未生成')
    coupling_text = ' ｜ '.join(part for part in (coupling_state, coupling_text) if part)
    ecd = data['ecd']
    ecd_text = '未启用或未生成'
    if ecd:
        coverage = ecd.get('coverage') or {}
        pairing = ecd.get('experiment_status', ecd.get('status'))
        ecd_state = pairing_labels.get(pairing, '已配对实验' if ecd.get('experimental_sha256') else '仅理论计算')
        ecd_text = '{}（{} 个候选）'.format(ecd_state, len(coverage))
    table = ('<table><thead><tr><th>分支</th><th>指标</th><th>第一名</th><th>概率/得分</th>'
             '<th>排序</th></tr></thead><tbody>'+''.join(rows)+
             '</tbody></table>') if rows else '<p>没有可用的概率统计。</p>'
    leaders = []
    for key, name, priority in [('dp4plus_NMR_acc','DP4+（NMR_acc）',('all_combined','C_combined','H_combined')),
                                ('sts_NMR_acc','STS（NMR_acc）',('combined','C','C_combined'))]:
        scores = _rankings(data['statistics'].get(key) or {})
        ranked = next((scores[m] for m in priority if scores.get(m)), None)
        if not ranked:
            ranked = next((v for v in scores.values() if isinstance(v,dict) and v), None)
        if ranked:
            winner = max(ranked, key=lambda cid: float(ranked[cid] or 0))
            leaders.append([name,winner,_fmt(ranked[winner])])
    summary = ('<ul><li>JHH_fast 耦合：{0}</li><li>ECD：{1}</li></ul>'.format(
        escape(coupling_text), escape(ecd_text)))
    consensus = _consensus_svg(data, escape)
    export_btn = ('<div class="toolbar-inline"><button type="button" class="export-csv-btn" data-export-table="rankings">'
                  '导出排序 CSV</button></div>') if _can_export_rankings(data) else ''
    return ('<section id="step3"><h2>多候选排序</h2><div class="step3-grid"><div>'
            +_compact_table(['方法','首选候选','概率／得分'],leaders,escape)+summary+export_btn+'</div>'
            +consensus+'</div><details class="report-details" id="ranking-details"><summary>展开各分支和核种的完整排名</summary>'
            +table+'</details></section>')


def _population_section(data, escape):
    info=data.get('population') or {}
    if not info:
        return ''
    start='<section id="popcheck"><h2>构象布居敏感性 · NMR_fast</h2>'
    if info.get('error'):
        return start+'<p>未完成：'+escape(info['error'])+'</p></section>'
    rates={(x['candidate'],x['width'],x['method']):x for x in info['ranking']}
    def rate(x,k):
        a=rates.get((x['candidate'],x['width'],k))
        if not a:
            return '—'
        return ('★ ' if a['leader'] else '')+format(a['win'],'.1%')
    def table(width):
        rows=[]
        for x in info['summary']:
            if x['width']!=width:
                continue
            z=x.get('sc')
            interval=f"{z['p05']:.2f} ～ {z['p95']:.2f}" if z else '—'
            hydrogen=f"{x['sensitive_H']} · {x['H_sd']:.3f}" if 'H_sd' in x else '—'
            rows.append([x['candidate'],str(x['n']),rate(x,'dp'),rate(x,'sts'),interval,hydrogen])
        return _compact_table(['候选','有效构象','DP4+ 第一','STS 第一','位移异常分 P05–P95','最敏感氢 · SD / ppm'],rows,escape)
    note=f'''<p class="note">每构象自由能独立正态扰动，{info['temperature_K']:.2f} K，每档 {info['draws']} 次。★ 为原第一名，百分数为扰动后独占第一的比例，不是正确概率。固定归属，仅覆盖已算构象。单构象无法评估自身布居波动，单候选不排名。域外异常分仅供探索。</p>'''
    return (start+note+'<h3>标准差 0.5 kcal/mol</h3>'+table(.5)
            +_details('查看 0.3 与 1.0 kcal/mol 对照','<h3>0.3 kcal/mol</h3>'+table(.3)+'<h3>1.0 kcal/mol</h3>'+table(1.),escape)
            +'<p>逐峰与 CH₂ 区间、可用的 J 表见 module_exports/population。</p></section>')


def _stereocheck_section(data, escape):
    sc = data.get('stereocheck') or {}
    if any(x.get('version')=='0.3' for x in sc.values()):
        from stereocheck_v03 import report_section
        return report_section(sc,escape,_compact_table)
    if not sc:
        return ''
    rows, notes = [], []
    for cid in data.get('candidates') or list(sc):
        item = sc.get(cid)
        if not item:
            continue
        if item.get('status') != 'ok':
            rows.append([cid, '—', '未运行', '—', '—', '—', '—', item.get('reason') or '跳过'])
            continue
        d = item.get('domain') or {}
        diag = item.get('diagnostics') or {}
        jc = item.get('j_check')
        anom = '未打分' if item.get('anomaly') is None else f"{item['anomaly']:.2f}"
        ann_txt = (
            f"C {diag.get('C_r2', 0):.2f}/{diag.get('C_rmse', 0):.2f} · "
            f"H {diag.get('H_r2', 0):.2f}/{diag.get('H_rmse', 0):.2f}"
        )
        dp5_txt = f"{diag.get('tail95_count', 0)} 峰" + (
            f"（{', '.join(diag.get('tail95_signals', [])[:3])}）" if diag.get('tail95_count') else ''
        )
        j_txt = (
            ("仅提示 " if jc.get("advisory_only") else "明确 ³J ") + f"max {jc['max_abs_err_hz']:.2f} Hz" + (f" (+{jc['penalty']:.2f})" if jc.get('penalty') else '')
            if jc else '未提供（不扣分）'
        )
        ch = '、'.join(f"C{p['atom']}" for p in (item.get('challenge_centers') or [])) or '—'
        dom_txt = '主力域' if d.get('in_domain') else f"域外（环{d.get('largest_ring')}/旋{d.get('rotors')}）"
        rows.append([cid, dom_txt, item.get('verdict', '—'), anom, ann_txt, dp5_txt, j_txt, ch])
        warn = '；'.join(item.get('warnings') or [])
        notes.append(f"<li><strong>{escape(cid)}</strong>：{escape(item.get('action', ''))}"
                     + (f" <span class='muted'>[{escape(warn)}]</span>" if warn else '') + '</li>')
    if not rows:
        return ''
    headers = ['候选', '适用域', '主判定', '异常分', '线性拟合 (R²/RMSE)', '先验 95% 尾外', 'J 耦合核查', '建议核查']
    detail = _details('展开 StereoCheck 行动建议与告警明细', '<ul>' + ''.join(notes) + '</ul>', escape) if notes else ''
    return (
        '<section id="stereocheck"><h2>StereoCheck 单候选复核（NMR_fast）</h2>'
        + '<p class="note">白盒 6 特征模型（仅对刚性/半刚性小环系分档，柔性/大环仅展示域外探索分，无判定阈值）；'
          '线性拟合形态与 STX150/STS2020 经验先验尾外峰数仅供辅助诊断（非原始 ANN-PRA 神经网络或 DP5 模型），'
          '异常分越低越一致，不代表结构正确概率。</p>'
        + _compact_table(headers, rows, escape, limit=12)
        + detail
        + '</section>'
    )


def _auxiliary(data, escape):
    noe, j = data.get('noe') or {}, data['coupling'].get('j_diagnostic_pairs') or {}
    j_pairs = data.get('j_pairs') or []
    measured=[r for r in data.get('coupling_rows',[]) if 'bally_j_hz' in r]
    j_signal_rows = data.get('j_signal_rows') or []
    has_couplings = bool(noe or j or j_pairs or measured or j_signal_rows)
    if not (has_couplings or data.get('ch2_audit') or data.get('ch2_crossings')):
        return ''

    def table(headers, rows):
        return _compact_table(headers, rows, escape)

    heading = 'J 耦合与 NOE' if has_couplings else 'CH₂ 归属与审计'
    parts = [f'<section id="couplings"><h2>{heading}</h2>']
    labels = data.get('carbon_signals', {})
    reference = (data.get('input_hydrogen_alignment') or {}).get('reference_candidate')
    reference = reference or next(iter(data.get('candidates', [])), None)
    shift_labels = noe.get('shift_labels') or j.get('shift_labels') or {}
    model_numbering = noe.get('model_numbering') or j.get('model_numbering')

    def signal_label(value):
        if model_numbering:
            return value
        def replace(match):
            atom = int(match[1])
            signal = labels.get((reference, atom))
            return signal or '位点未归属'
        if shift_labels:
            value = re.sub(r'H\d+\(C(\d+)\)', lambda match: replace(match)+'-H', value)
            return re.sub(r'C(\d+)_Me\([^)]*\)', lambda match: replace(match)+'-Me', value)
        value = re.sub(r'(?<=\()C(\d+)(?=\))', replace, value)
        return re.sub(r'\bC(\d+)(?=_Me\b|_Me\()', replace, value)

    def _conf_text(row):
        conf = row.get('ch2_order_confidence') or ''
        if not conf:
            return '–'
        delta = row.get('ch2_delta_ppm_min')
        delta_txt = f'Δδ={_fmt(delta, 2)} ppm' if delta not in ('', None) else ''
        if conf == 'low':
            return f'低·降权（{delta_txt or "跨方法/近简并"}）'
        if conf == 'locked':
            return '已锁定物理归属'
        return f'高（{delta_txt}）' if delta_txt else '高'

    notes = {note for relation, note in [(noe.get('isomer_relation'), noe.get('alignment_note')),
                                         (j.get('isomer_relation'), j.get('note'))]
             if relation and relation.startswith('regioisomer_') and note}
    for note in sorted(notes):
        parts.append('<p class="note warn"><strong>不同连接方式异构体的原子对应</strong> '+escape(note)+'</p>')
    if measured:
        parts.append('<h3>JHH_fast 逐对实验比较</h3>')
        parts.append(table(['候选','氢对','键程','模式','实验 Hz','FC Hz','预测 Hz','误差 Hz'],
            [[r['candidate'],r['signal'],r['bond_count'],'带符号' if r['mode']=='signed' else '绝对值',
              *[_fmt(r.get(k),3) for k in ('experimental_hz','fc_raw_hz','bally_j_hz','error_hz')]] for r in measured]))
    if j_signal_rows:
        parts.append('<h3>实验 vs 计算 ³J/²J 耦合常数（按信号对比）</h3>')
        parts.append(_compact_table(
            ['候选', '信号', '实测 J (Hz)', '计算匹配 J (Hz)', '匹配氢对', '平均 |ΔJ|', '最大 |ΔJ|', '状态'],
            [[r.get('candidate', ''), r.get('signal', ''), r.get('exp_j_hz', ''), r.get('calc_j_hz', ''),
              r.get('matched_partners', ''), _fmt(r.get('mae_hz'), 2), _fmt(r.get('max_abs_err_hz'), 2),
              r.get('status', '')] for r in j_signal_rows],
            escape,
            row_classes=['low-conf-row' if r.get('status') == '显著冲突' else '' for r in j_signal_rows],
        ))
    if j_pairs:
        cids = j.get('candidates') or [key[:-5] for key in j_pairs[0] if key.endswith('_J_hz')]
        top = j_pairs if shift_labels else [row for track in ('³J_HH', '²J_HH') for row in
                                           [r for r in j_pairs if r.get('track') == track][:5]]
        has_j_opt_a = any(r.get('ch2_order_confidence') for r in top)
        j_headers = ['J 氢对', '键程', 'ΔJ (Hz)', *[cid+' J (Hz)' for cid in cids], '类别复核']
        if has_j_opt_a:
            j_headers.extend(['CH₂ 位移差置信度', '空间物理对照'])
        j_rows, j_cls = [], []
        for r in top:
            row_cells = [signal_label(r['signal']), r['track'], _fmt(r['delta_j_max_hz']),
                         *[_fmt(r.get(cid+'_J_hz')) for cid in cids],
                         '核对 DU4 类别' if r.get('needs_class_review') == 'True' else '–']
            if has_j_opt_a:
                row_cells.extend([_conf_text(r), r.get('spatial_j_summary') or '–'])
            j_rows.append(row_cells)
            j_cls.append('low-conf-row' if r.get('ch2_order_confidence') == 'low' else '')
        parts.append(_details(
            f'展开 J 耦合理论诊断对（{len(top)} 对）',
            _compact_table(j_headers, j_rows, escape, row_classes=j_cls),
            escape,
        ))
    if noe:
        noe_blocks = []
        ref = next((row for row in data.get('noe_references', []) if row.get('is_selected') == 'True'),
                   noe.get('reference') or {})
        if ref:
            level = '暂定内标' if ref.get('reference_status') == 'provisional_reference' else '推荐内标'
            noe_blocks.append(f'<p>{level} · {escape(signal_label(ref.get("signal", "")))} · r<sub>std</sub> = '
                              f'{_fmt(ref.get("r_std_angstrom"), 2)} Å</p>')
        elif noe['status'] == 'no_hh_pairs':
            noe_blocks.append('<p class="note">候选缺少完整构象或可用氢对。</p>')
        else:
            noe_blocks.append('<p>暂无公共短距 1H–1H 内标。表中保留有效距离。</p>')
        if noe.get('experiment_status') == 'unpaired_for_sample':
            noe_blocks.append('<p class="note">本样品未配对 NOE 实验，以下为理论距离。</p>')
        noe_cids = list(noe.get('weight_model') or {})
        shown_noe = [r for i, r in enumerate(data.get('noe_pairs') or []) if shift_labels or i < 10]
        has_noe_opt_a = any(r.get('ch2_order_confidence') for r in shown_noe)
        noe_headers = ['NOE 氢对', 'Δr (Å)', *[cid+' r_eff (Å) / I_rel' for cid in noe_cids]]
        if has_noe_opt_a:
            noe_headers.extend(['CH₂ 位移差置信度', '空间物理对照'])
        noe_rows, noe_cls = [], []
        for r in shown_noe:
            row_cells = [signal_label(r['signal']), _fmt(r['delta_r_angstrom']),
                         *[f'{_fmt(r.get(cid+"_r_eff_angstrom"))} / {_fmt(r.get(cid+"_relative_intensity"), 2)}'
                           for cid in noe_cids]]
            if has_noe_opt_a:
                row_cells.extend([_conf_text(r), r.get('spatial_r_summary') or '–'])
            noe_rows.append(row_cells)
            noe_cls.append('low-conf-row' if r.get('ch2_order_confidence') == 'low' else '')
        noe_blocks.append(_compact_table(noe_headers, noe_rows, escape, row_classes=noe_cls))
        comparisons = noe.get('comparison') or {r['candidate']: r for r in data.get('noe_comparison', [])}
        noe_blocks.append(table(['候选', '过零拟合 R²', '距离平均相对误差 (%)'],
                                [[cid, _fmt(r.get('R2'), 2), _fmt(r.get('mean_rel_error_percent'), 1)]
                                 for cid, r in comparisons.items()]))
        if data.get('noe_comparison'):
            parts.append('<h3>NOE 逐对实验比较</h3>')
            parts.append(table(['候选','氢对','内标','实测强度','拟合强度','计算距离 Å','内标换算 Å','距离误差 Å'],
                [[r['candidate'],r['signal'],'是' if r.get('is_reference')=='True' else '否',
                  *[_fmt(r.get(k),2) for k in ('experimental_intensity','predicted_intensity','r_calc_angstrom','r_exp_from_ref_angstrom','distance_error_angstrom')]]
                 for r in data['noe_comparison']]))
        parts.append(_details(f'展开 NOE 理论空间距离（{len(shown_noe)} 对）', ''.join(noe_blocks), escape))
    ch2_inner, shown_audit = [], []
    pairing_mode = data.get('ch2_pairing') or ('shift_rank' if shift_labels else '')
    if shift_labels or pairing_mode:
        mode_desc = {
            'strict_assigned': '严守输入物理归属（strict_assigned，不按计算位移重排）',
            'min_mae_legacy': '兼容旧版几何最小 MAE 交换（min_mae_legacy）',
            'shift_rank': '按各方法自身计算位移高低独立配对（shift_rank）',
        }.get(pairing_mode, '按位移排序配对')
        locked_txt = '、'.join(f'C{c}' for c in (data.get('locked_ch2_carbons') or []))
        lock_note = f'已锁定物理归属位点：{escape(locked_txt)}。' if locked_txt else ''
        ch2_inner.append(f'<p>CH₂ 配对策略：{escape(mode_desc)}。{lock_note}'
                         '位移、J 与 NOE 共用基准模型碳号标签（C3-Ha 较高、C3-Hb 较低）；'
                         '两氢计算位移差 &lt; 0.20 ppm 或跨方法高低序相反时标为「低·降权」并排在真差异之后。</p>')
        if data.get('ch2_experimental_peaks'):
            ch2_inner.append('<p><a href="ch2_experimental_peaks.csv">同编号实验位移及来源</a></p>')
    unresolved = set(noe.get('unresolved_ch2', ())) | set(j.get('unresolved_ch2', ()))
    if unresolved:
        ch2_inner.append('<p>无法区分高低位移：'+escape('、'.join(sorted(unresolved)))+'。</p>')
    audit_rows = data.get('ch2_audit') or []
    if audit_rows:
        audit_methods = sorted({r.get('method', '') for r in audit_rows if r.get('method')})
        primary_audit_method = select_primary_method(audit_methods) if audit_methods else ''
        shown_audit = [r for r in audit_rows if not primary_audit_method or r.get('method') == primary_audit_method]
        ch2_inner.append('<h3>CH₂ 交换不变审计（中心位移与裂分间隔）</h3>')
        ch2_inner.append(_compact_table(
            ['方法', '候选', '碳', '高低信号', '中心误差 ppm', '间隔误差 ppm', '原始 MAE', '高低配对 MAE'],
            [[r.get('method', ''), r.get('candidate', ''), 'C'+str(r.get('carbon_atom', '')),
              f"{r.get('exp_high_signal', '')} / {r.get('exp_low_signal', '')}",
              _fmt(r.get('center_error_ppm'), 3), _fmt(r.get('gap_error_ppm'), 3),
              _fmt(r.get('assigned_mae_ppm'), 3), _fmt(r.get('ranked_mae_ppm'), 3)]
             for r in shown_audit],
            escape, limit=8))
    if ch2_inner:
        ch2_summary = (f'CH₂ 归属配对策略与交换不变审计（{len(shown_audit)} 条，点击展开）'
                       if shown_audit else 'CH₂ 归属与配对策略（点击展开）')
        parts.append(f'<details class="report-details ch2-details"><summary>{escape(ch2_summary)}</summary>'
                     f'<div class="ch2-details-body">{"".join(ch2_inner)}</div></details>')
    crossings = data.get('ch2_crossings') or []
    if crossings:
        items = []
        for c in crossings:
            tag = '【低置信度】' if c.get('low_confidence_order') else ('【候选间空间翻转·宜用J/NOE复核】' if c.get('cross_candidate_flip') else '')
            m_tag = f"[{c.get('method')}] " if c.get('method') else ''
            items.append(f"{m_tag}{c.get('candidate')} {c.get('label')}：输入原子 {c.get('assigned_atom')} ≠ 位移秩原子 {c.get('shift_ranked_atom')}{' ' + tag if tag else ''}")
        parts.append(
            f'<details class="report-details warn-details crossing-details">'
            f'<summary>同碳两氢编号交叉与翻转提示（{len(crossings)} 条，点击展开）</summary>'
            '<div class="note warn"><strong>同碳两氢编号交叉与翻转提示</strong>：下列位点输入的初始原子顺序与计算位移高低顺序不一致。'
            '在 shift_rank 模式下评分已按各方法自身高低对正（Ha↔Ha），原始物理归属保留在 ch2_shift_audit.csv。'
            '若某位点已有明确 J / NOESY 立体证据，请在 project.ini 设置 locked_ch2_sites（或在归属表 ch2_lock 列填 true）锁定物理原子，详见 docs/CH2_PAIRING_AND_DIAGNOSTICS.md。'
            '<ul>'+''.join('<li>'+escape(t)+'</li>' for t in items)+'</ul></div></details>')
    parts.append('</section>')
    return ''.join(parts)


def _parse_spectrum_svg(svg_text):
    """Extract (xmin, xmax, field_label, colour, points) from a single-trace spectrum.py SVG."""
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError:
        return None
    frame = None
    for node in root.iter('rect'):
        if node.get('fill') == 'none' and node.get('stroke') in ('#333333', '#333'):
            frame = node
            break
    if frame is None:
        return None
    try:
        left = float(frame.get('x', ''))
        top = float(frame.get('y', ''))
        width = float(frame.get('width', ''))
        plot_height = float(frame.get('height', ''))
    except ValueError:
        return None
    if width <= 100 or plot_height <= 50:
        return None
    ticks = []
    for node in root.iter('text'):
        if node.get('text-anchor') != 'middle':
            continue
        try:
            tx = float(node.get('x', ''))
            ty = float(node.get('y', ''))
            ppm = float((node.text or '').strip())
        except ValueError:
            continue
        if top + plot_height < ty < top + plot_height + 36:
            ticks.append((ppm, tx))
    if len(ticks) < 2:
        return None
    ticks.sort(key=lambda item: item[0])
    ppm1, px1 = ticks[0]
    ppm2, px2 = ticks[-1]
    if ppm1 == ppm2 or abs(px1 - px2) < 1e-6:
        return None
    span = (ppm2 - ppm1) * width / (px1 - px2)
    if not (math.isfinite(span) and span > 0):
        return None
    xmax = ppm1 + (px1 - left) / width * span
    xmin = xmax - span
    field_label = ''
    for node in root.iter('text'):
        text = ''.join(node.itertext())
        match = re.search(r'\(([^)]*MHz)\)', text)
        if match:
            field_label = match.group(1)
            break
    polylines = list(root.iter('polyline'))
    if len(polylines) != 1:
        return None
    raw_pts = []
    for pair in (polylines[0].get('points') or '').split():
        xs, _, ys = pair.partition(',')
        if not ys:
            continue
        try:
            px, py = float(xs), float(ys)
        except ValueError:
            continue
        ppm = xmax - (px - left) / width * span
        y_norm = max(0.0, min(1.15, (top + plot_height - py) / plot_height * 1.05))
        raw_pts.append((ppm, y_norm))
    if len(raw_pts) < 3:
        return None
    # Compress collinear flat baseline runs while keeping every peak detail exact.
    compact = []
    last_idx = len(raw_pts) - 1
    for i, pt in enumerate(raw_pts):
        if (i == 0 or i == last_idx or pt[1] > 0.0005
                or raw_pts[i - 1][1] > 0.0005 or raw_pts[i + 1][1] > 0.0005):
            compact.append(pt)
    return {
        'xmin': xmin, 'xmax': xmax, 'field_label': field_label,
        'colour': polylines[0].get('stroke') or '#1f5fa8', 'points': compact,
    }


def _render_nmr_comparison_svg(nucleus, traces, xmin, xmax, field_label, title, escape, interactive_overlay=False):
    """Render an aligned SVG comparing multiple NMR traces on one shared ppm scale."""
    svg_width = 1240
    top_offset = max(offset for _, _, _, offset, _ in traces)
    height = 430 + int(round(150.0 / 1.15 * top_offset)) if top_offset else 430
    left, right, top, bottom = 78, 28, 42, 52
    width = svg_width - left - right
    plot_height = height - top - bottom
    span = xmax - xmin
    if span <= 0:
        return ''
    ymax = max(1.0 + offset for _, _, _, offset, _ in traces) * 1.05
    step = 0.5 if nucleus == '1H' else 20.0
    while span / step < 3 and step > 0.05:
        step /= 2.0
    ticks = []
    cur = math.floor(xmin / step) * step
    while cur <= xmax + 1e-9:
        if cur >= xmin:
            ticks.append(round(cur, 6))
        cur += step

    def fmt_tick(val):
        text = f'{val:.2f}'.rstrip('0').rstrip('.')
        return '0' if text == '-0' else text

    parts = [
        f'<svg width="{svg_width}" height="{height}" viewBox="0 0 {svg_width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{left}" y="24" font-family="Arial" font-size="17" fill="#111111">{escape(title)}</text>',
        f'<rect x="{left}" y="{top}" width="{width}" height="{plot_height}" fill="none" stroke="#333333" stroke-width="1.2"/>',
    ]
    for tick in ticks:
        px = left + (xmax - tick) / span * width
        parts.append(f'<line x1="{px:.2f}" y1="{top}" x2="{px:.2f}" y2="{top+plot_height}" stroke="#cccccc" stroke-width="0.8"/>')
        parts.append(f'<text x="{px:.2f}" y="{top+plot_height+22}" font-family="Arial" font-size="12" fill="#333333" text-anchor="middle">{fmt_tick(tick)}</text>')
    for label, pts, colour, offset, is_calc in traces:
        poly_pts = ' '.join(
            f'{left + (xmax - ppm) / span * width:.2f},{top + plot_height - ((y + offset) / ymax * plot_height):.2f}'
            for ppm, y in pts
        )
        line = f'<polyline points="{poly_pts}" fill="none" stroke="{escape(colour)}" stroke-width="1.7" stroke-linejoin="round"/>'
        if interactive_overlay and is_calc and offset > 0:
            shift_px = offset / ymax * plot_height
            parts.append(f'<g class="nmr-overlay-shift" data-shift-y="{shift_px:.2f}">{line}</g>')
        else:
            parts.append(line)
    for index, (label, _, colour, _, _) in enumerate(traces):
        y = top + 18 + index * 17
        parts.append(f'<rect x="{left+12}" y="{y-4}" width="12" height="3" fill="{escape(colour)}"/>')
        parts.append(f'<text x="{left+30}" y="{y}" font-family="Arial" font-size="13" fill="{escape(colour)}">{escape(label)}</text>')
    axis_unit = f'δ / ppm ({field_label})' if field_label else 'δ / ppm'
    parts.append(f'<text x="{left+width/2}" y="{height-12}" font-family="Arial" font-size="14" fill="#111111" text-anchor="middle">{escape(axis_unit)}</text>')
    parts.append(f'<text x="18" y="{top+plot_height/2}" font-family="Arial" font-size="14" fill="#111111" transform="rotate(-90 18 {top+plot_height/2})">intensity (a.u.)</text>')
    parts.append('</svg>')
    return ''.join(parts)


def _enhance_spectra_plots(plots, escape):
    """Ensure comparisons include experimental spectra and add candidate-vs-experiment views."""
    exp_parsed = {}
    for plot in plots:
        if plot['kind'] == 'experiment':
            parsed = _parse_spectrum_svg(plot['svg'])
            if parsed:
                exp_parsed[plot['nucleus']] = parsed
    if not exp_parsed:
        return plots
    sim_parsed = {}
    for plot in plots:
        if plot['kind'] == 'simulation':
            parsed = _parse_spectrum_svg(plot['svg'])
            if parsed:
                sim_parsed[(plot['method'], plot['nucleus'], plot['candidate'])] = parsed
    if not sim_parsed:
        return plots
    enhanced = []
    for plot in plots:
        item = dict(plot)
        if item['kind'] == 'comparison':
            exp = exp_parsed.get(item['nucleus'])
            cands = [(cand, parsed) for (method, nucleus, cand), parsed in sorted(sim_parsed.items())
                     if method == item['method'] and nucleus == item['nucleus']]
            if exp and cands:
                if 'experimental' not in item['svg'].lower():
                    xmin = min(exp['xmin'], *(p['xmin'] for _, p in cands))
                    xmax = max(exp['xmax'], *(p['xmax'] for _, p in cands))
                    field = exp['field_label'] or cands[0][1]['field_label']
                    traces = [('实验谱 Experiment (first order)', exp['points'], '#111111', 0.0, False)]
                    for idx, (cid, parsed) in enumerate(cands, 1):
                        traces.append((cid, parsed['points'], parsed['colour'], idx * 1.12, True))
                    rebuilt = _render_nmr_comparison_svg(
                        item['nucleus'], traces, xmin, xmax, field,
                        f'Simulated {item["nucleus"]} NMR vs Experiment (branch {item["method"]})', escape)
                    if rebuilt:
                        item['svg'] = rebuilt
                item['label'] = '对比图（全部候选 + 实验谱）'
        enhanced.append(item)
    for (method, nucleus, candidate), parsed in sorted(sim_parsed.items()):
        exp = exp_parsed.get(nucleus)
        if not exp:
            continue
        xmin = min(exp['xmin'], parsed['xmin'])
        xmax = max(exp['xmax'], parsed['xmax'])
        field = exp['field_label'] or parsed['field_label']
        traces = [
            ('实验谱 Experiment (first order)', exp['points'], '#111111', 0.0, False),
            (f'{candidate} (branch {method})', parsed['points'], parsed['colour'], 1.08, True),
        ]
        svg = _render_nmr_comparison_svg(
            nucleus, traces, xmin, xmax, field,
            f'{candidate} vs Experiment {nucleus} NMR (branch {method})', escape, interactive_overlay=True)
        if svg:
            enhanced.append(dict(
                kind='vs_exp', label='单候选 vs 实验谱', method=method, nucleus=nucleus,
                candidate=candidate, name=f'{candidate}_{method}_{nucleus}_vs_exp', svg=svg,
            ))
    order = {'comparison': 0, 'vs_exp': 1, 'experiment': 2, 'simulation': 3, 'other': 4}
    return sorted(enhanced, key=lambda plot: (order.get(plot['kind'], 4), plot['method'],
                                              plot['nucleus'] != '13C', plot['candidate'], plot['name']))


def _plot_caption(plot):
    return ' · '.join(filter(None, (plot['label'], plot['method'], plot['nucleus'], plot['candidate'])))


def _publish_plots(destination, data):
    """Export only displayed figures, never arbitrary files from the raw module directories."""
    folder = destination/'report_plots'
    links = []
    for kind, plots in (('nmr', data['spectra_plots']), ('ecd', data['ecd_plots'])):
        for i, plot in enumerate(plots, 1):
            stem = f'{kind}-{i}'
            svg = _offline_plot_svg(plot['svg'], stem, standalone=True)
            if not svg:
                raise ValueError('Cannot export static report plot: ' + stem)
            if not links:
                folder.mkdir()
            path = folder/(stem+'.svg')
            with path.open('xb') as stream:
                stream.write(svg.encode('utf-8'))
            links.append((path.relative_to(destination).as_posix(), f'{kind.upper()} {i} · {_plot_caption(plot)}'))
    return links


def _plot_section(anchor, title, plots, escape, detail=''):
    if not plots:
        return ''
    filters = [('kind', '视图'), ('method', '方法'), ('nucleus', '核种'), ('candidate', '候选')]
    controls = []
    for key, label in filters:
        if not any(plot[key] for plot in plots):
            continue
        initial = plots[0][key]
        text = plots[0]['label'] if key == 'kind' else initial or '不适用'
        controls.append(f'<label>{label} <select data-plot-filter="{key}">'
                        f'<option value="{escape(initial)}">{escape(text)}</option></select></label>')
    overlay_ctrl = ('<label class="chk spectra-overlay-toggle" hidden>'
                    '<input type="checkbox" data-spectra-overlay> 同基线叠合（实验谱 vs 候选）</label>'
                    ) if anchor == 'spectra' and any(p.get('kind') == 'vs_exp' for p in plots) else ''
    figures = []
    for i, plot in enumerate(plots):
        attributes = ' '.join(f'data-{key}="{escape(plot[key])}"' for key in ('kind', 'method', 'nucleus', 'candidate', 'name', 'label'))
        caption = _plot_caption(plot)
        # Large inactive SVGs stay inert until selected; only the current SVG belongs to the live DOM.
        graph = plot['svg'] if i == 0 else '<template>'+plot['svg']+'</template>'
        figures.append(f'<figure class="spectrum-figure" {attributes}{" hidden" if i else ""}>'
                       f'{graph}<figcaption>{escape(caption)}</figcaption></figure>')
    return (f'<section id="{anchor}" class="spectrum-section"><h2>{title}</h2>{detail}'
            '<div class="spectrum-controls">'+''.join(controls)+overlay_ctrl
            +'<span class="svg-export-tools"><button type="button" data-export="svg">导出 SVG</button>'
            '<button type="button" data-export="png">导出高清 PNG</button></span></div>'
            +''.join(figures)+'</section>')


def _ecd_report_detail(metadata, escape):
    from ecd_compare import html
    state = metadata.get('experiment_status') or metadata.get('status')
    pairing = {'paired_experiment': '已配对实验', 'unpaired_for_sample': '本样品未配对实验',
               'theory_only': '仅理论计算'}.get(state)
    if pairing is None:
        pairing = ('已配对实验' if metadata.get('experimental_sha256') else
                   '仅理论计算' if state == 'ecd_exports_complete' else '未记录')
    coverage = metadata.get('coverage')
    values = []
    for candidate, fraction in coverage.items() if isinstance(coverage, dict) else ():
        try:
            fraction = float(fraction)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 <= fraction <= 1:
            values.append(f'{escape(candidate)} <b class="numeric-cell">{fraction:.1%}</b>')
    return ('<p class="note">实验配对状态：'+pairing+'<br>构象覆盖率（已计算系综内）：'
            +(' · '.join(values) or '未记录')+'</p>'+html(metadata,escape))


DESIGN_TOKENS = """
:root {
  --bg:#f6f7fb; --surface:#fff; --surface-muted:#f8fafc;
  --ink:#1e293b; --muted:#526075; --border:#dbe3ef; --border-strong:#cbd5e1;
  --accent:#3b5bdb; --accent-ink:#294d9f; --accent-soft:#eef2ff;
  --ok:#166534; --ok-soft:#ecfdf5; --warn:#92400e; --warn-soft:#fff7ed;
  --danger:#991b1b; --danger-soft:#fff1f2;
  --space-1:4px; --space-2:8px; --space-3:12px; --space-4:16px; --space-5:24px;
  --radius-sm:7px; --radius-card:10px; --shadow-card:0 1px 6px rgba(15,23,42,.08);
  --font-ui:"Segoe UI","Microsoft YaHei",sans-serif;
  --font-number:"Cascadia Mono",Consolas,monospace;
}
.numeric-cell{font-family:var(--font-number);font-variant-numeric:tabular-nums;text-align:right}
"""


def _v62_section(data, escape):
    if not data.get('v62'):
        return ''
    rows = []
    review = (data.get('polyol') or {}).get('weight_robustness', {})
    for cid, item in data['v62'].items():
        flags = list(item['flags']) + [key for key in ('weight_sensitive', 'scaled_combined_conflict')
                                       if review.get(key)]
        counts = ' → '.join(str(item[k]) for k in ('ensemble_total', 'B2', 'GFN2', 'D', 'A', 'valid', 'K'))
        gap = item['deltaG_proxy_N']
        gap_text = f'{gap:.2f}' if gap is not None else '不可用'
        bins = ''.join(f'<td>{item["HB_populations"][k]:.1%}</td>' for k in ('0', '1', '2+'))
        rows.append(f'<tr><td>{escape(cid)}</td><td>{escape(counts)}</td><td>{gap_text}</td>'
                    f'<td>{item["coverage"]:.1%}</td>{bins}'
                    f'<td style="color:#b42318"><strong>{escape(", ".join(flags))}</strong></td></tr>')
    return ('<section class="card"><h2>V6.2 构象与权重审计</h2><table><thead><tr><th>候选</th>'
            '<th>CREST → B2 → GFN2 → D 起点 → A 去重 → 有效 → NMR</th><th>ΔG 代理 N</th>'
            '<th>屏蔽覆盖</th><th>氢键 0</th><th>氢键 1</th><th>氢键 2+</th><th>需复核</th>'
            '</tr></thead><tbody>'+''.join(rows)+'</tbody></table>'
            '<p>氢键占比按全部有效热态计算。代理能隙低于 2 kcal/mol 提示预算可能不足。'
            '低能虚频补救失败、扰动胜率低于 80% 或碳谱两种评分头名冲突时，请复核结论。</p></section>')


def _polyol_section(data, escape):
    polyol = data.get('polyol') or {}
    if not polyol:
        return ''
    result = polyol['weight_robustness']
    status = {'pass': '通过稳健性筛查', 'warning': '需复核', 'not_evaluated': '未评估'}[result['status']]
    notes = list(result.get('notes', []))
    if 'reason' in result:
        notes.append(result['reason'])
    mc = result.get('perturbation') or {}
    if mc:
        h_counts = '、'.join(f'{c} {n}' for c, n in result['h_signal_count'].items()) or '0'
        nuclei = '¹³C + ¹H' if result['dp4_metric'] == 'all_combined' else '仅 ¹³C'
        notes.append(f'{nuclei} DP4+（{result["dp4_metric"]}）；已归属 ¹H 峰数 {h_counts}。'
                     f'ΔG 扰动 {mc["draws"]} 次，DP4+／STS 头名保留率 '
                     f'{mc["dp4_win_rate"]:.0%}／{mc["sts_win_rate"]:.0%}。')
        for name, label in (('gibbs', 'Gibbs'), ('electronic', '电子能')):
            scenario = result[name]
            mass = '、'.join(f'{c} {p:.0%}' for c, p in scenario['shielding_coverage'].items())
            notes.append(f'{label}布居 DP4+／STS 头名 {scenario["dp4_top"] or "并列或不可评分"}／'
                         f'{scenario["sts_top"] or "并列或不可评分"}，已算屏蔽的布居覆盖率 {mass}。')
    for cid, selection in polyol['selection'].items():
        if selection.get('status') == 'stratified':
            count = sum(row['role'] == 'energy' for row in selection['selected'])
            notes.append(f'{cid} 入选 {len(selection["selected"])} 帧，其中 {count} 帧按低能保留，'
                         f'覆盖 {selection["selected_patterns"]}/{selection["pool_patterns"]} 种氢键指纹。')
        elif selection.get('reason'):
            reason = {'missing atom-order-verified bond graph': '缺少原子顺序已核验的分子图',
                      'no eligible multi-donor contact topology': '未发现符合条件的多供体氢键拓扑'}
            notes.append(f'{cid} 按能量选帧（{reason.get(selection["reason"], selection["reason"])}）。')
        gate = selection.get('sp_frequency_gate')
        if gate:
            notes.append(f'{cid} 完成 {gate["sp_count"]} 个单点，频率尝试 {gate["frequency_attempted"]} 个，'
                         f'有 {len(gate["excluded_before_frequency"])} 个超过 {gate["window_kcal"]:g} kcal/mol '
                         f'而跳过频率和 NMR。能量基准 {gate["anchor"]}。')
    entries = ''.join(f'<li>{escape(note)}</li>' for note in notes)
    return f'<details class="card"><summary>多氢键构象与权重 · {escape(status)}</summary><ul>{entries}</ul></details>'


def render(data):
    from report_structure3d import SCRIPT as structure_script, STYLE as structure_style, render as render_structures
    escape = lambda text: html.escape(str(text))
    css = DESIGN_TOKENS + """
body{font-family:var(--font-ui);margin:0;background:var(--bg);color:var(--ink)}
header{background:#1d2433;color:#fff;padding:22px 28px;overflow-wrap:anywhere}
header h1{margin:0 0 6px;font-size:22px}
header p{margin:2px 0;color:#b9c2d4;font-size:13px}
main{max-width:1180px;margin:0 auto;padding:22px}
section{background:var(--surface);border-radius:var(--radius-card);padding:var(--space-4) var(--space-5);margin-bottom:var(--space-4);box-shadow:var(--shadow-card)}
h2{margin:0 0 var(--space-3);font-size:18px;border-left:4px solid var(--accent);padding-left:10px}
table{border-collapse:collapse;width:100%;font-size:13px;margin:10px 0}
th,td{border-bottom:1px solid var(--border);padding:6px var(--space-2);text-align:left}
th{background:var(--surface-muted)}
.lamp{display:inline-block;background:var(--ok-soft);color:var(--ok);padding:2px var(--space-2);border-radius:99px;font-weight:600}
.lamp.red{background:var(--danger-soft);color:var(--danger)}
.lamp.neutral{background:var(--surface-muted);color:var(--muted)}
.note{background:#eef2ff;border-radius:8px;padding:10px 14px;margin:8px 0;font-size:13px}
.note.warn{background:#fff4e6;border-left:4px solid #f59f00}
.note.ok{background:#ecfdf5;border-left:4px solid #16a34a}
.note p{margin:4px 0 0}
.tabs{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}
.tab{border:1px solid #c7d2fe;background:#eef2ff;border-radius:16px;padding:6px 14px;cursor:pointer;font-size:12px;font-weight:500}
.tab.on{background:#3b5bdb;color:#fff;border-color:#3b5bdb}
.flex{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,7fr);gap:var(--space-4);align-items:start}
.diag-evidence{min-width:0}
.svg-card{border:1px solid var(--border);border-radius:var(--radius-card);padding:var(--space-3);background:var(--surface)}
.view-bar{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px}
.vbtn{border:1px solid #d5ddf0;background:#f4f7fd;color:#334155;border-radius:14px;padding:4px 11px;font-size:12px;cursor:pointer}
.vbtn.on{background:#1e293b;color:#fff;border-color:#1e293b}
.svg-stage svg{max-width:100%;height:auto;display:block;margin:0 auto}
.legend{margin-top:10px;padding-top:8px;border-top:1px solid #edf1f8}
.legend-bar{height:8px;border-radius:99px;background:linear-gradient(90deg,rgba(34,197,94,.72) 0%,rgba(245,158,11,.80) 50%,rgba(239,68,68,.90) 100%)}
.legend-labels{display:flex;justify-content:space-between;font-size:11px;color:#475569;margin-top:4px;font-weight:600}
.legend-cap{font-size:11px;color:#64748b;margin-top:3px}
.ch-strip{margin-top:10px;padding:8px 10px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px}
.ch-title{font-size:11px;font-weight:700;color:#334155;margin-bottom:5px}
.ch-chips{display:flex;flex-wrap:wrap;gap:5px}
.ch-chip{font-size:11px;background:#fff;border:1px solid #cbd5e1;border-radius:6px;padding:2px 7px;color:#1e293b}
.ch-note{display:block;font-size:10px;color:#64748b;margin-top:4px}
.diag-side{display:flex;flex-direction:column;gap:8px}
.stat-grid{display:grid;grid-template-columns:repeat(2,minmax(120px,1fr));gap:8px}
.stat-item{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:8px 10px}
.stat-k{display:block;font-size:11px;color:#64748b;margin-bottom:2px}
.stat-item b{font-size:14px;color:#0f172a}
tr.hot-row{background:#fef2f2;color:#991b1b;font-weight:600}
tr.mid-row{background:#fffbeb;color:#92400e}
tr.low-conf-row{background:#f8fafc;color:#64748b}
.aux-table{overflow-x:auto}
/* Navigation and risk summaries */
.report-nav{
  display:flex;gap:var(--space-1) var(--space-3);flex-wrap:wrap;position:sticky;top:0;z-index:10;
  background:var(--surface);border-radius:var(--radius-card);padding:var(--space-2) var(--space-3);
  margin-bottom:var(--space-4);box-shadow:var(--shadow-card)
}
.report-nav a{color:var(--accent-ink);text-decoration:none;font-weight:600;padding:3px 0}
.report-nav a.active{color:var(--ink);border-bottom:2px solid var(--accent)}
section[id],#dp5{scroll-margin-top:72px}
.report-toolbar{display:flex;justify-content:flex-end;gap:var(--space-2);padding-top:var(--space-3);flex-wrap:wrap}
.report-toolbar button,.svg-export-tools button,.export-csv-btn,.toolbar-inline button{
  border:1px solid var(--border);background:var(--accent-soft);color:var(--accent-ink);
  border-radius:var(--radius-sm);padding:6px 10px;font:inherit;font-size:12px;cursor:pointer
}
.step2-controls{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:12px}
.step2-controls .report-picker{margin:0}
.compare-toggle{display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--ink);cursor:pointer;user-select:none}
.panel-stage.comparing{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}
.panel-stage.comparing .flex{grid-template-columns:minmax(0,1fr)}
.panel-compare{border:1px dashed var(--border-strong);border-radius:var(--radius-card);padding:12px;background:var(--surface-muted)}
.panel-compare .peak-details{display:none}
.compare-head{font-size:13px;font-weight:700;color:var(--accent-ink);margin:0 0 10px}
.step3-grid{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(260px,auto);gap:16px;align-items:start}
.consensus-box{border:1px solid var(--border);border-radius:var(--radius-card);padding:10px 12px;background:var(--surface-muted);text-align:center}
.consensus-box h4{margin:0 0 4px;font-size:13px;color:var(--ink)}.consensus-box p{margin:0 0 6px;font-size:11px;color:var(--muted)}
.consensus-box svg{max-width:100%;height:auto;display:block;margin:0 auto}
.toolbar-inline{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
.portable-note{font-size:12px;color:var(--muted);background:var(--surface-muted);border-radius:var(--radius-sm);padding:8px 12px;border:1px solid var(--border)}
@media(max-width:960px){.panel-stage.comparing,.step3-grid{grid-template-columns:minmax(0,1fr)}}
.priority-risks{
  margin-top:var(--space-3);border-left:4px solid var(--warn);border-radius:var(--radius-sm);
  padding:var(--space-2) var(--space-3);background:var(--warn-soft);color:var(--warn);font-size:12px
}
.priority-risks h3{margin:0 0 var(--space-2);font-size:13px}
.priority-risks ul{margin:0;padding-left:18px;display:grid;gap:var(--space-1)}
.priority-risks li b{margin-right:var(--space-1)}
.priority-risks.clear{display:flex;gap:var(--space-2);align-items:center;border-left-color:var(--ok);background:var(--ok-soft);color:var(--ok)}
.report-details{border:1px solid #e6e9f0;border-radius:7px;margin:8px 0;padding:8px 10px}
.report-details summary{cursor:pointer;font-weight:600;color:#324c75}
.report-details[open] summary{margin-bottom:6px}
.report-details.warn-details,.report-details.risk-details{border-color:#fed7aa;background:#fffbf5}
.report-details.warn-details>summary,.report-details.risk-details>summary{color:#9a3412}
.report-details.ch2-details{background:#f8fafc}
.ch2-details-body{margin-top:8px}
.spectra-overlay-toggle{display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--ink);cursor:pointer;user-select:none}
.report-picker{display:block;margin:0 0 12px}.report-picker select{font:inherit;max-width:100%}
/* Executive summary and comparable 0–100% bars */
.executive-summary{
  border:1px solid var(--border);border-radius:var(--radius-card);padding:var(--space-4);
  margin:var(--space-2) 0 var(--space-3);background:var(--surface-muted)
}
.executive-heading{display:flex;justify-content:space-between;align-items:flex-start;gap:var(--space-3);flex-wrap:wrap}
.executive-heading h3{margin:3px 0;color:var(--ink);font-size:17px}
.executive-heading p{margin:0;color:var(--muted);font-size:12px}
.eyebrow{font-size:10px;letter-spacing:.12em;color:var(--accent);font-weight:700}
.lead-pill{border-radius:99px;padding:6px 11px;background:var(--accent-soft);color:var(--accent-ink);font-size:12px;font-weight:700}
.prob-grid,.executive-grid{display:grid;gap:var(--space-2);margin-top:var(--space-3)}
.prob-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr))}
.executive-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,145px),1fr))}
.executive-metric{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-sm);padding:var(--space-2) var(--space-3);min-width:0}
.executive-metric b,.executive-metric p{font-size:12px}
.executive-metric p{color:var(--muted);margin:var(--space-1) 0 0;line-height:1.5}
.prob-source{font-size:11px;color:var(--muted);margin-left:var(--space-2)}
.prob-list{margin:var(--space-2) 0 0;padding:0;list-style:none}
.prob-row{display:grid;grid-template-columns:minmax(0,1fr) minmax(45px,1.4fr) 7ch;gap:var(--space-2);align-items:center;font-size:12px}
.prob-row+.prob-row{margin-top:var(--space-1)}
.prob-row>span:first-child{overflow-wrap:anywhere}
.prob-track{height:8px;border-radius:99px;background:var(--border);overflow:hidden}
.prob-track i{display:block;height:100%;background:var(--accent);border-radius:inherit}
.executive-metric,.stat-item b{font-variant-numeric:tabular-nums}
/* Peak table, SVG exports and linked atom overlays */
.sortable th{cursor:pointer}
.svg-export-tools{display:inline-flex;gap:var(--space-1);margin-left:auto}
.svg-export-tools button{padding:var(--space-1) var(--space-2)}
.residual-tools{
  display:flex;gap:var(--space-1);align-items:center;flex-wrap:wrap;margin:var(--space-2) 0;
  padding:var(--space-2);background:var(--surface-muted);border:1px solid var(--border);border-radius:var(--radius-sm)
}
.residual-tools button{
  border:1px solid var(--border-strong);background:var(--surface);color:var(--ink);
  border-radius:99px;padding:var(--space-1) var(--space-2);font-size:11px;cursor:pointer
}
.residual-tools button.on,.residual-tools button[aria-pressed="true"]{background:var(--accent);border-color:var(--accent);color:white}
.residual-tools label{display:flex;gap:var(--space-1);align-items:center;font-size:11px;color:var(--muted)}
.residual-tools input{font:inherit;padding:4px 7px;width:min(180px,45vw);border:1px solid var(--border-strong);border-radius:5px}
.filter-count,.residual-link-status{font-size:11px;color:var(--muted)}
.residual-link-status{margin-left:auto}
.focus-toggle{border:0;background:transparent;color:var(--muted);font-size:16px;padding:0 5px;cursor:pointer}
.focus-toggle[aria-pressed="true"]{color:var(--warn)}
.peak-scroll{max-height:440px;overflow:auto}
.residual-table{margin:0;border-collapse:separate;border-spacing:0}
.residual-table th{position:sticky;top:0;z-index:1}
.residual-table td:nth-child(n+4),.residual-table th:nth-child(n+4){
  font-family:var(--font-number);font-variant-numeric:tabular-nums;text-align:right
}
.peak-row{cursor:pointer}
.peak-row.linked-match{outline:2px solid var(--accent);outline-offset:-2px}
.svg-stage [data-model-atom],.svg-stage [data-model-atoms]{cursor:pointer}
.atom-halo.linked-highlight{fill:none;stroke:var(--accent);stroke-width:2;pointer-events:all;filter:drop-shadow(0 0 3px var(--accent))}
pre{white-space:pre-wrap;font-size:12px}
/* Offline spectrum viewers */
.spectrum-controls{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-2);margin:var(--space-3) 0}
.spectrum-controls label{display:flex;align-items:center;gap:var(--space-1);font-size:13px}
.spectrum-controls select{font:inherit;max-width:100%;border:1px solid var(--border);border-radius:var(--radius-sm);padding:4px 6px}
.spectrum-figure{margin:0;padding:var(--space-2);border:1px solid var(--border);border-radius:var(--radius-card)}
.spectrum-figure[hidden]{display:none}
.spectrum-figure svg{display:block;max-width:100%;height:auto;margin:0 auto}
.spectrum-figure figcaption{padding-top:var(--space-2);color:var(--muted);font-size:12px;text-align:center}
.si-only{display:none}
@media screen and (max-width:860px){
  header{padding:16px}
  header h1{font-size:19px}
  main{padding:12px;overflow-wrap:anywhere}
  section{padding:14px}
  .stat-grid{grid-template-columns:repeat(auto-fit,minmax(min(120px,100%),1fr))}
  .spectrum-controls label,.mol-controls label,.report-picker,.residual-tools label{min-width:0;max-width:100%}
  .spectrum-controls select,.mol-controls select{min-width:0;max-width:100%;box-sizing:border-box}
  .report-toolbar{justify-content:flex-start}
  .report-details,.step3-grid>div{min-width:0;overflow-x:auto}
  .aux-table table,.report-details table{overflow-wrap:normal}
  .flex{grid-template-columns:minmax(0,1fr)}
  .report-nav{position:static}
  .residual-link-status{margin-left:0}
}

/* SI: let active inline display states stand; split only between complete rows. */
@page{size:A4;margin:13mm}
@media print{
  :root{
    --bg:#fff;--surface:#fff;--surface-muted:#fff;--ink:#000;--muted:#000;
    --accent:#333;--accent-ink:#000;--accent-soft:#fff;
    --ok:#000;--warn:#000;--danger:#000;--ok-soft:#fff;--warn-soft:#fff;--danger-soft:#fff;
    --border:#777;--border-strong:#555;--shadow-card:none
  }
  body{font-size:9pt}
  header,header p{background:white;color:black}
  header{padding:0 0 6pt;border-bottom:1px solid #555}
  header h1{font-size:15pt}
  main{max-width:none;padding:7pt 0 0}
  section{padding:0;margin:0 0 9pt}
  h2,h3,.panel-caption{break-after:avoid}
  h2{font-size:12pt;margin-bottom:5pt}
  main>section:not(:is(#step1,#step2,#step3,#structure3d)),header>p+p,#summary-text,
  #step1>details,#step3>ul,#structure3d>:not(.conformer-distribution),
  #step2>.note,.report-nav,.report-toolbar,.report-picker,.step2-controls,.compare-toggle,.panel-compare,.export-csv-btn,.toolbar-inline,.residual-tools,.view-bar,
  .report-details>summary,.ch-strip,.diag-side,.focus-toggle,.atom-halo{display:none!important}
  .si-only.panel-caption{display:block;margin:0 0 4pt;font-weight:700}
  .svg-view::before{content:attr(data-view-label);display:block;text-align:center;font-weight:600}
  .executive-summary,.svg-card,.conf-candidate,tr{break-inside:avoid;page-break-inside:avoid}
  .executive-summary,.conformer-distribution{margin:4pt 0;padding:6pt}
  .prob-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .prob-track,.conf-track{background:#eee!important;print-color-adjust:exact}
  .prob-track i,.conf-track i{background:#333!important}
  .flex{display:block}
  .svg-card{margin:0 auto 6pt;max-width:130mm;padding:5pt}
  .svg-stage svg{max-height:66mm;width:100%;height:auto}
  .peak-details,#ranking-details{padding:0;border:0;margin:5pt 0}
  .peak-scroll{max-height:none;overflow:visible}
  .residual-table th{position:static}
  .peak-row.linked-match{outline:none}
  thead{display:table-header-group}
  table{font-size:8.5pt}
  th,td{padding:2pt 4pt;color:#000!important;background:#fff!important;border-color:#777}
  a{color:#000;text-decoration:none}
}
"""
    script = """
var residualPanel=document.getElementById('residual-panel');
var step2Cand=document.getElementById('step2-cand'), step2Method=document.getElementById('step2-method'), step2Branch=document.getElementById('step2-branch');
var step2CmpCand=document.getElementById('step2-compare-cand'), step2CmpMethod=document.getElementById('step2-compare-method');
var compareToggle=document.getElementById('compare-toggle'), comparePicker=document.getElementById('compare-picker');
var compareSelect=document.getElementById('residual-panel-compare'), compareSlot=document.getElementById('compare-slot'), panelStage=document.getElementById('panel-stage');
function findStep2Panel(cand,method,branch){
  var list=Array.prototype.slice.call(document.querySelectorAll('#panel-stage .panel-primary .panel'));
  return list.find(function(p){return p.dataset.candidate===cand&&p.dataset.method===method&&p.dataset.branch===branch;})
    ||list.find(function(p){return p.dataset.candidate===cand&&p.dataset.method===method;})
    ||list.find(function(p){return p.dataset.candidate===cand;})||list[0];
}
function syncStep2Selectors(){
  if(!residualPanel||!step2Cand||!step2Method)return;
  var br=step2Branch?step2Branch.value:'dp4';
  var primary=findStep2Panel(step2Cand.value,step2Method.value,br);
  if(primary)residualPanel.value=primary.id;
  if(compareSelect){
    var cc=step2CmpCand?step2CmpCand.value:step2Cand.value;
    var cm=step2CmpMethod?step2CmpMethod.value:step2Method.value;
    var cmp=findStep2Panel(cc,cm,br);
    if(cmp)compareSelect.value=cmp.id;
  }
}
function renderComparePanel(){
  if(!panelStage||!compareSlot||!compareToggle)return;
  var active=compareToggle.checked&&compareSelect&&compareSelect.value;
  panelStage.classList.toggle('comparing',Boolean(active));
  compareSlot.hidden=!active;
  if(comparePicker)comparePicker.hidden=!compareToggle.checked;
  if(!active){compareSlot.innerHTML='';return}
  var src=document.getElementById(compareSelect.value);
  if(!src){compareSlot.innerHTML='';return}
  var clone=src.cloneNode(true);
  clone.removeAttribute('id');clone.style.display='block';
  clone.querySelectorAll('[id]').forEach(function(n){n.removeAttribute('id')});
  var head=document.createElement('div');head.className='compare-head';
  var brLabel=src.dataset.branch==='sts'?' · STS':'';
  head.textContent='对照：'+(src.dataset.candidate||'')+' · '+(src.dataset.method||'')+brLabel;
  compareSlot.innerHTML='';compareSlot.appendChild(head);compareSlot.appendChild(clone);
  var primaryView=document.getElementById(residualPanel.value)?.querySelector('.vbtn.on')?.dataset.view;
  if(primaryView){
    var targetBtn=clone.querySelector('.vbtn[data-view="'+primaryView+'"]');
    if(targetBtn)targetBtn.click();
  }
}
if(residualPanel){
  var showResiduals=function(){
    syncStep2Selectors();
    document.querySelectorAll('#panel-stage .panel-primary .panel').forEach(function(panel){
      panel.style.display=panel.id===residualPanel.value?'block':'none';
    });
    renderComparePanel();
  };
  residualPanel.addEventListener('change',showResiduals);
  [step2Cand,step2Method,step2Branch,step2CmpCand,step2CmpMethod].forEach(function(ctrl){
    if(ctrl)ctrl.addEventListener('change',showResiduals);
  });
  if(compareToggle)compareToggle.addEventListener('change',function(){
    if(compareToggle.checked&&step2CmpCand&&step2Cand&&step2CmpCand.value===step2Cand.value&&step2CmpCand.options.length>1){
      step2CmpCand.selectedIndex=(step2Cand.selectedIndex+1)%step2CmpCand.options.length;
    }else if(compareToggle.checked&&step2CmpMethod&&step2Method&&step2CmpMethod.value===step2Method.value&&step2CmpMethod.options.length>1){
      step2CmpMethod.selectedIndex=(step2Method.selectedIndex+1)%step2CmpMethod.options.length;
    }
    showResiduals();
  });
  if(compareSelect)compareSelect.addEventListener('change',renderComparePanel);
  showResiduals();
}
document.addEventListener('click',function(event){
  var btn=event.target.closest&&event.target.closest('.vbtn');
  if(!btn)return;
  var card=btn.closest('.svg-card'); if(!card)return;
  card.querySelectorAll('.vbtn').forEach(function(o){o.classList.remove('on')});
  card.querySelectorAll('.svg-view').forEach(function(v){
    v.style.display=(v.dataset.view===btn.dataset.view)?'block':'none';
  });
  btn.classList.add('on');
});
document.querySelectorAll('table.sortable th').forEach(function(head){
  head.addEventListener('click',function(){
    var index=head.cellIndex;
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
document.querySelectorAll('table').forEach(function(table){
  var header=table.tHead&&table.tHead.rows[0],body=table.tBodies[0];if(!header||!body)return;
  Array.prototype.forEach.call(header.cells,function(head,index){
    var cells=Array.prototype.map.call(body.rows,function(row){return row.cells[index]&&row.cells[index].textContent.trim()});
    var numeric=cells.length&&cells.every(function(value){return value===''||['—','–','-'].indexOf(value)>=0||
      /^[+\\-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:e[+\\-]?\\d+)?(?:\\s*(?:%|ppm|Hz))?$/i.test(value)});
    if(numeric){head.classList.add('numeric-cell');Array.prototype.forEach.call(body.rows,function(row){if(row.cells[index])row.cells[index].classList.add('numeric-cell')})}
  });
});
function applyPeakFilter(root){
  if(!root)return;
  var mode=root.dataset.filter||'all', query=(root.querySelector('[data-peak-search]')||{}).value||'';
  var rows=root.closest('.peak-details').querySelectorAll('tr.peak-row'), shown=0;
  rows.forEach(function(row){
    var keep=(mode==='all'||mode===row.dataset.nucleus||
      (mode==='hot'&&row.dataset.hot==='true')||(mode==='focus'&&row.classList.contains('is-focused')));
    if(query)keep=keep&&row.textContent.toLowerCase().includes(query.toLowerCase());
    row.style.display=keep?'':'none';if(keep)shown++;
  });
  var count=root.querySelector('.filter-count');if(count)count.textContent=shown+' 条';
}
document.querySelectorAll('.residual-tools').forEach(function(root){
  root.dataset.filter='all';applyPeakFilter(root);
  root.querySelectorAll('[data-filter]').forEach(function(button){
    button.addEventListener('click',function(){
      root.dataset.filter=button.dataset.filter;
      root.querySelectorAll('[data-filter]').forEach(function(other){other.classList.toggle('on',other===button)});
      applyPeakFilter(root);
    });
  });
  var search=root.querySelector('[data-peak-search]');if(search)search.addEventListener('input',function(){applyPeakFilter(root)});
});
function selectReportAtoms(atomNos,candidate,signal){
  var selected=new Set((atomNos||[]).map(Number).filter(function(atom){return Number.isInteger(atom)&&atom>0}));
  document.querySelectorAll('.atom-halo').forEach(function(node){
    var ids=node.dataset.highlightAtoms.split(' ').map(Number);
    node.classList.toggle('linked-highlight',node.closest('.panel').dataset.candidate===candidate&&
      ids.some(function(atom){return selected.has(atom)}));
  });
  document.querySelectorAll('tr.peak-row').forEach(function(row){
    var atoms=(row.dataset.atoms||'').split(/\\s+/).map(Number);
    row.classList.toggle('linked-match',row.dataset.candidate===candidate&&atoms.some(function(atom){return selected.has(atom)}));
  });
  var panel=residualPanel&&document.getElementById(residualPanel.value);
  if(!panel||panel.dataset.candidate!==candidate){
    panel=Array.prototype.find.call(document.querySelectorAll('#step2 .panel'),function(item){return item.dataset.candidate===candidate});
    if(panel&&residualPanel){residualPanel.value=panel.id;residualPanel.dispatchEvent(new Event('change'))}
  }
  var message=selected.size?'联动高亮：'+(signal||'模型原子 '+Array.from(selected).join(', ')):'';
  document.querySelectorAll('.residual-link-status').forEach(function(node){
    node.textContent=node.closest('.panel').dataset.candidate===candidate?message:'';
  });
  if(panel&&!signal){
    var match=Array.prototype.find.call(panel.querySelectorAll('tr.linked-match'),function(row){return row.style.display!=='none'});
    if(match){
      match.closest('details').open=true;
      var scroll=match.closest('.peak-scroll'), header=match.closest('table').tHead;
      var rowBox=match.getBoundingClientRect(), scrollBox=scroll.getBoundingClientRect();
      if(rowBox.top<scrollBox.top+header.offsetHeight||rowBox.bottom>scrollBox.bottom){
        scroll.scrollTop+=rowBox.top-scrollBox.top-header.offsetHeight;
      }
    }
  }
  if(window.highlightReportAtoms)window.highlightReportAtoms(Array.from(selected),candidate);
}
document.addEventListener('click',function(event){
  var focus=event.target.closest&&event.target.closest('.focus-toggle');
  if(focus){
    event.preventDefault();event.stopPropagation();
    var focusRow=focus.closest('tr.peak-row'), pressed=focus.getAttribute('aria-pressed')==='true';
    focus.setAttribute('aria-pressed',String(!pressed));focus.textContent=pressed?'☆':'★';
    focusRow.classList.toggle('is-focused',!pressed);applyPeakFilter(focus.closest('.peak-details').querySelector('.residual-tools'));return;
  }
  var row=event.target.closest&&event.target.closest('tr.peak-row');
  if(row){selectReportAtoms((row.dataset.atoms||'').split(/\\s+/).filter(Boolean),row.dataset.candidate,row.dataset.signal);return}
  var atom=event.target.closest&&event.target.closest('[data-model-atom],[data-model-atoms]');
  if(atom){
    var panel=atom.closest('.panel'),view=atom.closest('.svg-view');
    var ids=(atom.dataset.modelAtoms||atom.dataset.modelAtom||'').split(' ').filter(Boolean);
    if(view&&view.dataset.view==='h1'&&atom.dataset.highlightAtoms){
      var folded=atom.dataset.highlightAtoms.split(' ').slice(1);
      if(folded.length)ids=folded;
    }
    selectReportAtoms(ids,panel?panel.dataset.candidate:'','');
  }
});
window.addEventListener('report-atom-selected',function(event){
  var detail=event.detail||{};selectReportAtoms(detail.atoms||[],detail.candidate||'','');
});
var siOpened=[];
window.addEventListener('beforeprint',function(){
  var active=residualPanel&&document.getElementById(residualPanel.value);
  [document.getElementById('ranking-details'),active&&active.querySelector('.peak-details')].forEach(function(details){
    if(details&&!details.open){details.open=true;siOpened.push(details)}
  });
});
window.addEventListener('afterprint',function(){
  siOpened.forEach(function(details){details.open=false});siOpened.length=0;
});
if(window.parent!==window){
  document.getElementById('print-report').hidden=true;
  document.getElementById('print-help').hidden=false;
}else{
  document.getElementById('print-report').addEventListener('click',function(){window.print()});
}
function downloadReportBlob(blob,name){var link=document.createElement('a');link.href=URL.createObjectURL(blob);link.download=name;link.click();setTimeout(function(){URL.revokeObjectURL(link.href)},1000)}
function tableToCsv(table){
  if(!table)return '';
  var rows=Array.from(table.querySelectorAll('tr')).filter(function(tr){return tr.style.display!=='none'});
  return rows.map(function(tr){
    return Array.from(tr.cells).map(function(cell){
      var t=cell.innerText.replace(/\\r?\\n+/g,' ').trim();
      return /[",\\n]/.test(t)?'"'+t.replace(/"/g,'""')+'"':t;
    }).join(',');
  }).join('\\r\\n')+'\\r\\n';
}
document.addEventListener('click',function(event){
  var csvBtn=event.target.closest&&event.target.closest('[data-export-table]');
  if(!csvBtn)return;
  var kind=csvBtn.dataset.exportTable;
  if(kind==='residuals'){
    var panel=(residualPanel&&document.getElementById(residualPanel.value))||document.querySelector('#step2 .panel');
    var tbl=panel&&panel.querySelector('table.residual-table');
    var csvText=tableToCsv(tbl);
    if(csvText)downloadReportBlob(new Blob(['\\ufeff'+csvText],{type:'text/csv;charset=utf-8'}),((panel&&panel.id)||'residuals')+'.csv');
  }else if(kind==='rankings'){
    var rankTbl=document.querySelector('#ranking-details table')||document.querySelector('#step3 table');
    var csvText=tableToCsv(rankTbl);
    if(csvText)downloadReportBlob(new Blob(['\\ufeff'+csvText],{type:'text/csv;charset=utf-8'}),'candidate_rankings.csv');
  }
});
var copyBtn=document.getElementById('copy-summary');
if(copyBtn){
  var copyTimer, copyText=document.getElementById('summary-text');
  function resetCopy(){
    clearTimeout(copyTimer);
    copyText.hidden=true;
    copyBtn.textContent=window._reportLang==='en'?'Copy Summary':'复制科研摘要';
  }
  window.addEventListener('autoconfonmr-lang-changed',resetCopy);
  copyBtn.addEventListener('click',function(){
    var title=(document.querySelector('header h1')||{}).textContent||'Auto-ConfoNMR 诊断报告';
    var lead=(document.querySelector('.lead-pill,.report-scope')||document.querySelector('header strong')||{}).textContent||'';
    var probs=Array.from(document.querySelectorAll('.probability-card')).map(function(card){
      var b=(card.querySelector('b')||{}).textContent||'';
      var first=(card.querySelector('.prob-row')||{}).innerText||'';
      return b+': '+first.replace(/\\s+/g,' ').trim();
    }).filter(Boolean);
    var metrics=Array.from(document.querySelectorAll('.executive-grid .executive-metric')).map(function(m){
      return m.innerText.replace(/\\s+/g,' ').trim();
    }).filter(Boolean);
    var risks=Array.from(document.querySelectorAll('.priority-risks li')).map(function(li){
      return '- '+li.innerText.replace(/\\s+/g,' ').trim();
    });
    var heading=window._reportLang==='en'?'### Warnings':'### 风险提示';
    var md=['# '+title,lead,probs.join(' | '),metrics.join(' | ')].concat(risks.length?['',heading].concat(risks):[]).filter(function(x){return x!==''}).join('\\n');
    function selectText(){
      copyText.value=md;
      copyText.hidden=false;
      copyText.focus();
      copyText.select();
    }
    resetCopy();
    if(window.parent===window&&navigator.clipboard&&navigator.clipboard.writeText){
      navigator.clipboard.writeText(md).then(function(){
        copyBtn.textContent=window._reportLang==='en'?'Summary copied ✓':'已复制摘要 ✓';
        copyTimer=setTimeout(resetCopy,2000);
      }).catch(selectText);
    }else{selectText()}
  });
}
document.querySelectorAll('[data-export]').forEach(function(button){
  button.addEventListener('click',function(){
    var spectrum=button.closest('.spectrum-section'),card=button.closest('.svg-card');
    var view=spectrum?spectrum.querySelector('.spectrum-figure:not([hidden])'):
      card&&card.querySelector('.svg-view:not([style*="display:none"])');
    var svg=view&&view.querySelector('svg');
    if(!svg)return;
    var clone=svg.cloneNode(true);
    clone.querySelectorAll('.atom-halo').forEach(function(halo){halo.remove()});
    var source=new XMLSerializer().serializeToString(clone);
    var name=spectrum?view.dataset.name:(card.closest('.panel').id||'heatmap')+'-heatmap';
    name=name.replace(/[^0-9A-Za-z_.-]+/g,'_');
    if(button.dataset.export==='svg'){downloadReportBlob(new Blob([source],{type:'image/svg+xml;charset=utf-8'}),name+'.svg');return}
    var image=new Image(),url=URL.createObjectURL(new Blob([source],{type:'image/svg+xml;charset=utf-8'}));
    image.onload=function(){var box=svg.viewBox&&svg.viewBox.baseVal,w=box&&box.width||svg.clientWidth||800,h=box&&box.height||svg.clientHeight||500,canvas=document.createElement('canvas'),scale=3;
      canvas.width=w*scale;canvas.height=h*scale;canvas.getContext('2d').drawImage(image,0,0,canvas.width,canvas.height);
      canvas.toBlob(function(blob){if(blob)downloadReportBlob(blob,name+'.png');URL.revokeObjectURL(url)},'image/png');};
    image.onerror=function(){URL.revokeObjectURL(url)};image.src=url;
  });
});
document.querySelectorAll('.spectrum-section').forEach(function(section){
  var figures=Array.from(section.querySelectorAll('.spectrum-figure'));
  var controls=Array.from(section.querySelectorAll('[data-plot-filter]'));
  var overlayInput=section.querySelector('[data-spectra-overlay]');
  var overlayLabel=overlayInput&&overlayInput.closest('.spectra-overlay-toggle');
  var active=figures[0];
  function applyOverlayState(){
    if(!active||!overlayInput)return;
    var group=active.querySelector('.nmr-overlay-shift');
    if(overlayLabel)overlayLabel.hidden=!group;
    if(!group)return;
    if(overlayInput.checked){
      group.setAttribute('transform','translate(0,'+group.dataset.shiftY+')');
      group.querySelectorAll('polyline').forEach(function(pl){pl.setAttribute('stroke-opacity','0.78')});
    }else{
      group.removeAttribute('transform');
      group.querySelectorAll('polyline').forEach(function(pl){pl.removeAttribute('stroke-opacity')});
    }
  }
  function selectPlot(){
    var matches=figures;
    controls.forEach(function(select){
      var key=select.dataset.plotFilter,wanted=select.value,choices=new Map();
      matches.forEach(function(figure){
        var value=figure.dataset[key];
        choices.set(value,key==='kind'?figure.dataset.label:value||'不适用');
      });
      select.options.length=0;
      choices.forEach(function(text,value){select.add(new Option(text,value))});
      if(choices.has(wanted))select.value=wanted;
      select.disabled=choices.size<2;
      matches=matches.filter(function(figure){return figure.dataset[key]===select.value});
    });
    var next=matches[0];
    if(!next||next===active){applyOverlayState();return}
    var retired=active.querySelector('template');
    if(!retired){retired=document.createElement('template');active.prepend(retired)}
    retired.content.append(active.querySelector('svg'));
    active.hidden=true;
    var template=next.querySelector('template');
    next.insertBefore(template.content,template);
    next.hidden=false;active=next;
    applyOverlayState();
  }
  controls.forEach(function(select){select.addEventListener('change',selectPlot)});
  if(overlayInput)overlayInput.addEventListener('change',applyOverlayState);
  selectPlot();
});
var reportSections=document.querySelectorAll('main > section[id]'),navLinks=document.querySelectorAll('.report-nav a');
if('IntersectionObserver' in window){
  var observer=new IntersectionObserver(function(entries){entries.forEach(function(entry){
    if(!entry.isIntersecting)return;navLinks.forEach(function(link){link.classList.toggle('active',link.hash==='#'+entry.target.id)});
  })},{rootMargin:'-18% 0px -70% 0px'});reportSections.forEach(function(section){observer.observe(section)});
}
function reportFrameHeight(){if(window.parent!==window){var height=Math.max(document.documentElement.scrollHeight,document.body.scrollHeight);window.parent.postMessage({type:'autoconfonmr-report-height',height:height},'*')}}
var REPORT_ZH_EN={
  '分档标定':'Calibration by method','ORCA 7 · 分档标定与信号复核':'ORCA 7 · Calibration and signal review',
  'DP4+ 基于 STX150 分布，STS 方案 C 直接预测碳位移；两类分数独立解读，完整原始字段见 v5_candidates.csv / v5_signals.csv。':'DP4+ uses STX150 error distributions and STS scheme C predicts carbon shifts directly; interpret separately (full raw columns in v5_candidates.csv / v5_signals.csv).',
  '档位':'Method','STS 来源':'STS source','DP4+ 合计 %':'DP4+ combined %','STS 状态':'STS status',
  'DP4+ C (%)':'DP4+ C (%)','DP4+ H (%)':'DP4+ H (%)','DP4+ 合计 (%)':'DP4+ combined (%)','STS Prel (%)':'STS Prel (%)',
  'STS 预测':'STS pred','展开各候选构象能量与布居明细':'Expand conformer energies and populations',
  '碳桶':'Carbon type','δ 未标度':'Unscaled δ','DP4+ 拟合':'DP4+ fit','DP4+ 残差':'DP4+ error','STS 残差':'STS error',
  '概览':'Overview','构象能量与布居':'Conformers & Populations','\\u5019\\u9009\\u6392\\u5e8f':'Rankings','3D 结构':'3D Structure',
  '位点误差':'Site Errors','J／NOE':'J / NOE','CH₂ 审计':'CH₂ Audit','模拟核磁谱图':'Simulated NMR',
  'TDDFT ECD 光谱':'TDDFT ECD','下载与核对':'Downloads & Audit','复制科研摘要':'Copy Summary',
  '打印 / 导出 SI PDF':'Print / Export SI PDF','结果概览与预警':'Executive Summary & Alerts',
  '可交换氢与螯合酚羟基筛查':'Exchangeable H & Chelated Phenol Screening',
  '核心结论总览':'Core Conclusion Summary','\\u591a\\u5019\\u9009\\u6392\\u5e8f':'Multi-Candidate Ranking',
  '展开各分支和核种的完整排名':'Expand full ranking across branches and nuclei',
  '导出排序 CSV':'Export Ranking CSV','方法':'Method','首选候选':'Top Candidate','概率／得分':'Probability / Score',
  '分支':'Branch','赢家':'Winner','碳平均误差':'\\u00b9\\u00b3C MAE','碳最大误差':'\\u00b9\\u00b3C MaxErr',
  '氢平均误差':'\\u00b9H MAE','氢最大误差':'\\u00b9H MaxErr','是否超红线':'Red-Line Triggered','是':'Yes','否':'No',
  '尚未评估':'Not Evaluated','部分评估':'Partially Evaluated','触发红线':'Red-Line Triggered',
  '\\u8d62\\u5bb6\\u5019\\u9009\\u7684\\u7edd\\u5bf9\\u504f\\u5dee\\u5747\\u5728\\u9608\\u503c\\u5185':'Leading candidate within absolute error thresholds',
  '当前未发现置顶风险记录。':'No priority risk records flagged.','高优先级风险提示':'Priority Risk Alerts',
  '2D 位点误差':'2D Site Error Map','候选与方法':'Candidate & Method','并排对比（双候选 / 双方法）':'Side-by-side Compare',
  '对比面板':'Compare Panel','可切换综合、¹³C、¹H 和结构标号视图；开启「并排对比」可同屏对照两个候选或方法。热力图用于定位误差。':'Switch between combined, ¹³C, ¹H, and numbering views; enable side-by-side compare to inspect two candidates or methods together.',
  '全部':'All','仅 ¹³C':'¹³C only','仅 ¹H':'¹H only','仅热点':'Hotspots','已关注':'Focused',
  '关注':'Star','信号名/归属号':'Signal / Assignment','核种':'Nucleus','实验 δ':'Exp δ','拟合 δ':'Fit δ',
  '残差 Δδ':'Residual Δδ','原子（C/H 对应标号）':'Atoms (C/H Labels)','模型原子号':'Model Atom ID',
  '导出 SVG':'Export SVG','导出高清 PNG':'Export Hi-Res PNG','全分子 3D 结构':'Full-Molecule 3D Structure',
  '拖动旋转，滚轮缩放。可切换加权平均或真实主力构象；左右使用同一视角。':'Drag to rotate, scroll to zoom. Switch between Boltzmann average and top conformers with synchronized views.',
  '左侧':'Left','右侧':'Right','构象':'Conformer','Boltzmann 加权平均':'Boltzmann Average',
  '全部氢':'All H','标号':'Labels','重置视角':'Reset View','构象系综分布':'Conformer Ensemble Distribution',
  '展示有效构象数量及按 Boltzmann 权重排序的 Top-5；权重沿用结构系综数据。':'Valid conformer counts and Top-5 conformers sorted by Boltzmann weight.',
  '杂原子':'Heteroatom','碳':'Carbon','点击峰表或结构原子以联动高亮。':'Click a peak row or 3D atom to highlight both.',
  '点击结构原子以高亮。':'Click a 3D atom to highlight it.','无有效 Boltzmann 权重':'No valid Boltzmann weights',
  'J 耦合与 NOE':'J Couplings & NOE','J 耦合诊断对（带符号预测值）':'Diagnostic J-Coupling Pairs (Signed)',
  'NOE 空间距离':'NOE Distances','CH₂ 归属与审计':'CH₂ Assignment & Audit','J 氢对':'J Pair','键程':'Bonds',
  '类别复核':'Class Review','核对 DU4 类别':'Review DU4 class','CH₂ 位移差置信度':'CH₂ Δδ Confidence',
  '空间物理对照':'Spatial Comparison','NOE 氢对':'NOE Pair','候选':'Candidate','过零拟合 R²':'Zero-Intercept R²',
  '距离平均相对误差 (%)':'Mean Rel. Distance Error (%)','推荐内标':'Recommended Ref','暂定内标':'Provisional Ref',
  'CH₂ 归属配对策略（点击展开）':'CH₂ pairing strategy (click to expand)',
  'CH₂ 归属与配对策略（点击展开）':'CH₂ assignment & pairing strategy (click to expand)',
  '视图':'View','不适用':'N/A','对比图（全部候选 + 实验谱）':'Comparison (All Candidates + Exp)',
  '对比图':'Comparison','单候选 vs 实验谱':'Candidate vs Exp','实验谱':'Experimental',
  '单候选模拟谱':'Single Candidate Sim','同基线叠合（实验谱 vs 候选）':'Overlay Baseline (Exp vs Calc)',
  '可查看「全部候选 + 实验谱」对比，或在「视图」中选择「单候选 vs 实验谱」指定任意候选与实验谱逐一对标（支持同基线叠合）。':'View all candidates against the experimental spectrum, or switch View to Candidate vs Exp with optional baseline overlay.',
  '下载 spectrum_peaks.csv':'Download spectrum_peaks.csv',
  '报告可离线阅读。下载附件时请保留原目录及配套文件。':'Read this report offline. Keep the original folder and associated files to download attachments.',
  '纯预测':'Prediction only','已提供归属':'Explicit assignments',
  '请单独打开离线报告打印。':'Open the offline report separately to print.',
  '选中摘要后复制':'Select and copy the summary',
  '归属模式未记录':'Assignment mode not recorded','待补归属':'Assignments required',
  '自动排序（免归属）':'Automatic sorting (unassigned)','演示预览':'Demo preview',
  '未提供实验位移':'No experimental shifts provided','未启用位移比较':'Shift comparison disabled',
  '位移比较未完成':'Shift comparison incomplete','位移比较状态':'Shift comparison status',
  '已选择纯预测，未读取实验资料。':'Prediction only. No experimental data were read.',
  '已有实验峰表，尚缺原子归属。':'An experimental peak list is available. Atom assignments are missing.',
  '未找到实验核磁位移表。':'No experimental NMR shift table was found.',
  '本报告仅展示理论结果，不进行实验排名。':'This report shows predictions without experimental rankings.',
  '单候选不做相对排名':'Relative rankings require multiple candidates.',
  '各模块的实验配对状态见对应章节。':'See each module for its experimental pairing status.',
  '使用视图和候选选项切换已生成的谱图。':'Use the view and candidate controls to switch between available spectra.',
  '从本页导出当前残差 CSV':'Export Current Residuals CSV','从本页导出排序 CSV':'Export Rankings CSV',
  '逐候选误差':'Per-Candidate Errors','位移误差来自该样品的拟合。J 只列已与实验配对的记录。':'Shift errors from this sample fit. J lists paired experimental records only.',
  '证据数据':'Evidence JSON','比较指纹':'Reproducibility Manifest','信号数':'Signals','最大误差':'MaxErr',
  '最大误差信号':'MaxErr Signal','单位':'Unit','尚无领跑候选':'No leading candidate',
  '未启用':'Disabled','未评估':'Not Evaluated','无得分 · 见原因':'No score · see reason','历史报告未记录':'Not recorded in legacy report',
  '下载按计算模型编号的位移结果':'Download shifts by model numbering','计算模型编号实验表':'Model-numbered experiment CSV',
  '实际采用的归属表':'Used assignments CSV','纯构象任务':'Conformers-only task','已复制摘要 ✓':'Summary copied ✓',
  '构象汇总 JSON':'Conformer Summary JSON','静态谱图 SVG':'Static spectra (SVG)','双范式共识对照（DP4+ vs STS）':'Dual-Paradigm Consensus (DP4+ vs STS)',
  '综合':'Combined','仅 ¹³C 误差':'¹³C only','仅 ¹H 误差':'¹H only','结构标号':'Numbering',
  '实测 J 未评估。':'Measured J not evaluated.','暂无公共短距 1H–1H 内标。表中保留有效距离。':'No common short-range 1H–1H reference; effective distances retained.',
  '本样品未配对 NOE 实验，以下为理论距离。':'No NOE experiment paired for this sample; showing calculated distances.',
  '筛选策略：默认剔除非螯合可交换氢，保留接触布居 ≥80% 的螯合酚羟基。':'Screening policy: excludes non-chelated exchangeable H by default; retains chelated phenols with contact occupancy ≥80%.',
  '自标定 B97-3c / STX150':'Self-calibrated B97-3c / STX150','官方参数 Official':'Official',
  'DP5 单候选核对':'DP5 Single-Candidate Check',
  '各候选独立打分。这是探索性相容得分，不是概率，也没有通用的合格阈值；当前方法 02 的得分用于对照和查找可疑碳位点。':'Each candidate is scored independently as an exploratory compatibility score (not a probability, no universal pass threshold); Method 02 scores aid cross-checking and locating suspect carbons.',
  '得分与逐碳结果':'Score & Per-Carbon Results',
  '符合模型判据':'Matches model criteria',
  '暂无可用排名':'No ranking available',
  '候选叠图':'Candidate Overlay','原始谱':'Raw Spectrum','归一谱':'Normalized Spectrum','展示谱':'Display Spectrum',
  '归一化谱':'Normalized Spectrum','显示校正谱':'Display Spectrum','窗口 nm':'Window (nm)',
  '短波覆盖':'Short-wave coverage','短波界限取各构象末态波长最大值。':'The short-wave limit is the maximum final-state wavelength across conformers.',
  'Bally / DU4 耦合：多样品未配对实验':'Bally / DU4 coupling: unpaired multi-sample experiment',
  '可交换质子':'Exchangeable H','没有可用的概率统计。':'No probability statistics available.',
  '构象风险':'Conformer Risk','模型判为存疑':'Flagged as uncertain by model',
  '不同连接方式异构体的原子对应':'Atom Mapping for Constitutional Isomers',
  '候选连接不同，仅对齐所有最大公共子结构中母碳位置及局部连接均唯一对应的氢组。':'Constitutional connectivities differ; aligning only H groups with unique parent-carbon positions and local topology across all MCS matches.',
  'ANN-PRA 结构质检':'ANN-PRA Quality Check','仅计算残差':'Residuals Only','综合残差':'Combined',
  '导出残差 CSV':'Export Residuals CSV','误差 ppm':'Error (ppm)',
  '0% 吻合':'0% Match','50% 关注':'50% Watch','≥100% 达到阈值':'≥100% Threshold',
  '残差健康':'Residuals OK','第一名':'Rank #1','指标':'Metric','排序':'Ranking','概率/得分':'Prob / Score',
  '搜索':'Search','关注峰':'Star Peak','逐峰筛选':'Peak Filter','仅超阈值热点':'Hotspots Only','信号名或原子号':'Signal or Atom ID',
  '原子与氢标号':'Atom & H Labels','原子颜色图例':'Atom Color Legend','报告目录':'Report Navigation',
  '判读':'Verdict','判为正确结构的得分':'Correct-Structure Score','下载完整 ANN-PRA 数据':'Download Full ANN-PRA Data',
  'ANN-PRA 用 ¹³C 位移残差逐个检查候选。「判为正确结构的得分」越高，模型越认为该候选与实测谱相符；它只作结构质检参考，不是最终结论。':'ANN-PRA checks each candidate using \\u00b9\\u00b3C shift residuals. Higher "Correct-Structure Score" indicates better agreement with experiment; use as a diagnostic check rather than final proof.',
  '¹³C 平均误差（ppm）':'\\u00b9\\u00b3C MAE (ppm)','¹³C 最大偏差':'\\u00b9\\u00b3C MaxErr','¹H 最大偏差':'\\u00b9H MaxErr',
  '¹³C 残差':'\\u00b9\\u00b3C Residuals','¹H 残差':'\\u00b9H Residuals',
  '¹³C 阈值 6.0 ppm · 标签为「原子标号:误差」；立体氢直标于 H，亚甲基列双氢，甲基仅列 1 代表氢':'\\u00b9\\u00b3C threshold 6.0 ppm · Labels: "Atom:Error"; stereogenic H shown on H, CH₂ lists both H, methyl shows 1 rep H',
  '¹³C 阈值 6.0 ppm ｜ ¹H 阈值 0.6 ppm · 标签为「原子标号:误差」；立体氢直标于 H，亚甲基列双氢，甲基仅列 1 代表氢':'\\u00b9\\u00b3C threshold 6.0 ppm | \\u00b9H threshold 0.6 ppm · Labels: "Atom:Error"; stereogenic H shown on H, CH₂ lists both H, methyl shows 1 rep H',
  '虚线为两套概率完全一致；右上浅蓝区表示双重高支持区间。':'Dashed line: equal probabilities; upper-right blue zone: dual high-support consensus.',
  '误差均为定标后残差，单位 ppm；红线是预设的最大允许偏差。':'All errors are scaled residuals in ppm; red line denotes the preset maximum allowed deviation.',
  '当前候选的信号偏差均低于残差阈值。':'All signal deviations for this candidate are below residual thresholds.',
  'CH₂ 交换不变审计（中心位移与裂分间隔）':'CH₂ Swap-Invariant Audit (Center Shift & Splitting Gap)',
  '中心误差 ppm':'Center Err (ppm)','间隔误差 ppm':'Gap Err (ppm)','原始 MAE':'Assigned MAE','高低信号':'High / Low Signals','高低配对 MAE':'Ranked MAE',
  '同碳两氢编号交叉与翻转提示':'CH₂ Geminal Crossing & Flip Alerts',
  '：下列位点输入的初始原子顺序与计算位移高低顺序不一致。在 shift_rank 模式下评分已按各方法自身高低对正（Ha↔Ha），原始物理归属保留在 ch2_shift_audit.csv。若某位点已有明确 J / NOESY 立体证据，请在 project.ini 设置 locked_ch2_sites（或在归属表 ch2_lock 列填 true）锁定物理原子，详见 docs/CH2_PAIRING_AND_DIAGNOSTICS.md。':': Input atom order differs from calculated shift order at the sites below. Under shift_rank, scoring aligns high/low shifts per method (Ha↔Ha) while preserving raw assignments in ch2_shift_audit.csv. Lock physical atoms with locked_ch2_sites in project.ini (or ch2_lock=true) if J/NOESY evidence is conclusive.',
  'CH₂ 配对策略：按各方法自身计算位移高低独立配对（shift_rank）。位移、J 与 NOE 共用基准模型碳号标签（C3-Ha 较高、C3-Hb 较低）；两氢计算位移差 < 0.20 ppm 或跨方法高低序相反时标为「低·降权」并排在真差异之后。':'CH₂ Pairing: shift_rank (independent high/low shift pairing per method). Shifts, J, and NOE share reference carbon labels (C3-Ha higher, C3-Hb lower); pairs with Δδ < 0.20 ppm or cross-method inversion are marked Low/Demoted.',
  'Bally / DU4 耦合：仅理论计算':'Bally / DU4 J-Coupling: Theory Only',
  'Bally / DU4 耦合：未启用或未生成':'Bally / DU4 J-Coupling: Disabled or Not Generated',
  'ECD：未启用或未生成':'ECD: Disabled or Not Generated',
  '已配对实验':'Paired Experiment','本样品未配对实验':'Unpaired for Sample','仅理论计算':'Theory Only','未记录':'Not Recorded',
  'StereoCheck 单候选复核（NMR_fast）':'StereoCheck Single-Candidate Review (NMR_fast)',
  '白盒 6 特征模型（仅对刚性/半刚性小环系分档，柔性/大环仅展示域外探索分，无判定阈值）；线性拟合形态与 STX150/STS2020 经验先验尾外峰数仅供辅助诊断（非原始 ANN-PRA 神经网络或 DP5 模型），异常分越低越一致，不代表结构正确概率。':'Interpretable 6-feature model (grades rigid and semi-rigid small rings only, exploratory scores without thresholds for flexible molecules and macrocycles). Linear fit stats and STX150/STS2020 empirical-prior tail counts are auxiliary diagnostics only (not original ANN-PRA neural network or DP5 FCHL model). Lower anomaly means higher consistency, not probability of correctness.',
  '适用域':'Domain','主判定':'Verdict','异常分':'Anomaly','线性拟合 (R²/RMSE)':'Linear Fit (R²/RMSE)','先验 95% 尾外':'Prior >95% Tail','J 耦合核查':'J Check','建议核查':'Review Sites',
  '主力域':'In-Domain','残差较低':'Low Residual','需人工核查':'Manual Check','优先复核':'Priority Review',
  '域外（仅提示）':'Out-of-Domain (Info)','未打分':'Unscored','未运行':'Not Run','未提供（不扣分）':'Not provided (no penalty)','跳过':'Skipped',
  '展开 StereoCheck 行动建议与告警明细':'Expand StereoCheck actions & warnings',
  '实验':'Exp','原子':'Atoms','信号':'Signal','STS 预测':'STS pred',
  '各候选独立计算相对能量与布居，百分比以该候选已计算系综为基准。':'Relative energies and populations are computed independently per candidate within each computed ensemble.',
  '有效构象数':'Valid Conformers','覆盖布居':'Coverage','能量模型':'Energy Model','已导出':'Exported',
  '相对能量（kcal/mol）':'Rel. Energy (kcal/mol)','系综布居（%）':'Population (%)','性质权重（%）':'Property Weight (%)',
  '导出 XYZ':'XYZ Exported','下载完整布居表':'Download full populations CSV','下载已导出构象的 XYZ':'Download exported XYZ',
  '筛选与重试记录':'Filtering & retry log','尝试':'Attempt','原因':'Reason',
  'DFT 自由能':'DFT Free Energy','GFN2 电子能（未含热校正）':'GFN2 Electronic Energy (no thermal corr.)',
  '标定':'Calibration','并排对比':'Side-by-side Compare','对比候选':'Compare Candidate','对比方法':'Compare Method',
  '实验 vs 计算 ³J/²J 耦合常数（按信号对比）':'Experimental vs Calculated ³J/²J Couplings (by Signal)',
  '实测 J (Hz)':'Exp J (Hz)','计算匹配 J (Hz)':'Calc Matched J (Hz)','匹配氢对':'Matched Pairs',
  '平均 |ΔJ|':'Mean |ΔJ|','最大 |ΔJ|':'Max |ΔJ|','状态':'Status','正常':'OK','中度偏差':'Moderate Dev.','显著冲突':'Severe Conflict'
};
var REPORT_PATTERNS=[
  [/^(NMR_[a-z]+) · 逐信号残差与原子编号（ppm）$/,'$1 · Signal residuals (ppm) and atom numbers'],
  [/^Auto-ConfoNMR 诊断报告 · (.+)$/,'Auto-ConfoNMR Diagnostic Report · $1'],
  [/^生成时间：(.+)$/,'Generated: $1'],
  [/^归属模式：(.+)$/,'Assignment mode: $1'],
  [/^结果目录：(.+)$/,'Result directory: $1'],
  [/^领跑候选：(.+)$/,function(_,c){return 'Leading candidate: '+(REPORT_ZH_EN[c]||c);}],
  [/^标定档 (.+?)(?:（历史未记录，按官方档解释）)? · 仅汇总已生成的评分与诊断数据。$/,function(_,c){var isLeg=arguments[0].indexOf('历史未记录')>=0;return 'Calibration: '+(REPORT_ZH_EN[c]||c)+(isLeg?' (not recorded in legacy report; interpreted as Official)':'')+' · Summarizes generated scores and diagnostics only.';}],
  [/^整体可靠性提示（LIT-02）：(.+)$/,function(_,s){return 'Overall reliability (LIT-02): '+(REPORT_ZH_EN[s]||s);}],
  [/^高优先级风险提示（(\\d+) 条，点击展开）$/,'Priority risk alerts ($1, click to expand)'],
  [/^可疑位置提示（(\\d+) 处相邻热点，点击展开）$/,'Suspicious site clusters ($1 hotspots, click to expand)'],
  [/^CH₂ 归属配对策略与交换不变审计（(\\d+) 条，点击展开）$/,'CH₂ pairing strategy & swap-invariant audit ($1 rows, click to expand)'],
  [/^同碳两氢编号交叉与翻转提示（(\\d+) 条，点击展开）$/,'CH₂ geminal crossing & flip alerts ($1, click to expand)'],
  [/^查看各方法阈值检查（(\\d+) 条）$/,'View per-branch threshold checks ($1)'],
  [/^可交换质子与螯合酚羟基筛查（(\\d+) 条）$/,'Exchangeable H & chelated phenol screening ($1)'],
  [/^卤素相邻碳偏差（HALA 效应）（(\\d+) 条）$/,'HALA effect alerts ($1)'],
  [/^同碳两氢（CH2）高低配对提示（(\\d+) 条）$/,'CH₂ pairing alerts ($1)'],
  [/^输入与流程提示（(\\d+) 条）$/,'Input & workflow notes ($1)'],
  [/^展开其余 (\\d+) 条$/,'Expand remaining $1 rows'],
  [/^展开逐候选误差（(\\d+) 条）$/,'Expand per-candidate errors ($1)'],
  [/^展开逐峰残差（(\\d+) 条）$/,'Expand peak residuals ($1 rows)'],
  [/^(\\u00b9\\u00b3C|\\u00b9H) MAE（(\\d+) 信号）$/,'$1 MAE ($2 signals)'],
  [/^(DP4\\+|STS)（方法 (\\d+)）$/,'$1 (Method $2)'],
  [/^(.+?) \\/ (STS \\/ )?方法 (\\d+)$/,'$1 / $2Method $3'],
  [/^(H\\d+)（连 ([^，）]+)(，3H兼并)?）$/,function(_,h,p,m){return h+' (on '+p+(m?', 3H equiv.':'')+')';}],
  [/^(.+)（相邻热点间隔 ≤2 键，可能属于同一处归属\\/构象异常）$/,'$1 (adjacent hotspots ≤2 bonds apart; possible shared assignment/conformer issue)'],
  [/^\\[(\\d+)\\] (\\S+) (\\S+)：输入原子 (\\d+) ≠ 位移秩原子 (\\d+)(?: (.+))?$/,function(_,m,c,l,a,r,t){var tr=t?t.replace('【低置信度】','[Low Confidence]').replace('【候选间空间翻转·宜用J/NOE复核】','[Cross-candidate flip · review J/NOE]'):'';return '['+m+'] '+c+' '+l+': input atom '+a+' ≠ ranked atom '+r+(tr?' '+tr:'');}],
  [/^\\[绝对红线预警\\] (\\S+) 的排序第一候选 (\\S+) 绝对偏差过大（([^）]+)）；真实结构很可能不在当前候选集中，请勿把该分支概率当作结构确认依据$/,'[Red-Line Alert] Top candidate $2 in $1 exceeds absolute deviation limits ($3); true structure may be absent from candidate set—do not treat branch probability as confirmation.'],
  [/^\\[可交换质子预警\\] (\\S+) \\(([^)]+) 连于 ([^)]+)\\)：OH\\/NH\\/SH 质子受氢键与溶剂交换影响大，隐式溶剂 GIAO 偏差常达数 ppm；建议从实验表剔除或开启 exclude_exchangeable_h = true$/,'[Exchangeable H Alert] $1 ($2 bonded to $3): OH/NH/SH shifts are strongly affected by H-bonding/exchange (implicit-solvent GIAO errors can reach several ppm); consider excluding or setting exclude_exchangeable_h = true.'],
  [/^\\[可交换质子预警\\] (.+)$/,function(_,b){return '[Exchangeable H Alert] '+b.replace('螯合酚羟基，接触布居','chelated phenol, occupancy').replace('未确认持续螯合的可交换质子','unconfirmed persistent chelation').replace('所有候选同步排除','excluded across all candidates').replace('保留评分','retained in scoring');}],
  [/^\\[NMR 覆盖率不足\\] (.+)$/,function(_,b){return '[Low NMR Coverage] '+b.replace('实际布居覆盖率','actual population coverage').replace('目标','target');}],
  [/^(推荐内标|暂定内标) · (.+?) · r$/,function(_,lvl,sig){return (lvl==='推荐内标'?'Recommended Ref':'Provisional Ref')+' · '+sig.replace(/位点未归属/g,'unassigned site')+' · r';}],
  [/^CH₂ 配对策略：(.+?)。(?:已锁定物理归属位点：([^。]+)。)?/,function(_,mode,lock){var mp=mode.replace('严守输入物理归属','strict_assigned (keep input atoms)').replace('兼容旧版几何最小 MAE 交换','min_mae_legacy').replace('按各方法自身计算位移高低独立配对','shift_rank (independent per method)');return 'CH₂ Pairing: '+mp+'.'+(lock?' Locked sites: '+lock+'.':'');}],
  [/^高（Δδ=(.+)）$/,'High (Δδ=$1)'],
  [/^低·降权（(.+)）$/,function(_,d){return 'Low·Demoted ('+d.replace('跨方法/近简并','cross-method/near-degenerate')+')';}],
  [/^已锁定物理归属$/,'Locked Physical'],
  [/^有效构象数：(\\d+)$/,'Valid conformers: $1'],
  [/^Top-(\\d+) 真实构象$/,'Top-$1 Conformer'],
  [/^方法 (\\d+) · (.+)$/,'Method $1 · $2'],
  [/^(\\d+) 条$/,'$1 rows'],
  [/^对照：(.+)$/,'Compare: $1'],
  [/^联动高亮：(.+)$/,'Highlighted: $1'],
  [/^(\\d+) \\/ (\\d+) 个候选已评分$/,'$1 / $2 candidates scored'],
  [/^诊断报告 · (.+)$/,'Diagnostic Report · $1'],
  [/^实验配对状态：(.+)$/,function(_,s){return 'Experimental pairing: '+(REPORT_ZH_EN[s]||s);}],
  [/^构象覆盖率（已计算系综内）：(.+)$/,'Ensemble coverage: $1'],
  [/^对比图（全部候选 \\+ 实验谱） · (.+)$/,'Comparison (All Candidates + Exp) · $1'],
  [/^单候选 vs 实验谱 · (.+)$/,'Candidate vs Exp · $1'],
  [/^单候选模拟谱 · (.+)$/,'Single Candidate Sim · $1'],
  [/^实验谱 · (.+)$/,'Experimental · $1'],
  [/^(已启用可交换氢筛选。任一候选未满足持续螯合条件时，同一实验信号在所有候选中同步剔除。|已关闭可交换氢筛选。仅记录预警，不因可交换性剔除信号。|历史报告未记录筛选开关状态。)螯合判据：邻羰基酚羟基与同一受体的接触布居 ≥80%。(?:（(.+)）)?$/,function(_,st,stats){
    var stEn=st.indexOf('已启用')===0?'Exchangeable H filtering enabled. If any candidate fails the persistent chelation criterion, the corresponding experimental signal is excluded across all candidates.':
      (st.indexOf('已关闭')===0?'Exchangeable H filtering disabled. Warnings only. No signals are excluded on this basis.':'Filtering status was not recorded in this legacy report.');
    var ruleEn=' Chelation criterion: ≥80% contact occupancy with the same acceptor for an ortho-carbonyl phenolic OH.';
    if(!stats)return stEn+ruleEn;
    var parts=stats.split(' · ').map(function(p){
      return p.replace(/^审计 (\\d+) 条$/,'$1 audit records').replace(/^审计 未记录$/,'Audit not recorded')
        .replace(/^剔除 (\\d+) 个信号$/,'$1 signals excluded').replace(/^剔除 未记录$/,'Excluded not recorded')
        .replace(/^保留的螯合酚羟基信号 (\\d+) 个$/,'$1 chelated phenolic OH signals retained').replace(/^保留的螯合酚羟基信号 未记录$/,'Retained chelated OH not recorded')
        .replace(/^检出螯合酚羟基的信号 (\\d+) 个$/,'$1 chelated phenolic OH signals detected').replace(/^检出螯合酚羟基的信号 未记录$/,'Detected chelated OH not recorded');
    });
    return stEn+ruleEn+' ('+parts.join(' · ')+')';
  }],
  [/^筛查策略：默认剔除非螯合可交换氢，保留接触布居 ≥80% 的螯合酚羟基。（已剔除 (\\d+) 个信号(?:，保留螯合酚羟基 (\\d+) 条)?）$/,function(_,ex,ret){return 'Policy: excludes non-chelated exchangeable H; retains chelated phenols with ≥80% occupancy. (Excluded '+ex+(ret?', retained chelated '+ret:'')+')';}],
  [/^(.+?) · 代表构象（无加权平均） · 代表构象$/,'$1 · Representative Conformer (unweighted)'],
  [/^(.+?) · 代表构象（无加权平均）$/,'$1 · Representative Conformer (unweighted)'],
  [/^(.+?) · Boltzmann 加权平均 · (\\d+) 个有效构象$/,'$1 · Boltzmann Weighted Average · $2 valid conformers'],
  [/^分子结构，方向键旋转；点击原子可联动$/,'3D molecule structure; use arrow keys to rotate, click atoms to cross-link'],
  [/^\\[疑似归属\\/映射互换\\] (\\S+) 候选 (\\S+) 存在成对反向大残差（([^）]+)），请优先核查 crosswalk 位号映射或偕二甲基\\/相邻碳标签是否互换$/,function(_,m,c,p){return '[Suspected Swap] '+m+' candidate '+c+' has opposite large residuals ('+p.replace(' 与 ',' & ')+'); verify crosswalk atom mapping or gem-dimethyl / adjacent carbon labels.';}],
  [/^\\[可交换质子预警\\] (\\S+) \\(([^)]+) 连于 ([^)]+)\\)：OH\\/NH\\/SH 质子受氢键与溶剂交换影响大，隐式溶剂 GIAO 偏差常达数 ppm；建议从实验表剔除或开启 exclude_exchangeable_h = true$/,'[Exchangeable H Alert] $1 ($2 bonded to $3): OH/NH/SH shifts are strongly affected by H-bonding/exchange (implicit-solvent GIAO errors can reach several ppm); consider excluding or setting exclude_exchangeable_h = true.'],
  [/^柔性多氢键给体提示（([^，]+)，候选 ([^）]+)）：气相优化可能过度稳定分子内氢键，使柔性构象塌缩；max_conformers=(\\d+) 可能过早截断低能构象。建议使用 opt_solvation=cpcm，可启用多氢键分层选帧；采用纯能量排序时可检查更宽预算的敏感性。$/,'[Flexible Multi-HBD] ($1, candidates $2): gas-phase opt may over-stabilize intramolecular H-bonds and collapse conformers; max_conformers=$3 may truncate low-energy states early. Consider opt_solvation=cpcm and H-bond stratified selection.'],
  [/^Bally \\/ DU4 耦合：已配对实验 ｜ Bally–Rablen 平均 \\|ΔJ\\| = ([\\d.]+) Hz（(\\d+) 条） ｜ DU4 平均 \\|ΔJ\\| = ([\\d.]+) Hz（(\\d+) 条）$/,'Bally / DU4 coupling: paired with experiment | Bally–Rablen mean |ΔJ| = $1 Hz ($2 pairs) | DU4 mean |ΔJ| = $3 Hz ($4 pairs)'],
  [/^评分失败：DP5 评分超时（(\\d+) 秒）$/,'Scoring failed: DP5 timed out ($1 s)'],
  [/^评分失败：(.+)$/,'Scoring failed: $1'],
  [/^运行环境未配置：(.+)$/,function(_,msg){return 'Runtime not configured: '+msg.replace('未配置 DP5 运行环境：请配置 dp5_runtime.json 或同时设置 DP5_PYTHON / DP5_UPSTREAM','configure dp5_runtime.json or set both DP5_PYTHON and DP5_UPSTREAM');}],
  [/^ECD：已配对实验（(\\d+) 个候选）$/,'ECD: paired with experiment ($1 candidates)'],
  [/^(H\\d+\\/H\\d+)（连 ([^）]+)）$/,'$1 (on $2)'],
  [/^对比图 · (.+)$/,'Comparison · $1'],
  [/^候选叠图 · (.+)$/,'Candidate Overlay · $1'],
  [/^原始谱 · (.+)$/,'Raw Spectrum · $1'],
  [/^归一谱 · (.+)$/,'Normalized Spectrum · $1'],
  [/^展示谱 · (.+)$/,'Display Spectrum · $1'],
  [/^(?:.*(?: · 得分 |: (?:仅计算残差|得分) ).*)$/,function(m){return m.replace(/仅计算残差/g,'Residuals only').replace(/得分/g,'Score').replace(/ ｜ /g,' | ');}]
  ,[/^JHH_fast 耦合：(.+)$/,function(_,b){return 'JHH_fast coupling: '+b.replace('已配对实验','paired with experiment').replace('多样品未配对实验','unpaired multi-sample experiment').replace('仅理论计算','theory only').replace('未启用或未生成','disabled or not generated').replace(/平均 \\|ΔJ\\| = ([\\d.]+) Hz（(\\d+) 条）/g,'mean |ΔJ| = $1 Hz ($2 pairs)').replace(/ ｜ /g,' | ');}]
  ,[/^(DP4\\+|STS)（(NMR_[a-z]+)）$/,'$1 ($2)']
  ,[/^方法 (NMR_[a-z]+) · (.+)$/,'Method $1 · $2']
  ,[/^(.*?)DP4\\+ 基于 STX150 分布，STS 方案 C 直接预测碳位移；两类分数独立解读，完整原始字段见 v5_candidates\\.csv \\/ v5_signals\\.csv。$/,function(_,p){return p.replace('（跨溶剂外推）',' (cross-solvent transfer)')+'DP4+ uses STX150 error distributions and STS scheme C predicts carbon shifts directly; interpret separately (full raw columns in v5_candidates.csv / v5_signals.csv).';}]
  ,[/^(NMR_[a-z]+) · 逐信号残差与原子编号（(\\d+) 条）$/,'$1 · Signal residuals & atom IDs ($2 rows)']
  ,[/^展开各候选构象能量与布居明细（共 (\\d+) 个候选）$/,'Expand conformer energies & populations ($1 candidates)']
  ,[/^(.+?) 布居 CSV$/,'$1 populations CSV']
  ,[/^(.+?) · ([\\d.]+) K · (\\d+) 个构象 · 已导出 (\\d+) 个 XYZ，覆盖已计算系综布居 ([\\d.]+%)$/,function(_,model,t,n,x,p){return modelLabel(model)+' · '+t+' K · '+n+' conformers · '+x+' XYZ exported, covering '+p+' of computed ensemble';}]
  ,[/^DFT 自由能 · .+$/,modelLabel]
  ,[/^((?:NMR|ECD) \\d+ · )([^·]+)( · .+)$/,function(_,num,label,rest){return num+(REPORT_ZH_EN[label]||label)+rest;}]
  ,[/^全 TDDFT · SMD\\((.+)\\) · (\\d+) 态 · (.+) · 显示能量倍率 (.+)$/,'Full TDDFT · SMD($1) · $2 states · $3 · Display energy scale $4']
  ,[/^(.+?) · 仅理论谱$/,'$1 · Theoretical spectrum only']
  ,[/^需复核 ([\\d.]+ nm)$/,'Review $1']
  ,[/^.*位点未归属.*$/,function(s){return s.replace(/位点未归属/g,'unassigned site');}]
  ,[/^(.+)。跨溶剂项仅作探索性比较。$/,'$1. Cross-solvent comparisons are exploratory only.']
  ,[/^(.+?) 采样 (\\d+)，入选精修 (\\d+)，合格构象 (\\d+)。性质覆盖率仅针对合格集合。$/,'$1 sampled $2, selected $3, retained $4. Property coverage refers to the retained set only.']
  ,[/^(\\d+) 组候选与方法存在强耦合风险，一级近似谱可能不准确。$/,'Strong coupling is possible in $1 candidate and method combinations. First-order spectra may be inaccurate.']
  ,[/^ECD 的 (\\d+) 个原始跃迁中心均在 ([\\d.]+)–([\\d.]+) nm 窗口外。窗口内曲线可能来自展宽尾部。$/,'All $1 original ECD transition centers fall outside the $2–$3 nm window. The visible curve may come from broadened tails.']
  ,[/^性质计算覆盖已计算系综的 ([\\d.]+%)。NOE 使用完整系综权重。$/,'Property calculations cover $1 of computed ensemble. NOE uses full ensemble weights.']
  ,[/^展开 J 耦合理论诊断对（(\\d+) 对）$/,'Expand theoretical diagnostic J pairs ($1 pairs)']
  ,[/^展开 NOE 理论空间距离（(\\d+) 对）$/,'Expand theoretical NOE distances ($1 pairs)']
  ,[/^(\\d+) 峰(?:（(.+)）)?$/,function(_,n,s){return n+' peaks'+(s?' ('+s+')':'');}]
  ,[/^域外（环(\\d+)\\/旋(\\d+)）$/,'Out-of-Domain (ring $1 / rot $2)']
  ,[/^(C\\d+(?:、C\\d+)+)$/,function(_,s){return s.replace(/、/g,', ');}]
  ,[/^(.+?) · Boltzmann 加权平均 · 单构象$/,'$1 · Boltzmann Weighted Average · 1 conformer']
  ,[/^残差整体较低，可继续与 DP4\\+\\/STS、NOE\\/J 交叉核对。$/,'Residuals are relatively low; proceed with cross-checking against DP4+/STS and NOE/J.']
  ,[/^异常分偏高，建议优先核查：(.+)。$/,'Elevated anomaly score; prioritize checking: $1.']
  ,[/^存在局部残差偏离，建议人工核查：(.+)。$/,'Local residual deviations detected; manually inspect: $1.']
  ,[/^发现局部偏离，建议结合原始谱图核查。$/,'Local deviations found; inspect alongside raw spectra.']
  ,[/^超出主力适用域（仅作参考提示，不作强判定）。$/,'Outside primary applicability domain (informational only).']
  ,[/^\\[J显著冲突\\](.*)$/,'[Severe J Conflict]$1']
  ,[/^\\[J中度偏差\\](.*)$/,'[Moderate J Deviation]$1']
];
var _rZhText=new WeakMap(),_rZhAttr=new WeakMap();
function modelLabel(s){
  return REPORT_ZH_EN[s]||s.replace('DFT 自由能','DFT Free Energy').replace('气相优化','Gas-phase optimization').replace('优化 CPCM','Optimization CPCM').replace('气相单点','Gas-phase single point').replace('单点 CPCM','Single point CPCM');
}
function translateReportText(raw){
  if(!raw)return raw;
  var lead=raw.match(/^\\s*/)[0],trail=raw.match(/\\s*$/)[0],core=raw.slice(lead.length,raw.length-trail.length);
  if(!core)return raw;
  if(Object.prototype.hasOwnProperty.call(REPORT_ZH_EN,core))return lead+REPORT_ZH_EN[core]+trail;
  for(var i=0;i<REPORT_PATTERNS.length;i++){
    var rule=REPORT_PATTERNS[i];
    if(rule[0].test(core))return lead+core.replace(rule[0],rule[1])+trail;
  }
  return raw;
}
function applyReportLang(lang,opts){
  lang=(lang==='en')?'en':'zh';
  var prev=window._reportLang;
  window._reportLang=lang;
  document.documentElement.lang=lang==='en'?'en':'zh-CN';
  var btn=document.getElementById('langToggle');
  if(btn){btn.dataset.lang=lang;btn.textContent=lang==='en'?'中文 / EN':'EN / 中文';btn.setAttribute('aria-label',lang==='en'?'Switch to Chinese':'切换到英文');}
  var walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,{
    acceptNode:function(node){
      var p=node.parentElement;
      if(!p||p.id==='langToggle'||p.tagName==='OPTION'||p.tagName==='TITLE')return NodeFilter.FILTER_REJECT;
      if(/^(SCRIPT|STYLE|CODE|PRE)$/i.test(p.tagName)||p.closest('svg,script,style,code,pre,[data-no-i18n]'))return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    }
  });
  var node;
  while((node=walker.nextNode())){
    if(!_rZhText.has(node))_rZhText.set(node,node.nodeValue);
    var orig=_rZhText.get(node);
    node.nodeValue=lang==='en'?translateReportText(orig):orig;
  }
  document.querySelectorAll('title,option,[placeholder],[title],[aria-label]').forEach(function(el){
    if(el.id==='langToggle'||el.closest('svg,[data-no-i18n]'))return;
    if(el.tagName==='TITLE'||el.tagName==='OPTION'){
      if(!_rZhText.has(el))_rZhText.set(el,el.textContent);
      var tOrig=_rZhText.get(el);
      el.textContent=lang==='en'?translateReportText(tOrig):tOrig;
    }
    ['placeholder','title','aria-label'].forEach(function(attr){
      if(!el.hasAttribute(attr))return;
      var store=_rZhAttr.get(el);if(!store){store={};_rZhAttr.set(el,store);}
      if(!Object.prototype.hasOwnProperty.call(store,attr))store[attr]=el.getAttribute(attr);
      el.setAttribute(attr,lang==='en'?translateReportText(store[attr]):store[attr]);
    });
  });
  document.querySelectorAll('svg text[data-en]').forEach(function(el){
    if(!_rZhText.has(el))_rZhText.set(el,el.textContent);
    var sOrig=_rZhText.get(el);
    el.textContent=lang==='en'?el.getAttribute('data-en'):sOrig;
  });
  if(!opts?.skipSave&&prev!==lang){try{localStorage.setItem('autoconfonmr_lang',lang);}catch(e){}}
  window.dispatchEvent(new Event('autoconfonmr-lang-changed'));
  reportFrameHeight();
}
window.applyReportLang=applyReportLang;
(function(){
  var btn=document.getElementById('langToggle');
  if(btn)btn.addEventListener('click',function(){applyReportLang(window._reportLang==='en'?'zh':'en')});
  window.addEventListener('message',function(event){
    if(window.parent===window||event.source!==window.parent)return;
    var msg=event.data||{};
    if(msg.type==='autoconfonmr-set-lang'&&(msg.lang==='en'||msg.lang==='zh'))applyReportLang(msg.lang,{skipSave:true});
  });
  var saved='zh';try{saved=localStorage.getItem('autoconfonmr_lang')||'zh';}catch(e){}
  if(saved==='en')applyReportLang('en',{skipSave:true});else window._reportLang='zh';
})();
window.addEventListener('load',reportFrameHeight);window.addEventListener('resize',reportFrameHeight);
if('ResizeObserver' in window)new ResizeObserver(reportFrameHeight).observe(document.body);
setTimeout(reportFrameHeight,100);setTimeout(reportFrameHeight,700);
"""
    conformers_only = data.get('conformers_only', False)
    mode = _report_mode(data)
    preview = data.get('prediction_status') if not conformers_only else None
    sections = [('conformers','构象能量与布居')] if conformers_only else [('step1','概览')]
    if not conformers_only and data.get('dp5_scores'):
        sections.append(('dp5','DP5'))
    if data['ann_pra']:
        sections.append(('ann-pra','ANN-PRA'))
    if not conformers_only:
        if data['statistics'] and len(data['candidates']) > 1: sections.append(('step3','候选排序'))
        if data.get('v5_candidates'): sections.append(('v5-scores','分档标定'))
        if data.get('conformer_populations'): sections.append(('conformers','构象能量与布居'))
    if data.get('structures_3d'):
        sections.append(('structure3d','3D 结构'))
    if not conformers_only and not preview:
        sections.append(('step2','位点误差'))
    if data.get('stereocheck'): sections.append(('stereocheck','单候选复核'))
    if data.get('population'): sections.append(('popcheck','布居敏感性'))
    sections.append(('downloads','下载与核对'))
    if data.get('noe') or data.get('j_pairs') or data.get('coupling_rows') or data.get('j_signal_rows') or data['coupling'].get('j_diagnostic_pairs'):
        sections.insert(-1, ('couplings','J／NOE'))
    elif data.get('ch2_audit') or data.get('ch2_crossings'):
        sections.insert(-1, ('couplings','CH₂ 审计'))
    plots = data.get('spectra_plots', [])
    hint = ('可查看「全部候选 + 实验谱」对比，或在「视图」中选择「单候选 vs 实验谱」指定任意候选与实验谱逐一对标（支持同基线叠合）。'
            if any(plot['kind'] == 'vs_exp' for plot in plots) else '使用视图和候选选项切换已生成的谱图。')
    spectra = _plot_section('spectra', '模拟核磁谱图', plots, escape,
                            ('<p class="note">'+hint
                             + (f' <a href="{_SPECTRUM_PEAKS}">下载 spectrum_peaks.csv</a>' if data.get('has_spectrum_peaks') else '')
                             + '</p>'))
    ecd = _plot_section('ecd', 'TDDFT ECD 光谱', data.get('ecd_plots', []), escape,
                        _ecd_report_detail(data.get('ecd') or {}, escape))
    if spectra:
        sections.insert(-1, ('spectra', '模拟核磁谱图'))
    if ecd:
        sections.insert(-1, ('ecd', 'TDDFT ECD 光谱'))
    body = '<nav class="report-nav" aria-label="报告目录">'+''.join(
        f'<a href="#{anchor}">{label}</a>' for anchor,label in sections)+'</nav>'
    if preview:
        if _prediction_only(preview):
            heading = '纯预测'
            waiting = '已选择纯预测，未读取实验资料。'
            explanation = '本报告仅展示理论结果，不进行实验排名。'
        else:
            heading = '位移比较状态'
            waiting = {'assignment_required': '已有实验峰表，尚缺原子归属。',
                       'theory_only': '未找到实验核磁位移表。'}.get(preview.get('shift_status'), mode)
            if not preview.get('shift_status') and 'prediction' not in preview:
                waiting = preview.get('waiting') or waiting
            explanation = '各模块的实验配对状态见对应章节。'
        body += (f'<section id="step1"><h2>{heading}</h2><p>{escape(waiting)}</p>'
                 f'<p class="report-scope">{explanation}</p>'+_executive_summary(data, escape)+'</section>')
    if conformers_only:
        body += _conformer_section(data, escape)
    else:
        body += (('' if preview else _step1(data, escape))+(_dp5_section(data, escape) if data.get('dp5_scores') else '')+_v62_section(data, escape)+_polyol_section(data, escape)
                 +_stereocheck_section(data, escape)+_population_section(data, escape)+_ann_section(data, escape))
        if data['statistics'] and len(data['candidates']) > 1:
            body += _step3(data, escape)
    if data.get('v5_candidates'):
        def _fmt_v5(row, k):
            raw = row.get(k, '')
            if k in ('method', 'candidate', 'signal', 'atoms', 'bucket', 'solvent', 'TMS_source', 'STS_source', 'STS_status'):
                return raw or '–'
            if raw in ('', None):
                return '–'
            try:
                val = float(raw)
            except (TypeError, ValueError):
                return str(raw)
            if not math.isfinite(val):
                return '–'
            if k in ('DP4_C_pct', 'DP4_H_pct', 'DP4_CH_pct', 'STS_Prel_pct'):
                return f'{val:.1f}'
            if k in ('STS_MAE', 'STS_RMSD'):
                return f'{val:.2f}'
            if k in ('STS_Pmean', 'STS_p'):
                return '<0.001' if 0 < val < 0.001 else f'{val:.3f}'
            if k in ('DP4_error', 'STS_error'):
                return f'{val:+.2f}'
            return f'{val:.2f}'
        def grid(records, labels, fields):
            return _compact_table(labels, [[_fmt_v5(r, k) for k in fields] for r in records], escape, limit=len(records))
        first = data['v5_candidates'][0]
        solvent_parts = []
        if first.get('solvent') or first.get('cpcm'):
            solvent_parts.append(f"CPCM {first.get('cpcm') or first.get('solvent')}")
        if first.get('TMS_source'):
            solvent_parts.append(f"TMS {first['TMS_source']}")
        if first.get('STS_source'):
            sts_tag = f"STS {first['STS_source']}"
            if str(first.get('STS_transfer', '')).lower() == 'true' or str(first.get('DP4_transfer', '')).lower() == 'true':
                sts_tag += '（跨溶剂外推）'
            solvent_parts.append(sts_tag)
        meta_line = (' · '.join(solvent_parts) + '；') if solvent_parts else ''
        body += '<section id="v5-scores"><h2>ORCA 7 · 分档标定与信号复核</h2>'
        body += '<p class="note">' + escape(meta_line) + 'DP4+ 基于 STX150 分布，STS 方案 C 直接预测碳位移；两类分数独立解读，完整原始字段见 v5_candidates.csv / v5_signals.csv。</p>'
        for row in data['v5_candidates']:
            if row.get('STS_review'):
                body += '<p class="note">' + escape(row['method']+' · '+row['candidate']+' · '+row['STS_review']) + '</p>'
        labels, fields = ['档位', '候选'], ['method', 'candidate']
        if _can_export_rankings(data):
            labels.extend(['DP4+ C (%)', 'DP4+ H (%)', 'DP4+ 合计 (%)', 'STS Prel (%)'])
            fields.extend(['DP4_C_pct', 'DP4_H_pct', 'DP4_CH_pct', 'STS_Prel_pct'])
        body += grid(data['v5_candidates'], labels + ['STS Pmean', 'STS MAE', 'STS RMSD'],
                     fields + ['STS_Pmean', 'STS_MAE', 'STS_RMSD'])
        for mid in data['methods']:
            rows = [r for r in data['v5_signals'] if r['method'] == mid]
            if rows:
                body += _details(
                    f'{mid} · 逐信号残差与原子编号（{len(rows)} 条）',
                    grid(
                        rows,
                        ['候选', '信号', '原子', '实验', 'DP4+ 拟合', 'DP4+ 残差', 'STS 预测', 'STS 残差', 'STS p'],
                        'candidate signal atoms experimental_ppm DP4_scaled DP4_error STS_ppm STS_error STS_p'.split(),
                    ),
                    escape,
                )
        body += '</section>'
    if not conformers_only and data.get('conformer_populations'):
        body += _conformer_section(data,escape)
    body += render_structures(data.get('structures_3d', []), escape, conformers_only=conformers_only)
    if not conformers_only and not preview:
        body += _step2(data, escape)
    body += _auxiliary(data, escape)+spectra+ecd
    body += '<section id="downloads"><h2>下载与核对</h2>'
    body += '<p class="portable-note">报告可离线阅读。下载附件时请保留原目录及配套文件。</p>'
    body += '<div class="toolbar-inline">'
    if data.get('residuals'):
        body += '<button type="button" class="export-csv-btn" data-export-table="residuals">从本页导出当前残差 CSV</button>'
    if _can_export_rankings(data):
        body += '<button type="button" class="export-csv-btn" data-export-table="rankings">从本页导出排序 CSV</button>'
    body += '</div>'
    if conformers_only or data.get('publish_summary'):
        body += '<p><a href="module_exports/conformers/summary.json">构象汇总 JSON</a></p>'
    if data.get('plot_downloads'):
        body += '<h3>静态谱图 SVG</h3><ul>'
        for name, label in data['plot_downloads']:
            body += f'<li><a href="{escape(name)}">{escape(label)}</a></li>'
        body += '</ul>'
    if data.get('model_shift_rows'):
        body += '<p><a href="model_shift_results.csv">下载按计算模型编号的位移结果</a></p>'
    if data.get('has_model_inputs'):
        body += ('<p><a href="model_experiment.csv">计算模型编号实验表</a> · '
                 '<a href="model_assignments.csv">实际采用的归属表</a></p>')
    evidence = data.get('comparison_evidence') or {}
    if evidence:
        rows = []
        for item in (evidence.get('shifts') or []) + (evidence.get('j') or []):
            label = item.get('model') or f'{item.get("method", "")} / {item.get("nucleus", "")}'
            unit = 'Hz' if 'model' in item else 'ppm'
            cells = [label, item.get('candidate', ''), str(item.get('signals', '')),
                     f'{item.get("mae", float("nan")):.2f}', f'{item.get("rmse", float("nan")):.2f}',
                     f'{item.get("max_abs", float("nan")):.2f}', data.get('display_signals', {}).get(
                         (item.get('method'), item.get('max_signal')), item.get('max_signal', '')), unit]
            rows.append('<tr>'+''.join('<td>'+escape(cell)+'</td>' for cell in cells)+'</tr>')
        body += ('<h3>逐候选误差</h3>'
                 '<p>位移误差来自该样品的拟合。J 只列已与实验配对的记录。</p>'
                 + _details(f'展开逐候选误差（{len(rows)} 条）',
                    '<div class="aux-table"><table><thead><tr><th>方法</th><th>候选</th><th>信号数</th>'
                    '<th>MAE</th><th>RMSE</th><th>最大误差</th><th>最大误差信号</th>'
                    '<th>单位</th></tr></thead><tbody>'+''.join(rows)+'</tbody></table></div>',escape)
                 + ('<p>实测 J 未评估。</p>' if evidence.get('j_status') == 'not_evaluated' else '')
                 + '<p><a href="comparison_evidence.json">证据数据</a> · '
                 '<a href="reproducibility_manifest.json">比较指纹</a></p>')
    body += '</section>'
    warnings = data['warnings']
    extra = ''
    if warnings and not preview:
        extra = '<section>'+_details(f'输入与流程提示（{len(warnings)} 条）',
                    '<ul>'+''.join('<li>'+escape(item)+'</li>' for item in warnings)+'</ul>',escape)+'</section>'
    # Offline copies travel separately from the project. Do not print a host path.
    source = str(data.get('source') or '')
    source_note = (f'<p>结果目录：{escape(source)}</p>'
                   if source and not re.search(r'[/\\:]', source) else '')
    return ('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">' + data.get('sample_marker', '') +
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>诊断报告 · '+escape(data['title'])+'</title><style>'+css+structure_style+'</style></head><body>'
            '<header><h1>Auto-ConfoNMR 诊断报告 · '+escape(data['title'])+'</h1>'
            '<p><span>生成时间：'+escape(data['generated'])+'</span> ｜ <strong>'+escape(mode)+'</strong></p>'
            +source_note+
            '<div class="report-toolbar"><button type="button" id="langToggle" class="lang-toggle" data-lang="zh" aria-label="Switch language">EN / 中文</button><button type="button" id="copy-summary">复制科研摘要</button>'
            '<button type="button" id="print-report">打印 / 导出 SI PDF</button>'
            '<span id="print-help" hidden>请单独打开离线报告打印。</span></div>'
            '<textarea hidden readonly id="summary-text" aria-label="选中摘要后复制" rows="5" style="width:100%;box-sizing:border-box"></textarea></header><main>'
            +body+extra+'</main><script>'+script+structure_script+'</script></body></html>')


def registered_links(page: str, keys: dict[str, str], unavailable=frozenset()) -> str:
    """Project a verified sample into Studio without editing the offline file."""
    from report_index import download_links

    links = download_links(page)
    if (unavailable.intersection(keys) or {name for _, _, name in links} != keys.keys() | unavailable
            or any(not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', key)
                   for key in keys.values())
            or len(set(keys.values())) != len(keys)):
        raise ValueError('Report links do not match registered files')
    parts, offset = [], 0
    for start, end, name in links:
        if name in unavailable:
            link = '<a aria-disabled="true" title="旧版附件含本机信息，请重新发布">（需重新发布）'
        else:
            key = keys[name]
            link = f'<a href="#download-{key}" data-file-key="{key}">'
        parts.extend((page[offset:start], link))
        offset = end
    parts.append(page[offset:])
    # Both new and existing P09 headers include the absolute private release directory.
    return re.sub(r'<p>结果目录：[^<]*</p>', '', ''.join(parts), count=1)


def sample_marker(destination, checked_sha256):
    """Bind a newly staged HTML page to its sample and the outputs it summarizes."""
    from science_runtime import digest
    marker = hashlib.sha256(checked_sha256.encode('ascii'))
    for name in ('comparison_results.json', 'comparison_status.json', 'prediction_status.json',
                 'module_exports/conformers/summary.json', 'module_exports/coupling/comparison_status.json',
                 'module_exports/noe/noe_summary.json', 'module_exports/ecd/metadata.json',
                 'module_exports/spectra/spectrum_protocol.json'):
        path = destination / name
        if path.is_file():
            marker.update((name + '=' + digest(path)).encode('ascii'))
    return f'<meta name="confonmr-sample" content="{marker.hexdigest()}">'


def build(destination, report=None, residuals=None, warnings=None):
    """Write 诊断报告.html next to the comparison outputs and return its path."""
    destination = Path(destination)
    data = collect(destination, residuals=residuals, report=report, warnings=warnings)
    if (report or {}).get('publish_attachments'):
        data['publish_summary'] = (destination/'module_exports/conformers/summary.json').is_file()
        data['plot_downloads'] = _publish_plots(destination, data)
        if report.get('checked_sha256'):
            data['sample_marker'] = sample_marker(destination, report['checked_sha256'])
    if data['model_shift_rows']:
        csv_path = destination/'model_shift_results.csv'
        csv_tmp = csv_path.with_suffix('.csv.tmp')
        with csv_tmp.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, ['method', 'candidate', 'signal', 'nucleus', 'experimental_ppm',
                                            'fitted_ppm', 'residual_ppm'], extrasaction='ignore')
            writer.writeheader()
            writer.writerows(data['model_shift_rows'])
        csv_tmp.replace(csv_path)
    path = destination/'诊断报告.html'
    html_tmp = path.with_suffix('.html.tmp')
    html_tmp.write_text(render(data), encoding='utf-8')
    html_tmp.replace(path)
    return path


def main(argv=None):  # pragma: no cover - manual regeneration
    import argparse
    parser = argparse.ArgumentParser(description='从比较结果目录重新生成离线诊断报告')
    parser.add_argument('destination')
    args = parser.parse_args(argv)
    print(build(args.destination))


if __name__ == '__main__':  # pragma: no cover
    main()
