"""V5 settings shared by the project writer and read-only previews."""
from copy import deepcopy
import math
import re

import calibration_profiles
import module_options
import polyol
import v62_protocol
from protocol_options import (BUDGET_PROFILES, apply_choices, coupling_mode, infer_task_preset,
                              task_selection, validate_choices)
from sampling_chemistry import openconf_max_out
from science_config import ROOT, CH2_PAIRING_MODES, parse_locked_ch2_carbons
from science_formats import ORCA_OPT_ENGINES
from science_runtime import require
from solvent_options import canonical_solvent, crest_alpb_solvent, orca_model


def validate_optimization(cfg):
    opt_engine = cfg.get('opt_engine', 'orca_b97_3c')
    require(opt_engine in ORCA_OPT_ENGINES,'V5 requires an ORCA optimization engine')
    if cfg['methods']:
        require(opt_engine=='orca_b97_3c' and (cfg.get('opt_solvation','none')=='none' or cfg.get('hbond_profile')=='polyol'),
                'V5 STX150 requires gas B97-3c geometry')
    opt_solvation = cfg.get('opt_solvation', 'none')
    require(opt_solvation in ('none', 'cpcm'), 'opt_solvation must be none or cpcm')


def validate_config(cfg, *, root=ROOT):
    v62_protocol.validate(cfg)
    polyol.validate(cfg)
    module_options.validate(cfg)
    require(cfg.get('output_layout') in (None,'direct_v1'), 'Unknown output layout')
    require(all(isinstance(cfg[k],int) and not isinstance(cfg[k],bool)
                for k in ['charge','multiplicity','cores','memory_gb','orca_maxcore_mb','max_conformers']),
            'Charge, multiplicity, resources and conformer cap must be integers')
    require(cfg['cores'] > 0 and cfg['memory_gb'] > 0, 'Invalid resources')
    require(cfg['max_conformers'] >= 0 and cfg['orca_maxcore_mb'] > 0, 'Invalid conformer cap/MaxCore')
    require(cfg['orca_maxcore_mb']*cfg['cores'] < cfg['memory_gb']*1024*.85, 'ORCA MaxCore leaves insufficient memory margin')
    require(0 < cfg['population_coverage'] <= 1, 'Coverage must be (0,1]')
    require(cfg['charge'] == int(cfg['charge']) and cfg['multiplicity'] >= 1, 'Invalid charge/spin')
    canonical_solvent(cfg.get('solvent','chloroform'))
    orca_model(cfg)
    require(all(isinstance(cfg['shermo'][k],(int,float)) and not isinstance(cfg['shermo'][k],bool)
                and math.isfinite(cfg['shermo'][k]) and cfg['shermo'][k]>0 for k in ('T','P')),
            'Invalid thermochemistry state')
    require(cfg['candidates'], 'No candidates supplied')
    validate_optimization(cfg)
    budget_profile = cfg.get('budget_profile', 'custom')
    require(budget_profile in (tuple(BUDGET_PROFILES) + ('custom',)),
            'budget_profile must be one of ' + ', '.join(tuple(BUDGET_PROFILES) + ('custom',)))
    window = cfg.get('gfn2_energy_window_kcal')
    if window is not None:
        require(isinstance(window, (int, float)) and not isinstance(window, bool) and math.isfinite(window) and window > 0,
                'gfn2_energy_window_kcal must be a finite positive number or null')
    if 'sp_before_freq' in cfg:
        require(isinstance(cfg['sp_before_freq'], bool), 'sp_before_freq must be boolean')
    for pos_win in ('sp_freq_window_kcal', 'nmr_energy_window_kcal'):
        val = cfg.get(pos_win)
        if val is not None:
            require(isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0,
                    pos_win + ' must be a finite positive number or null')
    if cfg.get('nmr_min_weight') is not None:
        mw = cfg['nmr_min_weight']
        require(isinstance(mw, (int, float)) and not isinstance(mw, bool) and math.isfinite(mw) and 0 <= mw < 1,
                'nmr_min_weight must be in [0, 1)')
    mode = coupling_mode(cfg)
    require(mode=='JHH_fast','Only JHH_fast is supported')
    sampling_engine = cfg.get('sampling_engine', 'crest_gff_gfn2')
    require(v62_protocol.enabled(cfg) or sampling_engine in ('crest_gff_gfn2', 'crest_gfn2_quick'),
            'sampling_engine must be crest_gff_gfn2 or crest_gfn2_quick')
    sampling_solvation = cfg.get('sampling_solvation', 'alpb')
    require(sampling_solvation in ('alpb', 'none'),
            'sampling_solvation must be alpb or none')
    if sampling_solvation == 'alpb':
        crest_alpb_solvent(cfg)
    sampling_tier = cfg.get('sampling_tier', 'auto')
    require(sampling_tier in ('auto', 'rigid', 'flexible'),
            'sampling_tier must be auto, rigid or flexible')
    if 'sampling_gfn2_max_frames' in cfg and cfg['sampling_gfn2_max_frames'] is not None:
        sgf = cfg['sampling_gfn2_max_frames']
        require(isinstance(sgf, int) and not isinstance(sgf, bool) and sgf >= 0,
                'sampling_gfn2_max_frames must be a non-negative integer')
    if 'sampling_ewin' in cfg and cfg['sampling_ewin'] is not None:
        se = cfg['sampling_ewin']
        require(isinstance(se, (int, float)) and not isinstance(se, bool) and math.isfinite(se) and se > 0,
                'sampling_ewin must be a finite positive number or null')
    if 'sampling_crest_quick' in cfg and cfg['sampling_crest_quick'] is not None:
        require(isinstance(cfg['sampling_crest_quick'], bool), 'sampling_crest_quick must be boolean or null')
    if 'sampling_auto_fallback' in cfg:
        require(isinstance(cfg['sampling_auto_fallback'], bool), 'sampling_auto_fallback must be boolean')
    if 'sampling_fallback_min_ratio' in cfg and cfg['sampling_fallback_min_ratio'] is not None:
        mr = cfg['sampling_fallback_min_ratio']
        require(isinstance(mr, (int, float)) and not isinstance(mr, bool) and math.isfinite(mr) and 0 <= mr <= 1,
                'sampling_fallback_min_ratio must be in [0, 1]')
    for flag in ('allow_cross_class_candidates', 'auto_swap_diastereotopic', 'exclude_exchangeable_h',
                 'auto_assign_unassigned'):
        if flag in cfg:
            require(isinstance(cfg[flag], bool), flag + ' must be boolean')
    if 'ch2_pairing' in cfg and cfg['ch2_pairing'] is not None:
        require(isinstance(cfg['ch2_pairing'], str) and cfg['ch2_pairing'].strip().lower() in CH2_PAIRING_MODES,
                'ch2_pairing must be one of ' + ', '.join(CH2_PAIRING_MODES))
    if 'locked_ch2_sites' in cfg and cfg['locked_ch2_sites'] is not None:
        parse_locked_ch2_carbons(cfg['locked_ch2_sites'])
    if 'openconf' in cfg and cfg['openconf'] is not None:
        oc = cfg['openconf']
        require(isinstance(oc, dict), 'openconf must be a mapping')
        require(isinstance(oc.get('enabled', False), bool), 'openconf.enabled must be boolean')
        openconf_max_out(oc)
        require(isinstance(oc.get('random_seed', 64281), int) and not isinstance(oc.get('random_seed', 64281), bool),
                'openconf.random_seed must be an integer')
        require(isinstance(oc.get('preset', 'ensemble'), str) and bool(oc.get('preset', 'ensemble').strip()),
                'openconf.preset must be a non-empty string')
    validate_choices(cfg)
    parameters = calibration_profiles.parameters(cfg, root)
    branches = set()
    for branch in cfg['postprocessing']:
        kind, method = branch['kind'], branch['method']
        require(kind in ('dp4','dp4plus','sts') and method in cfg['methods'], 'Unknown/disabled postprocessing branch')
        require((kind,method) not in branches, 'Duplicate postprocessing output')
        branches.add((kind,method))
        group = {'dp4':'dp4_classic','dp4plus':'dp4','sts':'sts'}[kind]
        require(branch['parameter_key'] in parameters[group], 'Unknown calibration parameter key')
        require(isinstance(branch.get('allow_exploratory',False),bool), 'allow_exploratory must be a boolean')
    for c in cfg['candidates']:
        require(re.fullmatch(r'[A-Za-z0-9_-]+', c['id']) is not None, 'Unsafe candidate ID')
    require(len(set(c['id'] for c in cfg['candidates'])) == len(cfg['candidates']), 'Duplicate candidate ID')


def project_settings(*, cap=None, nmr_profile="orca7", clustering_profile="coarse",
                     modules=None, module_analysis=None, solvent="chloroform",
                     budget_profile="rigid", opt_engine="orca_b97_3c", opt_solvation="none",
                     sampling_engine="crest_gff_gfn2", sampling_solvation="alpb",
                     openconf_enabled=True, gfn2_energy_window_kcal=None, task_preset=None,
                     nmr_methods=None, hbond_profile="off", hbond_reserve_slots=None,
                     sp_freq_window_kcal=None, calibration=calibration_profiles.DEFAULT):
    """Resolve the selections without a site, destination or software paths."""
    if hbond_profile not in ("off", "polyol"):
        raise ValueError("hbond_profile must be off or polyol")
    layered = hbond_profile == "polyol"
    if layered:
        cap = polyol.DEFAULT_CAP if cap is None else cap
        if gfn2_energy_window_kcal is None:
            gfn2_energy_window_kcal = polyol.DEFAULT_WINDOW
        if task_preset is None and nmr_methods is None and (modules or {}).get("base") != "conformers":
            nmr_methods = ["NMR_fast", "NMR_acc"]
        if "02" in task_selection(task_preset, nmr_methods, modules, module_analysis)["methods"]:
            modules = {"dp5": True, **(modules or {})}
    task = task_selection(task_preset, nmr_methods, modules, module_analysis)
    solvent = canonical_solvent(solvent)
    if solvent == "pyridine" and sampling_solvation == "alpb":
        sampling_solvation = "none"

    if budget_profile not in BUDGET_PROFILES and budget_profile != "custom":
        raise ValueError("无效构象预算档位：" + str(budget_profile))
    preset = BUDGET_PROFILES.get(budget_profile, {"max_conformers": 10, "gfn2_energy_window_kcal": 5.0})
    custom = cap is not None or gfn2_energy_window_kcal is not None
    if sp_freq_window_kcal is None:
        sp_freq_window_kcal = polyol.DEFAULT_SP_WINDOW if layered else 3.5
    settings = dict(
        **task, output="过程文件", output_layout="direct_v1",
        budget_profile="custom" if custom else budget_profile,
        max_conformers=preset["max_conformers"] if cap is None else int(cap),
        gfn2_energy_window_kcal=(preset["gfn2_energy_window_kcal"] if gfn2_energy_window_kcal is None
                                 else float(gfn2_energy_window_kcal)),
        opt_engine=opt_engine, opt_solvation=opt_solvation, coupling_mode="JHH_fast",
        sampling_engine=sampling_engine, sampling_solvation=sampling_solvation,
        sampling_tier="auto", sampling_gfn2_max_frames=200, sampling_auto_fallback=True,
        sp_before_freq=True, sp_freq_window_kcal=sp_freq_window_kcal,
        nmr_min_weight=0.02, nmr_energy_window_kcal=3.0,
        openconf=dict(enabled=bool(openconf_enabled), max_out=50, random_seed=64281, preset="ensemble"),
        allow_cross_class_candidates=True, ch2_pairing="shift_rank", locked_ch2_sites=[],
        auto_swap_diastereotopic=False, exclude_exchangeable_h=True, calibration=calibration,
        auto_assign_unassigned=False, solvent=solvent, nmr_profile=nmr_profile,
        clustering_profile=clustering_profile,
    )
    if layered:
        settings["hbond_profile"] = "polyol"
        if hbond_reserve_slots is not None:
            settings["hbond_reserve_slots"] = hbond_reserve_slots
    if task_preset != "custom" or nmr_methods is not None:
        settings["task_preset"] = infer_task_preset(settings)
    return settings


def project_config(template, settings):
    """Complete a fresh job template without mutating either caller's data."""
    cfg = deepcopy({**template, **settings})
    if cfg.get("hbond_profile") == "polyol":
        polyol.configure(cfg)
    apply_choices(cfg, cfg["nmr_profile"], cfg["clustering_profile"])
    for branch in cfg["postprocessing"]:
        branch["allow_exploratory"] = True
    validate_config(cfg)
    return cfg


def extend_methods(cfg, append_methods, dp5=None):
    """Apply the console's additive method selection to a private configuration."""
    modules = module_options.options(cfg)
    if append_methods:
        if modules["conformer_weight"] != "free_energy":
            raise ValueError("补算 NMR 需要已启用 DFT 自由能精修；快速 GFN2 电子能构象项目需另建 DFT 项目。")
        if set(append_methods) - {"NMR_fast", "NMR_acc", "NMR_ctrl"}:
            raise ValueError("补算仅接受 NMR_fast、NMR_acc、NMR_ctrl。")
        cfg["methods"] = sorted(set(cfg["methods"]) | set(append_methods))
        modules["base"] = "nmr"
    if dp5 is not None:
        modules["dp5"] = dp5
    cfg["modules"] = modules
    apply_choices(cfg, cfg["nmr_profile"], cfg["clustering_profile"])
    cfg["task_preset"] = infer_task_preset(cfg)
