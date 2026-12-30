"""Offline gaussian_disabled integration test. No external engine or scheduler."""
from pathlib import Path
import json, sys, tempfile, itertools, math
from unittest.mock import patch
from rdkit import Chem
from rdkit.Chem import AllChem
from scipy.stats import t
import project_console as pc, nmrflow as nf, orca7 as o, postprocess as pp
import module_options, coupling, spectrum, experiment_batch, diagnostic_report
import solvent_options, protocol_options
import openpyxl
import science_runtime
from workflow_execution import _Candidate


def fixture_runtime(cfg, candidate):
    port = _Candidate(Path(cfg['output']).parent, cfg, candidate,
                      resources=nf.ROOT/'resources', event=None, check_tool=None)
    return science_runtime._bind(port)


def fixture(argv,directory,log,env=None):
    assert argv[0]==sys.executable and argv[1]=='nmr.inp'
    txt=(directory/'nmr.inp').read_text()
    assert txt.index('* xyz')<txt.index('%eprnmr') and 'nprocs 8' in txt
    lines=txt.split('* xyz 0 1\n')[1].split('\n*')[0].splitlines()
    output=['Program Version 7.0.0','FINAL SINGLE POINT ENERGY -123.456']
    if 'ssfc' in txt:
        assert 'CPCM' not in txt and 'pcJ-1' in txt
        for i,j in itertools.combinations([i for i,a in enumerate(lines) if a.startswith('H ')],2):
            output.append(f'J[{i},{j}] (FC) iso = -12.00')
    else:
        assert 'CPCM(acetone)' in txt
        output.extend(['Solvent: ... ACETONE','CHEMICAL SHIELDING SUMMARY (ppm)'])
        for i,a in enumerate(lines):
            el=a.split()[0]
            if el in ['C','H']:
                val=([173,144,122,0,168][i] if el=='C' else 31.-0.15*i)
                val+=(0.08 if 'pcSseg-2' in txt else 0)+(0.25*(i%3) if 'B' in directory.parts else 0)
                output.append(f'{i} {el} {val:.5f} 0')
    log.write_text('\n'.join(output+['','ORCA TERMINATED NORMALLY']))

def simulate_ecd(base,cfg,geom):
    def run(argv,directory,log,env=None):
        assert 'nroots 50' in (directory/argv[1]).read_text()
        text='Program Version 7.0.0\nCARTESIAN COORDINATES (ANGSTROEM)\n----\n'+nf.geometry_text(geom)+'\n\n'
        for kind in ('ABSORPTION SPECTRUM VIA TRANSITION ELECTRIC','CD SPECTRUM VIA TRANSITION ELECTRIC','CD SPECTRUM VIA TRANSITION VELOCITY'):
            text+=kind+' DIPOLE MOMENTS\n'
            for n in range(1,51):
                energy=4+n*.085+(.08 if directory.name=='ecd02' else 0)
                val=.1 if kind.startswith('ABS') else math.sin(n*.4)*(1 if 'A' in base.parts else -1)
                text+=f'0-1A -> {n}-1A {energy} 40327 {1239.841984332/energy:.1f} {val} 0 0 0\n'
            text+='\n'
        log.write_text(text+'ORCA TERMINATED NORMALLY')
    logs={}
    for m in ['01','02']:
        d=base/('ecd'+m)
        with patch.object(science_runtime.current(),'command',side_effect=run):
            nf.orca_ecd(nf.ROOT/'resources'/('07_orca_tem'+m+'_ecd.inp'),geom,cfg,d)
        logs[m]=str(next(d.glob('*.log')))
    return logs


def paired_inputs(project):
    (project/'experiment_ecd.csv').write_text('wavelength_nm,delta_epsilon\n'+''.join(f'{i},{math.sin(i/18)}\n' for i in range(190,381)))
    (project/'experiment_j.csv').write_text('signal,j_hz,mode,bond_count,du4_class\nJ1,-11,signed,2,\nJ2,8,magnitude,3,\n')
    (project/'experiment_noe.csv').write_text('signal,intensity,is_reference,ref_distance_angstrom\nN1,100,true,1.8\nN2,15,false,\nN3,5,false,\n')
    for kind,pairs in [('j',[('J1','9','10'),('J2','6;7;8','9')]),('noe',[('N1','9','10'),('N2','6;7;8','11'),('N3','11','13;14;15')])]:
        (project/('assignments_'+kind+'.csv')).write_text('candidate,signal,atoms_a,atoms_b\n'+''.join(f'{cid},{s},{a},{b}\n' for cid in ('A','B') for s,a,b in pairs))


def check_full(dest):
    modules=dest/'module_exports'
    html=(dest/'诊断报告.html').read_text(encoding='utf8')
    import re
    print('HTML',re.findall(r'<section id="(.*?)"',html),html.count('<svg'))
    for p in ('noe/noe_summary.json','coupling/comparison_status.json','ecd/metadata.json'):
        data=json.loads((modules/p).read_bytes())
        print(p,data['status'],data['experiment_status'])
        assert data['experiment_status']=='paired_experiment'
    assert len(pp.table(modules/'noe/noe_comparison.csv'))==6
    assert len(pp.table(modules/'coupling/J_comparison_bally.csv'))==4
    assert 'J_Metrics' in openpyxl.load_workbook(modules/'coupling/coupling_JHH_fast.xlsx').sheetnames
    assert (modules/'conformers/A/top_conformers.xyz').exists()
    assert len(pp.table(modules/'conformers/B/populations.csv'))==2
    for key in ['id="conformers"','id="structure3d"','JHH_fast 逐对实验比较','NOE 逐对实验比较','id="couplings"','id="ecd"','id="v5-scores"','id="step2"','id="spectra"','JHH_fast','NOE','探索 Δλ']:
        assert key in html,key
    assert len(list(modules.glob('ecd/*/ecd_metrics.csv')))==2
    import shutil
    example=Path(sys.argv[2])
    assert not example.exists()
    shutil.copytree(dest,example)
    (example/'README.md').write_text('# V5 离线联合报告测试\n\n全部实验与量化数据均为模拟，仅供功能演示。打开诊断报告.html 查看，保留同目录文件可用下载链接。临时测试工程路径仅作生成记录。\n',encoding='utf8')
    banner='<div style="background:#fff0bc;padding:14px;text-align:center;color:#823900">模拟数据 · 仅用于核对 V5 报告功能，禁止用于科学结论</div>'
    assert '<body>' in html
    (example/'诊断报告.html').write_text(html.replace('<body>','<body>'+banner),encoding='utf8')


def make_project(root,full=False):
    """Build the simulated V5 project without exporting or damaging its logs."""
    site=json.loads((pc.ROOT/'config/cluster.example.json').read_bytes())
    site.update(resource_bundle=str(root),python=sys.executable,modules=[],path_prepend=[])
    site['software']={k:sys.executable for k in site['software']}
    (root/'isostat').write_text('TEST ONLY')
    assert 'g16' not in pc.runtime_text(site) and 'formchk' not in site['software']
    structures=[]
    for cid,smiles in [('A','CC[C@H](O)C'),('B','CC[C@@H](O)C')]:
        mol=Chem.AddHs(Chem.MolFromSmiles(smiles))
        assert AllChem.EmbedMolecule(mol,randomSeed=32)==0
        path=root/(cid+'.sdf')
        Chem.MolToMolFile(mol,str(path))
        structures.append(path)
    with patch.object(pc,'load_site',return_value=site):
        for preset in ('conformers_only','full_evidence'):
            proj=root/preset
            pc.prepare(proj,structures,solvent='acetone-d6',cap=2,task_preset=preset,
                       modules=dict(ecd=True,ecd_solvent='acetonitrile',ecd_states=60))
            _,task,_=pc.sync(proj,False)
            nf.validate_config(nf.resolve_calculation_paths(task,proj))
            assert task['modules']['ecd'] and task['modules']['ecd_methods']==['01','02']
            assert task['modules']['ecd_solvent']=='acetonitrile' and task['modules']['ecd_states']==60
            assert bool(task['methods'])==(preset=='full_evidence')
            pc.preview_inputs(proj,task,pc.ROOT)
            for mid in ('01','02'):
                assert any('nroots 60' in p.read_text(encoding='utf-8') and 'smdsolvent "acetonitrile"' in p.read_text(encoding='utf-8')
                           for p in proj.rglob('07_orca_tem'+mid+'_ecd.inp'))
    project=root/'demo'
    with patch.object(pc,'load_site',return_value=site):
        pc.prepare(project,structures,solvent='acetone-d6',cap=2,task_preset='full_evidence' if full else 'full_nmr')
        _,cfg,_=pc.sync(project,False)
    assert '#PBS -N demo\n' in (project/'workflow/run_nmr.pbs').read_text(encoding='utf8')
    assert (project/'input_hydrogen_alignment.json').exists()
    cfg=nf.resolve_calculation_paths(cfg,project)
    assert cfg['methods']==['NMR_fast','NMR_acc']
    nf.validate_config(cfg)
    assert len(cfg['postprocessing'])==4
    out=Path(cfg['output'])
    assignments=['candidate,signal,atoms,hybridization,carbon_type,heavy_atom']
    exp=['signal,nucleus,ppm','C1,C,12','C2,C,40','C3,C,65','C5,C,19','H1,H,0.9','H2,H,1.4','H3,H,2.1']
    for candidate in cfg['candidates']:
        cid=candidate['id']
        mol=Chem.MolFromMolFile(candidate['input'],removeHs=False)
        geom=[[a.GetSymbol(),*list(mol.GetConformer().GetAtomPosition(a.GetIdx()))] for a in mol.GetAtoms()]
        for i in [1,2,3,5]:
            assignments.append(f'{cid},C{i},{i},sp3,'+('sp3-CH3' if i in (1,5) else 'sp3-CH2/CH/C')+',None')
        for j,idx in enumerate(['6;7;8','9;10','11'],1):
            assignments.append(f'{cid},H{j},{idx},sp3,,None')
        records=[]
        for index,weight in enumerate([0.6,0.4],1):
            if full and index==2:
                from rdkit.Chem import rdMolTransforms
                rdMolTransforms.SetDihedralDeg(mol.GetConformer(),0,1,2,4,65.)
                geom=[[a.GetSymbol(),*list(mol.GetConformer().GetAtomPosition(a.GetIdx()))] for a in mol.GetAtoms()]
            conf='c000'+str(index)
            base=out/cid/'conformers'/conf
            with fixture_runtime(cfg, candidate), patch.object(science_runtime.current(),'command',side_effect=fixture):
                nmr={m:o.run(base/('nmr'+m),cfg,m,geom) for m in cfg['methods']}
                j=o.run(base/'coupling',cfg,'JHH_fast',geom)
                assert o.run(base/'coupling',cfg,'JHH_fast',geom)==j
            records.append(dict(id=conf,weight=weight,nmr_weight=weight,nmr=nmr,geometry=geom,coupling={'coupling':j},gibbs_hartree=-100.-math.log(weight)*.00198720425864083*cfg['shermo']['T']/627.509474))
            if full:
                with fixture_runtime(cfg, candidate):
                    records[-1]['ecd']=simulate_ecd(base,cfg,geom)
        nf.save(out/cid/'conformers.json',dict(candidate=cid,config=cfg,nmr_ids=['c0001','c0002'],records=records,coverage_within_computed_ensemble=1.,ensemble_total=2,dft_selected=2))
        nf.complete_candidate(out/cid,dict(config=cfg,candidate=candidate))
    (project/'experiment.csv').write_text('\n'.join(exp)+'\n')
    (project/'assignments.csv').write_text('\n'.join(assignments)+'\n')
    if full:
        import conformer_exports,noe
        paired_inputs(project)
        blocks=[(f'Energy = {e} Eh',geom) for e in [-100.,-99.,-100.001]]
        assert [r[0] for r in nf.select_ensemble(blocks,2,2.)]==[3,1]
        assert [r[0] for r in nf.select_ensemble(blocks,1)]==[3]
        conformer_exports.export_all(cfg,out)
        assert (out/'module_exports/conformers/A/top_conformers.xyz').is_file()
        test=[dict(weight=w,geometry=[['H',0,0,0],['H',d,0,0]]) for w,d in [(.6,2.),(.4,4.)]]
        assert math.isclose(noe.pair_distance(test,[1],[2])['r_eff_angstrom'],(.6/64+.4/4096)**(-1/6))
    return project,cfg,out,j,geom


def main(root,full=False):
    project,cfg,out,j,geom = make_project(root,full)
    pp.export(cfg,out,project)
    folder=out/'exports'
    stats=json.loads((folder/'comparison_results.json').read_bytes())['statistics']
    for m in cfg['methods']:
        dp=stats['dp4plus_'+m]['result']['probabilities_percent']
        assert abs(sum(dp['all_combined'].values())-100)<1e-7
        st=stats['sts_'+m]['result']
        assert abs(sum(x['Prel_percent'] for x in st.values())-100)<1e-7
        for r in st['A']['calibrated_residuals']:
            b=o.parameters(cfg)['sts'][m]['buckets'][r['bucket']]
            dist=b['error_dist']
            z=(r['residual_ppm']-dist['student_t_loc_ppm'])/dist['student_t_scale_ppm']
            assert abs(r['p_two_sided']-2*t.sf(abs(z),dist['student_t_df']))<1e-9
        assert len(openpyxl.load_workbook(folder/(m+'_comparison.xlsx')).sheetnames)==3
    coupling.export_all(cfg,out,project)
    assert math.isclose(float(pp.table(out/'module_exports/coupling/weighted_JHH_fast.csv')[0]['JHH_fast_hz']),-12*.91559)
    spectrum.export_all(cfg,out,project)
    experiment_batch.review_results(folder,dict(sample='synthetic',warnings=[]))
    assert (folder/'诊断报告.html').exists()
    assert (folder/'assignment_snapshot.csv').exists()
    assert (folder/'v5_signals.csv').exists()
    assert 'v5-scores' in (folder/'诊断报告.html').read_text(encoding='utf8')
    assert (folder/'model_numbering.json').exists()
    _,job,settings=pc.sync(project,False)
    experiment_batch.run_batch(project,job,settings,check_only=True)
    result=experiment_batch.run_batch(project,job,settings)
    assert result['status']=='complete'
    dest=project/result['samples'][0]['result']
    assert (dest/'v5_candidates.csv').exists() and (dest/'诊断报告.html').exists()
    if full: check_full(dest)
    import project_views
    project_views.collect(project, True)
    assert (project/"文件索引.csv").is_file()
    bad=Path(j)
    bad.write_text('changed')
    try:o.read(j,cfg,'JHH_fast',geom)
    except ValueError:pass
    else:raise AssertionError('changed output accepted')
    print('PASS gaussian_disabled: prepare, sync, assignment, DP4+, STS C, signed FC, spectrum, workbook, HTML, tamper rejection')

if __name__=='__main__':
    import re, web_studio
    for key in o.SHIELD:
        assert 'id="nmr_'+key+'"' in web_studio.PAGE
    for sol in solvent_options.SOLVENTS:
        for key in o.SHIELD:
            cfg=dict(solvent=sol,methods=[key],cores=8,orca_maxcore_mb=3000,charge=0,multiplicity=1)
            assert key in o.parameters(cfg)['sts']
            assert 'CPCM('+o.REG['cpcm_solvent_map'][sol]+')' in o.deck(cfg,key)
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp),'--joint' in sys.argv)
