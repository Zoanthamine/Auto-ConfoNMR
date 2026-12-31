"""Versioned choices for new projects; old projects keep their original identity."""
import copy
import math
import re

import v62_protocol
from science_config import DEFAULT_ANALYSIS, DEFAULT_MODULES

LAYOUT='orca7_v5'
DEFAULT_NMR_METHODS = ('NMR_fast', 'NMR_acc')


def _nmr_preset(methods, *, ann_pra=False, coupling=False, ecd=False, dp5=False):
    preset = dict(base='nmr', conformer_weight='free_energy', methods=methods,
                  ann_pra=ann_pra, coupling=coupling, ecd=ecd, spectra=True, dp5=dp5)
    if ann_pra:
        preset.update(annpra_level='training', annpra_method='04')
    return preset


TASK_PRESETS = {
    'economy_nmr': _nmr_preset(['NMR_fast']),
    'standard_nmr': _nmr_preset(list(DEFAULT_NMR_METHODS)),
    'full_nmr': _nmr_preset(list(DEFAULT_NMR_METHODS), coupling=True),
    'full_evidence': _nmr_preset(list(DEFAULT_NMR_METHODS), coupling=True, ecd=True),
    'conformers_only': dict(base='conformers', conformer_weight='free_energy', methods=[],
                            ann_pra=False, coupling=False, ecd=False, spectra=False, dp5=False),
}


def resolve_task_preset(cfg_or_preset):
    """Return task defaults overlaid by explicit calculation choices, if supplied."""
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
NMR_PROFILES={'orca7':('CPCM','ORCA7','ORCA 7.0.0 CPCM')}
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
    return cfg.get('coupling_mode','JHH_fast')


def method_map(cfg):
    from orca7 import SHIELD
    return {mid:(*spec['route'].split()[:2],'dp4plus') for mid,spec in SHIELD.items()}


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
            if donors >= 2 and (v62_protocol.enabled(cfg) or flexible_profile or rdMolDescriptors.CalcNumRotatableBonds(mol)):
                affected.append(candidate['id'])
        except (OSError, ValueError, RuntimeError):
            continue  # Structure validation is handled by the main workflow.
    if not affected:
        return []

    if v62_protocol.enabled(cfg):
        return [f"极性溶剂 {solvent} 中候选 {', '.join(affected)} 有多个 O–H / N–H 供体，建议建项时添加 --hbond-profile polyol。"]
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


def apply_choices(cfg,nmr_profile='orca7',clustering_profile='coarse'):
    from solvent_options import canonical_solvent
    from orca7 import branches
    if nmr_profile!='orca7':
        raise ValueError('Select orca7 for V5')
    cfg.update(protocol=v62_protocol.PROTOCOL if v62_protocol.enabled(cfg) else 'AutoConfoNMR_V5.0',method_layout=LAYOUT,nmr_profile=nmr_profile,
               solvent=canonical_solvent(cfg.get('solvent','chloroform')),coupling_mode='JHH_fast',
               nmr_settings={'solvent_model':'CPCM','engine':'ORCA 7.0.0'},
               clustering_profile=clustering_profile,clustering=copy.deepcopy(CLUSTERS[clustering_profile]))
    cfg.setdefault('methods',list(DEFAULT_NMR_METHODS))
    cfg['postprocessing']=branches(cfg)
    return cfg


def frequency_solvation_label(cfg):
    from solvent_options import canonical_solvent
    if cfg.get('opt_solvation', 'none') == 'cpcm':
        return 'CPCM '+canonical_solvent(cfg.get('solvent', 'chloroform'))
    return 'gas-phase'


def add_ann_pra_branch(cfg):
    raise ValueError('V5 has no ORCA7 ANN-PRA training profile')


def cluster_options(cfg,stage):
    c=cfg['clustering']
    if stage in c:
        values=c[stage]
        return [part for key in ('Edis','Gdis','T','Nout','Eout') for part in ('-'+key,values[key])]
    # Preserve historic callers exactly; their frozen projects used T350.
    return ['-Edis',c['Edis'],'-Gdis',c['GFN1_Gdis'] if stage=='GFN1' else c['Gdis'],'-T',350]


def validate_choices(cfg):
    from orca7 import REG,branches
    if (cfg.get('method_layout')!=LAYOUT or cfg.get('nmr_profile')!='orca7'
        or cfg.get('nmr_settings')!={'solvent_model':'CPCM','engine':'ORCA 7.0.0'}
        or cfg['solvent'] not in REG['cpcm_solvent_map']):
        raise ValueError('V5 requires ORCA7 CPCM and a registered solvent')
    if [dict(b,allow_exploratory=True) for b in cfg['postprocessing']]!=branches(cfg):
        raise ValueError('V5 branch/profile mismatch')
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
    from task_requirements import quick_conformers
    if cfg.get('modules', {}).get('base') == 'conformers' and quick_conformers(cfg['modules']):
        lines = [
            '# AutoConfoNMR V5.0 · 构象快筛', '',
            f"{cfg['cores']} 核 · {cfg['memory_gb']} GiB · {cfg['shermo']['T']} K",
            f"采样 {cfg['sampling_engine']} · {cfg['sampling_solvation']} · {cfg['solvent']}",
            f"OpenConf {cfg['openconf']['enabled']} · 聚类 {cfg['clustering_profile']}",
            '按 GFN2-xTB 电子能计算构象权重。此阶段不执行 DFT 精修、频率或 NMR 计算。',
        ]
        return '\n'.join(lines + list(map(str, warnings))) + '\n'
    from orca7 import SHIELD, J
    lines=['# AutoConfoNMR V5.0','',f"ORCA 7.0.0 · {cfg['cores']} cores · {cfg['solvent']}",
           f"Geometry {cfg['opt_engine']} · {cfg.get('opt_solvation')} · {cfg['shermo']['T']} K",
           f"Conformer cap {cfg['max_conformers']} · coverage {cfg['population_coverage']:.1%}"]
    if v62_protocol.enabled(cfg):
        p = cfg['v62']
        lines[0] = '# AutoConfoNMR V6.2'
        lines.extend([f"CREST V4 / GFN2-ALPB / OMol · SPH {p['N_sph']} · DFT {p['N_dft']}",
                      f"D 窗 {p['loose_opt_window_kcal']} kcal/mol · {cfg['sp_solvation'].upper()} 单点",
                      f"优化与频率 {cfg['opt_solvation']} · NMR_fast CPCM · STX150"])
        if cfg.get('hbond_profile') == 'polyol':
            lines.append('多氢键拓扑分层保底 · 开放态 D 窗 5.5 kcal/mol · 终点 SPH 窗 4.0 kcal/mol')
    for mid in cfg['methods']:
        lines.append('- '+mid+' '+SHIELD[mid]['route'].format(solvent=cfg['solvent']))
    if cfg.get('modules',{}).get('coupling'):
        lines.append('- JHH_fast '+J['route']+' gas FC × 0.91559')
    lines+=['- '+b['method']+' '+b['kind']+' '+', '.join(b['differences']) for b in cfg['postprocessing']]
    return '\n'.join(lines+list(map(str,warnings)))+'\n'


def local_overview(cfg, plan, warnings=()):
    """Summarize the effective plan without suggesting inactive stages will run."""
    from science_formats import ORCA_OPT_ENGINES
    from orca7 import REG, deck
    from sampling_chemistry import DEFAULT_GFN2_MAX_FRAMES
    from solvent_options import canonical_solvent
    from task_requirements import quick_conformers

    m = cfg['modules']
    quick = quick_conformers(m)
    budget = plan['budget']
    lines = [
        '# AutoConfoNMR V5.0 · 本地计算方案', '',
        f"任务 {cfg['task_preset']} · 权重 {m['conformer_weight']} · 电荷 {cfg['charge']} · 多重度 {cfg['multiplicity']}",
        f"每候选 {cfg['cores']} 核、{cfg['memory_gb']} GiB · 已确认并发 {budget['concurrent']} · 资源上限 {budget['max_concurrent']}",
        f"温度 {cfg['shermo']['T']} K · NOE {m['noe']} · 导出前 {cfg['module_analysis']['top_n']} 个构象",
    ]
    if plan['source']['kind'] == 'verified_ensemble':
        lines.extend(['', '## 已核验的完整构象集', '',
                      '沿用 GFN2 电子能（Hartree），跳过 CREST 与 OpenConf。新工程独立精修。',
                      '来源 SHA-256 ' + plan['source']['sha256']])
        lines.extend(f"- {c['id']} · {c['frames']} 帧 · {c['input']}" for c in plan['source']['candidates'])
    else:
        lines.extend([
            '', '## 构象采样', '',
            f"{cfg['sampling_engine']} · 分档 {cfg['sampling_tier']} · 溶剂 {cfg['solvent']} · 采样溶剂模型 {cfg['sampling_solvation']}",
            f"OpenConf {cfg['openconf']['enabled']} · 聚类 {cfg['clustering_profile']}",
        ])
    if 'crest_gff' in plan['sampling']:
        frames = cfg['sampling_gfn2_max_frames']
        if frames is None:
            frames = DEFAULT_GFN2_MAX_FRAMES
        lines.append(f"GFN-FF 预聚类帧上限 {frames or '不限'} · 自动回退 {cfg['sampling_auto_fallback']}")
    for stage, tiers in plan['sampling'].items():
        for tier, flags in tiers.items():
            lines.append(f"- {stage} · {tier} · quick={flags['quick']} · 能窗 {flags['ewin']} kcal/mol")
    if quick:
        lines.extend(['', '按 GFN2 电子能加权，跳过 DFT 精修、热化学与性质计算。'])
        return '\n'.join(lines)+'\n'

    solvent = REG['cpcm_solvent_map'][cfg['solvent']]
    engine = ORCA_OPT_ENGINES[cfg['opt_engine']]
    lines.extend([
        '', '## DFT 精修', '',
        f"ORCA 7.0.0 · MaxCore 上限 {cfg['orca_maxcore_mb']} MB/进程 · Shermo {cfg['shermo']['P']} atm",
        f"优化及频率 {engine} · {cfg['opt_solvation']} · 单点 CPCM({solvent})",
        f"构象上限 {cfg['max_conformers'] or '不限'} · GFN2 能窗 {cfg['gfn2_energy_window_kcal']} kcal/mol",
        f"单点至频率能窗 {cfg['sp_freq_window_kcal']} kcal/mol · 布居覆盖 {cfg['population_coverage']:.1%}",
    ])
    if cfg.get('hbond_profile') == 'polyol':
        slots = cfg.get('hbond_reserve_slots', cfg['max_conformers'] // 3)
        lines.append(f"polyol 分层选帧 · 补充名额 {slots} · CPCM 几何使用外推标定")
    if cfg['methods'] or m['coupling'] or m['ecd']:
        lines.extend(['', '## 性质计算', '',
                      f"最低权重 {cfg['nmr_min_weight']} · 能窗 {cfg['nmr_energy_window_kcal']} kcal/mol"])
    if cfg['methods']:
        lines.append(f"标定 {cfg['calibration']} · 模拟谱 {m['spectra']}")
    for method in cfg['methods'] + (['JHH_fast'] if m['coupling'] else []):
        # The property decks impose separate caps for shielding and coupling.
        text = deck(cfg, method)
        maxcore = re.search(r'%maxcore (\d+)', text)[1]
        lines.append(f"- {method} · {text.splitlines()[0]} · MaxCore {maxcore} MB/进程")
        if method in plan['calibration_sources']:
            source = plan['calibration_sources'][method]
            lines.append(f"  - TMS {source['TMS_source']} · STX150 {source['STX150_source']} · STS {source['STS_source']}")
    if m['ecd']:
        lines.append(f"- ECD {', '.join(m['ecd_methods'])} · SMD {canonical_solvent(m['ecd_solvent'])} · {m['ecd_states']} 态")
    return '\n'.join(lines + list(warnings))+'\n'
