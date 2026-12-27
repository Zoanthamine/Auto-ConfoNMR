"""Discover experimental samples, validate explicit assignments and retain independent runs."""
import contextlib
import csv
from datetime import datetime
import io
import json
import calibration_profiles
import math
from pathlib import Path
import re
import shutil

from project_views import atomic_text
from nmrflow import digest, postprocess_lock, is_truthy_ch2_lock
from module_options import EVIDENCE_FILES, analysis, options, sample_evidence_option

EXPERIMENT_COLUMNS = ['signal', 'nucleus', 'ppm']
ASSIGNMENT_COLUMNS = ['candidate', 'signal', 'atoms', 'hybridization', 'carbon_type', 'heavy_atom']


def read_table(path, columns, optional=()):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames
        req_set, opt_set = set(columns), set(optional)
        if fields is None or len(fields) != len(set(fields)) or not (req_set <= set(fields) <= (req_set | opt_set)):
            raise ValueError(str(path)+': 表头必须为 '+','.join(columns))
        rows = []
        for line, row in enumerate(reader, 2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError('{}:{}: 列数与表头不符'.format(path, line))
            if any(value != value.strip() for value in row.values()):
                raise ValueError('{}:{}: 单元格含首尾空格，请删除后重新保存'.format(path,line))
            rows.append(row)
    if not rows:
        raise ValueError(str(path)+': 数据表为空，请填写真实数据，或移走不用的实验表')
    return rows


class MissingAssignments(ValueError):
    """An experiment exists but has no independent assignment file."""


def discover(project, settings, allow_empty=False, require_assignments=True):
    project = Path(project)
    pattern = settings.get('对比', 'experiment_pattern', fallback='experiment_*.csv').strip()
    if not pattern or '/' in pattern or '\\' in pattern or '..' in pattern:
        raise ValueError('experiment_pattern 必须为项目根目录的文件名模式，如 experiment_*.csv')
    found = {}
    # Module CSVs are separate schemas, never NMR shift samples (even when disabled).
    reserved={(project/name).resolve() for name in ('experiment_j.csv','experiment_ecd.csv','experiment_noe.csv')}
    module_files = tuple(key for keys in EVIDENCE_FILES.values() for key in keys)
    for section in ('模块后处理', '对比'):
        if not settings.has_section(section):
            continue
        for key, name in settings.items(section):
            if name.strip() and (key in module_files or sample_evidence_option(key)
                                 and key.startswith(tuple(k+'_' for k in module_files))):
                reserved.add((project/name.strip()).resolve())
    def add(path, sample, assignment=''):
        path = path.resolve()
        if not path.is_file() or path in reserved or path.name.endswith('.template.csv'):
            return
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', sample):
            raise ValueError('实验样品名只使用英文、数字、下划线或短横线：'+sample)
        for old in found.values():
            if old['experiment'] == path:
                return
        if sample.casefold() in found:
            raise ValueError('实验样品名冲突（含大小写）：'+sample)
        specific = project/('assignments_'+sample+'.csv')
        mapping = project/assignment if assignment else specific if specific.is_file() else project/settings.get('对比', 'assignments')
        if not mapping.is_file():
            if require_assignments:
                raise MissingAssignments(sample+': 缺少原子归属表 '+str(mapping))
            found[sample.casefold()] = {'sample': sample, 'experiment': path, 'assignments': None}
        else:
            found[sample.casefold()] = {'sample': sample, 'experiment': path, 'assignments': mapping.resolve()}
    # Explicit legacy names are supported, but no longer limit the sample count.
    for key, sample, akey in [('experiment', 'single', 'assignments'),
                             ('upper_experiment', 'upper', 'upper_assignments'),
                             ('lower_experiment', 'lower', 'lower_assignments')]:
        name = settings.get('对比', key, fallback='').strip()
        if name:
            add(project/name, sample, settings.get('对比', akey, fallback='').strip() if key != 'experiment' else '')
    for path in sorted(project.glob(pattern)):
        if not path.is_file() or path.resolve() in reserved or path.name.endswith('.template.csv'):
            continue
        if path.name.startswith('experiment_') and path.suffix == '.csv':
            with path.open(encoding='utf-8-sig', newline='') as stream:
                columns = set(next(csv.reader(stream), []))
            if any(signature <= columns for signature in (
                    {'signal', 'intensity'}, {'signal', 'j_hz'}, {'wavelength_nm', 'delta_epsilon'})):
                continue
            if path.name.startswith(('experiment_j_', 'experiment_ecd_', 'experiment_noe_')) and not ({'signal', 'nucleus', 'ppm'} <= columns):
                continue
            add(path, path.stem[len('experiment_'):])
        else:
            raise ValueError('实验文件应命名为 experiment_样品名.csv：'+path.name)
    if not found and not allow_empty:
        raise ValueError('没有实验数据。填写 experiment_样品名.csv 和对应 assignments_样品名.csv（或共用 assignments.csv）。')
    return sorted(found.values(), key=lambda item: item['sample'].casefold())


def sample_module_evidence(project, cfg, settings, sample, multiple):
    """Select complete per-sample evidence pairs and snapshot their expected hashes."""
    table_names = {'j_experiment': 'experiment_j', 'j_assignments': 'assignments_j',
                   'ecd_experiment': 'experiment_ecd', 'noe_experiment': 'experiment_noe',
                   'noe_assignments': 'assignments_noe'}
    defaults = analysis(cfg)
    for key in table_names:
        defaults[key] = settings.get('模块后处理', key, fallback=defaults[key]).strip()
    choices = {}
    for section in ('对比', '模块后处理'):
        if settings.has_section(section):
            choices.update({key: value.strip() for key, value in settings.items(section)
                            if sample_evidence_option(key)})
    result = {}

    def available(paths, keys):
        if len(paths) != len(keys) or not all(path.is_file() for path in paths.values()):
            return False
        if multiple:
            for path in paths.values():
                with path.open(encoding='utf-8-sig', newline='') as stream:
                    if not next(csv.DictReader(stream), None):
                        return False
        return True

    for kind, keys in EVIDENCE_FILES.items():
        shared_key = 'shared_'+kind+'_experiment'
        shared = False
        if shared_key in choices:
            try:
                shared = settings.BOOLEAN_STATES[choices[shared_key].lower()]
            except KeyError as exc:
                raise ValueError(shared_key+' 必须为 true 或 false') from exc
        overrides = {key: choices[key+'_'+sample.lower()] for key in keys
                     if key+'_'+sample.lower() in choices}
        paths = {key: (Path(project)/overrides.get(key, table_names[key]+'_'+sample+'.csv')).resolve()
                 for key in keys if key not in overrides or overrides[key]}
        paired = available(paths, keys)
        origin = 'sample'
        if not overrides and not paired and (not multiple or shared):
            paths = {key: (Path(project)/defaults[key]).resolve() for key in keys if defaults[key]}
            origin = 'shared' if multiple else 'single_default'
            paired = available(paths, keys)
        result[kind] = {'status': ('paired_experiment' if paired else
                                   'unpaired_for_sample' if multiple else 'theory_only'),
                        'origin': origin, 'requested': {key: str(path) for key, path in paths.items()},
                        'files': {key: {'path': str(path), 'sha256': digest(path)}
                                  for key, path in paths.items()} if paired else {}}
    return result


def _snapshot_module_evidence(evidence, inputs):
    snapshots = {}
    for kind, pairing in evidence.items():
        files = {}
        for key, record in pairing['files'].items():
            path = inputs/(key+'.csv')
            shutil.copy2(record['path'], path)
            if digest(path) != record['sha256']:
                raise ValueError(key+'：检查后输入发生变化，请重新运行03')
            files[key] = path
        snapshots[kind] = {**pairing, 'files': files}
    return snapshots


def atom_elements(out, candidate):
    mapping = Path(out)/candidate/'sampling/atom_map.json'
    if mapping.is_file():
        records = json.loads(mapping.read_text(encoding='utf-8'))
        result = {r['calculation_atom']: r['element'] for r in records}
        if len(result) != len(records) or set(result) != set(range(1, len(result)+1)):
            raise ValueError(candidate+': atom_map 原子编号不连续或重复')
        return result
    manifest = Path(out)/candidate/'conformers.json'
    if manifest.is_file():
        geometry = json.loads(manifest.read_text(encoding='utf-8'))['records'][0]['geometry']
        return {i: atom[0] for i, atom in enumerate(geometry, 1)}
    raise ValueError(candidate+': 尚无原子映射/构象记录，请等待结构准备完成后再检查数据')


def validate_sample(item, cfg, out):
    from postprocess import (comparison_rows, insufficient_signals_note, validate_branch_data,
                             detect_halogen_alpha_carbons, detect_exchangeable_protons)
    from stereo_enum import normalize_j_hz
    exp = read_table(item['experiment'], EXPERIMENT_COLUMNS, optional=('j_hz',))
    mapping = read_table(item['assignments'], ASSIGNMENT_COLUMNS, optional=('ch2_lock',))
    for row in mapping:
        if 'ch2_lock' in row:
            is_truthy_ch2_lock(row['ch2_lock'])
    signals = {row['signal']: row for row in exp}
    if len(signals) != len(exp) or '' in signals:
        raise ValueError('signal 不能为空或重复')
    warnings = []
    for row in exp:
        if row['nucleus'] not in ('C', 'H'):
            raise ValueError(row['signal']+': nucleus 只填写 C 或 H')
        if row.get('j_hz') not in (None, ''):
            normalize_j_hz(row.get('j_hz'), row['nucleus'])
        try:
            ppm = float(row['ppm'])
        except ValueError as exc:
            raise ValueError(row['signal']+': ppm 必须为数字，不填写单位或区间') from exc
        if not math.isfinite(ppm):
            raise ValueError(row['signal']+': ppm 不能为 NaN/Inf')
        lo, hi = (-20, 250) if row['nucleus'] == 'C' else (-5, 20)
        if not lo <= ppm <= hi:
            warnings.append(row['signal']+': 位移超出常见范围，请核对核种、单位、小数点和实验来源')
    for nucleus in ('C', 'H'):
        values = [float(row['ppm']) for row in exp if row['nucleus'] == nucleus]
        if len(cfg['candidates']) >= 2 and len(values) >= 3 and max(values) == min(values):
            raise ValueError(nucleus+': 参与拟合的位移不能全部相同')
    candidates = [c['id'] for c in cfg['candidates']]
    keys = [(r['candidate'], r['signal']) for r in mapping]
    expected = {(candidate, signal) for candidate in candidates for signal in signals}
    if len(keys) != len(set(keys)):
        raise ValueError('同一候选与 signal 的归属行重复')
    if set(keys) != expected:
        raise ValueError('归属表应恰好覆盖每个候选的全部实验信号；缺少={}；多余={}'.format(
            sorted(expected-set(keys)), sorted(set(keys)-expected)))
    assembled, checked = {}, []
    for candidate in candidates:
        elements = atom_elements(out, candidate)
        used = set()
        assembled[candidate] = []
        for row in (r for r in mapping if r['candidate'] == candidate):
            if not re.fullmatch(r'[1-9][0-9]*(;[1-9][0-9]*)*', row['atoms']):
                raise ValueError(candidate+':'+row['signal']+': atoms 使用从1开始的整数，等价原子用分号分隔')
            atoms = [int(a) for a in row['atoms'].split(';')]
            if len(set(atoms)) != len(atoms) or used & set(atoms):
                raise ValueError(candidate+':'+row['signal']+': 原子重复或被分配到多个信号')
            used.update(atoms)
            nucleus = signals[row['signal']]['nucleus']
            if any(elements.get(atom) != nucleus for atom in atoms):
                raise ValueError(candidate+':'+row['signal']+': 原子序号不存在或核种与元素不一致')
            if len(atoms) > 1:
                warnings.append(candidate+':'+row['signal']+': 等价原子组 '+row['atoms']+' 需要人工确认化学等价性')
            assembled[candidate].append(dict(row, nucleus=nucleus))
            checked.append(dict(row, nucleus=nucleus, ppm=signals[row['signal']]['ppm']))
        omitted = sorted(a for a, el in elements.items() if el in ('C', 'H') and a not in used)
        if omitted:
            warnings.append(candidate+': 未纳入比较的 C/H 原子 '+','.join(map(str, omitted))+'；确认缺失信号、重叠峰或有意排除的原因')
        manifest_path = Path(out)/candidate/'conformers.json'
        if manifest_path.is_file():
            records = json.loads(manifest_path.read_text(encoding='utf-8')).get('records') or []
            if records and records[0].get('geometry'):
                alpha_map = detect_halogen_alpha_carbons(records[0]['geometry'])
                exch_map = detect_exchangeable_protons(records[0]['geometry'])
                for row in assembled[candidate]:
                    atoms = [int(a) for a in row['atoms'].split(';')]
                    if row['nucleus'] == 'C':
                        for atom in atoms:
                            halogens = alpha_map.get(atom)
                            expected_heavy = {f'C-{h}' for h in halogens} | set(halogens) if halogens else set()
                            if halogens and (row.get('heavy_atom') or '').strip() not in expected_heavy:
                                warnings.append(
                                    f"[HALA 预警] {candidate}:{row['signal']} (C{atom}) 与 {','.join(halogens)} 相连："
                                    f"未标注对应的 STS heavy_atom（{','.join('C-' + h for h in halogens)}），非相对论 GIAO 存在强 HALA 误差风险"
                                )
                    elif row['nucleus'] == 'H':
                        for atom in atoms:
                            heteros = exch_map.get(atom)
                            if heteros:
                                action = '默认排除所有 OH/NH/SH，包括螯合酚羟基' if cfg.get('exclude_exchangeable_h', True) else '建议从实验表剔除或开启 exclude_exchangeable_h = true'
                                warnings.append(
                                    f"[可交换质子预警] {candidate}:{row['signal']} (H{atom} 连于 {','.join(heteros)})："
                                    f"OH/NH/SH 质子隐式溶剂 GIAO 偏差常达数 ppm（{action}）"
                                )
    parameters = calibration_profiles.parameters(cfg, Path(__file__).parent)
    compared_signals = set()
    for branch in cfg['postprocessing']:
        kind = branch['kind']
        branch_rows = comparison_rows(kind, assembled)
        if not branch_rows:
            warnings.append('方法 '+branch['method']+'：'+insufficient_signals_note(kind))
            continue
        first = branch_rows[candidates[0]]
        compared_signals.update(row['signal'] for row in first)
        if len(candidates) < 2:
            continue
        if kind == 'sts':
            heavy_map = (parameters.get('sts', {}).get(branch['parameter_key']) or {}).get('heavy') or {}
            unsupported = sorted({
                f"{r['carbon_type']}|{r['heavy_atom']}"
                for rows in branch_rows.values()
                for r in rows
                if r.get('heavy_atom') not in ('', 'None', None)
                and f"{r['carbon_type']}|{r['heavy_atom']}" not in heavy_map
            })
            if unsupported:
                warnings.append('方案 C 未标定该重原子修正（' + ', '.join(unsupported) + '）。跳过对应 STS 分支，保留 DP4+。')
                continue
        validate_branch_data(branch, branch_rows, parameters)
    allow_cross_class = bool(cfg.get('allow_cross_class_candidates', False))
    for signal in (signal for signal in signals if signal in compared_signals):
        rows = [r for r in mapping if r['signal'] == signal]
        fields = ['hybridization'] + (['carbon_type', 'heavy_atom'] if signals[signal]['nucleus'] == 'C' else [])
        differing = [field for field in fields if len({r[field] for r in rows}) != 1]
        if differing:
            if not allow_cross_class:
                raise ValueError(signal+': 上游工作簿共用分类，候选间分类不一致；请审核真实分类，不要为通过检查改分类')
            warnings.append(signal+': 候选间 '+','.join(differing)+' 分类不同（跨分类比较模式；Excel 将输出 Cross_class_input 工作表）')
    return {'sample': item['sample'], 'experiment': str(item['experiment']), 'assignments': str(item['assignments']),
            'experiment_sha256': digest(item['experiment']), 'assignments_sha256': digest(item['assignments']),
            'atom_map_sha256': {c: digest(Path(out)/c/'sampling/atom_map.json') for c in candidates if (Path(out)/c/'sampling/atom_map.json').is_file()},
            'signals': len(exp), 'candidates': candidates, 'warnings': warnings, 'checked_assignments': checked}


def csv_text(columns, rows):
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader(); writer.writerows(rows)
    return '\ufeff'+stream.getvalue()


def validate_experiment_only(item, cfg, out):
    """Experiment-table checks used when SELF-02 auto assignment replaces assignments.csv."""
    from stereo_enum import normalize_j_hz
    exp = read_table(item['experiment'], EXPERIMENT_COLUMNS, optional=('j_hz',))
    signals = {row['signal']: row for row in exp}
    if len(signals) != len(exp) or '' in signals:
        raise ValueError('signal 不能为空或重复')
    warnings = ['[免归属模式] 未提供 assignments.csv，已启用 auto_assign_unassigned：'
                'DP4+/STS 使用 SELF-02 单调排序匹配自动归属，结果需人工复核']
    for row in exp:
        if row['nucleus'] not in ('C', 'H'):
            raise ValueError(row['signal']+': nucleus 只填写 C 或 H')
        if row.get('j_hz') not in (None, ''):
            normalize_j_hz(row.get('j_hz'), row['nucleus'])
        try:
            ppm = float(row['ppm'])
        except ValueError as exc:
            raise ValueError(row['signal']+': ppm 必须为数字，不填写单位或区间') from exc
        if not math.isfinite(ppm):
            raise ValueError(row['signal']+': ppm 不能为 NaN/Inf')
        lo, hi = (-20, 250) if row['nucleus'] == 'C' else (-5, 20)
        if not lo <= ppm <= hi:
            warnings.append(row['signal']+': 位移超出常见范围，请核对核种、单位、小数点和实验来源')
    from postprocess import comparison_rows, insufficient_signals_note
    for nucleus in ('C', 'H'):
        values = [float(row['ppm']) for row in exp if row['nucleus'] == nucleus]
        if len(cfg['candidates']) >= 2 and len(values) >= 3 and max(values) == min(values):
            raise ValueError(nucleus+': 参与拟合的位移不能全部相同')
    for branch in cfg['postprocessing']:
        if not comparison_rows(branch['kind'], {'experiment': exp}):
            warnings.append('方法 '+branch['method']+'：'+insufficient_signals_note(branch['kind']))
    return {'sample': item['sample'], 'experiment': str(item['experiment']),
            'assignments': 'auto_assignments.csv (SELF-02)',
            'experiment_sha256': digest(item['experiment']), 'assignments_sha256': None,
            'atom_map_sha256': {}, 'signals': len(exp),
            'candidates': [c['id'] for c in cfg['candidates']],
            'warnings': warnings, 'checked_assignments': [], 'assignment_mode': 'auto_sorted_unassigned'}


def review_results(destination, report, *, inputs=None, source='export_replay'):
    """Expose fitted signal residuals, while keeping all statistical formulas unchanged."""
    from postprocess import table
    result = json.loads((destination/'comparison_results.json').read_text(encoding='utf-8'))
    residuals = []
    warnings = list(report['warnings'])
    red_lines = [aw for aw in (result.get('absolute_quality') or {}).get('warnings') or []
                 if aw not in warnings]
    warnings = red_lines + warnings
    for warning in result.get('coverage_warnings') or []:
        if warning not in warnings:
            warnings.append(warning)
    for hw in result.get('hala_warnings') or []:
        if hw not in warnings:
            warnings.append(hw)
    for ew in (result.get('exchangeable_protons') or {}).get('warnings') or []:
        if ew not in warnings:
            warnings.append(ew)
    for sw in (result.get('diastereotopic_swaps') or {}).get('swaps') or []:
        warnings.append(
            f"[非对映异构 CH2 自动交换] {sw['method']}/{sw['candidate']} (C{sw['carbon_atom']}): "
            f"{sw['signal_a']} <-> {sw['signal_b']}（原子 {sw['original_atoms']} -> {sw['swapped_atoms']}，"
            f"1H MAE {sw['h_mae_before']:.3f} -> {sw['h_mae_after']:.3f} ppm）"
        )
    for bw in (result.get('diastereotopic_swaps') or {}).get('warnings') or []:
        if bw not in warnings:
            warnings.append(bw)
    for method, candidates in result['descriptive_fits'].items():
        method_inputs = table(destination/('method'+method+'_comparison_input.csv'))
        for candidate, nuclei in candidates.items():
            for nucleus, fit in nuclei.items():
                if 'slope' not in fit:
                    warnings.append('method'+method+'/'+candidate+'/'+nucleus+': '+fit['reason'])
                    continue
                if fit['slope'] >= 0:
                    warnings.append('method'+method+'/'+candidate+'/'+nucleus+': 屏蔽-位移拟合斜率非负，请核对归属和输入是否误填位移')
                for row in (r for r in method_inputs if r['nucleus'] == nucleus):
                    fitted = fit['slope']*float(row[candidate])+fit['intercept']
                    residuals.append({'method': method, 'candidate': candidate, 'signal': row['signal'], 'nucleus': nucleus,
                                      'experimental_ppm': float(row['experimental_ppm']), 'fitted_ppm': fitted,
                                      'residual_ppm': fitted-float(row['experimental_ppm'])})
    atomic_text(destination/'信号误差.csv', csv_text(
        ['method', 'candidate', 'signal', 'nucleus', 'experimental_ppm', 'fitted_ppm', 'residual_ppm'], residuals))
    from comparison_audit import write_comparison_audit
    write_comparison_audit(destination, result, residuals, inputs=inputs, source=source)
    lines = ['# 实验数据与比较结果复核', '', '样品：'+report['sample'], '',
             '此清单和信号误差用于发现问题，不代替实验归属审核。信号误差是对当前数据拟合后的残差，不能视作外部预测误差。', '',
             '## 需要人工核对', '',
             '- 核对实验样品名称、溶剂、温度、ppm 单位及原始谱图，确认未混入其他产物的信号。',
             '- 对照 atom_map.json 和结构，逐项核对计算原子号、非等价氢、等价原子组与 DP4+/STS 分类。',
             '- 查看 methodNMR_*_comparison_input.csv，确认每个候选使用相同信号集合。',
             '- 对照信号误差.csv 查找异常峰；任何排除或重新归属均需实验依据并保留理由。',
             '- 核对两组 DP4+ 与 STS 的概率、误差及条件差异；排序冲突时先查输入与计算质量。',
             '- 概率是在给定候选集合内的相对评价，不代表样品纯度或异构体浓度；高概率不能排除未计算的结构。',
             '- 对照 v5_signals.csv 和 comparison_results.json 核实工作簿数值。', '',
             '## 自动检查提示', '']
    lines += ['- '+warning for warning in warnings] or ['- 未发现上述格式问题；化学归属仍需人工核对。']
    lines += ['', '## 拟合残差较大的信号（仅用于排查）', '', '|方法|候选|信号|核种|残差/ppm|', '|---|---|---|---|---|']
    for row in sorted(residuals, key=lambda r: abs(r['residual_ppm']), reverse=True)[:20]:
        lines.append('|{method}|{candidate}|{signal}|{nucleus}|{residual_ppm:.5f}|'.format(**row))
    atomic_text(destination/'数据与结果复核.md', '\n'.join(lines)+'\n')
    try:
        from diagnostic_report import build as build_report
        build_report(destination, report, residuals=residuals, warnings=warnings)
    except Exception as exc:  # 诊断报告失败不得阻断 03_compare
        print('诊断报告生成失败（不影响比较结果）：'+str(exc), flush=True)


def _export_sample_modules(cfg, output, project, folder, evidence):
    modules = options(cfg)
    destination = folder/'module_exports'
    from conformer_exports import export_all as export_conformers
    export_conformers(cfg,output,destination)
    shift_data = None
    if modules['coupling'] or modules['noe']:
        try:
            from isomer_align import read_shift_label_data
        except ImportError:
            pass
        else:
            shift_data = read_shift_label_data(folder)
    if modules['coupling']:
        from coupling import export_all
        export_all(cfg, output, project, destination=destination/'coupling',
                   evidence=evidence['j'], shift_data=shift_data)
    if modules['base'] == 'nmr' and (folder/'v5_signals.csv').is_file():
        if 'NMR_fast' in cfg.get('methods',[]):
            try:
                from stereocheck import export_all as fast_features
                fast_features(cfg, output, project, folder, destination=destination/'population'/'fast_reference')
                from population_sensitivity import export as export_population
                export_population(folder, float(cfg.get('shermo',{}).get('T',298.15)))
            except Exception as exc:
                print('布居敏感性分析未完成，不影响原始结果：'+str(exc))
                (destination/'population').mkdir(exist_ok=True)
                atomic_text(destination/'population/summary.json', json.dumps({'error':str(exc)},ensure_ascii=False))
        from stereocheck_v03 import export_all as export_stereocheck
        export_stereocheck(cfg, output, project, folder)
    if modules['ecd']:
        from ecd import export_all
        export_all(cfg, output, project, destination=destination/'ecd', evidence=evidence['ecd'])
    if modules['ann_pra']:
        from ann_pra import export_all
        export_all(cfg, output, project, destination=destination/'ann_pra')
    if modules['spectra']:
        from spectrum import export_all
        export_all(cfg, output, project, destination=destination/'spectra', evidence=evidence['j'])
    if modules['noe']:
        from noe import export_all
        export_all(cfg, output, project, destination=destination/'noe',
                   evidence=evidence['noe'], shift_data=shift_data)


def _effective_pair_inputs(folder, inputs, evidence, candidates):
    numbering = folder/'model_numbering.json'
    if not numbering.is_file():
        return evidence
    from model_numbering import normalize_pairs
    from postprocess import table, write_csv

    labels = json.loads(numbering.read_text(encoding='utf-8'))['model_hydrogen_labels']
    effective = dict(evidence)
    for kind in ('j','noe'):
        pairing = evidence[kind]
        files = pairing['files']
        exp_key, map_key = f'{kind}_experiment', f'{kind}_assignments'
        if exp_key not in files or map_key not in files:
            continue
        original = [table(files[key]) for key in (exp_key,map_key)]
        if not all(original):
            continue
        rows = normalize_pairs(*original, labels, candidates)
        if list(rows) == original:
            continue
        mapped = dict(files)
        for key, table_rows in zip((exp_key,map_key), rows):
            path = inputs/f'model_{key}.csv'
            write_csv(path, list(table_rows[0]), table_rows)
            mapped[key] = path
        effective[kind] = {**pairing, 'files': mapped}
    return effective


def run_batch(project, cfg, settings, check_only=False):
    from postprocess import export
    project = Path(project).resolve()
    resolved = json.loads(json.dumps(cfg))
    out = (project/cfg['output']).resolve()
    resolved['output'] = str(out)
    for candidate in resolved['candidates']:
        candidate['input'] = str((project/candidate['input']).resolve())
    hydrogen_audit = None
    if len(resolved['candidates']) > 1:
        try:
            from isomer_align import audit_input_hydrogens
            hydrogen_audit = audit_input_hydrogens(project, resolved['candidates'], cfg.get('charge', 0))
        except (ImportError, ValueError, RuntimeError) as exc:
            hydrogen_audit = {'status': 'unavailable', 'reason': str(exc)}
    items = discover(project, settings,
                     require_assignments=not bool(cfg.get('auto_assign_unassigned', False)))
    reports, errors = [], []
    for item in items:
        try:
            if item['assignments'] is None:
                report = validate_experiment_only(item, resolved, out)
            else:
                report = validate_sample(item, resolved, out)
            report['module_evidence'] = sample_module_evidence(
                project, resolved, settings, item['sample'], len(items) > 1)
            peaks = project/'ch2_experimental_peaks.csv'
            if peaks.is_file():
                entries = read_table(peaks, ('signal', 'nucleus', 'ppm', 'source'))
                names = {row['signal']: float(row['ppm']) for row in entries}
                if len(names) != len(entries) or any(
                        row['nucleus'] != 'H' or not re.fullmatch(r'C[1-9]\d*-H[ab]', row['signal'])
                        or not math.isfinite(names[row['signal']]) or not row['source'] for row in entries):
                    raise ValueError('亚甲基实验峰需要唯一的计算碳号-Ha／Hb 标签、有限的 ppm 和来源')
                for site in {name[:-1] for name in names}:
                    if not names.get(site+'a', -math.inf) > names.get(site+'b', math.inf):
                        raise ValueError(site[:-2]+' 的 Ha、Hb 实验峰需成对，且 Ha 的位移大于 Hb')
                report['ch2_experimental_peaks_sha256'] = digest(peaks)
            reports.append(report)
        except (ValueError, KeyError, OSError) as exc:
            errors.append(item['sample']+': '+str(exc))
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    check = {'checked_at': stamp, 'status': 'invalid' if errors else 'format_and_mapping_checked',
             'samples': reports, 'errors': errors, 'note': '自动检查不证明化学归属正确；比较后还需人工复核。'}
    if hydrogen_audit is not None:
        check['input_hydrogen_alignment'] = hydrogen_audit
    atomic_text(project/'运行日志'/('data_check_'+stamp+'.json'), json.dumps(check, ensure_ascii=False, indent=2)+'\n')
    if errors:
        raise ValueError('实验表检查未通过，未进行本批比较：\n'+'\n'.join(errors))
    for item, report in zip(items, reports):
        mapping_name = item['assignments'].name if item['assignments'] else 'auto_assignments.csv (SELF-02)'
        print('样品 {}：{}；归属 {}；{} 条信号；{} 项人工复核提示'.format(
            item['sample'], item['experiment'].name, mapping_name, report['signals'], len(report['warnings'])), flush=True)
    if check_only:
        print('检查完成，未执行统计比较。详见运行日志/data_check_'+stamp+'.json')
        return check
    with postprocess_lock(out, cfg['candidates']):
        run = project/'results'/('comparison_'+stamp)
        run.mkdir(parents=True, exist_ok=False)
        index = {'run': run.name, 'status': 'running', 'samples': []}
        index_path = run/'batch.json'
        def record():
            atomic_text(index_path, json.dumps(index, ensure_ascii=False, indent=2)+'\n')
        record()
        try:
            for item, report in zip(items, reports):
                name = item['sample']; folder = run/name; inputs = run/('_inputs_'+name)
                inputs.mkdir()
                keys = ('experiment',) if item['assignments'] is None else ('experiment', 'assignments')
                for key in keys:
                    shutil.copy2(item[key], inputs/(key+'.csv'))
                    if digest(inputs/(key+'.csv')) != report[key+'_sha256']:
                        raise ValueError(name+': 检查后输入发生变化，请重新运行03')
                point = json.loads(json.dumps(resolved))
                point.update(experiment=str(inputs/'experiment.csv'), assignments=str(inputs/'assignments.csv'))
                evidence = _snapshot_module_evidence(report['module_evidence'], inputs)
                if 'ch2_experimental_peaks_sha256' in report:
                    peaks = 'ch2_experimental_peaks.csv'
                    shutil.copy2(project/peaks, inputs/peaks)
                    if digest(inputs/peaks) != report['ch2_experimental_peaks_sha256']:
                        raise ValueError(name+': 亚甲基实验峰在预检后发生变化，请重新运行03')
                atomic_text(inputs/'job_post.json', json.dumps(point, ensure_ascii=False, indent=2)+'\n')
                atomic_text(inputs/'data_check.json', json.dumps(report, ensure_ascii=False, indent=2)+'\n')
                log = project/'运行日志'/('compare_'+name+'_'+stamp+'.log')
                entry = {'sample': name, 'status': 'running', 'result': str(folder.relative_to(project)),
                         'inputs': str(inputs.relative_to(project)), 'log': str(log.relative_to(project))}
                index['samples'].append(entry); record()
                try:
                    with log.open('w', encoding='utf-8') as stream, contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                        export(point, out, project, destination=folder)
                        if 'ch2_experimental_peaks_sha256' in report:
                            shutil.copy2(inputs/'ch2_experimental_peaks.csv', folder/'ch2_experimental_peaks.csv')
                        if hydrogen_audit is not None:
                            atomic_text(folder/'input_hydrogen_alignment.json',
                                        json.dumps(hydrogen_audit, ensure_ascii=False, indent=2)+'\n')
                        effective = _effective_pair_inputs(folder, inputs, evidence,
                                                           [c['id'] for c in point['candidates']])
                        _export_sample_modules(point, out, project, folder, effective)
                        if options(point)['dp5']:
                            entry['dp5'] = json.loads((folder/'dp5_batch_status.json').read_text(encoding='utf-8'))
                        else:
                            entry['dp5'] = {c['id']: {'status': 'disabled'} for c in point['candidates']}
                            atomic_text(folder/'dp5_batch_status.json',
                                        json.dumps(entry['dp5'], ensure_ascii=False, indent=2)+'\n')
                        review_results(folder, report, inputs=inputs, source='comparison')
                    entry['status'] = 'complete'; record()
                    atomic_text(project/'最终结果'/('最新_'+name+'_结果位置.txt'), str(folder)+'\n')
                    print(name+' 完成：'+str(folder)+'；请阅读 数据与结果复核.md', flush=True)
                except Exception as exc:
                    entry.update(status='failed', error=str(exc)); record()
                    with log.open('a',encoding='utf-8') as stream:
                        stream.write('\n比较失败：'+str(exc)+'\n')
                    raise
            index['status'] = 'complete'; record()
            atomic_text(project/'results/latest_batch.json', json.dumps(index, ensure_ascii=False, indent=2)+'\n')
        except Exception as exc:
            index.update(status='failed', error=str(exc)); record()
            raise
    return index


def collect_comparisons(project):
    """Copy every completed sample in every run; preserve history and index latest per sample."""
    project = Path(project).resolve()
    rows = []
    latest = {}
    for manifest in sorted((project/'results').glob('comparison_*/batch.json')):
        index = json.loads(manifest.read_text(encoding='utf-8'))
        for entry in index['samples']:
            if entry['status'] != 'complete':
                continue
            source = (project/entry['result']).resolve()
            if project/'results' not in source.parents or not source.is_dir():
                raise ValueError('比较结果路径无效：'+str(source))
            target = project/'最终结果/实验比较'/index['run']/entry['sample']
            if source.is_symlink():
                raise ValueError('比较结果不能为链接：'+str(source))
            for file in source.rglob('*'):
                if file.is_symlink():
                    raise ValueError('比较结果不能包含链接：'+str(file))
                if file.is_file():
                    from project_views import link_file
                    link_file(file, target/file.relative_to(source), copy=True)
            inputs = project/entry['inputs']
            for file in inputs.iterdir():
                if file.is_file():
                    from project_views import link_file
                    link_file(file, target/'输入记录'/file.name, copy=True)
            rows.append({'sample': entry['sample'], 'run': index['run'], 'batch_status': index['status'],
                         'result': str(target.relative_to(project)), 'original': entry['result']})
            latest[entry['sample']] = rows[-1]
    atomic_text(project/'最终结果/实验比较索引.csv', csv_text(['sample', 'run', 'batch_status', 'result', 'original'], rows))
    atomic_text(project/'最终结果/各样品最新结果.csv', csv_text(['sample', 'run', 'batch_status', 'result', 'original'], list(latest.values())))
    return rows
