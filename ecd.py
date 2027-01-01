"""TDDFT ECD transitions, Boltzmann averaging and traceable unaltered plots."""
import csv
import json
import math
from pathlib import Path
import tempfile
import time
from ecd_compare import plot, spectrum
from module_options import analysis,options
from science_config import ROOT, manifest_matches_config
from science_formats import (HC_EV_NM, orca_ecd_read, parse_orca_transitions,
                             parse_transitions, rms, table, write_csv)
from science_runtime import digest, publish_directory, require, save


def experimental(path):
    if not Path(path).is_file():return None
    rows=table(path);require(len(rows)>=2,'ECD experimental curve requires at least two points')
    values=[(float(r['wavelength_nm']),float(r['delta_epsilon'])) for r in rows]
    require(all(math.isfinite(x) and math.isfinite(y) and x>0 for x,y in values),'Invalid experimental ECD point')
    require(len({x for x,y in values})==len(values),'Duplicate experimental wavelength')
    return values  # Do not truncate, smooth, clip, replace a baseline or change signs.


def export_all(cfg,output,config_dir,destination=None,*,evidence=None):
    import numpy as np
    from module_options import ecd_orca_text
    from ecd_compare import compare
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
    publish_directory(pending, final)
