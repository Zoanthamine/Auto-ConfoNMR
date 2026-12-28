"""V5 settings shared by the project writer and read-only previews."""
from copy import deepcopy

import calibration_profiles
import module_options
import polyol
from protocol_options import (BUDGET_PROFILES, apply_choices, infer_task_preset,
                              task_selection)
from solvent_options import canonical_solvent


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
    from nmrflow import validate_config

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
