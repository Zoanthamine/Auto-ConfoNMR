from pathlib import Path
from orca7 import parameters as v5_parameters
from science_config import ROOT
from science_runtime import require

DEFAULT = 'orca7_stx150_schemeC'
PROFILES = (DEFAULT,)


def profile_path(cfg, root=None):
    if cfg.get('calibration') != DEFAULT:
        raise ValueError('V5 requires '+DEFAULT)
    return Path(root or Path(__file__).parent)/'profiles/v5_orca7/v5_registry.json'


def parameters(cfg, root=None):
    profile_path(cfg, root)
    return v5_parameters(cfg)


def branches(cfg):
    return {branch['method']: branch for branch in cfg['postprocessing'] if branch['kind']=='dp4plus'}


def reference(cfg, method):
    """TMS reference and calibration key of the NMR branch feeding the plot."""
    require(method in branches(cfg), 'Spectrum method is not a postprocessing branch: '+method)
    branch = branches(cfg)[method]
    profiles = parameters(cfg, ROOT)
    group = {'dp4':'dp4_classic','dp4plus':'dp4','sts':'sts'}[branch['kind']]
    params = profiles[group].get(branch['parameter_key'])
    require(params is not None, 'Unknown calibration key '+branch['parameter_key'])
    must = params.get('TMS') or (params.get('reference') or {}).get('TMS')
    require(isinstance(must, dict) and {'H','C'} <= set(must),
            'This calibration entry carries no C/H TMS reference; choose a branch that has one')
    return {'kind': branch['kind'], 'parameter_key': branch['parameter_key'],
            'TMS': {'H': float(must['H']), 'C': float(must['C'])}}
