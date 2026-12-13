import json
from html import escape

import dp5_single as dp5
from diagnostic_report import _dp5_section


def test_auto_scores_each_candidate_and_isolates_failures(tmp_path, monkeypatch):
    monkeypatch.setenv('DP5_PYTHON', 'test-python')
    monkeypatch.setenv('DP5_UPSTREAM', 'test-resources')

    def prepare(comparison, manifest, candidate):
        assert comparison == tmp_path and manifest == tmp_path/'process'/candidate/'conformers.json'
        return {'candidate': candidate, 'conformers': [{'geometry': ['C'] * (86 if candidate == 'large' else 3)}]}

    def score(executable, upstream, pins, input_path, output_path, timeout):
        assert executable == 'test-python' and upstream == 'test-resources' and timeout == 600
        data = dp5.read_json(input_path)
        if data['candidate'] == 'fails':
            raise RuntimeError('backend <failed>')
        output_path.write_text(json.dumps(dict(candidate=data['candidate'], input_sha256=dp5.digest(input_path))))

    monkeypatch.setattr(dp5, 'prepare', prepare)
    monkeypatch.setattr(dp5, '_external_score', score)
    status = dp5.auto_score(tmp_path, tmp_path/'process', ['fails', 'large', 'ok'])
    assert dp5.read_json(tmp_path/'dp5_batch_status.json') == status
    assert [status[c]['status'] for c in ('fails', 'large', 'ok')] == ['failed', 'ineligible', 'scored']
    assert not (tmp_path/'dp5_single_fails.json').exists()
    html = _dp5_section({'candidates': status, 'dp5_status': status,
                         'dp5_scores': {'ok': {'score': .519, 'file': status['ok']['file']}}}, escape)
    assert '0.519' in html and 'backend &lt;failed&gt;' in html and '≥86' in html


def test_environment_and_independence_status_without_running_backend(tmp_path, monkeypatch):
    monkeypatch.delenv('DP5_PYTHON', raising=False)
    monkeypatch.delenv('DP5_UPSTREAM', raising=False)
    monkeypatch.setattr(dp5, 'prepare', lambda *args: {'conformers': [{'geometry': ['C']}]})
    status = dp5.auto_score(tmp_path, tmp_path, ['a'])
    assert status['a']['status'] == 'not_configured'
    status = dp5.auto_score(tmp_path, tmp_path, ['a'], independent_assignments=False)
    assert status['a']['status'] == 'ineligible' and 'SELF-02' in status['a']['reason']


def test_frozen_site_runtime_and_explicit_override(tmp_path, monkeypatch):
    import pytest

    for name in ('DP5_PYTHON', 'DP5_UPSTREAM'):
        monkeypatch.delenv(name, raising=False)
    assert dp5._runtime_paths(tmp_path) == (None, None)
    site = tmp_path/'dp5_runtime.json'
    site.write_text(json.dumps({'python': 'relative', 'upstream': 'relative'}))
    with pytest.raises(ValueError, match='绝对路径'):
        dp5._runtime_paths(tmp_path)
    python, upstream = str(tmp_path/'python'), str(tmp_path/'upstream')
    site.write_text(json.dumps({'python': python, 'upstream': upstream}))
    assert dp5._runtime_paths(tmp_path) == (python, upstream)
    monkeypatch.setenv('DP5_PYTHON', 'override')
    assert dp5._runtime_paths(tmp_path) == ('override', None)
    monkeypatch.setenv('DP5_UPSTREAM', 'override-resources')
    assert dp5._runtime_paths(tmp_path) == ('override', 'override-resources')


def test_dp5_preset_and_cache_are_independent():
    import pytest
    from nmrflow import calculation_config
    from protocol_options import task_selection
    from web_studio import _modules, _cluster_commands

    full = task_selection('full_nmr')
    off = task_selection('full_nmr', modules={'dp5': False})
    assert full['modules']['dp5'] and not full['modules']['ecd']
    assert not off['modules']['dp5']
    assert not task_selection('standard_nmr')['modules']['dp5']
    assert not task_selection('ann_check')['modules']['dp5']
    single = task_selection('dp5_check')
    assert single['methods'] == ['02'] and single['modules']['dp5'] and not single['modules']['ann_pra']
    assert calculation_config(full) == calculation_config(off)
    with pytest.raises(ValueError, match='DP5 需要核磁底座和方法 02'):
        _modules({'nmr_methods': ['01'], 'modules': {'dp5': True}})
    assert 'DP5_PYTHON' not in _cluster_commands('export', assigned=False, unassigned=False, dp5=False)


def test_missing_input_status_page_escapes_reason(tmp_path, monkeypatch):
    import configparser
    import project_console as pc

    settings = configparser.ConfigParser()
    settings.read_dict({'对比': {'experiment': 'experiment.csv', 'assignments': 'assignments.csv'}})
    monkeypatch.setattr(pc, 'queue_guard', lambda path: None)
    monkeypatch.setattr(pc, 'sync', lambda path: (tmp_path/'job.json', {'modules': {'dp5': True}}, settings))
    monkeypatch.setattr(pc, 'collect', lambda *args: None)
    monkeypatch.setattr(pc, 'export_unpaired_report', lambda *args: {'status': 'prediction'})
    pc.compare(tmp_path)
    pages = tmp_path/'最终结果'
    first, = pages.glob('DP5_输入待补_*.html')
    assert '未找到实验核磁位移表' in first.read_text(encoding='utf-8')
    (tmp_path/'experiment.csv').touch()
    settings['对比']['assignments'] = '<missing>.csv'
    import pytest
    from experiment_batch import MissingAssignments
    with pytest.raises(MissingAssignments):
        pc.compare(tmp_path)
    second, = set(pages.glob('DP5_输入待补_*.html')) - {first}
    assert '缺少原子归属表' in second.read_text(encoding='utf-8')
    assert '&lt;missing&gt;.csv' in second.read_text(encoding='utf-8')


def test_compare_dp5_switch_uses_existing_method_02(tmp_path, monkeypatch):
    import pytest
    import project_console as pc

    cfg = {'methods': ['01'], 'modules': {'dp5': False}}
    monkeypatch.setattr(pc, 'queue_guard', lambda path: None)
    monkeypatch.setattr(pc, 'sync', lambda path: (tmp_path/'job.json', cfg, None))
    monkeypatch.setattr(pc, 'compare_ready', lambda path, config, ini, **kw: config['modules']['dp5'])
    with pytest.raises(ValueError, match='--append-methods 02'):
        pc.compare(tmp_path, dp5=True)
    cfg['methods'].append('02')
    assert pc.compare(tmp_path, dp5=True)


def test_compare_without_experiment_preserves_temporary_dp5_override(tmp_path, monkeypatch):
    import configparser
    import project_console as pc

    settings = configparser.ConfigParser()
    settings.read_dict({'对比': {'experiment': 'experiment.csv', 'assignments': 'assignments.csv'}})
    cfg = {'methods': ['02'], 'modules': {'dp5': False}, 'auto_assign_unassigned': True}
    monkeypatch.setattr(pc, 'queue_guard', lambda path: None)
    monkeypatch.setattr(pc, 'sync', lambda path: (tmp_path/'job.json', cfg, settings))
    monkeypatch.setattr(pc, 'collect', lambda *args: None)
    monkeypatch.setattr(pc, 'export_unpaired_report', lambda project, ready, waiting: ready['modules']['dp5'])
    assert pc.compare(tmp_path, dp5=True)
    assert not pc.compare(tmp_path, dp5=False)
