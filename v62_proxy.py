"""V6.2 CREST, external xTB, pinned CPU OMol and gas SPH. No implicit downloads."""
import hashlib
import io
import json
import math
from math import pi
from pathlib import Path
import re
import sys
import time

import numpy as np
from rdkit import Chem
from scipy.constants import c, k, h, atomic_mass, R, atm

from science_formats import NUMBER, xyz_read, xyz_text
from science_runtime import command, digest, require, save
from solvent_options import crest_alpb_solvent
from v62_geometry import check_frame, cluster, coords_num, enforce, hbkey
from v62_protocol import KCAL, MODEL_SHA256, check_crest_threads, rank_proxy, stratify


def read_modes(s, n):
    w = [l.split() for l in s.splitlines() if l.split() and l.split()[0].isdigit()]
    if [int(l[0]) for l in w] != list(range(1, 3 * n + 1)):
        raise ValueError('mode_count')
    arr = np.array([float(l[2] if not re.match('^-?\\d', l[1]) else l[1]) for l in w])
    ix = np.argsort(abs(arr))[:6]
    if not np.isfinite(arr).all() or max(abs(arr[ix])) >= 0.1:
        raise ValueError('translation_rotation')
    return np.delete(arr, ix)


def masses_xyz(x, m):
    cr = x - np.average(x, axis=0, weights=m)
    a = cr.T @ (cr * m[:, None])
    return (cr, np.trace(a) * np.eye(3) - a)


def correction(x, m, f, T=298.15):
    """Nonlinear ideal gas, 1 atm. Interpolate entropy only at 100 cm^-1."""
    require(len(f) == 3 * len(m) - 6 and np.isfinite(f).all() and (f.min() > 0), 'Expected 3N-6 positive finite modes')
    _, mom = masses_xyz(x, m)
    I = np.linalg.eigvalsh(mom) * atomic_mass * 1e-20
    require(min(I) > 0, 'Expected nonlinear geometry')
    qt = (2 * pi * m.sum() * atomic_mass * k * T / h ** 2) ** 1.5 * k * T / atm
    qr = np.sqrt(pi * I.prod()) * (8 * pi * pi * k * T / h ** 2) ** 1.5
    nu = f * 100 * c
    u = h * nu / (k * T)
    sh = u / np.expm1(u) - np.log(-np.expm1(-u))
    mu = h / (8 * pi * pi * nu)
    mup = mu / (1 + mu / 1e-44)
    sr = 0.5 * (1 + np.log(8 * pi ** 3 * mup * k * T / h ** 2))
    w = 1 / (1 + (100.0 / f) ** 4)
    s = 4 + np.log(qt * qr) + (w * sh + (1 - w) * sr).sum()
    enthalpy = 4 + (u * (0.5 + 1 / np.expm1(u))).sum()
    return (enthalpy - s) * R * T / 4184


def hb_pattern(cfg, mol, geometry):
    if cfg.get('hbond_profile') == 'polyol':
        from polyol import contact_probes, fingerprint
        return fingerprint(geometry, contact_probes(mol))
    return hbkey(mol, geometry)


def preflight(cfg, *, executing=False):
    require(cfg['sp_solvation'] == 'smd', 'COSMO-RS adapter pending site validation')
    require(sys.platform.startswith('linux'), 'V6.2 SPH requires Linux xTB 6.6.1')
    import os
    import resource
    from importlib.util import find_spec
    xtb = Path(cfg['software']['xtb'])
    require(xtb.is_absolute() and xtb.is_file() and os.access(xtb, os.X_OK),
            'V6.2 requires an absolute Linux xTB executable path')
    model = Path(cfg['software']['mace_model'])
    require(model.is_absolute() and model.is_file() and digest(model) == MODEL_SHA256,
            'Missing or unverified MACE-OMOL-0 model')
    require(find_spec('mace') and find_spec('torch'), 'Missing mace-torch or torch')
    require(resource.getrlimit(resource.RLIMIT_STACK)[0 if executing else 1] == resource.RLIM_INFINITY,
            'V6.2 requires ulimit -s unlimited')


def _memory():
    info = Path('/proc/meminfo').read_text()
    available = int(re.search(r'MemAvailable:\s+(\d+)', info)[1])*1024
    root = Path('/sys/fs/cgroup')
    if (root/'memory.max').exists():
        limit = (root/'memory.max').read_text().strip()
        if limit.isdigit():
            available = min(available, int(limit)-int((root/'memory.current').read_text()))
    require(available >= 4*1024**3, 'Insufficient memory headroom for CPU OMol')


class Omol:
    """Single-frame directed graph. Use only the reviewed release bytes on CPU."""
    def __init__(self, path, cores):
        _memory()
        import torch
        data = Path(path).read_bytes()
        require(hashlib.sha256(data).hexdigest() == MODEL_SHA256, 'Unverified OMol weights')
        torch.set_num_threads(cores)
        require(torch.get_num_threads() == cores, 'OMol thread count differs from project')
        self.model = torch.load(io.BytesIO(data), map_location='cpu', weights_only=False).double().eval()
        require(self.model.heads == ['omol'] and set(self.model.embedding_specs) ==
                {'total_spin', 'total_charge'}, 'Unexpected model head')
        self.model.requires_grad_(False)
        self.elements = list(map(int, self.model.atomic_numbers))

    def predict(self, geom):
        import torch
        _memory()
        numbers = [self.elements.index(Chem.GetPeriodicTable().GetAtomicNumber(a[0])) for a in geom]
        x = coords_num(geom)
        d = np.linalg.norm(x[:, None, :] - x[None, :, :], axis=2)
        np.fill_diagonal(d, np.inf)
        edge = torch.tensor(np.array(np.nonzero(d < float(self.model.r_max))), dtype=torch.long)
        n = len(x)
        require(d.min() > .5 and len(edge[0].unique()) == n, 'Invalid OMol graph')
        z = torch.nn.functional.one_hot(torch.tensor(numbers), num_classes=len(self.elements))
        shifts = torch.zeros((edge.size(1), 3), dtype=torch.float64)
        data = dict(positions=torch.from_numpy(x), node_attrs=z.double(), ptr=torch.tensor([0, n]),
                    edge_index=edge, shifts=shifts, unit_shifts=shifts, batch=torch.zeros(n, dtype=torch.long),
                    pbc=torch.zeros((1, 3), dtype=torch.bool), cell=torch.zeros((3, 3), dtype=torch.float64),
                    total_charge=torch.zeros(1, dtype=torch.float64), total_spin=torch.ones(1, dtype=torch.float64),
                    head=torch.zeros(1, dtype=torch.long))
        with torch.no_grad():
            ev = self.model(data, training=False, compute_force=False)['energy'].item()
        require(math.isfinite(ev), 'Nonfinite OMol energy')
        return ev/27.211386245988


def _stage(directory, argv, files, geom=None, *, cores, crest=False):
    """Bind external inputs and outputs to the existing candidate execution scope."""
    import os
    directory.mkdir(parents=True, exist_ok=True)
    name = 'input.xyz' if crest else 's.xyz'
    log, receipt = directory/'run.log', directory/'receipt.json'
    inp = xyz_text(geom).encode('ascii') if geom is not None else b''
    identity = dict(argv=argv, input_sha256=hashlib.sha256(inp).hexdigest())
    if not receipt.exists():
        require(not any(directory.iterdir()), 'Partial V6.2 stage: '+str(directory))
        if geom is not None:
            (directory/name).write_bytes(inp)
        env = dict(os.environ, LC_ALL='C', CREST_EXTXYZ='0', MKL_NUM_THREADS='1',
                   OMP_NUM_THREADS=f'{cores},1' if crest else str(cores),
                   OPENBLAS_NUM_THREADS='1', OMP_STACKSIZE='512M')
        start = time.monotonic()
        try:
            command(argv, directory, log, env=env)
        except (TimeoutError, ValueError) as exc:
            if crest and (isinstance(exc, TimeoutError) or str(exc).startswith('Command failed (124)')):
                save(directory/'timeout.json', dict(status='timeout', stage='crest_v4'))
            raise
        record = dict(identity, wall_s=time.monotonic()-start,
                      outputs={p: digest(directory/p) for p in ['run.log', *files]})
        if crest:
            record['crest_thread_check'] = 1
        save(receipt, record)
    record = json.loads(receipt.read_text())
    require(all(record[k] == v for k, v in identity.items())
            and (geom is None or (directory/name).read_bytes() == inp)
            and record['outputs'] == {p: digest(directory/p) for p in ['run.log', *files]},
            'Changed V6.2 stage: '+str(directory))
    return log.read_text(errors='replace')


def check_xtb(log):
    require(re.search(r'\bxtb version\s+6\.6\.1(?![.\d])', log, re.I), 'Require Linux xTB 6.6.1')


def read_crest(directory, log, *, cores):
    require(re.search(r'\bVersion\s+3\.1\.0\b', log) and 'CREST terminated normally' in log
            and 'Static metadynamics (sMTD)' in log and 'Genetic crossing (GC)' not in log,
            'Expected CREST 3.1.0 V4 sMTD normal termination without GC')
    check_crest_threads(log, cores, receipt=directory/'receipt.json')
    frames = xyz_read(directory/'crest_conformers.xyz')
    levels = [l.split() for l in (directory/'crest.energies').read_text().splitlines() if l.strip()]
    energies = []
    for label, _ in frames:
        match = re.fullmatch(r'\s*(?:energy\s*=\s*)?('+NUMBER+r')\s*', label, re.I)
        require(match, 'Expected plain Hartree or energy= in --noextxyz')
        energies.append(float(match[1]))
    low = min(energies)
    require(len(levels) == len(frames) and (max(energies)-low)*KCAL <= 6.02, 'Invalid CREST window')
    rows = []
    for i, ((_, geom), energy, level) in enumerate(zip(frames, energies, levels), 1):
        require(len(level) >= 2 and int(level[0]) == i and abs(float(level[1])-(energy-low)*KCAL) < 1e-4,
                'CREST relative energy mismatch')
        rows.append(dict(id=f'c{i:04d}', geometry=geom, crest_energy=energy))
    return rows


def xtb(cfg, directory, geom, kind):
    extra = {'opt': ['--opt', 'normal'], 'gas': [], 'alpb': [], 'sph': ['--bhess', 'normal']}[kind]
    solvent = ['--alpb', crest_alpb_solvent(cfg)] if kind in ('opt', 'alpb') else []
    argv = [cfg['software']['xtb'], 's.xyz', '--gfn', '2', *extra, '--chrg', '0', '--uhf', '0',
            '--norestart', '-P', str(cfg['cores']), *solvent]
    files = {'opt': ['xtbopt.xyz'], 'sph': ['xtbopt.xyz', 'vibspectrum']}.get(kind, [])
    log = _stage(directory, argv, files, geom, cores=cfg['cores'])
    check_xtb(log)
    require('normal termination of xtb' in log.lower(), 'Incomplete xTB '+kind)
    threads = re.findall(r'omp threads\s*:\s*(\d+)\b', log, re.I)
    # Older 8-core receipts may omit this line outside SPH.
    require((threads or cfg['cores'] == 8) and all(t == str(cfg['cores']) for t in threads),
            'xTB thread count differs from project')
    if kind == 'sph':
        require('Biased Numerical Hessian' in log and '--alpb' not in log.lower() and
                'internal GFN2-xTB/ALPB' not in log and bool(threads),
                'Invalid xTB gas SPH')
        return
    if solvent:
        require('alpb' in log.lower() and solvent[1] in log.lower() and 'GFN2-xTB' in log,
                'Expected GFN2/ALPB solvent not confirmed')
    else:
        require('internal GFN2-xTB/ALPB' not in log, 'Unexpected solvation in gas single point')
    if kind == 'opt':
        require('GEOMETRY OPTIMIZATION CONVERGED' in log.upper(), 'xTB optimization failed')
        (label, _), = xyz_read(directory/'xtbopt.xyz')
        match = re.search(r'energy:\s*('+NUMBER+r')', label, re.I)
        require(match and math.isfinite(float(match[1])), 'Missing GFN2 optimized energy')
        return float(match[1])
    values = re.findall(r'TOTAL ENERGY\s+('+NUMBER+r')\s+Eh', log, re.I)
    require(values and math.isfinite(float(values[-1])), 'Invalid xTB energy')
    return float(values[-1])


def sph(cfg, directory, geom, mol):
    xtb(cfg, directory, geom, 'sph')
    (_, opt), = xyz_read(directory/'xtbopt.xyz')
    enforce(mol, opt)
    modes = read_modes((directory/'vibspectrum').read_text(), len(opt))
    if modes.min() < 0:
        return None
    require(modes.min() >= .1, 'Extra near-zero SPH mode')
    masses = np.array([a.GetMass() for a in mol.GetAtoms()])
    term = float(correction(coords_num(opt), masses, modes))
    require(math.isfinite(term), 'Invalid SPH correction')
    return term



def reference(source):
    mols = list(Chem.ForwardSDMolSupplier(io.BytesIO(source.read_bytes()), removeHs=False))
    require(len(mols) == 1 and mols[0] is not None, 'Expected exactly one SDF molecule')
    mol = mols[0]
    require(mol.GetConformer().Is3D() and Chem.GetFormalCharge(mol) == 0 and
            len(Chem.GetMolFrags(mol)) == 1 and
            not any(a.GetTotalNumHs() or a.GetNumRadicalElectrons() or a.GetIsotope()
                    for a in mol.GetAtoms()), 'Expected connected 3D explicit-H neutral closed-shell SDF')
    xyz = [[a.GetSymbol(), *mol.GetConformer().GetAtomPosition(a.GetIdx())] for a in mol.GetAtoms()]
    enforce(mol, xyz)
    return mol, xyz


def gated(mol, rows, key, name, audit, *, pre=False):
    valid, gates = {}, {}
    for r in rows:
        check = check_frame(mol, r['geometry'])
        gates[r['id']] = dict(energy=r[key], reason=check['reason'], max_delta=check['max_delta'])
        if check['valid']:
            valid[r['id']] = r
    audit[name] = dict(gates=gates)
    require(valid, 'All structures rejected at '+name)
    mapping = cluster(mol, {i: r['geometry'] for i, r in valid.items()},
                      {i: r[key] for i, r in valid.items()}, post=not pre)
    audit[name]['representatives'] = mapping
    return [valid[i] for i, j in mapping.items() if i == j]


def sample(cfg, directory, source, timing):
    preflight(cfg, executing=True)
    mol, initial = reference(source)
    tools, p = cfg['software'], cfg['v62']
    cores = cfg['cores']
    check_xtb(_stage(directory/'xtb_version', [tools['xtb'], '--version'], [], cores=cores))
    audit = dict(model_sha256=MODEL_SHA256, settings=p)
    crest = directory/'crest_v4'
    argv = [tools['crest'], 'input.xyz', '--v4', '--gfn2//gfnff', '--chrg', '0', '--uhf', '0',
            '--ewin', '6', '--norestart', '-T', str(cores), '--alpb', crest_alpb_solvent(cfg), '--noextxyz']
    with timing('CREST_B2'):
        log = _stage(crest, argv, ['crest_conformers.xyz', 'crest.energies'], initial, cores=cores, crest=True)
        frames = read_crest(crest, log, cores=cores)
        save(directory/'crest_status.json', dict(status='normal', stage='crest_v4'))
        audit['ensemble_total'] = len(frames)
        starts = gated(mol, frames, 'crest_energy', 'B2', audit, pre=True)
    with timing('GFN2_ALPB'):
        for row in starts:
            folder = directory/row['id']/'opt'
            row['gfn2_energy'] = xtb(cfg, folder, row['geometry'], 'opt')
            (_, row['geometry']), = xyz_read(folder/'xtbopt.xyz')
        pool = gated(mol, starts, 'gfn2_energy', 'GFN2', audit)
    with timing('OMol_solvation'):
        model = Omol(tools['mace_model'], cores)
        for i, row in enumerate(pool):
            geom, folder = row['geometry'], directory/row['id']
            row['hb_pattern'] = hb_pattern(cfg, mol, geom)
            row['gfn2_hb'] = len(row['hb_pattern'])
            row['omol'] = model.predict(geom)
            if not i:
                probe = [[s, -y, x, z] for s, x, y, z in reversed(geom)]
                error = abs(model.predict(probe)-row['omol'])*KCAL
                require(error < .015, 'OMol rotation/permutation check failed')
                audit['invariance_kcal'] = error
            for method in ('alpb', 'gas'):
                row[method] = xtb(cfg, folder/method, geom, method)
            row['proxy_e'] = row['omol'] + (row['alpb']-row['gas'])
        del model
    with timing('SPH_rank'):
        wide = sorted(pool, key=lambda r: (r['proxy_e'], r['id']))[:p['N_sph']]
        for row in wide:
            row['sph_kcal'] = sph(cfg, directory/row['id']/'sph', row['geometry'], mol)
        top, gap = rank_proxy(wide, p['N_dft'])
        if cfg.get('hbond_profile') == 'polyol':
            top, audit['hbond_selection'] = stratify(wide, p['N_dft'], cfg.get('hbond_reserve_slots'))
        audit.update(gap, selected=[r['id'] for r in top],
                     pool=[{k: v for k, v in r.items() if k != 'geometry'} for r in pool])
        save(directory/'proxy_audit.json', audit)
    return mol, top, audit
