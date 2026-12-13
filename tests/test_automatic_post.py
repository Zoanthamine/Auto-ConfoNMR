import configparser
import json
from pathlib import Path

import nmrflow
import project_console
import pytest


def test_automatic_post_waits_for_all_candidates_and_publishes_once(tmp_path, monkeypatch):
    cfg = {'output': 'raw', 'methods': ['01', '02'],
           'candidates': [{'id': 'A', 'input': 'A.sdf'}, {'id': 'B', 'input': 'B.sdf'}]}
    output = tmp_path/'raw'
    output.mkdir()
    settings = configparser.ConfigParser()
    calls = []
    monkeypatch.setattr(project_console, 'sync', lambda path, write: (path/'job.json', cfg, settings))

    def compare(project, config, ini, *, automatic):
        assert automatic and config == cfg and ini is settings
        calls.append(project)
        return {'status': 'prediction'}

    monkeypatch.setattr(project_console, 'compare_ready', compare)
    resolved = nmrflow.resolve_calculation_paths(cfg, tmp_path)
    for candidate in cfg['candidates']:
        folder = output/candidate['id']
        folder.mkdir()
        (folder/'conformers.json').write_text('{}', encoding='utf-8')
        nmrflow.complete_candidate(folder, {'config': dict(resolved, methods=['01'])})
    nmrflow.complete_candidate(output/'A', {'config': resolved})
    project_console.automatic_post(tmp_path, cfg, output)
    assert not calls
    nmrflow.complete_candidate(output/'B', {'config': resolved})
    project_console.automatic_post(tmp_path, cfg, output)
    project_console.automatic_post(tmp_path, cfg, output)
    assert len(calls) == 1
    cfg['calibration'] = 'b97_3c_stx150'
    project_console.automatic_post(tmp_path, cfg, output)
    assert len(calls) == 2


def test_prediction_report_is_published_when_an_experiment_has_no_assignment(tmp_path, monkeypatch):
    cfg = {'output': 'raw', 'candidates': [{'id': 'A', 'input': 'A.sdf'}], 'modules': {'dp5': True},
           'experiment': 'experiment_sample.csv', 'assignments': 'assignments.csv'}
    ini = configparser.ConfigParser()
    ini.read_dict({'对比': {'assignments': 'assignments.csv'}})
    (tmp_path/'experiment_sample.csv').write_text('signal,nucleus,ppm\nC1,C,12\n', encoding='utf-8')
    monkeypatch.setattr(nmrflow, 'candidate_complete', lambda _: True)
    monkeypatch.setattr(project_console, 'collect', lambda *args: None)

    def raw(config, output, project, *, run_dp5):
        assert not run_dp5 and not config['auto_assign_unassigned']
        assert not (project/config['experiment']).exists()
        exports = output/'exports'
        exports.mkdir()
        nmrflow.save(exports/'comparison_status.json', {'provenance': [{'candidate': 'A'}]})
        nmrflow.save(exports/'dp5_batch_status.json', {'A': {'status': 'ineligible', 'reason': '缺少已归属碳峰'}})
        spectra = output/'module_exports/spectra'
        spectra.mkdir(parents=True)
        (spectra/'preview.svg').write_text('<svg/>', encoding='utf-8')
        for name in ('spectra_previous_archived', 'ecd'):
            stale = output/'module_exports'/name
            stale.mkdir()
            (stale/'old_experiment.csv').touch()

    monkeypatch.setattr(nmrflow, '_export_results', raw)
    result = project_console.compare_ready(tmp_path, cfg, ini, automatic=True)
    assert result['status'] == 'prediction'
    folder, = (tmp_path/'results').glob('prediction_*')
    html = (folder/'诊断报告.html').read_text(encoding='utf-8')
    assert all(label in html for label in ('实验数据未齐时的计算结果预览', '03_compare.sh', '缺少已归属碳峰'))
    assert (folder/'module_exports/spectra/preview.svg').exists()
    assert {p.name for p in (folder/'module_exports').iterdir()} == {'spectra'}
    assert 'assignments.csv' in json.loads((folder/'prediction_status.json').read_text(encoding='utf-8'))['waiting']
    assert str(tmp_path/'experiment_sample.csv') in json.loads((folder/'comparison_status.json').read_text(encoding='utf-8'))['needed']


@pytest.mark.parametrize('electronic', [False, True], ids=['dft', 'gfn2'])
def test_completed_conformers_publish_and_refresh_offline_report(tmp_path, monkeypatch, electronic):
    cfg = {'output': 'raw', 'methods': [], 'candidates': [{'id': 'A', 'input': 'A.xyz'}],
           'modules': {'base': 'conformers', 'noe': False,
                       'conformer_weight': 'gfn2_energy' if electronic else 'free_energy'},
           'shermo': {'T': 298.15}, 'solvent': 'acetone',
           'opt_solvation': 'none' if electronic else 'cpcm',
           'module_analysis': {'top_n': 1}}
    settings = configparser.ConfigParser()
    monkeypatch.setattr(project_console, 'sync', lambda project, write=True: (project/'job.json', cfg, settings))
    monkeypatch.setattr(project_console, 'queue_guard', lambda project: None)
    monkeypatch.setattr(project_console, 'collect', lambda *args: None)
    monkeypatch.setattr(nmrflow, 'command', lambda *args, **kwargs: pytest.fail('quantum tool launched'))

    resolved = nmrflow.resolve_calculation_paths(cfg, tmp_path)
    raw = tmp_path/'raw'
    run = raw/'A'
    run.mkdir(parents=True)
    geometry = [['O', 0., 0., 0.], ['H', .96, 0., 0.], ['H', -.24, .93, 0.]]
    key = 'electronic_energy_hartree' if electronic else 'gibbs_hartree'
    nmrflow.save(run/'conformers.json', {'candidate': 'A', 'config': resolved,
        'weight_model': 'gfn2_electronic_energy' if electronic else 'gibbs_free_energy',
        'records': [{'id': 'c0001', 'geometry': geometry, 'weight': .75, key: -9.},
                    {'id': 'c0002', 'geometry': geometry, 'weight': .25, key: -8.999}]})
    nmrflow.complete_candidate(run, {'config': resolved})
    nmrflow.save(raw/'automatic_postprocess.json', {'status': 'complete',
        'manifests': {'A': nmrflow.digest(run/'conformers.json')}, 'result': {'status': 'conformers_only'}})
    project_console.automatic_post(tmp_path, cfg, raw)
    result = json.loads((raw/'automatic_postprocess.json').read_text(encoding='utf-8'))['result']
    assert result['status'] == 'conformers_only'
    first = Path(result['report'])
    html = first.read_text(encoding='utf-8')
    assert all(label in html for label in ('构象能量与布居', '75.00', '25.00', '0.63', 'c0002',
                                          'id="mol-data"', '覆盖已计算系综布居 75.0%'))
    assert ('GFN2 电子能（未含热校正）' if electronic else 'CPCM 优化 / acetone') in html
    assert all(label not in html for label in ('href="#dp5"', '候选排序', '实验数据未齐时的计算结果预览'))
    assert first.parent.name in html and '.conformers_' not in html
    assert (first.parent/'module_exports/conformers/A/populations.csv').is_file()
    assert (first.parent/'module_exports/conformers/A/top_conformers.xyz').is_file()

    project_console.automatic_post(tmp_path, cfg, raw)
    assert len(list((tmp_path/'results').glob('conformers_*'))) == 1
    second = Path(project_console.compare(tmp_path)['report'])
    assert first != second and second.is_file()
    assert (tmp_path/'最终结果/最新_构象报告位置.txt').read_text(encoding='utf-8').strip() == str(second)
