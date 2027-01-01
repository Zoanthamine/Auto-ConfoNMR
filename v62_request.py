"""Shared, data-only choices for V6.2 project forms and private PBS reservations."""
import json
from pathlib import PureWindowsPath
import re

from solvent_options import CREST_ALPB_SOLVENTS
from v62_protocol import CPU_DEFAULT, valid_cores

MODES = ('v62', 'v62_polyol')
FORMAT = 'AutoConfoNMR-PBS-V6.2-1'
FORMAT_CORES = 'AutoConfoNMR-PBS-V6.2-2'
LIMIT = 131072


def options(mode, solvent, n_dft, cores=CPU_DEFAULT):
    if (mode not in MODES or type(solvent) is not str or solvent not in CREST_ALPB_SOLVENTS
            or type(n_dft) is not int or not 1 <= n_dft <= 9999):
        raise ValueError('V6.2 requires a supported ALPB solvent and a positive DFT budget')
    if not valid_cores(cores):
        raise ValueError('Invalid V6.2 core count')
    plan = dict(mode=mode, solvent=solvent, n_dft=n_dft)
    # Keep the original 8-core structure, freeze receipts and project identities.
    if cores != CPU_DEFAULT:
        plan['cores'] = cores
    return plan


def profile(mode):
    if mode not in MODES:
        raise ValueError('Invalid V6.2 mode')
    return 'polyol' if mode == 'v62_polyol' else 'off'


def review(spec):
    return options(spec['mode'], spec['solvent'], spec['n_dft'], spec.get('cores', CPU_DEFAULT))


def portable_candidate(name):
    """Match the portable archive's filename rules before a site reservation."""
    return (type(name) is str and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,23}', name) is not None
            and not PureWindowsPath(name + '.sdf').is_reserved())


def decode(raw):
    """No project paths, external references, commands, arbitrary fields or implicit overrides."""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError('Duplicate fields in PBS plan')
        return obj
    if type(raw) is not bytes or not 0 < len(raw) <= 2*LIMIT:
        raise ValueError('Invalid PBS plan size')
    item = json.loads(raw.decode('utf8'), object_pairs_hook=unique)
    if type(item) is not dict or item.get('format') not in (FORMAT, FORMAT_CORES):
        raise ValueError('Unknown V6.2 plan format')
    extra = {'cores'} if item['format'] == FORMAT_CORES else set()
    if (item.keys() != extra | {'format','candidate','mode','solvent','n_dft','sdf'}
            or not portable_candidate(item['candidate'])
            or type(item['sdf']) is not str):
        raise ValueError('Expected one V6.2 Studio structure and its calculation choices')
    data = item['sdf'].replace('\r\n','\n').encode('utf8')
    if (not 1 <= len(data) <= LIMIT or b'\0' in data or b'\r' in data or data.count(b'$$$$') != 1
            or data.count(b'M  END') != 1 or not data.rstrip().endswith(b'M  END\n$$$$')):
        raise ValueError('Expected one SDF structure without extra records')
    plan = review(item)
    if 'cores' in item:
        # An explicit request stays pinned even for an external v2 plan asking for 8.
        plan['cores'] = item['cores']
    return item['candidate'], data, plan


def check_job(job, plan):
    """Reject drift between the wizard choices and the actual protocol, including its defaults."""
    from v62_protocol import enabled, validate
    if not enabled(job):
        raise ValueError('Missing V6.2 protocol')
    validate(job)
    if not valid_cores(plan.get('cores', CPU_DEFAULT)) or job['cores'] != plan.get('cores', CPU_DEFAULT):
        raise ValueError('The managed V6.2 core count differs from the reviewed plan')
    mode, n = plan['mode'], plan['n_dft']
    poly = profile(mode) == 'polyol'
    if (job['solvent'] != plan['solvent'] or job.get('hbond_profile', 'off') != profile(mode)
            or job['sp_solvation'] != 'smd' or job.get('allow_local_compute')
            or job['modules']['base'] != 'nmr' or job['modules']['conformer_weight'] != 'free_energy'
            or any(job['modules'][k] for k in ('coupling', 'ecd', 'ann_pra', 'dp5'))
            or job['v62'] != dict(N_dft=n, N_sph=max(60,3*n) if poly else max(40,2*n),
                                   loose_opt_window_kcal=4.5, lowE_imag_rescue_kcal=2.5)):
        raise ValueError('Reviewed V6.2 settings differ from the frozen project')
