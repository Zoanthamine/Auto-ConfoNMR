"""Release identity (VERSION, frozen software map) and real preparation path, without running chemistry."""
import copy, hashlib, json, shutil, sys, tempfile
import pytest
from pathlib import Path
from unittest.mock import patch
import cluster_config as cc
import project_console as pc
import module_options as mo

def test_release_and_example_default_use_crest_imtd():
    version=(pc.ROOT/'VERSION').read_text().strip()
    assert version == 'V4.6.0'
    site=json.loads((pc.ROOT/'config/cluster.example.json').read_text())
    assert site['software']['crest']=='/CHANGE_ME/software/crest3/crest'
    assert set(site['software']) == set(cc.SOFTWARE)
    for removed in ('gmx', 'vmd', 'multiwfn'):
        assert removed not in site['software']
    sampling_text=(pc.ROOT/'sampling.py').read_text(encoding='utf-8')
    for symbol in ('classify_molecule','openconf_candidates','filter_rdkit_chemistry','sample'):
        assert 'def '+symbol+'(' in sampling_text
    for obsolete in ('resp2','md_parameters','normalize_vmd_xyz','refine_trajectory'):
        assert 'def '+obsolete+'(' not in sampling_text

@pytest.mark.parametrize('ann_enabled',[False,True])
def test_new_project_freezes_version_and_all_site_software(tmp_path,ann_enabled):
    template=tmp_path/'template'
    shutil.copytree(pc.ROOT,template,ignore=shutil.ignore_patterns('.git','__pycache__','.pytest_cache','.venv','.ai-memory','confonmr-resources','upstream','owner_only','_preview_*'))
    for private in ('owner_only','_preview_fixture'):
        (template/private).mkdir()
        (template/private/'fixture.txt').write_text('private example', encoding='utf-8')
    site=json.loads((template/'config/cluster.example.json').read_text())
    site.update(python=sys.executable,projects_root=str(tmp_path/'projects'),scratch_root=str(tmp_path/'scratch'),resource_bundle=str(tmp_path/'bundle'),gaussian_profile='')
    site['software']={name:str(tmp_path/'software'/name) for name in cc.SOFTWARE}
    site['software']['crest']=str(tmp_path/'software/crest3/crest')
    site['software']['gmx']='gmx';site['modules']=['apps/gromacs/2020_1'];site['scheduler']['queue']='test_only'
    for name in cc.EXTERNAL_RESOURCES:
        path=Path(site['resource_bundle'])/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(('fixture '+name).encode())
    if ann_enabled:
        for name in cc.EXTERNAL_WORKBOOKS:
            path=Path(site['resource_bundle'])/'upstream'/name
            path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'fixture workbook (not evaluated)')
    structure=tmp_path/'water.xyz';structure.write_bytes(b'3\nfixture\nO 0 0 0\nH 0.96 0 0\nH -0.24 0.93 0\n')
    project=tmp_path/'new_project'
    modules=dict(mo.DEFAULT_MODULES,base='conformers',conformer_weight='gfn2_energy')
    if ann_enabled:
        modules=dict(mo.DEFAULT_MODULES,ann_pra=True)
    expected=copy.deepcopy(site)
    with patch.object(pc,'ROOT',template),patch.object(pc,'load_site',return_value=site):
        pc.prepare(project,[structure],modules=modules)
    assert (project/'workflow/VERSION').read_text().strip()==(pc.ROOT/'VERSION').read_text().strip()
    guide = (project/'使用说明.md').read_text(encoding='utf-8')
    assert (pc.ROOT/'VERSION').read_text().strip() in guide.splitlines()[0] and 'iMTD-GC' in guide and 'ORCA B97-3c' in guide
    if ann_enabled:
        job=json.loads((project/'job.json').read_text())
        assert job['methods']==['01','02','03','04']
        assert 'mPW1PW91/6-31G(d)' in (project/'参数预览/NMR_04_模板_含坐标占位符.gjf').read_text(encoding='utf-8')
    assert json.loads((project/'job.json').read_text())['software']==expected['software']
    assert json.loads((project/'workflow/config/cluster.json').read_text())==expected
    manifest=json.loads((project/'程序版本SHA256.json').read_text())
    assert all(not (project/'workflow'/name).exists() for name in ('owner_only','_preview_fixture'))
    assert all(not name.startswith(('owner_only','_preview_')) for name in manifest)
    assert manifest['VERSION']==hashlib.sha256((project/'workflow/VERSION').read_bytes()).hexdigest()
    assert manifest['sampling.py']==hashlib.sha256((template/'sampling.py').read_bytes()).hexdigest()
    before={name:(project/name).read_bytes() for name in ('job.json','workflow/VERSION','workflow/config/cluster.json','程序版本SHA256.json')}
    (template/'VERSION').write_bytes(b'V_future\n');site['software']['crest']='future-crest';site['modules']=['future-gromacs']
    assert before=={name:(project/name).read_bytes() for name in before}
