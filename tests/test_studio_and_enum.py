"""Gate 0/1 regressions for stereo, peak tables and local Studio project creation."""

import json
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from rdkit import Chem
from rdkit.Chem import rdDepictor

import project_console
import stereo_enum
import web_studio
from protocol_options import TASK_PRESETS
from test_v4_sampling import studio_workflow


def test_unspecified_chirality_is_resolved_in_both_exported_geometries():
    variants = stereo_enum.enumerate_diastereomers('CC(O)F', [2])['variants']
    assert {variant['label'] for variant in variants} == {'2R', '2S'}
    assert len({variant['pdb_text'] for variant in variants}) == 2
    for variant in variants:
        sdf = Chem.MolFromMolBlock(variant['sdf_text'].split('$$$$')[0], removeHs=False)
        pdb = Chem.MolFromPDBBlock(variant['pdb_text'], removeHs=False)
        assert sdf.GetNumAtoms() == pdb.GetNumAtoms() == 9
        for mol in (sdf, pdb):
            Chem.AssignStereochemistryFrom3D(mol)
            assert Chem.FindMolChiralCenters(mol) == [(1, variant['label'][-1])]
        assert variant['duplicate_of'] is None
        assert variant['sdf_text'].endswith('\n$$$$\n')
        assert 'V2000' in variant['sdf_text'].splitlines()[3]


def test_linked_unspecified_centers_flip_together():
    variants = stereo_enum.enumerate_diastereomers('CC(O)C(F)Cl', linked_groups=[[2, 4]])['variants']
    assert [variant['flipped_groups'] for variant in variants] == [[], [[2, 4]]]
    assert variants[0]['label'].translate(str.maketrans('RS', 'SR')) == variants[1]['label']


def test_stereo_validation_filters_geometries_with_inverted_coordinates(monkeypatch):
    optimize = stereo_enum._optimize

    def mirrored(mol):
        result = optimize(mol)
        conformer = mol.GetConformer()
        for i, position in enumerate(conformer.GetPositions()):
            x, y, z = position
            conformer.SetAtomPosition(i, (-x, y, z))
        return result

    monkeypatch.setattr(stereo_enum, '_optimize', mirrored)
    result = stereo_enum.enumerate_diastereomers('CC(O)F', [2])
    assert result['variants'] == []
    assert len(result['filtered_strained']) == 2
    assert all('3D 构型与预期不符' in v['reason'] for v in result['filtered_strained'])


def test_symmetric_stereoisomers_mark_duplicates():
    variants = stereo_enum.enumerate_diastereomers('CC(O)C(O)C', [2, 4])['variants']
    unique = [v for v in variants if v['duplicate_of'] is None]
    assert len(variants) == 4 and len(unique) == 3
    duplicate, = [v for v in variants if v['duplicate_of']]
    equivalent, = [v for v in unique if v['id'] == duplicate['duplicate_of']]
    assert duplicate['smiles'] == equivalent['smiles']


@pytest.mark.parametrize('smiles,label', [
    ('CC=CC', 'unassigned'), ('CC=O', 'unassigned'), ('C/C=C/C', 'E'), ('C/C=C\\C', 'Z'),
])
def test_double_bond_exact_enum(smiles, label):
    bond, = stereo_enum.inspect_structure(smiles)['double_bonds']
    assert bond['stereo'] == label


def test_empty_mol_header_is_preserved_in_structure_and_custom_import():
    block = Chem.MolToMolBlock(Chem.MolFromSmiles('CCO')).splitlines(keepends=True)
    block[1] = '\n'
    raw = ''.join(block)
    assert raw.startswith('\n\n')
    assert stereo_enum.inspect_structure(raw, fmt='mol')['formula'] == 'C2H6O'
    assert stereo_enum.inspect_structure(raw)['atoms'] == 9
    assert stereo_enum.prepare_custom_candidate('mol', raw + '$$$$\n')['variant']['atoms'] == 9


def test_planar_3d_mol_preserves_uploaded_coordinates():
    mol = Chem.AddHs(Chem.MolFromSmiles('Cl/C=C/Cl'))
    rdDepictor.Compute2DCoords(mol)
    block_2d = Chem.MolToMolBlock(mol)
    mol.GetConformer().Set3D(True)
    block_3d = Chem.MolToMolBlock(mol)
    assert stereo_enum.prepare_custom_candidate('planar', block_2d)['variant']['source_kind'] == 'custom_2d_embedded'
    variant = stereo_enum.prepare_custom_candidate('planar', block_3d)['variant']
    assert variant['source_kind'] == 'custom_3d'
    saved = Chem.MolFromMolBlock(variant['sdf_text'].split('$$$$')[0], removeHs=False)
    assert saved.GetConformer().GetPositions() == pytest.approx(mol.GetConformer().GetPositions(), abs=1e-4)


def test_studio_redraw_and_prepare_keep_candidate_state_consistent(tmp_path):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required to exercise the Studio JavaScript')
    script = web_studio.PAGE.split('<script>', 1)[1].split('</script>', 1)[0]
    script = script.rsplit('\napplyTaskPreset(taskPresets.custom);', 1)[0]
    harness = """
const assert = require('node:assert/strict');
function element() {
  return {
    value: '', dataset: {}, style: {}, children: [], className: '',
    get options() { return this.children; },
    classList: {toggle() {}, add() {}, remove() {}},
    set innerHTML(value) { this.children = []; },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    appendChild(child) { this.children.push(child); },
    addEventListener() {}, setAttribute() {}, removeAttribute() {},
    setAttributeNS() {},
    querySelector() { return this.control ??= {addEventListener() {}, setAttribute() {}, removeAttribute() {}}; }
  };
}
const elements = new Map();
const progressItems = [1,2,3,4].map(step => Object.assign(element(), {dataset:{step:String(step)}}));
const document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  },
  createElement: element,
  addEventListener() {},
  querySelectorAll(selector) {
    if (selector === '#centers .card') return elements.get('centers').children;
    if (selector === '#studioProgress li') return progressItems;
    return [];
  }
};
const window = {setTimeout() {}, addEventListener() {}, fullscreenElement: null};
"""
    scenario = """
async function checkStudio() {
  let prepared = [];
  post = async (route, body) => {
    if (route === '/api/inspect') return {
      centers: [2, 5, 8].map(index => ({index, cip: 'R'})),
      ch_table: [], atom_sites: {},
      double_bonds: [{atoms: [9, 10], is_stereogenic: true, stereo: 'E'}]
    };
    assert.equal(route, '/api/prepare');
    prepared.push(body.candidates);
    return {};
  };
  taskChoices = () => ({});
  renderMethodsPlan = () => {};
  renderVariants = () => {};
  el('smiles').value = state.structure = 'original';
  state.picked = [2];
  state.linkedGroups = [[5, 8]];
  state.pickedBonds = [[9, 10]];
  state.enumVariants = [{id: 'v01', label: '2R'}];
  for (const field of ['showh', 'showch']) {
    el(field).checked = true;
    inspect();
    await Promise.resolve();
    assert.equal(el('centers').children[0].control.checked, true);
    assert.equal(el('centers').children[1].control.disabled, true);
    assert.equal(el('doubleBonds').children[0].children[0].checked, true);
    assert.equal(el('linkedList').children.length, 1);
    assert.equal(state.enumVariants.length, 1);
  }
  el('smiles').value = 'edited';
  await prepare();
  assert.match(elements.get('toastRegion').children[0].textContent, /结构文本已修改/);
  assert.deepEqual(prepared, []);
  state.enumVariants = [];
  state.customVariants = [{id: 'custom', is_custom: true}];
  await prepare();
  assert.equal(prepared[0][0].id, 'custom');
}
checkStudio().catch(error => { console.error(error); process.exitCode = 1; });
"""
    path = tmp_path/'studio.cjs'
    path.write_text(harness + script + scenario, encoding='utf-8')
    result = subprocess.run([node, str(path)], capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_nmr_assignments_headers_ranges_and_csv_precision():
    carbon = stereo_enum.parse_nmr_text('13C NMR δ 52.3 (C-1), 31.2 (C-2)')
    assert [(row['ppm'], row['annotation']) for row in carbon['rows']] == [(52.3, 'C-1'), (31.2, 'C-2')]
    data = web_studio.api_parse_nmr({'text': (
        '1H NMR (600 MHz, CDCl3) δ 7.25–7.20 (m, 1H), 0.873 (d, J=4.1 Hz, 3H), '
        '13C NMR (150 MHz, CDCl3) δ 128.4–128.1 (q, J=3.1 Hz), '
        '9.3210 (C-2 (CH2), CDCl3).')})
    assert (data['carbons'], data['protons']) == (2, 2)
    assert [row['source_shift'] for row in data['rows']] == ['128.4–128.1', '9.3210', '7.25–7.20', '0.873']
    assert [row['integration'] for row in data['rows']] == [None, None, 1, 3]
    assert len(data['warnings']) == 2 and all('取中点' in warning for warning in data['warnings'])
    assert data['csv'].splitlines() == [
        'signal,nucleus,ppm', 'C1,C,128.25', 'C2,C,9.3210', 'H1,H,7.225', 'H2,H,0.873']
    assert stereo_enum.experiment_csv([{'signal': 'H1', 'nucleus': 'H', 'ppm': '0.010'}]).endswith('0.010\n')


@pytest.fixture
def studio_url():
    server, thread, url = web_studio.start_server()
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def post(url, route, **payload):
    request = Request(url + '/api/' + route, json.dumps(payload).encode('utf-8'),
                      headers={'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=15) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


def get_candidate(studio_url, smiles):
    status, result = post(studio_url, 'custom-candidate', name='sample', structure=smiles)
    assert status == 200
    return result['variant']


def test_page_exposes_complete_task_controls(studio_url):
    with urlopen(studio_url + '/', timeout=5) as response:
        page = response.read().decode('utf-8')
    assert 'id="task_preset"' in page
    for name in (*TASK_PRESETS, 'custom'):
        assert f'<option value="{name}"' in page
    for name in ('nmr_01', 'nmr_02', 'nmr_03', 'nmr_04', 'mod_ann_pra', 'mod_coupling',
                 'mod_ecd', 'mod_spectra', 'ecd_tier', 'conformer_weight', 'taskHint',
                 'doubleBonds', 'mixedTopology'):
        assert f'id="{name}"' in page
    assert '重复，默认未选' in page
    assert '02 DP4+ + 03 STS + 04 ANN-PRA' in page
    assert '01–04 + ANN-PRA + J + DP5</option>' in page
    assert 'id="mod_dp5" type="checkbox" onchange=' in page
    assert 'Bally–Rablen' in page
    assert '查看原子编号与 C↔H 对照' in page
    script_presets = json.loads(page.split('var taskPresets=', 1)[1].split(';', 1)[0])
    assert script_presets['standard_nmr']['methods'] == ['02', '03', '04']
    assert script_presets['standard_nmr']['modules']['ann_pra'] is True
    assert script_presets['full_nmr']['methods'] == ['01', '02', '03', '04']
    assert script_presets['full_nmr']['modules']['coupling'] is True
    assert script_presets['full_nmr']['modules']['ecd'] is False


def test_enumerate_api_accepts_ez_only_and_joint_selections(studio_url):
    status, result = post(studio_url, 'enumerate', structure='CC=CC', double_bonds=[[2, 3]])
    assert status == 200
    assert {v['label'] for v in result['variants']} == {'2-3E', '2-3Z'}
    status, result = post(studio_url, 'enumerate', structure='CC(O)C=CC', centers=[2], double_bonds=[[4, 5]])
    assert status == 200 and len(result['variants']) == 4
    status, result = post(studio_url, 'enumerate', structure='CC=O', double_bonds=[[2, 3]])
    assert status == 400 and 'E/Z' in result['error']


def test_charged_sdf_and_pdb_round_trip(studio_url, studio_workflow, tmp_path):
    status, inspected = post(studio_url, 'inspect', structure='[NH4+]')
    assert status == 200 and inspected['formal_charge'] == 1
    candidate = get_candidate(studio_url, '[NH4+]')
    for fields in (candidate, {'id': candidate['id'], 'pdb_text': candidate['pdb_text']}):
        target = tmp_path/'wrong_charge'
        status, result = post(studio_url, 'prepare', directory=str(target), candidates=[fields], charge=0)
        assert status == 400 and '形式电荷 1' in result['error']
        assert not target.exists()

    kwargs = dict(charge=1, candidates=[candidate], task_preset='conformers_only',
                  experiment_text='1H NMR δ 7.25–7.20 (m, 1H)')
    direct = tmp_path/'direct'
    status, result = post(studio_url, 'prepare', directory=str(direct), mode='prepare', **kwargs)
    assert status == 200, result
    assert all(path.is_file() for path in direct.joinpath('inputs').iterdir())
    assert {path.name for path in direct.joinpath('inputs').iterdir()} == {'sample.pdb', 'sample.sdf'}
    assert 'H1,H,7.225' in (direct/'experiment.csv').read_text(encoding='utf-8')
    export = tmp_path/'export'
    status, result = post(studio_url, 'prepare', directory=str(export), **kwargs)
    assert status == 200, result
    manifest = export/'studio_export.json'
    exported = json.loads(manifest.read_text(encoding='utf-8'))
    assert exported['candidates'] == [{'id': 'sample', 'input': 'inputs/sample.pdb', 'sdf': 'inputs/sample.sdf'}]
    imported = tmp_path/'imported'
    project_console.prepare_from_export(imported, manifest)
    job = json.loads((direct/'job.json').read_text(encoding='utf-8'))
    assert job['candidates'] == [{'id': 'sample', 'input': 'inputs/sample.sdf'}]
    for name in ('job.json', 'experiment.csv', 'inputs/sample.sdf', 'inputs/sample.pdb'):
        assert (direct/name).read_bytes() == (imported/name).read_bytes()

    exported['charge'] = 0
    manifest.write_text(json.dumps(exported), encoding='utf-8')
    with pytest.raises(ValueError, match='形式电荷 1'):
        project_console.prepare_from_export(tmp_path/'bad_import', manifest)
    assert not (tmp_path/'bad_import').exists()


@pytest.mark.parametrize('kind,error', [('count', '原子数'), ('order', '元素序列')])
def test_mismatched_structures_rejected_on_export_and_import(studio_url, tmp_path, kind, error):
    candidate = get_candidate(studio_url, 'CCO')
    if kind == 'count':
        pdb = get_candidate(studio_url, 'CO')['pdb_text']
    else:
        mol = Chem.MolFromPDBBlock(candidate['pdb_text'], removeHs=False)
        pdb = Chem.MolToPDBBlock(Chem.RenumberAtoms(mol, list(reversed(range(mol.GetNumAtoms())))))
    rejected = tmp_path/'rejected'
    status, result = post(studio_url, 'prepare', directory=str(rejected),
                          candidates=[dict(candidate, pdb_text=pdb)])
    assert status == 400 and error in result['error']
    assert not rejected.exists()

    export = tmp_path/'export'
    assert post(studio_url, 'prepare', directory=str(export), candidates=[candidate])[0] == 200
    (export/'inputs/sample.pdb').write_text(pdb, encoding='utf-8')
    with pytest.raises(ValueError, match=error):
        project_console.prepare_from_export(rejected, export/'studio_export.json')
    assert not rejected.exists()


@pytest.mark.parametrize('key,suffix', [('input', '.pdb'), ('sdf', '.sdf')])
def test_import_bounds_both_geometry_paths(studio_url, tmp_path, key, suffix):
    candidate = get_candidate(studio_url, 'CO')
    export = tmp_path/'export'
    assert post(studio_url, 'prepare', directory=str(export), candidates=[candidate])[0] == 200
    manifest = export/'studio_export.json'
    data = json.loads(manifest.read_text(encoding='utf-8'))
    outside = tmp_path/('sample' + suffix)
    outside.write_bytes((export/data['candidates'][0][key]).read_bytes())
    for path in (str(outside), '../' + outside.name):
        data['candidates'][0][key] = path
        manifest.write_text(json.dumps(data), encoding='utf-8')
        with pytest.raises(ValueError, match='路径'):
            project_console.prepare_from_export(tmp_path/'rejected', manifest)
    assert not (tmp_path/'rejected').exists()


@pytest.mark.parametrize('preset,methods,modules', [
    ('ann_check', ['04'], {}),
    ('dp5_check', ['02'], {'dp5': True}),
    ('economy_nmr', ['01', '03'], {}),
    ('standard_nmr', ['02', '03', '04'], {}),
    ('full_nmr', ['01', '02', '03', '04'], {}),
    ('custom', [], {'base': 'conformers', 'ecd': True, 'ecd_methods': ['02']}),
])
def test_prepare_api_persists_effective_task(studio_url, studio_workflow, tmp_path, preset, methods, modules):
    project = tmp_path/'project'
    candidate = get_candidate(studio_url, 'CCO')
    status, result = post(studio_url, 'prepare', mode='prepare', directory=str(project),
                          candidates=[candidate], task_preset=preset, nmr_methods=methods, modules=modules)
    assert status == 200, result
    job = json.loads((project/'job.json').read_text(encoding='utf-8'))
    assert job['task_preset'] == preset and job['methods'] == methods
    assert all(job['modules'][key] == value for key, value in modules.items())
    assert job['modules']['ann_pra'] is (preset in ('ann_check', 'standard_nmr', 'full_nmr'))
    assert job['modules']['coupling'] is (preset == 'full_nmr')
    assert (project/'experiment.csv').exists() is False


def test_polyol_studio_export_freezes_independent_opt_and_frequency_budgets(studio_url, studio_workflow, tmp_path):
    candidate = get_candidate(studio_url, 'OCCCO')
    export = tmp_path/'export'
    options = dict(hbond_profile='polyol', cap=17, hbond_reserve_slots=7,
                   sp_freq_window_kcal=3.0, solvent='acetone')
    status, result = post(studio_url, 'prepare', directory=str(export), candidates=[candidate], **options)
    assert status == 200, result
    assert result['cap'] == 17 and result['hbond_reserve_slots'] == 7
    assert result['opt_solvation'] == 'cpcm' and result['modules']['dp5']
    project = tmp_path/'project'
    project_console.prepare_from_export(project, export/'studio_export.json')
    _, cfg, _ = project_console.sync(project)
    assert (cfg['max_conformers'], cfg['hbond_reserve_slots'], cfg['sp_freq_window_kcal']) == (17, 7, 3.0)
    assert cfg['sp_before_freq'] and cfg['methods'] == ['02', '03']
    assert cfg['shermo']['intpvib'] == 100 and cfg['modules']['dp5']
    options['hbond_reserve_slots'] = 17
    status, result = post(studio_url, 'prepare', directory=str(tmp_path/'invalid'), candidates=[candidate], **options)
    assert status == 400 and '补充构象数' in result['error']


@pytest.mark.parametrize('text', ['', '   ', 'NMR data with no shifts'])
def test_explicit_invalid_nmr_text_cannot_create_an_empty_peak_table(studio_url, tmp_path, text):
    candidate = get_candidate(studio_url, 'CCO')
    target = tmp_path/'rejected'
    status, warning = post(studio_url, 'parse-nmr', text=text)
    assert status == 400 and warning['ok'] is False
    status, result = post(studio_url, 'prepare', directory=str(target), candidates=[candidate],
                          experiment_text=text, experiment_rows=[{'signal': 'H1', 'nucleus': 'H', 'ppm': 1}])
    assert status == 400 and result['error'] == warning['error']
    assert not target.exists()
