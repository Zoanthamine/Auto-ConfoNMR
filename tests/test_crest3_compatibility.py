"""CREST 2/3 iMTD-GC and mdopt compatibility; no real chemistry programs are launched."""
import json
from pathlib import Path
import subprocess

import pytest

import nmrflow
import sampling
from tests.test_crest_input_path import _cfg

GEOM = [['C', 0.0, 0.0, 0.0], ['O', 1.2, 0.0, 0.0],
        ['H', -0.5, 0.9, 0.0], ['H', 0.0, -0.9, 0.0]]


def setup_sampling(tmp_path, monkeypatch, output=None, marker='CREST terminated normally.', fail_exit=False, solvation='none'):
    work = tmp_path / 'sampling'
    source = tmp_path / 'source.mol2'
    source.write_text('REMARK test source\n', encoding='utf-8')
    calls = []

    def fake_command(argv, cwd, log, env=None, stdin=None):
        argv = [str(a) for a in argv]
        cwd = Path(cwd)
        calls.append(argv)
        if argv[0] == '/opt/obabel':
            Path(log).write_text('1 molecule converted\n', encoding='utf-8')
            if str(argv[-1]).endswith('input.xyz'):
                (cwd / 'input.xyz').write_text(sampling.xyz_text(GEOM, 'start'), encoding='utf-8')
            else:
                (cwd / 'molecule.mol2').write_text('mock', encoding='utf-8')
        elif argv[0] == '/opt/crest':
            if fail_exit:
                raise subprocess.CalledProcessError(1, argv)
            Path(log).write_text(marker + '\n', encoding='utf-8')
            if output is not None:
                out_name = 'crest_ensemble.xyz' if '-mdopt' in argv else 'crest_conformers.xyz'
                (cwd / out_name).write_text(output, encoding='utf-8')
        else:
            (cwd / 'cluster.xyz').write_bytes((cwd / 'stereo_checked.xyz').read_bytes())
            Path(log).write_text('isostat completed\n', encoding='utf-8')

    monkeypatch.setattr(sampling, 'command', fake_command)
    cfg = _cfg()
    cfg['sampling_solvation'] = solvation
    return work, source, cfg, calls


@pytest.mark.parametrize('marker', ['CREST terminated normally.', 'normal termination of CREST'])
def test_both_versions_and_crest_stages_accept_hartree_ensemble(tmp_path, monkeypatch, marker):
    output = sampling.xyz_text(GEOM, '-5.0D+01') + sampling.xyz_text(GEOM, '-49.99')
    work, source, cfg, calls = setup_sampling(tmp_path, monkeypatch, output, marker, solvation='none')
    result = sampling.sample(source, cfg, work)
    assert len(nmrflow.xyz_read(result)) == 2
    crest_calls = [c for c in calls if c[0] == '/opt/crest']
    assert len(crest_calls) == 2
    for stage_name in ('crest_gff', 'gfn2_crest'):
        stage = work / stage_name
        record = json.loads((stage / 'crest_validation.json').read_text(encoding='utf-8'))
        assert record['accepted_blocks'] == 2
        assert record['rejected'] == []
    assert '--alpb' not in ' '.join(sum(calls, [])), 'sampling_solvation=none must omit --alpb'


def test_failed_placeholder_is_removed_before_isostat(tmp_path, monkeypatch):
    output = sampling.xyz_text(GEOM, '-50.0') + sampling.xyz_text(GEOM, '+1.0000000000')
    work, source, cfg, calls = setup_sampling(tmp_path, monkeypatch, output)
    sampling.sample(source, cfg, work)
    for stage_name in ('crest_gff', 'gfn2_crest'):
        stage = work / stage_name
        rejected = json.loads((stage / 'crest_validation.json').read_text(encoding='utf-8'))['rejected']
        assert rejected[0]['block'] == 2
        assert rejected[0]['reason'] == 'CREST failed-optimization placeholder (1.0 Eh)'
    assert len(nmrflow.xyz_read(work / 'gfn2' / 'stereo_checked.xyz')) == 1


def test_all_failed_stops_without_success_receipt(tmp_path, monkeypatch):
    work, source, cfg, calls = setup_sampling(tmp_path, monkeypatch, sampling.xyz_text(GEOM, '1.0'))
    with pytest.raises(ValueError, match='No successfully optimized CREST conformers'):
        sampling.sample(source, cfg, work)
    assert not (work / 'receipt.json').exists()
    assert not (work / 'gfn2').exists()
    record = json.loads((work / 'crest_gff/crest_validation.json').read_text(encoding='utf-8'))
    assert record['accepted_blocks'] == 0


@pytest.mark.parametrize('comment', ['frame', 'NaN', 'inf', '-50 kcal/mol'])
def test_unknown_or_nonfinite_energy_is_not_forwarded(tmp_path, monkeypatch, comment):
    work, source, cfg, calls = setup_sampling(tmp_path, monkeypatch, sampling.xyz_text(GEOM, comment))
    with pytest.raises(ValueError):
        sampling.sample(source, cfg, work)
    assert not (work / 'receipt.json').exists()
    assert not (work / 'gfn2').exists()


@pytest.mark.parametrize('output', [None, '', '4\n-50.0\nC 0 0 0\n',
                                    '4\n-50.0\nC nan 0 0\nO 1 0 0\nH 0 1 0\nH 0 0 1\n',
                                    sampling.xyz_text([['N'] + a[1:] if i == 0 else a for i, a in enumerate(GEOM)], '-50')])
def test_missing_or_corrupt_output_stops(tmp_path, monkeypatch, output):
    work, source, cfg, calls = setup_sampling(tmp_path, monkeypatch, output)
    with pytest.raises((ValueError, FileNotFoundError)):
        sampling.sample(source, cfg, work)
    assert not (work / 'receipt.json').exists()


def test_missing_normal_marker_stops(tmp_path, monkeypatch):
    work, source, cfg, calls = setup_sampling(tmp_path, monkeypatch, sampling.xyz_text(GEOM, '-50'), marker='ERROR STOP')
    with pytest.raises(ValueError, match='normal termination marker missing'):
        sampling.sample(source, cfg, work)
    assert not (work / 'receipt.json').exists()


def test_nonzero_exit_is_not_retried_when_fallback_disabled(tmp_path, monkeypatch):
    work, source, cfg, calls = setup_sampling(tmp_path, monkeypatch, fail_exit=True)
    with pytest.raises(subprocess.CalledProcessError):
        sampling.sample(source, cfg, work)
    crest_calls = [c for c in calls if c[0] == '/opt/crest']
    assert len(crest_calls) == 1
    assert not (work / 'receipt.json').exists()


def test_generic_xyz_and_energy_parser_keep_previous_contract(tmp_path):
    source = tmp_path / 'structure.xyz'
    source.write_text(sampling.xyz_text(GEOM, 'frame'), encoding='utf-8')
    assert nmrflow.xyz_read(source)[0][0] == 'frame'
    assert nmrflow.ensemble_energy('+1.0') == 1.0
    assert nmrflow.ensemble_energy('Energy = -50.0 a.u. #Cluster: 1') == -50.0
