import configparser
import json

import nmrflow
import project_console


def test_automatic_post_waits_for_all_candidates_and_publishes_once(tmp_path, monkeypatch):
    cfg = {'candidates': [{'id': 'A'}, {'id': 'B'}]}
    output = tmp_path/'raw'
    output.mkdir()
    settings = configparser.ConfigParser()
    calls = []
    monkeypatch.setattr(nmrflow, 'candidate_complete', lambda path: (path/'conformers.json').is_file())
    monkeypatch.setattr(project_console, 'sync', lambda path, write: (path/'job.json', cfg, settings))

    def compare(project, path, config, ini, *, automatic):
        assert automatic and config == cfg and ini is settings
        calls.append(project)
        return {'status': 'prediction'}

    monkeypatch.setattr(project_console, 'compare_ready', compare)
    for index, candidate in enumerate(cfg['candidates']):
        folder = output/candidate['id']
        folder.mkdir()
        (folder/'conformers.json').write_text('{}', encoding='utf-8')
        project_console.automatic_post(tmp_path, cfg, output)
        assert len(calls) == index
    project_console.automatic_post(tmp_path, cfg, output)
    assert len(calls) == 1


def test_prediction_report_is_published_when_an_experiment_has_no_assignment(tmp_path, monkeypatch):
    cfg = {'output': 'raw', 'candidates': [{'id': 'A', 'input': 'A.sdf'}], 'modules': {'dp5': True}}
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

    monkeypatch.setattr(nmrflow, '_export_results', raw)
    result = project_console.compare_ready(tmp_path, tmp_path/'job.json', cfg, ini, automatic=True)
    assert result['status'] == 'prediction'
    folder, = (tmp_path/'results').glob('prediction_*')
    html = (folder/'诊断报告.html').read_text(encoding='utf-8')
    assert all(label in html for label in ('计算预测', '03_compare.sh', '缺少已归属碳峰'))
    assert (folder/'module_exports/spectra/preview.svg').exists()
    assert 'assignments.csv' in json.loads((folder/'prediction_status.json').read_text(encoding='utf-8'))['waiting']
