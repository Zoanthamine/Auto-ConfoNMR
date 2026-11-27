"""V2.2.1: stage-local CREST input names and recognized thread flag.

Root cause (CREST 2.12, verified 2026-11-16): crossing -mdopt with a long
absolute trajectory path makes the program report `coord file does not exist.`
even though the file exists. Measured: argument 127/128 UTF-8 bytes readable,
129/132 bytes fail; short non-ASCII paths are readable, so the limit is on the
argument length, not on the language. The installed CREST also ignores
`-nproc N` (dry-run still reports 4 threads) while `-T N` is honored.
"""
from pathlib import Path
import subprocess

import protocol_options
import sampling


def _fake_gaussian(monkeypatch):
    def fake_quantum(template, geom, cfg, directory, stage):
        directory.mkdir(parents=True, exist_ok=True)
        return {'geometry': geom, 'energy': -1.0, 'frequencies': [100.0] * (3 * len(geom) - 6), 'shielding': {}}

    monkeypatch.setattr(sampling.nf if hasattr(sampling, 'nf') else __import__('nmrflow'), 'quantum', fake_quantum)


def _cfg():
    return {'charge': 0, 'multiplicity': 1, 'cores': 16, 'allow_local_compute': True,
            'software': {'crest': '/opt/crest'}, 'output_layout': None,
            'clustering': {stage: dict(values) for stage, values in protocol_options.CLUSTERS['fine'].items()},
            'clustering_profile': 'fine', 'md_seeds': ['md01', 'md02', 'md03']}


def test_crest_receives_stage_local_short_name(tmp_path, monkeypatch):
    work = tmp_path / 'sampling'
    work.mkdir()
    source = tmp_path / 'x.pdb'
    source.write_text('REMARK test source\n')
    geom = [['C', 0.0, 0.0, 0.0], ['O', 1.2, 0.0, 0.0], ['H', -0.5, 0.9, 0.0], ['H', 0.0, -0.9, 0.0]]
    trajectory = work / 'trajectory_stereo_checked.xyz'
    trajectory.write_text(sampling.xyz_text(geom, 'frame'))

    calls = []

    def fake_command(argv, cwd, log, env=None, stdin=None):
        cwd = Path(cwd)
        calls.append({'argv': [str(a) for a in argv], 'cwd': cwd.name})
        Path(log).write_text('CREST terminated normally (TEST)\n')
        (cwd / 'crest_ensemble.xyz').write_text(sampling.xyz_text(geom, '-50.0'))
        (cwd / 'stereo_checked.xyz').write_text(sampling.xyz_text(geom, '-50.0'))
        (cwd / 'cluster.xyz').write_text(sampling.xyz_text(geom, '-50.0'))

    monkeypatch.setattr(sampling, 'command', fake_command)
    cfg = _cfg()

    sampling.refine_trajectory(source, cfg, work, geom, [], ['md01', 'md02', 'md03'], [], [], trajectory)

    crest_calls = [c for c in calls if c['argv'][0] == '/opt/crest']
    assert len(crest_calls) == 2, crest_calls
    for call in crest_calls:
        argv = call['argv']
        assert argv[1] == '-mdopt'
        assert argv[2] == 'input.xyz', 'CREST must receive the stage-local short name'
        assert len(argv[2].encode('utf-8')) <= 64
        assert '-nproc' not in argv
        assert argv[argv.index('-T') + 1] == '16'
        assert call['cwd'] in ('gfn1', 'gfn2')
    for stage in ('gfn1', 'gfn2'):
        assert (work / stage / 'input.xyz').is_file()


def test_crest_does_not_receive_long_absolute_path(tmp_path, monkeypatch):
    work = tmp_path / 'sampling'
    work.mkdir()
    source = tmp_path / 'x.pdb'
    source.write_text('REMARK test source\n')
    geom = [['C', 0.0, 0.0, 0.0], ['O', 1.2, 0.0, 0.0], ['H', -0.5, 0.9, 0.0], ['H', 0.0, -0.9, 0.0]]
    deep = work / ('d' * 90)
    deep.mkdir()
    trajectory = deep / 'trajectory_stereo_checked.xyz'
    trajectory.write_text(sampling.xyz_text(geom, 'frame'))
    assert len(str(trajectory).encode('utf-8')) > 128

    seen = []

    def fake_command(argv, cwd, log, env=None, stdin=None):
        seen.append([str(a) for a in argv])
        cwd = Path(cwd)
        Path(log).write_text('CREST terminated normally (TEST)\n')
        for name in ('crest_ensemble.xyz', 'stereo_checked.xyz', 'cluster.xyz'):
            (cwd / name).write_text(sampling.xyz_text(geom, '-50.0'))

    monkeypatch.setattr(sampling, 'command', fake_command)
    cfg = _cfg()
    sampling.refine_trajectory(source, cfg, work, geom, [], ['md01', 'md02', 'md03'], [], [], trajectory)
    for argv in seen:
        assert all(len(a.encode('utf-8')) <= 128 or not a.endswith('.xyz') for a in argv), argv
        assert trajectory.name not in ' '.join(argv[1:3]) or False
