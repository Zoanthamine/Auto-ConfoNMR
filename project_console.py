#!/usr/bin/env python3
"""Chinese project settings and short manual entry points; science stays in nmrflow."""
import argparse
import configparser
from contextlib import ExitStack
from datetime import datetime
import hashlib
import json
import calibration_profiles
from pathlib import Path
import re
import shutil
import subprocess
import sys
import shlex
import tempfile
import time
from cluster_config import EXTERNAL_WORKBOOKS, JOB_DEFAULT_FIELDS, load_site, install_resources, runtime_text, missing_resources
from init_project import candidate_id, initialize
from progress_status import (SUBMISSION_UNCERTAIN, SUBMISSION_WARNING, project_scheduler_name,
                             submission_jobs, submission_ledger, submission_uncertain, valid_job_token)
from scheduler_backend import get_backend

from project_views import atomic_text, collect, link_file, load_config
from protocol_options import (apply_choices, overview, coupling_mode, LAYOUT, NMR_PROFILES,
                              CLUSTERS, BUDGET_PROFILES, TASK_PRESETS, infer_task_preset, task_selection,
                              conformer_risk_warnings)
from solvent_options import canonical_solvent, SOLVENTS
from nmrflow import CH2_PAIRING_MODES, format_locked_ch2_sites, parse_locked_ch2_carbons, resolve_ch2_pairing
import module_options as mo

ROOT=Path(__file__).resolve().parent
PY=sys.executable
HOME=Path.home()
ENTRIES={'01_submit.sh':'submit','02_status.sh':'status','03_compare.sh':'compare','04_collect.sh':'collect'}
STUDIO_EXPORT_FORMAT = 'confonmr_studio_export'
OPTIONAL_STUDIO_EXPORT_OPTIONS = ('task_preset', 'nmr_methods', 'hbond_profile', 'hbond_reserve_slots', 'sp_freq_window_kcal')
STUDIO_EXPORT_OPTIONS = (
    'solvent', 'charge', 'multiplicity', 'budget_profile', 'cap', 'gfn2_energy_window_kcal',
    'sampling_engine', 'sampling_solvation', 'openconf_enabled', 'opt_engine', 'opt_solvation',
    'modules', 'module_analysis', 'nmr_profile', 'clustering_profile',
) + OPTIONAL_STUDIO_EXPORT_OPTIONS


def settings_text(cfg):
    flags = {branch.get('allow_exploratory', False) for branch in cfg.get('postprocessing', [])}
    exploratory = 'mixed' if len(flags) > 1 else 'true' if True in flags else 'false'
    return '''# NMR中文配置；用文本编辑器修改并保存为UTF-8。
# 候选列表固定在job.json；新增/删除候选请建立新项目。
# 开始计算后，电荷、预算、输出目录等计算条件不能直接修改后续跑。
[方案]
# coarse 的 GFN2/DFT 为 0.3 kcal/mol / 0.2 Å、300 K；fine 为 0.2 kcal/mol / 0.1 Å、350 K。
# GFN-FF 超帧粗聚类使用独立阈值。聚类档位与 DFT 构象预算分别设置。
clustering_profile = {clustering_profile}
# legacy_pcm_g09=IEFPCM+G09Defaults（默认）；
# pcm_g16=PCM+G16默认值；smd_g16=SMD+G16默认值。
# 此选项仅用于NMR屏蔽步骤。
nmr_profile = {nmr_profile}
# ORCA单点(CPCM)、启用CPCM的优化/频率与NMR 01–03共用；04保持气相。
# 可选 {solvent_names}。
solvent = {solvent}
# 优化/频率可选 gaussian / orca_b97_3c / orca_r2scan_svp / orca_r2scan3c。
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
# 核数同步用于单节点资源申请；Gaussian为总内存，ORCA为每进程内存。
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
# 后处理标定档 official 或 b97_3c_stx150
calibration = {calibration_name}
# 排除可交换氢，保留持续螯合的酚羟基。false 仅预警。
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


def publish_overview(project, cfg):
    warnings = conformer_risk_warnings(cfg, project)
    atomic_text(project/'计算方案.md', overview(cfg, warnings))
    for warning in warnings:
        print(warning, flush=True)


def install_entries(project,workflow,python=None):
    for name,action in ENTRIES.items():
        script='''#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\\n\\t'
PROJECT_DIR="$(cd -- "$(dirname -- "${{BASH_SOURCE[0]}}")" && pwd)"
readonly PROJECT_DIR
exec {python} "$PROJECT_DIR/workflow/project_console.py" {action} "$PROJECT_DIR" "$@"
'''.format(python=shlex.quote(python or PY),action=action)
        note = {'compare':'# 自动检查所有实验表后逐一比较；仅检查用：bash 03_compare.sh --check-only\n', 'collect':'# 收集所有已完成样品及历史比较结果，不提交计算。\n'}.get(action, '')
        script=script.replace('set -Eeuo pipefail',note+'set -Eeuo pipefail')
        atomic_text(project/name,script);(project/name).chmod(0o755)


def manifest(project,workflow):
    files=[p for p in workflow.rglob('*') if p.is_file() and p.name not in ('submissions.tsv', SUBMISSION_UNCERTAIN)
           and not {'__pycache__', '.local_jobs'}.intersection(p.relative_to(workflow).parts)]
    atomic_text(project/'程序版本SHA256.json',json.dumps({str(p.relative_to(workflow)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)},ensure_ascii=False,indent=2)+'\n')


def _freeze_run_wrappers(workflow, scheduler):
    marker = r"(?m)^readonly WORKFLOW_HOME='__PROJECT_WORKFLOW__'$"
    wrappers = {'pbs': 'run_nmr.pbs', 'slurm': 'run_nmr.slurm', 'local': 'run_nmr.local.sh'}
    for kind, name in wrappers.items():
        path = workflow/name
        if kind not in ('pbs', scheduler) and not path.exists():
            continue  # Other scheduler wrappers are optional in a PBS-only release.
        text = path.read_text(encoding='utf-8')
        text, count = re.subn(marker, lambda _: 'readonly WORKFLOW_HOME='+shlex.quote(str(workflow)), text)
        if count != 1:
            raise ValueError('程序路径格式已改变，请检查 '+name)
        # The tree is still being prepared; writing in place keeps the template's mode.
        path.write_text(text, encoding='utf-8', newline='\n')


def prepare(project,structures,charge=0,multiplicity=1,cap=None,nmr_profile='legacy_pcm_g09',clustering_profile='coarse',modules=None,module_analysis=None,solvent='chloroform',budget_profile='rigid',opt_engine='orca_b97_3c',opt_solvation='none',sampling_engine='crest_gff_gfn2',sampling_solvation='alpb',openconf_enabled=True,gfn2_energy_window_kcal=None,experiment=None,task_preset=None,nmr_methods=None,*,pdb_companions=(),hbond_profile='off',hbond_reserve_slots=None,sp_freq_window_kcal=None,calibration=calibration_profiles.DEFAULT):
    if nmr_profile not in NMR_PROFILES or clustering_profile not in CLUSTERS:raise ValueError('无效方案，尚未建立项目')
    project=Path(project).resolve()
    if project==ROOT.resolve() or ROOT.resolve() in project.parents:
        raise ValueError('项目必须建在程序目录外，防止递归复制；建议建在个人主目录下')
    if project.exists():raise ValueError('项目目录已经存在，请换一个新名字：'+str(project))
    structures=[Path(p).resolve() for p in structures]
    if not structures or not all(p.is_file() for p in structures):raise ValueError('未找到明确指定的输入结构')
    if hbond_profile == 'polyol':
        from polyol import DEFAULT_CAP, DEFAULT_WINDOW
        cap = DEFAULT_CAP if cap is None else cap
        gfn2_energy_window_kcal = DEFAULT_WINDOW if gfn2_energy_window_kcal is None else gfn2_energy_window_kcal
        if task_preset is None and nmr_methods is None and (modules or {}).get('base') != 'conformers':
            nmr_methods = ['02', '03']
        if '02' in task_selection(task_preset, nmr_methods, modules, module_analysis)['methods']:
            modules = {'dp5': True, **(modules or {})}
    elif hbond_profile != 'off':
        raise ValueError('hbond_profile must be off or polyol')
    task = task_selection(task_preset, nmr_methods, modules, module_analysis)
    needs_workbooks = task['modules']['base'] == 'nmr'
    if len(structures)==1 and needs_workbooks:
        checks = [name for key, name in (('dp5', 'DP5'), ('ann_pra', 'ANN-PRA')) if task['modules'][key]]
        print('单候选报告会列出可用的位移误差。已选独立质检为 '+('、'.join(checks) or '无')+'。')
    site=load_site()
    missing=missing_resources(site,needs_workbooks)
    if missing:raise ValueError('外部资源缺少：'+', '.join(missing))
    project.mkdir(parents=True)
    try:
        initialize(project, structures, charge, multiplicity)
        for pdb in pdb_companions:
            shutil.copy2(pdb, project/'inputs'/(candidate_id(pdb.stem)+'.pdb'))
        wf=project/'workflow'
        shutil.copytree(ROOT,wf,ignore=shutil.ignore_patterns(
            '__pycache__', '*.pyc', 'legacy_original', 'submissions.tsv', SUBMISSION_UNCERTAIN, '.local_jobs',
            '.git', '.site-resources',
            '.history', '.venv', '.validation-wheels', 'confonmr-resources', '.pytest_cache',
            'pytest-cache-files-*', 'owner_only', '_preview_*', 'VALIDATION_*.json', 'VALIDATION_*.log'))
        install_resources(site,wf,needs_workbooks)
        atomic_text(wf/'config/cluster.json',json.dumps(site,ensure_ascii=False,indent=2)+'\n')
        atomic_text(wf/'cluster_runtime.sh',runtime_text(site))
        _freeze_run_wrappers(wf, site['scheduler']['type'])
        cfg=json.loads((project/'job.json').read_text(encoding='utf-8'))
        cfg.update((key, value) for key, value in site.get('defaults', {}).items() if key in JOB_DEFAULT_FIELDS)
        if budget_profile not in BUDGET_PROFILES and budget_profile != 'custom':
            raise ValueError('无效构象预算档位：'+str(budget_profile))
        preset = BUDGET_PROFILES.get(budget_profile, {'max_conformers': 10, 'gfn2_energy_window_kcal': 5.0})
        custom_override = (cap is not None) or (gfn2_energy_window_kcal is not None) or (budget_profile == 'custom')
        cfg['output']='过程文件';cfg['output_layout']='direct_v1'
        cfg['budget_profile']='custom' if custom_override else budget_profile
        cfg['max_conformers']=preset['max_conformers'] if cap is None else int(cap)
        cfg['gfn2_energy_window_kcal']=preset['gfn2_energy_window_kcal'] if gfn2_energy_window_kcal is None else float(gfn2_energy_window_kcal)
        cfg['opt_engine']=opt_engine
        cfg['opt_solvation']=opt_solvation
        cfg['coupling_mode']='bally_du4'
        cfg['software']=dict(site['software'])
        cfg['sampling_engine']=sampling_engine
        cfg['sampling_solvation']=sampling_solvation
        cfg['sampling_tier']='auto'
        cfg['sampling_gfn2_max_frames']=200
        cfg['sampling_auto_fallback']=True
        cfg['sp_before_freq']=True
        from polyol import DEFAULT_SP_WINDOW
        cfg['sp_freq_window_kcal'] = (sp_freq_window_kcal if sp_freq_window_kcal is not None else
                                     DEFAULT_SP_WINDOW if hbond_profile == 'polyol' else 3.5)
        cfg['nmr_min_weight']=0.02
        cfg['nmr_energy_window_kcal']=3.0
        cfg['openconf']={'enabled':bool(openconf_enabled),'max_out':50,'random_seed':64281,'preset':'ensemble'}
        cfg['allow_cross_class_candidates']=True
        cfg['ch2_pairing']='shift_rank'
        cfg['locked_ch2_sites']=[]
        cfg['auto_swap_diastereotopic']=False
        cfg['exclude_exchangeable_h']=True
        cfg['calibration']=calibration
        cfg['auto_assign_unassigned']=False
        cfg.update(task)
        cfg['solvent']=canonical_solvent(solvent)
        if hbond_profile == 'polyol':
            from polyol import configure
            configure(cfg)
            if hbond_reserve_slots is not None:
                cfg['hbond_reserve_slots'] = hbond_reserve_slots
            nmr_profile = cfg['nmr_profile']
        apply_choices(cfg,nmr_profile,clustering_profile)
        for b in cfg['postprocessing']:b['allow_exploratory']=True
        from nmrflow import validate_config
        validate_config(cfg)
        cfg['task_preset'] = (task_preset if task_preset == 'custom' and nmr_methods is None
                              else infer_task_preset(cfg))
        atomic_text(project/'job.json',json.dumps(cfg,ensure_ascii=False,indent=2)+'\n')
        atomic_text(project/'project.ini',settings_text(cfg))
        publish_overview(project, cfg)
        if len(cfg['candidates']) > 1:
            try:
                from isomer_align import audit_input_hydrogens
                hydrogen_audit = audit_input_hydrogens(project, cfg['candidates'], cfg['charge'])
            except (ImportError, ValueError, RuntimeError) as exc:
                hydrogen_audit = {'status': 'unavailable', 'reason': str(exc)}
            atomic_text(project/'input_hydrogen_alignment.json',
                        json.dumps(hydrogen_audit, ensure_ascii=False, indent=2)+'\n')
            changed = sum(row['different_atom_ids'] and row['kind'] == 'H'
                          for row in hydrogen_audit.get('aligned_groups', []))
            if changed or hydrogen_audit['status'] == 'unavailable':
                print('候选氢编号需复核，详见 input_hydrogen_alignment.json。')
        preview_inputs(project,cfg,wf)
        install_entries(project,wf,site['python']);manifest(project,wf)
        guide=ROOT/'docs/QUICKSTART_V2.md'
        if guide.exists():shutil.copy2(guide,project/'使用说明.md')
        collect(project,False)
        write_module_selection(project,cfg)
        templates={'experiment_j.template.csv':'signal,j_hz,mode,bond_count,du4_class\n',
                   'assignments_j.template.csv':'candidate,signal,atoms_a,atoms_b,du4_class\n',
                   'experiment_noe.template.csv':'signal,intensity,is_reference,ref_distance_angstrom\n',
                   'assignments_noe.template.csv':'candidate,signal,atoms_a,atoms_b\n',
                   'experiment_ecd.template.csv':'wavelength_nm,delta_epsilon\n'}
        for name,text in templates.items():atomic_text(project/name,text)
        if experiment is not None:
            shutil.copyfile(experiment, project/'experiment.csv')
    except BaseException:
        shutil.rmtree(project)
        raise
    version=(project/'workflow/VERSION').read_text(encoding='utf-8-sig').strip()
    print(f'\nConfoNMR {version} 项目已建好：'+str(project)
          +'\n先核对 project.ini 和 计算方案.md，再运行 01_submit.sh 提交。'
          +'\n实验 CSV 可稍后补齐。操作步骤见 使用说明.md。')


def _studio_candidate_path(folder, value, cid, suffix):
    if not isinstance(value, str):
        raise ValueError(f'{cid}: Studio 导出 {suffix} 路径无效')
    relative = Path(value)
    if relative.anchor or '..' in relative.parts or ':' in value:
        raise ValueError(f'{cid}: Studio 导出 {suffix} 路径超出导出目录')
    path = (folder/relative).resolve()
    if folder not in path.parents or path.name != cid+suffix or not path.is_file():
        raise ValueError(f'{cid}: Studio 导出 {suffix} 路径无效或文件缺失')
    return path


def prepare_from_export(project, export_path, *, calibration=None):
    from stereo_enum import MAX_STRUCTURE_BYTES, validate_candidate_blocks

    export_path = Path(export_path).expanduser().resolve()
    data = json.loads(export_path.read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or data.get('format') != STUDIO_EXPORT_FORMAT
            or data.get('version') != 1):
        raise ValueError('不支持的 Studio 导出格式或版本')
    candidates = data.get('candidates')
    if (any(key not in data for key in STUDIO_EXPORT_OPTIONS if key not in OPTIONAL_STUDIO_EXPORT_OPTIONS)
            or not isinstance(candidates, list) or not candidates):
        raise ValueError('Studio 导出缺少建项参数或候选')
    if type(data['charge']) is not int:
        raise ValueError('Studio 导出的 charge 必须为整数')
    folder = export_path.parent
    structures, pdb_companions, seen = [], [], set()
    for candidate in candidates:
        cid = candidate.get('id') if isinstance(candidate, dict) else None
        if not isinstance(cid, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', cid) or cid.casefold() in seen:
            raise ValueError('Studio 导出候选的 ID 无效或重复')
        seen.add(cid.casefold())
        pdb = _studio_candidate_path(folder, candidate.get('input'), cid, '.pdb')
        sdf = _studio_candidate_path(folder, candidate['sdf'], cid, '.sdf') if 'sdf' in candidate else None
        for path in (pdb, sdf):
            if path is not None and path.stat().st_size > MAX_STRUCTURE_BYTES:
                raise ValueError(f'{cid}: Studio 导出结构文件过大')
        validate_candidate_blocks(
            cid, pdb.read_text(encoding='utf-8-sig'),
            sdf.read_text(encoding='utf-8-sig') if sdf else None, data['charge'])
        structures.append(sdf or pdb)
        if sdf:
            pdb_companions.append(pdb)
    experiment = folder/'experiment.csv'
    if data.get('experiment') and not experiment.is_file():
        raise ValueError('Studio 导出缺少 experiment.csv')
    return prepare(project, structures, experiment=experiment if experiment.is_file() else None,
                   pdb_companions=pdb_companions, calibration=calibration or data.get('calibration', 'official'),
                   **{key: data[key] for key in STUDIO_EXPORT_OPTIONS if key in data})


def write_module_selection(project,cfg):
    selection = {'task_preset': cfg.get('task_preset', infer_task_preset(cfg)),
                 'nmr_methods': cfg['methods'], 'modules': mo.options(cfg), 'analysis': mo.analysis(cfg)}
    atomic_text(Path(project)/'模块选择.json',json.dumps(selection,ensure_ascii=False,indent=2)+'\n')


def direct_job_task_edit(project, ini_cfg, job_task):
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


def update_ini_task_details(ini, cfg):
    """Keep user comments and comparison settings when syncing a direct job edit."""
    modules = mo.options(cfg)
    values = {**modules, 'ecd_methods': ','.join(modules['ecd_methods']),
              'task_preset': cfg['task_preset'], 'nmr_methods': ','.join(cfg['methods'])}
    text = ini.read_text(encoding='utf-8-sig')
    pattern = r'(?ms)^[ \t]*\[模块\][^\n]*\n.*?(?=^[ \t]*\[[^\n]+\]|\Z)'
    def update(match):
        section = match.group()
        for key, value in values.items():
            section, count = re.subn(r'(?m)^([ \t]*'+key+r'[ \t]*=[ \t]*)[^\n]*',
                                     lambda m: m[1]+str(value), section)
            if not count:
                section += key+' = '+str(value)+'\n'
        return section
    revised, sections = re.subn(pattern, update, text, count=1)
    atomic_text(ini, revised if sections else text.rstrip()+'\n\n'+mo.settings_text(cfg))


def install_missing_workbooks(workflow):
    site_path = workflow/'config/cluster.json'
    if not site_path.is_file():
        return
    names = [name for name in EXTERNAL_WORKBOOKS if not (workflow/'upstream'/name).is_file()]
    if not names:
        return
    bundle = Path(load_site(site_path)['resource_bundle'])/'upstream'
    missing = [name for name in names if not (bundle/name).is_file()]
    if missing:
        raise ValueError('外部资源缺少：'+', '.join(missing))
    for name in names:
        link_file(bundle/name, workflow/'upstream'/name, copy=True)


def sync(project,write=True,*,submission_locked=False,append_methods=(),dp5=None):
    from nmrflow import output_lock
    if write and not submission_locked:
        with output_lock(Path(project)/'运行日志/提交互斥'):
            return _sync(project,write,append_methods,dp5)
    return _sync(project,write,append_methods,dp5)


def _sync(project,write,append_methods=(),dp5=None):
    project = Path(project).resolve()
    path,cfg,out=load_config(project)
    prior = json.loads(json.dumps(cfg))
    if path.name!='job.json':raise ValueError('这是已有完成项目的计算配置；仅支持查看/整理，不能用新入口覆盖后重新提交')
    ini=Path(project)/'project.ini'
    if not ini.is_file():ini=Path(project)/'项目配置.ini'  # Read-only naming compatibility for tests and earlier snapshots.
    if not ini.is_file():raise ValueError('缺少项目配置；请先通过00_new_project.sh建立项目')
    p=configparser.ConfigParser(interpolation=None);p.read(ini,encoding='utf-8-sig')
    known_calc={'charge','multiplicity','max_conformers','population_coverage','output','cores','memory_gb','orca_maxcore_mb','temperature','pressure'}
    optional_calc={'budget_profile','gfn2_energy_window_kcal','sampling_tier','sampling_gfn2_max_frames','openconf_enabled','sampling_auto_fallback','sampling_ewin','sampling_crest_quick','sp_freq_window_kcal','nmr_min_weight','nmr_energy_window_kcal','hbond_reserve_slots'}
    known_post={'allow_exploratory','assignments','experiment','experiment_pattern','upper_experiment','lower_experiment','upper_assignments','lower_assignments'}
    optional_post={'calibration','allow_cross_class_candidates','auto_swap_diastereotopic','ch2_pairing','locked_ch2_sites','exclude_exchangeable_h','auto_assign_unassigned'}
    if p.has_section('对比'):
        optional_post.update(key for key in p['对比'] if mo.sample_evidence_option(key))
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
    if cfg.get('output_layout')=='direct_v1' and (Path(project)/cfg['output']).resolve() != (Path(project)/'过程文件').resolve():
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
    calibration_profiles.profile_path(cfg)
    cfg.setdefault('exclude_exchangeable_h', True)
    if 'exclude_exchangeable_h' in p['对比']:
        cfg['exclude_exchangeable_h']=p.getboolean('对比','exclude_exchangeable_h')
    if 'auto_assign_unassigned' in p['对比']:
        cfg['auto_assign_unassigned']=p.getboolean('对比','auto_assign_unassigned')
    mo.read_settings(p,cfg)
    direct_edit = '模块' in p and direct_job_task_edit(project,cfg,job_task)
    if direct_edit:
        cfg.update(job_task)
        apply_choices(cfg,cfg['nmr_profile'],cfg['clustering_profile'])
        cfg['task_preset'] = infer_task_preset(cfg)
    if append_methods or dp5 is not None:
        modules = mo.options(cfg)
        if append_methods:
            if modules['conformer_weight'] != 'free_energy':
                raise ValueError('补算 NMR 需要已启用 DFT 自由能精修；快速 GFN2 电子能构象项目需另建 DFT 项目。')
            if set(append_methods) - {'01','02','03','04'}:
                raise ValueError('补算方法仅接受 01、02、03、04。')
            cfg['methods'] = sorted(set(cfg['methods']) | set(append_methods))
            modules['base'] = 'nmr'
            if '04' in append_methods:
                modules['ann_pra'] = True
        if dp5 is not None:
            modules['dp5'] = dp5
        cfg['modules'] = modules
        apply_choices(cfg,cfg['nmr_profile'],cfg['clustering_profile'])
        cfg['task_preset'] = infer_task_preset(cfg)
    exploratory = p.get('对比', 'allow_exploratory').strip().lower()
    for branch in cfg['postprocessing']:
        if exploratory == 'mixed':
            branch['allow_exploratory'] = old_flags.get((branch['kind'], branch['method']), False)
        else:
            branch['allow_exploratory'] = p.getboolean('对比', 'allow_exploratory')
    from nmrflow import (validate_config, calculation_config, is_additive_config_extension,
                         resolve_calculation_paths, candidate_locks, output_lock)
    validate_config(cfg)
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

    extending = check_extensions()
    with ExitStack() as locks:
        if write and (extending or changed or direct_edit) and out.is_dir():
            locks.enter_context(candidate_locks(out, candidate_ids))
            locks.enter_context(output_lock(out, guard_name='.workflow.guard_post'))
            locks.enter_context(output_lock(out))
            extending = check_extensions()
        if prior != json.loads(path.read_text(encoding='utf-8')):
            raise ValueError('job.json 已在同步期间更新，请重新读取并同步')
        if not write:
            if changed or extending or direct_edit:
                raise ValueError('仅检查模式不接受尚未完成的计算条件改动；请核对project.ini与job.json')
            return path,cfg,p
        if (extending or changed) and any((project/name).is_file() for name in
                ('提交记录.json', 'SUBMISSION.json', 'workflow/submissions.tsv')):
            queue_guard(project)
        if mo.options(cfg)['base'] == 'nmr' and (extending or mo.options(prior)['base'] == 'conformers'):
            install_missing_workbooks(project/'workflow')
        atomic_text(path,json.dumps(cfg,ensure_ascii=False,indent=2)+'\n')
        if direct_edit or append_methods or dp5 is not None:
            update_ini_task_details(ini,cfg)
            p.read(ini,encoding='utf-8-sig')
        publish_overview(project, cfg)
        write_module_selection(project,cfg)
        preview_inputs(project,cfg,ROOT)
    return path,cfg,p


def preview_inputs(project,cfg,workflow):
    """Publish exact NMR route choices, without inventing molecular coordinates."""
    from protocol_options import nmr_text, template_method
    folder = Path(project)/'参数预览'
    m = mo.options(cfg)
    methods = cfg['methods'] if m['base'] == 'nmr' else []
    nmr_names = {mid: 'NMR_'+mid+'_模板_含坐标占位符.gjf' for mid in ('01','02','03','04')}
    orca_names = {'ORCA_'+stage+'_模板_含坐标占位符.inp' for stage in ('单点','优化','频率')}
    coupling_names = ['08_coupling_fc.gjf','08_coupling_du4.gjf','08_coupling_shielding.gjf']
    ecd_names = ['07_orca_tem'+mid+'_ecd.inp' for mid in ('01','02','03')] + ['07_tem'+mid+'_ecd.gjf' for mid in ('01','02','03')]
    managed = set(nmr_names.values()) | orca_names | set(coupling_names+ecd_names+['J_模板说明.txt'])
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
            publish('ORCA_频率_模板_含坐标占位符.inp',
                        orca_opt_freq_input(Path(workflow)/'resources/04_orca_freq_tem.inp',cfg))
    for mid in methods:
        from annpra_nmr import NUMBER, TEMPLATE
        source=Path(workflow)/TEMPLATE if mid==NUMBER else Path(workflow)/'resources'/('06_tem'+template_method(mid,cfg)+'_nmr.gjf')
        text=source.read_text(encoding='utf-8')
        if mid!=NUMBER:
            text=nmr_text(text,cfg)
        text=re.sub(r'%mem=.*','%mem={}GB'.format(cfg['memory_gb']),text,flags=re.I)
        text=re.sub(r'%nprocshared=.*','%nprocshared={}'.format(cfg['cores']),text,flags=re.I)
        text=re.sub(r'(?m)^0 1$','{} {}'.format(cfg['charge'],cfg['multiplicity']),text)
        publish(nmr_names[mid],text)
    names=[]
    if m['coupling']:
        names+=['08_coupling_fc.gjf','08_coupling_du4.gjf']
        if coupling_mode(cfg) == 'legacy_dj':
            names.append('08_coupling_shielding.gjf')
        publish('J_模板说明.txt',
                    '[GEOMETRY] 在实际计算时替换为该构象的坐标。\n'
                    '[BASIS] 在实际计算时按该候选元素填入 Gen 基组。\n'
                    '08_coupling_fc.gjf 使用 Bally–Rablen 基组，08_coupling_du4.gjf 使用 DU4 基组。\n')
    if m['ecd']:names+=[('07_orca_tem'+mid+'_ecd.inp' if m.get('ecd_engine','orca')=='orca' else '07_tem'+mid+'_ecd.gjf') for mid in m['ecd_methods']]
    for name in names:
        text=(Path(workflow)/'resources'/name).read_text(encoding='utf-8')
        if '_ecd' in name:text=mo.ecd_text(text,cfg)
        text=re.sub(r'%mem=.*','%mem={}GB'.format(cfg['memory_gb']),text,flags=re.I)
        text=re.sub(r'%nprocshared=.*','%nprocshared={}'.format(cfg['cores']),text,flags=re.I)
        text=re.sub(r'(?m)^0 1$','{} {}'.format(cfg['charge'],cfg['multiplicity']),text)
        publish(name,text)
    for name in managed - written:
        (folder/name).unlink(missing_ok=True)


def queue_guard(project):
    """Fail closed on scheduler outages and reject an active recorded submission."""
    project = Path(project).resolve()
    if submission_uncertain(project):
        raise ValueError(SUBMISSION_WARNING)
    current = project_scheduler_name(project)
    jobs = submission_jobs(project, current)
    meta = {'project': project}
    backends = {}
    unverified = []
    for name in dict.fromkeys((current, *(name for name, _ in jobs))):
        backend = backends[name] = get_backend(name)
        if name == 'local':
            active = backend.active_user_jobs(meta)
            if active:
                raise ValueError('已有作业活动中，拒绝重复提交：'+', '.join(sorted(active)))
            verified = active is not None
        else:
            verified = backend.verify_queue(meta)
        if not verified:
            unverified.append(name)
    unknown = []
    for name, job in sorted(jobs):
        state = backends[name].job_state(job, meta)
        if state in ('queued', 'running'):
            raise ValueError('已有作业活动中，拒绝重复提交：'+job)
        if state != 'finished':
            unknown.append(job)
    if unverified:
        raise ValueError('调度服务无法核实，暂不提交，防止重复作业：'+', '.join(unverified))
    if unknown:
        raise ValueError('无法确认旧作业状态，暂不提交：'+', '.join(unknown))


def submit(project, batch_size=4, *, append_methods=(), dp5=None, foreground=False):
    from nmrflow import output_lock
    with output_lock(Path(project)/'运行日志/提交互斥'):
        return submit_once(project, batch_size, submission_locked=True, append_methods=append_methods,
                           dp5=dp5, foreground=foreground)


def _pending_candidates(project, cfg, out):
    from nmrflow import candidate_complete, resolve_calculation_paths
    expected = {'config': resolve_calculation_paths(cfg, project)}
    pending = []
    for candidate in cfg['candidates']:
        cid = candidate['id']
        run = out/cid
        if candidate_complete(run, expected):
            continue
        if 'task_preset' not in cfg and candidate_complete(run):
            old = json.loads((run/'state.json').read_text(encoding='utf-8'))
            if 'config' not in old.get('identity', {}):
                continue  # Earliest records only reported completion.
        pending.append(cid)
    return pending


def cancel(project, job_id):
    """Cancel only an unambiguous recorded job of this project."""
    project = Path(project).resolve()
    names = [name for name, job in submission_jobs(project, project_scheduler_name(project)) if job == job_id]
    if len(names) != 1:
        raise ValueError('作业号未在本项目登记或存在歧义，未发出取消请求')
    backend = get_backend(names[0])
    meta = {'project': project}
    state = backend.job_state(job_id, meta)
    if state not in ('queued', 'running'):
        raise ValueError('作业已结束或状态无法核实，未发出取消请求：'+job_id)
    backend.cancel_job(job_id, meta)
    print('取消请求已发出，请运行 02_status.sh 核实最终状态：'+job_id)


def _foreground_job_id(project, path, earlier, backend):
    rows = submission_ledger(project)
    if rows[:-1] != earlier or len(rows) != len(earlier) + 1:
        raise ValueError('前台作业缺少唯一的新台账回执；请先核对，不要直接重提')
    _, job_id, config_path = rows[-1]
    recorded_config = Path(config_path)
    if (not recorded_config.is_absolute() or recorded_config.resolve() != path.resolve()
            or any(job_id == row[1] for row in earlier)
            or backend.parse_job_id(job_id) != job_id
            or backend.job_state(job_id, {'project': project}) != 'finished'):
        raise ValueError('前台作业台账回执无法核实；请先核对，不要直接重提')
    return job_id


def submit_once(project, batch_size=4, *, submission_locked=False, append_methods=(), dp5=None,
                foreground=False):
    # A queued job reads job.json later: check the queue BEFORE rewriting it.
    project = Path(project).resolve()
    scheduler = project_scheduler_name(project)
    if foreground and scheduler != 'local':
        raise ValueError('--foreground 仅支持 local 调度器')
    queue_guard(project)
    backend = get_backend(scheduler)
    options = {'append_methods': append_methods, 'dp5': dp5} if append_methods or dp5 is not None else {}
    path,cfg,_=sync(project,submission_locked=submission_locked,**options)
    _,_,out=load_config(project)
    size=max(1,int(batch_size or 1))
    pending=_pending_candidates(project,cfg,out)
    if not pending:raise ValueError('本项目已经计算完成。复看用02，改实验数据用03，不重新提交。')
    batches=[pending[i:i+size] for i in range(0,len(pending),size)]
    restrict_subset = len(pending) < len(cfg['candidates']) or len(batches) > 1
    print('检查配置、软件和输入，通过后提交{}批……'.format(len(batches)),flush=True)
    record = project/'提交记录.json'
    rows = json.loads(record.read_text(encoding='utf-8-sig')) if record.exists() else []
    known_ids = {job for name, job in submission_jobs(project, scheduler) if name == scheduler}
    config_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    submitted=[]
    for group in batches:
        command=['bash',str(ROOT/'submit.sh'),str(path)]
        if restrict_subset:
            command.append(':'.join(group))
        stamp=datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        if foreground:
            earlier = submission_ledger(project)
            r = subprocess.run([*command, '--foreground'], cwd=str(project))
            try:
                job_id = _foreground_job_id(project, path, earlier, backend)
            except ValueError as exc:
                if r.returncode:
                    raise ValueError('前台作业未成功且回执未核实；请先核对运行日志和 submissions.tsv') from exc
                raise
        else:
            r=subprocess.run(command,cwd=str(project),capture_output=True,text=True)
            atomic_text(project/'运行日志'/('submit_'+stamp+'.log'),r.stdout+r.stderr)
            print(r.stdout,end='');print(r.stderr,end='',file=sys.stderr)
            if r.returncode:raise ValueError('检查或提交未成功；先查看运行日志/submit文件，不盲目再次提交')
            matches = re.findall(r'^Submitted ([^\s]+)\.(?:[ \t].*)?$', r.stdout, re.M)
            if len(matches) != 1 or not valid_job_token(matches[0]):
                raise ValueError('提交返回值无法识别；请检查submissions.tsv和队列，禁止直接重提')
            job_id = matches[0]
            if scheduler in ('pbs', 'slurm', 'local') and backend.parse_job_id(job_id) != job_id:
                raise ValueError('提交返回值无法识别；请检查submissions.tsv和队列，禁止直接重提')
        if job_id in known_ids:
            raise ValueError('收到重复作业号，未写入提交记录；请先核对台账和队列：'+job_id)
        known_ids.add(job_id)
        row = {'job_id':job_id,'scheduler':scheduler,'submitted':stamp,'candidates':group,
               'config_sha256':config_sha256}
        if foreground:
            row['foreground_returncode'] = r.returncode
        rows.append(row)
        atomic_text(record,json.dumps(rows,ensure_ascii=False,indent=2)+'\n')
        if foreground and r.returncode:
            raise ValueError('前台作业失败；已记录其已核实回执，请查看运行日志，不要直接重提')
        submitted.append({'job_id':job_id,'candidates':group})
    print('以后运行02_status.sh查看；总日志在运行日志/run_*.log，量化正文在过程文件内独立软件日志。')
    return submitted


def status(project):
    collect(project,False)
    from progress_status import main as live_status
    live_status([str(project),'--html'])
    print('打开计算总览.html，或进入过程文件查看；这不会提交计算。')


def publish_dp5_input_status(project, reason):
    """Publish a status page without pretending that a comparison ran."""
    from html import escape
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    path = Path(project)/'最终结果'/f'DP5_输入待补_{stamp}.html'
    atomic_text(path, '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<title>DP5 输入待补</title><h1>DP5 已启用，但未评分</h1>'
                '<p>'+escape(reason)+'</p><p>本次未生成实验比较报告。补齐数据后重跑 03_compare.sh，无需重跑量化。</p></html>\n')
    print('DP5 输入诊断：'+str(path))
    return path


def compare(project,check_only=False,annpra_only=False,experiment=None,assignments=None,annpra_method='04',auto_assign=False,*,dp5=None,calibration=None):
    if not check_only:queue_guard(project)
    if annpra_only:
        path,cfg,_=load_config(project)
        settings=configparser.ConfigParser(interpolation=None)
        settings.read(Path(project)/'project.ini',encoding='utf-8-sig')
        cfg['calibration']=calibration or settings.get('对比','calibration',fallback=cfg.get('calibration','official'))
        calibration_profiles.profile_path(cfg)
        from annpra_posthoc import run,collect as collect_annpra
        result=run(project,cfg,settings,check_only,experiment,assignments,annpra_method)
        if not check_only:collect_annpra(project)
        return result
    if experiment or assignments or annpra_method!='04':
        raise ValueError('单独指定实验表/ANN-PRA方法时，请同时使用--annpra-only')
    _,cfg,p=sync(project,write=False) if check_only else sync(project)
    if calibration:
        cfg['calibration']=calibration
    if dp5 is not None:
        if dp5 and ('02' not in cfg['methods'] or mo.options(cfg)['base'] != 'nmr'):
            raise ValueError('DP5 需要已有方法 02。缺少 02 时请用 01_submit.sh --append-methods 02 --dp5。')
        cfg['modules'] = dict(mo.options(cfg), dp5=dp5)
    return compare_ready(project, cfg, p, check_only=check_only, auto_assign=auto_assign)


def compare_ready(project, cfg, p, *, check_only=False, auto_assign=False, automatic=False):
    project = Path(project)
    if auto_assign:cfg['auto_assign_unassigned']=True
    from experiment_batch import MissingAssignments, discover, run_batch
    auto_mode=bool(cfg.get('auto_assign_unassigned',False))
    modules = mo.options(cfg)
    if modules['base'] == 'conformers':
        if check_only:
            print('纯构象任务无需实验峰表或原子归属。')
            return {'status': 'no_nmr_experiment', 'samples': []}
        result = export_unpaired_report(project, cfg)
        collect(project, True)
        return result
    waiting = '未找到实验核磁位移表。'
    try:
        samples = discover(project,p,allow_empty=True,require_assignments=not auto_mode)
    except MissingAssignments as exc:
        if not automatic:
            if modules['dp5'] and not check_only:
                publish_dp5_input_status(project, str(exc))
            raise
        samples, waiting = [], str(exc)
    if samples:
        try:
            result=run_batch(project,cfg,p,check_only=check_only)
        except ValueError as exc:
            if not automatic or not str(exc).startswith('实验表检查未通过'):
                raise
            waiting = '实验比较待复核。'+str(exc)
        else:
            if not check_only:
                refresh_modules(project,cfg)
                collect(project,True)
            return result
    if check_only:
        print('没有核磁位移实验表；未执行比较或模块重新导出。')
        return {'status':'no_nmr_experiment','samples':[]}
    if modules['dp5'] and not automatic:
        publish_dp5_input_status(project, '未找到实验核磁位移表，缺少已归属的 ¹³C 峰。')
    result = export_unpaired_report(project, cfg, waiting)
    collect(project, True)
    return result


def publish_unpaired_report(project, output, cfg, waiting):
    from diagnostic_report import build
    modules = mo.options(cfg)
    conformers_only = modules['base'] == 'conformers'
    kind = 'conformers' if conformers_only else 'prediction'
    title = '构象分析' if conformers_only else '计算结果预览'
    results = project/'results'
    results.mkdir(exist_ok=True)
    destination = results/(kind+'_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    with tempfile.TemporaryDirectory(prefix='.'+kind+'_', dir=results) as tmp:
        stage = Path(tmp)/'report'
        if conformers_only:
            from isomer_align import load_candidate_mol

            stage.mkdir()
            ensembles = {}
            for candidate in cfg['candidates']:
                cid = candidate['id']
                manifest = json.loads((output/cid/'conformers.json').read_text(encoding='utf-8'))
                records = [{key: row[key] for key in ('id', 'weight', 'geometry')} for row in manifest['records']]
                representative = max(records, key=lambda row: row['weight'])
                try:
                    mol = load_candidate_mol(output, cid, representative['geometry'],
                                             Path(candidate['input']), cfg.get('charge', 0))
                except (ImportError, ValueError):
                    bonds = []
                else:
                    bonds = [[b.GetBeginAtomIdx()+1, b.GetEndAtomIdx()+1] for b in mol.GetBonds()]
                ensembles[cid] = {'conformers': records, 'bonds': bonds}
            atomic_text(stage/'structure_ensembles.json', json.dumps({
                'mode': 'conformers_only', 'charge': cfg.get('charge', 0), 'candidates': ensembles},
                ensure_ascii=False)+'\n')
        else:
            shutil.copytree(output/'exports', stage)
            atomic_text(stage/'prediction_status.json', json.dumps({'waiting': waiting}, ensure_ascii=False)+'\n')
        for name in ('conformers', 'noe', 'spectra', 'coupling', 'ecd', 'ann_pra'):
            source = output/'module_exports'/name
            if (name == 'conformers' or modules[name]) and source.is_dir():
                shutil.copytree(source, stage/'module_exports'/name,
                                ignore=shutil.ignore_patterns('.*', '*_previous_*', '*.tmp'))
        build(stage, report={'sample': project.name+' · '+title, 'source': str(destination)})
        stage.rename(destination)
    report = destination/'诊断报告.html'
    pointer = '最新_构象报告位置.txt' if conformers_only else '最新_预测报告位置.txt'
    atomic_text(project/'最终结果'/pointer, str(report)+'\n')
    print(title+'诊断报告：'+str(report), flush=True)
    return {'status': 'conformers_only' if conformers_only else 'prediction', 'report': str(report)}


def export_unpaired_report(project, cfg, waiting=None):
    from nmrflow import _export_results, postprocess_lock, resolve_calculation_paths
    config = resolve_calculation_paths(cfg, project)
    output = Path(config['output'])
    with postprocess_lock(output, config['candidates']):
        if mo.options(config)['base'] == 'conformers':
            _export_results(config, output, project, run_dp5=False)
            return publish_unpaired_report(project, output, config, waiting)
        with tempfile.TemporaryDirectory(prefix='.pending_experiment_', dir=project) as empty:
            needed = [str((project/config[key]).resolve()) for key in ('assignments', 'experiment')]
            config.update(experiment=str(Path(empty)/'experiment.csv'), assignments=str(Path(empty)/'assignments.csv'),
                          auto_assign_unassigned=False)
            _export_results(config, output, project, run_dp5=False)
        status_path = output/'exports/comparison_status.json'
        status = json.loads(status_path.read_text(encoding='utf-8'))
        status['needed'] = needed
        atomic_text(status_path, json.dumps(status, ensure_ascii=False, indent=2)+'\n')
        return publish_unpaired_report(project, output, config, waiting)


def automatic_post(project, cfg, output):
    """The final successful batch publishes one report from recorded artifacts."""
    from nmrflow import candidate_complete, digest, output_lock, resolve_calculation_paths
    expected = {'config': resolve_calculation_paths(cfg, project)}
    if not all(candidate_complete(output/c['id'], expected) for c in cfg['candidates']):
        return
    marker = output/'automatic_postprocess.json'
    guard_name = '.workflow.guard_auto_post'
    try:
        with output_lock(output, guard_name=guard_name):
            if not all(candidate_complete(output/c['id'], expected) for c in cfg['candidates']):
                return
            fingerprints = {c['id']: digest(output/c['id']/'conformers.json') for c in cfg['candidates']}
            _, ready, settings = sync(project, write=False)
            scoring = {'calibration': ready.get('calibration', 'official'),
                       'profile_sha256': digest(calibration_profiles.profile_path(ready)),
                       'exclude_exchangeable_h': ready.get('exclude_exchangeable_h', True)}
            if marker.is_file():
                old = json.loads(marker.read_text(encoding='utf-8'))
                legacy_conformers = old.get('result', {}).get('status') == 'conformers_only'
                if (old.get('status') == 'complete' and old.get('manifests') == fingerprints
                        and old.get('scoring') == scoring
                        and (not legacy_conformers or Path(old['result'].get('report') or '.').is_file())):
                    return
            for attempt in range(40):
                try:
                    result = compare_ready(project, ready, settings, automatic=True)
                    break
                except ValueError as exc:
                    if '.workflow.guard_cand_' not in str(exc) or attempt == 39:
                        raise
                    time.sleep(.25)
            atomic_text(marker, json.dumps({'status':'complete', 'manifests':fingerprints, 'scoring':scoring, 'result':result},
                                           ensure_ascii=False, indent=2)+'\n')
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        if guard_name not in str(exc):
            print('自动后处理待重试。可用 03_compare.sh 使用现有产物更新：'+str(exc), file=sys.stderr)


def refresh_modules(project,cfg):
    from nmrflow import postprocess_lock
    c=json.loads(json.dumps(cfg));out=(Path(project)/c['output']).resolve();c['output']=str(out)
    for candidate in c['candidates']:candidate['input']=str((Path(project)/candidate['input']).resolve())
    with postprocess_lock(out, c['candidates']):
        from conformer_exports import export_all
        export_all(c,out)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','submit','status','compare','collect','cancel']);p.add_argument('project',nargs='?');p.add_argument('--inputs',nargs='+');p.add_argument('--charge',type=int,default=0);p.add_argument('--multiplicity',type=int,default=1);p.add_argument('--cap',type=int,default=None)
    p.add_argument('--from-export', type=Path, help='prepare：从 Studio 的 studio_export.json 导入建项参数')
    p.add_argument('--budget-profile',choices=list(BUDGET_PROFILES)+['custom'],default='rigid',help='构象预算档位：ultra_rigid(4.0,6) / rigid(5.0,10) / flexible(5.0,15) / very_flexible(6.0,25) / custom')
    p.add_argument('--gfn2-window',type=float,default=None,help='自定义GFN2能量窗口(kcal/mol)，留空按档位')
    p.add_argument('--opt-engine',choices=['orca_b97_3c','orca_r2scan_svp','orca_r2scan3c','gaussian'],default='orca_b97_3c',help='几何优化与频率引擎：默认orca_b97_3c')
    p.add_argument('--opt-solvation',choices=['none','cpcm'],default='none',help='几何优化溶剂化：none(气相)或cpcm')
    p.add_argument('--hbond-profile', choices=['off', 'polyol'], default='off', help='启用多氢键分层选帧及 CPCM 几何配置')
    p.add_argument('--hbond-slots', type=int, help='多氢键构象的补充名额，默认上限的三分之一')
    p.add_argument('--sp-freq-window', type=float, help='CPCM 单点能到频率的相对能量窗，多氢键默认 4.0 kcal/mol')
    p.add_argument('--nmr-profile',choices=list(NMR_PROFILES),default='legacy_pcm_g09')
    p.add_argument('--solvent',default='chloroform',help='ORCA/NMR01–03及CREST ALPB共用溶剂；默认chloroform，04保持气相')
    p.add_argument('--sampling-engine',choices=['crest_gff_gfn2','crest_gfn2_quick'],default='crest_gff_gfn2',help='构象采样引擎：默认crest_gff_gfn2')
    p.add_argument('--sampling-solvation',choices=['alpb','none'],default='alpb',help='CREST采样隐式溶剂：alpb(默认)或none(气相)')
    p.add_argument('--no-openconf',action='store_true',help='关闭OpenConf <=50帧轻量并池补漏')
    p.add_argument('--clustering-profile',choices=list(CLUSTERS),default='coarse')
    p.add_argument('--task-preset',choices=[*TASK_PRESETS,'custom'])
    p.add_argument('--nmr-methods',help='NMR方法编号，逗号分隔，例如 01,03')
    p.add_argument('--append-methods',help='submit 时保留旧方法并追加指定方法，例如 02 或 02,03')
    p.add_argument('--base',choices=['nmr','conformers'])
    p.add_argument('--conformer-weight',choices=['free_energy','gfn2_energy'])
    p.add_argument('--coupling',action='store_true',default=None);p.add_argument('--ecd',action='store_true',default=None)
    p.add_argument('--ann-pra',action='store_true',default=None,help='建项时增加第04套核磁及ANN-PRA，单候选建议开启')
    dp5_flags = p.add_mutually_exclusive_group()
    dp5_flags.add_argument('--dp5', dest='dp5', action='store_true', default=None, help='选择 DP5；需要方法 02，出报告前评分')
    dp5_flags.add_argument('--no-dp5', dest='dp5', action='store_false', help='关闭 DP5，即使预设默认启用')
    p.add_argument('--top-n',type=int,default=6)
    p.add_argument('--check-only',action='store_true',help='仅检查核磁实验表和原子归属，用于compare')
    p.add_argument('--annpra-only',action='store_true',help='只用已有屏蔽做ANN-PRA后期比较，不提交计算')
    p.add_argument('--experiment',help='ANN-PRA后期比较的实验CSV；不填则扫描现有实验表')
    p.add_argument('--assignments',help='与--experiment配套的原子归属CSV')
    p.add_argument('--annpra-method',choices=['01','02','04'],default='04',help='ANN-PRA已有屏蔽分支，默认04；01/02为显式外推')
    p.add_argument('--auto-assign',action='store_true',dest='auto_assign',help='缺assignments.csv时按SELF-02单调排序自动归属后比较')
    p.add_argument('--batch-size',type=int,default=4,dest='batch_size',help='提交时每批候选数，默认4；候选更多时拆成多作业并发')
    p.add_argument('--foreground',action='store_true',help='submit：local 在前台逐批运行')
    p.add_argument('--job-id',help='cancel：本项目登记的完整作业号')
    p.add_argument('--calibration', choices=calibration_profiles.PROFILES, help='建项标定档，或本次比较临时覆盖 INI')
    a=p.parse_args()
    if a.calibration and a.action not in ('prepare', 'compare'):
        p.error('--calibration 仅用于 prepare / compare')
    if a.append_methods is not None and (a.action != 'submit' or not a.append_methods.strip()):
        p.error('--append-methods 仅用于 submit，需指定至少一个方法编号')
    if a.foreground and a.action != 'submit':
        p.error('--foreground 仅用于 submit')
    if (a.action == 'cancel') != (a.job_id is not None):
        p.error('cancel 需要 --job-id；其他动作不使用此选项')
    if a.from_export:
        if a.action != 'prepare' or not a.project or a.inputs:
            p.error('--from-export 需要 prepare 和新项目目录，且与 --inputs 互斥')
        return prepare_from_export(a.project, a.from_export, calibration=a.calibration)
    if a.action=='prepare':
        if a.project and a.inputs:
            m = {key: getattr(a, key) for key in ('base','conformer_weight','coupling','ecd','ann_pra','dp5')
                 if getattr(a, key) is not None}
            methods = ([mid.strip() for mid in a.nmr_methods.split(',')] if a.nmr_methods else []
                       ) if a.nmr_methods is not None else None
            return prepare(a.project,a.inputs,a.charge,a.multiplicity,a.cap,a.nmr_profile,a.clustering_profile,m,{'top_n':a.top_n},solvent=a.solvent,budget_profile=a.budget_profile,opt_engine=a.opt_engine,opt_solvation=a.opt_solvation,sampling_engine=a.sampling_engine,sampling_solvation=a.sampling_solvation,openconf_enabled=(not a.no_openconf),gfn2_energy_window_kcal=a.gfn2_window,task_preset=a.task_preset,nmr_methods=methods,hbond_profile=a.hbond_profile,hbond_reserve_slots=a.hbond_slots,sp_freq_window_kcal=a.sp_freq_window,calibration=a.calibration or calibration_profiles.DEFAULT)
        project=input('新项目英文名称（例如NMR_Molecule_20261013）：').strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]+',project):raise ValueError('项目名称只能含英文、数字、下划线或短横线')
        folder=Path(input('已上传PDB所在目录：').strip()).expanduser();files=sorted(folder.glob('*.pdb'))
        if not files:raise ValueError('目录中没有.pdb文件')
        print('将只使用以下结构：\n'+'\n'.join(str(x) for x in files))
        if input('确认这些是全部候选？输入yes：').strip().lower()!='yes':raise ValueError('未确认，不建立项目')
        charge=int(input('总电荷[默认0]：') or 0);multi=int(input('自旋多重度[默认1]：') or 1)
        base=input('基础模块：0现有核磁（默认）；1单独构象：').strip() or '0'
        if base not in ('0','1'):raise ValueError('基础模块应为0或1')
        weight='free_energy'
        if base=='1':
            value=input('构象布居：1快速GFN2电子能；2精修自由能（默认）：').strip() or '2'
            if value not in ('1','2'):raise ValueError('布居选项应为1或2')
            weight={'1':'gfn2_energy','2':'free_energy'}[value]
        budget_choice=input('构象预算档位：1极刚性(4.0 kcal/mol, 上限6)；2刚性(5.0 kcal/mol, 上限10，默认)；3柔性(5.0 kcal/mol, 上限15)；4高柔性(6.0 kcal/mol, 上限25)：').strip() or '2'
        if budget_choice not in ('1','2','3','4'):raise ValueError('构象预算选项应为1–4')
        budget_profile={'1':'ultra_rigid','2':'rigid','3':'flexible','4':'very_flexible'}[budget_choice]
        cap_raw=input('自定义最大优化构象数[直接回车按档位，0全部；快速档不使用]：').strip()
        cap=int(cap_raw) if cap_raw else None
        top_n=int(input('导出前几个构象坐标与比例[默认6]：') or 6)
        coupling=ecd=ann_pra=dp5=False
        def yes_no(prompt, default='n'):
            value=input(prompt).strip().lower() or default
            if value not in ('y','n'):raise ValueError('附加模块选项应为y或n')
            return value=='y'
        if weight=='free_energy':
            if len(files)==1 and base=='0':
                print('只有一个候选：建议下面的耦合常数和ANN-PRA两项都选y；各自会增加量化计算。')
            coupling=yes_no('增加2耦合常数（Bally–Rablen + DU4 CH₂）模块？y/n[默认n]：')
            ecd=yes_no('增加3圆二色谱ECD模块？y/n[默认n]：')
        if base=='0':
            ann_pra=yes_no('增加ANN-PRA单候选判读及第4套核磁？y/n[默认n]：')
            dp5=yes_no('开启 DP5 单候选核对（复用方法 02）？y/n[默认n]：')
        solvent='chloroform'
        opt_engine='orca_b97_3c'
        opt_solvation='none'
        if weight=='free_energy':
            opt_choice=input('几何优化与频率引擎：1 ORCA B97-3c(更快，默认)；2 ORCA r2SCAN/def2-SVP-D4；3 ORCA r2SCAN-3c；4 Gaussian B3LYP-D3BJ/6-31G*：').strip() or '1'
            if opt_choice not in ('1','2','3','4'):raise ValueError('优化引擎选项应为1–4')
            opt_engine={'1':'orca_b97_3c','2':'orca_r2scan_svp','3':'orca_r2scan3c','4':'gaussian'}[opt_choice]
            if opt_engine in ('orca_b97_3c','orca_r2scan_svp','orca_r2scan3c'):
                osolv=input('优化溶剂设置：1 气相(默认)；2 CPCM跟随共用溶剂：').strip() or '1'
                if osolv not in ('1','2'):raise ValueError('优化溶剂选项应为1或2')
                opt_solvation={'1':'none','2':'cpcm'}[osolv]
            menu=list(SOLVENTS)
            print('共用溶剂（ORCA与NMR 01–03，04仍气相）：'+ '；'.join(str(i)+' '+SOLVENTS[name][0] for i,name in enumerate(menu,1)))
            choice_solvent=input('选择编号或名称[回车默认1 氯仿]：').strip() or '1'
            if choice_solvent.isdigit():
                if not 1<=int(choice_solvent)<=len(menu):raise ValueError('溶剂编号超出范围')
                solvent=menu[int(choice_solvent)-1]
            else:solvent=canonical_solvent(choice_solvent)
        choice=input('聚类档位：1粗分类（旧标准，默认）；2细分类：').strip() or '1'
        if choice not in ('1','2'):raise ValueError('聚类选项应为1或2')
        samp_choice=input('构象采样引擎：1 CREST GFN-FF + GFN2（自动分档，默认）；2 CREST 纯GFN2快筛：').strip() or '1'
        if samp_choice not in ('1','2'):raise ValueError('采样引擎选项应为1或2')
        sampling_engine={'1':'crest_gff_gfn2','2':'crest_gfn2_quick'}[samp_choice]
        solv_choice=input('CREST采样溶剂化：1 ALPB跟随共用溶剂（默认）；2 气相：').strip() or '1'
        if solv_choice not in ('1','2'):raise ValueError('采样溶剂选项应为1或2')
        sampling_solvation={'1':'alpb','2':'none'}[solv_choice]
        openconf_enabled=yes_no('开启OpenConf<=50帧轻量并池补漏？y/n[默认y]：', default='y')
        nmr=input('NMR方案：1旧PCM+G09兼容（默认）；2 PCM+G16；3 SMD+G16探索：').strip() or '1'
        if nmr not in ('1','2','3'):raise ValueError('NMR选项应为1、2或3')
        modules=dict(mo.DEFAULT_MODULES,base={'0':'nmr','1':'conformers'}[base],conformer_weight=weight,coupling=coupling,ecd=ecd,ann_pra=ann_pra,dp5=dp5)
        prepare(Path(load_site()['projects_root'])/project,files,charge,multi,cap,{'1':'legacy_pcm_g09','2':'pcm_g16','3':'smd_g16'}[nmr],{'1':'coarse','2':'fine'}[choice],modules,dict(mo.DEFAULT_ANALYSIS,top_n=top_n),solvent=solvent,budget_profile=budget_profile,opt_engine=opt_engine,opt_solvation=opt_solvation,sampling_engine=sampling_engine,sampling_solvation=sampling_solvation,openconf_enabled=openconf_enabled,calibration=a.calibration or calibration_profiles.DEFAULT)
    else:
        if not a.project:p.error('需要项目目录')
        project=Path(a.project).resolve()
        if a.action=='submit':
            appended = tuple(item.strip() for item in a.append_methods.split(',')) if a.append_methods else ()
            options = {'append_methods': appended, 'dp5': a.dp5} if appended or a.dp5 is not None else {}
            if a.foreground:
                options['foreground'] = True
            submit(project,a.batch_size,**options)
        elif a.action=='cancel':cancel(project,a.job_id)
        elif a.action=='status':status(project)
        elif a.action=='compare':compare(project,a.check_only,a.annpra_only,a.experiment,a.assignments,a.annpra_method,a.auto_assign,dp5=a.dp5,calibration=a.calibration)
        else:print(json.dumps(collect(project,True),ensure_ascii=False))


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:sys.exit('停止：'+str(exc))
