"""V5 ORCA 7 property engine. Parser shared with the validated recalc runner."""
import re, json, math, itertools, hashlib
from pathlib import Path

from science_runtime import digest, run_orca, save, current

ROOT = Path(__file__).resolve().parent / 'profiles' / 'v5_orca7'


def load(name):
    return json.loads((ROOT / name).read_bytes())


REG = load('v5_registry.json')
SHIELD = REG['shielding_methods']
J = REG['coupling_methods']['JHH_fast']
FC = {'J2': ('pcJ-1', J['fc_global_origin_slope'])}
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?"
PAIR = re.compile(r"J\[\s*(\d+)\s*,\s*(\d+)\s*\]\s*\(\s*FC\s*\).*?\biso\s*=\s*(" + NUMBER + r")", re.I)
HEADER = re.compile(r"NUCLEUS\s+A\s*=\s*(\d+)\s*H\s+NUCLEUS\s+B\s*=\s*(\d+)\s*H", re.I)


def require(test: bool, message: str) -> None:
    if not test:
        raise ValueError(message)


def number(s: str) -> float:
    v = float(s.upper().replace("D", "E"))
    require(math.isfinite(v), "nonfinite output")
    return v


def parse(txt: str, els: list[str], method: str) -> dict:
    require(bool(re.search(r"Program Version\s+7\.0\.0\b", txt)), "version mismatch")
    require(
        txt.count("ORCA TERMINATED NORMALLY") == 1
        and not re.search(
            r"SCF (?:NOT CONVERGED|DID NOT CONVERGE)|error termination|aborting the run|CP[- ]?SCF.*(?:not converged|failed)",
            txt,
            re.I,
        ),
        "incomplete or failed job",
    )
    energies = re.findall(r"FINAL SINGLE POINT ENERGY\s+(" + NUMBER + r")", txt)
    require(bool(energies), "missing electronic energy")
    result = dict(energy_Eh=number(energies[-1]), index_base=0, method=method, engine="ORCA 7.0.0")
    if method in {x['legacy_id'] for x in SHIELD.values()}:
        marker = "CHEMICAL SHIELDING SUMMARY (ppm)"
        require(txt.count(marker) == 1, "missing or repeated shielding table")
        got = {}
        for line in txt.split(marker)[1].splitlines():
            match = re.match(r"^\s*(\d+)\s+([A-Za-z]{1,2})\s+(" + NUMBER + r")(?:\s|$)", line)
            if not match:
                if got and (not line.strip() or line.strip().startswith("---")):
                    break
                continue
            i = int(match[1])
            require(i < len(els) and els[i] == match[2] and i not in got, "wrong or duplicate shielding index")
            got[i] = number(match[3])
        require({i for i, e in enumerate(els) if e in ("C", "H")} <= set(got), "incomplete C/H")
        result["shielding"] = [dict(atom_index=i, element=els[i], sigma_ppm=got[i]) for i in sorted(got)]
    else:
        pairs = {}
        current = None
        for line in txt.splitlines():
            hdr = HEADER.search(line)
            if hdr:
                current = tuple(sorted(map(int, hdr.groups())))
            match = PAIR.search(line)
            if match:
                pair = tuple(sorted((int(match[1]), int(match[2]))))
                value = number(match[3])
            elif current and re.search("Fermi contact", line, re.I) and re.search(r"\biso\s*=", line, re.I):
                pair = current
                value = number(re.search(r"\biso\s*=\s*(" + NUMBER + r")", line, re.I)[1])
            else:
                continue
            require(pair not in pairs or pairs[pair] == value, "conflicting FC")
            pairs[pair] = value
        expected = set(itertools.combinations([i for i, e in enumerate(els) if e == "H"], 2))
        require(bool(expected) and set(pairs) == expected, "missing or invalid H-H indices")
        result["fc_scale"] = FC[method][1]
        result["pairs"] = [
            dict(atom_i=i, atom_j=j, fc_hz=v, scaled_fc_hz=v * FC[method][1])
            for (i, j), v in sorted(pairs.items())
        ]
    return result



SOLV = {'chloroform':'CDCl3', 'methanol':'CD3OD', 'dmso':'DMSO'}
ECHO = {'dmso':'DIMETHYLSULFOXIDE', 'dichloromethane':'DICHLOROMETHANE'}


def shielding_maxcore(maxcore):
    return min(3000, maxcore)


def deck(cfg, method, geom=None):
    solvent = cfg['solvent']
    if method in SHIELD:
        route = SHIELD[method]['route'].format(solvent=REG['cpcm_solvent_map'][solvent])
        section = '  Nuclei = all C { shift }\n  Nuclei = all H { shift }'
        memory = shielding_maxcore(cfg["orca_maxcore_mb"])
    else:
        require(method == 'JHH_fast', 'Unknown property tier')
        route = J['route']
        radius = '[max(12, max_HH_distance+1)]'
        if geom is not None:
            hh = [a[1:] for a in geom if a[0]=='H']
            require(len(hh)>=2, 'JHH requires at least two explicit H')
            radius = '%.2f' % max(12., 1+max(math.dist(a,b) for a,b in itertools.combinations(hh,2)))
        section = '  Nuclei = all H { ssfc, ist = 1 }\n  SpinSpinRThresh '+radius
        memory = 2000
    coords = '[GEOMETRY]' if geom is None else '\n'.join(' '.join(map(str,a)) for a in geom)
    return (f"! {route}\n%pal nprocs {cfg['cores']} end\n%maxcore {min(memory,cfg['orca_maxcore_mb'])}\n"
            f"* xyz {cfg['charge']} {cfg['multiplicity']}\n{coords}\n*\n%eprnmr\n{section}\nend\n")


def values(log, cfg, method, geom):
    txt = Path(log).read_text(encoding='utf8', errors='replace')
    legacy = SHIELD.get(method,J)['legacy_id']
    result = parse(txt,[a[0] for a in geom],legacy)
    if method in SHIELD:
        sol = cfg['solvent']
        match=re.search(r'Solvent:\s+\.\.\.\s*([^\r\n]+)',txt)
        names={sol.upper(),ECHO.get(sol),REG['cpcm_solvent_map'][sol].upper()}
        names.update({'dmf':['N,N-DIMETHYLFORMAMIDE','DIMETHYLFORMAMIDE'],'thf':['TETRAHYDROFURAN']}.get(sol,[]))
        require(match and match[1].strip().upper() in names,'CPCM solvent mismatch: '+sol)
        return {'shielding':{v['atom_index']+1:(v['element'],v['sigma_ppm']) for v in result['shielding']},
                'geometry':geom}
    return {'fc_hz':{f"{v['atom_i']+1},{v['atom_j']+1}":v['fc_hz'] for v in result['pairs']},'geometry':geom}


def read(log,cfg,method,geom):
    log = Path(log)
    inp = log.with_suffix('.inp')
    receipt = json.loads((log.parent/'receipt.json').read_bytes())
    require(isinstance(receipt, dict) and receipt.get('stage') == method
            and receipt.get('status') == 'complete' and receipt.get('engine') == REG['engine']
            and receipt.get('input_sha256') == digest(inp)
            and receipt.get('output_sha256') == digest(log) and inp.read_bytes()==deck(cfg,method,geom).encode(),
            'Stale or mismatched ORCA receipt '+str(log))
    return values(log,cfg,method,geom)


def run(directory,cfg,method,geom):
    inp,log,receipt = (directory/name for name in ('nmr.inp','nmr.log','receipt.json'))
    if receipt.exists():
        read(log,cfg,method,geom)
    else:
        require(not log.exists(), "Unfinished ORCA property, archive before retry: "+str(log))
        current().check(cfg, directory)
        directory.mkdir(parents=True,exist_ok=True)
        inp.write_bytes(deck(cfg,method,geom).encode())
        run_orca(cfg,inp,directory,log)
        values(log,cfg,method,geom)
        save(receipt,dict(stage=method,status='complete',engine=REG['engine'],input_sha256=digest(inp),output_sha256=digest(log)))
    return str(log)


def provenance(sol, mid):
    key=REG['solvent_transfer'][sol]
    native={v:k for k,v in SOLV.items()}[key]
    refs=load('tms_6solv.json')
    ident=SHIELD[mid]['legacy_id']
    source=next((s for s in (sol,native) if ident in refs.get(s,{})), 'chloroform')
    return dict(cpcm=sol,TMS_source=source,TMS_transfer=source!=sol,
                STX150_source='chloroform',DP4_transfer=sol!='chloroform',
                STS_source=key,STS_transfer=native!=sol,STS_scheme='C')


def _load_sts_heavy(spec):
    """Load validated ORCA 7 heavy-atom linear corrections for Scheme C."""
    name = spec.get('sts_heavy_profile')
    if not name:
        return {}, {}
    heavy_path = ROOT / name
    if not heavy_path.is_file():
        return {}, {}
    base_sha = hashlib.sha256((ROOT / spec['sts_profile']).read_bytes()).hexdigest()
    payload = load(name)
    require(payload.get('base_sha256') == base_sha, 'Mismatched STS heavy-atom profile base_sha256 for ' + name)
    require(payload.get('status') == 'exploratory', 'Unexpected heavy-atom profile status')
    method_data = (payload.get('methods') or {}).get(spec['sts_method_key']) or {}
    sp3_buckets = ('sp3-CH3', 'sp3-CH2/CH/C')
    sp2_buckets = ('sp2-CH2', 'sp2-CH', 'sp2-C', 'C=O', 'X-C=O', 'COOH')
    label_map = {
        'sp3': [
            ('Cl_sp3', ('C-Cl', 'Cl')),
            ('Br_sp3', ('C-Br', 'Br')),
            ('S_sp3', ('C-S', 'S')),
            ('sp3-C-OSO2R_sp3', ('C-OSO2R', 'sp3-C-OSO2R')),
        ],
        'sp2': [
            ('Cl_sp2', ('C-Cl', 'Cl')),
            ('Br_sp2', ('C-Br', 'Br')),
            ('S_sp2', ('C-S', 'S')),
        ],
    }
    heavy, heavy_meta = {}, {}
    for hyb, buckets in (('sp3', sp3_buckets), ('sp2', sp2_buckets)):
        for tag, aliases in label_map[hyb]:
            rec = method_data.get(tag)
            if not rec or rec.get('scope') != 'unique' or int(rec.get('compounds', 0)) < 6:
                continue
            require(rec.get('method') == spec['sts_method_key'] and rec.get('tag') == tag,
                    'Mismatched heavy-atom method or class for ' + tag)
            pair = (float(rec['slope']), float(rec['intercept']))
            meta = {
                'tag': tag,
                'compounds': int(rec['compounds']),
                'solvents': rec.get('solvents', ''),
                'sigma_min': float(rec['sigma_min']),
                'sigma_max': float(rec['sigma_max']),
            }
            for bk in buckets:
                for alias in aliases:
                    key = f'{bk}|{alias}'
                    heavy[key] = pair
                    heavy_meta[key] = meta
    return heavy, heavy_meta


def parameters(cfg):
    sol=cfg['solvent']
    dp,sts={},{}
    for mid in cfg['methods']:
        spec=SHIELD[mid]
        profile=load(spec['dp4plus_profile'])
        require(profile['engine']['version']=='7.0.0' and profile['property']['route']=='! '+spec['route'].format(solvent='chloroform'),
                'Mismatched DP4+ profile '+mid)
        cal=profile['calibration']
        dist=cal['distributions']
        tms={e:profile['reference']['sigma_'+e] for e in 'CH'}
        src=provenance(sol,mid)['TMS_source']
        if src!='chloroform':
            ref=load('tms_6solv.json')[src].get(spec['legacy_id'])
            require(ref is not None, 'Missing solvent-specific TMS for '+mid+' / '+sol)
            tms={e:ref[e] for e in 'CH'}
        dp[mid]=dict(TMS=tms, use_fractional_df=True, linear_fit=cal['linear_fit'],
                     unscaled={e+'_'+h:[dist[e+'_unscaled_'+h][k] for k in ('loc','scale','df')]
                               for e in 'CH' for h in ('sp2','sp3')},
                     scaled={e:[dist[e+'_scaled'][k] for k in ('scale','df')] for e in 'CH'})
        if sol in REG['solvent_transfer']:
            data=load(spec['sts_profile'])
            require(data['strategy']==spec['sts_strategy'],'Wrong STS strategy')
            buckets=data['methods'][spec['sts_method_key']]['solvents'][REG['solvent_transfer'][sol]]['buckets']
            require(len(buckets)==10,'Incomplete STS buckets')
            heavy, heavy_meta = _load_sts_heavy(spec)
            sts[mid]=dict(scale={k:(v['slope'],v['intercept_ppm']) for k,v in buckets.items()},
                          heavy=heavy, heavy_meta=heavy_meta, buckets=buckets, scheme='C')
    return dict(dp4=dp,sts=sts)


def branches(cfg):
    result=[]
    for mid in cfg['methods']:
        for kind in ('dp4plus','sts'):
            policy=provenance(cfg['solvent'],mid)
            notes=['B97-3c geometry and normalized selected populations; comparison within candidates only']
            if kind=='dp4plus' and cfg['solvent']!='chloroform':
                notes.append('TMS from '+policy['TMS_source']+'; STX150 chloroform error model transferred, exploratory')
            if kind=='sts':
                notes.append('Scheme C, '+policy['STS_source']+(' exploratory transfer' if policy['STS_transfer'] else ' matched')+', no refit or multiplication with DP4+')
            result.append(dict(kind=kind,method=mid,parameter_key=mid,allow_exploratory=True,differences=notes))
    return result
