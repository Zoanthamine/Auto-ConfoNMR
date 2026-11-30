"""Isolated ANN-PRA comparison of existing calculations; no queue submission."""
from datetime import datetime
import json
from pathlib import Path
import shutil


def run(project, cfg, settings, check_only=False, experiment=None, assignments=None, method='04'):
    from nmrflow import require, output_lock, digest
    import ann_pra
    from experiment_batch import discover, read_table, EXPERIMENT_COLUMNS, ASSIGNMENT_COLUMNS
    from project_views import atomic_text
    project=Path(project).resolve();out=(project/cfg['output']).resolve()
    point=json.loads(json.dumps(cfg));point['output']=str(out)
    for candidate in point['candidates']:
        candidate['input']=str((project/candidate['input']).resolve())
        state=out/candidate['id']/'state.json'
        require(state.is_file() and json.loads(state.read_text())['status']=='complete',
                candidate['id']+': 计算未完成，暂不能进行ANN-PRA后期比较')
    require(method in ('01','02','04'),'ANN-PRA后期方法只接受01、02或04；默认04')
    require(method in point['methods'],
            '缺少已完成的第04套屏蔽；本操作不会调用01_submit或提交新计算。'
            ' 如需改用已有01/02，可显式指定--annpra-method（计算级别不同，属于外推）。')
    point.setdefault('module_analysis',{}).update(annpra_method=method,
                         annpra_level='training' if method=='04' else 'nmr')
    # Use the same author weights as normal exports; paths resolve from project/resources.
    require(ann_pra.network_path(point,project).is_file(),'缺少ANN-PRA网络权重文件')
    if experiment:
        exp=(project/experiment).resolve()
        mapping_path=(project/(assignments or settings.get('对比','assignments',fallback='assignments.csv'))).resolve()
        mapping = mapping_path if (assignments or mapping_path.is_file()) else None
        items=[{'sample':'single','experiment':exp,'assignments':mapping}]
    else:
        require(not assignments,'--assignments需与--experiment一起使用')
        items=discover(project,settings,require_assignments=False)
    reports=[]
    for item in items:
        # ANN-PRA needs carbon hybridization; without assignments.csv it falls back to 3D geometry + ranked matching.
        read_table(item['experiment'],EXPERIMENT_COLUMNS)
        c=json.loads(json.dumps(point));c.update(experiment=str(item['experiment']))
        if item['assignments'] is not None:
            read_table(item['assignments'],ASSIGNMENT_COLUMNS)
            c['assignments']=str(item['assignments'])
            ann_pra.input_rows(c,out,project,method,level='training' if method=='04' else 'nmr')
            assign_sha=digest(item['assignments'])
        else:
            c['assignments']='assignments.csv'
            ann_pra.assignment_free_input_rows(c,out,project,method,level='training' if method=='04' else 'nmr')
            assign_sha=None
        reports.append(dict(item,experiment_sha256=digest(item['experiment']),assignments_sha256=assign_sha))
    if check_only:
        return {'status':'checked','method':method,'samples':[{'sample':r['sample']} for r in reports]}
    with output_lock(out):
        stamp=datetime.now().strftime('%Y%m%d_%H%M%S_%f');run_name='annpra_'+stamp
        root=project/'results'/run_name;root.mkdir(parents=True)
        record={'run':run_name,'status':'running','kind':'annpra_only','method':method,'samples':[]}
        def save():atomic_text(root/'batch.json',json.dumps(record,ensure_ascii=False,indent=2)+'\n')
        save()
        try:
            for report in reports:
                name=report['sample'];inputs=root/('_inputs_'+name);inputs.mkdir()
                shutil.copy2(report['experiment'],inputs/'experiment.csv')
                require(digest(inputs/'experiment.csv')==report['experiment_sha256'],'检查后输入发生变化，请重新运行03')
                if report['assignments'] is not None:
                    shutil.copy2(report['assignments'],inputs/'assignments.csv')
                    require(digest(inputs/'assignments.csv')==report['assignments_sha256'],'检查后输入发生变化，请重新运行03')
                c=json.loads(json.dumps(point));c.update(experiment=str(inputs/'experiment.csv'),assignments=str(inputs/'assignments.csv'))
                atomic_text(inputs/'job_post.json',json.dumps(c,ensure_ascii=False,indent=2)+'\n')
                folder=root/name/'module_exports/ann_pra'
                entry={'sample':name,'status':'running','result':str(folder.relative_to(project)),'inputs':str(inputs.relative_to(project))}
                record['samples'].append(entry);save()
                ann_pra.export_all(c,out,project,destination=folder)
                entry['status']='complete';save()
            record['status']='complete';save()
            atomic_text(project/'results/latest_annpra.json',json.dumps(record,ensure_ascii=False,indent=2)+'\n')
        except Exception as exc:
            if record['samples'] and record['samples'][-1]['status']=='running':
                record['samples'][-1].update(status='failed',error=str(exc))
            record['status']='failed';record['error']=str(exc);save();raise
    print('ANN-PRA后期比较完成：'+str(root)+'；未提交或重跑量化。')
    return record


def collect(project):
    """Copy successful isolated runs without changing previous results."""
    from project_views import link_file, atomic_text
    project=Path(project);index=[]
    for file in sorted((project/'results').glob('annpra_*/batch.json')):
        record=json.loads(file.read_text(encoding='utf-8'))
        for entry in record['samples']:
            if entry['status']!='complete':continue
            target=project/'最终结果/ANN-PRA后期比较'/record['run']/entry['sample']
            for base,subdir in [(project/entry['result'],'ANN-PRA'),(project/entry['inputs'],'输入记录')]:
                for source in base.rglob('*'):
                    if source.is_file():link_file(source,target/subdir/source.relative_to(base),copy=True)
            index.append({'run':record['run'],'sample':entry['sample'],'path':str(target.relative_to(project))})
    atomic_text(project/'最终结果/ANN-PRA后期比较索引.json',json.dumps(index,ensure_ascii=False,indent=2)+'\n')
    return index
