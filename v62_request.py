"""Shared, data-only choices for V6.2 project forms and private PBS reservations."""
import json
import re

from solvent_options import CREST_ALPB_SOLVENTS

MODES = ('v62', 'v62_polyol')
FORMAT = 'AutoConfoNMR-PBS-V6.2-1'
LIMIT = 131072


def options(mode, solvent, n_dft):
    if (mode not in MODES or type(solvent) is not str or solvent not in CREST_ALPB_SOLVENTS
            or type(n_dft) is not int or not 1 <= n_dft <= 9999):
        raise ValueError('V6.2 requires a supported ALPB solvent and a positive DFT budget')
    return dict(mode=mode, solvent=solvent, n_dft=n_dft)


def profile(mode):
    if mode not in MODES:
        raise ValueError('Invalid V6.2 mode')
    return 'polyol' if mode == 'v62_polyol' else 'off'


def review(spec):
    return options(spec['mode'], spec['solvent'], spec['n_dft'])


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
    if (type(item) is not dict or item.keys() != {'format','candidate','mode','solvent','n_dft','sdf'}
            or item['format'] != FORMAT or type(item['candidate']) is not str
            or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,23}', item['candidate'])
            or type(item['sdf']) is not str):
        raise ValueError('Expected one V6.2 Studio structure and its calculation choices')
    data = item['sdf'].replace('\r\n','\n').encode('utf8')
    if (not 1 <= len(data) <= LIMIT or b'\0' in data or b'\r' in data or data.count(b'$$$$') != 1
            or data.count(b'M  END') != 1 or not data.rstrip().endswith(b'M  END\n$$$$')):
        raise ValueError('Expected one SDF structure without extra records')
    return item['candidate'], data, review(item)
