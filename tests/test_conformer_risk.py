import json
from pathlib import Path

import pytest

import diagnostic_report
import nmrflow as nf
import project_console as pc
import protocol_options as po


@pytest.fixture
def config():
    cfg = json.loads((nf.ROOT/'job.example.json').read_text(encoding='utf-8'))
    return dict(cfg, candidates=[{'id': 'A', 'input': 'A.sdf'}], solvent='acetone-d6',
                opt_engine='orca_b97_3c', opt_solvation='none', budget_profile='rigid', max_conformers=15)


def write_mol(directory, smiles):
    Chem = pytest.importorskip('rdkit.Chem')
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    (directory/'A.sdf').write_text(Chem.MolToMolBlock(mol)+'$$$$\n', encoding='utf-8')


@pytest.mark.parametrize('solvent', ['acetone-d6', 'dmso-d6', 'cd3od', 'd2o', 'c5d5n', 'cd3cn', 'dmf'])
def test_flexible_oh_nh_risk_in_polar_solvents(config, tmp_path, solvent):
    write_mol(tmp_path, 'OCCCN')
    cfg = dict(config, solvent=solvent)
    warning, = po.conformer_risk_warnings(cfg, tmp_path)
    assert all(key in warning for key in ('候选 A', '分子内氢键', 'max_conformers=15',
                                          'opt_solvation=cpcm', '多氢键分层选帧'))
    assert cfg == dict(config, solvent=solvent)


def test_risk_boundaries(config, tmp_path):
    write_mol(tmp_path, 'NCCC')  # An NH2 group supplies one donor site.
    assert not po.conformer_risk_warnings(config, tmp_path)
    write_mol(tmp_path, 'OC1CCC(O)CC1')  # No rotatable heavy-atom bonds.
    assert not po.conformer_risk_warnings(config, tmp_path)
    cfg = dict(config, budget_profile='flexible')
    assert po.conformer_risk_warnings(cfg, tmp_path)
    assert not po.conformer_risk_warnings(dict(cfg, solvent='benzene'), tmp_path)
    for cap in (0, 25):
        assert not po.conformer_risk_warnings(dict(cfg, opt_solvation='cpcm', max_conformers=cap), tmp_path)
    cap_only, = po.conformer_risk_warnings(dict(cfg, opt_solvation='cpcm'), tmp_path)
    assert '截断' in cap_only and '塌缩' not in cap_only
    gas_only, = po.conformer_risk_warnings(dict(cfg, max_conformers=0), tmp_path)
    assert '塌缩' in gas_only and '截断' not in gas_only


def test_console_config_and_diagnostic_report(config, tmp_path, capsys):
    write_mol(tmp_path, 'OCCCO')
    config.update(solvent='acetone', output='raw')
    po.apply_choices(config)
    nf.save(tmp_path/'job.json', config)
    ini = tmp_path/'project.ini'
    ini.write_text(pc.settings_text(config), encoding='utf-8')
    _, cfg, _ = pc.sync(tmp_path)
    warning, = po.conformer_risk_warnings(cfg, tmp_path)
    assert warning in capsys.readouterr().out
    assert warning in (tmp_path/'计算方案.md').read_text(encoding='utf-8')

    ini.write_text(ini.read_text(encoding='utf-8').replace('opt_solvation = none', 'opt_solvation = cpcm'),
                   encoding='utf-8')
    _, cfg, _ = pc.sync(tmp_path)
    assert cfg['opt_solvation'] == 'cpcm'
    for stage in ('优化', '频率'):
        assert 'CPCM(acetone)' in (tmp_path/'参数预览'/f'ORCA_{stage}_模板_含坐标占位符.inp').read_text(encoding='utf-8')
    assert 'Shermo thermal corrections from CPCM acetone frequencies' in ' '.join(cfg['postprocessing'][0]['differences'])
    nf.save(tmp_path/'comparison_status.json', {'conformer_risk_warnings': [warning]})
    assert diagnostic_report.collect(tmp_path)['warnings'] == [warning]


def test_b97_cpcm_frequency_log_and_sp_energy_reach_shermo(config, tmp_path, monkeypatch):
    cfg = dict(config, opt_solvation='cpcm')
    for template, stage in (('03_orca_opt_tem1.inp', 'Opt'), ('03_orca_opt_tem2.inp', 'Opt'),
                            ('04_orca_freq_tem.inp', 'Freq')):
        source = (nf.ROOT/'resources'/template).read_text(encoding='utf-8')
        stale = tmp_path/template
        route, body = source.split('\n', 1)
        stale.write_text(route+' CPCM(water)\n'+body, encoding='utf-8')
        text = nf.orca_opt_freq_input(stale, cfg)
        assert text.startswith(f'! B97-3c {stage}')
        assert text.count('CPCM(') == 1 and 'CPCM(acetone)' in text
    freq = tmp_path/'freq.log'
    freq.write_text('ORCA CPCM(acetone) frequency result\n', encoding='utf-8')

    def fake_shermo(argv, directory, log):
        assert argv == [cfg['software']['shermo'], str(freq), '-E', '-40.5']
        assert (directory/'settings.ini').is_file()
        Path(log).write_text('Sum of electronic energy and thermal correction to G: -40.48\n', encoding='utf-8')

    monkeypatch.setattr(nf, 'command', fake_shermo)
    row, = nf.populations([{'id': 'c0001', 'frequency': str(freq), 'sp_energy': -40.5}], cfg, tmp_path/'shermo')
    assert row['gibbs_hartree'] == -40.48 and row['weight'] == 1
