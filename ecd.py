"""TDDFT ECD transitions, Boltzmann averaging and traceable unaltered plots."""
import csv
import json
import math
from pathlib import Path
import re
import tempfile
import time
from module_options import analysis,options

HC_EV_NM=1239.8419843320026


def parse_transitions(text):
    from nmrflow import require,NUMBER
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



def parse_orca_transitions(text):
    from nmrflow import require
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


def spectrum(transitions,wavelengths,fwhm_ev,gauge='velocity',energy_scale=1.0,shift_nm=0.0):
    """Gaussian broadening, Δε in L mol^-1 cm^-1; ORCA R unit is 10^-40 cgs.

    FWHM=2 sqrt(ln 2) width, where width is the half width at 1/e height.
    Nugroho & Morita, DOI 10.1007/s11418-013-0768-x, equation 1.
    Energy and Gaussian width are both in eV; their conversion factors cancel.
    A wavelength shift is a display translation, not a fitted correction.
    """
    import numpy as np
    from nmrflow import require
    require(fwhm_ev>0 and energy_scale>0 and gauge in ('length','velocity'),'Invalid ECD broadening')
    nm=np.asarray(wavelengths,dtype=float)-shift_nm
    require(np.all(nm>0),'ECD shift produces nonpositive wavelength')
    width=fwhm_ev/(2*math.sqrt(math.log(2)))
    energy=HC_EV_NM/nm;curve=np.zeros_like(energy)
    for t in transitions:
        ei=t['energy_ev']*energy_scale
        curve+=ei*t['r_'+gauge]*np.exp(-((energy-ei)/width)**2)
    return curve/(22.96*width*math.sqrt(math.pi))


def experimental(path):
    from nmrflow import require
    from postprocess import table
    if not Path(path).is_file():return None
    rows=table(path);require(len(rows)>=2,'ECD experimental curve requires at least two points')
    values=[(float(r['wavelength_nm']),float(r['delta_epsilon'])) for r in rows]
    require(all(math.isfinite(x) and math.isfinite(y) and x>0 for x,y in values),'Invalid experimental ECD point')
    require(len({x for x,y in values})==len(values),'Duplicate experimental wavelength')
    return values  # Do not truncate, smooth, clip, replace a baseline or change signs.


def plot(path,wavelengths,curves,exp=None,normalize=False,title='ECD',individual=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    fig,ax=plt.subplots(figsize=(8,4.8),constrained_layout=True)
    def scaled(y):
        y=np.asarray(y,dtype=float);peak=np.max(np.abs(y))
        return y/peak if normalize and peak else y
    if individual and not normalize:
        for label,y in individual.items():ax.plot(wavelengths,y,color='#9aa7b0',alpha=.35,lw=.65)
    for label,y in curves.items():ax.plot(wavelengths,scaled(y),lw=1.65,label=label)
    if exp is not None:ax.plot([r[0] for r in exp],scaled([r[1] for r in exp]),color='black',lw=1.8,label='Experiment (raw)')
    ax.axhline(0,color='#77848d',lw=.7);ax.set(xlabel='Wavelength / nm',ylabel='Normalized ECD / a.u.' if normalize else r'$\Delta\epsilon$ / L mol$^{-1}$ cm$^{-1}$',title=title)
    ax.legend(frameon=False);ax.grid(alpha=.15)
    for suffix in ('.png','.svg'):fig.savefig(Path(path).with_suffix(suffix),dpi=200)
    plt.close(fig)


def export_all(cfg,output,config_dir,destination=None,*,evidence=None):
    import numpy as np
    from nmrflow import require,save,digest,orca_ecd_read,rms,manifest_matches_config,ROOT
    from module_options import ecd_orca_text
    from ecd_compare import compare
    from postprocess import write_csv
    output,config_dir=Path(output),Path(config_dir);a,m=analysis(cfg),options(cfg)
    wavelengths=np.arange(float(a['ecd_min_nm']),a['ecd_max_nm']+a['ecd_step_nm']*.5,a['ecd_step_nm'])
    from module_options import experimental_evidence
    evidence = experimental_evidence(cfg, config_dir, 'ecd', evidence)
    exp_path = evidence['files'].get('ecd_experiment')
    exp = experimental(exp_path) if exp_path is not None else None
    final = Path(destination) if destination is not None else output/'module_exports/ecd'
    parent = final.parent
    parent.mkdir(parents=True, exist_ok=True)
    pending=Path(tempfile.mkdtemp(prefix='.ecd_pending_',dir=str(parent)))
    allcurves={mid:{} for mid in m['ecd_methods']};provenance=[];coverage={};comparison={}
    for candidate in cfg['candidates']:
        cid=candidate['id'];manifest=output/cid/'conformers.json';state=json.loads(manifest.read_text(encoding='utf-8'))
        require(manifest_matches_config(state, cfg),
                'ECD manifest/config mismatch for '+cid+'; finish pending calculations')
        chosen=[r for r in state['records'] if r['id'] in state['nmr_ids']]
        methods={}
        require(len(set(state['nmr_ids']))==len(chosen)==len(state['nmr_ids']) and
                {r['id'] for r in chosen}==set(state['nmr_ids']) and
                all(r['nmr_weight']>=0 for r in chosen),'Invalid ECD conformer set')
        require(chosen and abs(sum(r['nmr_weight'] for r in chosen)-1)<1e-8,'Invalid ECD weights')
        coverage[cid]=state['coverage_within_computed_ensemble']
        for mid in m['ecd_methods']:
            dest=pending/cid/('method'+mid);dest.mkdir(parents=True)
            raw_curve=np.zeros_like(wavelengths);display=np.zeros_like(wavelengths);individual={};transitions=[]
            for row in chosen:
                log=Path(row['ecd'][mid]);receipt=json.loads((log.parent/'receipt.json').read_text(encoding='utf-8'))
                require(receipt.get('engine')=='orca' and m['ecd_engine']=='orca','Expected ORCA ECD receipt')
                inp_path=log.with_suffix('.inp')
                template=(ROOT/'resources'/('07_orca_tem'+mid+'_ecd.inp')).read_text(encoding='utf-8')
                require(inp_path.read_bytes()==ecd_orca_text(template,cfg,row['geometry']).encode('utf-8'),'ECD template/config mismatch')
                require(receipt['output_sha256']==digest(log) and receipt['input_sha256']==digest(inp_path) and receipt['stage']=='ecd','ECD receipt/input/output hash mismatch')
                parsed=orca_ecd_read(log)
                require(rms(parsed['geometry'],row['geometry'])<1e-4,'ECD geometry/manifest mismatch')
                expected_states = receipt.get('ecd_states', m['ecd_states'])
                require(len(parsed['transitions'])==expected_states==m['ecd_states'],'Unexpected ECD state count')
                provenance.append({'candidate':cid,'method':mid,'conformer':row['id'],'input_sha256':digest(inp_path),'sha256':digest(log),'path':str(log),'weight':row['nmr_weight']})
                for t in parsed['transitions']:transitions.append(dict(t,conformer=row['id'],weight=row['nmr_weight']))
                curve=spectrum(parsed['transitions'],wavelengths,a['ecd_fwhm_ev'],a['ecd_gauge'])
                raw_curve+=row['nmr_weight']*curve;individual[row['id']]=curve
                display+=row['nmr_weight']*spectrum(parsed['transitions'],wavelengths,a['ecd_fwhm_ev'],a['ecd_gauge'],a['ecd_energy_scale'],a['ecd_shift_nm'])
            write_csv(dest/'transitions.csv',list(transitions[0]),transitions)
            headers=['wavelength_nm','raw_delta_epsilon','display_delta_epsilon']+list(individual)
            with (dest/'curves.csv').open('w',encoding='utf-8-sig',newline='') as f:
                w=csv.writer(f);w.writerow(headers)
                w.writerows([[nm,raw_curve[i],display[i]]+[v[i] for v in individual.values()] for i,nm in enumerate(wavelengths)])
            plot(dest/'ecd_raw',wavelengths,{'Boltzmann average (raw)':raw_curve},exp,title=cid+' / ECD '+mid,individual=individual)
            adjusted=a['ecd_energy_scale']!=1.0 or a['ecd_shift_nm']!=0
            if adjusted:plot(dest/'ecd_display',wavelengths,{'Raw':raw_curve,'Explicitly adjusted':display},exp,title=cid+' / explicit display correction')
            if a['ecd_normalize']:plot(dest/'ecd_normalized',wavelengths,{'Boltzmann average':display},exp,normalize=True,title=cid+' / independently normalized curves')
            allcurves[mid][cid]=raw_curve
            methods[mid]=transitions
        comparison[cid]=compare(pending/cid,cid,methods,exp,a)
    for mid,curves in allcurves.items():plot(pending/('all_candidates_method'+mid),wavelengths,curves,exp,title='ECD method '+mid+' / raw curves')
    if exp is not None:
        import shutil
        shutil.copy2(exp_path,pending/'experiment_original.csv')
    unpaired = evidence['status'] == 'unpaired_for_sample'
    save(pending/'metadata.json',{'status':'unpaired_for_sample' if unpaired else 'ecd_exports_complete',
         'experiment_status':evidence['status'],
         'settings':dict(a, ecd_experiment='experiment_original.csv' if exp_path is not None else None),
         'comparison':comparison,'modules':m,'coverage':coverage,'provenance':provenance,
         'experimental_sha256':digest(exp_path) if exp is not None else None,
         'units':'delta_epsilon: L mol^-1 cm^-1; ORCA R: 10^-40 cgs',
         'protocol_difference':'Gas-phase optimized geometries and thermal corrections; ORCA weighting solvent is recorded separately; TDDFT uses its independent ECD solvent',
         'population_orca_solvation':cfg.get('orca_solvation',{'model':'gas'}),
         'population_solvent':cfg.get('solvent','chloroform') if cfg.get('orca_solvation') else None,
         'broadening_reference':'https://doi.org/10.1007/s11418-013-0768-x',
         'notes':['No experimental clipping/smoothing/baseline replacement/mirroring','No automatic shift, scale or candidate probability fit','Finite roots may not cover the requested short-wavelength range; inspect transitions and convergence']})
    if final.exists():final.rename(parent/('ecd_previous_'+time.strftime('%Y%m%d_%H%M%S')+'_'+pending.name[-6:]))
    pending.rename(final)
