"""Versioned choices for new projects; old projects keep their original identity."""
import copy
import math
import re

LAYOUT='dp4_dp4_sts_v4'
DEFAULT_NMR_METHODS = ('01', '02', '03')


def _nmr_preset(methods, *, ann_pra=False, coupling=False, ecd=False, dp5=False):
    preset = dict(base='nmr', conformer_weight='free_energy', methods=methods,
                  ann_pra=ann_pra, coupling=coupling, ecd=ecd, spectra=True, dp5=dp5)
    if ann_pra:
        preset.update(annpra_level='training', annpra_method='04')
    return preset


TASK_PRESETS = {
    'ann_check': _nmr_preset(['04'], ann_pra=True),
    'dp5_check': _nmr_preset(['02'], dp5=True),
    'economy_nmr': _nmr_preset(['01', '03']),
    'standard_nmr': _nmr_preset(['02', '03', '04'], ann_pra=True),
    'full_nmr': _nmr_preset(['01', '02', '03', '04'], ann_pra=True, coupling=True, dp5=True),
    'full_evidence': _nmr_preset(['01', '02', '03', '04'], ann_pra=True, coupling=True, ecd=True, dp5=True),
    'conformers_only': dict(base='conformers', conformer_weight='free_energy', methods=[],
                            ann_pra=False, coupling=False, ecd=False, spectra=False, dp5=False),
}


def resolve_task_preset(cfg_or_preset):
    """Return task defaults overlaid by explicit calculation choices, if supplied."""
    from module_options import DEFAULT_MODULES, DEFAULT_ANALYSIS
    cfg = cfg_or_preset if isinstance(cfg_or_preset, dict) else {'task_preset': cfg_or_preset}
    name = cfg.get('task_preset')
    if name is not None and (not isinstance(name, str) or name != 'custom' and name not in TASK_PRESETS):
        raise ValueError('未知任务预设：'+str(name))
    preset = copy.deepcopy(TASK_PRESETS.get(name, {}))
    task = {key: preset.get(key, default) for key, default in DEFAULT_MODULES.items()
            if key not in ('ecd_engine', 'ecd_methods', 'ecd_states', 'ecd_solvent')}
    task.update({key: cfg.get('modules', {}).get(key, val) for key, val in task.items()})
    task['methods'] = copy.deepcopy(cfg.get('methods', preset.get('methods', list(DEFAULT_NMR_METHODS))))
    if task['base'] == 'conformers':
        task.update(methods=[], spectra=False)
    for key in ('annpra_level', 'annpra_method'):
        task[key] = cfg.get('module_analysis', {}).get(key, preset.get(key, DEFAULT_ANALYSIS[key]))
    if task['ann_pra'] and task['annpra_level'] == 'training':
        task['annpra_method'] = '04'
    return task


def infer_task_preset(cfg):
    task = resolve_task_preset(cfg)
    for name, preset in TASK_PRESETS.items():
        if (set(task['methods']) == set(preset['methods']) and
                all(task[key] == value for key, value in preset.items() if key != 'methods')):
            return name
    return 'custom'


def task_selection(task_preset=None, nmr_methods=None, modules=None, module_analysis=None):
    """Build project settings from a preset and explicitly supplied overrides."""
    from module_options import DEFAULT_MODULES, DEFAULT_ANALYSIS
    preset = resolve_task_preset('custom' if task_preset is None else task_preset)
    module_choices = copy.deepcopy(DEFAULT_MODULES)
    module_choices.update({key: preset[key] for key in DEFAULT_MODULES if key in preset})
    module_choices.update(modules or {})
    analysis = dict(DEFAULT_ANALYSIS, annpra_level=preset['annpra_level'], annpra_method=preset['annpra_method'])
    analysis.update(module_analysis or {})
    if nmr_methods is not None and not isinstance(nmr_methods, list):
        raise ValueError('nmr_methods must be a list of NMR method IDs')
    methods = preset['methods'] if nmr_methods is None else list(nmr_methods)
    if module_choices['base'] == 'conformers':
        if nmr_methods:
            raise ValueError('Conformers base needs an empty NMR method list')
        methods = []
        module_choices['spectra'] = False
    result = dict(modules=module_choices, module_analysis=analysis, methods=methods)
    if task_preset is not None or nmr_methods is not None:
        result['task_preset'] = task_preset or 'custom'
    return result

PRE_GFN2_CLUSTER = {'Edis': 0.5, 'Gdis': 0.5, 'T': 300, 'Eout': 100}
BUDGET_PROFILES = {
    'ultra_rigid': {'max_conformers': 6, 'gfn2_energy_window_kcal': 4.0},
    'rigid': {'max_conformers': 10, 'gfn2_energy_window_kcal': 5.0},
    'flexible': {'max_conformers': 15, 'gfn2_energy_window_kcal': 5.0},
    'very_flexible': {'max_conformers': 25, 'gfn2_energy_window_kcal': 6.0},
}
NMR_PROFILES={
    'legacy_pcm_g09':('IEFPCM','G09Defaults','IEFPCM + G09Defaults'),
    'pcm_g16':('IEFPCM','G16','PCM/IEFPCM + G16默认值（版本差异对照）'),
    'smd_g16':('SMD','G16','SMD + G16默认值（探索对照）'),
}
# Edis: Hartree energies are read by isostat; its -Edis option uses kcal/mol.
# Gdis: RMSD/Angstrom. T: isostat population display temperature, not Shermo T.
CLUSTERS={
    'coarse':{
        'GFN1':{'Edis':.5,'Gdis':.5,'T':300,'Nout':100,'Eout':100},
        'GFN2':{'Edis':.3,'Gdis':.2,'T':300,'Nout':100,'Eout':100},
        'DFT':{'Edis':.3,'Gdis':.2,'T':300,'Nout':100,'Eout':100},
    },
    'fine':{
        'GFN1':{'Edis':.2,'Gdis':.2,'T':350,'Nout':100,'Eout':100},
        'GFN2':{'Edis':.2,'Gdis':.1,'T':350,'Nout':100,'Eout':100},
        'DFT':{'Edis':.2,'Gdis':.1,'T':350,'Nout':100,'Eout':100},
    },
}
# Explicit mixed preset: relax only GFN deduplication, preserving DFT settings,
# isostat display temperature, energy window, output count and thermochemistry.
CLUSTERS['gfn_coarse']=copy.deepcopy(CLUSTERS['fine'])
CLUSTERS['gfn_coarse']['GFN1'].update(Edis=.5,Gdis=.5)
CLUSTERS['gfn_coarse']['GFN2'].update(Edis=.3,Gdis=.2)


def coupling_mode(cfg):
    return cfg.get('coupling_mode', 'legacy_dj' if cfg.get('method_layout') is None else 'bally_du4')


def method_map(cfg):
    if cfg.get('method_layout')==LAYOUT:
        methods = {'01':('B3LYP','6-31G(d)','dp4plus'),
                '02':('mPW1PW91','6-311+G(d,p)','dp4plus'),
                '03':('wB97XD','6-31G(d)','sts')}
        methods['04'] = ('mPW1PW91','6-31G(d)','dp4plus')
        return methods
    if cfg.get('method_layout') is not None:raise ValueError('未知方法编号版本')
    return {'01':('B3LYP','6-31G(d)','dp4plus'),
            '02':('wB97XD','6-31G(d)','sts'),
            '03':('mPW1PW91','6-311+G(d,p)','dp4plus'),
            '04':('mPW1PW91','6-31G(d)','dp4plus')}


def template_method(method,cfg):
    # Resources in this release use v4 order. Missing layout means historic v2/v3.
    method_map(cfg)
    return method if cfg.get('method_layout')==LAYOUT else {'01':'01','02':'03','03':'02','04':'04'}[method]


def conformer_risk_warnings(cfg, config_dir):
    """Flag flexible structures with multiple OH/NH donors in polar solvents."""
    from pathlib import Path
    from solvent_options import POLAR_HBOND_SOLVENTS, canonical_solvent

    solvent = canonical_solvent(cfg.get('solvent', 'chloroform'))
    gas_phase = cfg.get('opt_solvation', 'none') == 'none'
    cap = cfg.get('max_conformers', 0)
    low_cap = 0 < cap < 25 and cfg.get('hbond_profile') != 'polyol'  # Energy-only selection risk.
    if solvent not in POLAR_HBOND_SOLVENTS or not (gas_phase or low_cap):
        return []

    try:
        from rdkit import Chem
        from rdkit.Chem import Lipinski, rdMolDescriptors
    except ImportError:
        return []
    from nmr_assignment import read_rdkit_mol

    flexible_profile = cfg.get('budget_profile') in ('flexible', 'very_flexible')
    affected = []
    for candidate in cfg.get('candidates', ()):
        try:
            mol = read_rdkit_mol(Path(config_dir) / candidate['input'])
            if mol is None:
                continue
            mol = Chem.RemoveHs(mol)
            donors = sum(mol.GetAtomWithIdx(i).GetAtomicNum() in (7, 8)
                         for (i,) in mol.GetSubstructMatches(Lipinski.HDonorSmarts))
            if donors >= 2 and (flexible_profile or rdMolDescriptors.CalcNumRotatableBonds(mol)):
                affected.append(candidate['id'])
        except (OSError, ValueError, RuntimeError):
            continue  # Structure validation is handled by the main workflow.
    if not affected:
        return []

    risks = []
    if gas_phase:
        risks.append('气相优化可能过度稳定分子内氢键，使柔性构象塌缩')
    if low_cap:
        risks.append(f'max_conformers={cap} 可能过早截断低能构象')
    opt_hint = ('使用 ORCA 并设 opt_solvation=cpcm' if cfg.get('opt_engine', 'gaussian') == 'gaussian'
                else '使用 opt_solvation=cpcm')
    return [f'柔性多氢键给体提示（{solvent}，候选 {", ".join(affected)}）'
            f'：{"；".join(risks)}。建议{opt_hint}，'
            '可启用多氢键分层选帧；采用纯能量排序时可检查更宽预算的敏感性。']


def apply_choices(cfg,nmr_profile='legacy_pcm_g09',clustering_profile='coarse'):
    if nmr_profile not in NMR_PROFILES:raise ValueError('未知NMR方案：'+nmr_profile)
    if clustering_profile not in CLUSTERS:raise ValueError('未知聚类档位：'+clustering_profile)
    cfg['protocol']='Auto_ConfoNMR_V4.5'
    from solvent_options import canonical_solvent, orca_model, sts_parameter_key, STS_SOLVENTS
    cfg['solvent']=canonical_solvent(cfg.get('solvent','chloroform'))
    cfg['method_layout']=LAYOUT
    cfg['nmr_profile']=nmr_profile
    model,defaults,_=NMR_PROFILES[nmr_profile]
    cfg['nmr_settings']={'solvent_model':model,'gaussian_defaults':defaults}
    cfg['clustering_profile']=clustering_profile
    cfg['clustering']=copy.deepcopy(CLUSTERS[clustering_profile])
    opt_engine=cfg.get('opt_engine','gaussian')
    orca_names={'orca_b97_3c':'ORCA B97-3c','orca_r2scan_svp':'ORCA r2SCAN/def2-SVP-D4','orca_r2scan3c':'ORCA r2SCAN-3c'}
    if opt_engine in orca_names:
        opt_note='Geometry uses {} ({})'.format(orca_names[opt_engine],'CPCM '+cfg['solvent'] if cfg.get('opt_solvation','none')=='cpcm' else 'gas phase')+'; not original DP4+ B3LYP/6-31G(d) or STS B3LYP-D3BJ/TZVP'
    else:
        opt_note='Geometry uses gas B3LYP-D3BJ/6-31G(d); not original DP4+ B3LYP/6-31G(d) or STS solvent B3LYP-D3BJ/TZVP'
    common=[opt_note,
            'Weights use gas ORCA energies + Shermo quasi-RRHO; DP4+ originally uses corresponding NMR single-point energies at 298 K; STS uses solvent B3LYP-D3BJ/TZVP Gibbs energies',
            'Fixed DFT budget and sampling protocol limit conformer coverage']
    thermal = frequency_solvation_label(cfg)
    if orca_model(cfg)=='CPCM':
        common[1]=f'Weights use ORCA CPCM {cfg["solvent"]} single-point energies + Shermo thermal corrections from {thermal} frequencies; original DP4+/STS weighting protocols differ'
    elif thermal != 'gas-phase':
        common[1]=f'Weights use gas ORCA single-point energies + Shermo thermal corrections from {thermal} frequencies; original DP4+/STS weighting protocols differ'
    sts_key=sts_parameter_key(cfg['solvent'])
    dp4_diff=list(common)
    sts_diff=list(common)
    if cfg['solvent']!='chloroform':
        dp4_diff.append('NMR solvent is '+cfg['solvent']+'; DP4+ calibration solvent conditions were not recalibrated: exploratory comparison only')
        if cfg['solvent'] in STS_SOLVENTS:
            sts_diff.append('STS uses matched '+sts_key+' calibration table (calibration solvent matched; geometry/weighting protocol differs)')
        else:
            sts_diff.append('NMR solvent is '+cfg['solvent']+'; STS calibration solvent conditions were not recalibrated (STS retains CDCl3 parameters): exploratory comparison only')
    if model=='SMD':
        dp4_diff.append('NMR uses SMD '+cfg['solvent']+'; calibration tables require PCM/IEFPCM')
        sts_diff.append('NMR uses SMD '+cfg['solvent']+'; calibration tables require PCM/IEFPCM')
    if defaults=='G16':
        dp4_diff.append('Gaussian 16 defaults differ from Gaussian 09 reference calculations')
        sts_diff.append('Gaussian 16 defaults differ from Gaussian 09 reference calculations')
    from module_options import options
    modules = options(cfg)
    if modules['base'] == 'conformers':
        cfg['methods'] = []
    elif 'methods' not in cfg:
        cfg['methods'] = list(DEFAULT_NMR_METHODS)
    if (not modules['ann_pra'] and 'task_preset' not in cfg and
            any(branch['method'] == '04' for branch in cfg.get('postprocessing', []))):
        cfg['methods'] = [mid for mid in cfg['methods'] if mid != '04']
    cfg['postprocessing']=[
        {'kind':kind,'method':mid,'parameter_key':functional+'|PCM|'+basis if kind=='dp4plus' else sts_key,
         'allow_exploratory':True,'differences':list(sts_diff if kind=='sts' else dp4_diff)}
        for mid,(functional,basis,kind) in method_map(cfg).items() if mid != '04' and mid in cfg['methods']]
    if modules['ann_pra'] and modules['base'] == 'nmr':
        add_ann_pra_branch(cfg)
    return cfg


FOURTH_SET = {'kind':'dp4plus','method':'04',
              'parameter_key':'mPW1PW91|Gas Phase|6-31G(d)','allow_exploratory':True,
              'differences':['Gas-phase GIAO mPW1PW91/6-31G(d) at the ANN-PRA training level; '
                             'the geometry still differs from the MM/AM1/HF/3-21G training sets']}


def frequency_solvation_label(cfg):
    from solvent_options import canonical_solvent
    if cfg.get('opt_solvation', 'none') == 'cpcm':
        return 'CPCM '+canonical_solvent(cfg.get('solvent', 'chloroform'))
    return 'gas-phase'


def add_ann_pra_branch(cfg):
    """One switch: ANN-PRA, its fourth NMR set and the extra DP4+ branch."""
    if 'methods' in cfg and FOURTH_SET['method'] not in cfg['methods']:
        cfg['methods']=list(cfg['methods'])+[FOURTH_SET['method']]
    if not any(branch['method']==FOURTH_SET['method'] for branch in cfg['postprocessing']):
        cfg['postprocessing'].append(copy.deepcopy(FOURTH_SET))
    from solvent_options import metadata
    weighting=metadata(cfg)
    if weighting['model']=='CPCM':
        note=(f'Shared conformer weights use ORCA CPCM {weighting["solvent"]} energies with Shermo '
              f'thermal corrections from {frequency_solvation_label(cfg)} frequencies; method 04 shielding stays gas phase')
        branch=next(b for b in cfg['postprocessing'] if b['method']=='04')
        # Reconcile the note when an unstarted project changes solvent.
        branch['differences']=[s for s in branch['differences'] if not s.startswith('Shared conformer weights use ORCA CPCM ')]+[note]
    return cfg


def nmr_text(text,cfg):
    settings=cfg.get('nmr_settings')
    if settings is None:
        # Historical config semantics stay SMD/G16 even though v4 base templates
        # now visibly contain the repaired default. Already historic text is exact.
        if re.search(r'(?i)\bscrf\s*=?\s*\(smd\b',text) and not re.search(r'(?i)\bg09defaults\b',text):return text
        settings={'solvent_model':'SMD','gaussian_defaults':'G16'}
    model=settings['solvent_model'];defaults=settings['gaussian_defaults']
    if model not in ('IEFPCM','SMD') or defaults not in ('G09Defaults','G16'):
        raise ValueError('不支持的NMR溶剂模型/兼容设置')
    pattern=r'(?i)\bscrf\s*=?\s*\([^\n)]*\)'
    if len(re.findall(pattern,text))!=1:raise ValueError('NMR模板应只有一个SCRF配置')
    from solvent_options import gaussian_solvent
    text=re.sub(pattern,'SCRF=('+model+',Solvent='+gaussian_solvent(cfg)+')',text)
    text=re.sub(r'(?i)\s+g09defaults\b','',text)
    if defaults=='G09Defaults':
        text=re.sub(r'(?m)^(#[^\n]*)$',r'\1 G09Defaults',text)
    return text


def cluster_options(cfg,stage):
    c=cfg['clustering']
    if stage in c:
        values=c[stage]
        return [part for key in ('Edis','Gdis','T','Nout','Eout') for part in ('-'+key,values[key])]
    # Preserve historic callers exactly; their frozen projects used T350.
    return ['-Edis',c['Edis'],'-Gdis',c['GFN1_Gdis'] if stage=='GFN1' else c['Gdis'],'-T',350]


def validate_choices(cfg):
    method_map(cfg)
    if cfg.get('method_layout')==LAYOUT and not {'nmr_settings','nmr_profile','clustering_profile'} <= set(cfg):
        raise ValueError('v4缺少显式NMR或聚类方案，拒绝回退到历史默认值')
    if 'nmr_settings' in cfg:
        profile=cfg.get('nmr_profile')
        if profile not in NMR_PROFILES:raise ValueError('未知NMR方案')
        model,defaults,_=NMR_PROFILES[profile]
        if cfg['nmr_settings']!={'solvent_model':model,'gaussian_defaults':defaults}:
            raise ValueError('NMR方案与记录的实际参数不一致')
    c=cfg['clustering']
    if set(c)=={'GFN1','GFN2','DFT'}:
        for stage in c:
            v=c[stage]
            if set(v)!={'Edis','Gdis','T','Nout','Eout'}:raise ValueError('聚类字段遗漏')
            if not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) and x>0 for x in v.values()):
                raise ValueError('聚类阈值必须为有限正数')
            if not isinstance(v['Nout'],int):raise ValueError('Nout必须为整数')
        name=cfg.get('clustering_profile')
        if name not in CLUSTERS or c!=CLUSTERS[name]:raise ValueError('聚类档位与实际阈值不一致')
    elif not all(isinstance(v,(int,float)) and math.isfinite(v) and v>0 for v in c.values()):
        raise ValueError('旧聚类阈值无效')


def overview(cfg, warnings=()):
    modern = cfg.get('method_layout') == LAYOUT
    lines=['# 本项目计算方案','', '编号版本：'+('V4.2 / '+LAYOUT if modern else '历史 v2/v3 编号'),
           '后处理标定档：'+cfg.get('calibration', 'official'),
           'NMR方案：'+NMR_PROFILES.get(cfg.get('nmr_profile'),('','','历史SMD方案'))[2],
           '聚类档位：'+cfg.get('clustering_profile','历史固定阈值'),'',
           '|编号|NMR泛函/基组|后处理|','|---|---|---|']
    task = resolve_task_preset(cfg)
    for mid in task['methods']:
        f,b,k = method_map(cfg)[mid]
        lines.append('|{}|{}/{}|{}|'.format(mid,f,b,'DP4+' if k=='dp4plus' else 'STS（仅13C）'))
    lines+=['','## 聚类参数','', '|阶段|Edis/kcal mol-1|Gdis/Å|isostat T/K|Nout|Eout/kcal mol-1|','|---|---:|---:|---:|---:|---:|']
    if modern:
        pre = PRE_GFN2_CLUSTER
        limit = cfg.get('sampling_gfn2_max_frames')
        limit = 200 if limit is None else limit
        lines.append('|GFN-FF 超帧粗聚类|{}|{}|{}|{}|{}|'.format(
            pre['Edis'], pre['Gdis'], pre['T'], limit if limit else '关闭', pre['Eout']))
    for stage,v in cfg['clustering'].items():
        if modern and stage == 'GFN1':
            continue  # Kept in the saved format for older fixed workflows.
        if isinstance(v,dict):lines.append('|{}|{}|{}|{}|{}|{}|'.format(stage,v['Edis'],v['Gdis'],v['T'],v['Nout'],v['Eout']))
    lines+=['','isostat的T只影响该工具布居显示；最终混合比例使用Shermo温度{} K。'.format(cfg['shermo']['T']),
            '采样引擎：{}；采样溶剂化：{}；自动分档：{}；GFN2精修上限：{}；自动回退：{}；OpenConf轻量并池：{}（max_out={}）。'.format(
                cfg.get('sampling_engine', 'crest_gff_gfn2'),
                cfg.get('sampling_solvation', 'alpb'),
                cfg.get('sampling_tier', 'auto'),
                cfg.get('sampling_gfn2_max_frames', 200),
                bool(cfg.get('sampling_auto_fallback', True)),
                bool((cfg.get('openconf') or {}).get('enabled', True)),
                (cfg.get('openconf') or {}).get('max_out', 50)),
            '优化/频率引擎：{}（优化溶剂：{}）；构象预算档位：{}，最大构象数 {}，GFN2 窗口 {} kcal/mol；SP先于Freq：{}（窗口 {} kcal/mol）；NMR最低占比/ΔG窗：{}/{}；累计布居{}仅针对完成集合。'.format(
                cfg.get('opt_engine', 'gaussian'), cfg.get('opt_solvation', 'none'),
                cfg.get('budget_profile', 'custom'), cfg['max_conformers'],
                cfg.get('gfn2_energy_window_kcal', '不限'),
                bool(cfg.get('sp_before_freq', False)), cfg.get('sp_freq_window_kcal', '不限'),
                cfg.get('nmr_min_weight', '不限'), cfg.get('nmr_energy_window_kcal', '不限'),
                cfg['population_coverage']),
            '耦合模式为 {}。'.format(coupling_mode(cfg)),
            'DP4+/STS 输出注明自定义方案及校准差异。']
    if cfg['postprocessing']:
        lines += ['- '+difference for difference in cfg['postprocessing'][0]['differences']]
    from solvent_options import metadata, canonical_solvent
    solvation=metadata(cfg)
    lines+=['','共用溶剂：'+canonical_solvent(cfg.get('solvent','chloroform'))+'（用于NMR 01–03）；方法04始终气相。',
            'ORCA单点：'+solvation['model']+(' / '+solvation['solvent'] if solvation['solvent'] else '')+'；泛函和基组保持wB97M-V/def2-TZVP。']
    if warnings:
        lines += ['', '## 构象风险提示', '', *('- '+warning for warning in warnings)]
    from module_options import options,analysis
    m,a=options(cfg),analysis(cfg)
    j_note = ('J 模块用独立的 Bally–Rablen 与 DU4 FC 输入。一般 H–H 使用 Bally–Rablen，'
              '同碳 CH₂ 使用 DU4 类别标度。' if coupling_mode(cfg) == 'bally_du4' else
              '历史 J 模块另算气相 B3LYP/6-31G(d,p) FC 与 GIAO 屏蔽，按原快照处理。')
    lines+=['','## 模块选择','',
            '任务预设：'+cfg.get('task_preset',infer_task_preset(cfg))+'；NMR 方法：'+(', '.join(task['methods']) or '无')+'。',
            '基础模式：'+m['base']+'；构象布居：'+m['conformer_weight']+'；导出前 '+str(a['top_n'])+' 个构象。',
            '耦合模块：'+str(m['coupling'])+'；ECD模块：'+str(m['ecd'])+'。',
            '快速GFN2档使用GFN2电子能估算构象布居。',
            j_note,
            'ECD：'+('ORCA 7' if m.get('ecd_engine','orca')=='orca' else 'Gaussian')+' SMD '+m['ecd_solvent']+'，'+str(m['ecd_states'])+'态；方法 '+','.join(m['ecd_methods'])+'。',
            'ECD方法编号与NMR编号属于不同表：01 PBE0/TZVP；02 CAM-B3LYP/6-311G*；03 B3LYP/6-311G*。',
            'ECD使用独立的溶剂设置，以及共用优化几何和Shermo布居。']
    lines+=['ANN-PRA：'+str(m['ann_pra'])+'；方法编号 '+task['annpra_method']+'，级别 '+a['annpra_level']
            +'（training=用第4套核磁的屏蔽、与网络训练级别一致；nmr=沿用该分支、属外推），权重文件 '
            +a['annpra_network']+'，严格模式 '+str(a['annpra_requires_network'])+'。',
            '第4套核磁：随 ann_pra 一起开关，不单独配置；气相 GIAO mPW1PW91/6-31G(d) 单点（模板 resources/09_annpra_nmr.gjf），'
            +'登记为方法 04 并作为一组 DP4+ 分支参与比较；TMS 参考取所选标定档的 mPW1PW91|Gas Phase|6-31G(d) 条目。',
            'DP5：'+('启用，比较后复用方法 02 自动评分' if m['dp5'] else '未启用')+'。',
            '模拟谱：'+str(m['spectra'])+'（默认开，每个计算级别各一套图）；分支 '+a['spectrum_method']+'，'+str(a['spectrum_field_mhz'])+' MHz，线宽 '+str(a['spectrum_linewidth_hz'])+' Hz，忽略 <'+str(a['spectrum_j_cutoff_hz'])+' Hz 的耦合。STS 分支只有¹³C、且需归属表分类。',
            '外部谱迹线：'+('、'.join(x for x in a['anmr_files'].split(',') if x) or '未设置')
            +'（读 anmr -plain 写出的两列采样谱，抽峰后与本流程迹线同轴叠加；外部级别不校验）。',
            'ANN-PRA 和模拟谱用于 base=nmr。ANN-PRA 的2013版权重已随包内置（resources/annpra_13_{mm,am1,hf}_18.json），可换自备网络；缺权重时只导出描述符与残差门控。']
    return '\n'.join(lines)+'\n'
