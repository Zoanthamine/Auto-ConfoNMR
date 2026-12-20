"""Run native Linux project entry points with a deliberately stubbed chemistry CLI."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import pytest

from runtime_resources import available_memory_bytes, GIB
from scheduler_local import LocalBackend


ROOT = Path(__file__).resolve().parents[1]


def _call(argv, cwd, env, *, timeout=30, codes=(0,)):
    result = subprocess.run([str(part) for part in argv], cwd=cwd, env=env, timeout=timeout,
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode in codes, result.stdout+result.stderr
    return result.stdout


def test_public_local_cli_from_init_to_status(tmp_path):
    if sys.platform != 'linux' or not Path('/proc/self/stat').is_file():
        pytest.skip('Native Linux public CLI smoke requires Linux /proc')
    if any(shutil.which(name) is None for name in ('bash', 'env', 'flock', 'setsid', 'nohup', 'true')):
        pytest.skip('Native Linux smoke requires Bash, env, flock, setsid, nohup and true')
    available = available_memory_bytes(env={})
    if available is None or available < (GIB+128*1024**2):
        pytest.skip('Native Linux smoke needs at least 1 GiB effective memory plus runner headroom')
    template = tmp_path/'template'
    shutil.copytree(ROOT, template, ignore=shutil.ignore_patterns(
        '.git', '.venv', '.pytest_cache', '__pycache__', 'confonmr-resources', 'upstream',
        'owner_only', '_preview_*', 'legacy_original', 'cluster.json', 'dp5_runtime.json',
        'cluster_runtime.sh', '.site-resources', '.history', 'submissions.tsv', '.local_jobs',
        '.submission_uncertain.json', 'tests'))
    bundle = tmp_path/'smoke-resources'
    bundle.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(('CONFONMR_', 'PBS_', 'SLURM_'))}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', MPLCONFIGDIR=str(tmp_path/'mpl-cache'))
    python = sys.executable
    _call([python, 'cluster_config.py', 'init-local'], template, env)
    config = template/'config'/'cluster.json'
    site = json.loads(config.read_text(encoding='utf-8'))
    executable = str(Path(shutil.which('true')).resolve())
    shutil.copy2(executable, bundle/'isostat')
    mpi = tmp_path/'fake-mpi'
    (mpi/'bin').mkdir(parents=True)
    shutil.copy2(executable, mpi/'bin'/'mpirun')
    site.update(projects_root=str(tmp_path/'projects'), scratch_root=str(tmp_path/'scratch'),
                resource_bundle=str(bundle), gaussian_profile='', path_prepend=[], ld_library_path_prepend=[],
                defaults={'cores': 1, 'memory_gb': 1, 'orca_maxcore_mb': 250, 'mem_safety_margin_gb': 0})
    site['software'] = dict.fromkeys(site['software'], executable)
    site['software']['openmpi'] = str(mpi)
    config.write_text(json.dumps(site), encoding='utf-8')
    report = json.loads(_call([python, 'cluster_config.py', 'doctor', '--json'], template, env,
                               timeout=120, codes=(1,)))  # Missing licensed Gaussian/workbooks is deliberate.
    assert report['scheduler'] == 'local' and report['checks']['runtime']['status'] == 'pass'
    assert report['checks']['resources']['status'] == 'fail' and str(tmp_path) not in json.dumps(report)

    xyz = tmp_path/'water.xyz'
    xyz.write_text('3\nsmoke fixture\nO 0 0 0\nH 0.96 0 0\nH -0.24 0.93 0\n', encoding='utf-8')
    for mode in ('background', 'foreground'):
        project = tmp_path/'projects'/mode
        _call(['bash', '00_new_project.sh', project, '--inputs', xyz, '--base', 'conformers',
               '--conformer-weight', 'gfn2_energy', '--no-openconf'], template, env)
        frozen = project/'workflow'/'nmrflow.py'
        source = frozen.read_text(encoding='utf-8')
        # Keep the real module for project_console imports and locking. Replace
        # only entry-point execution in this disposable fixture, never in source.
        guard = "if __name__ == '__main__':"
        assert source.count(guard) == 1
        stub = '''if __name__ == '__main__':
    if sys.argv[1] == 'run':
        assert os.environ['CONFONMR_SCHEDULER'] == 'local'
        Path('smoke-worker.log').write_text(os.environ['CONFONMR_JOB_ID'], encoding='ascii')
        print('fixture worker executed', flush=True)
    sys.exit(0)

'''
        frozen.write_text(source.replace(guard, stub+guard), encoding='utf-8')
        args = ['bash', '01_submit.sh'] + (['--foreground'] if mode == 'foreground' else [])
        out = _call(args, project, env)
        match = re.search(r'^Submitted (local_\d+_\d{14})\.$', out, re.M)
        assert match, out
        job = match[1]
        deadline = time.monotonic()+15
        local = LocalBackend()
        meta = {'project': project}
        try:
            while local.job_state(job, meta) != 'finished' and time.monotonic() < deadline:
                time.sleep(0.1)
            assert local.job_state(job, meta) == 'finished'
            assert (project/'smoke-worker.log').read_text(encoding='ascii') == job
            assert (project/'.local_jobs'/f'{job}.exit').read_text(encoding='ascii').strip() == '0'
            assert job in (project/'workflow'/'submissions.tsv').read_text(encoding='utf-8')
            assert not (project/'workflow'/'.submission_uncertain.json').exists()
            _call(['bash', '02_status.sh'], project, env)
            view = (project/'实时进度.html').read_text(encoding='utf-8')
            assert job in view and 'finished' in view
        finally:
            if local.job_state(job, meta) in ('queued', 'running'):
                local.cancel_job(job, meta)
