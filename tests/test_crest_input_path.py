"""CREST stage-local short input names, stack hardening, and recognized thread flag.

Root cause (CREST 2/3, verified 2026-11-16): passing a long absolute XYZ path
causes CREST to report `coord file does not exist.`, and CREST ignores `-nproc N`
while honoring `-T N`. All CREST stages copy input into stage/input.xyz and set
OMP_STACKSIZE=4G.
"""
from pathlib import Path

import protocol_options
import sampling


def _cfg():
    return {
        'charge': 0,
        'multiplicity': 1,
        'cores': 16,
        'allow_local_compute': True,
        'solvent': 'chloroform',
        'sampling_solvation': 'alpb',
        'sampling_auto_fallback': False,
        'openconf': {'enabled': False, 'max_out': 50, 'random_seed': 64281, 'preset': 'ensemble'},
        'software': {'crest': '/opt/crest', 'obabel': '/opt/obabel'},
        'output_layout': None,
        'clustering': {stage: dict(values) for stage, values in protocol_options.CLUSTERS['fine'].items()},
        'clustering_profile': 'fine',
    }


def test_crest_receives_stage_local_short_name(tmp_path, monkeypatch):
    work = tmp_path / 'sampling'
    work.mkdir()
    geom = [['C', 0.0, 0.0, 0.0], ['O', 1.2, 0.0, 0.0], ['H', -0.5, 0.9, 0.0], ['H', 0.0, -0.9, 0.0]]
    trajectory = work / 'seed.xyz'
    trajectory.write_text(sampling.xyz_text(geom, 'frame'), encoding='utf-8')

    calls = []

    def fake_command(argv, cwd, log, env=None, stdin=None):
        cwd = Path(cwd)
        calls.append({'argv': [str(a) for a in argv], 'cwd': cwd.name, 'env': dict(env or {})})
        Path(log).write_text('CREST terminated normally (TEST)\n', encoding='utf-8')
        out_name = 'crest_ensemble.xyz' if '-mdopt' in argv else 'crest_conformers.xyz'
        (cwd / out_name).write_text(sampling.xyz_text(geom, '-50.0'), encoding='utf-8')

    monkeypatch.setattr(sampling, 'command', fake_command)
    cfg = _cfg()

    sampling._run_crest_imtd(work / 'crest_gff', trajectory, geom, cfg, '--gff', 6.0, quick=False)
    sampling._run_crest_mdopt(work / 'gfn2', trajectory, geom, cfg)

    assert len(calls) == 2
    imtd, mdopt = calls
    assert imtd['argv'][1] == 'input.xyz'
    assert '--gff' in imtd['argv']
    assert mdopt['argv'][1] == '-mdopt'
    assert mdopt['argv'][2] == 'input.xyz'
    for call in calls:
        argv = call['argv']
        assert len('input.xyz'.encode('utf-8')) <= 64
        assert '-nproc' not in argv
        assert argv[argv.index('-T') + 1] == '16'
        assert argv[argv.index('--alpb') + 1] == 'chcl3'
        assert call['env']['OMP_STACKSIZE'] == '4G'
        assert call['env']['OMP_NUM_THREADS'] == '16,1'
    assert (work / 'crest_gff' / 'input.xyz').is_file()
    assert (work / 'gfn2' / 'input.xyz').is_file()


def test_crest_does_not_receive_long_absolute_path(tmp_path, monkeypatch):
    work = tmp_path / 'sampling'
    work.mkdir()
    geom = [['C', 0.0, 0.0, 0.0], ['O', 1.2, 0.0, 0.0], ['H', -0.5, 0.9, 0.0], ['H', 0.0, -0.9, 0.0]]
    deep = work / ('d' * 90)
    deep.mkdir()
    trajectory = deep / 'trajectory_stereo_checked.xyz'
    trajectory.write_text(sampling.xyz_text(geom, 'frame'), encoding='utf-8')
    assert len(str(trajectory).encode('utf-8')) > 128

    seen = []

    def fake_command(argv, cwd, log, env=None, stdin=None):
        seen.append([str(a) for a in argv])
        cwd = Path(cwd)
        Path(log).write_text('CREST terminated normally (TEST)\n', encoding='utf-8')
        out_name = 'crest_ensemble.xyz' if '-mdopt' in argv else 'crest_conformers.xyz'
        (cwd / out_name).write_text(sampling.xyz_text(geom, '-50.0'), encoding='utf-8')

    monkeypatch.setattr(sampling, 'command', fake_command)
    cfg = _cfg()
    sampling._run_crest_imtd(work / 'crest_gff', trajectory, geom, cfg, '--gff', 6.0)
    sampling._run_crest_mdopt(work / 'gfn2', trajectory, geom, cfg)
    for argv in seen:
        assert all(len(a.encode('utf-8')) <= 128 or not a.endswith('.xyz') for a in argv), argv
        assert trajectory.name not in ' '.join(argv)
