"""Offline ECD tests and optional replay using the V4.6 validation archive."""
import csv,json,tempfile,sys
from pathlib import Path
from html import escape
import numpy as np
import ecd,ecd_compare as ec,module_options as mo,nmrflow as nf,diagnostic_report as dr

def check(root):
    cfg=dict(cores=8,charge=0,multiplicity=1,candidates=[{'id':'A'}],
             modules=dict(base='conformers',ecd=True,ecd_states=2,ecd_solvent='acetonitrile'))
    geom=[['C',0,0,0],['O',1,0,0]]
    row=dict(id='c1',geometry=geom,nmr_weight=1.,ecd={})
    for mid,sign in [('01',1),('02',-1)]:
        d=root/'A'/mid
        d.mkdir(parents=True)
        template=(nf.ROOT/'resources'/('07_orca_tem'+mid+'_ecd.inp')).read_text()
        try: mo.ecd_orca_text(template.replace('tda false','tda true'),cfg)
        except ValueError: pass
        else: raise AssertionError('TDA accepted')
        deck=mo.ecd_orca_text(template,cfg,geom)
        assert 'nroots 2' in deck and 'smdsolvent "acetonitrile"' in deck
        inp=d/'test.inp';inp.write_bytes(deck.encode())
        log=d/'test.log'
        txt='Program Version 7.0.0\nCARTESIAN COORDINATES (ANGSTROEM)\n----\nC 0 0 0\nO 1 0 0\n\n'
        for kind in ('ABSORPTION SPECTRUM VIA TRANSITION ELECTRIC','CD SPECTRUM VIA TRANSITION ELECTRIC','CD SPECTRUM VIA TRANSITION VELOCITY'):
            txt+=kind+' DIPOLE MOMENTS\n'
            val=.2 if kind.startswith('ABS') else sign
            txt+=f'0-1A -> 1-1A 5 40327 248.0 {val} 0 0 0\n0-1A -> 2-1A 7 56459 177.1 0 0 0 0\n\n'
        log.write_text(txt+'ORCA TERMINATED NORMALLY')
        nf.save(d/'receipt.json',dict(engine='orca',stage='ecd',input_sha256=nf.digest(inp),output_sha256=nf.digest(log),ecd_states=2))
        row['ecd'][mid]=str(log)
    nf.save(root/'A/conformers.json',dict(config=cfg,records=[row],nmr_ids=['c1'],coverage_within_computed_ensemble=1))
    (root/'experiment_ecd.csv').write_text('wavelength_nm,delta_epsilon\n'+''.join(f'{i},{np.exp(-((i-248)/10)**2)}\n' for i in range(190,301)))
    ecd.export_all(cfg,root,root)
    dest=root/'module_exports/ecd'
    meta=json.loads((dest/'metadata.json').read_bytes())
    assert '构型证据不足' in dr._ecd_report_detail(meta,escape)
    assert any(p['method']=='TDDFT' for p in dr._ecd_plots(dest,meta))
    assert ec.pearson(np.ones(6),np.arange(6)) is None
    inp.write_text('invalid')
    try: ecd.export_all(cfg,root,root)
    except ValueError as err: assert 'template' in str(err)
    else: raise AssertionError('edited input accepted')
    print('PASS ORCA ECD mock export, conflict, HTML, TDA and tamper rejection')

def read(path):
    with path.open(encoding='utf-8-sig') as f: return list(csv.DictReader(f))

def replay(src,out):
    out.mkdir(exist_ok=True)
    cases=[('dys','dys_revised',190,250,1),('dys','dys_exp_01',190,280,-1),
           ('blu02','blu02_1B_minus1',201,385,1),('blu02','blu03_1A_plus1',201,385,-1),
           ('gla','gla_natural',190,250,1),('gla','gla_synthetic',190,250,1)]
    report={}
    for family,name,lo,hi,orientation in cases:
        folder=out/name;folder.mkdir(exist_ok=True)
        base=src/family
        exp=ecd.experimental(base/('experiment_ecd_'+name+'.csv'))
        archive_width=.50 if family=='dys' else .35
        methods={};errors={}
        for mid in ('01','02'):
            ts=[{k:(v if k=='conformer' else float(v)) for k,v in r.items()} for r in read(base/f'method{mid}_transitions.csv')]
            groups={t['conformer']:t['weight'] for t in ts}
            assert abs(sum(groups.values())-1)<1e-7 and all([t['state'] for t in ts if t['conformer']==c]==list(range(1,51)) for c in groups)
            curves=read(base/f'method{mid}_curves.csv')
            for gauge,col in [('velocity','calc_vel_de'),('length','calc_len_de')]:
                key='r_'+gauge
                weighted=[dict(t,**{key:t[key]*t['weight']}) for t in ts]
                pred=ecd.spectrum(weighted,[float(r['wavelength_nm']) for r in curves],archive_width,gauge)
                error=float(max(abs(pred-[float(r[col]) for r in curves])))
                errors[mid+'_'+gauge]=error
                assert error<1e-5,(name,mid,gauge,error)
            # Only these labelled mirror controls have opposite configuration.
            methods[mid]=[dict(t,r_velocity=orientation*t['r_velocity'],r_length=orientation*t['r_length']) for t in ts]
        a=dict(mo.DEFAULT_ANALYSIS,ecd_min_nm=lo,ecd_max_nm=hi)
        group=ec.compare(folder,name,methods,exp,a)
        report[name]=dict(group,orientation=orientation,archive_fwhm_ev=archive_width,comparison_fwhm_ev=a['ecd_fwhm_ev'],max_abs_errors=errors)
        if archive_width!=a['ecd_fwhm_ev']:
            sub=folder/'archive_width';sub.mkdir(exist_ok=True)
            report[name]['archived_comparison']=ec.compare(sub,name,methods,exp,dict(a,ecd_fwhm_ev=archive_width))
        print(name,max(errors.values()),[(round(r['raw_r'],3),r['scan_shift_nm'],round(r['scan_r'],3)) for r in group['metrics']],group['status'])
    nf.save(out/'replay.json',report)

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as d: check(Path(d))
    if len(sys.argv)==3: replay(Path(sys.argv[1]),Path(sys.argv[2]))
