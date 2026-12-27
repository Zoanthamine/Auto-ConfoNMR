"""Studio v1 data contract shared by the web studio and project creation."""

import csv
from decimal import Decimal, InvalidOperation
import io
import json
import math
import re

from portable_archive import validate_relative_path
import stereo_enum


STUDIO_EXPORT_FORMAT = 'confonmr_studio_export'
OPTIONAL_STUDIO_EXPORT_OPTIONS = ('task_preset', 'nmr_methods', 'hbond_profile', 'hbond_reserve_slots', 'sp_freq_window_kcal')
STUDIO_EXPORT_OPTIONS = (
    'solvent', 'charge', 'multiplicity', 'budget_profile', 'cap', 'gfn2_energy_window_kcal',
    'sampling_engine', 'sampling_solvation', 'openconf_enabled', 'opt_engine', 'opt_solvation',
    'modules', 'module_analysis', 'nmr_profile', 'clustering_profile',
) + OPTIONAL_STUDIO_EXPORT_OPTIONS
ASSIGNMENT_COLUMNS = ('candidate', 'signal', 'atoms', 'hybridization', 'carbon_type', 'heavy_atom', 'ch2_lock')


def _modules(payload, multiplicity=1):
    from module_options import DEFAULT_ANALYSIS, DEFAULT_MODULES, validate
    from protocol_options import LAYOUT, add_ann_pra_branch, task_selection

    for key, defaults in [('modules', DEFAULT_MODULES), ('module_analysis', DEFAULT_ANALYSIS)]:
        supplied = payload.get(key, {})
        if not isinstance(supplied, dict) or supplied.keys() - defaults.keys():
            raise ValueError('无效模块配置：'+key)
        for name, value in supplied.items():
            expected = (float, int) if type(defaults[name]) is float else (type(defaults[name]),)
            if type(value) not in expected:
                raise ValueError('无效模块参数类型：'+name)
    for key, value in payload.get('module_analysis', {}).items():
        if key in ('annpra_network', 'annpra_standards', 'anmr_files') or key.endswith(('_experiment', '_assignments')):
            for name in (value.split(',') if key == 'anmr_files' else [value]):
                if name.strip():
                    validate_relative_path(name.strip())
    cfg = task_selection(payload.get('task_preset'), payload.get('nmr_methods'),
                         payload.get('modules'), payload.get('module_analysis'))
    cfg.update(postprocessing=[], multiplicity=multiplicity, method_layout=LAYOUT)
    if cfg['modules']['ann_pra']:
        add_ann_pra_branch(cfg)
    validate(cfg)
    return cfg['modules'], cfg['module_analysis'], cfg['methods']


def _integer(value, name):
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]+', value)):
        return int(value)
    raise ValueError(name+' 必须为整数')


def build_options(payload):
    """Check Studio settings before applying them to either a form or a project."""
    from nmrflow import validate_optimization
    from protocol_options import BUDGET_PROFILES, CLUSTERS, NMR_PROFILES
    from solvent_options import canonical_solvent

    charge = _integer(payload.get('charge', 0), 'charge')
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
    import calibration_profiles
    calibration = payload.get('calibration', calibration_profiles.DEFAULT)
    if calibration not in calibration_profiles.PROFILES:
        raise ValueError('未知标定档 calibration')
    profile = payload.get('hbond_profile', 'off')
    if profile == 'polyol' and not any(key in payload for key in ('task_preset', 'nmr_methods')):
        choices = payload.get('modules') or {}
        if isinstance(choices, dict) and choices.get('base') != 'conformers':
            payload = dict(payload, nmr_methods=['NMR_fast','NMR_acc'], modules=choices)
    modules, analysis, methods = _modules(payload, multiplicity)
    openconf = payload.get('openconf_enabled')
    if openconf is not None and type(openconf) is not bool:
        raise ValueError('openconf_enabled 必须为布尔值')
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
        'calibration': calibration,
        'nmr_profile': payload.get('nmr_profile') or 'orca7',
        'clustering_profile': payload.get('clustering_profile') or 'coarse',
    }
    options.update({key: payload[key] for key in ('task_preset', 'nmr_methods') if key in payload})
    if profile == 'polyol':
        from polyol import DEFAULT_CAP, DEFAULT_SP_WINDOW, DEFAULT_WINDOW
        if cap == 0 or modules['conformer_weight'] == 'gfn2_energy':
            raise ValueError('多氢键方案需要有限构象上限与 DFT 自由能')
        slots = payload.get('hbond_reserve_slots')
        if slots not in (None, ''):
            slots = _integer(slots, 'hbond_reserve_slots')
            if not 0 <= slots < (cap or DEFAULT_CAP):
                raise ValueError('补充构象数必须是小于 DFT 构象上限的非负整数')
            options['hbond_reserve_slots'] = slots
        raw_sp = payload.get('sp_freq_window_kcal')
        if raw_sp is not None and type(raw_sp) not in (str, int, float):
            raise ValueError('SP 到频率的能量窗必须为有限正数')
        sp_window = DEFAULT_SP_WINDOW if raw_sp in (None, '') else float(raw_sp)
        if not math.isfinite(sp_window) or sp_window <= 0:
            raise ValueError('SP 到频率的能量窗必须为有限正数')
        options.update(hbond_profile=profile, opt_engine='orca_b97_3c', opt_solvation='cpcm',
                       nmr_profile='orca7', cap=cap or DEFAULT_CAP,
                       gfn2_energy_window_kcal=window or DEFAULT_WINDOW, sp_freq_window_kcal=sp_window)
    elif profile != 'off':
        raise ValueError('无效多氢键方案')
    validate_optimization(dict(options, methods=methods))
    for key, choices in (('budget_profile', (*BUDGET_PROFILES, 'custom')),
                         ('nmr_profile', NMR_PROFILES), ('clustering_profile', CLUSTERS),
                         ('sampling_engine', ('crest_gff_gfn2', 'crest_gfn2_quick')),
                         ('sampling_solvation', ('alpb', 'none'))):
        if not isinstance(options[key], str) or options[key] not in choices:
            raise ValueError('无效的建项参数：' + key)
    return options


def _unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError('重复的 JSON 字段：' + key)
        data[key] = value
    return data


def read_manifest(text):
    if not isinstance(text, str):
        raise ValueError('studio_export.json 必须为文本')
    try:
        data = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError('studio_export.json 解析失败：' + str(exc)) from exc
    if (not isinstance(data, dict) or data.get('format') != STUDIO_EXPORT_FORMAT
            or type(data.get('version')) is not int or data['version'] != 1):
        raise ValueError('不支持的 Studio 导出格式或版本')
    for key in STUDIO_EXPORT_OPTIONS:
        if key not in OPTIONAL_STUDIO_EXPORT_OPTIONS and key not in data:
            raise ValueError('Studio 导出缺少建项参数：' + key)
    if type(data['charge']) is not int or type(data['multiplicity']) is not int or data['multiplicity'] < 1:
        raise ValueError('Studio 导出的 charge 和 multiplicity 必须为整数，多重度须为正数')
    # A saved manifest contains resolved choices. Form defaults must not hide a
    # missing value that the CLI would then use verbatim.
    for key in ('solvent', 'budget_profile', 'sampling_engine', 'sampling_solvation',
                'opt_engine', 'opt_solvation', 'nmr_profile', 'clustering_profile'):
        if not isinstance(data[key], str) or not data[key].strip():
            raise ValueError('Studio 导出缺少有效选项：' + key)
    if type(data['openconf_enabled']) is not bool:
        raise ValueError('openconf_enabled 必须为布尔值')
    for key in ('cap', 'hbond_reserve_slots'):
        if data.get(key) is not None and (type(data[key]) is not int or data[key] < 0):
            raise ValueError(key + ' 必须为非负整数或 null')
    for key in ('gfn2_energy_window_kcal', 'sp_freq_window_kcal'):
        value = data.get(key)
        if value is not None and (type(value) not in (int, float) or not 0 < value < math.inf):
            raise ValueError(key + ' 必须为有限正数或 null')
    try:
        resolved = build_options(data)
    except (OverflowError, TypeError, AttributeError) as exc:
        raise ValueError('Studio 导出参数类型无效') from exc
    for key in ('opt_engine', 'opt_solvation', 'nmr_profile'):
        if data[key] != resolved[key]:
            raise ValueError('Studio 导出选项与方案冲突：' + key)
    return data


def validate_candidates(candidates, files, charge, *, with_assignments):
    """Require every declared PDB and companion SDF, including for the last candidate."""
    if not isinstance(candidates, list) or not candidates:
        raise ValueError('Studio 导出缺少候选')
    seen, expected, mols = set(), set(), {}
    for item in candidates:
        cid = item.get('id') if isinstance(item, dict) else None
        if not isinstance(cid, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', cid):
            raise ValueError(f'Studio 候选 ID 无效：{cid!r}')
        validate_relative_path(f'inputs/{cid}.pdb')
        if cid.casefold() in seen:
            raise ValueError(f'{cid}: 候选 ID 重复')
        seen.add(cid.casefold())
        for key, suffix in (('input', 'pdb'), ('sdf', 'sdf')):
            if key == 'sdf' and key not in item:
                continue
            name = f'inputs/{cid}.{suffix}'
            if item.get(key) != name or name not in files:
                raise ValueError(f'{cid}: Studio 导出路径无效或缺少 {name}')
            expected.add(name)
        pdb = files[item['input']]
        sdf = files[item['sdf']] if 'sdf' in item else None
        stereo_enum.validate_candidate_blocks(cid, pdb, sdf, charge)
        if with_assignments:
            from rdkit import Chem

            mols[cid] = (Chem.MolFromMolBlock(sdf.split('\n$$$$', 1)[0], removeHs=False)
                         if sdf else Chem.MolFromPDBBlock(pdb, removeHs=False))
            if mols[cid] is None:
                raise ValueError(f'{cid}: 无法读取候选拓扑以验证归属')
    for name in files:
        if name.startswith('inputs/') and name not in expected:
            raise ValueError('Studio 导出含未声明的结构：' + name)
    return mols


def _table(files, name, required, optional=()):
    if name not in files:
        raise ValueError('Studio 导出缺少 ' + name)
    try:
        reader = csv.DictReader(io.StringIO(files[name], newline=''), strict=True)
        headers = reader.fieldnames or []
        if (len(set(headers)) != len(headers) or not set(required).issubset(headers)
                or set(headers).difference(required, optional)):
            raise ValueError(name + ' 表头无效或重复')
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f'{name} 第 {reader.line_num} 行列数有误')
            if any(value != value.strip() for value in row.values()):
                raise ValueError(f'{name} 第 {reader.line_num} 行含首尾空格')
            rows.append(row)
        if not rows:
            raise ValueError(f'{name} 数据表为空，零峰应声明 experiment: null')
        return rows
    except csv.Error as exc:
        raise ValueError(f'{name} 解析失败：{exc}') from exc


def _ppm(value, signal):
    try:
        number = Decimal(str(value))
        if number.is_finite() and math.isfinite(float(str(value))):
            return number
    except (InvalidOperation, OverflowError, ValueError):
        pass
    raise ValueError(f'{signal}: ppm 必须为有限数值')


def peak_index(rows):
    """Compare by signal, preserving the original row order, spelling and precision on disk."""
    if not isinstance(rows, list):
        raise ValueError('experiment.rows 必须为峰表行列表')
    peaks = {}
    for row in rows:
        signal = row.get('signal') if isinstance(row, dict) else None
        if (not isinstance(signal, str) or not signal or signal != signal.strip()
                or signal in peaks or row.get('nucleus') not in ('C', 'H')):
            raise ValueError(f'experiment 信号无效或重复：{signal!r}')
        ppm = _ppm(row.get('ppm'), signal)
        if 'ppm_text' in row:
            # parse_nmr_text retains the exact decimal alongside a rounded float.
            exact = _ppm(row['ppm_text'], signal)
            if ppm != exact and not (type(row['ppm']) is float and row['ppm'] == float(exact)):
                raise ValueError(f'{signal}: ppm 与 ppm_text 不一致')
            ppm = exact
        nucleus = row['nucleus']
        try:
            j = stereo_enum.normalize_j_hz(row.get('j_hz'), nucleus)
            peaks[signal] = (nucleus, ppm, tuple(Decimal(x) for x in j.split()))
        except (ValueError, InvalidOperation) as exc:
            raise ValueError(f'{signal}: j_hz 无效') from exc
    return peaks


def read_export(files):
    """Validate a complete snapshot before any variant is shown or project is created."""
    data = read_manifest(files['studio_export.json'])
    assigned = 'assignments' in data
    mols = validate_candidates(data.get('candidates'), files, data['charge'], with_assignments=assigned)
    if 'experiment' not in data:
        raise ValueError('Studio 导出缺少 experiment 声明')
    experiment = data['experiment']
    if experiment is None:
        if 'experiment.csv' in files:
            raise ValueError('未声明的 experiment.csv')
        rows = []
    else:
        if not isinstance(experiment, dict) or experiment.get('input') != 'experiment.csv':
            raise ValueError('experiment.input 必须为 experiment.csv')
        rows = experiment.get('rows')
        expected = peak_index(rows)
        actual = peak_index(_table(files, 'experiment.csv', ('signal', 'nucleus', 'ppm'), ('j_hz',)))
        for signal in expected.keys() | actual.keys():
            if expected.get(signal) != actual.get(signal):
                raise ValueError(f'{signal}: studio_export.json 与 experiment.csv 的实验峰不一致')
    if not assigned:
        if 'assignments.csv' in files:
            raise ValueError('未声明的 assignments.csv')
        return data, []
    if data['assignments'] != 'assignments.csv':
        raise ValueError('assignments 必须为 assignments.csv')
    assignments = _table(files, 'assignments.csv', ASSIGNMENT_COLUMNS[:-1], ('ch2_lock',))
    assignment_csv(assignments, rows, mols, from_table=True)
    return data, assignments


def _atom_sites(mol):
    from rdkit import Chem
    from nmr_assignment import _sts_params

    sts_heavy = {tag for params in _sts_params().values() for tag in params.get('heavy', {})}

    def carbonyl(atom):
        return atom.GetAtomicNum() == 6 and any(
            b.GetBondType() == Chem.BondType.DOUBLE and b.GetOtherAtom(atom).GetAtomicNum() == 8
            for b in atom.GetBonds())

    sites = {}
    for atom in mol.GetAtoms():
        element = atom.GetSymbol()
        neighbors = list(atom.GetNeighbors())
        hs = sorted(n.GetIdx()+1 for n in neighbors if n.GetAtomicNum() == 1)
        parent = next((n for n in neighbors if n.GetAtomicNum() > 1), None) if element == 'H' else None
        hybrid_atom = parent if parent is not None else atom
        hybrid = 'sp3' if hybrid_atom.GetHybridization() == Chem.HybridizationType.SP3 else 'sp2'
        carbon_type, heavy_atom, exchangeable = '', 'None', ''
        if element == 'C':
            single = [b.GetOtherAtom(atom) for b in atom.GetBonds() if b.GetBondType() == Chem.BondType.SINGLE]
            if carbonyl(atom):
                if any(n.GetAtomicNum() == 8 and any(h.GetAtomicNum() == 1 for h in n.GetNeighbors()) for n in single):
                    carbon_type = 'COOH'
                elif any(n.GetAtomicNum() in (7, 8) for n in single):
                    carbon_type = 'X-C=O'
                else:
                    carbon_type = 'C=O'
            elif any(b.GetBondType() == Chem.BondType.TRIPLE for b in atom.GetBonds()):
                carbon_type = 'sp-CH' if hs else 'sp-C'
            elif hybrid == 'sp3':
                carbon_type = 'sp3-CH3' if len(hs) >= 3 else 'sp3-CH2/CH/C'
            else:
                carbon_type = 'sp2-CH2' if len(hs) >= 2 else 'sp2-CH' if hs else 'sp2-C'
            for symbol in ('Br', 'Cl', 'S'):
                tag = 'C-'+symbol
                if any(n.GetSymbol() == symbol for n in neighbors) and carbon_type+'|'+tag in sts_heavy:
                    heavy_atom = tag
                    break
        elif parent is not None:
            exchangeable = {'O': 'OH', 'N': 'NH', 'S': 'SH'}.get(parent.GetSymbol(), '')
            if exchangeable == 'OH' and any(carbonyl(n) for n in parent.GetNeighbors()):
                exchangeable = 'COOH'
        sites[atom.GetIdx()+1] = {'element': element, 'parent': parent.GetIdx()+1 if parent is not None else None,
                                  'hs': hs, 'hetero': sorted({n.GetSymbol() for n in neighbors if n.GetAtomicNum() not in (1, 6)}),
                                  'hybridization': hybrid, 'carbon_type': carbon_type,
                                  'heavy_atom': heavy_atom, 'exchangeable': exchangeable}
    return sites


def assignment_csv(rows, peaks, candidate_mols, *, from_table=False):
    """Derive classes for new rows. Imported rows must already work in postprocessing."""
    from nmrflow import is_truthy_ch2_lock

    signals = {signal: peak[0] for signal, peak in peak_index(peaks).items()}
    if not signals:
        raise ValueError('提交归属时必须同时提交实验峰表')
    sites = {cid: _atom_sites(mol) for cid, mol in candidate_mols.items()}
    keys, used = set(), {cid: set() for cid in sites}
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=ASSIGNMENT_COLUMNS, lineterminator='\n')
    writer.writeheader()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('assignment_rows 每行必须是对象')
        cid, signal, atom_text = (row.get(key) for key in ('candidate', 'signal', 'atoms'))
        if not isinstance(cid, str) or cid not in sites or not isinstance(signal, str) or signal not in signals:
            raise ValueError('归属必须引用已选候选及有效实验信号')
        key = (cid, signal)
        if key in keys:
            raise ValueError(f'{cid}:{signal} 的归属行重复')
        keys.add(key)
        if not isinstance(atom_text, str) or not re.fullmatch(r'[1-9][0-9]{0,5}(;[1-9][0-9]{0,5})*', atom_text):
            raise ValueError(f'{cid}:{signal} 的 atoms 必须为 1-based 原子号，等价原子用分号分隔')
        atoms = [int(value) for value in atom_text.split(';')]
        selected = [sites[cid].get(atom) for atom in atoms]
        if any(not site or site['element'] != signals[signal] for site in selected):
            raise ValueError(f'{cid}:{signal} 的原子号越界或核种不符')
        if len(set(atoms)) != len(atoms) or used[cid].intersection(atoms):
            raise ValueError(f'{cid}:{signal} 的候选原子号重复')
        used[cid].update(atoms)
        first = selected[0]
        locked = is_truthy_ch2_lock(row.get('ch2_lock'))
        parent = sites[cid].get(first['parent'], {})
        if locked and (signals[signal] != 'H' or len(atoms) != 1 or parent.get('element') != 'C'
                       or len(parent['hs']) != 2):
            raise ValueError(f'{cid}:{signal} 的 ch2_lock 只能用于单个 CH₂ 氢')
        classes = {field: first[field] for field in ('hybridization', 'carbon_type', 'heavy_atom')}
        for field, expected in classes.items():
            value = row.get(field)
            if value in (None, '') and (not from_table or expected in ('', 'None')):
                continue
            if value != expected:
                raise ValueError(f'{cid}:{signal} 的 {field} 应与候选拓扑一致（{expected}）')
        writer.writerow(dict(candidate=cid, signal=signal, atoms=atom_text, **classes,
                             ch2_lock='true' if locked else ''))
    if len(keys) != len(sites) * len(signals):
        missing = next((cid, signal) for cid in sites for signal in signals if (cid, signal) not in keys)
        raise ValueError(f'assignments.csv 缺少归属：{missing[0]}:{missing[1]}')
    return buffer.getvalue()
