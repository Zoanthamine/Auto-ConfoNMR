"""Modelling, export and legacy project use cases. No HTTP listener or control permissions."""

import base64
import hashlib
import io
import json
import re
import shlex
import tempfile
import zipfile
from contextlib import nullcontext
from pathlib import Path, PureWindowsPath

import stereo_enum
from protocol_options import task_selection
from studio_export import (STUDIO_EXPORT_FORMAT, STUDIO_EXPORT_OPTIONS, _atom_sites, assignment_csv,
                           build_options, peak_index, read_export, read_manifest, validate_candidates)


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
    # A Windows sender may export via a Linux host. Never put the parent path
    # into the download name or the ZIP root, regardless of separator style.
    name = str(payload.get('package_name') or '').strip() or str(payload.get('directory') or '').strip()
    raw_name = PureWindowsPath(name).name
    slug = re.sub(r'[^A-Za-z0-9_-]+', '_', raw_name).strip('_')[:250] or 'confonmr_portable'
    if PureWindowsPath(slug).is_reserved():
        slug = '_' + slug
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        def write_entry(rel_path, text):
            info = zipfile.ZipInfo(f'{slug}/{rel_path}')
            # The permission bits below follow Unix conventions on every host.
            info.create_system = 3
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


def _export_task(data):
    return task_selection(data.get('task_preset'), data.get('nmr_methods'),
                          data['modules'], data['module_analysis'])


def _effective_methods(data):
    """Older v1 manifests may omit methods or override the preset with a conformers base."""
    return _export_task(data)['methods']


# Carry only validated display/export choices. File references, exploratory
# permissions and inactive ANN-PRA configuration belong to the source project.
_PORTABLE_ANALYSIS = frozenset({
    'top_n', 'noe_top_pairs', 'spectrum_method', 'spectrum_field_mhz',
    'spectrum_linewidth_hz', 'spectrum_j_cutoff_hz', 'anmr_peak_threshold',
    'anmr_peak_separation_ppm', 'ecd_gauge', 'ecd_fwhm_ev', 'ecd_energy_scale',
    'ecd_shift_nm', 'ecd_min_nm', 'ecd_max_nm', 'ecd_step_nm', 'ecd_normalize',
})


def _portable_analysis(task, defaults):
    """Project validated non-default settings onto the workbench's portable subset."""
    changed = {k: v for k, v in task['module_analysis'].items() if v != defaults[k]}
    # Exclude numbers the browser cannot safely round-trip. The three grid
    # parameters must satisfy one joint constraint even if some were omitted.
    unsafe = {k for k, v in changed.items() if isinstance(v, (int, float)) and abs(v) >= 2**53}
    grid = {'ecd_min_nm', 'ecd_max_nm', 'ecd_step_nm'}
    if unsafe & grid:
        unsafe.update(grid)
    restored = {k: v for k, v in changed.items() if k in _PORTABLE_ANALYSIS and k not in unsafe}
    # When spectra are off, the underlying project reader accepts arbitrary
    # text in this field. Only forward a subset of the actual method IDs.
    if 'spectrum_method' in restored:
        methods = [item.strip(' ') for item in restored['spectrum_method'].split(',')]
        if len(methods) != len(set(methods)) or not set(methods) <= set(task['methods']):
            del restored['spectrum_method']
        else:
            restored['spectrum_method'] = ','.join(methods)
    return restored, sorted(changed.keys() - restored.keys())


def _form_settings(data):
    """Resolve legacy partial settings without taking defaults from the previous form."""
    from solvent_options import canonical_solvent

    task = _export_task(data)
    modules = task['modules']
    modules['ecd_solvent'] = canonical_solvent(modules['ecd_solvent'])
    defaults = task_selection(data.get('task_preset'))['module_analysis']
    restored, omitted = _portable_analysis(task, defaults)
    return dict(effective_methods=task['methods'], effective_modules=modules,
                restored_analysis=restored, omitted_analysis=omitted,
                effective_solvent=canonical_solvent(data['solvent']))


def _portable_zip(payload):
    from portable_archive import MAX_ZIP_BYTES, read_zip

    encoded = payload.get('zip_base64')
    if not isinstance(encoded, str) or not encoded or payload.get('config_only'):
        raise ValueError('完整恢复需要便携迁移 ZIP，不能降级为配置导入')
    if len(encoded) > 4 * ((MAX_ZIP_BYTES + 2) // 3):
        raise ValueError('ZIP 文件过大')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError('无效的 ZIP 编码数据') from exc
    return raw, read_zip(raw)


def _decimal_key(value):
    """Ignore insignificant zeros without applying a Decimal precision context."""
    if not value:
        return '0'
    sign, digits, exponent = value.as_tuple()
    full = ''.join(map(str, digits))
    compact = full.rstrip('0')
    return ('-' if sign else '') + compact + 'e' + str(exponent + len(full) - len(compact))


def api_portable_review(payload):
    """Compare v1 inputs locally without importing variants or exposing option values."""
    from science_config import is_truthy_ch2_lock

    if set(payload) != {'zip_base64'}:
        raise ValueError('请选择完整便携 ZIP')
    raw, files = _portable_zip(payload)
    data, assignments = read_export(files)
    options = build_options(data)
    # As in plan_protocol._resolve, an explicit SP window also applies
    # outside the polyol preset. The ordinary form does not restore it.
    if data.get('sp_freq_window_kcal') is not None:
        options.setdefault('sp_freq_window_kcal', data['sp_freq_window_kcal'])
    form = _form_settings(data)
    options.update(nmr_methods=form['effective_methods'], modules=form['effective_modules'])
    omitted = list(form['omitted_analysis'])
    if 'sp_freq_window_kcal' in options and options.get('hbond_profile') != 'polyol':
        omitted.append('sp_freq_window_kcal')

    def digest(value):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        text = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
        return hashlib.sha256(text.encode()).hexdigest()

    ids = [c['id'] for c in data['candidates']]
    structures = {name: hashlib.sha256(text.encode()).hexdigest()
                  for name, text in files.items() if name.startswith('inputs/')}
    peaks = peak_index((data['experiment'] or {}).get('rows', []))
    # Peak and candidate order are visible in the editor. Match assignment
    # records by their unique candidate and signal, independent of CSV order.
    table = [(s, nucleus, _decimal_key(ppm), [_decimal_key(j) for j in couplings])
             for s, (nucleus, ppm, couplings) in peaks.items()]
    mapping = sorted((r['candidate'], r['signal'], r['atoms']) for r in assignments)
    locks = sorted((r['candidate'], r['signal']) for r in assignments if is_truthy_ch2_lock(r.get('ch2_lock')))
    checks = dict(candidates=digest(ids), structures=digest(structures), peaks=digest(table),
                  assignments=digest(mapping), locks=digest(locks))
    for key, value in options.items():
        if key in ('module_analysis', 'modules'):
            checks.update({key + '.' + k: digest(v) for k, v in value.items()})
        else:
            checks[key] = digest(value)
    return dict(ok=True, sha256=hashlib.sha256(raw).hexdigest(), checks=checks,
                counts=[len(ids), len(peaks), len(mapping), len(locks)], omitted=omitted)


def api_import_export(payload):
    """Load a complete portable project or explicitly import settings alone."""
    if 'json_text' in payload:
        if payload.get('config_only') is not True or 'zip_base64' in payload:
            raise ValueError('单独的 studio_export.json 只能显式载入配置，完整恢复请使用 ZIP')
        data = read_manifest(payload['json_text'])
        keys = ('format', 'version', 'calibration', *STUDIO_EXPORT_OPTIONS)
        data = {key: data[key] for key in keys if key in data}
        return {'ok': True, 'config_only': True, 'has_structures': False,
                **_form_settings(data),
                'manifest': data, 'candidates': [], 'assignment_rows': []}
    _, files = _portable_zip(payload)
    manifest, assignments = read_export(files)
    candidates = []
    for item in manifest['candidates']:
        cid = item['id']
        fmt = 'sdf' if 'sdf' in item else 'pdb'
        text = files[item.get('sdf', item['input'])]
        variant = stereo_enum.prepare_custom_candidate(cid, text, fmt=fmt)['variant']
        mol = stereo_enum.load_structure(text, fmt=fmt)
        # The renderer can re-embed a structure or rewrite its headers. Keep
        # the validated v1 blocks, including the absence of a companion SDF.
        variant.update(pdb_text=files[item['input']], sdf_text=text if fmt == 'sdf' else None)
        variant.update(_describe_molecule(mol), assignment_svg=_assignment_svg(mol))
        variant['id'] = cid
        candidates.append({'id': cid, 'input': item['input'], 'sdf': item.get('sdf'), 'variant': variant})
    peaks = (manifest['experiment'] or {}).get('rows', [])
    return {'ok': True, 'config_only': False, 'has_structures': True, 'manifest': manifest,
            **_form_settings(manifest),
            'candidates': candidates, 'assignment_rows': assignments,
            'assignment_status': 'assigned' if assignments else 'pending' if peaks else 'no_peaks'}


ROUTES = {'/api/inspect': api_inspect, '/api/enumerate': api_enumerate,
          '/api/custom-candidate': api_custom_candidate, '/api/suggest-atom-map': api_suggest_atom_map,
          '/api/parse-nmr': api_parse_nmr, '/api/prepare': api_prepare,
          '/api/import-export': api_import_export, '/api/portable-review': api_portable_review}
