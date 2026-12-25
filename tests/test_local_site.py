"""init-local generates a reviewable, conservative candidate, not a job."""
import json
from pathlib import Path

import pytest

import cluster_config
import local_site


def test_init_local_uses_effective_budget_and_will_not_replace_without_force(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(local_site.sys, 'platform', 'linux')
    monkeypatch.setattr(local_site.shutil, 'which', lambda name: str(tmp_path/'bin'/name) if name == 'g16' else None)
    monkeypatch.setattr(local_site, 'available_cpu_count', lambda: 8)
    monkeypatch.setattr(local_site, 'available_memory_bytes', lambda: 12*local_site.GIB)
    monkeypatch.setattr(cluster_config, 'ROOT', tmp_path)
    output = tmp_path/'config'/'candidate.json'
    assert cluster_config.main(['init-local', '--output', str(output)]) == 0
    first = output.read_bytes()
    site = json.loads(first)
    assert site['scheduler']['type'] == 'local' and site['scheduler']['max_concurrent_batches'] == 1
    assert site['software']['openmpi'] == 'auto' and Path(site['software']['g16']).is_absolute()
    assert site['modules'] == [] and site['defaults']['memory_gb'] == 9
    assert site['defaults']['cores'] == 6
    assert site['defaults']['orca_maxcore_mb'] * 6 < 9*1024*0.85
    assert '尚未探测到' in capsys.readouterr().out
    with pytest.raises(ValueError, match='已存在'):
        cluster_config.main(['init-local', '--output', str(output)])
    assert output.read_bytes() == first
    monkeypatch.setattr(local_site, 'available_cpu_count', lambda: 2)
    assert cluster_config.main(['init-local', '--output', str(output), '--force']) == 0
    assert json.loads(output.read_bytes())['defaults']['cores'] == 1
    assert cluster_config.load_site(output)['scheduler']['type'] == 'local'


def test_init_local_never_uses_non_linux_resources(tmp_path, monkeypatch):
    monkeypatch.setattr(local_site.sys, 'platform', 'win32')
    output = tmp_path/'cluster.json'
    with pytest.raises(ValueError, match='仅在目标 Linux'):
        local_site.write_local_site(tmp_path, output)
    assert not output.exists()


def test_init_local_preserves_virtualenv_interpreter_path(tmp_path, monkeypatch):
    system = tmp_path/'system-python'
    system.touch()
    venv = tmp_path/'venv'/'bin'/'python'
    venv.parent.mkdir(parents=True)
    try:
        venv.symlink_to(system)
    except (OSError, NotImplementedError):
        pytest.skip('host cannot create a symlink')
    monkeypatch.setattr(local_site.sys, 'executable', str(venv))
    site, _ = local_site.local_site(tmp_path)
    assert Path(site['python']) == venv
    assert Path(site['python']).resolve() == system.resolve()
