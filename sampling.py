"""Original MD -> VMD -> GFN1/GFN2 sampling, isolated and checked."""
import json
from pathlib import Path
import re
import shutil
import math
import os
import subprocess
import sys

from nmrflow import ROOT, command, require, save, xyz_read, xyz_text, geometry_text, digest, ensemble_energy

# RDKit FreeSASA carries radii only for these elements; any other atom is left
# unclassified and CalcSASA then dereferences an invalid radius and kills the
# process (observed with a TBS-protected alcohol: "Atom 63 could not be
# classified" followed by SIGSEGV inside openconf's descriptor selection).
FREE_SASA_ELEMENTS = frozenset({'H', 'C', 'N', 'O', 'F', 'P', 'S', 'Cl', 'Se', 'Br', 'I'})


def stereo_volume(geom, neighbors):
    a,b,c,d = [geom[i-1][1:] for i in neighbors]
    x,y,z = [[p[j]-d[j] for j in range(3)] for p in (a,b,c)]
    return x[0]*(y[1]*z[2]-y[2]*z[1])-x[1]*(y[0]*z[2]-y[2]*z[0])+x[2]*(y[0]*z[1]-y[1]*z[0])


def pdb_stereocenters(source, geom):
    lines = source.read_text().splitlines()
    atoms = [s for s in lines if s.startswith(('ATOM  ','HETATM'))]
    serial_map = {int(s[6:11]):i for i,s in enumerate(atoms,1)}
    bonds = {i:set() for i in range(1,len(geom)+1)}
    for line in lines:
        if line.startswith('CONECT'):
            ids = [int(line[i:i+5]) for i in range(6,len(line),5) if line[i:i+5].strip()]
            for value in ids[1:]:
                a,b = serial_map[ids[0]],serial_map[value]
                bonds[a].add(b);bonds[b].add(a)
    reference = []
    for i,neighbors in bonds.items():
        # Conservative guard for tetrahedral carbon centers; identical-H centers
        # are excluded. This is not a full CIP assignment or graph-isomorphism test.
        if geom[i-1][0] == 'C' and len(neighbors) == 4 and sum(geom[n-1][0]=='H' for n in neighbors) <= 1:
            colors = {j:geom[j-1][0] for j in bonds if j != i}
            for _ in range(len(geom)):
                keys = {j:(colors[j],tuple(sorted(colors[k] for k in bonds[j] if k != i))) for j in colors}
                ranks = {k:str(n) for n,k in enumerate(sorted(set(keys.values())))}
                colors = {j:ranks[k] for j,k in keys.items()}
            if len({colors[j] for j in neighbors}) != 4:
                continue
            ns = sorted(neighbors)
            value = stereo_volume(geom,ns)
            require(abs(value) > .1, 'Nearly planar starting stereocenter '+str(i))
            reference.append({'center':i,'neighbors':ns,'sign':1 if value>0 else -1})
    return reference


def _block_source(comment):
    match = re.search(r'\bsource=(GROMACS|OpenConf)\b', comment or '')
    return match.group(1) if match else 'unknown'


def _count_sources(blocks):
    counts = {}
    for comment, _ in blocks:
        src = _block_source(comment)
        counts[src] = counts.get(src, 0) + 1
    return counts


def _load_rdkit_ref_mol(source, mol2, geom):
    """Build an RDKit reference molecule with verified atom order, bonds and 3D stereo."""
    try:
        from rdkit import Chem
    except Exception:
        return None
    mol = None
    source = Path(source)
    if source.suffix.lower() == '.pdb' and source.is_file():
        mol = Chem.MolFromPDBFile(str(source), removeHs=False, sanitize=True)
    if mol is None and mol2 is not None and Path(mol2).is_file():
        mol = Chem.MolFromMol2File(str(mol2), removeHs=False, sanitize=True)
    if mol is None or mol.GetNumAtoms() != len(geom):
        return None
    if [atom.GetSymbol() for atom in mol.GetAtoms()] != [item[0] for item in geom]:
        return None
    if not mol.GetNumConformers():
        conf = Chem.Conformer(len(geom))
        for idx, (_, x, y, z) in enumerate(geom):
            conf.SetAtomPosition(idx, (float(x), float(y), float(z)))
        mol.AddConformer(conf, assignId=True)
    ref_edges = {tuple(sorted((b.GetBeginAtomIdx(), b.GetEndAtomIdx()))) for b in mol.GetBonds()}
    ref_copy = Chem.Mol(mol)
    Chem.AssignStereochemistryFrom3D(ref_copy, replaceExistingTags=True)
    Chem.AssignStereochemistry(ref_copy, cleanIt=True, force=True)
    ref_smiles = Chem.MolToSmiles(Chem.RemoveHs(ref_copy), isomericSmiles=True)
    return {'mol': mol, 'edges': ref_edges, 'smiles': ref_smiles}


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


def filter_rdkit_chemistry(blocks, ref_info, bond_scale=1.25):
    """Enforce covalent connectivity and full stereochemical conservation via RDKit."""
    from rdkit import Chem
    pt = Chem.GetPeriodicTable()
    ref_mol = ref_info['mol']
    ref_edges = ref_info['edges']
    ref_smiles = ref_info['smiles']
    radii = [pt.GetRcovalent(atom.GetAtomicNum()) for atom in ref_mol.GetAtoms()]
    kept, rejected = [], []
    for index, (comment, geom) in enumerate(blocks, 1):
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
        if smiles != ref_smiles:
            rejected.append({
                'block': index,
                'reason': 'stereochemistry_changed',
                'smiles': smiles,
            })
            continue
        kept.append((comment, geom))
    require(kept, 'No conformers preserve the input connectivity and stereochemistry')
    return kept, rejected


def filter_stereochemistry(blocks, reference):
    kept,rejected = [],[]
    for index,(comment,geom) in enumerate(blocks,1):
        bad = [r['center'] for r in reference if stereo_volume(geom,r['neighbors'])*r['sign'] <= .1]
        if bad: rejected.append({'block':index,'centers':bad})
        else: kept.append((comment,geom))
    require(kept, 'No conformers preserve the input stereochemistry')
    return kept,rejected


def md_parameters(text, seed):
    """Require a full annealing cycle and fix both velocity and thermostat seeds."""
    text, count = re.subn(r'^[ \t]*gen_seed[ \t]*=.*$', 'gen_seed = '+str(seed), text, flags=re.M)
    require(count == 1, 'MD seed setting missing/duplicated')
    text = re.sub(r'(?m)^[ \t]*ld[-_]seed[ \t]*=.*\n?', '', text)
    text += '\nld_seed = '+str(seed % 2147483647)+'\n'
    def setting(name):
        values = re.findall(r'(?mi)^[ \t]*'+name+r'[ \t]*=[ \t]*([^;\n]+)',text)
        require(len(values) == 1, 'Missing/duplicate MD parameter '+name)
        return values[0].strip()
    steps,dt = int(setting('nsteps')),float(setting('dt'))
    times = [float(v) for v in setting('annealing_time').split()]
    temps = [float(v) for v in setting('annealing_temp').split()]
    require(steps > 0 and dt > 0 and len(times) == len(temps) == int(setting('annealing_npoints')), 'Invalid annealing schedule')
    require(times[0] == 0 and all(a < b for a,b in zip(times,times[1:])), 'Invalid annealing time order')
    require(steps*dt >= times[-1] and abs(temps[0]-temps[-1]) < 1e-8, 'MD must complete a full cooling cycle')
    return text, steps*dt


def xtb_charges(mol2, cfg, work):
    """Generate fast GFN2-xTB atomic partial charges for Sobtop/GROMACS MD sampling."""
    software = cfg['software']
    xyz_path = work / 'input.xyz'
    if not xyz_path.is_file():
        command([software['obabel'], mol2, '-O', xyz_path], work, work / 'conversion.log')
    blocks = xyz_read(xyz_path)
    require(len(blocks) == 1, 'Sampling input must contain exactly one molecule')
    geom = blocks[0][1]
    xtb_dir = work / 'xtb_charge'
    xtb_dir.mkdir(exist_ok=True)
    xtb_cmd = software.get('xtb') or shutil.which('xtb') or 'xtb'
    env = os.environ.copy()
    threads = min(cfg['cores'], cfg.get('md_threads', 4))
    env['OMP_NUM_THREADS'] = str(threads)
    command(
        [xtb_cmd, str(xyz_path.resolve()), '--chrg', str(cfg['charge']),
         '--uhf', str(cfg['multiplicity'] - 1), '--gfn', '2'],
        xtb_dir,
        xtb_dir / 'xtb.log',
        env=env,
    )
    charges_file = xtb_dir / 'charges'
    require(charges_file.is_file(), 'xTB did not produce charges file')
    charges = [float(line.split()[0]) for line in charges_file.read_text(encoding='utf-8').splitlines() if line.strip()]
    require(len(charges) == len(geom), 'xTB charge count mismatch')
    require(all(math.isfinite(q) for q in charges), 'Nonfinite xTB charge')
    require(abs(sum(charges) - cfg['charge']) < 0.02, 'xTB total charge mismatch')
    (work / 'molecule.chg').write_text(
        '\n'.join('{} {:.8f} {:.8f} {:.8f} {:.10f}'.format(*(a + [q]))
                  for a, q in zip(geom, charges)) + '\n',
        encoding='utf-8',
    )
    save(work / 'xtb_charges.json', {
        'protocol': 'GFN2-xTB atomic partial charges for MD sampling',
        'charge': cfg['charge'],
        'multiplicity': cfg['multiplicity'],
        'charges': charges,
        'total_charge': sum(charges),
    })
    return geom


_OPENCONF_SUBPROCESS_SCRIPT = (
    "import sys\n"
    "from pathlib import Path\n"
    "from rdkit import Chem\n"
    "from openconf import generate_conformers, preset_config\n"
    "src, mol2_s, out_xyz, preset, threads, seed, max_out = sys.argv[1:8]\n"
    "mol = Chem.MolFromPDBFile(src, removeHs=False, sanitize=True) if src.lower().endswith('.pdb') and Path(src).is_file() else None\n"
    "if mol is None and mol2_s and Path(mol2_s).is_file():\n"
    "    mol = Chem.MolFromMol2File(mol2_s, removeHs=False, sanitize=True)\n"
    "if mol is None and src.lower().endswith('.mol2') and Path(src).is_file():\n"
    "    mol = Chem.MolFromMol2File(src, removeHs=False, sanitize=True)\n"
    "if mol is None:\n"
    "    raise RuntimeError('RDKit could not load reference molecule for OpenConf')\n"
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


def openconf_candidates(source, mol2, geom, cfg, work):
    """Generate independent torsional Monte Carlo conformers in an isolated subprocess."""
    oc_cfg = cfg.get('openconf') or {}
    if not oc_cfg.get('enabled', False):
        return [], {'enabled': False, 'status': 'disabled', 'generated': 0, 'accepted': 0}
    report = {
        'enabled': True,
        'preset': oc_cfg.get('preset', 'ensemble'),
        'max_out': int(oc_cfg.get('max_out', 50)),
        'random_seed': int(oc_cfg.get('random_seed', 64281)),
        'generated': 0,
        'accepted': 0,
        'status': 'pending',
        'warning': None,
    }
    raw_xyz = Path(work) / 'openconf_raw.xyz'
    try:
        ref_info = _load_rdkit_ref_mol(source, mol2, geom)
        require(ref_info is not None, 'RDKit could not load reference molecule for OpenConf')
        unclassified = sorted({str(a[0]).capitalize() for a in geom} - FREE_SASA_ELEMENTS)
        if unclassified:
            report['status'] = 'skipped_unclassifiable_elements'
            report['warning'] = ('RDKit FreeSASA cannot classify ' + ','.join(unclassified) +
                                 '; OpenConf 3D descriptor selection would crash the process, so the pool falls back to MD frames')
            save(work / 'openconf_report.json', report)
            print('OpenConf warning (falling back to pure MD frames): ' + report['warning'], flush=True)
            return [], report
        from openconf import generate_conformers, preset_config  # noqa: F401
        num_threads = min(cfg['cores'], cfg.get('md_threads', 4))
        proc = subprocess.run(
            [sys.executable, '-c', _OPENCONF_SUBPROCESS_SCRIPT,
             str(source), str(mol2 or ''), str(raw_xyz),
             str(report['preset']), str(num_threads), str(report['random_seed']), str(report['max_out'])],
            capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or '').strip()
            detail = err.splitlines()[-1] if err else 'process terminated abnormally'
            raise RuntimeError(f'OpenConf subprocess failed (rc={proc.returncode}): {detail}')
        blocks = xyz_read(raw_xyz)
        require(bool(blocks), 'OpenConf generated zero conformers')
        symbols = [a[0] for a in geom]
        require([a[0] for a in blocks[0][1]] == symbols, 'OpenConf changed atom order or element identity')
        report['generated'] = len(blocks)
        # Keep only connectivity/stereo-valid OpenConf candidates before merging.
        kept, rejected = filter_rdkit_chemistry(blocks, ref_info)
        report['accepted'] = len(kept)
        report['rejected'] = len(rejected)
        report['status'] = 'ok'
        out_xyz = work / 'openconf_candidates.xyz'
        out_xyz.write_text(''.join(xyz_text(g, c) for c, g in kept), encoding='utf-8')
        save(work / 'openconf_report.json', report)
        return kept, report
    except Exception as exc:
        report['status'] = 'fallback_to_md'
        report['warning'] = str(exc)
        save(work / 'openconf_report.json', report)
        print('OpenConf warning (falling back to pure MD frames): {}'.format(exc), flush=True)
        return [], report
    finally:
        if raw_xyz.is_file():
            try:
                raw_xyz.unlink()
            except OSError:
                pass


def _subsample_replica_blocks(per_replica_blocks, max_frames):
    """Uniformly stride each MD replica so merged frames stay within max_frames."""
    raw_total = sum(len(rep) for rep in per_replica_blocks)
    if not max_frames or max_frames <= 0 or raw_total <= max_frames:
        return [item for rep in per_replica_blocks for item in rep]
    quota = max(1, max_frames // len(per_replica_blocks))
    selected = []
    for rep in per_replica_blocks:
        if len(rep) <= quota:
            selected.extend(rep)
        elif quota == 1:
            selected.append(rep[0])
        else:
            step_den = quota - 1
            last_idx = len(rep) - 1
            indices = [round(i * last_idx / step_den) for i in range(quota)]
            for idx in indices:
                selected.append(rep[idx])
    return selected


def resp2(mol2, cfg, work):
    """Two real ESP/RESP fits; delta weights solvent phase, not absent columns."""
    software = cfg['software']
    command([software['obabel'], mol2, '-O', work/'input.xyz'], work, work/'conversion.log')
    blocks = xyz_read(work/'input.xyz')
    require(len(blocks) == 1, 'Sampling input must contain exactly one molecule')
    geom = blocks[0][1]
    delta = cfg['resp2']['delta']
    require(0 <= delta <= 1, 'Invalid RESP2 delta')
    values = {}
    for phase in ['gas','solvent']:
        directory = work/('resp_'+phase)
        directory.mkdir(exist_ok=True)
        route = '# B3LYP/6-31g pop=MK IOp(6/33=2,6/42=6)'
        if phase == 'solvent':
            route += ' scrf(solvent={})'.format(cfg['resp2']['solvent'])
        stem = 'Gau_RESP_{}_{}'.format(phase,work.parent.name) if cfg.get('output_layout')=='direct_v1' else 'gau'
        inp = ('%mem={}GB\n%nprocshared={}\n%chk='+stem+'.chk\n{}\n\nRESP2 {}\n\n{} {}\n{}\n\n').format(
            cfg['memory_gb'], cfg['cores'], route, phase, cfg['charge'], cfg['multiplicity'], geometry_text(geom))
        (directory/(stem+'.gjf')).write_text(inp)
        env = os.environ.copy()
        env['NMR_DETAIL_LOG'] = '0'
        (directory/'scratch').mkdir(exist_ok=True)
        env['GAUSS_SCRDIR'] = str((directory/'scratch').resolve())
        command([software['g16']], directory, directory/(stem+'.out'), env=env, stdin=inp)
        out = (directory/(stem+'.out')).read_text(errors='replace')
        require('Normal termination of Gaussian' in out and 'Error termination' not in out, 'RESP2 Gaussian failed')
        command([software['formchk'], stem+'.chk', stem+'.fchk'], directory, directory/(stem+'_formchk.log'))
        controls = '7\n18\n8\n1\n'+stem+'.out\ny\n0\n0\nq\n'
        (directory/'multiwfn.in').write_text(controls)
        command([software['multiwfn'], stem+'.fchk', '-ispecial', '1'], directory, directory/(stem+'_Multiwfn.log'), stdin=controls)
        chg = [line.split() for line in (directory/(stem+'.chg')).read_text().splitlines() if line.strip()]
        require(len(chg) == len(geom) and all(len(x) == 5 for x in chg), 'RESP charge table incomplete')
        require([x[0] for x in chg] == [x[0] for x in geom], 'RESP atom order mismatch')
        values[phase] = [float(x[4]) for x in chg]
        require(all(math.isfinite(v) for v in values[phase]), 'Nonfinite RESP charge')
        require(abs(sum(values[phase])-cfg['charge']) < .002, 'RESP charge sum incorrect')
    charges = [(1-delta)*a+delta*b for a,b in zip(values['gas'], values['solvent'])]
    require(abs(sum(charges)-cfg['charge']) < .002, 'RESP2 total charge incorrect')
    (work/'molecule.chg').write_text('\n'.join('{} {:.8f} {:.8f} {:.8f} {:.10f}'.format(*(a+[q]))
                                           for a,q in zip(geom, charges))+'\n')
    save(work/'resp2.json', {'delta': delta, 'solvent': cfg['resp2']['solvent'],
         'protocol':'legacy-level two-phase RESP mixing; not the published RESP2 electronic-structure protocol',
         'level': 'B3LYP/6-31g', 'gas': values['gas'], 'solvent_charges': values['solvent'], 'mixed': charges})
    return geom


def normalize_vmd_xyz(raw, geom, gro):
    """Map GRO atom names to verified elements by index; retain raw coordinate tokens."""
    raw,gro=Path(raw),Path(gro)
    try:
        blocks=xyz_read(raw)
        if [a[0] for a in blocks[0][1]]==[a[0] for a in geom]:return raw
    except ValueError:
        pass
    rows=gro.read_text().splitlines()
    require(int(rows[1])==len(geom),'GRO atom mapping count mismatch')
    names=[s[10:15].strip() for s in rows[2:2+len(geom)]]
    lines=raw.read_text().splitlines();result=[];i=0;frames=0
    while i<len(lines):
        if not lines[i].strip():i+=1;continue
        n=int(lines[i]);require(n==len(geom) and i+n+2<=len(lines),'Invalid/truncated VMD XYZ')
        result.extend(lines[i:i+2])
        for index,line in enumerate(lines[i+2:i+n+2]):
            fields=line.split();el=geom[index][0]
            require(len(fields)==4 and fields[0] in (names[index],el),'VMD/GRO atom mapping mismatch at index '+str(index+1))
            require(all(math.isfinite(float(v)) for v in fields[1:]),'Invalid VMD coordinate')
            result.append(' '.join([el]+fields[1:]))
        frames+=1;i+=n+2
    require(frames>0,'Empty VMD XYZ')
    target=raw.with_name(raw.stem+'_elements.xyz')
    text='\n'.join(result)+'\n'
    if target.exists():require(target.read_text()==text,'Normalized trajectory changed')
    else:target.write_text(text)
    xyz_read(target)
    save(raw.with_name(raw.stem+'_element_map.json'),{'raw_sha256':digest(raw),'gro_sha256':digest(gro),
         'normalized_sha256':digest(target),'frames':frames,'atoms':len(geom),
         'policy':'Explicit GRO-name/index to input element mapping; coordinate tokens unchanged; raw preserved'})
    return target


def sample(source, cfg, work):
    work.mkdir(parents=True, exist_ok=True)
    receipt, final = work/'receipt.json', work/'gfn2.xyz'
    if receipt.exists():
        saved = json.loads(receipt.read_text())
        require(saved['source_sha256'] == digest(source) and saved['output_sha256'] == digest(final), 'Sampling files changed')
        xyz_read(final)
        return final
    require(not (work/'molecule.mol2').exists(), 'Incomplete sampling; preserve old directory and use a new run_id')
    resources = ROOT/'resources'
    for p in resources.iterdir():
        if p.is_file():
            shutil.copy2(p, work/p.name)
    sw = cfg['software']
    command([sw['obabel'], source, '-O', 'molecule.mol2', '--partialcharge', 'none'], work, work/'obabel.log')
    charge_mode = cfg.get('sampling_charge', 'resp2')
    if charge_mode == 'xtb':
        geom = xtb_charges(work/'molecule.mol2', cfg, work)
    else:
        geom = resp2(work/'molecule.mol2', cfg, work)
    stereo = []
    if source.suffix.lower() == '.pdb':
        atoms = [line for line in source.read_text().splitlines() if line.startswith(('ATOM  ','HETATM'))]
        require(len(atoms) == len(geom), 'PDB conversion changed atom count')
        original = [[line[76:78].strip().capitalize()]+[float(line[a:b]) for a,b in [(30,38),(38,46),(46,54)]] for line in atoms]
        from nmrflow import rms
        require(rms(original,geom) < 1e-3, 'PDB conversion changed atom order/geometry')
        save(work/'atom_map.json', [{'input_serial':int(line[6:11]),'calculation_atom':i,'element':a[0]}
                                  for i,(line,a) in enumerate(zip(atoms,geom),1)])
        stereo = pdb_stereocenters(source,geom)
        save(work/'stereocenters.json',stereo)
    # Accept both .top and .itp default paths before returning to the main menu.
    controls = '7\n10\n\nmolecule.chg\n0\n2\n\n1\n2\n4\n\n\n0\n'
    (work/'sobtop.in').write_text(controls)
    command([work/'sobtop', 'molecule.mol2'], work, work/'sobtop.log', stdin=controls)
    require(all((work/name).is_file() for name in ['molecule.top','molecule.itp','molecule.gro']),
            'Sobtop missing topology/include/coordinates')
    topology_log = (work/'sobtop.log').read_text(errors='replace')
    topology_warnings = re.findall(r'Missing (?:dihedral|improper) types[^\n]*(?:\n[ \t]+\d+[^\n]*)*',topology_log)
    save(work/'topology_quality.json', {'protocol':'legacy prebuilt parameters with guessed missing terms',
         'warnings':topology_warnings,'fully_parameterized':not topology_warnings})
    command([sw.get('gmx','gmx'),'editconf','-f','molecule.gro','-o','boxed.gro','-d','2'], work, work/'editconf.log')
    complete, failures = [], []
    for index, seed in enumerate(cfg['md_seeds'], 1):
        prefix = 'md{:02d}'.format(index)
        text = (resources/(prefix+'.mdp')).read_text(errors='replace')
        text, duration = md_parameters(text,seed)
        (work/(prefix+'.mdp')).write_text(text)
        try:
            command([sw.get('gmx','gmx'),'grompp','-f',prefix+'.mdp','-c','boxed.gro','-p','molecule.top','-o',prefix+'.tpr',
                     '-maxwarn',cfg['grompp_maxwarn']],work,work/(prefix+'_grompp.log'))
            env = os.environ.copy()
            threads = min(cfg['cores'],cfg.get('md_threads',4))
            env['OMP_NUM_THREADS'] = str(threads)
            gmx_mode = cfg.get('gmx_thread_mode', 'thread_mpi')
            mdrun_args = [sw.get('gmx','gmx'),'mdrun','-deffnm',prefix]
            if gmx_mode == 'mpi':
                mdrun_args += ['-ntomp', threads]
            else:
                mdrun_args += ['-ntmpi', '1', '-ntomp', threads]
            command(mdrun_args, work, work/(prefix+'_run.log'), env=env)
            log = (work/(prefix+'.log')).read_text(errors='replace')+(work/(prefix+'_run.log')).read_text(errors='replace')
            require('Finished mdrun' in log and not re.search(r'LINCS WARNING|Fatal error|Segmentation fault|\bnan\b',log,re.I), 'MD incomplete/unstable')
            command([sw.get('gmx','gmx'),'check','-f',prefix+'.xtc'],work,work/(prefix+'_check.log'))
            check = (work/(prefix+'_check.log')).read_text(errors='replace')
            last = re.findall(r'Last frame\s+\d+\s+time\s+([\d.]+)',check)
            require(last and float(last[-1]) >= duration-.01, 'MD trajectory did not reach requested duration')
            complete.append(prefix)
        except (ValueError, OSError) as exc:
            failures.append({'trajectory':prefix,'reason':str(exc)})
    require(bool(complete), 'No complete stable MD trajectory')
    env_vmd = os.environ.copy()
    env_vmd['VMDDIR'] = str(Path(sw['vmd']).parent)
    (work/'empty.vmdrc').write_text('')
    merge_md = bool(cfg.get('merge_md_trajectories', False))
    md_max_frames = int(cfg.get('md_max_frames') or 0)
    md_blocks = []
    raw_md_frames = 0
    if merge_md:
        per_replica = []
        for prefix in complete:
            whole_xtc = prefix + '_whole.xtc'
            raw_xyz = work / (prefix + '_trajectory.xyz')
            command([sw.get('gmx','gmx'),'trjconv','-s',prefix+'.tpr','-f',prefix+'.xtc','-o',whole_xtc,'-pbc','whole'],
                    work,work/(prefix+'_trjconv.log'),stdin='0\n')
            tcl = ('mol new '+prefix+'.gro type gro waitfor all\n'
                   'mol addfile '+whole_xtc+' type xtc waitfor all\n'
                   'set sel [atomselect top all]\n'
                   'animate write xyz '+raw_xyz.name+' beg 1 end -1 waitfor all sel $sel\nquit\n')
            (work/(prefix+'_extract.tcl')).write_text(tcl)
            command([sw['vmd'],'-dispdev','text','-startup','empty.vmdrc','-e',prefix+'_extract.tcl'],
                    work,work/(prefix+'_vmd.log'),env=env_vmd)
            normalized_one = normalize_vmd_xyz(raw_xyz, geom, work/(prefix+'.gro'))
            rep_blocks = []
            for fidx, (comment, g) in enumerate(xyz_read(normalized_one), 1):
                tagged = ('source=GROMACS replica={} frame={} {}'.format(prefix, fidx, comment)).strip()
                rep_blocks.append((tagged, g))
            per_replica.append(rep_blocks)
        raw_md_frames = sum(len(rep) for rep in per_replica)
        md_blocks = _subsample_replica_blocks(per_replica, md_max_frames)
        merged_path = work / 'trajectory_merged.xyz'
        merged_path.write_text(''.join(xyz_text(g, c) for c, g in md_blocks), encoding='utf-8')
        normalized = merged_path
    else:
        preferred = complete[-1]
        command([sw.get('gmx','gmx'),'trjconv','-s',preferred+'.tpr','-f',preferred+'.xtc','-o','whole.xtc','-pbc','whole'],
                work,work/'trjconv.log',stdin='0\n')
        # Three independent replicas; legacy route selects md03 -> md02 -> md01.
        tcl = ('mol new '+preferred+'.gro type gro waitfor all\n'
               'mol addfile whole.xtc type xtc waitfor all\n'
               'set sel [atomselect top all]\n'
               'animate write xyz trajectory.xyz beg 1 end -1 waitfor all sel $sel\nquit\n')
        (work/'extract.tcl').write_text(tcl)
        command([sw['vmd'],'-dispdev','text','-startup','empty.vmdrc','-e','extract.tcl'],work,work/'vmd.log',env=env_vmd)
        normalized = normalize_vmd_xyz(work/'trajectory.xyz',geom,work/(preferred+'.gro'))
        rep_blocks = [('source=GROMACS replica={} frame={} {}'.format(preferred, fidx, comment).strip(), g)
                      for fidx, (comment, g) in enumerate(xyz_read(normalized), 1)]
        raw_md_frames = len(rep_blocks)
        md_blocks = _subsample_replica_blocks([rep_blocks], md_max_frames)
    oc_blocks, oc_report = openconf_candidates(source, work/'molecule.mol2', geom, cfg, work)
    if oc_blocks:
        pool_path = work / 'combined_sampling_pool.xyz'
        pool_path.write_text(''.join(xyz_text(g, c) for c, g in (md_blocks + oc_blocks)), encoding='utf-8')
        trajectory_input = pool_path
    else:
        if len(md_blocks) != raw_md_frames and not merge_md:
            strided_path = work / 'trajectory_strided.xyz'
            strided_path.write_text(''.join(xyz_text(g, c) for c, g in md_blocks), encoding='utf-8')
            trajectory_input = strided_path
        else:
            trajectory_input = normalized
    source_summary = {
        'sampling_charge': charge_mode,
        'merge_md_trajectories': merge_md,
        'merged_trajectories': list(complete) if merge_md else [complete[-1]],
        'raw_md_frames': raw_md_frames,
        'md_frames': len(md_blocks),
        'md_max_frames': md_max_frames,
        'openconf': oc_report,
    }
    return refine_trajectory(source,cfg,work,geom,stereo,complete,failures,topology_warnings,trajectory_input,source_summary=source_summary)


def read_crest_ensemble(stage, geom):
    """Validate mdopt output and exclude CREST's failed-optimization sentinel.

    The mdopt optimizer uses exactly 1.0 Eh for failed structures, which may
    remain in the ensemble despite normal program termination. Keep the raw
    output intact; this rule belongs here, not in the generic energy reader.
    """
    raw = stage/'crest_ensemble.xyz'
    record = {'raw_sha256': digest(raw), 'energy_unit': 'Eh',
              'accepted_blocks': 0, 'accepted_block_indices': [], 'rejected': []}
    try:
        blocks = xyz_read(raw)
        require([a[0] for a in blocks[0][1]] == [a[0] for a in geom],
                'CREST changed atom identities/order')
        kept = []
        for index, (comment, geometry) in enumerate(blocks, 1):
            energy = ensemble_energy(comment)
            if energy == 1.0:
                record['rejected'].append({'block': index,
                    'reason': 'CREST failed-optimization placeholder (1.0 Eh)'})
            else:
                kept.append((comment, geometry))
                record['accepted_block_indices'].append(index)
        record['input_blocks'] = len(blocks)
        record['accepted_blocks'] = len(kept)
        require(kept, 'No successfully optimized CREST conformers')
    except ValueError as exc:
        record['status'] = 'invalid'
        record['error'] = str(exc)
        save(stage/'crest_validation.json', record)
        raise
    record['status'] = 'validated'
    save(stage/'crest_validation.json', record)
    return kept


def _nearest_source_counts(final_blocks, tagged_pool):
    """Map each final GFN2 conformer to its nearest initial MD/OpenConf pool source by RMSD."""
    if not tagged_pool:
        return {}
    from nmrflow import rms
    counts = {}
    for _, g in final_blocks:
        best_src = min(tagged_pool, key=lambda item: rms(g, item[1]))[0]
        counts[best_src] = counts.get(best_src, 0) + 1
    return counts


def refine_trajectory(source,cfg,work,geom,stereo,complete,failures,topology_warnings,trajectory_path,source_summary=None):
    """Shared post-MD entry, also used for verified recovery without repeating MD."""
    require(bool(os.environ.get('PBS_JOBID')) or cfg.get('allow_local_compute') is True,'GFN refinement requires a compute allocation')
    require(complete,'No verified completed MD trajectory')
    preferred=complete[-1];resources=ROOT/'resources';sw=cfg['software'];final=work/'gfn2.xyz';receipt=work/'receipt.json'
    trajectory = xyz_read(trajectory_path)
    require([a[0] for a in trajectory[0][1]] == [a[0] for a in geom], 'VMD changed atom order')
    from protocol_options import cluster_options
    tagged_pool = [(_block_source(c), g) for c, g in trajectory if _block_source(c) in ('GROMACS', 'OpenConf')]
    mol2_path = work / 'molecule.mol2'
    ref_info = _load_rdkit_ref_mol(source, mol2_path if mol2_path.is_file() else None, geom)
    previous = trajectory_path
    stereo_rejected = {}
    if stereo:
        trajectory,rejected = filter_stereochemistry(trajectory,stereo)
        stereo_rejected['MD'] = rejected
        previous = work/'trajectory_stereo_checked.xyz'
        previous.write_text(''.join(xyz_text(g,c) for c,g in trajectory))
    for gfn in (1,2):
        stage = work/('gfn'+str(gfn))
        stage.mkdir()
        # CREST 2.12 cannot open an input argument longer than 128 UTF-8 bytes
        # ("coord file does not exist"); stage a short local copy instead of the
        # full project path. It also ignores -nproc, so pass threads via -T.
        staged = stage/'input.xyz'
        shutil.copy2(previous,staged)
        command([sw['crest'],'-mdopt',staged.name,'-chrg',cfg['charge'],'-uhf',cfg['multiplicity']-1,
                 '-gfn',gfn,'--screen','-opt','normal','-T',cfg['cores']],stage,stage/'crest.log')
        log = (stage/'crest.log').read_text(errors='replace')
        require(re.search(r'CREST terminated normally|normal termination of CREST',log,re.I) is not None,
                'CREST normal termination marker missing')
        conformers = read_crest_ensemble(stage, geom)
        if ref_info is not None:
            conformers, rejected = filter_rdkit_chemistry(conformers, ref_info)
            stereo_rejected['GFN'+str(gfn)] = rejected
        elif stereo:
            conformers,rejected = filter_stereochemistry(conformers,stereo)
            stereo_rejected['GFN'+str(gfn)] = rejected
        (stage/'stereo_checked.xyz').write_text(''.join(xyz_text(g,c) for c,g in conformers))
        command([resources/'isostat','stereo_checked.xyz',*cluster_options(cfg,'GFN'+str(gfn)),
                 '-nt',cfg['cores']],stage,stage/'isostat.log')
        xyz_read(stage/'cluster.xyz')
        previous = stage/'cluster.xyz'
    shutil.copy2(previous,final)
    final_blocks = xyz_read(final)
    selected_label = ('merged:' + ','.join(complete)) if cfg.get('merge_md_trajectories') else preferred
    summary = dict(source_summary or {})
    summary['initial_pool_sources'] = _count_sources(trajectory)
    summary['gfn2_final_count'] = len(final_blocks)
    summary['gfn2_nearest_sources'] = _nearest_source_counts(final_blocks, tagged_pool)
    save(work/'sampling.json', {'selected_trajectory':selected_label,'complete':complete,'failures':failures,
         'topology_warnings':topology_warnings,
         'stereochemistry_rejections':stereo_rejected,
         'gfn2_final_count': len(final_blocks),
         'source_summary': summary,
         'rdkit_topology_filter': ref_info is not None,
         'md_seeds':cfg['md_seeds'],'frames':len(trajectory),'atom_reference':'input.xyz',
         'note':'Input atom map refers to converted MOL2/XYZ order; verify it before experimental comparison.'})
    save(receipt, {'source_sha256':digest(source),'output_sha256':digest(final)})
    return final
