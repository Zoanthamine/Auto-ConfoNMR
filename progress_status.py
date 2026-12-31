#!/usr/bin/env python3
"""Read-only live progress. Completion receipts are evidence, never a new calculation."""
import argparse
from datetime import datetime
import json
import html
import os
from pathlib import Path
import re
import tempfile
from protocol_options import coupling_mode


def read_json(path,warnings):
    if not path.is_file():return None
    try:return json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:
        warnings.append('记录暂不可读：{}（{}）'.format(path.name,type(exc).__name__))
        return None


def xyz_count(path,warnings):
    """A growing/truncated XYZ is unknown, not a silently shortened ensemble."""
    try:
        count=0
        with path.open(encoding='utf-8') as f:
            while True:
                line=f.readline()
                if not line:break
                if not line.strip():continue
                n=int(line)
                if n<1 or not f.readline():raise ValueError('XYZ header')
                for _ in range(n):
                    if len(f.readline().split())!=4:raise ValueError('XYZ atom')
                count+=1
        return count
    except (OSError,ValueError):
        warnings.append('构象文件正在写入或暂不可读：'+str(path))
        return None


def recent_events(project):
    f=project/'运行日志/software_events.jsonl'
    if not f.is_file():return []
    try:
        with f.open('rb') as h:
            h.seek(max(0,f.stat().st_size-131072))
            lines=h.read().decode('utf-8',errors='replace').splitlines()
    except OSError:return []
    rows=[]
    for line in lines:
        try:row=json.loads(line)
        except ValueError:continue
        if isinstance(row,dict):rows.append(row)
    return rows


def stage_label(cwd,run):
    parts=cwd.relative_to(run).parts
    stage=parts[-1] if parts else ''
    labels={'freq':'频率','sp':'ORCA单点','crest_gff':'CREST GFN-FF搜索','crest_gfn2':'CREST GFN2搜索',
            'gfn2_crest':'CREST 池 GFN2 精修','gfn2_openconf':'OpenConf 池 GFN2 精修','gfn2':'GFN2聚类',
            'coupling':'J耦合','coupling_du4':'CH2 DU4耦合','coupling_shielding':'J分支屏蔽'}
    if len(parts) == 3 and parts[0] == 'sampling' and re.fullmatch(r'c\d+', parts[1]):
        label = {'opt':'GFN2/ALPB 优化', 'alpb':'GFN2 溶液单点', 'gas':'GFN2 气相单点',
                 'sph':'代理 SPH'}.get(stage, stage)
    elif stage == 'crest_v4':label='CREST V4 搜索'
    elif stage == 'sph':label='终点 SPH'
    elif stage == 'rescue_freq':label='补救频率'
    elif stage == 'rescue_sp':label='补救单点'
    elif stage.startswith('nmrNMR_'):label=stage[3:]
    elif re.fullmatch(r'nmr\d+',stage):label=stage.upper()
    elif re.fullmatch(r'opt\d*',stage):label='DFT优化'+stage[3:]
    elif re.fullmatch(r'ecd\d+',stage):label=stage.upper()
    else:label=labels.get(stage,stage or '阶段切换')
    conformer=next((v for v in parts if re.fullmatch(r'c\d+',v)),None)
    return (conformer+' / ' if conformer else '')+label


def candidate_snapshot(candidate,cfg,output,events):
    run=output/candidate['id'];warnings=[]
    state=read_json(run/'state.json',warnings)
    status=state.get('status','状态记录暂不可读') if isinstance(state,dict) else ('状态记录暂不可读' if (run/'state.json').exists() else '尚未开始')
    manifest=read_json(run/'conformers.json',warnings)
    if not isinstance(manifest,dict):manifest=None
    stages={};inputs=set();rejected=set()
    for d in sorted((run/'conformers').glob('c*')):
        if not d.is_dir() or not re.fullmatch(r'c\d+',d.name):continue
        if any(d.glob('source.xyz')) or any(d.glob('Geom_source_*.xyz')):inputs.add(d.name)
        for stage in d.iterdir():
            if not stage.is_dir():continue
            if stage.name.startswith('opt') and (any(stage.glob('*.inp')) or (stage/'receipt.json').is_file()):inputs.add(d.name)
            receipt=read_json(stage/'receipt.json',warnings)
            if not isinstance(receipt,dict):continue
            result=receipt.get('status','accepted')
            if result=='rejected_frequency':rejected.add(d.name)
            if result not in ('accepted','complete','success'):continue
            key='opt' if re.fullmatch(r'opt\d*',stage.name) else stage.name
            stages.setdefault(key,set()).add(d.name)
    gfn2=manifest.get('ensemble_total') if manifest else None
    if cfg.get('v62'):
        audit=read_json(run/'v62_audit.json',warnings)
        gfn2=audit.get('gfn2_count') if isinstance(audit,dict) else None
        if gfn2 is None and manifest:
            gfn2=manifest.get('v62_summary',{}).get('GFN2')
        for key, original in [('rescue_freq','freq'), ('rescue_sp','sp')]:
            recovered=stages.get(key,set())
            stages.setdefault(original,set()).update(recovered)
            if original=='freq':
                rejected.difference_update(recovered)
    if gfn2 is None:
        ensemble=next((f for f in (run/'sampling/gfn2.xyz',run/'sampling/gfn2/cluster.xyz') if f.is_file()),None)
        if ensemble:gfn2=xyz_count(ensemble,warnings)
    modules=cfg.get('modules',{})
    base=modules.get('base','nmr')
    methods=cfg.get('methods',['01','02','03']) if base=='nmr' else []
    nmr={m:len(stages.get('nmr'+m,set())) for m in methods}
    completed=set.intersection(*(stages.get('nmr'+m,set()) for m in methods)) if methods else set()
    target=len(manifest.get('nmr_ids',[]))*len(methods) if manifest else None
    property_stages=['nmr'+m for m in methods]
    if modules.get('coupling'):
        property_stages.append('coupling')
    if modules.get('ecd'):property_stages+=['ecd'+m for m in modules.get('ecd_methods',['01','02'])]
    properties={m:len(stages.get(m,set())) for m in property_stages}
    property_completed=set.intersection(*(stages.get(m,set()) for m in property_stages)) if property_stages else set()
    if not property_stages and manifest:property_completed=set(r['id'] for r in manifest.get('records',[]))
    coverage=manifest.get('coverage_within_computed_ensemble') if manifest else None
    current='全部计算完成' if status=='complete' else ('尚未开始' if status=='尚未开始' else '阶段切换/汇总中（请结合队列）')
    event=None
    for row in reversed(events):
        cwd=Path(row.get('cwd',''))
        try:cwd.relative_to(run)
        except ValueError:continue
        event=row;break
    log=None;modified=None
    if event:
        if status!='complete':
            current=stage_label(Path(event['cwd']),run)
            current+='（运行中）' if event.get('event')=='started' else '（已结束，阶段切换中）'
            if event.get('event')=='finished' and event.get('returncode',0)!=0:current+='；返回值='+str(event['returncode'])
        f=Path(event.get('log',''))
        log=str(f) if f.is_file() else None
        if log:modified=datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec='seconds')
    return {'id':candidate['id'],'status':status,'gfn2':gfn2,'dft_inputs':manifest.get('dft_selected',len(inputs)) if manifest else len(inputs),
            'optimized':len(stages.get('opt',set())),'positive_frequencies':len(stages.get('freq',set())),
            'rejected_frequencies':len(rejected),'single_points':len(stages.get('sp',set())),
            'nmr':nmr,'nmr_tasks':sum(nmr.values()),'nmr_target_tasks':target,
            'properties':properties,'property_complete_conformers':len(property_completed),
            'property_target_tasks':len(manifest.get('nmr_ids',[]))*len(property_stages) if manifest else None,
            'base':base,'weight_model':modules.get('conformer_weight','free_energy'),
            'nmr_complete_conformers':len(completed),'coverage_percent':100*coverage if coverage is not None else None,
            'current':current,'last_event_time':event.get('time') if event else None,
            'log':log,'log_modified':modified,'warnings':warnings}


def snapshot(project,cfg=None,output=None):
    project=Path(project).resolve()
    if cfg is None:
        f=next((project/n for n in ('job.json','job_compute.json') if (project/n).is_file()),None)
        if not f:raise ValueError('找不到项目计算配置')
        cfg=json.loads(f.read_text(encoding='utf-8'))
    output=Path(output) if output else (project/cfg['output']).resolve()
    events=recent_events(project)
    rows = [candidate_snapshot(c, cfg, output, events) for c in cfg['candidates']]
    result = {'project':str(project),'checked_at':datetime.now().isoformat(timespec='seconds'),
              'candidates': rows}
    if cfg.get('v62'):
        outcomes = set()
        for row in rows:
            run = output/row['id']
            for name in ('crest_status.json', 'crest_v4/timeout.json'):
                status = read_json(run/'sampling'/name, row['warnings'])
                if isinstance(status, dict) and status.get('stage') == 'crest_v4':
                    outcomes.add(status.get('status'))
            audit = read_json(run/'v62_audit.json', row['warnings']) or {}
            row['warnings'].extend(audit.get('flags', []))
            if 'K' in audit:
                row.update(gfn2=audit['gfn2_count'],
                           optimized=len(audit['endpoints']), positive_frequencies=len(audit['thermal']),
                           rejected_frequencies=sum('imag_dropped' in x['reason'] for x in audit['exclusions']))
        result['asymmetric_timeout'] = {'normal', 'timeout'} <= outcomes
    return result


def format_snapshot(data):
    lines=['项目：'+data['project'],'读取时间：'+data['checked_at']]
    if data.get('asymmetric_timeout'):
        lines.append('asymmetric_timeout · 部分候选 CREST 超时，禁止比较不完整候选集合')
    for r in data['candidates']:
        coverage='{:.2f}%'.format(r['coverage_percent']) if r['coverage_percent'] is not None else '待最终汇总'
        tasks=str(r['nmr_tasks'])+'/'+str(r['nmr_target_tasks']) if r['nmr_target_tasks'] is not None else str(r['nmr_tasks'])+'（目标待汇总）'
        lines.append('结构 {}：{}；GFN2={}，DFT输入={}，优化完成={}，正频率={}，ORCA完成={}，覆盖={}'.format(
            r['id'],r['status'],r['gfn2'] if r['gfn2'] is not None else '待生成',r['dft_inputs'],r['optimized'],r['positive_frequencies'],r['single_points'],coverage))
        if r['nmr']:
            lines.append('  NMR任务已完成：{}；{}；所选NMR方法全部完成的构象={}。'.format(
                tasks,'，'.join('NMR{}={}'.format(m,n) for m,n in r['nmr'].items()),r['nmr_complete_conformers']))
        else:
            lines.append('  单独构象；比例来源：'+('GFN2电子能估算' if r['weight_model']=='gfn2_energy' else 'DFT/ORCA/Shermo自由能'))
        extras={k:v for k,v in r['properties'].items() if not k.startswith('nmr')}
        if extras:lines.append('  附加性质已完成：'+'，'.join(k+'='+str(v) for k,v in extras.items()))
        lines.append('  当前：'+r['current'])
        if r['log']:lines.append('  独立日志：{}；最后更新：{}'.format(r['log'],r['log_modified']))
        if r['rejected_frequencies']:lines.append('  频率剔除构象数：'+str(r['rejected_frequencies']))
        lines.extend('  提示：'+w for w in r['warnings'])
    lines.append('数字按已完成回执计数；运行中的单点尚不计入。覆盖率仅针对已计算集合；进程是否仍运行请结合队列。')
    return '\n'.join(lines)


def queue_text(project):
    from project_staging import require_pbs_project
    from pbs_scheduler import observe
    require_pbs_project(project)
    try:
        return observe(project)
    except (OSError, ValueError, RecursionError) as exc:
        return '队列记录待核实，禁止重提：' + str(exc)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project')
    parser.add_argument('--html',action='store_true',help='只刷新项目内的实时进度HTML快照')
    args=parser.parse_args(argv)
    data=snapshot(args.project)
    print(format_snapshot(data))
    queue = queue_text(args.project)
    print(queue)
    if args.html:
        project=Path(data['project'])
        text='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>实时计算进度</title><style>body{font:16px sans-serif;margin:32px;line-height:1.6}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style><h1>实时计算进度</h1><p>本页是02入口最近一次读取的快照；再次运行02后刷新本页。完整文件索引见计算总览.html。</p><pre>'+html.escape(format_snapshot(data)+'\n'+queue)+'</pre></html>'
        if data.get('asymmetric_timeout'):
            text = text.replace('<pre>', '<pre style="color:#b42318">', 1)
        fd,name=tempfile.mkstemp(prefix='.live_progress_',dir=str(project))
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:f.write(text)
            os.replace(name,project/'实时进度.html')
        finally:
            if os.path.exists(name):os.unlink(name)
        print('已刷新 实时进度.html；此页是本次读取快照。')
    return 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except (OSError,ValueError,KeyError) as exc:raise SystemExit('进度读取失败（没有提交或修改计算）：'+str(exc))
