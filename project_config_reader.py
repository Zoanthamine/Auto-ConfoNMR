"""Read a project with the same scientific rules as the trusted workflow.

No CLI, write callback, lock or scheduler dependency. A caller wishing to
edit receives a proposal and must take the existing locks and recheck it.
"""
import configparser
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Callable


LOCAL_RECEIPT = "local-freeze.json"
PBS_PENDING = ".pbs-publishing"


def local_project_at(project):
    # A missing receipt plus a copied PBS script cannot reclassify a managed snapshot.
    root = Path(project)
    return os.path.lexists(root / LOCAL_RECEIPT) or (
        (root / "workflow/nmrflow.py").is_file()
        and (os.path.lexists(root / "plan.json") or not (root / "workflow/run_nmr.pbs").is_file())
    )


def require_pbs_project(project):
    if os.path.lexists(Path(project) / PBS_PENDING):
        raise ValueError("Incomplete PBS project publication")
    if local_project_at(project):
        raise ValueError("Frozen local projects do not use the PBS execution or status entry points")


def load_config(project):
    project=Path(project).resolve()
    p=next((project/name for name in ['job.json','job_compute.json'] if (project/name).is_file()),None)
    if p is None:raise ValueError('找不到 job.json 或 job_compute.json：'+str(project))
    c=json.loads(p.read_text(encoding='utf-8'))
    return p,c,(project/c['output']).resolve()


@dataclass(frozen=True)
class Rules:
    """Only the scientific operations used by the INI reader."""
    modules: object
    protocol: object
    solvents: object
    validate: Callable
    profile_path: Callable
    resolve_paths: Callable
    calculation: Callable
    additive: Callable
    ch2_modes: tuple
    format_sites: Callable
    resolve_pairing: Callable


@dataclass(frozen=True)
class Proposal:
    path: Path
    ini: Path
    prior: dict
    cfg: dict
    settings: configparser.ConfigParser
    direct_edit: bool
    changed: bool
    output: Path
    candidate_ids: list
    check_extensions: Callable

    def recheck(self):
        if self.prior != json.loads(self.path.read_text(encoding="utf-8")):
            raise ValueError("job.json 已在同步期间更新，请重新读取并同步")


def settings_text(cfg, *, rules, plan=None):
    mo = rules.modules
    SOLVENTS = rules.solvents.SOLVENTS
    resolve_ch2_pairing = rules.resolve_pairing
    format_locked_ch2_sites = rules.format_sites
    if plan is not None:
        for section in ("modules", "module_analysis"):
            for key, value in cfg[section].items():
                if isinstance(value, str) and any(c in value for c in "\r\n\0"):
                    raise ValueError(f"Invalid INI value for {section}.{key}")
    flags = {branch.get('allow_exploratory', False) for branch in cfg.get('postprocessing', [])}
    exploratory = 'mixed' if len(flags) > 1 else 'true' if True in flags else 'false'
    text = '''# NMR中文配置；用文本编辑器修改并保存为UTF-8。
# 候选列表固定在job.json；新增/删除候选请建立新项目。
# 开始计算后，电荷、预算、输出目录等计算条件不能直接修改后续跑。
[方案]
# coarse 的 GFN2/DFT 为 0.3 kcal/mol / 0.2 Å、300 K；fine 为 0.2 kcal/mol / 0.1 Å、350 K。
# GFN-FF 超帧粗聚类使用独立阈值。聚类档位与 DFT 构象预算分别设置。
clustering_profile = {clustering_profile}
# ORCA 7 CPCM。NMR_fast 和 NMR_acc 默认并行分析。
nmr_profile = {nmr_profile}
# ORCA单点(CPCM)、启用CPCM的优化/频率与NMR 01–03共用；04保持气相。
# 可选 {solvent_names}。
solvent = {solvent}
# 优化/频率可选 orca_b97_3c。
opt_engine = {opt_engine_str}
# none 为气相；cpcm 仅适用于 ORCA，Shermo 使用对应的频率结果。
opt_solvation = {opt_solvation_str}
# polyol 使用有限预算分层选帧；off 使用常规能量排序。
hbond_profile = {hbond_profile_str}
# 构象采样引擎：crest_gff_gfn2（默认：GFN-FF iMTD-GC + RDKit校验 + GFN2精修）或 crest_gfn2_quick（纯GFN2快筛）。
sampling_engine = {sampling_engine_str}
# CREST 采样隐式溶剂：alpb（默认，跟随 solvent）或 none（气相采样）。吡啶须设 none。
sampling_solvation = {sampling_solvation_str}

[计算]
# 分子总电荷，中性为0；自旋多重度，闭壳层通常为1。
charge = {charge}
multiplicity = {multiplicity}
# 预设名与上限、窗口不一致时，按 custom 记录。
budget_profile = {budget_profile_str}
# 最多送去优化的低GFN2能量构象数；0=全部，成本可能明显上升。
max_conformers = {max_conformers}
# 多氢键补充名额；auto 默认为 DFT 上限的三分之一（向下取整）。
hbond_reserve_slots = {hbond_slots_str}
# GFN2 相对能量窗口 (kcal/mol)；与 max_conformers 联用防漏低能构象。留空或 none 表示不限窗口。
gfn2_energy_window_kcal = {window_str}
# CREST 自动分档：auto（默认，可旋转键<=4且重原子<=45判刚性，否则柔性）/ rigid / flexible。
sampling_tier = {sampling_tier_str}
# GFN-FF 搜索通过 RDKit 过滤后，送入 GFN2 -mdopt 精修的最大构象数上限（超限自动粗聚类压顶）。
sampling_gfn2_max_frames = {sampling_gfn2_max_str}
# CREST GFF 能量窗覆盖值与 --quick 覆盖开关；auto 表示按 rigid/flexible 自动分档决定。
sampling_ewin = {sampling_ewin_str}
sampling_crest_quick = {sampling_quick_str}
# 是否开启 OpenConf <=50 帧轻量并池补漏（含 Si 等未分类元素自动平滑跳过）；true/false。
openconf_enabled = {openconf_enabled_str}
# 当 GFN-FF 搜索失败或 RDKit 通过率过低时是否自动回退到 crest_gfn2_quick；true/false。
sampling_auto_fallback = {sampling_fallback_str}
# SP先于Freq时的高能构象剔除窗口 (kcal/mol)；留空或 none 表示不剔除。
sp_freq_window_kcal = {sp_win_str}
# Shermo 自由能占比低于此值或相对 ΔG 超窗的构象不进入耗时的 NMR/J 计算（none 不筛选）。
nmr_min_weight = {nmr_min_w_str}
nmr_energy_window_kcal = {nmr_win_str}
# 对已完成DFT集合的累计分布覆盖；0.99不代表整个构象空间覆盖99%。
population_coverage = {population_coverage}
# 新项目直接写入本项目“过程文件”，不是链接；无需修改此项。
# Gaussian/ORCA输入、完整输出、检查点、采样及权重都保存在这个真实目录中。
output = {output}
# 核数同步用于PBS单节点申请；Gaussian为总内存，ORCA为每进程内存。
# 下面的数值要符合节点和队列限制，ORCA maxcore×cores也需留有系统余量。
cores = {cores}
memory_gb = {memory_gb}
orca_maxcore_mb = {orca_maxcore_mb}
# Shermo分布温度/K和压力/atm。低频熵插值阈值100cm-1及因子1保留job.json默认。
temperature = {T}
pressure = {P}

[对比]
# 01=B3LYP/6-31G(d)→DP4+；02=mPW1PW91/6-311+G(d,p)→DP4+；03=wB97XD/6-31G(d)→STS。
# true=沿用当前自定义方案输出探索比较；false=导出输入并提示校准条件待审核。
# mixed=保留 job.json 中每个分支的独立开关。
# 所选方案的实际几何/分布/溶剂/版本差异会写入报告，不是标准校准的绝对可信度。
allow_exploratory = {exploratory}
# 允许不同候选对同一实验信号采用不同杂化/碳类/重原子分类（用于构造异构体/重排对比）。
allow_cross_class_candidates = {cross_class}
# 亚甲基（CH2）两氢配对策略：
#   shift_rank      = 默认（无立体证据时按各方法自身计算位移高低 Ha↔Ha 独立配对）
#   strict_assigned = 严守 assignments.csv 给出的物理原子，不按位移重排
#   min_mae_legacy  = 兼容旧版几何最小 MAE 自动交换（需配合旧开关历史项目）
ch2_pairing = {ch2_pairing_str}
# 已有 J/NOE 立体指认的个别 CH2 位点（填基准模型碳号，如 C3,C7；留空表示不单独锁定）
locked_ch2_sites = {locked_ch2_sites_str}
# [历史兼容] 旧版 CH2 穷举交换开关，仅当 ch2_pairing 未设置或为 min_mae_legacy 时生效；通常保持 false。
auto_swap_diastereotopic = {auto_swap}
# V5 标定档 orca7_stx150_schemeC
calibration = {calibration_name}
# 排除所有 OH/NH/SH，包括螯合酚羟基。false 仅预警。
exclude_exchangeable_h = {exclude_exch}
# 缺 assignments.csv 时按 SELF-02 单调排序自动归属（DP4+/STS 免归属）；true 才启用。
auto_assign_unassigned = {auto_assign}
# 每个候选必须为每个实验signal提供原子归属；同一甲基3H放一个信号。
assignments = {assignments_path}
# signal 使用计算基准模型标号（如 C3、H2、C3-Ha、C3-Hb、C7-Me）。
# 既有别名仍可配对输入，比较时按分子图统一；完整亚甲基双峰按位移较高 Ha、较低 Hb 对齐。
# 归属表 atoms 填各候选自身的 1-based 计算原子索引。
# 自动处理根目录全部experiment_样品名.csv，不限制样品数量。
# 优先使用assignments_样品名.csv，找不到时才使用共用assignments.csv。
# 删除/移走不参与比较的实验表；不要把同一数据重复保存为不同文件。
experiment_pattern = experiment_*.csv
# 兼容单表experiment.csv；不存在时不读取。一般多样品使用上面的命名即可。
experiment = {experiment_path}
'''.format(**cfg,T=cfg['shermo']['T'],P=cfg['shermo']['P'],
            solvent_names=' / '.join(SOLVENTS),
            opt_engine_str=cfg.get('opt_engine', 'gaussian'),
            opt_solvation_str=cfg.get('opt_solvation', 'none'),
            hbond_profile_str=cfg.get('hbond_profile', 'off'),
            hbond_slots_str='auto' if cfg.get('hbond_reserve_slots') is None else cfg['hbond_reserve_slots'],
            budget_profile_str=cfg.get('budget_profile', 'custom'),
            sampling_engine_str=cfg.get('sampling_engine', 'crest_gff_gfn2'),
            sampling_solvation_str=cfg.get('sampling_solvation', 'alpb'),
            sampling_tier_str=cfg.get('sampling_tier', 'auto'),
            sampling_gfn2_max_str='none' if cfg.get('sampling_gfn2_max_frames') is None else cfg.get('sampling_gfn2_max_frames'),
            sampling_ewin_str='auto' if cfg.get('sampling_ewin') is None else cfg.get('sampling_ewin'),
            sampling_quick_str='auto' if cfg.get('sampling_crest_quick') is None else ('true' if cfg.get('sampling_crest_quick') else 'false'),
            openconf_enabled_str='true' if (cfg.get('openconf') or {}).get('enabled', True) else 'false',
            sampling_fallback_str='true' if cfg.get('sampling_auto_fallback', True) else 'false',
            window_str='none' if cfg.get('gfn2_energy_window_kcal') is None else cfg.get('gfn2_energy_window_kcal'),
            sp_win_str='none' if cfg.get('sp_freq_window_kcal') is None else cfg.get('sp_freq_window_kcal'),
            nmr_min_w_str='none' if cfg.get('nmr_min_weight') is None else cfg.get('nmr_min_weight'),
            nmr_win_str='none' if cfg.get('nmr_energy_window_kcal') is None else cfg.get('nmr_energy_window_kcal'),
            cross_class='true' if cfg.get('allow_cross_class_candidates', False) else 'false',
            ch2_pairing_str=resolve_ch2_pairing(cfg),
            locked_ch2_sites_str=', '.join(format_locked_ch2_sites(cfg.get('locked_ch2_sites'))),
            auto_swap='true' if cfg.get('auto_swap_diastereotopic', False) else 'false',
            calibration_name=cfg.get('calibration', 'official'),
            exclude_exch='true' if cfg.get('exclude_exchangeable_h', True) else 'false',
            auto_assign='true' if cfg.get('auto_assign_unassigned', False) else 'false',
            experiment_path=cfg.get('experiment', 'experiment.csv'),
            assignments_path=cfg.get('assignments', 'assignments.csv'),
            exploratory=exploratory)+mo.settings_text(cfg)
    if cfg.get('v62'):
        params = cfg['v62']
        # V5 comments describe inactive samplers, tiers and selection criteria.
        text = ''.join(line for line in text.splitlines(keepends=True) if not line.startswith('#'))
        text = ('# V6.2 · CREST V4 → GFN2/ALPB → OMol + SPH → B97-3c → NMR_fast CPCM\n'
                '# max_conformers 为 N_dft，需满足 1 ≤ N_dft ≤ N_sph。变更协议请新建工程。\n'
                '# 低于 1% 的单态在累计布居达到 95% 后才截断。\n' + text)
        extra = (f"n_sph = {params['N_sph']}\n"
                 f"loose_opt_window_kcal = {params['loose_opt_window_kcal']}\n"
                 f"lowe_imag_rescue_kcal = {params['lowE_imag_rescue_kcal']}\n")
        text = text.replace('[计算]\n', '[计算]\n'+extra, 1)
    if plan is None:
        return text
    # Do not give a frozen local project the PBS editor's instructions.
    return ("# 本地项目冻结配置。变更需重新预览并建立新项目。\n"
            "# cores 和 memory_gb (GiB) 为每候选预算，orca_maxcore_mb (MB) 为每进程上限。\n"
            + "".join(line for line in text.splitlines(keepends=True) if not line.startswith("#")))


def direct_job_task_edit(project, ini_cfg, job_task, mo):
    """Recognize a job.json edit when the INI still has the last saved task details."""
    snapshot = project/'模块选择.json'
    try:
        published = json.loads(snapshot.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if not isinstance(published, dict) or not isinstance(published.get('modules'), dict):
        return False
    previous_modules = mo.options({'modules': published['modules']})
    return (previous_modules == mo.options(ini_cfg) and
            published.get('nmr_methods') == ini_cfg['methods'] and
            (previous_modules != mo.options(job_task) or published['nmr_methods'] != job_task['methods']))


def read_project(project, *, rules, frozen=None, append_methods=(), dp5=None, extend=None):
    """Return the legacy path/config/INI triple without acquiring write authority."""
    if frozen is None:
        frozen = local_project_at(project)
    value = parse(project, rules=rules, frozen=frozen, append_methods=append_methods,
                  dp5=dp5, extend=extend)
    if frozen:
        return value
    extending = value.check_extensions()
    value.recheck()
    if value.changed or extending or value.direct_edit:
        raise ValueError('仅检查模式不接受尚未完成的计算条件改动；请核对project.ini与job.json')
    return value.path, value.cfg, value.settings


def parse(project, *, rules, frozen=False, append_methods=(), dp5=None, extend=None):
    mo = rules.modules
    LAYOUT = rules.protocol.LAYOUT
    BUDGET_PROFILES = rules.protocol.BUDGET_PROFILES
    apply_choices = rules.protocol.apply_choices
    infer_task_preset = rules.protocol.infer_task_preset
    canonical_solvent = rules.solvents.canonical_solvent
    CH2_PAIRING_MODES = rules.ch2_modes
    format_locked_ch2_sites = rules.format_sites
    if frozen:
        if append_methods or dp5 is not None:
            raise ValueError("Frozen local settings are read-only")
        project = Path(project)
        path = project / 'job.json'
        cfg = json.loads(path.read_text(encoding='utf-8'))
    else:
        project = Path(project).resolve()
        path,cfg,out=load_config(project)
    prior = json.loads(json.dumps(cfg))
    if path.name!='job.json':raise ValueError('这是已有完成项目的计算配置；仅支持查看/整理，不能用新入口覆盖后重新提交')
    ini=Path(project)/'project.ini'
    if not frozen and not ini.is_file():ini=Path(project)/'项目配置.ini'  # Read-only naming compatibility for tests and earlier snapshots.
    if not ini.is_file():raise ValueError('缺少项目配置；请先通过00_new_project.sh建立项目')
    p=configparser.ConfigParser(interpolation=None);p.read(ini,encoding='utf-8-sig')
    if frozen:
        # Include even report options and fields that the editor would infer,
        # silently ignore or fill from defaults if omitted.
        expected = configparser.ConfigParser(interpolation=None)
        expected.read_string(settings_text(cfg, rules=rules))
        if p != expected:
            raise ValueError("Frozen project.ini differs from job.json")
    known_calc={'charge','multiplicity','max_conformers','population_coverage','output','cores','memory_gb','orca_maxcore_mb','temperature','pressure'}
    optional_calc={'budget_profile','gfn2_energy_window_kcal','sampling_tier','sampling_gfn2_max_frames','openconf_enabled','sampling_auto_fallback','sampling_ewin','sampling_crest_quick','sp_freq_window_kcal','nmr_min_weight','nmr_energy_window_kcal','hbond_reserve_slots'}
    known_post={'allow_exploratory','assignments','experiment','experiment_pattern','upper_experiment','lower_experiment','upper_assignments','lower_assignments'}
    optional_post={'calibration','allow_cross_class_candidates','auto_swap_diastereotopic','ch2_pairing','locked_ch2_sites','exclude_exchangeable_h','auto_assign_unassigned'}
    if p.has_section('对比'):
        optional_post.update(key for key in p['对比'] if mo.sample_evidence_option(key))
    if cfg.get('v62'):
        known_calc.update(('n_sph', 'loose_opt_window_kcal', 'lowe_imag_rescue_kcal'))
    required_post={'allow_exploratory','assignments','experiment'}
    known_protocol={'clustering_profile','nmr_profile','solvent','sampling_engine','sampling_solvation',
                    'opt_engine','opt_solvation','hbond_profile'}
    if set(p.sections()) not in ({'方案','计算','对比'},{'方案','计算','对比','模块','模块后处理'}) or not {'clustering_profile','nmr_profile'} <= set(p['方案']) <= known_protocol or not known_calc <= set(p['计算']) <= (known_calc | optional_calc) or not required_post <= set(p['对比']) or not set(p['对比']) <= (known_post | optional_post):
        raise ValueError('配置的节名或字段有遗漏/拼写错误，请参考原始project.ini')
    if cfg.get('method_layout')!=LAYOUT:raise ValueError('该项目使用历史编号；请用原固定程序，或建立新项目')
    cfg['solvent']=canonical_solvent(p.get('方案','solvent',fallback=cfg.get('solvent','chloroform')))
    for key in ('sampling_engine', 'sampling_solvation', 'opt_engine', 'opt_solvation'):
        if key in p['方案']:
            cfg[key]=p.get('方案',key).strip()
    hbond_profile = p.get('方案', 'hbond_profile', fallback=cfg.get('hbond_profile', 'off')).strip()
    if hbond_profile == 'off':
        cfg.pop('hbond_profile', None)
    else:
        cfg['hbond_profile'] = hbond_profile
    old_flags = {(branch['kind'], branch['method']): branch.get('allow_exploratory', False)
                 for branch in cfg['postprocessing']}
    apply_choices(cfg,p.get('方案','nmr_profile').strip(),p.get('方案','clustering_profile').strip())
    job_task = {key: cfg[key] for key in ('modules','methods','task_preset') if key in cfg}
    for key in ['charge','multiplicity','max_conformers','cores','memory_gb','orca_maxcore_mb']:cfg[key]=p.getint('计算',key)
    if cfg.get('v62'):
        cfg['v62'].update(N_dft=cfg['max_conformers'], N_sph=p.getint('计算', 'n_sph'),
                          loose_opt_window_kcal=p.getfloat('计算', 'loose_opt_window_kcal'),
                          lowE_imag_rescue_kcal=p.getfloat('计算', 'lowe_imag_rescue_kcal'))
    slots = p.get('计算', 'hbond_reserve_slots', fallback='auto').strip().lower()
    if hbond_profile == 'polyol' and slots not in ('', 'auto'):
        cfg['hbond_reserve_slots'] = int(slots)
    else:
        cfg.pop('hbond_reserve_slots', None)
    if 'sampling_tier' in p['计算']:
        cfg['sampling_tier']=p.get('计算','sampling_tier').strip()
    if 'sampling_gfn2_max_frames' in p['计算']:
        raw_v=p.get('计算','sampling_gfn2_max_frames').strip()
        if raw_v.lower() in ('','none','null'):
            cfg.pop('sampling_gfn2_max_frames', None)
        else:
            cfg['sampling_gfn2_max_frames']=int(raw_v)
    if 'sampling_ewin' in p['计算']:
        raw_v=p.get('计算','sampling_ewin').strip()
        if raw_v.lower() in ('','auto','none','null'):
            cfg.pop('sampling_ewin', None)
        else:
            cfg['sampling_ewin']=float(raw_v)
    if 'sampling_crest_quick' in p['计算']:
        raw_v=p.get('计算','sampling_crest_quick').strip()
        if raw_v.lower() in ('','auto','none','null'):
            cfg.pop('sampling_crest_quick', None)
        else:
            cfg['sampling_crest_quick']=p.getboolean('计算','sampling_crest_quick')
    if 'sampling_auto_fallback' in p['计算']:
        cfg['sampling_auto_fallback']=p.getboolean('计算','sampling_auto_fallback')
    if 'openconf_enabled' in p['计算']:
        oc=dict(cfg.get('openconf') or {'max_out':50,'random_seed':64281,'preset':'ensemble'})
        oc['enabled']=p.getboolean('计算','openconf_enabled')
        cfg['openconf']=oc
    if 'gfn2_energy_window_kcal' in p['计算']:
        raw_win=p.get('计算','gfn2_energy_window_kcal').strip()
        if raw_win.lower() in ('','none','null'):
            cfg.pop('gfn2_energy_window_kcal', None)
        else:
            cfg['gfn2_energy_window_kcal']=float(raw_win)
    profile = p.get('计算', 'budget_profile', fallback=cfg.get('budget_profile', '')).strip()
    if profile:
        preset = BUDGET_PROFILES.get(profile)
        cfg['budget_profile'] = ('custom' if preset and any(cfg.get(key) != value for key, value in preset.items())
                                 else profile)
    for float_opt in ('sp_freq_window_kcal','nmr_min_weight','nmr_energy_window_kcal'):
        if float_opt in p['计算']:
            raw_v=p.get('计算',float_opt).strip()
            if raw_v.lower() in ('','none','null'):
                cfg.pop(float_opt, None)
            else:
                cfg[float_opt]=float(raw_v)
    cfg['population_coverage']=p.getfloat('计算','population_coverage');cfg['output']=p.get('计算','output').strip()
    if not cfg['output']:raise ValueError('output不能为空')
    if frozen and cfg['output'] != '过程文件':
        raise ValueError("Invalid frozen output path")
    if not frozen and cfg.get('output_layout')=='direct_v1' and (Path(project)/cfg['output']).resolve() != (Path(project)/'过程文件').resolve():
        raise ValueError('本版原始输出固定为本项目的过程文件目录；更换存储位置请调整新项目根目录')
    cfg['shermo']['T']=p.getfloat('计算','temperature');cfg['shermo']['P']=p.getfloat('计算','pressure')
    cfg['experiment']=p.get('对比','experiment').strip();cfg['assignments']=p.get('对比','assignments').strip()
    if 'allow_cross_class_candidates' in p['对比']:
        cfg['allow_cross_class_candidates']=p.getboolean('对比','allow_cross_class_candidates')
    if 'auto_swap_diastereotopic' in p['对比']:
        cfg['auto_swap_diastereotopic']=p.getboolean('对比','auto_swap_diastereotopic')
    if 'ch2_pairing' in p['对比']:
        mode_raw = p.get('对比', 'ch2_pairing').strip().lower()
        if mode_raw not in CH2_PAIRING_MODES:
            raise ValueError('ch2_pairing 必须为 ' + ' / '.join(CH2_PAIRING_MODES))
        cfg['ch2_pairing'] = mode_raw
        cfg['auto_swap_diastereotopic'] = (mode_raw == 'min_mae_legacy')
    if 'locked_ch2_sites' in p['对比']:
        cfg['locked_ch2_sites'] = format_locked_ch2_sites(p.get('对比', 'locked_ch2_sites'))
    cfg['calibration']=p.get('对比','calibration',fallback=cfg.get('calibration','official'))
    rules.profile_path(cfg)
    cfg.setdefault('exclude_exchangeable_h', True)
    if 'exclude_exchangeable_h' in p['对比']:
        cfg['exclude_exchangeable_h']=p.getboolean('对比','exclude_exchangeable_h')
    if 'auto_assign_unassigned' in p['对比']:
        cfg['auto_assign_unassigned']=p.getboolean('对比','auto_assign_unassigned')
    mo.read_settings(p,cfg)
    if frozen:
        # ConfigParser trims whitespace and the editor compacts ANMR lists.
        # Keep the original spelling after checking the complete INI above.
        for section, key in (('模块', 'modules'), ('模块后处理', 'module_analysis')):
            for name, value in prior[key].items():
                if isinstance(value, str) and p[section].get(name) == value.strip():
                    cfg[key][name] = value
    direct_edit = not frozen and '模块' in p and direct_job_task_edit(project,cfg,job_task,mo)
    if direct_edit:
        cfg.update(job_task)
        apply_choices(cfg,cfg['nmr_profile'],cfg['clustering_profile'])
        cfg['task_preset'] = infer_task_preset(cfg)
    if append_methods or dp5 is not None:
        if extend is None:
            raise ValueError("No method extension rules supplied")
        extend(cfg, append_methods, dp5)
    exploratory = p.get('对比', 'allow_exploratory').strip().lower()
    for branch in cfg['postprocessing']:
        if exploratory == 'mixed':
            branch['allow_exploratory'] = old_flags.get((branch['kind'], branch['method']), False)
        else:
            branch['allow_exploratory'] = p.getboolean('对比', 'allow_exploratory')
    calculation_config = rules.calculation
    resolve_calculation_paths = rules.resolve_paths
    is_additive_config_extension = rules.additive
    rules.validate(cfg)
    if frozen:
        # The PBS editor removes defaulted keys. V5 distinguishes an explicit
        # null from an absent key even if the search uses the same default.
        for key in ('sampling_gfn2_max_frames', 'sampling_ewin', 'sampling_crest_quick'):
            if key in prior and prior[key] is None:
                cfg.setdefault(key, None)
        if cfg != prior or prior != json.loads(path.read_text(encoding='utf-8')):
            raise ValueError("Frozen configuration changed during INI round trip")
        return path,prior,p
    target = calculation_config(resolve_calculation_paths(cfg, project))
    changed = calculation_config(prior) != calculation_config(cfg)
    candidate_ids = [c['id'] for c in prior['candidates']]

    def check_extensions():
        extending = False
        for cid in candidate_ids:
            state = out/cid/'state.json'
            if state.is_file():
                existing = json.loads(state.read_text(encoding='utf-8'))['identity']['config']
                if calculation_config(existing) == target:
                    continue
                if not is_additive_config_extension(existing, target):
                    raise ValueError('已有计算记录，计算配置发生变化。请新建项目；只改实验表/对比开关不需要新计算。')
                extending = True
        return extending

    return Proposal(path, ini, prior, cfg, p, direct_edit, changed, out, candidate_ids, check_extensions)
