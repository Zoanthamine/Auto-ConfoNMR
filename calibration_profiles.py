"""Postprocessing calibration. Never mutate the official table or the QC signature."""
import json
import math
from pathlib import Path

DEFAULT = 'b97_3c_stx150'
PROFILES = ('official', 'b97_3c_stx150')


def profile_path(cfg, root=None):
    name = cfg.get('calibration', 'official')
    if name not in PROFILES:
        raise ValueError('Unknown calibration: ' + str(name))
    return Path(root or Path(__file__).parent) / ('calibration.json' if name == 'official' else name + '.json')


def parameters(cfg, root=None):
    path = profile_path(cfg, root)
    table = json.loads(path.with_name('calibration.json').read_text(encoding='utf-8'))
    if path.name != 'calibration.json':
        profile = json.loads(path.read_text(encoding='utf-8'))
        for key, spec in profile['dp4'].items():
            branch = table['dp4'][key]
            if set(spec['stats']) != set(branch['unscaled']):
                raise ValueError('Incomplete calibration for ' + key)
            branch['TMS'] = spec['TMS']
            branch['use_fractional_df'] = True
            for group, stats in spec['stats'].items():
                df = stats['df']
                if not (df > 2 and stats['sd'] > 0 and all(map(math.isfinite, stats.values()))):
                    raise ValueError('Invalid Student scale for ' + group)
                scale = stats['sd'] * math.sqrt((df - 2) / df)
                branch['unscaled'][group] = [stats['mean'], scale, df]
        table['annpra'] = profile['annpra']
    return table
