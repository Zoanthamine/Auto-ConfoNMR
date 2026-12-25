"""Regression coverage for the offline UI/HCI upgrade contract."""

import csv
import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from rdkit import Chem

import diagnostic_report
import protocol_options
import report_structure3d
import solvent_options
import stereo_enum
import web_studio


def test_inspect_and_custom_candidate_expose_readonly_descriptors():
    inspected = web_studio.api_inspect({'structure': 'CCO', 'fmt': 'smiles'})
    assert inspected['formula'] == 'C2H6O'
    assert inspected['hbond_donors'] == 1
    assert inspected['rotatable_bonds'] == 0

    custom = web_studio.api_custom_candidate({'name': 'ethanol', 'structure': 'CCO'})
    assert custom['hbond_donors'] == custom['variant']['hbond_donors'] == 1
    assert custom['rotatable_bonds'] == custom['variant']['rotatable_bonds'] == 0
    assert custom['variant']['smiles']
    d = web_studio._readonly_structure_descriptors('NCCO')
    assert (d['hbond_donors'], d['rotatable_bonds']) == (2, 1)
    assert web_studio._readonly_structure_descriptors('SCCS')['hbond_donors'] == 0


def test_studio_r3_topology_descriptors_use_model_numbering():
    d = web_studio.api_inspect({'structure': 'OC(=O)[C@H](Br)CCCl'})
    assert d['total_atoms'] == d['atoms']
    assert {tuple(x.values()) for x in d['heavy_atoms_hala']} == {(5, 'Br', True), (8, 'Cl', False)}
    exchange, = d['exchangeable_hs']
    assert exchange['kind'] == 'COOH' and exchange['parent'] == 1
    assert exchange['atom'] in d['ch_table'][0]['hs']
    assert d['ch2_sites'] and all(len(s['hs']) == 2 for s in d['ch2_sites'])
    assert any(s['diastereotopic'] for s in d['ch2_sites'])
    assert not web_studio._readonly_structure_descriptors('CCO')['ch2_sites'][0]['diastereotopic']
    assert set(map(int, re.findall(r'data-atom="([0-9]+)"', d['assignment_svg']))) == set(range(1, d['heavy_atoms']+1))
    assert web_studio.api_inspect({'structure': 'C1CCCCCCCCC1'})['has_macrocycle']
    assert web_studio.api_inspect({'structure': 'C1CCCCCCCCC1'})['recommended_budget'] == 'very_flexible'
    assert web_studio.api_inspect({'structure': 'C1CC2CCC1C2'})['has_bridgehead']
    assert web_studio.api_inspect({'structure': 'C1CCC2(CC1)CCC2'})['has_spiro']


def test_studio_mcs_route_matches_actual_export_ids_and_attached_hydrogens():
    from urllib.request import Request, urlopen

    candidate = web_studio.api_custom_candidate({'name': 'b', 'structure': 'OC(C)CBr'})['variant']
    assert candidate['heavy_atoms_hala'][0]['atom'] == 5
    server, thread, url = web_studio.start_server()
    try:
        request = Request(url+'/api/suggest-atom-map', method='POST', headers={'Content-Type': 'application/json'},
                          data=json.dumps({'structure': 'CC(O)CBr', 'candidate_structure': candidate['sdf_text'],
                                           'candidate_fmt': 'sdf'}).encode())
        with urlopen(request, timeout=8) as response:
            d = json.load(response)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert d['heavy_atom_map'] == {'1': 3, '2': 2, '3': 1, '4': 4, '5': 5}
    assert d['matched_atoms'] == 5 and not d['timed_out']
    source = web_studio.api_inspect({'structure': 'CC(O)CBr'})
    for old, new in d['hydrogen_map'].items():
        assert d['heavy_atom_map'][str(source['atom_sites'][int(old)]['parent'])] == candidate['atom_sites'][new]['parent']
    assert len(d['hydrogen_map']) == source['total_atoms']-source['heavy_atoms']


@pytest.mark.parametrize('mode', ['export', 'prepare'])
def test_studio_assignments_follow_candidate_order_in_both_output_modes(tmp_path, monkeypatch, mode):
    import project_console

    def prepare(directory, structures, *, experiment, pdb_companions, **options):
        directory.mkdir()
        assert [p.stem for p in structures] == ['a', 'b']
        assert [p.stem for p in pdb_companions] == ['a', 'b']
        shutil.copyfile(experiment, directory/'experiment.csv')

    monkeypatch.setattr(project_console, 'prepare', prepare)
    variants = [web_studio.api_custom_candidate({'name': cid, 'structure': smi})['variant']
                for cid, smi in [('a', 'CCO'), ('b', 'OCC')]]
    peaks = [{'signal': 'literature,C', 'nucleus': 'C', 'ppm': '58.00'},
             {'signal': 'Me', 'nucleus': 'H', 'ppm': '1.23'},
             {'signal': 'Ha', 'nucleus': 'H', 'ppm': '3.44'}]
    assignments = []
    for cid, methyl, methylene in [('a', 1, 2), ('b', 3, 2)]:
        sites = variants[len(assignments)//3]['atom_sites']
        for signal, atoms, lock in [('literature,C', [methylene], False), ('Me', sites[methyl]['hs'], False),
                                    ('Ha', sites[methylene]['hs'][:1], True)]:
            assignments.append(dict(candidate=cid, signal=signal, atoms=';'.join(map(str, atoms)), ch2_lock=lock))
    directory = tmp_path/mode
    payload = dict(directory=str(directory), mode=mode, candidates=variants, experiment_rows=peaks,
                   assignment_rows=assignments, modules={'dp5': True})
    result = web_studio.api_prepare(payload)
    assert result['modules']['dp5'] is True
    with (directory/'assignments.csv').open(encoding='utf-8', newline='') as handle:
        reader = csv.DictReader(handle)
        assert tuple(reader.fieldnames) == web_studio.ASSIGNMENT_COLUMNS
        rows = list(reader)
    assert [(r['candidate'], r['signal'], r['atoms']) for r in rows] == [
        (r['candidate'], r['signal'], r['atoms']) for r in assignments]
    assert [r['ch2_lock'] for r in rows] == ['', '', 'true', '', '', 'true']
    assert rows[0]['carbon_type'] == 'sp3-CH2/CH/C' and rows[1]['hybridization'] == 'sp3'
    assert '"literature,C",C,58.00' in (directory/'experiment.csv').read_text(encoding='utf-8')
    commands = (directory/'studio_cluster_steps.txt').read_text(encoding='utf-8')
    assert commands == result['cluster_commands']
    assert commands.index('01_submit.sh') < commands.index('DP5_PYTHON') < commands.index('03_compare.sh')
    assert 'dp5_single.py batch' not in commands and 'diagnostic_report.py' not in commands
    if mode == 'export':
        manifest = json.loads((directory/'studio_export.json').read_text(encoding='utf-8'))
        assert manifest['assignments'] == 'assignments.csv'
        assert manifest['modules']['dp5'] is True
        assert commands.index('--from-export') < commands.index('cp --') < commands.index('01_submit.sh')
    else:
        assert '--from-export' not in commands and 'cp --' not in commands


@pytest.mark.parametrize('change,error', [
    ({'atoms': '0'}, '1-based'), ({'atoms': '99'}, '越界'), ({'atoms': '1'}, '核种'),
    ({'atoms': '4;4'}, '重复'), ({'candidate': 'other'}, '候选'), ({'signal': 'missing'}, '信号'),
    ({'ch2_lock': True}, '只能用于单个 CH₂'), ({'hybridization': 'sp2'}, '候选拓扑'),
])
def test_studio_rejects_invalid_assignment_before_writing(tmp_path, change, error):
    variant = web_studio.api_custom_candidate({'name': 'a', 'structure': 'CCO'})['variant']
    path = tmp_path/'bad'
    payload = {'directory': str(path), 'candidates': [variant],
               'experiment_rows': [{'signal': 'Me', 'nucleus': 'H', 'ppm': '1'}],
               'assignment_rows': [dict({'candidate': 'a', 'signal': 'Me', 'atoms': '4'}, **change)]}
    with pytest.raises(ValueError, match=error):
        web_studio.api_prepare(payload)
    assert not path.exists()
    payload['assignment_rows'] = []
    result = web_studio.api_prepare(payload)
    assert not (path/'assignments.csv').exists() and '--auto-assign' in result['cluster_commands']


def test_studio_embedded_script_is_valid_javascript():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required for the standalone script syntax check')
    script = web_studio.PAGE.split('<script>', 1)[1].split('</script>', 1)[0]
    result = subprocess.run([node, '--check'], input=script, capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_prepare_accepts_explicit_cpcm_without_changing_existing_routes(tmp_path):
    variant = stereo_enum.prepare_custom_candidate('ethanol', 'CCO')['variant']
    result = web_studio.api_prepare({
        'directory': str(tmp_path/'export'), 'mode': 'export',
        'candidates': [{'id': 'ethanol', 'pdb_text': variant['pdb_text'], 'sdf_text': variant['sdf_text']}],
        'opt_engine': 'orca_b97_3c', 'opt_solvation': 'cpcm', 'solvent': 'methanol',
    })
    assert result['opt_solvation'] == 'cpcm'
    assert result['command'] and (tmp_path/'export'/'studio_export.json').is_file()


def test_studio_keeps_legacy_ids_and_has_offline_upgrade_controls():
    page = web_studio.PAGE
    for legacy_id in ('tab1', 'tab2', 'pane1', 'pane2', 'smiles', 'svgbox', 'info', 'centers',
                      'variants', 'nmr', 'nmrSummary', 'nmrout', 'prepareBtn', 'prepareout',
                      'report', 'reportFile', 'reportFrame'):
        assert f'id="{legacy_id}"' in page
    for control in ('studioProgress', 'opt_solvation', 'solvationRisk', 'prepareSummary',
                    'nmrCsv', 'csvPreview', 'reportFullscreen', 'prepareStatus', 'prepareEstimate',
                    'prepareSpectraStatus', 'prepareEcdStatus', 'chemicalAdvice', 'alignmentEditor',
                    'assignmentTables', 'mod_dp5', 'dp5Warning', 'methodsPlan', 'clusterCommands'):
        assert f'id="{control}"' in page
    assert 'opt_solvation:document.getElementById(\'opt_solvation\').value' in page
    assert 'CPCM' in page and 'very_flexible' in page
    assert diagnostic_report.DESIGN_TOKENS in page
    solvents = re.search(r'var polarHbondSolvents=new Set\((.*?)\);', page)
    assert set(json.loads(solvents[1])) == solvent_options.POLAR_HBOND_SOLVENTS
    assert json.loads(re.search(r'var budgetProfiles=(.*?);', page)[1]) == protocol_options.BUDGET_PROFILES
    assert 'alert(' not in page
    assert 'http://' not in page and 'https://' not in page


def test_solvation_risk_thresholds_are_candidate_specific_and_recommendation_is_explicit():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required to exercise Studio risk logic')
    start = web_studio.PAGE.index('function currentConformerCeiling(){')
    end = web_studio.PAGE.index('function updateStudioProgress', start)
    config = web_studio.PAGE.split('var polarHbondSolvents=', 1)[1].split('var moduleIds=', 1)[0]
    logic = 'var polarHbondSolvents=' + config + web_studio.PAGE[start:end]
    script = """
const assert = require('node:assert/strict');
const elements={cap:{value:''},gfn2_win:{value:''},budget:{value:'rigid'},solvent:{value:'dmso'},
  opt_solvation:{value:'none',setAttribute(){}},opt_engine:{value:'orca_b97_3c'},
  solvationRisk:{hidden:true},solvationRiskText:{textContent:''},polyolProfile:{checked:false},
  task_preset:{value:'custom'},conformer_weight:{value:'free_energy'},
  nmr_01:{checked:true},nmr_02:{checked:false},nmr_03:{checked:false},nmr_04:{checked:true},
  mod_ann_pra:{checked:true},mod_dp5:{checked:false},
  sampling_engine:{value:'crest_gff_gfn2'},mode:{value:'export'},
  prepareStatus:{},prepareEstimate:{},prepareSummary:{querySelector(){return {}}}};
function el(id){return elements[id]}
let chosen=[{id:'A',hbond_donors:2,rotatable_bonds:1}];
function selectedVariants(){return chosen}
const state={structureDescriptors:null,structure:'input'};
function structure(){return 'input'}
function onBudgetChange(){}
function updateStudioProgress(){}
function showInline(){}
function showToast(){}
function updateTaskControls(){}
""" + logic + """
assert.equal(updateSolvationRisk(),true);
updatePrepareSummary();assert.equal(elements.prepareStatus.textContent,'有构象风险');
assert.equal(elements.prepareEstimate.textContent,'1 × 10 = 最多 10 个构象');
elements.solvent.value='benzene';assert.equal(updateSolvationRisk(),false);
elements.solvent.value='acetone';elements.opt_solvation.value='cpcm';elements.cap.value='15';
assert.equal(updateSolvationRisk(),true);
elements.cap.value='25';assert.equal(updateSolvationRisk(),false);
elements.cap.value='0';assert.equal(updateSolvationRisk(),false);
updatePrepareSummary();assert.equal(elements.prepareEstimate.textContent,'1 × 不限');
elements.cap.value='-1';updatePrepareSummary();assert.equal(elements.prepareStatus.textContent,'需修正设置');
assert.equal(elements.prepareEstimate.textContent,'—');
elements.cap.value='0';
elements.opt_solvation.value='none';assert.equal(updateSolvationRisk(),true);
chosen=[{id:'donor-rich',hbond_donors:2,rotatable_bonds:0},{id:'flexible',hbond_donors:0,rotatable_bonds:2}];
elements.opt_solvation.value='none';elements.cap.value='';assert.equal(updateSolvationRisk(),false);
elements.budget.value='flexible';assert.equal(updateSolvationRisk(),true);
elements.gfn2_win.value='4.5';assert.equal(updateSolvationRisk(),false);
elements.gfn2_win.value='';elements.cap.value='15';assert.equal(updateSolvationRisk(),false);
chosen=[{id:'A',hbond_donors:2,rotatable_bonds:1}];applySolvationRecommendation();
assert.equal(elements.opt_solvation.value,'cpcm');assert.equal(elements.cap.value,'15');
assert.equal(elements.polyolProfile.checked,true);assert.equal(elements.mod_dp5.checked,true);
assert.deepEqual(['01','02','03','04'].filter(id=>elements['nmr_'+id].checked),['02','03']);
assert.equal(elements.prepareStatus.textContent,'可执行预检');
chosen=[];updatePrepareSummary();assert.equal(elements.prepareStatus.textContent,'待选择候选');
"""
    result = subprocess.run([node, '-e', script], capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_structure_advice_recommends_polyol_and_separate_dp5_choices():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required to exercise Studio recommendations')
    start = web_studio.PAGE.index('function structureAdvice(')
    end = web_studio.PAGE.index('function applyTaskAdvice(', start)
    source = web_studio.PAGE[start:end]
    scenario = """
const assert = require('node:assert/strict');
const polarHbondSolvents = new Set(['acetone']);
const triol={hbond_donors:3,rotatable_bonds:3,total_atoms:25};
const one=structureAdvice(triol,1,'chloroform');
assert.equal(one.preset,'ann_check');
assert.equal(one.dp5,true);
assert.equal(one.polyol,true);
assert.equal(structureAdvice(triol,2,'acetone').preset,'standard_nmr');
assert.equal(structureAdvice({...triol,total_atoms:86},1,'acetone').dp5,undefined);
assert.equal(structureAdvice({...triol,hbond_donors:0},1,'acetone').polyol,false);
"""
    result = subprocess.run([node, '-e', source+scenario], capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_csv_parser_validates_and_preserves_quoted_signal_names():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required to exercise the local CSV parser')
    start = web_studio.PAGE.index('function parseCsvRows(text){')
    end = web_studio.PAGE.index('\nfunction renderCsvPreview', start)
    parser_source = web_studio.PAGE[start:end]
    script = parser_source + """
const assert = require('node:assert/strict');
assert.deepEqual(parseCsvRows(`signal,nucleus,ppm
C-1,C,122.50
"H,1",H,7.25`), [
  {signal:'C-1',nucleus:'C',ppm:'122.50'}, {signal:'H,1',nucleus:'H',ppm:'7.25'}
]);
assert.throws(() => parseCsvRows(`signal,nucleus,ppm
H1,X,not-a-number`), /第 2 行/);
assert.throws(() => parseCsvRows(`signal,nucleus,ppm
H1,H,7
H1,H,8`), /重复/);
"""
    result = subprocess.run([node, '-e', script], capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_step2_renders_filters_and_both_signal_and_model_numbering():
    row = {'method': 'm01', 'candidate': 'A', 'signal': 'C1', 'nucleus': 'C',
           'experimental_ppm': 120.0, 'fitted_ppm': 110.0, 'residual_ppm': 10.0}
    data = {
        'residuals': [row], 'methods': ['m01'], 'candidates': ['A'], 'sts_residuals': {},
        'geometries': {}, 'charges': {}, 'snapshot': {('m01', 'A', 'C1'): {'atoms': '1'}},
        'display_signals': {('m01', 'C1'): 'C-1'}, 'carbon_signals': {('A', 1): 'C-1'},
        'model_hydrogen_labels': {}, 'noe': {}, 'coupling': {}, 'swaps': {},
    }
    rendered = diagnostic_report._step2(data, html.escape)
    for marker in ('data-atoms="1"', 'data-nucleus="C"', 'data-hot="true"',
                   'C-1', 'C1', 'data-filter="all"', 'data-filter="C"', 'data-filter="H"',
                   'data-filter="hot"', 'data-filter="focus"', 'data-peak-search', 'focus-toggle'):
        assert marker in rendered


def test_heatmap_svg_marks_model_atom_numbers_for_linking():
    molecule = Chem.MolFromSmiles('CCO')
    svg = diagnostic_report._draw_heavy_svg(molecule, {}, {})
    assert '<svg' in svg
    assert re.search(r'data-model-atom(?:s)?="[0-9 ]+"', svg)
    assert re.search(r'data-atoms="[0-9 ]+"', svg)
    assert re.search(r'<circle class="atom-halo"[^>]+data-highlight-atoms="[0-9 ]+"', svg)


def test_structure_viewer_keeps_top_five_conformers_and_distribution():
    geometry = [['C', 0.0, 0.0, 0.0], ['C', 1.5, 0.0, 0.0], ['O', 2.0, 1.0, 0.0]]
    weights = [0.40, 0.30, 0.16, 0.09, 0.05]
    conformers = [{'id': 'conf-{}'.format(index + 1), 'weight': weight,
                   'geometry': [[atom[0], atom[1] + index * 0.01, atom[2], atom[3]] for atom in geometry]}
                  for index, weight in enumerate(weights)]
    items = report_structure3d.collect(
        {'candidates': {'A': {'conformers': conformers}}}, {'A': geometry}, {},
        {('A', 1): 'C-1'}, ['A'], lambda atoms, candidate: [(1, 2), (2, 3)])
    assert items[0]['count'] == 5
    assert len(items[0]['conformers']) == 5
    assert [item['id'] for item in items[0]['conformers']] == ['conf-1', 'conf-2', 'conf-3', 'conf-4', 'conf-5']
    rendered = report_structure3d.render(items, html.escape)
    assert '有效构象数：5' in rendered
    assert 'Top-5' in rendered and '40.0%' in rendered
    assert 'value="average"' in rendered and 'value="top-5"' in rendered
    assert 'window.highlightReportAtoms' in report_structure3d.SCRIPT
    assert 'window.clearReportAtomHighlight' in report_structure3d.SCRIPT


def test_executive_summary_uses_existing_results_and_prioritizes_risks():
    data = {
        'statistics': {
            'dp4plus_02': {'result': {'probabilities_percent': {'all_combined': {'C': 1.3, 'D': 0.0, 'B': 10.0, 'A': 88.7}}}},
            'sts_03': {'result': {'probabilities_percent': {'combined': {'A': 76.4, 'C': 20.0, 'B': 3.6}}}},
        },
        'absolute': {'candidate_set_suspect': False, 'branches': {
            '02': {'winner': 'A', 'status': 'evaluated', 'C_CMAE': 0.20, 'C_CMaxErr': 0.80,
                   'H_CMAE': 0.10, 'H_CMaxErr': 0.50}}},
        'ann_pra': {'summary': [{'candidate': 'A', 'annpra_classification': 'correct',
                                 'annpra_correct_class_score': 0.91, 'MAE_ppm': 0.15}]},
        'dp5_scores': {'A': {'score': 0.93}},
        'conformer_risk_warnings': ['构象池存在塌缩风险'], 'hala': ['HALA 偏差需复核'],
        'exchangeable': {'warnings': ['可交换质子信号可能偏移']}, 'swaps': {'warnings': ['CH2 氢交换提示']},
    }
    summary = diagnostic_report._executive_summary(data, html.escape)
    for marker in ('DP4+', '88.7%', 'STS', '76.4%', 'LIT-02', 'ANN-PRA', 'DP5',
                   'MAE 0.20 ppm', 'MaxErr 0.80 ppm', 'MaxErr 0.50 ppm',
                   '构象风险', 'HALA', '可交换质子', 'CH₂ 翻转'):
        assert marker in summary
    assert summary.index('高优先级风险提示') < summary.index('构象池存在塌缩风险')
    dp4, sts = summary.split('class="executive-metric probability-card"')[1:]
    assert re.findall(r'<li class="prob-row"><span>(.*?)</span>', dp4) == ['1 · A', '2 · B', '3 · C']
    assert re.findall(r'<li class="prob-row"><span>(.*?)</span>', sts) == ['1 · A', '2 · C', '3 · B']
    assert 'width:88.70%' in dp4 and 'width:3.60%' in sts


def test_geometry_fallback_skips_bad_frames_and_keeps_xyz_precedence(tmp_path):
    from rdkit.Chem import AllChem

    mol = Chem.AddHs(Chem.MolFromSmiles('CCO'))
    assert AllChem.EmbedMolecule(mol, randomSeed=42) == 0
    positions = mol.GetConformer().GetPositions()
    top = [(atom.GetSymbol(), *map(float, positions[i])) for i, atom in enumerate(mol.GetAtoms())]
    shifted = [(el, x+1, y, z) for el, x, y, z in top]
    candidates = {
        'A': {'conformers': [
            {'id': 'bad', 'weight': 0.95, 'geometry': [['C', 'nan', 0, 0]]},
            {'id': 'second', 'weight': '0.25', 'geometry': shifted},
            {'id': 'first', 'weight': 0.75, 'geometry': top},
            {'id': 'empty', 'weight': 1.0, 'geometry': []},
        ]},
        'B': {'conformers': [{'id': 'ensemble', 'weight': 1.0, 'geometry': shifted}]},
    }
    (tmp_path/'structure_ensembles.json').write_text(json.dumps({'candidates': candidates}), encoding='utf-8')
    (tmp_path/'comparison_results.json').write_text(json.dumps({
        'methods': ['02'], 'candidate_charges': {'A': 0, 'B': 1},
        'statistics': {'dp4plus_02': {'probabilities_percent': {'all_combined': {'A': 75, 'B': 25}}}},
    }), encoding='utf-8')
    (tmp_path/'assignment_snapshot.csv').write_text(
        'method,candidate,signal,nucleus,atoms\n02,A,C1,C,1\n', encoding='utf-8')
    xyz = tmp_path/'geometries'/'B.xyz'
    xyz.parent.mkdir()
    xyz.write_text(str(len(top))+'\nXYZ has priority\n'+'\n'.join(' '.join(map(str, atom)) for atom in top), encoding='utf-8')
    row = {'method': '02', 'candidate': 'A', 'signal': 'C1', 'nucleus': 'C',
           'experimental_ppm': 20.0, 'fitted_ppm': 25.0, 'residual_ppm': 5.0}
    data = diagnostic_report.collect(tmp_path, residuals=[row])
    assert data['geometries'] == {'A': top, 'B': [list(atom) for atom in top]}
    assert data['charges'] == {'A': 0, 'B': 1}
    assert [conf['id'] for conf in data['structures_3d'][0]['conformers']] == ['first', 'second']
    rendered = diagnostic_report.render(data)
    for marker in ('导出 SVG', '导出高清 PNG', '构象系综分布', 'id="mol-data"',
                   'id="dp5"><b>DP5</b><p>历史报告未记录', 'data-atoms="1"', 'data-highlight-atoms='):
        assert marker in rendered
    assert '<section id="dp5">' not in rendered
    assert '<th>关注</th><th>信号名/归属号</th><th>核种</th><th>实验 δ</th><th>拟合 δ</th>' in rendered
    assert '<th>原子（C/H 对应标号）</th><th>模型原子号</th>' in rendered
    assert '<details class="report-details peak-details" open>' in rendered
    assert '<div class="peak-scroll"><table' in rendered
    assert 'max-height:440px;overflow:auto' in rendered and 'position:sticky;top:0;z-index:1' in rendered
    assert '.panel[style*="display:none"]{display:block!important}' not in rendered
    assert '.svg-view{display:block!important}' not in rendered
    assert 'stroke:#dc2626!important' not in rendered
    assert 'http://' not in rendered and 'https://' not in rendered


def test_print_only_opens_active_details_and_restores_screen_state(tmp_path):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required to exercise report print state')
    rendered = diagnostic_report.render(diagnostic_report.collect(tmp_path))
    print_logic = rendered.split('var siOpened=[];', 1)[1].split('function downloadReportBlob', 1)[0]
    harness = """
const assert = require('node:assert/strict');
const ranking={open:false}, active={open:false}, inactive={open:false}, all={open:true};
const residualPanel={value:'selected'};
const events={};
const document={getElementById(id){return ({'ranking-details':ranking,
  selected:{querySelector(){return active}},
  'print-report':{addEventListener(name,fn){events[name]=fn}}
})[id]}};
const window={addEventListener(name,fn){events[name]=fn},print(){
  events.beforeprint();
  assert.equal(ranking.open,true);
  assert.equal(active.open,true);
  assert.equal(inactive.open,false);
  assert.equal(all.open,true);
  events.afterprint();
}};
var siOpened=[];
"""
    checks = """
events.click();
assert.equal(ranking.open,false);
assert.equal(active.open,false);
active.open=true;
events.beforeprint();events.afterprint();
assert.equal(active.open,true);
"""
    result = subprocess.run([node, '-e', harness + print_logic + checks],
                            capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_report_inlines_optional_spectra_without_external_content(tmp_path):
    spectra = tmp_path/'module_exports/spectra'
    ecd = tmp_path/'module_exports/ecd'
    spectra.mkdir(parents=True)
    ecd.mkdir(parents=True)
    (spectra/'spectrum_peaks.csv').write_text('signal,ppm\nC1,20\n', encoding='utf-8')
    (ecd/'metadata.json').write_text(json.dumps({
        'experiment_status': 'paired_experiment', 'coverage': {'A': 0.875},
    }), encoding='utf-8')
    (spectra/'broken.svg').write_text('<not-svg />', encoding='utf-8')
    empty = diagnostic_report.render(diagnostic_report.collect(tmp_path))
    for anchor in ('spectra', 'ecd'):
        assert f'id="{anchor}"' not in empty and f'href="#{anchor}"' not in empty

    svg = '''<?xml version="1.0"?>
    <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
         width="100" height="50" viewBox="0 0 100 50" onload="not_allowed()">
      <script>not_allowed()</script>
      <defs><path id="trace" d="M 0,0 L 100,50"/></defs>
      <use xlink:href="#trace" style="stroke:#123456;fill:none"/>
      <use href="https://example.invalid/external.svg#trace"/>
    </svg>'''
    for name in ('01_13C_comparison.svg', '01_1H_comparison.svg', '13C_experimental.svg',
                 'candidate_A_02_13C_simulated.svg'):
        (spectra/name).write_text(svg, encoding='utf-8')
    for name in ('all_candidates_method01.svg', 'A/method01/ecd_raw.svg',
                 'A/method01/ecd_display.svg', 'A/method02/ecd_normalized.svg'):
        path = ecd/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(svg, encoding='utf-8')
    data = diagnostic_report.collect(tmp_path)
    assert [(p['kind'], p['method'], p['nucleus'], p['candidate']) for p in data['spectra_plots']] == [
        ('comparison', '01', '13C', ''), ('comparison', '01', '1H', ''),
        ('experiment', '', '13C', ''), ('simulation', '02', '13C', 'candidate_A'),
    ]
    assert {p['kind'] for p in data['ecd_plots']} == {'comparison', 'raw', 'display', 'normalized'}
    rendered = diagnostic_report.render(data)
    for anchor in ('spectra', 'ecd'):
        assert f'href="#{anchor}"' in rendered
        section = rendered.split(f'<section id="{anchor}"', 1)[1].split('</section>', 1)[0]
        assert '<svg ' in section and '<template><svg ' in section
        assert 'data-plot-filter="method"' in section and 'data-plot-filter="kind"' in section
        assert 'data-export="svg"' in section and 'data-export="png"' in section
    assert 'href="module_exports/spectra/spectrum_peaks.csv"' in rendered
    assert '实验配对状态：已配对实验' in rendered and '87.5%' in rendered
    assert 'href="#nmr-0-' in rendered and 'href="#ecd-0-' in rendered
    assert 'not_allowed' not in rendered and 'http://' not in rendered and 'https://' not in rendered
    assert web_studio._report_artifact('module_exports/spectra/spectrum_peaks.csv')
    assert not web_studio._report_artifact('module_exports/spectra/other.csv')


def test_ecd_uses_numeric_metadata_and_export_csv_when_svg_missing(tmp_path):
    ecd = tmp_path/'module_exports/ecd'
    csv_curve = ecd/'B/method02/curves.csv'
    csv_curve.parent.mkdir(parents=True)
    csv_curve.write_text('wavelength_nm,raw_delta_epsilon,display_delta_epsilon\n200,-1,-1\n220,1,1\n', encoding='utf-8')
    (ecd/'metadata.json').write_text(json.dumps({
        'experiment_status': 'unpaired_for_sample',
        'curves': [{'method': '01', 'candidate': 'A', 'wavelength_nm': [195, 215, 240],
                    'raw_delta_epsilon': [-1.1, 1.2, 0.5]},
                   {'method': '03', 'candidate': 'invalid', 'wavelength_nm': [200],
                    'raw_delta_epsilon': [0]}],
    }), encoding='utf-8')
    data = diagnostic_report.collect(tmp_path)
    assert [(item['method'], item['candidate']) for item in data['ecd_plots']] == [('01', 'A'), ('02', 'B')]
    rendered = diagnostic_report.render(data)
    assert 'id="ecd"' in rendered and 'id="spectra"' not in rendered
    assert '本样品未配对实验' in rendered and '<polyline points=' in rendered


def test_studio_serves_spectrum_peaks_from_the_report_link(tmp_path):
    from urllib.parse import urlencode
    from urllib.request import urlopen

    spectra = tmp_path/'module_exports/spectra'
    spectra.mkdir(parents=True)
    peaks = 'signal,ppm\nC1,20\n'
    (spectra/'spectrum_peaks.csv').write_bytes(peaks.encode())
    (spectra/'01_13C_comparison.svg').write_text(
        '<svg viewBox="0 0 100 50"><line x1="0" y1="0" x2="100" y2="50"/></svg>', encoding='utf-8')
    report = diagnostic_report.build(tmp_path)
    server, thread, url = web_studio.start_server(report_root=tmp_path)
    try:
        with urlopen(url+'/report?'+urlencode({'path': str(report)}), timeout=5) as response:
            page = response.read().decode('utf-8')
        link = html.unescape(re.search(r'href="([^"]+)">下载 spectrum_peaks\.csv', page)[1])
        assert link.startswith('/report-artifact?')
        with urlopen(url+link, timeout=5) as response:
            assert response.headers.get_content_type() == 'text/csv'
            assert response.read().decode('utf-8') == peaks
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_studio_portable_zip_export_and_import_round_trip():
    import base64
    import io
    import zipfile
    from urllib.request import Request, urlopen

    variant = web_studio.api_custom_candidate({'name': 'ethanol', 'structure': 'CCO'})['variant']
    payload = {
        'package_name': 'portable_test_01',
        'candidates': [variant],
        'experiment_rows': [{'signal': 'C1', 'nucleus': 'C', 'ppm': '58.1'},
                            {'signal': 'Me', 'nucleus': 'H', 'ppm': '1.22'}],
        'assignment_rows': [{'candidate': 'ethanol', 'signal': 'C1', 'atoms': '2', 'ch2_lock': False},
                            {'candidate': 'ethanol', 'signal': 'Me', 'atoms': ';'.join(map(str, variant['atom_sites'][1]['hs']))}],
        'solvent': 'methanol', 'opt_engine': 'orca_b97_3c', 'opt_solvation': 'cpcm', 'budget_profile': 'flexible',
    }
    server, thread, url = web_studio.start_server()
    try:
        req = Request(url+'/api/export-zip', method='POST',
                      headers={'Content-Type': 'application/json'}, data=json.dumps(payload).encode('utf-8'))
        with urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            assert resp.headers.get_content_type() == 'application/zip'
            zip_bytes = resp.read()
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = set(zf.namelist())
            assert 'portable_test_01/studio_export.json' in names
            assert 'portable_test_01/cluster_bootstrap.sh' in names
            assert 'portable_test_01/assignments.csv' in names
            assert 'portable_test_01/experiment.csv' in names
            assert 'portable_test_01/inputs/ethanol.pdb' in names
            bootstrap = zf.read('portable_test_01/cluster_bootstrap.sh').decode('utf-8')
            assert 'SCRIPT_DIR=' in bootstrap and '--from-export "$SCRIPT_DIR/studio_export.json"' in bootstrap
            assert 'C:\\' not in bootstrap and 'E:\\' not in bootstrap

        imp_req = Request(url+'/api/import-export', method='POST', headers={'Content-Type': 'application/json'},
                          data=json.dumps({'zip_base64': base64.b64encode(zip_bytes).decode('ascii')}).encode('utf-8'))
        with urlopen(imp_req, timeout=15) as resp:
            restored = json.load(resp)
        assert restored['ok'] is True and restored['has_structures'] is True
        assert restored['manifest']['calibration'] == 'b97_3c_stx150'
        assert restored['manifest']['solvent'] == 'methanol'
        assert restored['manifest']['opt_solvation'] == 'cpcm'
        assert len(restored['candidates']) == 1 and restored['candidates'][0]['id'] == 'ethanol'
        assert len(restored['assignment_rows']) == 2

        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, 'w') as bad_zf:
            bad_zf.writestr('../evil.txt', 'bad')
        with pytest.raises(ValueError, match='非法路径'):
            web_studio.api_import_export({'zip_base64': base64.b64encode(bad_buf.getvalue()).decode('ascii')})
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_report_includes_portable_csv_exports_side_by_side_and_consensus():
    demo = web_studio._demo_report_html()
    for marker in ('id="copy-summary"', 'id="compare-toggle"', 'id="residual-panel-compare"',
                   'id="compare-slot"', 'data-export-table="residuals"', 'data-export-table="rankings"',
                   '双范式共识对照（DP4+ vs STS）', '100% 离线单文件'):
        assert marker in demo
    page = web_studio.PAGE
    for marker in ('id="exportZipBtn"', 'id="importExportFile"', 'id="subtabGrid"',
                   'id="subtabImport"', 'id="reportDropzone"', 'shiftSanityWarning'):
        assert marker in page


def test_collapsible_warnings_and_j_noe_ch2_ordering():
    summary = diagnostic_report._executive_summary({
        'statistics': {}, 'absolute': {}, 'ann_pra': {}, 'dp5_scores': {},
        'conformer_risk_warnings': ['构象覆盖不足'],
    }, html.escape)
    assert '<details class="report-details risk-details"><summary>高优先级风险提示（1 条，点击展开）</summary>' in summary
    assert '<details class="report-details risk-details" open' not in summary

    mol = Chem.MolFromSmiles('CCO')
    lesion = diagnostic_report._lesion_hint(mol, {'C1': '1'}, {0}, html.escape)
    assert '<details class="report-details warn-details lesion-details"><summary>可疑位置提示（1 处相邻热点，点击展开）</summary>' in lesion

    aux = diagnostic_report._auxiliary({
        'noe': {'status': 'ok', 'weight_model': {'A': 'gibbs'}},
        'noe_pairs': [{'signal': 'H1-H2', 'delta_r_angstrom': 0.2, 'A_r_eff_angstrom': 2.4, 'A_relative_intensity': 0.5}],
        'noe_comparison': [],
        'coupling': {'j_diagnostic_pairs': {'candidates': ['A']}},
        'j_pairs': [{'signal': 'H1-H2', 'track': '³J_HH', 'delta_j_max_hz': 1.2, 'A_J_hz': 7.5}],
        'ch2_pairing': 'shift_rank',
        'ch2_audit': [{'method': '02', 'candidate': 'A', 'carbon_atom': '2', 'exp_high_signal': 'H2a',
                       'exp_low_signal': 'H2b', 'center_error_ppm': 0.01, 'gap_error_ppm': 0.02,
                       'assigned_mae_ppm': 0.03, 'ranked_mae_ppm': 0.02}],
        'ch2_crossings': [{'method': '02', 'candidate': 'A', 'label': 'C2', 'assigned_atom': 5, 'shift_ranked_atom': 6}],
    }, html.escape)
    idx_j = aux.index('J 耦合诊断对')
    idx_noe = aux.index('NOE 空间距离')
    idx_ch2 = aux.index('<details class="report-details ch2-details">')
    idx_cross = aux.index('<details class="report-details warn-details crossing-details">')
    assert idx_j < idx_noe < idx_ch2 < idx_cross
    assert '同碳两氢编号交叉与翻转提示（1 条，点击展开）</summary>' in aux


def test_spectra_comparison_includes_experiment_and_candidate_vs_exp_view(tmp_path):
    import spectrum

    exp_svg = tmp_path / '13C_experimental.svg'
    sim_a_svg = tmp_path / 'A_01_13C_simulated.svg'
    sim_b_svg = tmp_path / 'B_01_13C_simulated.svg'
    comp_svg = tmp_path / '01_13C_comparison.svg'
    spectrum.render(exp_svg, '13C', [('experimental (first order)', [10.0, 20.0, 50.0, 120.0], [0.0, 1.0, 0.2, 0.8], '#111111', 0.0)],
                    4.0, 126.0, 600.0, 'Measured 13C shifts')
    spectrum.render(sim_a_svg, '13C', [('A', [12.0, 22.0, 52.0, 122.0], [0.0, 0.9, 0.4, 1.0], '#1f5fa8', 0.0)],
                    6.0, 128.0, 600.0, 'A simulated 13C NMR')
    spectrum.render(sim_b_svg, '13C', [('B', [15.0, 25.0, 55.0, 125.0], [0.0, 1.0, 0.5, 0.7], '#b03a2e', 0.0)],
                    9.0, 131.0, 600.0, 'B simulated 13C NMR')
    spectrum.render(comp_svg, '13C', [
        ('A', [12.0, 22.0, 52.0, 122.0], [0.0, 0.9, 0.4, 1.0], '#1f5fa8', 0.0),
        ('B', [15.0, 25.0, 55.0, 125.0], [0.0, 1.0, 0.5, 0.7], '#b03a2e', 1.15),
    ], 6.0, 131.0, 600.0, 'Simulated 13C NMR comparison (branch 01)')

    spectra_dir = tmp_path / 'module_exports/spectra'
    spectra_dir.mkdir(parents=True)
    for src in (exp_svg, sim_a_svg, sim_b_svg, comp_svg):
        (spectra_dir / src.name).write_text(src.read_text(encoding='utf-8'), encoding='utf-8')
    data = diagnostic_report.collect(tmp_path)
    rendered = diagnostic_report.render(data)
    section = rendered.split('<section id="spectra"', 1)[1].split('</section>', 1)[0]
    assert '对比图（全部候选 + 实验谱）' in section
    assert '实验谱 Experiment (first order)' in section
    assert 'data-kind="vs_exp"' in section
    assert 'data-candidate="A"' in section and 'data-candidate="B"' in section
    assert 'data-spectra-overlay' in section and 'nmr-overlay-shift' in section
    assert 'http://' not in rendered and 'https://' not in rendered


def test_spectrum_still_draws_experimental_shifts_when_j_is_unpaired(tmp_path, monkeypatch):
    import spectrum
    from rdkit import Chem
    from rdkit.Chem import AllChem

    monkeypatch.setattr(spectrum, 'weighted_coupling', lambda cfg, out: {})
    mol = Chem.AddHs(Chem.MolFromSmiles('CCO'))
    monkeypatch.setattr(spectrum, 'weighted_shielding', lambda cfg, out, method: {
        'A': {i + 1: (a.GetSymbol(), 100.0 if a.GetSymbol() == 'C' else 28.0) for i, a in enumerate(mol.GetAtoms())}
    })
    AllChem.EmbedMolecule(mol, randomSeed=42)
    geom = [(a.GetSymbol(), *mol.GetConformer().GetAtomPosition(a.GetIdx())) for a in mol.GetAtoms()]
    (tmp_path / 'experiment.csv').write_text('signal,nucleus,ppm\nC1,C,58.1\nH1,H,3.65\n', encoding='utf-8')
    (tmp_path / 'assignments.csv').write_text('candidate,signal,atoms,carbon_type,heavy_atom\nA,C1,2,CH2,O\nA,H1,7,,\n', encoding='utf-8')
    out = tmp_path / 'output'
    (out / 'A').mkdir(parents=True)
    cfg = {
        'candidates': [{'id': 'A'}], 'methods': ['01'],
        'postprocessing': [{'method': '01', 'kind': 'dp4plus', 'parameter_key': 'B3LYP|PCM|6-31G(d)'}],
        'modules': {'coupling': True, 'spectra': True},
        'experiment': 'experiment.csv', 'assignments': 'assignments.csv',
    }
    (out / 'A/conformers.json').write_text(json.dumps({
        'config': cfg,
        'records': [{'id': 'c0', 'weight': 1.0, 'nmr_weight': 1.0, 'geometry': geom,
                     'nmr': {'01': {'shieldings': {str(i + 1): (a.GetSymbol(), 100.0 if a.GetSymbol() == 'C' else 28.0)
                                                   for i, a in enumerate(mol.GetAtoms())}}}}],
        'nmr_ids': ['c0'],
    }), encoding='utf-8')
    spectrum.export_all(cfg, out, tmp_path, evidence={'status': 'unpaired_for_sample', 'files': {}})
    spectra_dir = out / 'module_exports/spectra'
    assert (spectra_dir / '13C_experimental.svg').is_file()
    assert (spectra_dir / '1H_experimental.svg').is_file()
    assert 'experimental (first order)' in (spectra_dir / '01_13C_comparison.svg').read_text(encoding='utf-8')


def test_spectrum_uses_linear_regression_fits_when_available(tmp_path, monkeypatch):
    import csv
    import spectrum
    from rdkit import Chem
    from rdkit.Chem import AllChem

    monkeypatch.setattr(spectrum, 'weighted_coupling', lambda cfg, out: {})
    mol = Chem.AddHs(Chem.MolFromSmiles('CCO'))
    monkeypatch.setattr(spectrum, 'weighted_shielding', lambda cfg, out, method: {
        'A': {i + 1: (a.GetSymbol(), 100.0 if a.GetSymbol() == 'C' else 28.0) for i, a in enumerate(mol.GetAtoms())}
    })
    AllChem.EmbedMolecule(mol, randomSeed=42)
    (tmp_path / 'experiment.csv').write_text('signal,nucleus,ppm\nC1,C,58.1\n', encoding='utf-8')
    (tmp_path / 'assignments.csv').write_text('candidate,signal,atoms,carbon_type,heavy_atom\nA,C1,2,CH2,O\n', encoding='utf-8')
    out = tmp_path / 'output'
    (out / 'exports').mkdir(parents=True)
    (out / 'exports/comparison_results.json').write_text(json.dumps({
        'descriptive_fits': {'01': {'A': {'C': {'slope': -1.0, 'intercept': 158.1}}}}
    }), encoding='utf-8')
    cfg = {
        'candidates': [{'id': 'A'}], 'methods': ['01'],
        'postprocessing': [{'method': '01', 'kind': 'dp4plus', 'parameter_key': 'B3LYP|PCM|6-31G(d)'}],
        'modules': {'coupling': False, 'spectra': True},
        'experiment': 'experiment.csv', 'assignments': 'assignments.csv',
    }
    spectrum.export_all(cfg, out, tmp_path, evidence={'status': 'theory_only', 'files': {}})
    with (out / 'module_exports/spectra/spectrum_peaks.csv').open(encoding='utf-8-sig', newline='') as f:
        c_rows = [r for r in csv.DictReader(f) if r['source'] == 'computed' and r['nucleus'] == '13C']
    assert all(float(r['delta_ppm']) == pytest.approx(58.1, abs=1e-4) for r in c_rows)
    proto = json.loads((out / 'module_exports/spectra/spectrum_protocol.json').read_text(encoding='utf-8'))
    assert any('experimental linear fit when available' in item for item in proto['limitations'])


def test_spectrum_uses_cheshire_linear_scaling_without_experiment(tmp_path, monkeypatch):
    import csv
    import spectrum
    from rdkit import Chem
    from rdkit.Chem import AllChem

    monkeypatch.setattr(spectrum, 'weighted_coupling', lambda cfg, out: {})
    mol = Chem.AddHs(Chem.MolFromSmiles('CCO'))
    monkeypatch.setattr(spectrum, 'weighted_shielding', lambda cfg, out, method: {
        'A': {i + 1: (a.GetSymbol(), 100.0 if a.GetSymbol() == 'C' else 28.0) for i, a in enumerate(mol.GetAtoms())}
    })
    AllChem.EmbedMolecule(mol, randomSeed=42)
    out = tmp_path / 'output'
    cfg = {
        'candidates': [{'id': 'A'}], 'methods': ['02'],
        'postprocessing': [{'method': '02', 'kind': 'dp4plus', 'parameter_key': 'mPW1PW91|PCM|6-311+G(d,p)'}],
        'modules': {'coupling': False, 'spectra': True},
        'experiment': 'experiment.csv', 'assignments': 'assignments.csv',
    }
    spectrum.export_all(cfg, out, tmp_path, evidence={'status': 'theory_only', 'files': {}})
    with (out / 'module_exports/spectra/spectrum_peaks.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = [r for r in csv.DictReader(f) if r['source'] == 'computed']
    c_ppm = float(next(r for r in rows if r['nucleus'] == '13C')['delta_ppm'])
    h_ppm = float(next(r for r in rows if r['nucleus'] == '1H')['delta_ppm'])
    assert c_ppm == pytest.approx((186.5242 - 100.0) / 1.0533, abs=1e-3)
    assert h_ppm == pytest.approx((31.8018 - 28.0) / 1.0936, abs=1e-3)


def test_studio_and_report_include_bilingual_toggle_and_v46_calibration_granularity():
    page = web_studio.PAGE
    assert 'id="langToggle"' in page
    assert 'applyStudioLang' in page
    assert 'autoconfonmr-set-lang' in page
    assert '<strong id="siteBackend">未确认</strong>' in page
    assert 'http://' not in page and 'https://' not in page
    assert 'alert(' not in page

    summary_stx = diagnostic_report._executive_summary({
        'calibration': 'b97_3c_stx150', 'statistics': {}, 'absolute': {}, 'ann_pra': {}, 'dp5_scores': {},
    }, html.escape)
    assert '自标定 B97-3c / STX150' in summary_stx

    summary_off = diagnostic_report._executive_summary({
        'calibration': 'official', 'statistics': {}, 'absolute': {}, 'ann_pra': {}, 'dp5_scores': {},
    }, html.escape)
    assert '官方参数 Official' in summary_off

    step1_html = diagnostic_report._step1({
        'calibration': 'b97_3c_stx150', 'calibration_recorded': True,
        'statistics': {}, 'absolute': {}, 'ann_pra': {}, 'dp5_scores': {},
        'hala': [], 'swaps': {}, 'conformer_risk_warnings': [], 'red_lines': [], 'polyol': {},
        'exchangeable': {
            'exclude_enabled': True,
            'excluded_signals': ['H12'],
            'audit': [{'candidate': 'A', 'signal': 'H10', 'chelated_phenol': True, 'occupancy': 0.92}],
            'warnings': ['[可交换质子预警] A:H12 未确认持续螯合的可交换质子，所有候选同步排除'],
        },
    }, html.escape)
    assert '可交换氢与螯合酚羟基筛查' in step1_html
    assert '已启用可交换氢筛选' in step1_html
    assert '审计 1 条 · 剔除 1 个信号 · 保留的螯合酚羟基信号 1 个' in step1_html

    summary_legacy = diagnostic_report._executive_summary({
        'calibration': 'official', 'calibration_recorded': False,
        'statistics': {}, 'absolute': {}, 'ann_pra': {}, 'dp5_scores': {},
    }, html.escape)
    assert '历史未记录，按官方档解释' in summary_legacy

    demo = web_studio._demo_report_html()
    assert 'id="langToggle"' in demo
    assert 'applyReportLang' in demo
    assert 'autoconfonmr-set-lang' in demo
    assert 'event.source!==window.parent' in demo
    assert '[data-no-i18n]' in demo
    assert 'http://' not in demo and 'https://' not in demo

    node = shutil.which('node')
    if node is None:
        pytest.skip('node not available on PATH')
    s_start = page.index('var STUDIO_ZH_EN={')
    s_end = page.index('function syncReportFrameLang(', s_start)
    r_start = demo.index('var REPORT_ZH_EN={')
    r_end = demo.index('function applyReportLang(', r_start)
    js = (
        "const assert=require('node:assert/strict');\n"
        + page[s_start:s_end] + "\n"
        + demo[r_start:r_end] + "\n"
        + "assert.equal(translateStudioText('① 建项工作台'),'① Project Studio');\n"
        + "assert.equal(translateStudioText('模拟核磁谱图：已启用'),'Simulated NMR: On');\n"
        + "assert.equal(translateStudioText('2 × 10 = 最多 20 个构象'),'2 × 10 = up to 20 conformers');\n"
        + "assert.equal(translateStudioText('按档位默认 (6)'),'Preset default (6)');\n"
        + "assert.equal(translateStudioText('按档位默认 (4.0)'),'Preset default (4.0)');\n"
        + "assert.equal(translateReportText('结果概览与预警'),'Executive Summary & Alerts');\n"
        + "assert.equal(translateReportText('可交换氢与螯合酚羟基筛查'),'Exchangeable H & Chelated Phenol Screening');\n"
        + "assert.equal(translateReportText('高优先级风险提示（4 条，点击展开）'),'Priority risk alerts (4, click to expand)');\n"
        + "assert.equal(translateReportText('标定档 自标定 B97-3c / STX150 · 仅汇总已生成的评分与诊断数据。'),'Calibration: Self-calibrated B97-3c / STX150 · Summarizes generated scores and diagnostics only.');\n"
        + "assert.equal(translateReportText('标定档 官方参数 Official（历史未记录，按官方档解释） · 仅汇总已生成的评分与诊断数据。'),'Calibration: Official (not recorded in legacy report; interpreted as Official) · Summarizes generated scores and diagnostics only.');\n"
        + "assert.equal(translateReportText('已启用可交换氢筛选。任一候选未满足持续螯合条件时，同一实验信号在所有候选中同步剔除。螯合判据：邻羰基酚羟基与同一受体的接触布居 ≥80%。（审计 2 条 · 剔除 1 个信号 · 保留的螯合酚羟基信号 0 个）'),'Exchangeable H filtering enabled. If any candidate fails the persistent chelation criterion, the corresponding experimental signal is excluded across all candidates. Chelation criterion: ≥80% contact occupancy with the same acceptor for an ortho-carbonyl phenolic OH. (2 audit records · 1 signals excluded · 0 chelated phenolic OH signals retained)');\n"
    )
    res = subprocess.run([node, '-'], input=js, capture_output=True, encoding='utf-8', timeout=15)
    assert res.returncode == 0, res.stderr


def test_exchangeable_screening_counts_by_signal():
    base = {
        'calibration': 'b97_3c_stx150', 'calibration_recorded': True,
        'statistics': {}, 'absolute': {}, 'ann_pra': {}, 'dp5_scores': {},
        'hala': [], 'swaps': {}, 'conformer_risk_warnings': [], 'red_lines': [], 'polyol': {},
    }
    # Same OH signal: A=92% (chelated), B=10% (not chelated) -> excluded 1, retained 0
    html_mixed = diagnostic_report._step1({
        **base,
        'exchangeable': {
            'exclude_enabled': True,
            'excluded_signals': ['OH'],
            'audit': [
                {'candidate': 'A', 'signal': 'OH', 'chelated_phenol': True, 'occupancy': 0.92},
                {'candidate': 'B', 'signal': 'OH', 'chelated_phenol': False, 'occupancy': 0.10},
            ],
        },
    }, html.escape)
    assert '审计 2 条 · 剔除 1 个信号 · 保留的螯合酚羟基信号 0 个' in html_mixed

    # Same OH signal: A=92%, B=85% -> excluded 0, retained 1 (2 audit records)
    html_both = diagnostic_report._step1({
        **base,
        'exchangeable': {
            'exclude_enabled': True,
            'excluded_signals': [],
            'audit': [
                {'candidate': 'A', 'signal': 'OH', 'chelated_phenol': True, 'occupancy': 0.92},
                {'candidate': 'B', 'signal': 'OH', 'chelated_phenol': True, 'occupancy': 0.85},
            ],
        },
    }, html.escape)
    assert '审计 2 条 · 剔除 0 个信号 · 保留的螯合酚羟基信号 1 个' in html_both


def test_exchangeable_screening_disabled_and_legacy():
    base = {
        'calibration': 'official', 'calibration_recorded': False,
        'statistics': {}, 'absolute': {}, 'ann_pra': {}, 'dp5_scores': {},
        'hala': [], 'swaps': {}, 'conformer_risk_warnings': [], 'red_lines': [], 'polyol': {},
    }
    html_off = diagnostic_report._step1({
        **base,
        'exchangeable': {
            'exclude_enabled': False,
            'excluded_signals': [],
            'audit': [{'candidate': 'A', 'signal': 'OH', 'chelated_phenol': True, 'occupancy': 0.92}],
        },
    }, html.escape)
    assert '已关闭可交换氢筛选' in html_off
    assert '检出螯合酚羟基的信号 1 个' in html_off

    html_legacy = diagnostic_report._step1({
        **base,
        'exchangeable': {'warnings': ['legacy warning']},
    }, html.escape)
    assert '历史报告未记录筛选开关状态' in html_legacy
    assert '审计 未记录 · 剔除 未记录 · 保留的螯合酚羟基信号 未记录' in html_legacy


def test_calibration_profile_normalization_and_dynamic_attr_helper():
    node = shutil.which('node')
    if node is None:
        pytest.skip('node not available on PATH')
    page = web_studio.PAGE
    norm_start = page.index('function normalizeCalibrationProfile(')
    norm_end = page.index('function renderMethodsPlan(', norm_start)
    s_start = page.index('var STUDIO_ZH_EN={')
    s_end = page.index('function syncReportFrameLang(', s_start)
    js = (
        "const assert=require('node:assert/strict');\n"
        "globalThis.window={_studioLang:'en'};\n"
        + page[norm_start:norm_end] + "\n"
        + page[s_start:s_end] + "\n"
        + "assert.deepEqual(normalizeCalibrationProfile('b97_3c_stx150'),{profile:'b97_3c_stx150',error:null});\n"
        + "assert.deepEqual(normalizeCalibrationProfile('official'),{profile:'official',error:null});\n"
        + "assert.deepEqual(normalizeCalibrationProfile(undefined,{isLegacyImport:true}),{profile:'official',error:null});\n"
        + "assert.equal(normalizeCalibrationProfile(undefined,{isLegacyImport:false}).profile,null);\n"
        + "assert.equal(normalizeCalibrationProfile('').profile,null);\n"
        + "assert.equal(normalizeCalibrationProfile(null,{isLegacyImport:true}).profile,null);\n"
        + "assert.equal(normalizeCalibrationProfile('bad_profile',{isLegacyImport:true}).profile,null);\n"
        + "const attrs={};\n"
        + "const fakeNode={setAttribute:(k,v)=>{attrs[k]=v;}};\n"
        + "setStudioAttr(fakeNode,'placeholder','按档位默认 (10)');\n"
        + "assert.equal(attrs.placeholder,'Preset default (10)');\n"
        + "setStudioAttr(fakeNode,'placeholder','按档位默认 (6)');\n"
        + "assert.equal(attrs.placeholder,'Preset default (6)');\n"
        + "window._studioLang='zh';\n"
        + "setStudioAttr(fakeNode,'title','编号被多个位点使用');\n"
        + "assert.equal(attrs.title,'编号被多个位点使用');\n"
        + "setStudioAttr(fakeNode,'title','');\n"
        + "assert.equal(attrs.title,'');\n"
    )
    res = subprocess.run([node, '-'], input=js, capture_output=True, encoding='utf-8', timeout=15)
    assert res.returncode == 0, res.stderr


def test_spectrum_render_includes_axis_scale_ticks(tmp_path):
    import spectrum
    c_single = tmp_path / 'c_single.svg'
    spectrum.render(c_single, '13C', [('A', [10.0, 50.0, 120.0], [0.0, 1.0, 0.5], '#1f5fa8', 0.0)],
                    0.0, 220.0, 400.0, '13C single')
    c_svg = c_single.read_text(encoding='utf-8')
    assert 'class="x-tick-major"' in c_svg
    assert 'class="x-tick-minor"' in c_svg
    assert 'class="y-tick"' in c_svg
    assert '>0.5<' in c_svg

    c_stack = tmp_path / 'c_stack.svg'
    spectrum.render(c_stack, '13C', [
        ('A', [10.0, 50.0, 120.0], [0.0, 1.0, 0.5], '#1f5fa8', 0.0),
        ('B', [12.0, 52.0, 122.0], [0.0, 1.0, 0.4], '#b03a2e', 1.15),
    ], 0.0, 220.0, 400.0, '13C stack')
    s_svg = c_stack.read_text(encoding='utf-8')
    assert s_svg.count('class="y-tick"') >= 3

    h_single = tmp_path / 'h_single.svg'
    spectrum.render(h_single, '1H', [('A', [1.0, 3.5, 7.2], [0.0, 1.0, 0.4], '#111111', 0.0)],
                    0.0, 10.0, 400.0, '1H single')
    h_svg = h_single.read_text(encoding='utf-8')
    assert 'class="x-tick-major"' in h_svg
    assert 'class="x-tick-minor"' in h_svg
    assert 'class="y-tick"' in h_svg
