"""Parse scientific records and render inputs. No scheduler, driver or workflow access."""
import csv
import math
from pathlib import Path
import re

from science_runtime import require

ELEMENTS = ('X H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn '
            'Fe Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd '
            'In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu '
            'Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn').split()
NUMBER = r'[-+]?\d+(?:\.\d*)?(?:[DEde][-+]?\d+)?'
HC_EV_NM = 1239.8419843320026
ORCA_OPT_ENGINES = {
    'orca_b97_3c': 'B97-3c',
    'orca_r2scan_svp': 'r2SCAN def2-SVP def2/J D4',
    'orca_r2scan3c': 'r2SCAN-3c',
}


def table(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write_csv(path, columns, rows):
    with Path(path).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)


def xyz_read(path):
    return xyz_blocks(Path(path).read_text(encoding='utf-8'))


def xyz_blocks(text):
    """Parse the same ordered XYZ records during planning and execution."""
    lines = text.splitlines()
    result = []
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        n = int(lines[i])
        require(n > 1 and i+n+2 <= len(lines), 'Invalid/truncated XYZ')
        geom = []
        for line in lines[i+2:i+n+2]:
            p = line.split()
            require(len(p) == 4 and p[0] in ELEMENTS[1:], 'Invalid XYZ atom')
            xyz = [float(x) for x in p[1:]]
            require(all(math.isfinite(x) for x in xyz), 'Nonfinite coordinate')
            geom.append([p[0]] + xyz)
        result.append((lines[i+1], geom))
        i += n+2
    require(bool(result), 'Empty XYZ')
    symbols = [x[0] for x in result[0][1]]
    require(all([x[0] for x in g] == symbols for _, g in result), 'Atom order differs across XYZ blocks')
    return result


def xyz_text(geom, comment=''):
    return '{}\n{}\n{}\n'.format(len(geom), comment, '\n'.join(
        '{} {:.10f} {:.10f} {:.10f}'.format(*x) for x in geom))


def ensemble_energy(comment):
    """Read CREST's Hartree-first or isostat's explicitly labelled comment."""
    labelled = re.fullmatch(r'\s*Energy\s*=\s*('+NUMBER+r')\s+(?:a\.u\.|Eh|Hartree)'
                            r'(?:\s+#Cluster:\s*\d+)?\s*',comment,re.I)
    if labelled:
        value = labelled[1]
    else:
        require(not re.search(r'\b(?:kcal|kJ|eV)\b',comment,re.I),
                'Ensemble energy must be in Hartree, not another unit')
        tokens = comment.split()
        require(tokens and re.fullmatch(NUMBER,tokens[0]),
                'Unsupported ensemble energy comment; expected Hartree-first CREST or Energy = ... a.u. isostat format')
        value = tokens[0]
    energy = float(value.replace('D','E').replace('d','e'))
    require(math.isfinite(energy),'Nonfinite ensemble energy')
    return energy


def select_ensemble(blocks, limit, energy_window_kcal=None):
    indexed = [(i,c,g) for i,(c,g) in enumerate(blocks,1)]
    if energy_window_kcal is not None and indexed:
        energies = {i:ensemble_energy(c) for i,c,_ in indexed}
        indexed.sort(key=lambda r:(energies[r[0]],r[0]))
        low = energies[indexed[0][0]]
        indexed = [r for r in indexed if (energies[r[0]]-low)*627.509474 <= energy_window_kcal + 1e-12]
        if limit and len(indexed) > limit:
            indexed = indexed[:limit]
        return indexed
    if limit and len(indexed) > limit:
        energies = {i:ensemble_energy(c) for i,c,_ in indexed}
        indexed.sort(key=lambda r:(energies[r[0]],r[0]))
        indexed = indexed[:limit]
    return indexed


def geometry_text(geom):
    return '\n'.join('{} {:.10f} {:.10f} {:.10f}'.format(*a) for a in geom)


def parse_fc(text,natoms):
    """Read one blockwise triangular FC J matrix in Hz; never reduced K or total J."""
    marker='Fermi Contact (FC) contribution to J (Hz):'
    require(text.count(marker)==1,'Expected exactly one FC contribution to J (Hz) table')
    values={};columns=[]
    for line in text.split(marker,1)[1].splitlines():
        p=line.split()
        if not p:continue
        if all(re.fullmatch(r'\d+',v) for v in p):
            columns=[int(v) for v in p]
            require(columns==sorted(set(columns)) and all(1<=v<=natoms for v in columns),'Invalid FC column header')
            continue
        if columns and re.fullmatch(r'\d+',p[0]) and all(re.fullmatch(NUMBER,v) for v in p[1:]):
            row=int(p[0]);cols=[c for c in columns if c<=row]
            require(1<=row<=natoms and len(p)-1==len(cols),'Truncated/invalid FC matrix row')
            for col,token in zip(cols,p[1:]):
                key=tuple(sorted((row,col)));value=float(token.replace('D','E').replace('d','e'))
                require(key not in values and math.isfinite(value),'Duplicate/nonfinite FC matrix value')
                values[key]=value
            continue
        if values:break
    require(all((a,b) in values for a in range(1,natoms+1) for b in range(a+1,natoms+1)),
            'Incomplete FC J matrix; do not average partial output')
    return {'{},{}'.format(a,b):v for (a,b),v in values.items()}


def parse_transitions(text):
    states={}
    pattern=r'Excited State\s+(\d+):[^\n]*?('+NUMBER+r')\s+eV\s+('+NUMBER+r')\s+nm\s+f=\s*('+NUMBER+r')'
    for n,e,nm,f in re.findall(pattern,text):
        n=int(n)
        require(n not in states,'Multiple TD excited-state tables; split jobs first')
        states[n]={'state':n,'energy_ev':float(e),'wavelength_nm':float(nm),'oscillator_strength':float(f)}
    require(states and set(states)==set(range(1,len(states)+1)),'Missing/noncontiguous TD states')
    for gauge in ('length','velocity'):
        headers=list(re.finditer(r'^\s*state[^\n]*R\('+gauge+r'\)[^\n]*\n',text,re.M))
        require(len(headers)==1,'Expected one ECD R('+gauge+') table')
        seen=set()
        for line in text[headers[0].end():].splitlines():
            p=line.split()
            if len(p)<5 or not re.fullmatch(r'\d+',p[0]):break
            n=int(p[0]);require(n in states and n not in seen,'Invalid ECD rotatory-strength state')
            value=float(p[4].replace('D','E').replace('d','e'))
            require(math.isfinite(value),'Nonfinite ECD rotatory strength')
            states[n]['r_'+gauge]=value;seen.add(n)
        require(seen==set(states),'Incomplete ECD rotatory-strength table')
    for s in states.values():
        require(all(math.isfinite(v) for v in s.values()) and s['energy_ev']>0 and s['wavelength_nm']>0,'Invalid TD transition')
        require(abs(s['energy_ev']*s['wavelength_nm']-HC_EV_NM)<.2,'TD energy/wavelength mismatch')
    return [states[n] for n in sorted(states)]


def gaussian_read(path, stage):
    text = Path(path).read_text(errors='replace')
    require('Normal termination of Gaussian' in text and 'Error termination' not in text,
            '{}: Gaussian did not terminate normally'.format(path))
    energies = re.findall(r'SCF Done:.*?=\s*(' + NUMBER + ')', text)
    require(bool(energies), '{}: missing SCF energy'.format(path))
    orientations = re.findall(r'(?:Standard|Input) orientation:\s*\n\s*-+\n.*?\n\s*-+\n(.*?)\n\s*-+', text, re.S)
    require(bool(orientations), '{}: missing atomic geometry'.format(path))
    geom = []
    for row in orientations[-1].splitlines():
        p = row.split()
        require(len(p) == 6 and 0 < int(p[1]) < len(ELEMENTS), 'Unsupported orientation table')
        geom.append([ELEMENTS[int(p[1])]] + [float(v) for v in p[3:6]])
    frequencies = [float(x.replace('D', 'E')) for row in re.findall(r'Frequencies --\s*([^\n]+)', text)
                   for x in row.split()]
    if stage == 'opt':
        require('Optimization completed.' in text or
                'Optimization completed on the basis of negligible forces.' in text,
                '{}: optimization not converged'.format(path))
    if stage == 'freq':
        require(bool(frequencies), '{}: no frequencies'.format(path))
        require(len(frequencies) in (3*len(geom)-6,3*len(geom)-5), '{}: incomplete frequency list'.format(path))
        require(all(math.isfinite(v) for v in frequencies), 'Nonfinite frequency')
        require(min(frequencies) > 0, '{}: imaginary/zero frequencies {}'.format(path, min(frequencies)))
    shielding = {}
    for a, el, val in re.findall(r'^\s*(\d+)\s+([A-Z][a-z]?)\s+Isotropic\s*=\s*(' + NUMBER + ')', text, re.M):
        idx = int(a)
        require(idx not in shielding, '{}: multiple shielding tables; split Link1 jobs first'.format(path))
        shielding[idx] = (el, float(val.replace('D', 'E')))
    if stage in ('nmr','annpra_nmr','coupling_shielding'):
        require(len(shielding) == len(geom), '{}: incomplete shielding table'.format(path))
        require(all(shielding[i+1][0] == a[0] for i, a in enumerate(geom)), 'Shielding atom identity mismatch')
    require(all(math.isfinite(x) for a in geom for x in a[1:]), 'Invalid Gaussian geometry')
    require(all(math.isfinite(v) for _,v in shielding.values()), 'Nonfinite shielding')
    require(math.isfinite(float(energies[-1].replace('D','E'))), 'Nonfinite SCF energy')
    result={'geometry': geom, 'energy': float(energies[-1].replace('D', 'E')),
            'frequencies': frequencies, 'shielding': shielding}
    if stage in ('coupling','coupling_du4'):
        result['fc_hz']=parse_fc(text,len(geom))
    if stage=='ecd':
        result['transitions']=parse_transitions(text)
    return result


def _orca_last_cartesian(text):
    blocks = re.findall(
        r'CARTESIAN COORDINATES \(ANGSTROEM\)\s*\n\s*-+\s*\n(.*?)(?:\n\s*\n|\n\s*-{4,}|\Z)',
        text, re.S)
    require(bool(blocks), 'ORCA log missing atomic geometry')
    geom = []
    for row in blocks[-1].splitlines():
        p = row.split()
        if not p:
            continue
        require(len(p) == 4 and p[0] in ELEMENTS[1:], 'Unsupported ORCA coordinate row: ' + row)
        coords = [float(v) for v in p[1:]]
        require(all(math.isfinite(v) for v in coords), 'Nonfinite ORCA coordinate')
        geom.append([p[0]] + coords)
    require(bool(geom), 'Empty ORCA geometry block')
    return geom


def _orca_frequencies(text, natoms):
    pos = text.rfind('VIBRATIONAL FREQUENCIES')
    require(pos != -1, 'ORCA freq log missing VIBRATIONAL FREQUENCIES')
    all_modes = []
    started = False
    for line in text[pos:].splitlines()[1:]:
        match = re.match(r'^\s*(\d+):\s+([-+]?\d+(?:\.\d+)?)\s+cm\*\*-1', line)
        if match:
            started = True
            all_modes.append((int(match.group(1)), float(match.group(2))))
        elif re.match(r'^\s*\d+:', line):
            raise ValueError('Incomplete ORCA frequency mode row')
        elif started and (line.strip().startswith('NORMAL MODES') or line.strip().startswith('----')):
            break
    require(len(all_modes) == 3 * natoms, 'Incomplete ORCA frequency mode count')
    require(all(index == i for i, (index, _) in enumerate(all_modes)),
            'Invalid ORCA frequency mode indices')
    # Strip the 5 (linear) or 6 (nonlinear) translational/rotational zero modes.
    zero_count = 0
    for idx, val in all_modes[:6]:
        if abs(val) < 1e-6:
            zero_count += 1
        else:
            break
    vib = [val for idx, val in all_modes[zero_count:]]
    require(len(vib) in (3 * natoms - 6, 3 * natoms - 5), 'Unexpected ORCA vibrational mode count')
    require(all(math.isfinite(v) for v in vib), 'Nonfinite ORCA frequency')
    return vib


class NonpositiveFrequency(ValueError):
    """A complete ORCA mode list with a nonpositive vibrational minimum."""
    def __init__(self, path, minimum):
        self.minimum_cm1 = minimum
        super().__init__('{}: imaginary/zero frequencies {}'.format(path, minimum))


class UnverifiedOrcaResult(ValueError):
    """Conflicting process or SCF evidence is not a scientific exclusion."""


def _orca_energy(text, stage):
    normal = re.search(r'^[ \t*]*ORCA TERMINATED NORMALLY[ \t*]*$', text, re.M)
    if (not normal or text.count('ORCA TERMINATED NORMALLY') != 1
            or re.search(r'error termination|aborting the run|ORCA terminated abnormally|'
                         r'CP[- ]?SCF\b[^\n]*(?:not (?:fully )?converge|failed)', text, re.I)):
        raise UnverifiedOrcaResult('ORCA output invalid: missing or conflicting termination')
    energies = list(re.finditer(r'FINAL SINGLE POINT ENERGY[ \t]+(' + NUMBER + r')(?=\s|$)', text))
    if (not energies or (stage == 'sp' and text.count('FINAL SINGLE POINT ENERGY') != 1)
            or energies[-1].start() != text.rfind('FINAL SINGLE POINT ENERGY')
            or energies[-1].end() > normal.start()):
        raise UnverifiedOrcaResult('ORCA output invalid: missing or ambiguous final energy')
    # A retried SCF may recover. A later normal termination or optimization
    # banner alone does not prove that the final energy was converged.
    failure = re.compile(r'\bSCF[ \t]+(?:(?:(?:DID|HAS)[ \t]+)?NOT[ \t]+(?:FULLY[ \t]+)?CONVERGED?'
                         r'|(?:CONVERGENCE[ \t]+)?(?:FAILED|FAILURE))\b', re.I)
    recovery = re.compile(r'^[ \t*]*SCF[ \t]+CONVERGED\b', re.I | re.M)
    last_failure = max((m.end() for m in failure.finditer(text)), default=None)
    if last_failure is not None and not recovery.search(text, last_failure, energies[-1].start()):
        raise UnverifiedOrcaResult('ORCA output invalid: SCF not converged')
    energy = float(energies[-1][1].replace('D', 'E').replace('d', 'e'))
    require(math.isfinite(energy), 'Nonfinite ORCA energy')
    return energy


def orca_read(path, stage, xyz_path=None, *, expected_geometry=None):
    text = Path(path).read_text(errors='replace')
    require(re.search(r'Program Version\s+7\.0\.0\b',text), 'ORCA 7.0.0 required')
    energy = _orca_energy(text, stage)
    if stage == 'opt':
        require('THE OPTIMIZATION HAS CONVERGED' in text, '{}: ORCA optimization not converged'.format(path))
    if stage == 'opt' and xyz_path is not None and Path(xyz_path).is_file():
        geom = xyz_read(xyz_path)[-1][1]
    else:
        geom = _orca_last_cartesian(text)
    if expected_geometry is not None:
        if stage == 'opt':
            require(rms(expected_geometry, geom) < 100, 'ORCA optimization geometry changed excessively')
        else:
            require(rms(expected_geometry, geom) < 1e-4, f'ORCA {stage} geometry changed')
    frequencies = []
    if stage == 'freq':
        frequencies = _orca_frequencies(text, len(geom))
        if min(frequencies) <= 0:
            raise NonpositiveFrequency(path, min(frequencies))
    return {'geometry': geom, 'energy': energy, 'frequencies': frequencies, 'shielding': {}}


def rms(a, b):
    import numpy as np
    require([x[0] for x in a] == [x[0] for x in b], 'Atom identity/order mismatch')
    p, q = np.array([x[1:] for x in a],dtype=float), np.array([x[1:] for x in b],dtype=float)
    p -= p.mean(axis=0)
    q -= q.mean(axis=0)
    u, _, vt = np.linalg.svd(p.T @ q)
    correction = np.eye(3)
    correction[-1, -1] = np.linalg.det(u @ vt)
    return float(np.sqrt(((p @ (u @ correction @ vt) - q)**2).sum()/len(a)))


def artifact_stem(directory, cfg, software, stage):
    """Human-readable filenames for new projects; frozen legacy names stay valid."""
    directory = Path(directory)
    if cfg.get('output_layout') != 'direct_v1' or not re.fullmatch(r'c\d+', directory.parent.name):
        return 'job'
    candidate, conformer = directory.parents[2].name, directory.parent.name.upper()
    require(re.fullmatch(r'[A-Za-z0-9_-]+',candidate), 'Invalid candidate artifact name')
    if stage == 'opt':
        attempt = re.fullmatch(r'opt([123])', directory.name)
        require(attempt, 'Missing optimization attempt number')
        return '{}_opt_{}_{}_A{:02d}'.format(software,candidate,conformer,int(attempt[1]))
    phase = directory.name if stage in ('nmr','ecd') else stage
    return '{}_{}_{}_{}'.format(software,phase,candidate,conformer)


def orca_input(cfg, geom, template):
    from solvent_options import orca_text
    from v62_protocol import enabled
    text = orca_text(Path(template).read_text(encoding='utf-8'),cfg)
    if enabled(cfg):
        from solvent_options import canonical_solvent
        require(cfg['sp_solvation'] == 'smd', 'COSMO-RS adapter pending site validation')
        solvent = canonical_solvent(cfg['solvent'])
        block = ' CPCM\n%cpcm\n  smd true\n  smdsolvent "'+solvent+'"\nend'
        text, count = re.subn(r'(?i)[ \t]+CPCM\([^)]+\)', block, text)
        require(count == 1 and 'wB97M-V' in text, 'Expected V6.2 single-point template')
    text = re.sub(r'%maxcore\s+\d+', '%maxcore {}'.format(cfg['orca_maxcore_mb']), text, flags=re.I)
    text = re.sub(r'nprocs\s+\d+', 'nprocs {}'.format(cfg['cores']), text, flags=re.I)
    text = re.sub(r'\* xyz\s+0\s+1', '* xyz {} {}'.format(cfg['charge'], cfg['multiplicity']), text)
    if geom is not None:
        text = text.replace('[GEOMETRY]', geometry_text(geom))
    return text


def orca_opt_freq_input(template, cfg, geom=None, *, variant=None):
    from solvent_options import orca_text
    text = Path(template).read_text(encoding='utf-8').replace('\r\n', '\n')
    engine = cfg.get('opt_engine', 'orca_r2scan3c')
    routes = re.findall(r'(?m)^![^\n]*', text)
    require(len(routes) == 1, 'ORCA template should contain one simple input line')
    method_line = routes[0]
    if engine in ORCA_OPT_ENGINES and ORCA_OPT_ENGINES[engine] != 'r2SCAN-3c':
        method_line = method_line.replace('r2SCAN-3c', ORCA_OPT_ENGINES[engine], 1)
    if variant is not None:
        from v62_protocol import enabled
        if variant == 'rescue_freq':
            # Match the integration grid used by opt3. Initial frequencies keep their original grid.
            require(enabled(cfg) and 'B97-3c Freq' in method_line and 'DEFGRID' not in method_line.upper(),
                    'Invalid V6.2 rescue frequency template')
            method_line = method_line.replace('B97-3c Freq', 'B97-3c DEFGRID3 Freq', 1)
        else:
            require(enabled(cfg) and 'B97-3c Opt' in method_line, 'Invalid V6.2 optimization template')
            route = {'opt1': 'DEFGRID1 LooseOpt', 'opt2': 'Opt', 'opt3': 'DEFGRID3 TightOpt'}[variant]
            method_line = method_line.replace('B97-3c Opt', 'B97-3c '+route, 1)
    if method_line != routes[0]:
        text = text.replace(routes[0], method_line, 1)
    opt_model = {'model': 'CPCM'} if cfg.get('opt_solvation', 'none') == 'cpcm' else None
    text = orca_text(text, dict(cfg, orca_solvation=opt_model))
    text = re.sub(r'%maxcore\s+\d+', '%maxcore {}'.format(cfg['orca_maxcore_mb']), text, flags=re.I)
    text = re.sub(r'nprocs\s+\d+', 'nprocs {}'.format(cfg['cores']), text, flags=re.I)
    text = re.sub(r'\* xyz\s+0\s+1', '* xyz {} {}'.format(cfg['charge'], cfg['multiplicity']), text)
    if geom is not None:
        text = text.replace('[GEOMETRY]', geometry_text(geom))
    return text


def parse_orca_transitions(text):
    require(re.search(r'Program Version\s+7\.0\.0\b',text),'Expected ORCA 7.0.0 ECD output')
    require(text.count('ORCA TERMINATED NORMALLY') == 1, 'ORCA ECD calculation did not terminate normally')
    require('SCF NOT CONVERGED' not in text, 'ORCA ECD SCF did not converge')

    def _parse_cd_block(header_pat):
        matches = list(re.finditer(header_pat, text))
        require(len(matches) == 1, 'Expected one ORCA ECD table for: ' + header_pat)
        rows = {}
        in_data = False
        for line in text[matches[0].end():].splitlines():
            s = line.strip()
            if not s or set(s) <= {'-'}:
                if in_data and not s:
                    break
                continue
            m = re.search(r'->\s*(\d+)-\d+\s*\S*\s+(.+)$', s)
            if not m:
                if in_data:
                    break
                continue
            in_data = True
            n = int(m.group(1))
            nums = m.group(2).split()
            require(len(nums) >= 7, 'Unexpected ORCA CD row: ' + s)
            # Rightmost 7 numeric fields: eV, cm-1, nm, R(1e40*cgs), MX, MY, MZ
            e_ev, _, nm, r_val = float(nums[-7]), float(nums[-6]), float(nums[-5]), float(nums[-4])
            require(n not in rows, 'Duplicate ORCA ECD state: ' + str(n))
            require(all(math.isfinite(v) for v in (e_ev, nm, r_val)), 'Nonfinite ORCA ECD value')
            rows[n] = (e_ev, nm, r_val)
        return rows

    vel = _parse_cd_block(r'CD SPECTRUM VIA TRANSITION VELOCITY DIPOLE MOMENTS')
    ele = _parse_cd_block(r'CD SPECTRUM VIA TRANSITION ELECTRIC DIPOLE MOMENTS')
    require(vel and set(vel) == set(range(1, len(vel) + 1)), 'Missing/noncontiguous ORCA velocity CD states')
    require(set(ele) == set(vel), 'ORCA electric/velocity CD state mismatch')

    fosc = {}
    abs_m = list(re.finditer(r'ABSORPTION SPECTRUM VIA TRANSITION ELECTRIC DIPOLE MOMENTS', text))
    if len(abs_m) == 1:
        in_data = False
        for line in text[abs_m[0].end():].splitlines():
            s = line.strip()
            if not s or set(s) <= {'-'}:
                if in_data and not s:
                    break
                continue
            m = re.search(r'->\s*(\d+)-\d+\s*\S*\s+(.+)$', s)
            if not m:
                if in_data:
                    break
                continue
            in_data = True
            nums = m.group(2).split()
            n=int(m.group(1))
            require(n in vel and n not in fosc and len(nums)>=4,'Unexpected ORCA absorption state')
            require(abs(float(nums[0])-vel[n][0])<1e-4,'ORCA absorption/CD energy mismatch')
            fosc[n]=float(nums[3])
            require(math.isfinite(fosc[n]) and fosc[n]>=0,'Invalid oscillator strength')
    require(set(fosc)==set(vel),'Missing or ambiguous ORCA absorption spectrum')
    states = []
    for n in sorted(vel):
        e_ev, nm, r_vel = vel[n]
        e_el, nm_el, r_len = ele[n]
        require(abs(e_ev - e_el) < 1e-4, 'ORCA CD electric/velocity energy mismatch')
        require(e_ev > 0 and nm > 0 and abs(nm_el-nm)<0.051, 'Invalid ORCA TD transition')
        # ORCA prints wavelength rounded to 0.1 nm; use 0.051 nm tolerance
        require(abs(nm - HC_EV_NM / e_ev) <= 0.051, 'ORCA TD energy/wavelength mismatch')
        states.append({
            'state': n,
            'energy_ev': e_ev,
            'wavelength_nm': nm,
            'oscillator_strength': fosc[n],
            'r_length': r_len,
            'r_velocity': r_vel,
        })
    return states


def orca_ecd_read(log_path):
    text = Path(log_path).read_text(encoding='utf-8', errors='replace')
    geom = _orca_last_cartesian(text)
    transitions = parse_orca_transitions(text)
    return {'geometry': geom, 'transitions': transitions}


def shermo_gibbs(log):
    matches = re.findall(r'Sum of electronic energy and thermal correction to G:\s*('+NUMBER+')', log.read_text())
    require(len(matches) == 1, 'Expected one Shermo Gibbs energy: '+str(log))
    energy = float(matches[0].replace('D','E').replace('d','e'))
    require(math.isfinite(energy), 'Nonfinite Shermo Gibbs energy')
    return energy


def shermo_settings(cfg, template):
    """Render the same Shermo input for a preview and a live weight calculation."""
    sher = cfg['shermo']
    settings = Path(template).read_text()
    allowed = {'T','P','ilowfreq','intpvib','ravib','sclZPE','sclheat','sclS','sclCV','conc','imode','defmass'}
    for key, val in sher.items():
        require(key in allowed, 'Unsupported Shermo setting: '+key)
        require('\n' not in str(val) and '\r' not in str(val), 'Invalid Shermo setting value')
        pattern = r'(?m)^[ \t]*'+re.escape(key)+r'[ \t]*=.*$'
        line = key+'= '+str(val)
        if re.search(pattern, settings):
            settings = re.sub(pattern, lambda _: line, settings)
        else:
            settings = line+'\n'+settings
    return settings
