"""Label-preserving gates and direct-to-representative clustering from the V6.2 probes."""
from functools import lru_cache
import json
import math
from pathlib import Path

import numpy as np
from rdkit import Chem, RDConfig
from rdkit.Chem import ChemicalFeatures, rdDetermineBonds, rdMolDescriptors, rdMolTransforms

from science_runtime import require
from v62_protocol import KCAL

fac = ChemicalFeatures.BuildFeatureFactory(str(Path(RDConfig.RDDataDir)/'BaseFeatures.fdef'))


def edges(m):
    return sorted((tuple(sorted((b.GetBeginAtomIdx(), b.GetEndAtomIdx()))) for b in m.GetBonds()))


def markers(m):
    out = []
    for bond in m.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE:
            continue
        a, b = (bond.GetBeginAtomIdx(), bond.GetEndAtomIdx())
        ends = list(bond.GetStereoAtoms())
        if len(ends) != 2:
            left = [t.GetIdx() for t in m.GetAtomWithIdx(a).GetNeighbors() if t.GetIdx() != b]
            right = [t.GetIdx() for t in m.GetAtomWithIdx(b).GetNeighbors() if t.GetIdx() != a]
            if not left or not right:
                continue
            ends = [min(left), min(right)]
        ids = (ends[0], a, b, ends[1])
        ref = rdMolTransforms.GetDihedralDeg(m.GetConformer(), *ids)
        if not math.isfinite(ref):
            raise ValueError('reference_torsion')
        out.append((ids, ref))
    return out


def stereo(m):
    r = Chem.Mol(m)
    Chem.AssignStereochemistryFrom3D(r, replaceExistingTags=True)
    return (tuple((str(t.GetChiralTag()) for t in r.GetAtoms())), Chem.MolToInchiKey(r))


def check_frame(m, xyz):
    if [r[0] for r in xyz] != [a.GetSymbol() for a in m.GetAtoms()]:
        raise ValueError('atom order')
    copy = Chem.Mol(m)
    cf = copy.GetConformer()
    cf.Set3D(True)
    for k, t in enumerate(xyz):
        if len(t) != 4 or not all((math.isfinite(float(w)) for w in t[1:])):
            raise ValueError('bad xyz')
        cf.SetAtomPosition(k, list(map(float, t[1:])))
    detected = Chem.Mol(copy)
    rdDetermineBonds.DetermineConnectivity(detected)
    conn = edges(m) == edges(detected)
    a, key = stereo(m)
    b, key2 = stereo(copy)
    chiral = a == b
    flips = []
    for ids, ref in markers(m):
        angle = rdMolTransforms.GetDihedralDeg(cf, *ids)
        diff = abs((angle - ref + 180) % 360 - 180)
        if not math.isfinite(diff):
            raise ValueError('nonfinite torsion')
        flips.append(('-'.join((str(i + 1) for i in ids)), ref, angle, diff))
    worst = max([t[-1] for t in flips] + [0.0])
    reason = ','.join((k for k, bad in [('connectivity', not conn), ('chirality', not chiral), ('double_angle', worst > 30.0), ('InChI', key != key2)] if bad))
    return dict(valid=int(not reason), connectivity=int(conn), chiral=int(chiral), key_same=int(key == key2), max_delta=worst, reason=reason, dihedrals=json.dumps(flips, separators=(',', ':')))


def enforce(m, x):
    r = check_frame(m, x)
    if not r['valid']:
        raise ValueError(r['reason'] + ' ' + str(r['max_delta']))
    return r


def coords_num(x):
    return np.array([r[1:] for r in x], dtype=float)


@lru_cache(maxsize=4)
def spec(c):
    m = c
    idx = np.array([a.GetIdx() for a in m.GetAtoms() if a.GetAtomicNum() > 1])
    noH = Chem.RemoveHs(m)
    require([m.GetAtomWithIdx(int(i)).GetSymbol() for i in idx] == [a.GetSymbol() for a in noH.GetAtoms()], 'Heavy atom order changed')
    sym = noH.GetSubstructMatches(noH, uniquify=False, useChirality=True, maxMatches=1024)
    require(0 < len(sym) < 1024, 'Ambiguous heavy-atom symmetry enumeration')
    rings = list(m.GetRingInfo().AtomRings())
    acc = sorted({i for f in fac.GetFeaturesForMol(m, includeOnly='Acceptor') for i in f.GetAtomIds() if m.GetAtomWithIdx(i).GetAtomicNum() in (7, 8, 16)})
    dha = [(a.GetIdx(), u.GetIdx()) for a in m.GetAtoms() if a.GetAtomicNum() in (7, 8, 16) for u in a.GetNeighbors() if u.GetAtomicNum() == 1]
    dm = Chem.GetDistanceMatrix(m)
    pairs = [(d, h, a, int(dm[d, a])) for d, h in dha for a in acc if dm[d, a] >= 3]
    masses = np.array([a.GetMass() for a in m.GetAtoms()])
    return dict(heavy=idx, sym=np.array(sym), rings=rings, acc=acc, dh=dha, pairs=pairs, masses=masses, rot=rdMolDescriptors.CalcNumRotatableBonds(noH), ring=max([len(s) for s in rings] + [0]))


def hbonds(c, x, strict=False):
    xyz = coords_num(x)
    out = []
    for d, h, a, sep in spec(c)['pairs']:
        ah = xyz[a] - xyz[h]
        dh = xyz[d] - xyz[h]
        ha = float(np.linalg.norm(ah))
        da = float(np.linalg.norm(ah - dh))
        if ha > (2.3 if strict else 2.5) or da > (3.2 if strict else 3.5):
            continue
        angle = math.degrees(math.acos(float(np.clip(dh @ ah / (np.linalg.norm(dh) * ha), -1, 1))))
        if angle < (150 if strict else 135):
            continue
        out.append(dict(D=d + 1, H=h + 1, A=a + 1, DA=da, HA=ha, DHA=angle, separation=sep, nonlocal6=int(sep >= 6)))
    return out


def hbkey(c, x, strict=False, far=False):
    return tuple(((a['D'], a['A']) for a in hbonds(c, x, strict) if not far or a['nonlocal6']))


def inertia(c, x):
    m = spec(c)['masses']
    a = coords_num(x)
    a -= np.average(a, axis=0, weights=m)
    mat = a.T @ (a * m[:, None])
    return np.linalg.eigvalsh(np.trace(mat) * np.eye(3) - mat)


def bestalign(c, x, y):
    d = spec(c)
    X = coords_num(x)
    Y = coords_num(y)
    h = d['heavy']
    sym = d['sym']
    A = X[h]
    B = Y[h]
    a0 = A.mean(axis=0)
    b0 = B.mean(axis=0)
    a = A - a0
    b = B - b0
    H = np.einsum('mi,nmj->nij', a, b[sym])
    u, w, v = np.linalg.svd(H)
    u[:, :, -1] *= np.sign(np.linalg.det(u @ v))[:, None]
    r = u @ v
    E = np.mean(np.sum((a @ r - b[sym]) ** 2, axis=2), axis=1)
    k = int(E.argmin())
    return (float(E[k] ** 0.5), r[k], b0 - a0 @ r[k], sym[k])


def compare(c, x, y):
    err, r, t, perm = bestalign(c, x, y)
    q = spec(c)
    h = q['heavy']
    ahash = {int(a) + 1: int(b) + 1 for a, b in zip(h, h[perm])}
    m1 = tuple(sorted(((ahash[u], ahash[v]) for u, v in hbkey(c, x))))
    m2 = tuple(sorted(hbkey(c, y)))
    X = coords_num(x)
    Y = coords_num(y)
    yd = {d + 1: [] for d, _ in q['dh']}
    for u, v in q['dh']:
        yd[u + 1].append(Y[v] - Y[u])
    change = max([min((np.linalg.norm((X[v] - X[u]) @ r - g) for g in yd[ahash[u + 1]])) for u, v in q['dh']] + [0.0])
    vx = inertia(c, x)
    vy = inertia(c, y)
    return dict(rms=err, delta_rot=float(np.max(np.abs(vx - vy) / np.minimum(vx, vy))), same_hb=bool(m1 == m2), max_XH_vector_A=float(change))


@lru_cache(maxsize=4)
def torsions(m):
    heavy = lambda i: sorted((a.GetIdx() for a in m.GetAtomWithIdx(i).GetNeighbors() if a.GetAtomicNum() > 1))
    return [(a, b, d, e) for bond in m.GetBonds() for b, d in [(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx())] if min((m.GetAtomWithIdx(t).GetAtomicNum() for t in (b, d))) > 1 for a in heavy(b) if a != d for e in heavy(d) if e != b and e != a]


def desc(c, x):
    if not torsions(c):
        return np.empty(0)
    a, b, d, e = coords_num(x)[np.asarray(torsions(c))].transpose(1, 0, 2)
    u = d - b
    u /= np.linalg.norm(u, axis=1)[:, None]
    v = np.cross(u, a - b)
    z = np.cross(u, e - d)
    return np.degrees(np.arctan2((u * np.cross(v, z)).sum(axis=1), (v * z).sum(axis=1)))


def cluster(c, xs, energy, post=False):
    reps = []
    maps = {}
    phi = {i: desc(c, x) for i, x in xs.items()}
    require(all((np.isfinite(v).all() for v in phi.values())), 'Nonfinite dihedral')
    for i in sorted(xs, key=lambda j: (energy[j], j)):
        rep = i
        for j in reversed(reps):
            if (energy[i] - energy[j]) * KCAL > (0.1 if post else 0.2):
                break
            if abs((phi[i] - phi[j] + 180) % 360 - 180).max(initial=0.0) > (10 if post else 15):
                continue
            z = compare(c, xs[i], xs[j])
            if z['rms'] <= (0.08 if post else 0.15) and z['delta_rot'] <= 0.015 and z['same_hb'] and (z['max_XH_vector_A'] < 0.2):
                rep = j
                break
        if rep == i:
            reps.append(i)
        maps[i] = rep
    require(len(maps) == len(xs) and all((maps[j] == j for j in maps.values())), 'Non-representative cluster assignment')
    return maps
