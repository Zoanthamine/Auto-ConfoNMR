"""Scientific configuration identity, module defaults and atom-pairing rules."""
import copy
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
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
CH2_PAIRING_MODES = ('shift_rank', 'strict_assigned', 'min_mae_legacy')
CH2_SHIFT_CONFIDENCE_PPM = 0.20


def select_primary_method(methods):
    """Pick NMR_acc as the common numbering/audit method when present, else the first sorted method."""
    ordered = sorted(str(m) for m in methods)
    if not ordered:
        raise ValueError('No NMR methods available')
    return 'NMR_acc' if 'NMR_acc' in ordered else ordered[0]


def parse_locked_ch2_carbons(spec):
    """Parse locked CH2 reference carbon labels (e.g. 'C3, C7' or ['C3', 7]) into sorted 1-based ints."""
    if spec is None or spec == '':
        return set()
    if isinstance(spec, str):
        tokens = [tok for tok in re.split(r'[,\s;，；]+', spec.strip()) if tok]
    elif isinstance(spec, (list, tuple, set)):
        tokens = list(spec)
    else:
        raise ValueError('locked_ch2_sites must be a string or list of carbon labels like C3')
    carbons = set()
    for raw in tokens:
        if isinstance(raw, bool):
            raise ValueError('locked_ch2_sites entries cannot be booleans')
        if isinstance(raw, int):
            idx = raw
        elif isinstance(raw, str):
            text = raw.strip().upper()
            match = re.fullmatch(r'C?([1-9][0-9]*)', text)
            if not match:
                raise ValueError(f'Invalid locked_ch2_sites token: {raw!r}; expected C<id> or <id>')
            idx = int(match.group(1))
        else:
            raise ValueError(f'Invalid locked_ch2_sites token: {raw!r}')
        if idx < 1:
            raise ValueError(f'locked_ch2_sites carbon index must be >= 1: {raw!r}')
        carbons.add(idx)
    return carbons


def format_locked_ch2_sites(spec):
    """Normalize locked CH2 site spec into canonical ['C3', ...] list."""
    return [f'C{idx}' for idx in sorted(parse_locked_ch2_carbons(spec))]


def resolve_ch2_pairing(cfg):
    """Resolve effective CH2 pairing mode with backward compatibility for legacy auto_swap_diastereotopic."""
    mode = cfg.get('ch2_pairing')
    if mode is not None:
        return str(mode).strip().lower()
    if bool(cfg.get('auto_swap_diastereotopic', False)):
        return 'min_mae_legacy'
    return 'shift_rank'


def is_truthy_ch2_lock(value):
    """Validate and interpret optional assignments.csv ch2_lock cell values."""
    text = str(value or '').strip().lower()
    if text in ('', 'false', '0', 'no'):
        return False
    if text in ('true', '1', 'yes', 'locked'):
        return True
    raise ValueError(f'ch2_lock 列只允许留空或 true/false/1/0/yes/no/locked，当前为 {value!r}')


def options(cfg):
    result=copy.deepcopy(DEFAULT_MODULES)
    result.update(cfg.get('modules',{}))
    # Simulated spectra are on by default and only meaningful for an NMR run;
    # a conformers-only project never computes shifts, so the plot is switched
    # off here instead of failing the configuration.
    if result.get('base')!='nmr':
        result['spectra']=False
    return result


def calculation_config(cfg):
    result = base_calculation_config(cfg)
    modules = options(cfg)
    modules.pop('spectra')  # Plotting uses existing shieldings.
    modules.pop('noe')  # Distances use existing geometries and populations.
    modules.pop('dp5')  # Report-time score uses existing method 02 artifacts.
    if not modules['ecd']:
        for key in ('ecd_engine', 'ecd_methods', 'ecd_states', 'ecd_solvent'):
            modules.pop(key)
    else:
        modules['ecd_methods'] = sorted(set(modules['ecd_methods']))
    result['modules'] = modules
    result['methods'] = sorted(set(cfg.get('methods', []))) if modules['base'] == 'nmr' else []
    return result


def base_calculation_config(cfg):
    """Fields shared by the conformer foundation and all spectroscopy stages."""
    return {key: value for key, value in cfg.items()
            if key not in ('methods', 'modules', 'task_preset', 'nmr_methods',
                           'postprocessing', 'experiment', 'assignments', 'module_analysis',
                           'allow_cross_class_candidates', 'auto_swap_diastereotopic',
                           'ch2_pairing', 'locked_ch2_sites',
                           'calibration', 'exclude_exchangeable_h', 'auto_assign_unassigned')}


def is_additive_config_extension(old_cfg, new_cfg):
    old, new = options(old_cfg), options(new_cfg)
    if (base_calculation_config(old_cfg) != base_calculation_config(new_cfg)
            or old['conformer_weight'] != 'free_energy' or new['conformer_weight'] != 'free_energy'
            or (old['base'] != new['base'] and (old['base'], new['base']) != ('conformers', 'nmr'))):
        return False
    old_methods = set(calculation_config(old_cfg)['methods'])
    new_methods = set(calculation_config(new_cfg)['methods'])
    switches = ('ann_pra', 'coupling', 'ecd')
    if not old_methods <= new_methods or any(old[key] and not new[key] for key in switches):
        return False
    ecd_extended = False
    if old['ecd']:
        old_ecd, new_ecd = set(old['ecd_methods']), set(new['ecd_methods'])
        if not old_ecd <= new_ecd or any(old[key] != new[key] for key in ('ecd_engine', 'ecd_states', 'ecd_solvent')):
            return False
        ecd_extended = old_ecd < new_ecd
    return (old['base'] != new['base'] or old_methods < new_methods or ecd_extended
            or any(new[key] and not old[key] for key in switches))


def manifest_matches_config(manifest, cfg):
    return calculation_config(manifest['config']) == calculation_config(cfg)


def resolve_calculation_paths(cfg, directory):
    directory = Path(directory)
    return dict(cfg, output=str((directory/cfg['output']).resolve()),
                candidates=[dict(c, input=str((directory/c['input']).resolve())) for c in cfg['candidates']])
