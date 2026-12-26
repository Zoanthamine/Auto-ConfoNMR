"""Explicit V2 module choices. Old configurations retain the V1 calculation path."""
import copy
import math
from pathlib import Path
import re

DEFAULT_MODULES = {'base':'nmr', 'conformer_weight':'free_energy', 'coupling':False, 'ecd':False,
                   'ann_pra':False, 'spectra':True, 'noe':True, 'dp5':False,
                   'ecd_engine':'orca', 'ecd_methods':['01','02'], 'ecd_states':50, 'ecd_solvent':'methanol'}
DEFAULT_ANALYSIS = {'top_n':6, 'coupling_allow_exploratory':False,
                    'annpra_method':'02', 'annpra_level':'training',
                    'annpra_network':'annpra_13_hf_18.json',
                    'annpra_standards':'annpra_standards.json', 'annpra_requires_network':False,
                    'annpra_reference_source':'auto',
                    'spectrum_method':'all', 'spectrum_field_mhz':600.0,
                    'spectrum_linewidth_hz':1.0, 'spectrum_j_cutoff_hz':0.3,
                    'anmr_files':'', 'anmr_peak_threshold':0.05,
                    'anmr_peak_separation_ppm':0.0,
                    'j_experiment':'experiment_j.csv', 'j_assignments':'assignments_j.csv',
                    'noe_experiment':'experiment_noe.csv', 'noe_assignments':'assignments_noe.csv',
                    'noe_top_pairs':20,
                    'ecd_experiment':'experiment_ecd.csv', 'ecd_fwhm_ev':0.35,
                    'ecd_gauge':'velocity', 'ecd_energy_scale':1.0, 'ecd_shift_nm':0.0,
                    'ecd_min_nm':190.0, 'ecd_max_nm':400.0, 'ecd_step_nm':1.0,
                    'ecd_normalize':True}

EVIDENCE_FILES = {'j': ('j_experiment', 'j_assignments'), 'ecd': ('ecd_experiment',),
                  'noe': ('noe_experiment', 'noe_assignments')}


def sample_evidence_option(key):
    return key in ('shared_j_experiment', 'shared_ecd_experiment', 'shared_noe_experiment') or bool(re.fullmatch(
        r'(?:j_experiment|j_assignments|ecd_experiment|noe_experiment|noe_assignments)_[a-z0-9][a-z0-9_-]*', key))


def experimental_evidence(cfg, config_dir, kind, override=None):
    """Resolved experiment paths and status. An explicit empty pairing never falls back."""
    if override is not None:
        return override
    settings = analysis(cfg)
    files = {key: Path(config_dir)/settings[key] for key in EVIDENCE_FILES[kind] if settings[key]}
    paired = len(files) == len(EVIDENCE_FILES[kind]) and all(path.is_file() for path in files.values())
    return {'status': 'paired_experiment' if paired else 'theory_only', 'files': files if paired else {}}


def options(cfg):
    result=copy.deepcopy(DEFAULT_MODULES)
    result.update(cfg.get('modules',{}))
    # Simulated spectra are on by default and only meaningful for an NMR run;
    # a conformers-only project never computes shifts, so the plot is switched
    # off here instead of failing the configuration.
    if result.get('base')!='nmr':
        result['spectra']=False
    return result


def analysis(cfg):
    result=copy.deepcopy(DEFAULT_ANALYSIS)
    result.update(cfg.get('module_analysis',{}))
    return result


def spectrum_methods(value, enabled):
    """Branches a spectrum should be drawn for: 'all', one id, or a subset."""
    from nmrflow import require
    text = str(value if value is not None else 'all').strip()
    if text.lower() == 'all':
        return list(enabled)
    chosen = [item.strip() for item in text.split(',') if item.strip()]
    require(bool(chosen), 'Spectrum method list is empty')
    for item in chosen:
        require(item in enabled, 'Spectrum method is not an enabled NMR method: '+item)
    return chosen


def validate(cfg):
    from nmrflow import require
    from protocol_options import DEFAULT_NMR_METHODS, LAYOUT, resolve_task_preset
    m,a=options(cfg),analysis(cfg)
    resolve_task_preset(cfg)
    require(set(m)==set(DEFAULT_MODULES) and set(a)==set(DEFAULT_ANALYSIS),'Unknown V2 module setting')
    require(m['base'] in ('nmr','conformers'),'Base must be nmr or conformers')
    require(m['conformer_weight'] in ('gfn2_energy','free_energy'),'Unknown conformer population model')
    require(all(isinstance(m[k],bool) for k in ('coupling','ecd','ann_pra','spectra','noe','dp5')),
            'Module switches must be boolean')
    require(not (m['ann_pra'] or m['spectra']) or m['base']=='nmr',
            'ANN-PRA and simulated spectra need the nmr base')
    enabled = cfg.get('methods', list(DEFAULT_NMR_METHODS) if m['base'] == 'nmr' else [])
    from orca7 import SHIELD
    allowed = set(SHIELD)
    require(not (m['ann_pra'] or m['dp5']), 'ANN-PRA and DP5 lack matching ORCA7 profiles')
    require(not m['ecd'] or m.get('ecd_engine')=='orca','V5 requires ORCA for ECD')
    require(isinstance(enabled, list) and all(isinstance(mid, str) and mid in allowed for mid in enabled)
            and (enabled or m['base'] == 'conformers'),
            'Unknown method or empty NMR method list (use NMR_fast, NMR_acc or NMR_ctrl)')
    if m['dp5']:
        require(m['base'] == 'nmr' and '02' in enabled, 'DP5 需要核磁底座和方法 02')
        require(cfg.get('method_layout') == LAYOUT, 'DP5 需要 V4 方法 02（mPW1PW91）')
    require(len(set(enabled)) == len(enabled), 'Duplicate NMR method')
    require('task_preset' not in cfg or m['base'] == 'nmr' or not enabled,
            'Conformers base needs an empty NMR method list')
    # ANN-PRA is one switch: the gas-phase fourth NMR set travels with it and that
    # set is also a DP4+ branch, so a configuration with ann_pra but no method 04
    # branch is inconsistent rather than quietly missing data.
    if m['ann_pra']:
        require('04' in enabled,
                'ann_pra computes the fourth NMR set (method 04); cfg[methods] does not list it')
        require(any(branch['method']=='04' and branch['kind']=='dp4plus'
                    for branch in cfg['postprocessing']),
                'ann_pra adds a fourth DP4+ branch on method 04; job.json has no such branch')
    # annpra_level is inert while ann_pra is off; 'training' is the default because
    # the fourth set is computed whenever the switch is on.
    require(m['conformer_weight']=='free_energy' or (m['base']=='conformers' and not m['coupling'] and not m['ecd']),
            'GFN2 electronic-energy mode is only for standalone conformers')
    from solvent_options import canonical_solvent
    try:
        ecd_solv = canonical_solvent(m['ecd_solvent'])
    except ValueError:
        ecd_solv = None
    require(ecd_solv in ('methanol','chloroform','acetonitrile','water','dmso'), 'Unsupported explicit ECD solvent')
    require(m.get('ecd_engine','orca') in ('orca','gaussian'), 'Invalid ECD engine')
    require(m['ecd_methods'] and set(m['ecd_methods']) <= {'01','02','03'} and len(set(m['ecd_methods']))==len(m['ecd_methods']), 'Invalid ECD methods')
    require(isinstance(m['ecd_states'],int) and not isinstance(m['ecd_states'],bool) and m['ecd_states']>0,'Invalid ECD state count')
    require(not m['ecd'] or cfg['multiplicity']==1,'This ECD module currently supports closed-shell singlet TDDFT only')
    require(isinstance(a['top_n'],int) and not isinstance(a['top_n'],bool) and a['top_n']>0,'Export count must be a positive integer')
    for name in EVIDENCE_FILES['noe']:
        value = a[name]
        require(isinstance(value, str) and value.strip() and not any(c in value for c in '\r\n\0'),
                'Invalid NOE filename: '+name)
    require(type(a['noe_top_pairs']) is int and a['noe_top_pairs'] > 0,
            'noe_top_pairs must be a positive integer')
    require(isinstance(a['coupling_allow_exploratory'],bool) and isinstance(a['ecd_normalize'],bool),'Invalid analysis switch')
    require(a['ecd_gauge'] in ('length','velocity'),'Invalid ECD rotatory-strength gauge')
    require(a['annpra_method'] in ('01', '02', '03', '04'), 'Unknown ANN-PRA method')
    if m['ann_pra'] and a['annpra_level'] == 'nmr':
        require(a['annpra_method'] in enabled,'ANN-PRA method must be one of the enabled NMR methods')
    require(a['annpra_reference_source'] in ('auto', 'network', 'standards'),
            'ANN-PRA reference source must be auto, network or standards')
    require(isinstance(a['annpra_network'],str) and a['annpra_network'].strip()==a['annpra_network']
            and a['annpra_network'] and '\n' not in a['annpra_network'],'Invalid ANN-PRA network filename')
    for name in ('annpra_network', 'annpra_standards'):
        require(isinstance(a[name],str) and a[name].strip()==a[name] and a[name]
                and '\n' not in a[name],'Invalid ANN-PRA file name')
    require(isinstance(a['annpra_requires_network'],bool),'Invalid ANN-PRA strictness switch')
    require(a['annpra_level'] in ('nmr','training'),'ANN-PRA level must be nmr or training')
    if m['base'] == 'nmr' and m['spectra']:
        spectrum_methods(a['spectrum_method'], enabled)
    require(all(math.isfinite(a[k]) and a[k]>0 for k in ('spectrum_field_mhz','spectrum_linewidth_hz'))
            and math.isfinite(a['spectrum_j_cutoff_hz']) and a['spectrum_j_cutoff_hz']>=0,
            'Invalid spectrum field/linewidth/J cutoff')
    require(isinstance(a['anmr_files'],str),'ANMR trace list must be a comma separated string')
    require(all('\n' not in name for name in a['anmr_files'].split(',')),'Invalid ANMR trace file name')
    require(math.isfinite(a['anmr_peak_threshold']) and 0.0<a['anmr_peak_threshold']<=1.0,
            'ANMR peak threshold must be inside (0, 1]')
    require(math.isfinite(a['anmr_peak_separation_ppm']) and a['anmr_peak_separation_ppm']>=0,
            'ANMR peak separation must be >= 0')
    require(all(math.isfinite(a[k]) for k in ('ecd_fwhm_ev','ecd_energy_scale','ecd_shift_nm','ecd_min_nm','ecd_max_nm','ecd_step_nm')),'Nonfinite ECD plotting value')
    require(a['ecd_fwhm_ev']>0 and a['ecd_energy_scale']>0 and 0<a['ecd_min_nm']<a['ecd_max_nm'] and a['ecd_step_nm']>0,'Invalid ECD plotting range/broadening')
    require((a['ecd_max_nm']-a['ecd_min_nm'])/a['ecd_step_nm']<=100000,'ECD grid is unnecessarily large')


def ecd_orca_text(text,cfg,geom=None):
    import re
    from solvent_options import canonical_solvent
    m=options(cfg)
    sname=canonical_solvent(m['ecd_solvent'])
    for key,value in [('tda','false'),('smd','true'),('smdsolvent',r'"[^"]+"'),('nroots',r'\d+')]:
        rows=re.findall(r'(?im)^[ \t]*'+key+r'[ \t]+([^\r\n]+)',text)
        if len(rows)!=1 or not re.fullmatch(value,rows[0].strip(),re.I):
            raise ValueError('Invalid ORCA ECD template: '+key)
    out=re.sub(r'smdsolvent\s+"[^"]+"', 'smdsolvent "'+sname+'"', text, flags=re.I)
    out=re.sub(r'\bnroots\s+\d+', 'nroots '+str(m['ecd_states']), out, flags=re.I)
    out=re.sub(r'%pal\s+nprocs\s+\d+\s+end', '%pal nprocs '+str(cfg['cores'])+' end', out, flags=re.I)
    out=re.sub(r'%maxcore\s+\d+', '%maxcore '+str(cfg.get('orca_maxcore_mb', 3000)), out, flags=re.I)
    out=re.sub(r'\*\s+xyz\s+-?\d+\s+\d+', '* xyz {} {}'.format(cfg['charge'], cfg['multiplicity']), out, flags=re.I)
    if geom is not None:
        coords='\n'.join(f'{sym:<2s} {x:14.8f} {y:14.8f} {z:14.8f}' for sym,x,y,z in geom)
        out=out.replace('[GEOMETRY]', coords)
    return out


def ecd_text(text,cfg):
    import re
    from solvent_options import canonical_solvent
    m=options(cfg)
    sname=canonical_solvent(m['ecd_solvent'])
    gaussian_name='DMSO' if sname=='dmso' else sname
    return re.sub(r'nstates=\d+', 'nstates='+str(m['ecd_states']),
                  re.sub(r'solvent=[^\s,)]+', 'solvent='+gaussian_name,text,flags=re.I),flags=re.I)


def settings_text(cfg):
    m,a=options(cfg),analysis(cfg)
    from protocol_options import infer_task_preset, resolve_task_preset
    task = resolve_task_preset(cfg)
    return '''
[模块]
# 有具体明细时按下列开关和方法执行，任务预设按实际组合识别。
task_preset = {task_preset}
nmr_methods = {nmr_methods}
# nmr=选定核磁分支；conformers=构象底座。J/ECD可附加到精修模式。
base = {base}
# free_energy=DFT优化/频率+ORCA+Shermo；gfn2_energy=快速GFN2电子能估算。
# 快速档只用于单独构象，不能与J或ECD混用。
conformer_weight = {conformer_weight}
coupling = {coupling}
ecd = {ecd}
# ANN-PRA 与 DP5 保留旧配置字段，V5 暂无匹配标定，须保持关闭。
ann_pra = {ann_pra}
# V5 默认以 STX150 和 STS C 并列报告。
dp5 = {dp5}
# 模拟核磁谱图：纯Python输出SVG与峰表，不需要matplotlib。
spectra = {spectra}
# NOE 距离使用已有构象和权重，无需新增量化计算。
noe = {noe}
# ECD独立于核磁溶剂设置。默认 M01 CAM-B3LYP 与 M02 PBE0，ma-def2-TZVP，SMD 甲醇，全 TDDFT 50 态。
ecd_engine = {ecd_engine}
ecd_methods = {ecd_methods}
ecd_states = {ecd_states}
ecd_solvent = {ecd_solvent}

[模块后处理]
# 默认导出权重最高的6个构象。只影响导出，不会追加DFT计算。
top_n = {top_n}
# ANN-PRA：参与质检的NMR分支与网络权重文件名（相对配置目录）。
# 作者训练权重不公开：false=只出输入表+透明残差门控；true=缺权重直接报错（严格模式）。
annpra_method = {annpra_method}
# V5 不执行 ANN-PRA。
annpra_level = {annpra_level}
annpra_network = {annpra_network}
# 可选：MSTD 需要的甲醇/苯参考屏蔽值文件名；缺失时只产 TMS 描述符，绝不编数。
annpra_standards = {annpra_standards}
annpra_reference_source = {annpra_reference_source}
annpra_requires_network = {annpra_requires_network}
# 模拟谱：分支（all=每个计算级别各出一套，或 NMR_fast 或 NMR_acc）、谱仪氢频率MHz、
# 洛伦兹半高全宽Hz、可省略的最小J耦合Hz。
spectrum_method = {spectrum_method}
spectrum_field_mhz = {spectrum_field_mhz}
spectrum_linewidth_hz = {spectrum_linewidth_hz}
spectrum_j_cutoff_hz = {spectrum_j_cutoff_hz}
# 外部ANMR/autohnmr谱：把 anmr -plain 写出的 anmr.dat（两列：ppm,强度）交给本流程同轴作图；
# 逗号分隔、相对配置目录；核素默认按文件名猜（含 13c/carbon 记作13C，否则1H）。
# 文件本身的计算级别不校验，只作"另一条预测"并排显示。
anmr_files = {anmr_files}
# 从外部谱迹线的局部极大值里挑峰的两条门槛：相对强度下限、最小峰间距(ppm)。
anmr_peak_threshold = {anmr_peak_threshold}
anmr_peak_separation_ppm = {anmr_peak_separation_ppm}
# 自定义DFT几何/Shermo布居不匹配dJ原文MMFF校准；默认只输出表。
# 审核后改true，可在有完整C/H/J实验归属时做明确标注的探索比较。
coupling_allow_exploratory = {coupling_allow_exploratory}
j_experiment = {j_experiment}
j_assignments = {j_assignments}
ecd_experiment = {ecd_experiment}
noe_experiment = {noe_experiment}
noe_assignments = {noe_assignments}
noe_top_pairs = {noe_top_pairs}
# 多样品默认按样品名配对。显式共享才使用上述项目级表。
# shared_j_experiment = false
# shared_ecd_experiment = false
# shared_noe_experiment = false
# 可指定 j_experiment_样品名、j_assignments_样品名、ecd_experiment_样品名、
# noe_experiment_样品名、noe_assignments_样品名。
# 高斯展宽半高全宽FWHM，单位eV，不是sigma标准差。
ecd_fwhm_ev = {ecd_fwhm_ev}
ecd_gauge = {ecd_gauge}
# 下列是显式显示修正；默认不校正。修改会保留原始曲线。
ecd_energy_scale = {ecd_energy_scale}
ecd_shift_nm = {ecd_shift_nm}
ecd_min_nm = {ecd_min_nm}
ecd_max_nm = {ecd_max_nm}
ecd_step_nm = {ecd_step_nm}
# false保留Δε物理单位；true额外生成归一化图，纵轴为任意单位。
ecd_normalize = {ecd_normalize}
'''.format(**dict(m,ecd_methods=','.join(m['ecd_methods'])),**a,
           task_preset=cfg.get('task_preset',infer_task_preset(cfg)), nmr_methods=','.join(task['methods']))


def read_settings(parser,cfg):
    if '模块' not in parser:
        return
    if 'annpra_nmr' in parser['模块']:
        raise ValueError('annpra_nmr 已并入 ann_pra：只开 ann_pra 就会算第4套核磁并让 DP4+ 多出一组，'
                         '请删掉 annpra_nmr 这一行')
    module_fields = set(DEFAULT_MODULES)
    analysis_fields = set(DEFAULT_ANALYSIS) - {'annpra_reference_source', 'noe_top_pairs', *EVIDENCE_FILES['noe']}
    configured_analysis = {key for key in parser['模块后处理'] if not sample_evidence_option(key)}
    if (not module_fields - {'noe', 'dp5'} <= set(parser['模块']) <= module_fields | {'task_preset', 'nmr_methods'} or
            not analysis_fields <= configured_analysis <= set(DEFAULT_ANALYSIS)):
        raise ValueError('模块配置字段有遗漏/拼写错误')
    m={k:parser.get('模块',k).strip() for k in DEFAULT_MODULES if k not in ('noe', 'dp5')}
    for k in ('coupling','ecd','ann_pra','spectra'):m[k]=parser.getboolean('模块',k)
    m['noe'] = parser.getboolean('模块', 'noe', fallback=options(cfg)['noe'])
    m['dp5'] = parser.getboolean('模块', 'dp5', fallback=options(cfg)['dp5'])
    if parser.has_option('模块','ecd_engine'):
        m['ecd_engine']=parser.get('模块','ecd_engine').strip().lower()
    m['ecd_methods']=[v.strip() for v in m['ecd_methods'].split(',')]
    m['ecd_states']=parser.getint('模块','ecd_states')
    a={k:parser.get('模块后处理',k).strip() if k in parser['模块后处理'] else default
       for k,default in analysis(cfg).items()}
    for k in ('coupling_allow_exploratory','ecd_normalize','annpra_requires_network'):
        a[k]=parser.getboolean('模块后处理',k)
    a['top_n']=parser.getint('模块后处理','top_n')
    a['noe_top_pairs'] = parser.getint('模块后处理', 'noe_top_pairs', fallback=a['noe_top_pairs'])
    for k in ('ecd_fwhm_ev','ecd_energy_scale','ecd_shift_nm','ecd_min_nm','ecd_max_nm','ecd_step_nm',
              'spectrum_field_mhz','spectrum_linewidth_hz','spectrum_j_cutoff_hz',
              'anmr_peak_threshold','anmr_peak_separation_ppm'):a[k]=parser.getfloat('模块后处理',k)
    a['anmr_files']=','.join(item.strip() for item in a['anmr_files'].split(',') if item.strip())
    from protocol_options import (DEFAULT_NMR_METHODS, LAYOUT, add_ann_pra_branch,
                                  apply_choices, infer_task_preset, resolve_task_preset)
    prior = options(cfg)
    prior_task = resolve_task_preset(cfg)
    if 'task_preset' in parser['模块']:
        cfg['task_preset'] = parser.get('模块','task_preset').strip()
        preset = resolve_task_preset(cfg['task_preset'])
    else:
        preset = None
    methods = cfg.get('methods', list(DEFAULT_NMR_METHODS))
    if 'nmr_methods' in parser['模块']:
        text = parser.get('模块','nmr_methods').strip()
        methods = [mid.strip() for mid in text.split(',')] if text else []
    elif preset is not None:
        methods = preset['methods']
    if m['base'] == 'conformers':
        methods = []
    elif not methods and prior['base'] == 'conformers':
        methods = list(DEFAULT_NMR_METHODS)
    if not m['ann_pra'] and (prior['ann_pra'] or 'nmr_methods' not in parser['模块']):
        methods = [mid for mid in methods if mid != '04']
    cfg.update(modules=m, module_analysis=a, methods=methods)
    if cfg.get('method_layout') == LAYOUT:
        flags = {(b['method'],b['kind']): b['allow_exploratory'] for b in cfg['postprocessing']}
        apply_choices(cfg,cfg['nmr_profile'],cfg['clustering_profile'])
        for branch in cfg['postprocessing']:
            if (branch['method'],branch['kind']) in flags:
                branch['allow_exploratory'] = flags[branch['method'],branch['kind']]
    else:
        cfg['postprocessing'] = [b for b in cfg['postprocessing'] if b['method'] in methods]
        if m['ann_pra']:
            add_ann_pra_branch(cfg)
    validate(cfg)
    keep_custom = cfg.get('task_preset') == 'custom' and prior_task == resolve_task_preset(cfg)
    if ('task_preset' in parser['模块'] or 'nmr_methods' in parser['模块']) and not keep_custom:
        cfg['task_preset'] = infer_task_preset(cfg)
