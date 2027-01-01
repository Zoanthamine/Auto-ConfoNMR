"""Create project inputs and previews without loading an entry point or a scheduler."""
import csv
import hashlib
import json
from pathlib import Path
import re
import shutil

from project_files import atomic_text
from project_inputs import candidate_id


ROOT = Path(__file__).resolve().parent


def initialize(target, structures, charge, multiplicity):
    """Populate a newly reserved project directory."""
    if not all(x.is_file() for x in structures):
        raise ValueError('One or more structure files do not exist')
    ids = [candidate_id(x.stem) for x in structures]
    if len(set(ids)) != len(ids):
        raise ValueError('Candidate names are not unique after normalization')
    cfg = json.loads((ROOT/'job.example.json').read_text(encoding='utf-8'))
    (target/'inputs').mkdir()
    cfg.update(charge=charge,multiplicity=multiplicity,output='runs/run_001',candidates=[])
    for cid,source in zip(ids,structures):
        name = cid+source.suffix.lower()
        shutil.copy2(source,target/'inputs'/name)
        cfg['candidates'].append({'id':cid,'input':'inputs/'+name})
    (target/'job.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    write_table_templates(target)


def write_table_templates(target):
    for name,columns in [('experiment',['signal','nucleus','ppm']),
                         ('assignments',['candidate','signal','atoms','hybridization','carbon_type','heavy_atom'])]:
        # Templates remain separate until real assignments are supplied. Empty tables
        # must not be mistaken for a completed experimental comparison.
        with (target/(name+'.template.csv')).open('w',encoding='utf-8-sig',newline='') as f:
            csv.writer(f).writerow(columns)


def settings_text(cfg, *, plan=None):
    import project_config_reader as reader
    from nmrflow import project_rules
    return reader.settings_text(cfg, rules=project_rules(), plan=plan)


def publish_overview(project, cfg, *, plan=None):
    from protocol_options import conformer_risk_warnings, overview
    from task_requirements import quick_conformers
    warnings = ([] if plan is not None and quick_conformers(cfg['modules'])
                else conformer_risk_warnings(cfg, project))
    if plan is None:
        text = overview(cfg, warnings)
    else:
        from protocol_options import local_overview
        text = local_overview(cfg, plan, warnings)
    atomic_text(project/'计算方案.md', text)
    for warning in warnings:
        print(warning, flush=True)


def write_module_selection(project,cfg):
    import module_options as mo
    from protocol_options import infer_task_preset
    selection = {'task_preset': cfg.get('task_preset', infer_task_preset(cfg)),
                 'nmr_methods': cfg['methods'], 'modules': mo.options(cfg), 'analysis': mo.analysis(cfg)}
    atomic_text(Path(project)/'模块选择.json',json.dumps(selection,ensure_ascii=False,indent=2)+'\n')


def manifest(project,workflow):
    files=[p for p in workflow.rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.name!='submissions.tsv']
    atomic_text(project/'程序版本SHA256.json',json.dumps({str(p.relative_to(workflow)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)},ensure_ascii=False,indent=2)+'\n')


def preview_inputs(project,cfg,workflow,*,plan=None):
    """Publish exact NMR route choices, without inventing molecular coordinates."""
    import module_options as mo
    import orca7
    folder = Path(project)/'参数预览'
    m = mo.options(cfg)
    methods = cfg['methods'] if m['base'] == 'nmr' else []
    nmr_names = {mid: 'NMR_'+mid+'_模板_含坐标占位符.gjf' for mid in ('01','02','03','04')}
    orca_names = {'ORCA_'+stage+'_模板_含坐标占位符.inp'
                  for stage in ('单点','优化','频率','粗优化','虚频补救','补救频率')}
    coupling_names = ['08_coupling_fc.gjf','08_coupling_du4.gjf','08_coupling_shielding.gjf']
    ecd_names = ['07_orca_tem'+mid+'_ecd.inp' for mid in ('01','02','03')] + ['07_tem'+mid+'_ecd.gjf' for mid in ('01','02','03')]
    managed = set(nmr_names.values()) | orca_names | set(coupling_names+ecd_names+['J_模板说明.txt'])
    if plan is not None:
        managed.update(('ORCA_优化重试_模板_含坐标占位符.inp', 'shermo_settings.ini'))
    written = set()

    def publish(name,text):
        atomic_text(folder/name,text)
        written.add(name)

    if m['conformer_weight']=='free_energy':
        from nmrflow import orca_input, orca_opt_freq_input, ORCA_OPT_ENGINES
        publish('ORCA_单点_模板_含坐标占位符.inp',
                    orca_input(cfg,template=Path(workflow)/'resources/05_tem.inp'))
        if cfg.get('opt_engine','gaussian') in ORCA_OPT_ENGINES:
            publish('ORCA_优化_模板_含坐标占位符.inp',
                        orca_opt_freq_input(Path(workflow)/'resources/03_orca_opt_tem1.inp',cfg))
            from v62_protocol import enabled
            if enabled(cfg):
                publish('ORCA_补救频率_模板_含坐标占位符.inp',
                        orca_opt_freq_input(Path(workflow)/'resources/04_orca_freq_tem.inp',
                                            cfg, variant='rescue_freq'))
                for variant, label in [('opt1', '粗优化'), ('opt3', '虚频补救')]:
                    publish('ORCA_'+label+'_模板_含坐标占位符.inp',
                            orca_opt_freq_input(Path(workflow)/'resources/03_orca_opt_tem1.inp',
                                                cfg, variant=variant))
            publish('ORCA_频率_模板_含坐标占位符.inp',
                        orca_opt_freq_input(Path(workflow)/'resources/04_orca_freq_tem.inp',cfg))
            if plan is not None:
                from nmrflow import shermo_settings
                resources = Path(workflow) / 'resources'
                publish('ORCA_优化重试_模板_含坐标占位符.inp',
                        orca_opt_freq_input(resources/'03_orca_opt_tem2.inp', cfg))
                publish('shermo_settings.ini', shermo_settings(cfg, resources/'shermo_settings.ini'))
    tiers=list(methods)+(['JHH_fast'] if m['coupling'] else [])
    managed.update(mid+'.inp' for mid in [*orca7.SHIELD,'JHH_fast'])
    for mid in tiers:
        publish(mid+'.inp',orca7.deck(cfg,mid))
    names=[]
    if m['ecd']:names+=['07_orca_tem'+mid+'_ecd.inp' for mid in m['ecd_methods']]
    for name in names:
        text=(Path(workflow)/'resources'/name).read_text(encoding='utf-8')
        if '_ecd' in name:text=mo.ecd_orca_text(text,cfg)
        text=re.sub(r'%mem=.*','%mem={}GB'.format(cfg['memory_gb']),text,flags=re.I)
        text=re.sub(r'%nprocshared=.*','%nprocshared={}'.format(cfg['cores']),text,flags=re.I)
        text=re.sub(r'(?m)^0 1$','{} {}'.format(cfg['charge'],cfg['multiplicity']),text)
        publish(name,text)
    for name in managed - written:
        (folder/name).unlink(missing_ok=True)
