import json,sys,shutil
from unittest.mock import patch
from pathlib import Path
import experiment_batch as eb, diagnostic_report as dr
import stereocheck_v03 as v
base=Path(sys.argv[1]);dest=Path(sys.argv[2])
project=base/'V5A_fus_20261226/normalized'
source=next(base.glob('V5A_fus_20261226/verified/results/*/fus_revised'))
for mode in [v.FAST,v.ACC,'joint']:
    folder=dest/mode
    methods=[v.FAST,v.ACC] if mode=='joint' else [mode]
    if mode=='joint':
        shutil.copytree(source,folder,ignore=shutil.ignore_patterns('诊断报告.html','model_shift_results.csv'))
    else:
        folder.mkdir(parents=True)
        for f in ['v5_signals.csv','v5_candidates.csv','per_conformer_shielding.csv']:
            with (source/f).open(encoding='utf-8-sig') as h:
                text=h.readlines()
            (folder/f).write_text(text[0]+''.join(x for x in text[1:] if mode in x.split(',')[:2]),encoding='utf8')
    cfg=dict(methods=methods,candidates=[dict(id=c,sdf=c+'.sdf') for c in ['fus_01','fus_02']])
    with patch.object(eb,'options',return_value=dict(base='nmr',coupling=False,noe=False,ecd=False,ann_pra=False,spectra=False)),patch('conformer_exports.export_all'):
        eb._export_sample_modules(cfg,folder,project,folder,{})
    sd=folder/'module_exports/stereocheck'
    results=json.loads((sd/'stereocheck_results.json').read_bytes())
    for c,r in results.items():
        assert r.get('mode')==mode,(mode,c,r.get('reason'))
        assert '负数正常' in (sd/f'report_{c}.html').read_text(encoding='utf8')
        print(mode,c,r['verdict'])
    if v.FAST in methods:
        assert 'summary' in json.loads((folder/'module_exports/population/summary.json').read_bytes())
    if mode=='joint':
        report=dr.build(folder).read_text(encoding='utf8')
        assert '负数正常' in report and '★ 联合' in report and 'id="popcheck"' in report
    else:
        assert '负数正常' in dr._stereocheck_section(dict(stereocheck=results),str)

