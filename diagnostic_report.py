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
        return _inline_svg(drawer.GetDrawingText())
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


def _heat_views(mol, c_map, h_map, kept_h_orig=None, h_labels=None, ch_info=None, template_2d=None):
    """Render aligned 2D views (combined, 13C, 1H, and full C/H atom numbering)."""
    views = []
    kept_h = set(kept_h_orig or ())
    h_tag = dict(h_labels or {})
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
            comb_notes[orig] = '{}:{:+.2f}'.format(orig, h_val)
        elif c_val is not None and (h_val is None or c_ratio >= h_ratio):
            comb_notes[orig] = '{}:{:+.1f}'.format(orig, c_val)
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
        c_notes = {orig: '{}:{:+.1f}'.format(orig, val) for orig, val in c_map.items()}
        c_svg = _draw_heavy_svg(mol, c_hl, c_notes, template_2d=template_2d)
        if c_svg:
            views.append(('c13', '仅 ¹³C', c_svg))
        h_hl = {orig: _halo_rgba(abs(val)/HEAT_H) for orig, val in h_map.items()}
        h_notes = {}
        for orig, val in h_map.items():
            lbl = str(orig) if orig in kept_h else h_tag.get(orig, 'H')
            h_notes[orig] = '{}:{:+.2f}'.format(lbl, val)
        h_svg = _draw_heavy_svg(mol, h_hl, h_notes, template_2d=template_2d)
        if h_svg:
            views.append(('h1', '仅 ¹H', h_svg))
    depict = _depict_mol(mol)
    idx_notes = {}
    for atom in depict.GetAtoms():
        orig = atom.GetIntProp('_orig_idx')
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
            'candidates': [], 'methods': [], 'residuals': residuals or [], 'sts_residuals': {},
            'coupling': _read_json(destination/'module_exports/coupling/comparison_status.json')
                        or result.get('coupling') or {},
            'ecd': _read_json(destination/'module_exports/ecd/metadata.json') or result.get('ecd') or {}}
    coverage = (result or _read_json(destination/'comparison_status.json')).get('coverage_warnings') or []
    data['warnings'] = list(dict.fromkeys([*coverage, *data['warnings']]))
    candidates = {cid for entries in data['descriptive'].values() for cid in entries}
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
    data['ann_pra'] = _ann_pra(destination)
    data['coupling_rows'] = _coupling(destination)
    data['du4_rows'] = [row for row in _read_csv(destination/'module_exports/coupling/DU4_comparison.csv')
                        if row.get('status') != 'unpaired_for_sample']
    module_dir = destination/'module_exports'
    data['noe'] = _read_json(module_dir/'noe/noe_summary.json')
    data['noe_references'] = _read_csv(module_dir/'noe/noe_reference_candidates.csv')
    data['noe_pairs'] = _read_csv(module_dir/'noe/noe_diagnostic_pairs.csv')
    data['noe_comparison'] = _read_csv(module_dir/'noe/noe_comparison.csv')
    data['j_pairs'] = _read_csv(module_dir/'coupling/J_diagnostic_pairs.csv')
    data['snapshot'] = {(row.get('method') or None, row['candidate'], row['signal']): row
                        for row in _read_csv(destination/'assignment_snapshot.csv')}
    data['inputs'] = {method: _read_csv(destination/('method'+method+'_comparison_input.csv'))
                      for method in data['methods']}
    data['geometries'] = {}
    folder = destination/'geometries'
    if folder.is_dir():
        for path in sorted(folder.glob('*.xyz')):
            data['geometries'][path.stem] = _geometry(path)
    data['charges'] = {cid: _candidate_charge(destination, result, cid) for cid in data['geometries']}
    if residuals is None:
        data['residuals'] = _recompute_residuals(data)
    return data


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
        value = next((row[key] for key in ('error_hz', 'abs_error_hz', 'delta_hz')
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
def _step1(data, escape):
    cards = []
    branches = data['absolute'].get('branches') or {}
    statuses = {'not_evaluated': '尚未评估', 'no_ranking_available': '尚未评估（无可用排名）'}
    evaluated = sum(record.get('status', 'evaluated' if 'red_line_triggered' in record else 'not_evaluated')
                    == 'evaluated' for record in branches.values())
    suspect = bool(data['absolute'].get('candidate_set_suspect'))
    if suspect:
        lamp, status = 'red', '亮起（候选集很可能不含真实结构）'
        message = '；'.join(data['red_lines']) or '至少一个分支的赢家触发绝对偏差红线。'
    elif not evaluated:
        lamp, status, message = 'neutral', '尚未评估', '没有可用于红线判断的分支结果。'
    elif evaluated < len(branches):
        lamp, status, message = 'neutral', '部分评估', '已评估分支均未触发红线，其余分支见下表。'
    else:
        lamp, status, message = 'green', '未触发', '赢家候选的绝对偏差均在阈值内。'
    cards.append('<div class="lamp {0}"><b>LIT-02 全局怀疑灯：{1}</b>'
                 '<p>{2}</p></div>'.format(lamp, status, escape(message)))
    if branches:
        head = ('<table><thead><tr><th>分支</th><th>赢家</th><th>C CM AE</th><th>C CMaxErr</th>'
                '<th>H CM AE</th><th>H CMaxErr</th><th>红线</th></tr></thead><tbody>')
        body = []
        for key, record in branches.items():
            outcome = statuses.get(record.get('status'), '是' if record.get('red_line_triggered') else '否')
            body.append('<tr><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td><td>{4}</td><td>{5}</td>'
                        '<td>{6}</td></tr>'.format(
                            escape(key), escape(record.get('winner', '–')), _fmt(record.get('C_CMAE')),
                            _fmt(record.get('C_CMaxErr')), _fmt(record.get('H_CMAE')), _fmt(record.get('H_CMaxErr')),
                            outcome))
        cards.append(head+''.join(body)+'</tbody></table>')
    checks = []
    checks.append(('HALA 重原子邻位碳异常', data['hala']))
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
    descriptive = {}
    for row in data['residuals']:
        descriptive.setdefault((row['method'], row['candidate']), []).append(row)
    template_2d = None
    charges = data.get('charges', {})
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
            buttons.append('<button data-target="{0}" class="tab">{1} / {2}</button>'.format(
                escape(key), escape(candidate), escape(label)))
            geometry = data['geometries'].get(candidate)
            mol = _mol_from_geometry(geometry, charges.get(candidate, 0)) if geometry else None
            kept_h, target_map = _depict_target_map(mol) if mol is not None else (set(), {})
            heavy_info, h_to_parent = _ch_correspondence(mol, kept_h) if mol is not None else ({}, {})
            snapshot_method = method[4:] if is_sts else method
            atoms_by_signal = {
                row['signal']: (data['snapshot'].get((snapshot_method, candidate, row['signal']))
                                or data['snapshot'].get((None, candidate, row['signal'])) or {}).get('atoms', '')
                for row in rows}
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
                                    h_labels[target] = str(orig_a) if orig_a in kept_h else 'H{}'.format(orig_a)
            views = _heat_views(
                mol, c_map, h_map, kept_h_orig=kept_h, h_labels=h_labels,
                ch_info=heavy_info, template_2d=template_2d) if mol is not None else []
            if views:
                vbtns = ''.join(
                    '<button type="button" class="vbtn{0}" data-view="{1}">{2}</button>'.format(
                        ' on' if idx == 0 else '', vkey, escape(vlabel))
                    for idx, (vkey, vlabel, _) in enumerate(views))
                vstages = ''.join(
                    '<div class="svg-view" data-view="{0}"{1}>{2}</div>'.format(
                        vkey, '' if idx == 0 else ' style="display:none"', vsvg)
                    for idx, (vkey, _, vsvg) in enumerate(views))
                strip = _ch_strip(heavy_info, escape)
                nuclei = {row['nucleus'] for row in rows}
                thresholds = ' ｜ '.join('{} 阈值 {} ppm'.format(label, value)
                                        for element, label, value in [('C', '¹³C', HEAT_C), ('H', '¹H', HEAT_H)]
                                        if element in nuclei)
                svg_card = (
                    '<div class="svg-card">'
                    '<div class="view-bar">{0}</div>'
                    '<div class="svg-stage">{1}</div>'
                    '<div class="legend"><div class="legend-bar"></div>'
                    '<div class="legend-labels"><span>0% 吻合</span><span>50% 关注</span><span>≥100% 达到阈值</span></div>'
                    '<div class="legend-cap">{2} · 标签为「原子标号:误差」；立体氢直标于 H，亚甲基列双氢，甲基仅列 1 代表氢</div>'
                    '</div>{3}</div>'
                ).format(vbtns, vstages, thresholds, strip)
            else:
                svg_card = '<p class="note warn">无 2D 结构（缺少 RDKit 或几何文件），仅显示残差表。</p>'
            hint = _lesion_hint(mol, atoms_by_signal, hot, escape)
            if not hint:
                exceeds = any(abs(row['residual_ppm']) >= (HEAT_C if row['nucleus'] == 'C' else HEAT_H)
                              for row in rows)
                hint = ('<div class="note warn">有信号达到残差阈值，详见下表。</div>' if exceeds else
                        '<div class="note ok"><b>残差健康</b><p>当前候选的信号偏差均低于残差阈值。</p></div>')
            side = '<div class="diag-side">{0}{1}</div>'.format(_summary_card(rows), hint)
            table = ['<table class="sortable"><thead><tr><th>信号</th><th>核种</th><th>实验 δ</th>'
                     '<th>拟合 δ</th><th>误差 ppm</th><th>原子（C/H 对应标号）</th></tr></thead><tbody>']
            for row in rows:
                atoms_fmt = escape(_format_atom_cell(
                    atoms_by_signal[row['signal']], row['nucleus'], heavy_info, h_to_parent))
                row_thr = HEAT_C if row['nucleus'] == 'C' else HEAT_H
                err = abs(row['residual_ppm'])
                row_cls = ' class="hot-row"' if err >= row_thr else (' class="mid-row"' if err >= 0.5*row_thr else '')
                table.append('<tr{6}><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td><td>{4}</td><td>{5}</td></tr>'.format(
                    escape(row['signal']), escape(row['nucleus']), _fmt(row['experimental_ppm']),
                    _fmt(row['fitted_ppm']), '{:+.3f}'.format(row['residual_ppm']), atoms_fmt, row_cls))
            table.append('</tbody></table>')
            panels.append('<div class="panel" id="{0}" style="display:none"><div class="flex">{1}{2}</div>{3}</div>'.format(
                escape(key), svg_card, side, ''.join(table)))
    if not panels:
        return '<section id="step2"><h2>第 2 步 · 2D 原子残差热力图</h2><p>没有可用的比较结果。</p></section>'
    return ('<section id="step2"><h2>第 2 步 · 交互式 2D 原子残差热力图</h2>'
            '<p class="note">保留重原子骨架与立体氢（隐去冗余非手性氢）；图中每处均带 PDB 对应标号，可一键切换综合 / ¹³C / ¹H / 原子与氢标号视图。'
            '热力图只提示排查方向，不构成结构判定。</p><div class="tabs">{0}</div>{1}</section>').format(
                ''.join(buttons), ''.join(panels))


def _lesion_hint(mol, atoms_by_signal, hot, escape):
    if not hot or mol is None:
        return ''
    groups = _clusters(hot, _neighbours(mol))
    texts = []
    for group in groups[:5]:
        labels = []
        for index in group:
            signal = next((name for name, atoms in atoms_by_signal.items() if str(index+1) in atoms.split(';')),
                          '?')
            labels.append('原子 {}({})'.format(index+1, signal))
        texts.append('、'.join(labels)+'（相邻热点间隔 ≤2 键，可能属于同一处归属/构象异常）')
    return '<div class="note warn"><b>病灶提示</b><ul>'+''.join(
        '<li>'+escape(text)+'</li>' for text in texts)+'</ul></div>'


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
    ann = data['ann_pra']
    ann_text = '未启用或未生成' if not ann else ann.get('note') or '已生成（见第 1 步）'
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
    summary = ('<ul><li>ANN-PRA：{0}</li><li>Bally / DU4 耦合：{1}</li><li>ECD：{2}</li></ul>'.format(
        escape(ann_text), escape(coupling_text), escape(ecd_text)))
    return ('<section id="step3"><h2>第 3 步 · 多范式正交投票板</h2>'
            '<p class="note">不同范式基于不同物理量，排序冲突时先核查实验归属与计算质量，再谈结构结论。</p>'
            + table+summary+'</section>')


def _auxiliary(data, escape):
    noe, j = data.get('noe') or {}, data['coupling'].get('j_diagnostic_pairs') or {}
    j_pairs = data.get('j_pairs') or []
    if not (noe or j or j_pairs):
        return ''

    def table(headers, rows):
        if not rows:
            return ''
        headings = ''.join('<th>'+escape(h)+'</th>' for h in headers)
        cells = ''.join('<tr>'+''.join('<td>'+escape(c)+'</td>' for c in row)+'</tr>' for row in rows)
        return '<div class="aux-table"><table><thead><tr>'+headings+'</tr></thead><tbody>'+cells+'</tbody></table></div>'

    parts = ['<section><h2>辅助证据 · NOE 空间距离与 J 耦合</h2>']
    notes = {note for relation, note in [(noe.get('isomer_relation'), noe.get('alignment_note')),
                                         (j.get('isomer_relation'), j.get('note'))]
             if relation and relation.startswith('regioisomer_') and note}
    for note in sorted(notes):
        parts.append('<p class="note warn"><strong>区域/骨架异构体拓扑对齐</strong> '+escape(note)+'</p>')
    if noe:
        parts.append('<h3>NOE 空间距离</h3>')
        ref = next((row for row in data.get('noe_references', []) if row.get('is_selected') == 'True'),
                   noe.get('reference') or {})
        if ref:
            level = '暂定内标' if ref.get('reference_status') == 'provisional_reference' else '推荐内标'
            parts.append(f'<p>{level} · {escape(ref.get("signal", ""))} · r<sub>std</sub> = '
                         f'{_fmt(ref.get("r_std_angstrom"), 3)} Å</p>')
        elif noe['status'] == 'no_hh_pairs':
            parts.append('<p class="note">候选缺少完整构象或可用氢对。</p>')
        else:
            parts.append('<p>暂无公共短距 1H–1H 内标。表中保留有效距离。</p>')
        if noe.get('experiment_status') == 'unpaired_for_sample':
            parts.append('<p class="note">本样品未配对 NOE 实验，以下为理论距离。</p>')
        noe_cids = list(noe.get('weight_model') or {})
        parts.append(table(['NOE 氢对', 'Δr (Å)', *[cid+' r_eff (Å) / I_rel' for cid in noe_cids]],
                           [[r['signal'], _fmt(r['delta_r_angstrom']),
                             *[f'{_fmt(r.get(cid+"_r_eff_angstrom"))} / {_fmt(r.get(cid+"_relative_intensity"), 3)}'
                               for cid in noe_cids]] for r in (data.get('noe_pairs') or [])[:10]]))
        comparisons = noe.get('comparison') or {r['candidate']: r for r in data.get('noe_comparison', [])}
        parts.append(table(['候选', '过零拟合 R²', '距离平均相对误差 (%)'],
                           [[cid, _fmt(r.get('R2'), 3), _fmt(r.get('mean_rel_error_percent'))]
                            for cid, r in comparisons.items()]))
    if j_pairs:
        parts.append('<h3>J 耦合诊断对（带符号预测值）</h3>')
        cids = j.get('candidates') or [key[:-5] for key in j_pairs[0] if key.endswith('_J_hz')]
        top = [row for track in ('³J_HH', '²J_HH') for row in
               [r for r in j_pairs if r.get('track') == track][:5]]
        parts.append(table(['J 氢对', '键程', 'ΔJ (Hz)', *[cid+' J (Hz)' for cid in cids], '类别复核'],
                           [[r['signal'], r['track'], _fmt(r['delta_j_max_hz']),
                             *[_fmt(r.get(cid+'_J_hz')) for cid in cids],
                             '核对 DU4 类别' if r.get('needs_class_review') == 'True' else '–'] for r in top]))
    parts.append('</section>')
    return ''.join(parts)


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
.lamp.neutral{background:#f0f3fa;border-left-color:#64748b}
.note{background:#eef2ff;border-radius:8px;padding:10px 14px;margin:8px 0;font-size:13px}
.note.warn{background:#fff4e6;border-left:4px solid #f59f00}
.note.ok{background:#ecfdf5;border-left:4px solid #16a34a}
.note p{margin:4px 0 0}
.tabs{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}
.tab{border:1px solid #c7d2fe;background:#eef2ff;border-radius:16px;padding:6px 14px;cursor:pointer;font-size:12px;font-weight:500}
.tab.on{background:#3b5bdb;color:#fff;border-color:#3b5bdb}
.flex{display:grid;grid-template-columns:minmax(380px,560px) minmax(260px,1fr);gap:18px;align-items:start;margin-bottom:14px}
@media(max-width:860px){.flex{grid-template-columns:1fr}}
.svg-card{border:1px solid #dfe6f2;border-radius:12px;padding:12px 14px;background:#fcfdff}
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
.aux-table{overflow-x:auto}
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
document.querySelectorAll('.vbtn').forEach(function(btn){
  btn.addEventListener('click',function(){
    var card=btn.closest('.svg-card'); if(!card)return;
    card.querySelectorAll('.vbtn').forEach(function(o){o.classList.remove('on')});
    card.querySelectorAll('.svg-view').forEach(function(v){
      v.style.display=(v.dataset.view===btn.dataset.view)?'block':'none';
    });
    btn.classList.add('on');
  });
});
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
    body = (_step1(data, escape)+_step2(data, escape)+_step3(data, escape)+_auxiliary(data, escape))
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
