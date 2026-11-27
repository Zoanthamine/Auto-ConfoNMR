"""CREST 2/3 mdopt compatibility; no real chemistry programs are launched."""
import json
from pathlib import Path
import subprocess

import pytest

import nmrflow
import sampling
from tests.test_crest_input_path import _cfg

GEOM = [['C', 0.0, 0.0, 0.0], ['O', 1.2, 0.0, 0.0],
        ['H', -0.5, 0.9, 0.0], ['H', 0.0, -0.9, 0.0]]


def setup_refinement(tmp_path, monkeypatch, output=None, marker='CREST terminated normally.', fail_exit=False):
    work = tmp_path / 'sampling'
    work.mkdir()
    source = tmp_path / 'source.pdb'
    source.write_text('REMARK test source\n')
    trajectory = work / 'trajectory.xyz'
    trajectory.write_text(sampling.xyz_text(GEOM, 'frame'))
    calls = []

    def fake_command(argv, cwd, log, env=None, stdin=None):
        cwd = Path(cwd)
        calls.append([str(a) for a in argv])
        if argv[0] == '/opt/crest':
            if fail_exit:
                raise subprocess.CalledProcessError(1, argv)
            Path(log).write_text(marker + '\n')
            if output is not None:
                (cwd / 'crest_ensemble.xyz').write_text(output)
        else:
            (cwd / 'cluster.xyz').write_bytes((cwd / 'stereo_checked.xyz').read_bytes())
            Path(log).write_text('isostat completed\n')

    monkeypatch.setattr(sampling, 'command', fake_command)
    return work, source, trajectory, calls


def refine(work, source, trajectory):
    return sampling.refine_trajectory(source, _cfg(), work, GEOM, [], ['md01'], [], [], trajectory)


@pytest.mark.parametrize('marker', ['CREST terminated normally.', 'normal termination of CREST'])
def test_both_versions_and_gfn_stages_accept_hartree_ensemble(tmp_path, monkeypatch, marker):
    output = sampling.xyz_text(GEOM, '-5.0D+01') + sampling.xyz_text(GEOM, '-49.99')
    work, source, trajectory, calls = setup_refinement(tmp_path, monkeypatch, output, marker)
    result = refine(work, source, trajectory)
    assert len(nmrflow.xyz_read(result)) == 2
    assert len(calls) == 4
    for gfn in (1, 2):
        stage = work / ('gfn' + str(gfn))
        record = json.loads((stage / 'crest_validation.json').read_text())
        assert record['accepted_blocks'] == 2
        assert record['rejected'] == []
        assert (stage / 'crest_ensemble.xyz').read_text() == output
    assert '-alpb' not in ' '.join(sum(calls, [])), 'Migration must not change scientific protocol'


def test_failed_placeholder_is_removed_before_isostat(tmp_path, monkeypatch):
    output = sampling.xyz_text(GEOM, '-50.0') + sampling.xyz_text(GEOM, '+1.0000000000')
    work, source, trajectory, calls = setup_refinement(tmp_path, monkeypatch, output)
    refine(work, source, trajectory)
    for gfn in (1, 2):
        stage = work / ('gfn' + str(gfn))
        assert len(nmrflow.xyz_read(stage / 'stereo_checked.xyz')) == 1
        assert (stage / 'crest_ensemble.xyz').read_text() == output
        rejected = json.loads((stage / 'crest_validation.json').read_text())['rejected']
        assert rejected[0]['block'] == 2
        assert rejected[0]['reason'] == 'CREST failed-optimization placeholder (1.0 Eh)'
    assert len(calls) == 4


def test_all_failed_stops_without_success_receipt(tmp_path, monkeypatch):
    work, source, trajectory, calls = setup_refinement(tmp_path, monkeypatch, sampling.xyz_text(GEOM, '1.0'))
    with pytest.raises(ValueError, match='No successfully optimized CREST conformers'):
        refine(work, source, trajectory)
    assert len(calls) == 1
    assert not (work / 'receipt.json').exists()
    assert not (work / 'gfn2').exists()
    record = json.loads((work / 'gfn1/crest_validation.json').read_text())
    assert record['accepted_blocks'] == 0


@pytest.mark.parametrize('comment', ['frame', 'NaN', 'inf', '-50 kcal/mol'])
def test_unknown_or_nonfinite_energy_is_not_forwarded(tmp_path, monkeypatch, comment):
    work, source, trajectory, calls = setup_refinement(tmp_path, monkeypatch, sampling.xyz_text(GEOM, comment))
    with pytest.raises(ValueError):
        refine(work, source, trajectory)
    assert len(calls) == 1
    assert not (work / 'receipt.json').exists()


@pytest.mark.parametrize('output', [None, '', '4\n-50.0\nC 0 0 0\n',
                                    '4\n-50.0\nC nan 0 0\nO 1 0 0\nH 0 1 0\nH 0 0 1\n',
                                    sampling.xyz_text([['N'] + a[1:] if i == 0 else a for i, a in enumerate(GEOM)], '-50')])
def test_missing_or_corrupt_output_stops(tmp_path, monkeypatch, output):
    work, source, trajectory, calls = setup_refinement(tmp_path, monkeypatch, output)
    with pytest.raises((ValueError, FileNotFoundError)):
        refine(work, source, trajectory)
    assert len(calls) == 1
    assert not (work / 'receipt.json').exists()


def test_missing_normal_marker_stops(tmp_path, monkeypatch):
    work, source, trajectory, calls = setup_refinement(tmp_path, monkeypatch, sampling.xyz_text(GEOM, '-50'), marker='ERROR STOP')
    with pytest.raises(ValueError, match='normal termination marker missing'):
        refine(work, source, trajectory)
    assert len(calls) == 1


def test_nonzero_exit_is_not_retried_with_old_crest(tmp_path, monkeypatch):
    work, source, trajectory, calls = setup_refinement(tmp_path, monkeypatch, fail_exit=True)
    with pytest.raises(subprocess.CalledProcessError):
        refine(work, source, trajectory)
    assert len(calls) == 1
    assert not (work / 'receipt.json').exists()


def test_generic_xyz_and_energy_parser_keep_previous_contract(tmp_path):
    source = tmp_path / 'structure.xyz'
    source.write_text(sampling.xyz_text(GEOM, 'frame'))
    assert nmrflow.xyz_read(source)[0][0] == 'frame'
    assert nmrflow.ensemble_energy('+1.0') == 1.0
    assert nmrflow.ensemble_energy('Energy = -50.0 a.u. #Cluster: 1') == -50.0
