"""V4.2 CREST iMTD-GC conformer sampling with RDKit chemistry guard and optional OpenConf pool."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from nmrflow import (
    _ManagedFailure,
    _local,
    _local_report,
    _local_sampling,
    _resources,
    command,
    digest,
    ensemble_energy,
    require,
    rms,
    save,
    xyz_read,
    xyz_text,
)

# RDKit FreeSASA carries radii only for these elements; any other atom is left
# unclassified and CalcSASA then dereferences an invalid radius and kills the
# process (observed with a TBS-protected alcohol: "Atom 63 could not be
# classified" followed by SIGSEGV inside openconf's descriptor selection).
FREE_SASA_ELEMENTS = frozenset({'H', 'C', 'N', 'O', 'F', 'P', 'S', 'Cl', 'Se', 'Br', 'I'})

SAMPLING_ENGINES = ('crest_gff_gfn2', 'crest_gfn2_quick')
SAMPLING_SOLVATIONS = ('alpb', 'none')
SAMPLING_TIERS = ('auto', 'rigid', 'flexible')
RIGID_MAX_ROTATABLE = 4
RIGID_MAX_HEAVY_ATOMS = 45
DEFAULT_GFN2_MAX_FRAMES = 200
DEFAULT_FALLBACK_MIN_RATIO = 0.2


def openconf_max_out(settings):
    value = settings.get('max_out', 50)
    require(type(value) is int and 1 <= value <= 50, 'openconf.max_out must be an integer in [1, 50]')
    return value


def sdf_reference(source):
    source = Path(source)
    if source.suffix.lower() == '.sdf':
        return source
    sibling = source.with_suffix('.sdf')
    return sibling if sibling.is_file() else None


def stereo_volume(geom, neighbors):
    a, b, c, d = [geom[i - 1][1:] for i in neighbors]
    x, y, z = [[p[j] - d[j] for j in range(3)] for p in (a, b, c)]
    return (
        x[0] * (y[1] * z[2] - y[2] * z[1])
        - x[1] * (y[0] * z[2] - y[2] * z[0])
        + x[2] * (y[0] * z[1] - y[1] * z[0])
    )


def pdb_stereocenters(source, geom):
    lines = source.read_text(encoding='utf-8', errors='replace').splitlines()
    atoms = [s for s in lines if s.startswith(('ATOM  ', 'HETATM'))]
    serial_map = {int(s[6:11]): i for i, s in enumerate(atoms, 1)}
    bonds = {i: set() for i in range(1, len(geom) + 1)}
    for line in lines:
        if line.startswith('CONECT'):
            ids = [int(line[i:i + 5]) for i in range(6, len(line), 5) if line[i:i + 5].strip()]
            for value in ids[1:]:
                a, b = serial_map[ids[0]], serial_map[value]
                bonds[a].add(b)
                bonds[b].add(a)
    reference = []
    for i, neighbors in bonds.items():
        # Conservative guard for tetrahedral carbon centers; identical-H centers
        # are excluded. This is not a full CIP assignment or graph-isomorphism test.
        if geom[i - 1][0] == 'C' and len(neighbors) == 4 and sum(geom[n - 1][0] == 'H' for n in neighbors) <= 1:
            colors = {j: geom[j - 1][0] for j in bonds if j != i}
            for _ in range(len(geom)):
                keys = {j: (colors[j], tuple(sorted(colors[k] for k in bonds[j] if k != i))) for j in colors}
                ranks = {k: str(n) for n, k in enumerate(sorted(set(keys.values())))}
                colors = {j: ranks[k] for j, k in keys.items()}
            if len({colors[j] for j in neighbors}) != 4:
                continue
            ns = sorted(neighbors)
            value = stereo_volume(geom, ns)
            require(abs(value) > .1, 'Nearly planar starting stereocenter ' + str(i))
            reference.append({'center': i, 'neighbors': ns, 'sign': 1 if value > 0 else -1})
    return reference


def _load_rdkit_ref_mol(source, mol2, geom, charge=None):
    """Build an RDKit reference molecule with verified atom order, bonds and 3D stereo."""
    authoritative = sdf_reference(source)
    try:
        from rdkit import Chem
    except Exception:
        require(authoritative is None, 'RDKit is required to validate the authoritative SDF reference')
        return None
    source = Path(source)
    symbols = [item[0] for item in geom]
    paths = [authoritative] if authoritative is not None else (
        ([Path(mol2)] if mol2 is not None else []) + [source])
    if authoritative is None and source.suffix.lower() == '.xyz':
        paths.extend(source.with_suffix(suffix) for suffix in ('.mol2', '.mol', '.pdb'))
    for path in paths:
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in ('.mol2', '.sdf', '.mol', '.pdb'):
            continue
        try:
            from nmr_assignment import read_rdkit_mol
            mol = read_rdkit_mol(path, sanitize=True)
        except (ValueError, RuntimeError, OSError):
            continue
        if mol is not None and [atom.GetSymbol() for atom in mol.GetAtoms()] == symbols:
            break
    else:
        require(authoritative is None, 'Authoritative SDF must contain one valid structure matching the XYZ atom count and element order: '+str(authoritative))
        return None
    return _reference_info(mol, path, geom, charge, authoritative)


def xyz_reference(sdf, path, geom, charge):
    """Use the exact SDF bytes checked with the XYZ, never a fallback reference."""
    import io
    from rdkit import Chem
    mols = list(Chem.ForwardSDMolSupplier(io.BytesIO(sdf), removeHs=False))
    require(len(mols) == 1 and mols[0] is not None
            and [a.GetSymbol() for a in mols[0].GetAtoms()] == [atom[0] for atom in geom],
            f"{path.name}: SDF atom identity mismatch")
    return _reference_info(mols[0], path, geom, charge, path)


def _reference_info(mol, path, geom, charge, authoritative):
    """Validate an already parsed molecule, including an in-memory SDF from planning."""
    from rdkit import Chem
    formal_charge = int(Chem.GetFormalCharge(mol))
    if authoritative is not None:
        require(charge is None or formal_charge == charge,
                'Authoritative SDF formal charge conflicts with configured charge: '+str(authoritative))
        require(not any(atom.GetTotalNumHs() for atom in mol.GetAtoms()),
                'Authoritative SDF requires explicit hydrogen atoms: '+str(authoritative))
    if not mol.GetNumConformers():
        conf = Chem.Conformer(len(geom))
        for idx, (_, x, y, z) in enumerate(geom):
            conf.SetAtomPosition(idx, (float(x), float(y), float(z)))
        mol.AddConformer(conf, assignId=True)
    ref_edges = {tuple(sorted((b.GetBeginAtomIdx(), b.GetEndAtomIdx()))) for b in mol.GetBonds()}
    if mol.GetConformer().Is3D():
        Chem.AssignStereochemistryFrom3D(mol, replaceExistingTags=(authoritative is None))
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    ref_smiles = Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=True)
    info = {'mol': mol, 'edges': ref_edges, 'smiles': ref_smiles, 'source': path.name,
            'path': str(path.resolve()), 'format': path.suffix.lower().lstrip('.'),
            'authoritative': authoritative is not None, 'formal_charge': formal_charge}
    if authoritative is not None:
        info['atom_stereo'] = {a.GetIdx(): a.GetChiralTag() for a in mol.GetAtoms()
                               if a.GetChiralTag() in (Chem.ChiralType.CHI_TETRAHEDRAL_CW,
                                                       Chem.ChiralType.CHI_TETRAHEDRAL_CCW)}
        _, rejected = _rdkit_chemistry_split([('', geom)], info)
        require(not rejected, 'XYZ does not match authoritative SDF connectivity/stereochemistry: '
                + str(rejected) + ' (' + str(authoritative) + ')')
    return info


def _edges_from_geometry(geom, covalent_radii, bond_scale=1.25):
    """Infer covalent bond set from 3D coordinates using RDKit covalent radii."""
    edges = set()
    n = len(geom)
    coords = [item[1:] for item in geom]
    for i in range(n):
        xi, yi, zi = coords[i]
        ri = covalent_radii[i]
        for j in range(i + 1, n):
            dx = xi - coords[j][0]
            dy = yi - coords[j][1]
            dz = zi - coords[j][2]
            cutoff = (ri + covalent_radii[j]) * bond_scale
            if dx * dx + dy * dy + dz * dz <= cutoff * cutoff:
                edges.add((i, j))
    return edges


def _rdkit_chemistry_split(blocks, ref_info, bond_scale=1.25):
    """Split conformer blocks into chemistry-valid and rejected lists without raising."""
    from rdkit import Chem
    pt = Chem.GetPeriodicTable()
    ref_mol = ref_info['mol']
    ref_edges = ref_info['edges']
    ref_smiles = ref_info['smiles']
    radii = [pt.GetRcovalent(atom.GetAtomicNum()) for atom in ref_mol.GetAtoms()]
    symbols = [atom.GetSymbol() for atom in ref_mol.GetAtoms()]
    kept, rejected = [], []
    for index, (comment, geom) in enumerate(blocks, 1):
        if [item[0] for item in geom] != symbols:
            rejected.append({'block': index, 'reason': 'atom_order_or_element_changed'})
            continue
        actual_edges = _edges_from_geometry(geom, radii, bond_scale=bond_scale)
        if actual_edges != ref_edges:
            missing = sorted(ref_edges - actual_edges)
            extra = sorted(actual_edges - ref_edges)
            rejected.append({
                'block': index,
                'reason': 'connectivity_changed',
                'missing_bonds': len(missing),
                'extra_bonds': len(extra),
            })
            continue
        clone = Chem.Mol(ref_mol)
        clone.RemoveAllConformers()
        conf = Chem.Conformer(len(geom))
        for idx, (_, x, y, z) in enumerate(geom):
            conf.SetAtomPosition(idx, (float(x), float(y), float(z)))
        clone.AddConformer(conf, assignId=True)
        Chem.AssignStereochemistryFrom3D(clone, replaceExistingTags=True)
        Chem.AssignStereochemistry(clone, cleanIt=True, force=True)
        smiles = Chem.MolToSmiles(Chem.RemoveHs(clone), isomericSmiles=True)
        expected_tags = ref_info.get('atom_stereo', {})
        if smiles != ref_smiles or any(clone.GetAtomWithIdx(i).GetChiralTag() != tag
                                       for i, tag in expected_tags.items()):
            rejected.append({
                'block': index,
                'reason': 'stereochemistry_changed',
                'smiles': smiles,
            })
            continue
        kept.append((comment, geom))
    return kept, rejected


def filter_rdkit_chemistry(blocks, ref_info, bond_scale=1.25):
    """Enforce covalent connectivity and full stereochemical conservation via RDKit."""
    kept, rejected = _rdkit_chemistry_split(blocks, ref_info, bond_scale=bond_scale)
    require(kept, 'No conformers preserve the input connectivity and stereochemistry')
    return kept, rejected


def _stereochemistry_split(blocks, reference):
    """Split conformer blocks by tetrahedral stereo volume without raising."""
    kept, rejected = [], []
    for index, (comment, geom) in enumerate(blocks, 1):
        bad = [r['center'] for r in reference if stereo_volume(geom, r['neighbors']) * r['sign'] <= .1]
        if bad:
            rejected.append({'block': index, 'centers': bad})
        else:
            kept.append((comment, geom))
    return kept, rejected


def filter_stereochemistry(blocks, reference):
    kept, rejected = _stereochemistry_split(blocks, reference)
    require(kept, 'No conformers preserve the input stereochemistry')
    return kept, rejected


def _filter_chemistry_soft(blocks, ref_info, stereo):
    """Apply best available chemistry/stereochemistry filter without raising on empty output."""
    if ref_info is not None:
        return _rdkit_chemistry_split(blocks, ref_info)
    if stereo:
        return _stereochemistry_split(blocks, stereo)
    return list(blocks), []


def _validated_mdopt(stage, pool, geom, cfg, ref_info, stereo):
    kept, rejected = _filter_chemistry_soft(_run_crest_mdopt(stage, pool, geom, cfg), ref_info, stereo)
    require(kept, 'No GFN2-refined conformers preserve input connectivity and stereochemistry')
    return kept, rejected


def _openconf_mdopt_fallback(work, report, exc):
    report.update(status='mdopt_fallback_to_crest', openconf_mdopt_fallback=True, warning=str(exc))
    save(work/'openconf_report.json', report)
    print('OpenConf refinement failed; continuing with pure CREST: '+str(exc), flush=True)


_OPENCONF_SUBPROCESS_SCRIPT = (
    "import sys\n"
    "from pathlib import Path\n"
    "from rdkit import Chem\n"
    "from openconf import generate_conformers, preset_config\n"
    "reference, out_xyz, preset, threads, seed, max_out = sys.argv[1:7]\n"
    "mol = Chem.Mol(Path(reference).read_bytes())\n"
    "for atom in mol.GetAtoms():\n"
    "    atom.SetAtomMapNum(0)\n"
    "config = preset_config(preset)\n"
    "config.num_threads = int(threads)\n"
    "config.random_seed = int(seed)\n"
    "config.max_out = int(max_out)\n"
    "config.do_final_refine = False\n"
    "output = generate_conformers(mol, config=config, add_hs=False)\n"
    "syms = [a.GetSymbol() for a in mol.GetAtoms()]\n"
    "if [a.GetSymbol() for a in output.mol.GetAtoms()] != syms:\n"
    "    raise RuntimeError('OpenConf changed atom order or element identity')\n"
    "chunks = []\n"
    "for rec in output.records:\n"
    "    pos = output.mol.GetConformer(rec.conf_id).GetPositions()\n"
    "    lines = [str(len(syms)), f'source=OpenConf conf_id={int(rec.conf_id)}']\n"
    "    lines += [f'{s} {float(x):.10f} {float(y):.10f} {float(z):.10f}' for s, (x, y, z) in zip(syms, pos)]\n"
    "    chunks.append('\\n'.join(lines) + '\\n')\n"
    "Path(out_xyz).write_text(''.join(chunks), encoding='utf-8')\n"
)


def _run_openconf(work, args):
    local = _local.get()
    prefix = [sys.executable, '-IB', '-c'] if local else [sys.executable, '-c']
    if local:
        # Record the tool identity, never the embedded program text.
        details = dict(argv=[*prefix, '<OpenConf>'], cwd=str(work), log=str(work/'openconf_report.json'))
        _local_report('started', **details)
    try:
        proc = subprocess.run([*prefix, _OPENCONF_SUBPROCESS_SCRIPT, *args],
                              cwd=work if local else None, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if not local:
            raise
        _local_report('finished', **details, returncode=None, error=type(exc).__name__)
        # TimeoutExpired includes the full command in its message.
        raise RuntimeError('OpenConf subprocess failed: '+type(exc).__name__) from None
    if local:
        _local_report('finished', **details, returncode=proc.returncode)
    return proc


def openconf_candidates(source, mol2, geom, cfg, work):
    """Generate independent torsional Monte Carlo conformers in an isolated subprocess."""
    oc_cfg = cfg.get('openconf') or {}
    max_out = openconf_max_out(oc_cfg)
    if not oc_cfg.get('enabled', True):
        return [], {'enabled': False, 'status': 'disabled', 'generated': 0, 'accepted': 0}
    report = {
        'enabled': True,
        'preset': oc_cfg.get('preset', 'ensemble'),
        'max_out': max_out,
        'random_seed': int(oc_cfg.get('random_seed', 64281)),
        'generated': 0,
        'accepted': 0,
        'status': 'pending',
        'warning': None,
    }
    work = Path(work)
    raw_xyz = work / 'openconf_raw.xyz'
    reference = work / 'openconf_reference.rdkit'
    try:
        ref_info = _load_rdkit_ref_mol(source, mol2, geom, cfg.get('charge'))
        require(ref_info is not None, 'RDKit could not load reference molecule for OpenConf')
        unclassified = sorted({str(a[0]).capitalize() for a in geom} - FREE_SASA_ELEMENTS)
        if unclassified:
            report['status'] = 'skipped_unclassifiable_elements'
            report['warning'] = (
                'RDKit FreeSASA cannot classify ' + ','.join(unclassified)
                + '; OpenConf 3D descriptor selection would crash the process, so the pool falls back to pure CREST conformers'
            )
            save(work / 'openconf_report.json', report)
            print('OpenConf warning (falling back to pure CREST conformers): ' + report['warning'], flush=True)
            return [], report
        from openconf import generate_conformers, preset_config  # noqa: F401
        num_threads = min(int(cfg['cores']), 4)
        reference.write_bytes(ref_info['mol'].ToBinary())
        proc = _run_openconf(work, [str(reference), str(raw_xyz), str(report['preset']),
                                    str(num_threads), str(report['random_seed']), str(report['max_out'])])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or '').strip()
            detail = err.splitlines()[-1] if err else 'process terminated abnormally'
            raise RuntimeError(f'OpenConf subprocess failed (rc={proc.returncode}): {detail}')
        blocks = xyz_read(raw_xyz)
        require(bool(blocks), 'OpenConf generated zero conformers')
        symbols = [a[0] for a in geom]
        require([a[0] for a in blocks[0][1]] == symbols, 'OpenConf changed atom order or element identity')
        report['generated'] = len(blocks)
        kept, rejected = filter_rdkit_chemistry(blocks, ref_info)
        report['accepted'] = len(kept)
        report['rejected'] = len(rejected)
        report['status'] = 'ok'
        out_xyz = work / 'openconf_candidates.xyz'
        out_xyz.write_text(''.join(xyz_text(g, c) for c, g in kept), encoding='utf-8')
        save(work / 'openconf_report.json', report)
        return kept, report
    except _ManagedFailure:
        raise
    except Exception as exc:
        report['status'] = 'fallback_to_crest'
        report['warning'] = str(exc)
        save(work / 'openconf_report.json', report)
        print('OpenConf warning (falling back to pure CREST conformers): {}'.format(exc), flush=True)
        return [], report
    finally:
        for path in (raw_xyz, reference):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _crest_env(cfg):
    """Build CREST subprocess environment with safe stack size and thread count."""
    env = os.environ.copy()
    env.setdefault('OMP_STACKSIZE', '4G')
    env['OMP_NUM_THREADS'] = '{},1'.format(int(cfg['cores']))
    return env


def _alpb_args(cfg):
    """Return CREST --alpb arguments when implicit solvation sampling is enabled."""
    if cfg.get('sampling_solvation', 'alpb') == 'alpb':
        from solvent_options import crest_alpb_solvent
        return ['--alpb', crest_alpb_solvent(cfg)]
    return []


def imtd_options_for(cfg, tier, *, gfn2=False):
    """Resolve the actual search flags for one tier and one CREST stage."""
    rigid = tier == 'rigid'
    ewin = (5.0 if rigid else 6.0) if gfn2 else (6.0 if rigid else 8.0)
    quick = gfn2 or not rigid
    if cfg.get('sampling_ewin') is not None:
        ewin = float(cfg['sampling_ewin'])
    if cfg.get('sampling_crest_quick') is not None:
        quick = bool(cfg['sampling_crest_quick'])
    return {'ewin': ewin, 'quick': quick}


def fallback_tier(cfg, heavy_atoms):
    flexible = cfg.get('budget_profile') in ('flexible', 'very_flexible')
    return 'flexible' if flexible or heavy_atoms > RIGID_MAX_HEAVY_ATOMS else 'rigid'


def classify_molecule(ref_info, geom, cfg):
    """Determine rigid/flexible sampling tier and CREST iMTD-GC search defaults."""
    heavy_atoms = sum(1 for a in geom if str(a[0]).capitalize() != 'H')
    rotatable_bonds = None
    if ref_info is not None:
        from rdkit import Chem
        from rdkit.Chem import rdMolDescriptors
        rotatable_bonds = int(rdMolDescriptors.CalcNumRotatableBonds(Chem.RemoveHs(ref_info['mol'])))
    requested_tier = cfg.get('sampling_tier', 'auto')
    if requested_tier in ('rigid', 'flexible'):
        tier = requested_tier
        tier_source = 'explicit'
    elif rotatable_bonds is not None:
        tier = 'rigid' if (rotatable_bonds <= RIGID_MAX_ROTATABLE and heavy_atoms <= RIGID_MAX_HEAVY_ATOMS) else 'flexible'
        tier_source = 'rdkit'
    else:
        tier = fallback_tier(cfg, heavy_atoms)
        tier_source = 'fallback'

    search = imtd_options_for(cfg, tier)

    alpb_solvent = None
    if cfg.get('sampling_solvation', 'alpb') == 'alpb':
        from solvent_options import crest_alpb_solvent
        alpb_solvent = crest_alpb_solvent(cfg)

    return {
        'tier': tier,
        'tier_source': tier_source,
        'heavy_atoms': heavy_atoms,
        'rotatable_bonds': rotatable_bonds,
        **search,
        'alpb_solvent': alpb_solvent,
    }


def read_crest_ensemble(stage, geom, filename='crest_ensemble.xyz'):
    """Validate CREST ensemble output and exclude failed-optimization sentinel (1.0 Eh)."""
    stage = Path(stage)
    raw = stage / filename
    record = {
        'raw_file': filename,
        'raw_sha256': digest(raw),
        'energy_unit': 'Eh',
        'accepted_blocks': 0,
        'accepted_block_indices': [],
        'rejected': [],
    }
    try:
        blocks = xyz_read(raw)
        require(
            [a[0] for a in blocks[0][1]] == [a[0] for a in geom],
            'CREST changed atom identities/order',
        )
        kept = []
        for index, (comment, geometry) in enumerate(blocks, 1):
            energy = ensemble_energy(comment)
            if energy == 1.0:
                record['rejected'].append({
                    'block': index,
                    'reason': 'CREST failed-optimization placeholder (1.0 Eh)',
                })
            else:
                kept.append((comment, geometry))
                record['accepted_block_indices'].append(index)
        record['input_blocks'] = len(blocks)
        record['accepted_blocks'] = len(kept)
        require(kept, 'No successfully optimized CREST conformers')
    except ValueError as exc:
        record['status'] = 'invalid'
        record['error'] = str(exc)
        save(stage / 'crest_validation.json', record)
        raise
    record['status'] = 'validated'
    save(stage / 'crest_validation.json', record)
    return kept


def _gfn2_cluster_sources(tagged, final_blocks, cfg):
    from protocol_options import cluster_options
    args = cluster_options(cfg, 'GFN2')
    limits = dict(zip(args[::2], args[1::2]))
    energies = [ensemble_energy(comment) for _, comment, _ in tagged]
    centers = [(ensemble_energy(comment), geom) for comment, geom in final_blocks]
    members = [[] for _ in centers]
    possible = [[] for _ in tagged]
    exact = [[] for _ in centers]
    for i, (_, _, geom) in enumerate(tagged):
        for j, (energy, center) in enumerate(centers):
            delta = abs(energy - energies[i]) * 627.509474
            if delta > max(float(limits['-Edis']), 0.01):
                continue
            distance = rms(geom, center)
            if delta <= 0.01 and distance <= 2e-5:  # Preserve representatives through XYZ rounding.
                exact[j].append((delta, distance, i))
            if delta <= float(limits['-Edis']) and distance <= float(limits['-Gdis']):
                possible[i].append((distance, delta, j))
    assigned = set()
    representatives = {}
    representative_counts = {}
    for j, matches in enumerate(exact):
        for _, _, i in sorted(matches):
            if i not in assigned:
                members[j].append(i)
                assigned.add(i)
                representatives[j+1] = i+1
                source = tagged[i][0]
                representative_counts[source] = representative_counts.get(source, 0) + 1
                break
    for i, choices in enumerate(possible):
        if i not in assigned and choices:
            members[min(choices)[2]].append(i)
            assigned.add(i)
    counts = dict.fromkeys(('crest_only', 'openconf_only', 'both_reached', 'unmatched'), 0)
    clusters = []
    for j, indices in enumerate(members, 1):
        sources = {}
        for i in indices:
            source = tagged[i][0]
            sources[source] = sources.get(source, 0) + 1
        category = ('unmatched' if not sources else 'crest_only' if 'OpenConf' not in sources else
                    'openconf_only' if len(sources) == 1 else 'both_reached')
        counts[category] += 1
        clusters.append({'cluster': j, 'category': category, 'sources': sources,
                         'representative_input_frame': representatives.get(j),
                         'input_frames': sorted(i+1 for i in indices)})
    inputs = [{'frame': i, 'source': src, 'energy_hartree': energy,
               'xyz_sha256': hashlib.sha256(xyz_text(geom, comment).encode('utf-8')).hexdigest()}
              for i, ((src, comment, geom), energy) in enumerate(zip(tagged, energies), 1)]
    return {'method': 'separate GFN2 mdopt pools; exact representatives then nearest eligible cluster',
            'energy_tolerance_kcal_mol': limits['-Edis'], 'rmsd_tolerance_angstrom': limits['-Gdis'],
            'counts': counts, 'clusters': clusters, 'inputs': inputs,
            'unassigned_input_frames': [i+1 for i in range(len(tagged)) if i not in assigned],
            'representative_sources': representative_counts}


def _refine_pools(work, crest_blocks, crest_source, oc_blocks, oc_report, geom, cfg, ref_info, stereo):
    def refine(name, blocks):
        pool = work/(name+'_pool.xyz')
        pool.write_text(''.join(xyz_text(g, c) for c, g in blocks), encoding='utf-8')
        return _validated_mdopt(work/name, pool, geom, cfg, ref_info, stereo)

    crest, rejected = refine('gfn2_crest', crest_blocks)
    tagged = [(crest_source, c, g) for c, g in crest]
    rejections = {'GFN2': rejected}
    pool_sources = {crest_source: len(crest_blocks)}
    if oc_blocks:
        try:
            oc, rejected = refine('gfn2_openconf', oc_blocks)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            _openconf_mdopt_fallback(work, oc_report, exc)
        else:
            tagged.extend(('OpenConf', c, g) for c, g in oc)
            rejections['OpenConf-GFN2'] = rejected
            pool_sources['OpenConf'] = len(oc_blocks)
    return tagged, rejections, pool_sources


def _run_crest_imtd(stage, input_xyz, geom, cfg, method_flag, ewin, quick=False):
    """Run CREST iMTD-GC conformational search inside an isolated stage directory."""
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    # CREST cannot reliably accept very long CLI path arguments (>128 UTF-8 bytes);
    # always copy into stage/input.xyz and pass the short relative filename.
    staged = stage / 'input.xyz'
    shutil.copy2(input_xyz, staged)
    sw = cfg['software']
    argv = [
        sw['crest'], staged.name, method_flag,
        '-chrg', cfg['charge'], '-uhf', cfg['multiplicity'] - 1,
    ]
    if quick:
        # CREST applies the quick preset as it parses the flag, including its default energy window.
        argv.append('--quick')
    argv.extend(['-ewin', ewin, '--norestart', '-T', cfg['cores']])
    argv.extend(_alpb_args(cfg))
    command(argv, stage, stage / 'crest.log', env=_crest_env(cfg))
    log = (stage / 'crest.log').read_text(encoding='utf-8', errors='replace')
    require(
        re.search(r'CREST terminated normally|normal termination of CREST', log, re.I) is not None,
        'CREST normal termination marker missing',
    )
    return read_crest_ensemble(stage, geom, filename='crest_conformers.xyz')


def _run_crest_mdopt(stage, input_xyz, geom, cfg):
    """Run CREST GFN2-xTB -mdopt refinement on an XYZ candidate ensemble."""
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    staged = stage / 'input.xyz'
    shutil.copy2(input_xyz, staged)
    sw = cfg['software']
    argv = [
        sw['crest'], '-mdopt', staged.name,
        '-chrg', cfg['charge'], '-uhf', cfg['multiplicity'] - 1,
        '-gfn', 2, '-opt', 'normal',
        *_alpb_args(cfg), '-T', cfg['cores'],
    ]
    command(argv, stage, stage / 'crest.log', env=_crest_env(cfg))
    log = (stage / 'crest.log').read_text(encoding='utf-8', errors='replace')
    require(
        re.search(r'CREST terminated normally|normal termination of CREST', log, re.I) is not None,
        'CREST normal termination marker missing',
    )
    return read_crest_ensemble(stage, geom, filename='crest_ensemble.xyz')


def _precluster_isostat(stage, blocks, cfg, max_frames):
    """Downsample large CREST-GFF pools to <= max_frames via coarse isostat clustering."""
    from protocol_options import PRE_GFN2_CLUSTER
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    # Preserve raw Hartree-first comment lines so isostat and ensemble_energy() parse energies.
    (stage / 'stereo_checked.xyz').write_text(
        ''.join(xyz_text(g, c) for c, g in blocks), encoding='utf-8',
    )
    if not max_frames or max_frames <= 0 or len(blocks) <= max_frames:
        return list(blocks), False
    pre = PRE_GFN2_CLUSTER
    command(
        [
            _resources() / 'isostat', 'stereo_checked.xyz',
            '-Edis', pre['Edis'], '-Gdis', pre['Gdis'], '-T', pre['T'],
            '-Nout', max_frames, '-Eout', pre['Eout'], '-nt', cfg['cores'],
        ],
        stage, stage / 'isostat.log',
    )
    reduced = xyz_read(stage / 'cluster.xyz')
    if len(reduced) > max_frames:
        reduced.sort(key=lambda item: ensemble_energy(item[0]))
        reduced = reduced[:max_frames]
    return reduced, True


def _run_isostat_gfn2(stage, blocks, cfg, work):
    """Cluster verified GFN2 conformers with isostat and write work/gfn2.xyz."""
    from protocol_options import cluster_options
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    (stage / 'stereo_checked.xyz').write_text(
        ''.join(xyz_text(g, c) for c, g in blocks), encoding='utf-8',
    )
    command(
        [_resources() / 'isostat', 'stereo_checked.xyz', *cluster_options(cfg, 'GFN2'), '-nt', cfg['cores']],
        stage, stage / 'isostat.log',
    )
    final_blocks = xyz_read(stage / 'cluster.xyz')
    final = Path(work) / 'gfn2.xyz'
    shutil.copy2(stage / 'cluster.xyz', final)
    return final, final_blocks


def sample(source, cfg, work):
    """V4.2 CREST iMTD-GC conformational sampling entry point."""
    source = Path(source)
    work = Path(work)
    openconf_max_out(cfg.get('openconf') or {})
    min_ratio = cfg.get('sampling_fallback_min_ratio')
    min_ratio = DEFAULT_FALLBACK_MIN_RATIO if min_ratio is None else min_ratio
    require(type(min_ratio) in (int, float) and math.isfinite(min_ratio) and 0 <= min_ratio <= 1,
            'sampling_fallback_min_ratio must be in [0, 1] or null')
    sdf = sdf_reference(source)
    reference_identity = {'sdf_sha256': digest(sdf)} if sdf is not None and sdf != source else {}
    work.mkdir(parents=True, exist_ok=True)
    receipt, final = work / 'receipt.json', work / 'gfn2.xyz'
    if receipt.exists():
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        require(
            saved['source_sha256'] == digest(source) and saved['output_sha256'] == digest(final),
            'Sampling files changed',
        )
        require(saved.get('sdf_sha256') == reference_identity.get('sdf_sha256'),
                'Sampling SDF reference changed')
        xyz_read(final)
        return final

    require(
        bool(os.environ.get('PBS_JOBID')) or _local_sampling(source, cfg, work),
        'CREST sampling requires a compute allocation',
    )
    require(
        not (work / 'input.xyz').exists(),
        'Incomplete sampling; preserve old directory and use a new run_id',
    )

    sw = cfg['software']
    command(
        [sw['obabel'], sdf or source, '-O', 'molecule.mol2', '--partialcharge', 'none'],
        work, work / 'obabel.log',
    )
    command(
        [sw['obabel'], work / 'molecule.mol2', '-O', work / 'input.xyz'],
        work, work / 'conversion.log',
    )
    blocks = xyz_read(work / 'input.xyz')
    require(len(blocks) == 1, 'Sampling input must contain exactly one molecule')
    geom = blocks[0][1]

    stereo = []
    if source.suffix.lower() == '.pdb':
        atoms = [
            line for line in source.read_text(encoding='utf-8', errors='replace').splitlines()
            if line.startswith(('ATOM  ', 'HETATM'))
        ]
        require(len(atoms) == len(geom), 'PDB conversion changed atom count')
        original = [
            [line[76:78].strip().capitalize()] + [float(line[a:b]) for a, b in [(30, 38), (38, 46), (46, 54)]]
            for line in atoms
        ]
        require(rms(original, geom) < 1e-3, 'PDB conversion changed atom order/geometry')
        save(
            work / 'atom_map.json',
            [
                {'input_serial': int(line[6:11]), 'calculation_atom': i, 'element': a[0]}
                for i, (line, a) in enumerate(zip(atoms, geom), 1)
            ],
        )
        stereo = pdb_stereocenters(source, geom)
        save(work / 'stereocenters.json', stereo)

    mol2_path = work / 'molecule.mol2'
    ref_info = _load_rdkit_ref_mol(source, mol2_path if mol2_path.is_file() else None, geom, cfg.get('charge'))
    if sdf is not None and source.suffix.lower() != '.pdb':
        original = [[atom.GetSymbol(), *ref_info['mol'].GetConformer().GetAtomPosition(atom.GetIdx())]
                    for atom in ref_info['mol'].GetAtoms()]
        require(rms(original, geom) < 1e-3, 'SDF conversion changed atom order/geometry')
    if source.suffix.lower() != '.pdb':
        save(work/'atom_map.json', [
            {'input_serial': i, 'calculation_atom': i, 'element': atom[0]}
            for i, atom in enumerate(geom, 1)])
    warnings = []
    if ref_info is None:
        warnings.append('RDKit topology and E/Z filtering unavailable: no readable reference graph '
                        'matches the converted atom count and element order, or RDKit is unavailable.')
    elif Path(ref_info['source']).suffix.lower() == '.pdb':
        warnings.append('Using PDB connectivity as a fallback; missing PDB bond orders limit E/Z filtering.')
    for warning in warnings:
        print('Sampling warning: '+warning, flush=True)
    profile = classify_molecule(ref_info, geom, cfg)

    engine = cfg.get('sampling_engine', 'crest_gff_gfn2')
    require(engine in SAMPLING_ENGINES, 'Unsupported sampling_engine: ' + str(engine))
    auto_fallback = bool(cfg.get('sampling_auto_fallback', True))
    gfn2_max_frames = int(
        DEFAULT_GFN2_MAX_FRAMES if cfg.get('sampling_gfn2_max_frames') is None
        else cfg['sampling_gfn2_max_frames']
    )

    stereo_rejected = {}
    fallback_used = False
    fallback_reason = None
    effective_engine = engine
    gff_raw_count = None
    gff_filtered_count = None
    gff_preclustered = False
    gff_sent_to_gfn2 = None
    imtd_options = {}
    if engine == 'crest_gff_gfn2':
        imtd_options['crest_gff'] = {'ewin': profile['ewin'], 'quick': profile['quick']}
        raw_gff = []
        kept_gff = []
        try:
            raw_gff = _run_crest_imtd(
                work / 'crest_gff', work / 'input.xyz', geom, cfg,
                '--gff', **imtd_options['crest_gff'],
            )
            gff_raw_count = len(raw_gff)
            kept_gff, rej_gff = _filter_chemistry_soft(raw_gff, ref_info, stereo)
            stereo_rejected['CREST-GFF'] = rej_gff
            gff_filtered_count = len(kept_gff)
            pass_ratio = (len(kept_gff) / len(raw_gff)) if raw_gff else 0.0
            if len(kept_gff) == 0 or (pass_ratio < min_ratio and auto_fallback):
                reason = (
                    'GFN-FF pass ratio {:.1%} ({}/{}) below threshold {:.1%}'.format(
                        pass_ratio, len(kept_gff), len(raw_gff), min_ratio,
                    )
                    if len(kept_gff) > 0
                    else 'No GFN-FF conformers preserve connectivity and stereochemistry'
                )
                if auto_fallback:
                    fallback_used = True
                    fallback_reason = reason
                else:
                    raise ValueError(reason)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            if not auto_fallback:
                raise
            fallback_used = True
            fallback_reason = str(exc)

        if not fallback_used:
            save(work / 'crest_gff' / 'receipt.json', {
                'stage': 'crest_gff',
                'raw_count': gff_raw_count,
                'filtered_count': gff_filtered_count,
            })
            gff_for_gfn2, gff_preclustered = _precluster_isostat(
                work / 'crest_gff', kept_gff, cfg, gfn2_max_frames,
            )
            gff_sent_to_gfn2 = len(gff_for_gfn2)
            crest_blocks, crest_source = gff_for_gfn2, 'CREST-GFF'

    if engine == 'crest_gfn2_quick' or fallback_used:
        effective_engine = 'crest_gfn2_quick'
        if fallback_used:
            print('CREST-GFF fallback to GFN2 iMTD-GC: ' + str(fallback_reason), flush=True)
        imtd_options['crest_gfn2'] = imtd_options_for(cfg, profile['tier'], gfn2=True)
        profile.update(imtd_options['crest_gfn2'])
        gfn2_raw = _run_crest_imtd(
            work / 'crest_gfn2', work / 'input.xyz', geom, cfg,
            '--gfn2', **imtd_options['crest_gfn2'],
        )
        if ref_info is not None:
            gfn2_kept, gfn2_rej = filter_rdkit_chemistry(gfn2_raw, ref_info)
            stereo_rejected['CREST-GFN2'] = gfn2_rej
        elif stereo:
            gfn2_kept, gfn2_rej = filter_stereochemistry(gfn2_raw, stereo)
            stereo_rejected['CREST-GFN2'] = gfn2_rej
        else:
            gfn2_kept = gfn2_raw
        save(work / 'crest_gfn2' / 'receipt.json', {
            'stage': 'crest_gfn2',
            'raw_count': len(gfn2_raw),
            'filtered_count': len(gfn2_kept),
        })
        crest_blocks, crest_source = gfn2_kept, 'CREST-GFN2'

    oc_blocks, oc_report = openconf_candidates(source, mol2_path, geom, cfg, work)
    tagged, rejections, pool_sources = _refine_pools(
        work, crest_blocks, crest_source, oc_blocks, oc_report, geom, cfg, ref_info, stereo)
    stereo_rejected.update(rejections)
    final, final_blocks = _run_isostat_gfn2(work/'gfn2', [(c, g) for _, c, g in tagged], cfg, work)
    true_sources = _gfn2_cluster_sources(tagged, final_blocks, cfg)
    source_summary = {
        'sampling_engine': engine,
        'effective_engine': effective_engine,
        'sampling_solvation': cfg.get('sampling_solvation', 'alpb'),
        'alpb_solvent': profile['alpb_solvent'],
        'openconf': oc_report,
        'initial_pool_sources': pool_sources,
        'gfn2_final_count': len(final_blocks),
        'gfn2_true_sources': true_sources,
    }
    save(work / 'sampling.json', {
        'protocol': 'Auto_ConfoNMR_V4.2_crest_imtd',
        'sampling_engine': engine,
        'effective_engine': effective_engine,
        'fallback_used': fallback_used,
        'fallback_reason': fallback_reason,
        'molecule_profile': profile,
        'crest_imtd_options': imtd_options,
        'sampling_solvation': cfg.get('sampling_solvation', 'alpb'),
        'alpb_solvent': profile['alpb_solvent'],
        'gff_raw_count': gff_raw_count,
        'gff_filtered_count': gff_filtered_count,
        'gff_preclustered': gff_preclustered,
        'gff_sent_to_gfn2': gff_sent_to_gfn2,
        'gfn2_final_count': len(final_blocks),
        'stereochemistry_rejections': stereo_rejected,
        'source_summary': source_summary,
        'rdkit_topology_filter': ref_info is not None,
        'rdkit_reference': ref_info['source'] if ref_info is not None else None,
        'reference_graph': reference_metadata(ref_info, source),
        'warnings': warnings,
        'openconf_mdopt_fallback': oc_report.get('openconf_mdopt_fallback', False),
        'atom_reference': 'input.xyz',
        'note': 'Input atom map refers to converted MOL2/XYZ order; verify it before experimental comparison.',
    })
    save(receipt, {'source_sha256': digest(source), 'output_sha256': digest(final), **reference_identity})
    return final


def reference_metadata(ref_info, source):
    if ref_info is None:
        return {'kind': 'xyz_geometry_only', 'input': str(source)}
    return {key: ref_info[key] for key in ('source', 'path', 'format', 'authoritative', 'formal_charge')}
