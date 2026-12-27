"""Bally–Rablen and DU4 FC-only H–H comparisons, plus historical dJ-DP4."""
from collections import defaultdict
import csv
import hashlib
from itertools import product
import json
import math
from pathlib import Path
import re
import tempfile
import time
from module_options import analysis
from protocol_options import coupling_mode

# Audited default cells from the authors' calculator bundled by EasyCalcNMR.
# Excel TDIST truncates its degrees-of-freedom argument to an integer.
PARAMETERS={'TMS':{'H':31.830572727272724,'C':192.29325},
            'sigma':{'H':.185,'C':2.306,'J':.992},'df':{'H':14.18,'C':11.38,'J':3.06},
            'j_slope':.9509,'j_intercept':-.1405,
            'source':'https://doi.org/10.1021/acs.orglett.9b01193',
            'workbook_sha256':'8dcb26b2c67fd66e1a11012ef67b078803655c75784dfb93e5342b2d3a2ff275',
            'df_policy':'Excel legacy TDIST integer truncation'}

# Bally & Rablen, JOC 2011: recommended H-only decontraction/core augmentation,
# FC terms multiplied by 0.9155 (Figure 4/probe-set protocol). This is NOT a
# dedicated 2J fit or a calibrated correction for our ordinary 6-31G(d,p) jobs.
from coupling_methods import BALLY_FACTOR
BALLY_REFERENCE={'factor':BALLY_FACTOR,'source':'Bally–Rablen 165 / ORCA7 J2',
                 'scope':'JHH_fast gas FC, B3LYP/G pcJ-1'}


def parse_fc(text,natoms):
    """Read one blockwise triangular FC J matrix in Hz; never reduced K or total J."""
    from nmrflow import require,NUMBER
    marker='Fermi Contact (FC) contribution to J (Hz):'
    require(text.count(marker)==1,'Expected exactly one FC contribution to J (Hz) table')
    values={};columns=[]
    for line in text.split(marker,1)[1].splitlines():
        p=line.split()
        if not p:continue
        if all(re.fullmatch(r'\d+',v) for v in p):
            columns=[int(v) for v in p]
            require(columns==sorted(set(columns)) and all(1<=v<=natoms for v in columns),'Invalid FC column header')
            continue
        if columns and re.fullmatch(r'\d+',p[0]) and all(re.fullmatch(NUMBER,v) for v in p[1:]):
            row=int(p[0]);cols=[c for c in columns if c<=row]
            require(1<=row<=natoms and len(p)-1==len(cols),'Truncated/invalid FC matrix row')
            for col,token in zip(cols,p[1:]):
                key=tuple(sorted((row,col)));value=float(token.replace('D','E').replace('d','e'))
                require(key not in values and math.isfinite(value),'Duplicate/nonfinite FC matrix value')
                values[key]=value
            continue
        if values:break
    require(all((a,b) in values for a in range(1,natoms+1) for b in range(a+1,natoms+1)),
            'Incomplete FC J matrix; do not average partial output')
    return {'{},{}'.format(a,b):v for (a,b),v in values.items()}


def pair_key(a,b):return '{},{}'.format(*sorted((a,b)))


def group_average(matrix,atoms_a,atoms_b):
    from nmrflow import require
    require(atoms_a and atoms_b and len(set(atoms_a))==len(atoms_a) and len(set(atoms_b))==len(atoms_b)
            and not set(atoms_a)&set(atoms_b),'Invalid/overlapping J equivalence groups')
    pairs=[pair_key(a,b) for a in atoms_a for b in atoms_b]
    require(all(k in matrix for k in pairs),'Missing assigned J pair')
    # Average signed physical couplings before taking an optional absolute value.
    return sum(matrix[k] for k in pairs)/len(pairs)


def graph_from_mol2(path):
    from nmrflow import require
    text=Path(path).read_text(encoding='utf-8')
    require('@<TRIPOS>BOND' in text,'Missing MOL2 bond connectivity')
    graph={}
    for line in text.split('@<TRIPOS>BOND',1)[1].split('@<TRIPOS>',1)[0].splitlines():
        p=line.split()
        if not p:continue
        a,b=int(p[1]),int(p[2]);graph.setdefault(a,set()).add(b);graph.setdefault(b,set()).add(a)
    return graph


def distance(graph,start,end):
    seen={start};layer={start}
    for d in range(1,5):
        layer={n for a in layer for n in graph.get(a,())}-seen
        if end in layer:return d
        seen.update(layer)
    return None


def worksheet_title(prefix,identifier):
    """Keep short names readable; retain long/case-distinct IDs without collisions."""
    # Reserve room for both longer reference prefixes and a deterministic suffix.
    if len(identifier)<=23:return prefix+identifier
    suffix=hashlib.sha256(identifier.encode('utf-8')).hexdigest()[:10]
    return prefix+identifier[:31-len(prefix)-11]+'_'+suffix


def add_scaled_j_sheet(book,raw_sheet,scheme='dj_dp4',basis_matched=False):
    """Add a numeric reference sheet; keep raw cells and probability inputs untouched."""
    from nmrflow import require
    from openpyxl.styles import Alignment,Font,PatternFill
    require(scheme in ('dj_dp4','bally_reference'),'Unknown J worksheet scaling scheme')
    bally=scheme=='bally_reference'
    headers=[cell.value for cell in raw_sheet[1]]
    require(headers and headers[0]=='H atom','Unexpected raw J matrix header')
    atoms=headers[1:]
    require(atoms and all(isinstance(a,int) for a in atoms) and len(set(atoms))==len(atoms),'Invalid J matrix atoms')
    require(raw_sheet.max_row==len(atoms)+1,'Invalid J matrix dimensions')
    title=worksheet_title('Bally参考_' if bally else '经验标度_',raw_sheet.title[2:])
    require(title not in book.sheetnames,'Scaled J sheet already exists: '+title)
    sheet=book.create_sheet(title)
    notes=[
        '整页数值标度后的H–H矩阵（Hz）；原始矩阵见 '+raw_sheet.title,
        '公式：J_scaled = (J_raw - b) / m = (J_raw + 0.1405) / 0.9509',
        '参数：m={}；b={} Hz；来源：{}'.format(PARAMETERS['j_slope'],PARAMETERS['j_intercept'],PARAMETERS['source']),
        '重要：本页将全部非对角元代入同一公式；该经验标度仅适用于³JHH，请自行按原子归属挑选。',
        '默认校准针对B3LYP/6-31G(d,p)//MMFF；本流程DFT几何/自由能权重有差异，标度值仅供参考。',
        '保留原始符号。等价氢组应先平均原始J，再按实验符号约定标度；不要把本页值再次标度或当成实验误差。',
        '²JHH及长程J的本页数值仅是代入公式的结果，未经过相应校准验证；对角线留空。',
    ]
    if bally:
        note5=('当前原始J已采用Bally-Rablen H-only u+1s (8s1p) + 非氢6-31G(d,p)基组计算，几何/自由能权重来自本流程。'
               if basis_matched else
               '当前原始J使用普通6-31G(d,p)：本页为跨基组外推参考，未按本体系验证，不代表实际使用了+1s。')
        notes=[
            'Bally–Rablen H–H参考标度（Hz）；从原始矩阵 '+raw_sheet.title+' 独立生成。',
            '公式：J_reference = 0.9155 × J_raw（乘法，无截距；保留正负号）。',
            '来源：'+BALLY_REFERENCE['source']+'；推荐H-only协议/Figure 4。',
            '文献协议：B3LYP/6-31G(d,p)u+1s[H]，气相，FC-only；u为去收缩，+1s为增加紧s函数。',
            note5,
            '整张H–H矩阵数值标度，含²J/³J/长程J，由使用者自行挑选；这是总体H–H标度，不是²J专属拟合。',
            'CH2同碳²JHH请优先参考CH2_scaling_worksheet.csv中的DU4专用拟合；等价氢先平均原始带符号J。',
        ]
    notes=['ORCA7 JHH_fast · B3LYP/G pcJ-1 gas FC','J = 0.91559 × signed FC','Bally–Rablen 165']
    last_column=len(atoms)+1
    for row,text in enumerate(notes,1):
        sheet.cell(row,1,text);sheet.merge_cells(start_row=row,start_column=1,end_row=row,end_column=last_column)
        sheet.cell(row,1).alignment=Alignment(wrap_text=True,vertical='center');sheet.row_dimensions[row].height=32
    header_row=9
    for col,value in enumerate(headers,1):sheet.cell(header_row,col,value)
    included=0
    for i,a in enumerate(atoms,2):
        require(raw_sheet.cell(i,1).value==a,'Raw J row/column mismatch')
        sheet.cell(header_row+i-1,1,a)
        for j,b in enumerate(atoms,2):
            if a==b:continue
            raw=raw_sheet.cell(i,j).value
            require(isinstance(raw,(int,float)) and math.isfinite(raw),'Invalid raw J value')
            value=raw*BALLY_REFERENCE['factor'] if bally else (raw-PARAMETERS['j_intercept'])/PARAMETERS['j_slope']
            cell=sheet.cell(header_row+i-1,j,value)
            cell.number_format='0.0000'
            if a<b:included+=1
    for cell in sheet[header_row]:
        cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='174A67')
    sheet.freeze_panes='B10';sheet.column_dimensions['A'].width=12
    for column in range(2,last_column+1):
        from openpyxl.utils import get_column_letter
        sheet.column_dimensions[get_column_letter(column)].width=12
    return {'sheet':sheet.title,'raw_sheet':raw_sheet.title,'scope':'JHH_fast' if (bally and basis_matched) else (BALLY_REFERENCE['scope'] if bally else 'all_HH_pairs_numerically_scaled_calibration_valid_for_3JHH_only'),
            'unique_pairs_scaled':included,'selection':'manual_by_user_no_connectivity_filter',
            'formula':'J_raw * factor' if bally else '(J_raw - j_intercept) / j_slope',
            'parameters':dict(BALLY_REFERENCE) if bally else {k:PARAMETERS[k] for k in ('j_slope','j_intercept')},
            'status':'JHH_fast' if (bally and basis_matched) else 'reference_only_custom_geometry_population','values':'numeric_once_scaled_signed_pairs'}


def add_bally_j_sheet(book,raw_sheet,basis_matched=False):
    return add_scaled_j_sheet(book,raw_sheet,scheme='bally_reference',basis_matched=basis_matched)


def probabilities(data):
    """Authors' scaled C/H plus scaled J likelihoods, evaluated in log space."""
    from nmrflow import require
    from postprocess import linear_fit,log_student_tail,normalize
    require(len(data)>=2,'dJ-DP4 relative comparison requires at least two candidates')
    likelihoods={};details=[]
    for cid,rows in data.items():
        sums={}
        for nucleus in ('C','H','J'):
            subset=[r for r in rows if r['type']==nucleus]
            if not subset:continue
            if nucleus=='J':slope,intercept=PARAMETERS['j_slope'],PARAMETERS['j_intercept']
            else:
                x=[r['experimental'] for r in subset]
                y=[PARAMETERS['TMS'][nucleus]-r['calculated'] for r in subset]
                slope,intercept=linear_fit(x,y)
            total=0.0
            for r in subset:
                unscaled=r['calculated'] if nucleus=='J' else PARAMETERS['TMS'][nucleus]-r['calculated']
                scaled=(unscaled-intercept)/slope;error=scaled-r['experimental']
                log_tail,clamped=log_student_tail(error/PARAMETERS['sigma'][nucleus],int(PARAMETERS['df'][nucleus]))
                total+=log_tail
                details.append(dict(r,candidate=cid,scaled=scaled,error=error,
                                    tail=(0.0 if clamped else math.exp(log_tail)),
                                    log_tail=log_tail,underflow_clamped=clamped,
                                    slope=slope,intercept=intercept))
            sums[nucleus]=total
        require('J' in sums and ('C' in sums or 'H' in sums),'dJ-DP4 requires J and at least one shift nucleus')
        sums['C+H']=sum(sums[k] for k in ('C','H') if k in sums)
        sums['all']=sums['C+H']+sums['J'];likelihoods[cid]=sums
    groups=set.intersection(*(set(v) for v in likelihoods.values()))
    return {g:normalize({c:v[g] for c,v in likelihoods.items()}) for g in sorted(groups)},details


def _candidate_typed_graph(output, cid, geometry, cfg=None, *, strict=False):
    from coupling_methods import typed_graph
    mol2 = output / cid / 'sampling' / 'molecule.mol2'
    if mol2.is_file():
        return typed_graph(mol2)
    source = next((c.get('input') for c in (cfg or {}).get('candidates', ()) if c.get('id') == cid), None)
    charge = (cfg or {}).get('charge', 0)
    try:
        from isomer_align import load_candidate_mol
        mol = load_candidate_mol(output, cid, geometry, input_path=source, charge=charge)
    except (ImportError, ValueError):
        if strict:
            raise
        return None, None
    graph, order = {}, {}
    for bond in mol.GetBonds():
        a, b = bond.GetBeginAtomIdx() + 1, bond.GetEndAtomIdx() + 1
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
        if bond.GetIsAromatic():
            kind = 'ar'
        else:
            btype = bond.GetBondTypeAsDouble()
            kind = '3' if btype >= 2.5 else '2' if btype >= 1.5 else '1'
        order[frozenset((a, b))] = kind
    return graph, order


def _du4_inventory(output, pending, geometries, frames, cfg=None):
    """Build the worksheet from the same verified DU4 receipts as the raw export."""
    from coupling_methods import describe_ch2, DU4_CLASSES, describe, j_from
    from nmrflow import save
    from postprocess import write_csv

    raw, sheet, summary = [], [], {}
    for cid, geometry in geometries.items():
        graph, order = _candidate_typed_graph(output, cid, geometry, cfg)
        if graph is None:
            print('DU4 branch: no topology graph for ' + cid + '; skipped', flush=True)
            continue
        pairs = describe_ch2(graph, order, geometry)
        summary[cid] = pairs
        for entry in pairs:
            key = pair_key(entry['H_a'], entry['H_b'])
            wsum = fcsum = 0.0
            for cfid, mat, weight in sorted(frames[cid]):
                fc = mat.get(key)
                if fc is None:
                    continue
                wsum += weight
                fcsum += weight * fc
                raw.append(dict(candidate=cid, conformer=cfid,
                                carbon_atom=entry['carbon_atom'],
                                H_a=entry['H_a'], H_b=entry['H_b'],
                                FC_hz=fc, weight=weight))
            if abs(wsum-1.0) >= 1e-8:
                continue
            fc_w = fcsum / wsum
            row = dict(candidate=cid, carbon_atom=entry['carbon_atom'],
                       H_a=entry['H_a'], H_b=entry['H_b'],
                       ring_sizes=entry['ring_sizes'],
                       adjacent_sp2_atoms=entry['adjacent_sp2_atoms'],
                       FC_weighted_hz=fc_w,
                       suggested_class=entry['suggested_class'],
                       suggestion_note=entry['suggestion_note'])
            for cls in DU4_CLASSES:
                row['J_' + cls + '_hz'] = j_from(fc_w, cls)
            row['chosen_class'] = ''
            row['chosen_J_hz'] = ''
            row['decision_note'] = ''
            sheet.append(row)
    if raw:
        write_csv(pending/'CH2_geminal_FC_raw.csv', list(raw[0]), raw)
    save(pending/'coupling_protocol.json', {'protocol': describe(), 'CH2_inventory': summary})
    return sheet


def _du4_comparison(pairs, inventory, assignment, experiment, label):
    from coupling_methods import DU4_CLASSES, j_from
    from nmrflow import require

    entries = [inventory.get(pair) for pair in sorted(pairs)]
    require(all(entries), 'Missing complete DU4 FC data for an assigned geminal CH2 pair: '+label)
    specified = next((row[key].strip() for row in (assignment, experiment)
                      for key in ('du4_class', 'class') if (row.get(key) or '').strip()), '')
    require(not specified or specified in DU4_CLASSES, 'Unknown DU4 class '+specified+' for '+label)
    suggested = sorted({row['suggested_class'] for row in entries})
    fc, values, chosen = [], [], set()
    for row in entries:
        cls = specified or row['suggested_class']
        value = j_from(row['FC_weighted_hz'], cls)
        row.update(chosen_class=cls, chosen_J_hz=value,
                   decision_note='explicit class' if specified else 'structural suggestion')
        fc.append(row['FC_weighted_hz'])
        values.append(value)
        chosen.add(cls)
    return {
        'fc_raw_hz': sum(fc)/len(fc), 'du4_j_hz': sum(values)/len(values),
        'suggested_class': ';'.join(suggested), 'du4_class': ';'.join(sorted(chosen)),
        'class_source': 'explicit' if specified else 'suggested',
        'needs_class_review': 'sp3_general' in suggested or len(suggested) > 1,
    }


def _error_metrics(errors):
    count = len(errors)
    return {'n_signals': count, 'MAE_hz': sum(abs(e) for e in errors)/count if count else None,
            'RMSE_hz': math.sqrt(sum(e*e for e in errors)/count) if count else None,
            'MaxErr_hz': max(map(abs, errors), default=None),
            'mean_signed_error_hz': sum(errors)/count if count else None}


def _compare_bally_du4(cfg, output, pending, book, ej, mj, matrices, geometries, worksheet):
    from nmrflow import require, save
    from postprocess import write_csv

    require(ej, 'Empty J experimental table')
    require(len({row['signal'] for row in ej}) == len(ej), 'Duplicate experimental J signal')
    lookup = {(row['candidate'], row['signal']): row for row in mj}
    require(len(lookup) == len(mj), 'Duplicate J atom mapping')
    inventory = {}
    for row in worksheet:
        inventory.setdefault(row['candidate'], {})[pair_key(row['H_a'], row['H_b'])] = row
    details = {'bally': [], 'du4': []}
    metrics = {}
    for cid, matrix in matrices.items():
        graph, _ = _candidate_typed_graph(output, cid, geometries[cid], cfg)
        ch2 = inventory.get(cid, {})
        used_pairs = set()
        errors = {'bally': [], 'du4': []}
        for e in ej:
            signal, mode = e['signal'], e['mode']
            label = cid+':'+signal
            require((cid, signal) in lookup, 'Missing J assignment '+label)
            row = lookup[cid, signal]
            a, b = ([int(v) for v in row[key].split(';')] for key in ('atoms_a', 'atoms_b'))
            require(a and b and len(set(a)) == len(a) and len(set(b)) == len(b) and not set(a) & set(b),
                    'Invalid/overlapping J equivalence groups: '+label)
            geometry = geometries[cid]
            require(all(0 < idx <= len(geometry) and geometry[idx-1][0] == 'H' for idx in a+b),
                    'J assignments must identify H calculation atoms')
            bond_count = int(e.get('bond_count') or 3)
            if graph is not None and bond_count in (2, 3):
                require(all(distance(graph, x, y) == bond_count for x in a for y in b),
                        'Assigned J pair does not match bond_count={} path: {}'.format(bond_count, label))
            pairs = {pair_key(x, y) for x in a for y in b}
            require(not used_pairs & pairs, 'One J pair used by multiple experimental signals')
            used_pairs.update(pairs)
            require(mode in ('signed', 'magnitude'), 'J mode must be signed or magnitude')
            experimental = float(e['j_hz'])
            require(math.isfinite(experimental) and (mode != 'magnitude' or experimental >= 0),
                    'Experimental J must be finite and magnitude J must be nonnegative')
            track = 'bally'
            fc = group_average(matrix, a, b)
            calculated = {'fc_raw_hz': fc, 'bally_j_hz': BALLY_REFERENCE['factor']*fc}
            key = track+'_j_hz'
            if mode == 'magnitude':
                calculated[key] = abs(calculated[key])
            error = calculated[key]-experimental
            errors[track].append(error)
            details[track].append({'candidate': cid, 'signal': signal, 'mode': mode, 'bond_count': bond_count, 'pair_id':str(sorted(pairs)), 'explicit_order':bool(e.get('bond_count')),
                                   'experimental_hz': experimental, **calculated, 'error_hz': error})
        bally, du4 = (_error_metrics(errors[track]) for track in ('bally', 'du4'))
        metrics[cid] = {**bally, 'bally': bally, 'du4': du4}
    msheet = book.create_sheet('J_Metrics')
    msheet.append(['Candidate', 'Method', 'N_signals', 'MAE_Hz', 'RMSE_Hz', 'MaxErr_Hz', 'MeanSignedErr_Hz'])
    for track, filename in [('bally', 'J_comparison_bally.csv'), ('du4', 'DU4_comparison.csv')]:
        rows = details[track]
        if not rows:
            continue
        write_csv(pending/filename, list(rows[0]), rows)
        for cid, counts in metrics.items():
            msheet.append([cid, track, *counts[track].values()])
    if details['bally']:
        bally_by_signal = {}
        for row in details['bally']:
            bally_by_signal.setdefault(row['signal'], {})[row['candidate']] = row
        for signal, candidates in bally_by_signal.items():
            first = next(iter(candidates.values()))
            book['Main'].append([signal, first['mode'], first['experimental_hz'],
                                 *[candidates[c['id']]['bally_j_hz'] for c in cfg['candidates']]])
    if details['du4']:
        sheet = book.create_sheet('DU4')
        sheet.append(list(details['du4'][0]))
        for row in details['du4']:
            sheet.append(list(row.values()))
    save(pending/'J_summary_metrics.json', metrics)
    return metrics, bool(details['du4'])


def _evaluate_pair_j(mols, endpoints, matrices, inventory):
    from isomer_align import bond_distance

    count = None
    values, classes, by_cid = [], set(), {}
    for cid, mol in mols.items():
        a, b = (endpoints[cid][field] for field in ('atoms_a', 'atoms_b'))
        paths = {bond_distance(mol, [x], [y]) for x, y in product(a, b)}
        if paths not in ({2}, {3}) or (count is not None and paths != {count}):
            return None
        count = next(iter(paths))
        cls = ''
        if count == 2 and inventory:
            entry = inventory.get((cid, pair_key(a[0], b[0])))
            if len(a) != 1 or len(b) != 1 or entry is None:
                return None
            cls = entry['suggested_class']
            classes.add(cls)
            value = entry['chosen_J_hz'] if entry.get('chosen_class') else entry['J_'+cls+'_hz']
        else:
            if not all(pair_key(x, y) in matrices[cid] for x, y in product(a, b)):
                return None
            value = BALLY_REFERENCE['factor']*group_average(matrices[cid], a, b)
        values.append(value)
        by_cid[cid] = (a, b, value, cls)
    if len(values) != len(mols):
        return None
    return count, values, classes, by_cid


def _diagnostic_rows(mols, alignment, explicit, matrices, du4_rows, basis_matched):
    from isomer_align import aligned_pairs, ch2_pair_option_a_context, model_hydrogen_label

    inventory = {(row['candidate'], pair_key(row['H_a'], row['H_b'])): row for row in du4_rows}
    rows, seen = {2: [], 3: []}, set()
    ranked = defaultdict(set)
    for mapping in (alignment.get('shift_labels') or {}).values():
        for cid, atom in mapping.items():
            ranked[cid].add(atom)
    for source, mapping in [('explicit_signal', explicit), ('automatic', alignment)]:
        if mapping is None:
            continue
        for signal, endpoints in aligned_pairs(mapping):
            if source == 'explicit_signal' and any(
                    ranked[cid].intersection(group['atoms_a'] + group['atoms_b'])
                    for cid, group in endpoints.items()):
                continue
            key = tuple(tuple(sorted(tuple(sorted(group[field])) for field in ('atoms_a', 'atoms_b')))
                        for group in (endpoints[cid] for cid in mols))
            if key in seen:
                continue
            if source == 'explicit_signal' and alignment.get('model_numbering'):
                reference = alignment['reference_candidate']
                ref = endpoints[reference]
                signal = ' ↔ '.join(model_hydrogen_label(mols[reference], ref[field])
                                    for field in ('atoms_a', 'atoms_b'))
            evaluated = _evaluate_pair_j(mols, endpoints, matrices, inventory)
            if evaluated is None:
                continue
            count, values, classes, by_cid = evaluated
            flat = {}
            for cid, (a, b, value, cls) in by_cid.items():
                flat.update({cid+'_atoms_a': ';'.join(map(str, a)), cid+'_atoms_b': ';'.join(map(str, b)),
                             cid+'_J_hz': value, cid+'_suggested_class': cls})
            ctx = ch2_pair_option_a_context(alignment, endpoints, signal)
            spatial_delta, spatial_summary = '', ''
            if ctx['spatial_endpoints'] is not None:
                sp_eval = _evaluate_pair_j(mols, ctx['spatial_endpoints'], matrices, inventory)
                if sp_eval is not None and sp_eval[0] == count:
                    sp_vals = sp_eval[1]
                    sp_by_cid = sp_eval[3]
                    sp_diff = max(sp_vals) - min(sp_vals)
                    spatial_delta = round(sp_diff, 4)
                    spatial_summary = ' / '.join(
                        f'{cid}:{sp_by_cid[cid][2]:.2f}' for cid in mols
                    ) + f' Hz (Δ{sp_diff:.2f})'
            seen.add(key)
            model = 'JHH_fast'
            rows[count].append({
                'signal': signal, 'track': '²J_HH' if count == 2 else '³J_HH',
                'model': model, 'alignment_source': source, 'bond_distance': count,
                'delta_j_max_hz': max(values)-min(values),
                'needs_class_review': len(classes) > 1,
                'ch2_delta_ppm_min': ctx['ch2_delta_ppm_min'],
                'ch2_order_confidence': ctx['ch2_order_confidence'],
                'ch2_spatial_flipped': ctx['ch2_spatial_flipped'],
                'spatial_delta_j_max_hz': spatial_delta,
                'spatial_j_summary': spatial_summary,
                **flat,
            })
    result = []
    for track in (3, 2):
        # Keep low-confidence near-degenerate CH2 flips behind true conformational / high-confidence pairs.
        ordered = sorted(
            rows[track],
            key=lambda row: (row.get('ch2_order_confidence') == 'low', -row['delta_j_max_hz'], row['signal']),
        )
        for i, row in enumerate(ordered):
            if i < 15 or all(label in alignment.get('shift_labels', {})
                             for label in row['signal'].split(' ↔ ')):
                result.append(row)
    return result


def _export_diagnostics(cfg, output, config_dir, pending, matrices, geometries, du4_rows, assignments, basis_matched,
                        shift_data=None):
    from isomer_align import align_candidates, load_candidate_mol, with_shift_labels
    from postprocess import write_csv

    mols, unavailable = {}, {}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        source = config_dir/candidate['input'] if candidate.get('input') else None
        try:
            mols[cid] = load_candidate_mol(output, cid, geometries[cid], source, cfg.get('charge', 0))
        except ValueError as exc:
            unavailable[cid] = str(exc)
    alignment = align_candidates(mols) if not unavailable else None
    explicit = align_candidates(mols, assignments) if alignment and assignments else None
    if alignment:
        alignment = with_shift_labels(mols, alignment, shift_data)
    rows = _diagnostic_rows(mols, alignment, explicit, matrices, du4_rows, basis_matched) if alignment else []
    columns = ['signal', 'track', 'model', 'alignment_source', 'bond_distance',
               'delta_j_max_hz', 'needs_class_review',
               'ch2_delta_ppm_min', 'ch2_order_confidence', 'ch2_spatial_flipped',
               'spatial_delta_j_max_hz', 'spatial_j_summary']
    columns.extend(f'{cid}_{field}' for cid in matrices
                   for field in ('atoms_a', 'atoms_b', 'J_hz', 'suggested_class'))
    write_csv(pending/'J_diagnostic_pairs.csv', columns, rows)
    return {'isomer_relation': alignment['relation'] if alignment else None,
            'note': alignment['note'] if alignment else '候选缺少可用的分子连接图，无法比较 J 诊断对。',
            'explicit_signal_alignment': bool(explicit), 'unavailable_candidates': unavailable,
            'shift_labels': alignment.get('shift_labels', {}) if alignment else {},
            'ch2_site_meta': alignment.get('ch2_site_meta', {}) if alignment else {},
            'model_hydrogen_labels': alignment.get('model_hydrogen_labels', {}) if alignment else {},
            'model_numbering': bool(alignment and alignment.get('model_numbering')),
            'unresolved_ch2': alignment.get('unresolved_ch2', []) if alignment else [],
            'candidates': list(matrices), 'pairs': rows}


def _compare_signal_j(cfg, output, config_dir, pending, exp_rows, map_rows, matrices, geometries):
    """Compare optional space-separated 1H J values in experiment.csv against JHH_fast pairs."""
    from itertools import permutations
    from isomer_align import load_candidate_mol
    from postprocess import write_csv
    from stereo_enum import normalize_j_hz

    j_entries = []
    for row in exp_rows:
        if row.get('nucleus') != 'H':
            continue
        norm = normalize_j_hz(row.get('j_hz'), 'H')
        if norm:
            j_entries.append((row['signal'], [float(x) for x in norm.split()]))
    if not j_entries:
        return None

    lookup = {(r['candidate'], r['signal']): r for r in map_rows}
    out_rows = []
    summary = {}
    for candidate in cfg['candidates']:
        cid = candidate['id']
        mol2 = output / cid / 'sampling/molecule.mol2'
        if mol2.is_file():
            graph = graph_from_mol2(mol2)
        else:
            source = config_dir / candidate['input'] if candidate.get('input') else None
            mol = load_candidate_mol(output, cid, geometries[cid], source, cfg.get('charge', 0))
            graph = {a.GetIdx() + 1: {n.GetIdx() + 1 for n in a.GetNeighbors()} for a in mol.GetAtoms()}

        atom_to_sig = {}
        sig_to_atoms = {}
        for r in map_rows:
            if r['candidate'] != cid:
                continue
            atoms = [int(a) for a in r['atoms'].split(';') if a]
            sig_to_atoms[r['signal']] = atoms
            for a in atoms:
                atom_to_sig[a] = r['signal']

        cand_errs = []
        cand_max = 0.0
        mod_cnt = sev_cnt = 0
        cand_sigs = 0
        for sig, exp_js in j_entries:
            if (cid, sig) not in lookup:
                continue
            atoms_a = [int(v) for v in lookup[(cid, sig)]['atoms'].split(';') if v]
            if not atoms_a or any(geometries[cid][v - 1][0] != 'H' for v in atoms_a):
                continue
            set_a = set(atoms_a)
            # Build candidate 2J/3J partner groups (non-overlapping H atoms or assigned H groups)
            partner_groups = {}
            for h_idx, atom in enumerate(geometries[cid], 1):
                if atom[0] != 'H' or h_idx in set_a:
                    continue
                dists = [distance(graph, x, h_idx) for x in atoms_a]
                if not any(d in (2, 3) for d in dists):
                    continue
                psig = atom_to_sig.get(h_idx)
                if psig and psig != sig and psig in sig_to_atoms:
                    grp = tuple(sorted(sig_to_atoms[psig]))
                    if not (set_a & set(grp)):
                        partner_groups[psig] = list(grp)
                else:
                    label = f'H{h_idx}'
                    partner_groups[label] = [h_idx]

            pool = []
            for label, grp in partner_groups.items():
                val = abs(BALLY_FACTOR * group_average(matrices[cid], atoms_a, grp))
                pool.append((label, val))
            pool.sort(key=lambda item: -item[1])
            exp_sorted = sorted(exp_js, reverse=True)
            m, n = len(exp_sorted), len(pool)
            if n == 0:
                out_rows.append({
                    'candidate': cid, 'signal': sig,
                    'exp_j_hz': ' '.join(f'{v:.2f}' for v in exp_sorted),
                    'calc_j_hz': '', 'matched_partners': '',
                    'n_exp': m, 'n_matched': 0, 'pair_details':'',
                    'mae_hz': '', 'max_abs_err_hz': '',
                    'status': '无邻位/偕位氢对',
                })
                continue

            if n >= m and n <= 8:
                best = None
                for perm in permutations(range(n), m):
                    cost = sum(abs(exp_sorted[i] - pool[perm[i]][1]) for i in range(m))
                    if best is None or cost < best[0]:
                        best = (cost, perm)
                chosen = [(exp_sorted[i], pool[best[1][i]]) for i in range(m)]
            else:
                used = set()
                chosen = []
                for ev in exp_sorted:
                    avail = [(abs(ev - pv), idx, lbl, pv) for idx, (lbl, pv) in enumerate(pool) if idx not in used]
                    if not avail:
                        break
                    avail.sort(key=lambda item: item[0])
                    _, idx, lbl, pv = avail[0]
                    used.add(idx)
                    chosen.append((ev, (lbl, pv)))

            import json
            details = []
            for ev, (label, pv) in chosen:
                grp = partner_groups[label]
                orders = {distance(graph, x, y) for x in atoms_a for y in grp}
                details.append(dict(pair_id=str(sorted({pair_key(x,y) for x in atoms_a for y in grp})),
                                    bond_count=next(iter(orders)) if len(orders)==1 else None,
                                    error_hz=abs(ev-pv), partner=label))
            errs = [abs(ev - pv) for ev, (_, pv) in chosen]
            mae = sum(errs) / len(errs)
            mx = max(errs)
            status = '显著冲突' if mx >= 2.5 else ('中度偏差' if mx >= 2.0 else '正常')
            if mx >= 2.5:
                sev_cnt += 1
            elif mx >= 2.0:
                mod_cnt += 1
            cand_errs.extend(errs)
            cand_max = max(cand_max, mx)
            cand_sigs += 1
            out_rows.append({
                'candidate': cid,
                'signal': sig,
                'exp_j_hz': ' '.join(f'{ev:.2f}' for ev, _ in chosen),
                'calc_j_hz': ' '.join(f'{pv:.2f}' for _, (_, pv) in chosen),
                'matched_partners': ' '.join(lbl for _, (lbl, _) in chosen),
                'n_exp': m,
                'n_matched': len(chosen), 'pair_details':json.dumps(details,ensure_ascii=False),
                'mae_hz': round(mae, 3),
                'max_abs_err_hz': round(mx, 3),
                'status': ('部分匹配' if m>n else status)+'（自动匹配，仅提示）',
            })

        summary[cid] = {
            'n_signals': cand_sigs,
            'n_j_values': len(cand_errs),
            'mae_hz': round(sum(cand_errs) / len(cand_errs), 3) if cand_errs else None,
            'max_abs_err_hz': round(cand_max, 3) if cand_errs else None,
            'moderate_count': mod_cnt,
            'severe_count': sev_cnt,
        }

    if out_rows:
        write_csv(pending / 'J_signal_comparison.csv', list(out_rows[0]), out_rows)
    return summary


def export_all(cfg,output,config_dir,destination=None,*,evidence=None,shift_data=None):
    from nmrflow import require,save,digest,manifest_matches_config
    from postprocess import write_csv,table
    import openpyxl
    output,config_dir=Path(output),Path(config_dir);settings=analysis(cfg)
    from module_options import experimental_evidence
    standalone = evidence is None
    evidence = experimental_evidence(cfg, config_dir, 'j', evidence)
    final = Path(destination) if destination is not None else output/'module_exports/coupling'
    parent = final.parent
    parent.mkdir(parents=True, exist_ok=True)
    pending=Path(tempfile.mkdtemp(prefix='.coupling_pending_',dir=str(parent)))
    matrices,shifts,geometries,provenance={},{},{},[];raw=[];weights=[]
    du4_frames = {}
    for candidate in cfg['candidates']:
        cid=candidate['id'];manifest=output/cid/'conformers.json';state=json.loads(manifest.read_text(encoding='utf-8'))
        require(manifest_matches_config(state, cfg),
                'J manifest/config mismatch for '+cid+'; finish pending calculations')
        chosen=[r for r in state['records'] if r['id'] in state['nmr_ids']]
        require(chosen and abs(sum(r['nmr_weight'] for r in chosen)-1)<1e-8,'Invalid J ensemble weights')
        matrices[cid]={};shifts[cid]={};geometries[cid]=chosen[0]['geometry']
        du4_frames[cid] = []
        for row in chosen:
            from orca7 import read
            log=Path(row['coupling']['coupling'])
            parsed={'coupling':read(log,cfg,'JHH_fast',row['geometry'])}
            provenance.append({'candidate':cid,'conformer':row['id'],'stage':'JHH_fast','sha256':digest(log),'path':str(log)})
            for pair,value in parsed['coupling']['fc_hz'].items():
                a,b=map(int,pair.split(','))
                if a==b or row['geometry'][a-1][0]!='H' or row['geometry'][b-1][0]!='H':continue
                matrices[cid][pair]=matrices[cid].get(pair,0)+row['nmr_weight']*value
                raw.append({'candidate':cid,'conformer':row['id'],'atom_a':a,'atom_b':b,'fc_hz':value,'weight':row['nmr_weight']})
            for atom,(element,value) in (parsed.get('coupling_shielding') or {}).get('shielding',{}).items():
                shifts[cid][atom]=(element,shifts[cid].get(atom,(element,0))[1]+row['nmr_weight']*value)
            weights.append({'candidate':cid,'conformer':row['id'],'full_weight':row['weight'],'property_weight':row['nmr_weight']})
        h=[i+1 for i,a in enumerate(geometries[cid]) if a[0]=='H']
        with (pending/(cid+'_J_result.csv')).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.writer(f);w.writerow(['H atom']+h)
            for a in h:w.writerow([a]+['X' if a==b else matrices[cid][pair_key(a,b)] for b in h])
    du4_rows = []
    signed=[dict(candidate=cid,pair=pair,weighted_fc_hz=value,JHH_fast_hz=BALLY_FACTOR*value)
            for cid,pairs in matrices.items() for pair,value in pairs.items()]
    if signed:
        write_csv(pending/'weighted_JHH_fast.csv',list(signed[0]),signed)
    require(raw,'No H-H pairs available for coupling export')
    write_csv(pending/'per_conformer_J.csv',list(raw[0]),raw)
    write_csv(pending/'weights.csv',list(weights[0]),weights)
    averaged=[{'candidate':c,'atom':a,'element':el,'shielding_ppm':v} for c,atoms in shifts.items() for a,(el,v) in atoms.items() if el in ('C','H')]
    if averaged:
        write_csv(pending/'weighted_dJ_shielding.csv',list(averaged[0]),averaged)
    mode = coupling_mode(cfg)
    require(mode=='JHH_fast','V5 requires JHH_fast')
    bally_du4_mode = True
    status={'status':'raw_complete_experiment_or_assignment_required',
            'experiment_status':evidence['status'],
            'coupling_mode':mode,
            'scientific_status':'JHH_fast' if bally_du4_mode else 'custom_geometry_population_exploratory',
            'protocol_differences':['Custom geometry and ORCA/Shermo free-energy populations; ORCA7 B3LYP/G pcJ-1 gas FC'],
            'parameters':BALLY_REFERENCE if bally_du4_mode else PARAMETERS,'provenance':provenance}
    book=openpyxl.Workbook();main=book.active;main.title='Main'
    expj=evidence['files'].get('j_experiment');mapj=evidence['files'].get('j_assignments')
    if evidence['status'] == 'unpaired_for_sample':
        status['status'] = 'unpaired_for_sample'

    if expj is not None and mapj is not None:
        status.update(experiment_sha256=digest(expj), assignments_sha256=digest(mapj))
    exps=config_dir/cfg['experiment'];maps=config_dir/cfg['assignments']
    if bally_du4_mode:
        main.append(['Signal', 'Mode', 'Experimental_Hz']+[c['id']+'_Bally_Hz' for c in cfg['candidates']])
        if expj is not None and mapj is not None:
            metrics, has_du4 = _compare_bally_du4(cfg, output, pending, book, table(expj), table(mapj),
                                                matrices, geometries, du4_rows)
            status.update(status='bally_du4_error_comparison_complete' if has_du4 else 'bally_error_comparison_complete',
                          j_metrics=metrics)
        if exps.is_file() and maps.is_file():
            sig_j = _compare_signal_j(cfg, output, config_dir, pending, table(exps), table(maps),
                                      matrices, geometries)
            if sig_j is not None:
                status['signal_j_comparison'] = sig_j
                if status['status'] == 'raw_complete_experiment_or_assignment_required':
                    status['status'] = 'signal_j_comparison_complete'
    else:
        main.append(['Type','Signal','Experimental']+[c['id'] for c in cfg['candidates']])
        if expj is not None and mapj is not None and exps.is_file() and maps.is_file():
            ej,es=table(expj),table(exps);mj,ms=table(mapj),table(maps)
            require(ej and es,'Empty J/shift experimental tables')
            require(len({r['signal'] for r in ej})==len(ej) and len({r['signal'] for r in es})==len(es),'Duplicate experimental signal')
            lj={(r['candidate'],r['signal']):r for r in mj};ls={(r['candidate'],r['signal']):r for r in ms}
            require(len(lj)==len(mj) and len(ls)==len(ms),'Duplicate atom mapping')
            data={}
            for cid in matrices:
                data[cid]=[];used_atoms=set();used_pairs=set()
                mol2=output/cid/'sampling/molecule.mol2'
                require(mol2.is_file(),'3J connectivity verification requires the sampled molecule.mol2; XYZ J comparison is not supported')
                graph=graph_from_mol2(mol2)
                for e in es:
                    require(e['nucleus'] in ('C','H') and (cid,e['signal']) in ls,'Missing shift atom assignment')
                    atoms=[int(a) for a in ls[(cid,e['signal'])]['atoms'].split(';')]
                    require(atoms and len(set(atoms))==len(atoms) and not used_atoms&set(atoms),'Duplicate shift atom assignment')
                    require(all(a in shifts[cid] and shifts[cid][a][0]==e['nucleus'] for a in atoms),'Shift element/index mismatch')
                    used_atoms.update(atoms);value=sum(shifts[cid][a][1] for a in atoms)/len(atoms)
                    data[cid].append({'type':e['nucleus'],'signal':e['signal'],'experimental':float(e['ppm']),'calculated':value})
                for e in ej:
                    require((cid,e['signal']) in lj and int(e['bond_count'])==3,'Missing J assignment or not 3JHH')
                    r=lj[(cid,e['signal'])];a=[int(v) for v in r['atoms_a'].split(';')];b=[int(v) for v in r['atoms_b'].split(';')]
                    require(all(0<v<=len(geometries[cid]) and geometries[cid][v-1][0]=='H' for v in a+b),'J assignments must identify H calculation atoms')
                    require(all(distance(graph,x,y)==3 for x in a for y in b),'Assigned J pair is not a vicinal 3JHH bond path')
                    pairs={pair_key(x,y) for x in a for y in b}
                    require(not used_pairs&pairs,'One J pair used by multiple experimental signals');used_pairs.update(pairs)
                    value=group_average(matrices[cid],a,b)
                    require(e['mode'] in ('signed','magnitude'),'J mode must be signed or magnitude')
                    if e['mode']=='magnitude':value=abs(value)
                    experimental=float(e['j_hz'])
                    require(e['mode']!='magnitude' or experimental>=0,'Magnitude J experiment must be nonnegative')
                    data[cid].append({'type':'J','signal':e['signal'],'experimental':experimental,'calculated':value})
                require(all(math.isfinite(r['experimental']) and math.isfinite(r['calculated']) for r in data[cid]),'Nonfinite experimental/calculated value')
            first=next(iter(data.values()));rows=[]
            for i,r in enumerate(first):
                row={'type':r['type'],'signal':r['signal'],'experimental':r['experimental'],**{c:d[i]['calculated'] for c,d in data.items()}}
                rows.append(row);main.append(list(row.values()))
            write_csv(pending/'dJ_DP4_input.csv',list(rows[0]),rows)
            # Export remains possible when the default calibrated geometry does not match.
            status['status']='input_table_complete_exploratory_disabled'
            if settings['coupling_allow_exploratory']:
                result,details=probabilities(data);status.update(status='exploratory_comparison_complete',probabilities_percent=result)
                write_csv(pending/'dJ_DP4_errors.csv',list(details[0]),details)
                sheet=book.create_sheet('Probabilities');sheet.append(['Data']+list(data))
                for g,v in result.items():sheet.append([g]+[v[c] for c in data])
    if len(matrices) >= 2:
        diagnostic_map = mapj
        if standalone and diagnostic_map is None and settings['j_assignments']:
            candidate_map = config_dir/settings['j_assignments']
            if candidate_map.is_file():
                diagnostic_map = candidate_map
        status['j_diagnostic_pairs'] = _export_diagnostics(
            cfg, output, config_dir, pending, matrices, geometries, du4_rows,
            table(diagnostic_map) if diagnostic_map is not None else [], bally_du4_mode, shift_data)
    if du4_rows:
        write_csv(pending/'CH2_scaling_worksheet.csv', list(du4_rows[0]), du4_rows)
    scaled_sheets=[]
    for cid,matrix in matrices.items():
        sheet=book.create_sheet(worksheet_title('J_',cid));h=[i+1 for i,a in enumerate(geometries[cid]) if a[0]=='H']
        sheet.append(['H atom']+h)
        for a in h:sheet.append([a]+[None if a==b else matrix[pair_key(a,b)] for b in h])
        if not bally_du4_mode:
            scaled_sheets.append(add_scaled_j_sheet(book,sheet))
        scaled_sheets.append(add_bally_j_sheet(book,sheet,basis_matched=bally_du4_mode))
    status['scaled_j_worksheets']=scaled_sheets
    sheet=book.create_sheet('Protocol_metadata')
    for k,v in status.items():
        if k not in ('provenance', 'j_diagnostic_pairs'):
            sheet.append([k,json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else str(v)])
    sheet=book.create_sheet('Source_provenance');sheet.append(['candidate','conformer','stage','sha256','path'])
    for r in provenance:sheet.append(list(r.values()))
    if bally_du4_mode:
        book.save(pending/'coupling_JHH_fast.xlsx')
    else:
        book.save(pending/'dJ_DP4_tables.xlsx')
    save(pending/'comparison_status.json',status)
    if final.exists():final.rename(parent/('coupling_previous_'+time.strftime('%Y%m%d_%H%M%S')+'_'+pending.name[-6:]))
    pending.rename(final)
