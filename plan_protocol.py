"""Compare a Studio selection with a proposed V5 job, without creating a project."""
from copy import deepcopy
import json
from pathlib import Path

import nmrflow
import orca7
from project_options import extend_methods, project_config, project_settings
from protocol_options import task_selection
from polyol import DEFAULT_CAP
from sampling import DEFAULT_GFN2_MAX_FRAMES, fallback_tier, imtd_options_for
from solvent_options import canonical_solvent
from studio_export import STUDIO_EXPORT_OPTIONS, build_options


SAMPLING = {"sampling_crest_quick", "sampling_gfn2_max_frames", "sampling_ewin",
            "sampling_tier", "sampling_auto_fallback"}
EDITABLE = (set(STUDIO_EXPORT_OPTIONS) | SAMPLING | {"calibration"}) - {"charge"}


def _select_preset(options, name):
    """Mirror Studio's preset switches, retaining ECD state count and solvent."""
    task = task_selection(name)
    modules = options.setdefault("modules", {})
    for key, value in task["modules"].items():
        if key not in ("ecd_states", "ecd_solvent", "ecd_engine"):
            modules[key] = value
    options.update(task_preset=name, nmr_methods=task["methods"])


def _proposal(original, resolved, edits, recommend_polyol):
    if not isinstance(edits, dict) or edits.keys() - EDITABLE:
        raise ValueError("Unknown plan edit")
    if type(recommend_polyol) is not bool:
        raise ValueError("Expected a boolean polyol recommendation")
    for key in ("task_preset", "solvent", "budget_profile", "sampling_engine", "sampling_solvation",
                "opt_engine", "opt_solvation", "nmr_profile", "clustering_profile"):
        if key in edits and (not isinstance(edits[key], str) or not edits[key].strip()):
            raise ValueError(f"Invalid {key} edit")
    options = deepcopy(original)
    if edits.get("task_preset") == "custom":
        options.update(nmr_methods=resolved["methods"], modules=deepcopy(resolved["modules"]))
    elif "task_preset" in edits:
        _select_preset(options, edits["task_preset"])
    for key, value in deepcopy(edits).items():
        if key in ("modules", "module_analysis"):
            if not isinstance(value, dict):
                raise ValueError(f"Invalid {key} edit")
            options.setdefault(key, {}).update(value)
        else:
            options[key] = value
    if recommend_polyol or options.get("hbond_profile") == "polyol":
        for key, forced in (("opt_engine", "orca_b97_3c"), ("opt_solvation", "cpcm"),
                            ("nmr_profile", "orca7")):
            if key in edits and edits[key] != forced:
                raise ValueError(f"Conflicting polyol edit: {key}")
    elif edits.get("hbond_reserve_slots") is not None:
        raise ValueError("hbond_reserve_slots requires polyol")
    if recommend_polyol:
        # Clicking the Studio recommendation also selects standard NMR.
        # Merely asking for the CLI polyol profile does not.
        options.update(hbond_profile="polyol", opt_engine="orca_b97_3c", opt_solvation="cpcm")
        if not options.get("cap"):
            options.update(cap=DEFAULT_CAP, budget_profile="flexible")
        options.setdefault("modules", {})["conformer_weight"] = "free_energy"
        if options.get("task_preset") != "conformers_only":
            _select_preset(options, "standard_nmr")
            options["task_preset"] = "custom"
    return options


def _resolve(template, options, append_methods=()):
    normalized = build_options(options)
    # The console also accepts an explicit SP cutoff without the polyol profile.
    if options.get("sp_freq_window_kcal") is not None and "sp_freq_window_kcal" not in normalized:
        normalized["sp_freq_window_kcal"] = options["sp_freq_window_kcal"]
    base = dict(template, charge=normalized.pop("charge"), multiplicity=normalized.pop("multiplicity"))
    settings = project_settings(**normalized)
    settings.update({key: options[key] for key in SAMPLING if key in options})
    cfg = project_config(base, settings)
    cfg["sp_freq_window_kcal"] = float(cfg["sp_freq_window_kcal"])
    if cfg.get("sampling_ewin") is not None:
        cfg["sampling_ewin"] = float(cfg["sampling_ewin"])
    if append_methods:
        extend_methods(cfg, append_methods)
        nmrflow.validate_config(cfg)
    return cfg


def _sampling(cfg):
    tiers = ("rigid", "flexible") if cfg["sampling_tier"] == "auto" else (cfg["sampling_tier"],)
    gff = cfg["sampling_engine"] == "crest_gff_gfn2"
    stages = {}
    if gff:
        stages["crest_gff"] = {tier: imtd_options_for(cfg, tier) for tier in tiers}
    if not gff or cfg["sampling_auto_fallback"]:
        stages["crest_gfn2"] = {tier: imtd_options_for(cfg, tier, gfn2=True) for tier in tiers}
    return stages


def scientific_settings(cfg):
    """Effective settings for comparison only. Keep the native V5 keys intact."""
    result = nmrflow.calculation_config(cfg)
    for key in ("cores", "memory_gb", "orca_maxcore_mb", "candidates", "output", "output_layout",
                "sampling_crest_quick", "sampling_ewin"):
        result.pop(key, None)
    # A custom budget label matters only through its effect on graph-free
    # tier selection. Above the heavy atom cutoff the fallback is always flexible.
    result.pop("budget_profile", None)
    if cfg["sampling_tier"] == "auto":
        result["fallback_tier"] = fallback_tier(cfg, 0)
    if cfg["sampling_gfn2_max_frames"] is None:
        result["sampling_gfn2_max_frames"] = DEFAULT_GFN2_MAX_FRAMES
    if result["modules"]["ecd"]:
        result["modules"]["ecd_solvent"] = canonical_solvent(cfg["modules"]["ecd_solvent"])
    result["sampling"] = _sampling(cfg)
    result["calibration"] = cfg["calibration"]
    result["calibration_sources"] = {mid: orca7.provenance(cfg["solvent"], mid)
                                     for mid in result["methods"]}
    return result


def _comparison(cfg):
    result = scientific_settings(cfg)
    # Even report-only module switches need review if a preset drops them.
    result.update({"modules." + key: value for key, value in cfg["modules"].items()})
    result.pop("modules")
    result["modules.ecd_methods"] = sorted(cfg["modules"]["ecd_methods"])
    result["modules.ecd_solvent"] = canonical_solvent(cfg["modules"]["ecd_solvent"])
    result["hbond_profile"] = cfg.get("hbond_profile", "off")
    return result


def plan_protocol(options, candidates, resources, *, edits=None, recommend_polyol=False,
                  append_methods=()):
    """Use the imported selection as the baseline. Edits are explicit overlays."""
    if not isinstance(append_methods, (list, tuple)) or not all(isinstance(m, str) for m in append_methods):
        raise ValueError("Expected a sequence of method names")
    template = json.loads(Path(__file__).with_name("job.example.json").read_bytes())
    template.pop("software")
    template.update(candidates=candidates, **resources)
    original = _resolve(template, options)
    proposed = _proposal(options, original, {} if edits is None else edits, recommend_polyol)
    cfg = _resolve(template, proposed, append_methods)

    before, after = _comparison(original), _comparison(cfg)
    changes = []

    def compare(key, left, right, kind):
        if left != right:
            changes.append(dict(field=key, before=left, after=right, kind=kind))

    for key in sorted(before.keys() | after.keys()):
        compare(key, before.get(key), after.get(key), "science")
    # An explicit ALPB request can be overridden even when the old job
    # already used gas. Compare the proposed intent as well as effective jobs.
    if before["sampling_solvation"] == after["sampling_solvation"]:
        compare("sampling_solvation", proposed.get("sampling_solvation", "alpb"),
                cfg["sampling_solvation"], "science")
    compare("budget_profile", original["budget_profile"], cfg["budget_profile"], "normalization")
    if before["modules.ecd_solvent"] == after["modules.ecd_solvent"]:
        compare("modules.ecd_solvent", original["modules"]["ecd_solvent"],
                cfg["modules"]["ecd_solvent"], "normalization")
    if before["sampling_gfn2_max_frames"] == after["sampling_gfn2_max_frames"]:
        compare("sampling_gfn2_max_frames", original["sampling_gfn2_max_frames"],
                cfg["sampling_gfn2_max_frames"], "normalization")
    compare("task_preset", options.get("task_preset", original["task_preset"]),
            cfg["task_preset"], "normalization")
    if original["solvent"] == cfg["solvent"]:
        compare("solvent", options.get("solvent", original["solvent"]), cfg["solvent"], "normalization")
    if before["sampling"] == after["sampling"]:
        for key in ("sampling_crest_quick", "sampling_ewin"):
            compare(key, original.get(key), cfg.get(key), "normalization")
    for key in sorted(cfg["module_analysis"]):
        compare("module_analysis." + key, original["module_analysis"][key],
                cfg["module_analysis"][key], "report")
    return dict(config=cfg, changes=changes, sampling=after["sampling"],
                calibration_sources=after["calibration_sources"])
