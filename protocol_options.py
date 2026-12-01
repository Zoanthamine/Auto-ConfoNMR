"""Versioned choices for new projects; old projects keep their original identity."""
import copy
import math
import re

LAYOUT='dp4_dp4_sts_v4'
BUDGET_PROFILES = {
    'rigid': {'max_conformers': 10, 'gfn2_energy_window_kcal': 5.0},
    'flexible': {'max_conformers': 15, 'gfn2_energy_window_kcal': 5.0},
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


def method_map(cfg):
    if cfg.get('method_layout')==LAYOUT:
        methods = {'01':('B3LYP','6-31G(d)','dp4plus'),
                '02':('mPW1PW91','6-311+G(d,p)','dp4plus'),
                '03':('wB97XD','6-31G(d)','sts')}
        if (cfg.get('modules') or {}).get('ann_pra') and '04' in cfg.get('methods', []):
            methods['04'] = ('mPW1PW91','6-31G(d)','dp4plus')
        return methods
    if cfg.get('method_layout') is not None:raise ValueError('未知方法编号版本')
    return {'01':('B3LYP','6-31G(d)','dp4plus'),
            '02':('wB97XD','6-31G(d)','sts'),
            '03':('mPW1PW91','6-311+G(d,p)','dp4plus')}


def template_method(method,cfg):
    # Resources in this release use v4 order. Missing layout means historic v2/v3.
    method_map(cfg)
    return method if cfg.get('method_layout')==LAYOUT else {'01':'01','02':'03','03':'02'}[method]


def apply_choices(cfg,nmr_profile='legacy_pcm_g09',clustering_profile='coarse'):
    if nmr_profile not in NMR_PROFILES:raise ValueError('未知NMR方案：'+nmr_profile)
    if clustering_profile not in CLUSTERS:raise ValueError('未知聚类档位：'+clustering_profile)
    cfg['protocol']='Auto_ConfoNMR_V2.1_custom'
    from solvent_options import canonical_solvent, orca_model, sts_parameter_key, STS_SOLVENTS
    cfg['solvent']=canonical_solvent(cfg.get('solvent','chloroform'))
    if orca_model(cfg)=='CPCM':
        cfg['protocol']='Auto_ConfoNMR_V3.1_solvent'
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
    if orca_model(cfg)=='CPCM':
        common[1]='Weights use ORCA CPCM '+cfg['solvent']+' single-point energies + gas-phase Shermo thermal corrections; original DP4+/STS weighting protocols differ'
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
    cfg['postprocessing']=[
        {'kind':kind,'method':mid,'parameter_key':functional+'|PCM|'+basis if kind=='dp4plus' else sts_key,
         'allow_exploratory':True,'differences':list(sts_diff if kind=='sts' else dp4_diff)}
        for mid,(functional,basis,kind) in method_map(cfg).items() if mid != '04']
    if (cfg.get('modules') or {}).get('ann_pra'):
        add_ann_pra_branch(cfg)
    else:
        cfg['methods'] = [mid for mid in cfg.get('methods', []) if mid != '04']
    return cfg


FOURTH_SET = {'kind':'dp4plus','method':'04',
              'parameter_key':'mPW1PW91|Gas Phase|6-31G(d)','allow_exploratory':True,
              'differences':['Gas-phase GIAO mPW1PW91/6-31G(d) at the ANN-PRA training level; '
                             'the geometry still differs from the MM/AM1/HF/3-21G training sets']}


def add_ann_pra_branch(cfg):
    """One switch: ANN-PRA, its fourth NMR set and the extra DP4+ branch."""
    if 'methods' in cfg and FOURTH_SET['method'] not in cfg['methods']:
        cfg['methods']=list(cfg['methods'])+[FOURTH_SET['method']]
    if not any(branch['method']==FOURTH_SET['method'] for branch in cfg['postprocessing']):
        cfg['postprocessing'].append(copy.deepcopy(FOURTH_SET))
    from solvent_options import metadata
    weighting=metadata(cfg)
    if weighting['model']=='CPCM':
        note='Shared conformer weights use ORCA CPCM '+weighting['solvent']+' energies with gas-phase thermal corrections; method 04 shielding stays gas phase'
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


def overview(cfg):
    lines=['# 本项目计算方案','', '编号版本：'+cfg.get('method_layout','历史v2/v3编号'),
           'NMR方案：'+NMR_PROFILES.get(cfg.get('nmr_profile'),('','','历史SMD方案'))[2],
           '聚类档位：'+cfg.get('clustering_profile','历史固定阈值'),'',
           '|编号|NMR泛函/基组|后处理|','|---|---|---|']
    for mid,(f,b,k) in method_map(cfg).items():lines.append('|{}|{}/{}|{}|'.format(mid,f,b,'DP4+' if k=='dp4plus' else 'STS（仅13C）'))
    lines+=['','## 聚类参数','', '|阶段|Edis/kcal mol-1|Gdis/Å|isostat T/K|Nout|Eout/kcal mol-1|','|---|---:|---:|---:|---:|---:|']
    for stage,v in cfg['clustering'].items():
        if isinstance(v,dict):lines.append('|{}|{}|{}|{}|{}|{}|'.format(stage,v['Edis'],v['Gdis'],v['T'],v['Nout'],v['Eout']))
    lines+=['','isostat的T只影响该工具布居显示；最终混合比例使用Shermo温度{} K。'.format(cfg['shermo']['T']),
            '采样电荷：{}；三轨MD合并：{}；OpenConf补采样：{}。'.format(
                cfg.get('sampling_charge', 'resp2'),
                bool(cfg.get('merge_md_trajectories', False)),
                (cfg.get('openconf') or {}).get('enabled', False)),
            '优化/频率引擎：{}（优化溶剂：{}）；构象预算档位：{}，最大构象数 {}，GFN2 窗口 {} kcal/mol；MD抽帧上限 {}；SP先于Freq：{}（窗口 {} kcal/mol）；NMR最低占比/ΔG窗：{}/{}；累计布居{}仅针对完成集合。'.format(
                cfg.get('opt_engine', 'gaussian'), cfg.get('opt_solvation', 'none'),
                cfg.get('budget_profile', 'custom'), cfg['max_conformers'],
                cfg.get('gfn2_energy_window_kcal', '不限'),
                cfg.get('md_max_frames', '不限'),
                bool(cfg.get('sp_before_freq', False)), cfg.get('sp_freq_window_kcal', '不限'),
                cfg.get('nmr_min_weight', '不限'), cfg.get('nmr_energy_window_kcal', '不限'),
                cfg['population_coverage']),
            '耦合模式：{}。'.format(cfg.get('coupling_mode', 'legacy_dj')),
            'DP4+/STS输出保留自定义方案标记。详细差异：']
    lines+=['- '+s for s in cfg['postprocessing'][0]['differences']]
    from solvent_options import metadata, canonical_solvent
    solvation=metadata(cfg)
    lines+=['','共用溶剂：'+canonical_solvent(cfg.get('solvent','chloroform'))+'（用于NMR 01–03）；方法04始终气相。',
            'ORCA单点：'+solvation['model']+(' / '+solvation['solvent'] if solvation['solvent'] else '')+'；泛函和基组保持wB97M-V/def2-TZVP。']
    from module_options import options,analysis
    m,a=options(cfg),analysis(cfg)
    lines+=['','## V2 模块选择','',
            '基础模式：'+m['base']+'；构象布居：'+m['conformer_weight']+'；导出前 '+str(a['top_n'])+' 个构象。',
            '耦合模块：'+str(m['coupling'])+'；ECD模块：'+str(m['ecd'])+'。',
            '单独构象模式不运行上表三套NMR；快速GFN2档也不运行DFT/频率/ORCA/Shermo。',
            'J模块另算气相B3LYP/6-31G(d,p)、G09Defaults、FC-only和GIAO屏蔽，不复用01。',
            'J原文默认统计参数对应MMFF几何；本版DFT几何/Shermo权重属于自定义探索条件。',
            'ECD：SMD '+m['ecd_solvent']+'，'+str(m['ecd_states'])+'态；方法 '+','.join(m['ecd_methods'])+'。',
            'ECD方法编号与NMR编号属于不同表：01 PBE0/TZVP；02 CAM-B3LYP/6-311G*；03 B3LYP/6-311G*。',
            'ECD不注入NMR溶剂或G09Defaults；仍使用共用气相几何和Shermo布居。']
    lines+=['ANN-PRA：'+str(m['ann_pra'])+'；方法编号 '+a['annpra_method']+'，级别 '+a['annpra_level']
            +'（training=用第4套核磁的屏蔽、与网络训练级别一致；nmr=沿用该分支、属外推），权重文件 '
            +a['annpra_network']+'，严格模式 '+str(a['annpra_requires_network'])+'。',
            '第4套核磁：随 ann_pra 一起开关，不单独配置；气相 GIAO mPW1PW91/6-31G(d) 单点（模板 resources/09_annpra_nmr.gjf），'
            +'登记为方法 04 并作为一组 DP4+ 分支参与比较；TMS 参考取 calibration.json 的 mPW1PW91|Gas Phase|6-31G(d) 条目。',
            '模拟谱：'+str(m['spectra'])+'（默认开，每个计算级别各一套图）；分支 '+a['spectrum_method']+'，'+str(a['spectrum_field_mhz'])+' MHz，线宽 '+str(a['spectrum_linewidth_hz'])+' Hz，忽略 <'+str(a['spectrum_j_cutoff_hz'])+' Hz 的耦合。STS 分支只有¹³C、且需归属表分类。',
            '外部谱迹线：'+('、'.join(x for x in a['anmr_files'].split(',') if x) or '未设置')
            +'（读 anmr -plain 写出的两列采样谱，抽峰后与本流程迹线同轴叠加；外部级别不校验）。',
            '三个新模块都只在 base=nmr 下可用；ANN-PRA 的2013版权重已随包内置（resources/annpra_13_{mm,am1,hf}_18.json），可换自备网络；缺权重时只导出描述符与残差门控。']
    return '\n'.join(lines)+'\n'
