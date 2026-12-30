"""Legacy batch commands. Sample validation and rendering live in sample_analysis."""
from datetime import datetime
import json
from pathlib import Path

from project_files import atomic_text, link_file, read_table
import sample_analysis
from sample_analysis import (
    ASSIGNMENT_COLUMNS, EXPERIMENT_COLUMNS, MissingAssignments, _effective_pair_inputs,
    _export_sample_modules, atom_elements, csv_text, discover, hydrogen_alignment,
    review_results, sample_module_evidence, validate_ch2_peaks, validate_experiment_only,
    validate_sample,
)


def render_comparison(project, point, out, folder, inputs, report, evidence, hydrogen_audit, *,
                      require_report=False, data_dir=None):
    from dp5_single import auto_score
    return sample_analysis.render_comparison(
        project, point, out, folder, inputs, report, evidence, hydrogen_audit,
        require_report=require_report, data_dir=data_dir, score_dp5=auto_score)


def run_batch(project, cfg, settings, check_only=False):
    if not check_only:
        from report_publication import publish_pbs
        return publish_pbs(project, cfg, settings=settings)
    project = Path(project).resolve()
    resolved = json.loads(json.dumps(cfg))
    out = (project/cfg['output']).resolve()
    resolved['output'] = str(out)
    for candidate in resolved['candidates']:
        candidate['input'] = str((project/candidate['input']).resolve())
    hydrogen_audit = hydrogen_alignment(project, resolved)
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
                validate_ch2_peaks(report, peaks)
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
    print('检查完成，未执行统计比较。详见运行日志/data_check_'+stamp+'.json')
    return check


def collect_comparisons(project):
    """Copy every completed sample in every run; preserve history and index latest per sample."""
    project = Path(project).resolve()
    rows = []
    latest = {}
    indexes = [json.loads(path.read_text(encoding='utf-8'))
               for path in sorted((project/'results').glob('comparison_*/batch.json'))]
    if (project/'results/latest.json').is_file():
        from report_index import latest as verified_latest
        version = verified_latest(project)
        if any(row['paired'] or 'paired_experiment' in row['module_status'].values()
               for row in version['samples']):
            indexes.append(dict(run=version['version'], status='complete', samples=version['samples']))
    for index in indexes:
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
                    link_file(file, target/file.relative_to(source), copy=True)
            inputs = project/entry['inputs']
            for file in inputs.rglob('*'):
                if file.is_file():
                    link_file(file, target/'输入记录'/file.relative_to(inputs), copy=True)
            rows.append({'sample': entry['sample'], 'run': index['run'], 'batch_status': index['status'],
                         'result': str(target.relative_to(project)), 'original': entry['result']})
            latest[entry['sample']] = rows[-1]
    atomic_text(project/'最终结果/实验比较索引.csv', csv_text(['sample', 'run', 'batch_status', 'result', 'original'], rows))
    atomic_text(project/'最终结果/各样品最新结果.csv', csv_text(['sample', 'run', 'batch_status', 'result', 'original'], list(latest.values())))
    return rows
