"""The fourth NMR set: gas-phase GIAO mPW1PW91/6-31G(d), method 04.

The ANN-PRA networks are trained on 13C shieldings computed at exactly this level
(upstream `# mPW1PW91/6-31G* nmr g09default` on a fixed geometry, no solvent). A
shielding computed with another functional, basis set or solvent carries a
level-dependent shift pattern - on a real molecule the sp2 carbons move by more
than ten ppm while the sp3 carbons stay put - and the network, which has no input
for the level, reads that pattern as a structural mismatch.

So this set is not separate firewood: it travels with the ANN-PRA switch. Turning
`ann_pra` on adds method 04 to the job (one GIAO single point per representative
conformer, gas phase, no SCRF) and a fourth DP4+ branch on it, which also gives the
DP4+ table a gas-phase column and the simulated spectra a fourth panel.
"""
from __future__ import annotations
import json
import calibration_profiles
from pathlib import Path

NUMBER = '04'
LEVEL = {'functional': 'mPW1PW91', 'solvation': 'Gas Phase', 'basis': '6-31G(d)'}
TEMPLATE = 'resources/09_annpra_nmr.gjf'
SOURCE = '10.1039/c3ob40843d'
SECOND_GENERATION = '10.1021/acs.joc.5b01663'
LIMITATIONS = [
    'The geometry is the workflow DFT geometry (gas B3LYP-D3BJ/6-31G(d)); the networks were'
    ' trained on MM, AM1 and HF/3-21G geometries, so the geometry level still differs.',
    'The shielding level matches the training level (mPW1PW91/6-31G(d), gas phase); the'
    ' reference shieldings are the published ones carried by the network file.',
    'This is the only branch without solvent: the sample was measured in CDCl3, so this set'
    ' drops the solvent shift in exchange for matching the network training level.',
]


def parameter_key():
    """The calibration table key of this level."""
    return '|'.join([LEVEL['functional'], LEVEL['solvation'], LEVEL['basis']])


def reference(cfg=None):
    """TMS reference shieldings of this level, from calibration.json."""
    from nmrflow import ROOT, require
    key = parameter_key()
    parameters = calibration_profiles.parameters(cfg or {}, ROOT)
    params = parameters['dp4'].get(key)
    require(params is not None, 'calibration.json has no entry for '+key)
    tms = params.get('TMS') or {}
    require(isinstance(tms, dict) and {'H', 'C'} <= set(tms),
            'The calibration entry of '+key+' carries no C/H TMS reference')
    return {'kind': 'annpra_nmr_level', 'parameter_key': key,
            'functional': LEVEL['functional'], 'solvation': LEVEL['solvation'],
            'basis': LEVEL['basis'], 'TMS': {'H': float(tms['H']), 'C': float(tms['C'])}}


def checked(cfg):
    """Guard the contract of this module."""
    from nmrflow import require
    require(LEVEL['functional'] and LEVEL['basis'], 'Incomplete ANN-PRA NMR level')
    require(bool(cfg.get('candidates')), 'The fourth NMR set needs at least one candidate')


def _chosen(cfg, output, cid):
    from nmrflow import require
    manifest = Path(output)/cid/'conformers.json'
    require(manifest.is_file(), 'Missing conformer manifest for '+cid+'; finish pending calculations')
    state = json.loads(manifest.read_text(encoding='utf-8'))
    rows = [row for row in state['records'] if row['id'] in state['nmr_ids']]
    require(bool(rows), 'No representative conformer for '+cid)
    import math
    require(all(math.isfinite(row['nmr_weight']) and row['nmr_weight']>=0 for row in rows)
            and abs(sum(row['nmr_weight'] for row in rows)-1.0)<1e-8,
            'Invalid fourth-set ensemble weights for '+cid)
    for row in rows:
        require((row.get('nmr') or {}).get(NUMBER),
                'Conformer '+cid+'/'+row['id']+' has no fourth-set shielding; rerun with ann_pra on')
    return rows


def shielding(cfg, output):
    """Weighted shieldings of the fourth set, per candidate."""
    checked(cfg)
    from nmrflow import require, gaussian_read, rms
    from postprocess import verify_nmr_source
    result = {}
    for candidate in cfg['candidates']:
        chosen = _chosen(cfg, output, candidate['id'])
        totals, identity = {}, None
        for row in chosen:
            log = row['nmr'][NUMBER]
            verify_nmr_source(log, NUMBER)
            parsed = gaussian_read(Path(log), 'nmr')
            require(rms(parsed['geometry'], row['geometry']) < 1e-4,
                    'Fourth-set geometry mismatch for '+candidate['id'])
            current = {atom: element for atom, (element, _) in parsed['shielding'].items()}
            if identity is None:
                identity = current
            require(current == identity, 'Fourth-set atom set mismatch for '+candidate['id'])
            for atom, (element, value) in parsed['shielding'].items():
                totals[atom] = totals.get(atom, 0.0)+row['nmr_weight']*value
        result[candidate['id']] = {atom: (identity[atom], totals[atom]) for atom in totals}
    return result
