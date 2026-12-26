from pathlib import Path
from orca7 import parameters as v5_parameters

DEFAULT = 'orca7_stx150_schemeC'
PROFILES = (DEFAULT,)


def profile_path(cfg, root=None):
    if cfg.get('calibration') != DEFAULT:
        raise ValueError('V5 requires '+DEFAULT)
    return Path(root or Path(__file__).parent)/'profiles/v5_orca7/v5_registry.json'


def parameters(cfg, root=None):
    profile_path(cfg, root)
    return v5_parameters(cfg)
