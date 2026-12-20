"""Studio migration guidance reports configuration without running jobs."""

import io
import json
import subprocess
import zipfile
from urllib.request import urlopen

import pytest

import cluster_config
import web_studio


@pytest.mark.parametrize(('backend', 'expected'), [
    ('pbs', 'PBS'), ('slurm', 'Slurm'), ('local', 'Local Linux'),
    (None, '未确认'), ('<script>PRIVATE_SITE</script>', '未确认'),
])
def test_studio_home_shows_only_the_configured_site_backend(tmp_path, monkeypatch, backend, expected):
    if backend is not None:
        folder = tmp_path/'config'
        folder.mkdir()
        private_path = str(tmp_path/'PRIVATE_SITE')
        site = dict.fromkeys(('python', 'projects_root', 'scratch_root', 'resource_bundle'), private_path)
        site.update(software={name: private_path for name in ('g16', 'formchk', 'orca', 'openmpi',
                    'crest', 'shermo', 'obabel')}, modules=[], gaussian_profile='', path_prepend=[],
                    ld_library_path_prepend=[], scheduler={'type': backend})
        site['scheduler'].update({
            'pbs': dict(queue='batch', walltime='72:00:00', node_resource='nodes=1:ppn={cores}', extra_qsub_args=[]),
            'slurm': dict(partition='batch', time='72:00:00'),
        }.get(backend, {}))
        (folder/'cluster.json').write_text(json.dumps(site), encoding='utf-8')
    monkeypatch.setattr(cluster_config, 'ROOT', tmp_path)
    monkeypatch.setenv('PBS_JOBID', 'unrelated-allocation.example')

    def unexpected_process(*args, **kwargs):
        pytest.fail('Displaying site configuration must not start a command')

    monkeypatch.setattr(subprocess, 'Popen', unexpected_process)
    server, thread, url = web_studio.start_server()
    try:
        with urlopen(url, timeout=8) as response:
            page = response.read().decode('utf-8')
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)

    assert f'<strong id="siteBackend">{expected}</strong>' in page
    assert 'PRIVATE_SITE' not in page and 'unrelated-allocation.example' not in page
    assert 'PBS 作业全部完成' not in page
    assert 'cluster_config.py init-local' in page
    assert 'cluster_config.py doctor --json' in page


def test_portable_export_guides_target_site_setup_without_changing_project_entrypoints():
    candidate = web_studio.api_custom_candidate({'name': 'ethanol', 'structure': 'CCO'})['variant']
    result = web_studio.api_export_zip({'package_name': 'portable', 'candidates': [candidate]})
    with zipfile.ZipFile(io.BytesIO(result['bytes'])) as bundle:
        guide = bundle.read('portable/studio_cluster_steps.txt').decode('utf-8')
        manifest = json.loads(bundle.read('portable/studio_export.json'))
        bootstrap = bundle.read('portable/cluster_bootstrap.sh').decode('utf-8')

    for command in ('python cluster_config.py init-local', 'python cluster_config.py doctor --json',
                    'python cluster_config.py scheduler-type', 'bash 01_submit.sh --foreground'):
        assert any(line.startswith('#') and command in line for line in guide.splitlines())
    commands = [line for line in guide.splitlines() if line.startswith('bash ')]
    assert commands == [
        'bash 00_new_project.sh "$PROJECT_DIR" --from-export "$EXPORT_DIR/studio_export.json"',
        'bash 01_submit.sh',
        'bash 03_compare.sh',
    ]
    assert 'scheduler' not in manifest
    assert '00_new_project.sh' in bootstrap and 'init-local' not in bootstrap and 'doctor' not in bootstrap
