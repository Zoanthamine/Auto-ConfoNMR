"""Release archives built from a fixture Git inventory, without changing Git state."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tarfile
import zipfile

import pytest

SPEC = importlib.util.spec_from_file_location('confonmr_build_release',
                                             Path(__file__).resolve().parents[1]/'tools/build_release.py')
build_release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_release)


def test_release_filters_runtime_preserving_source_and_unix_modes(tmp_path, monkeypatch):
    root = tmp_path/'fixture'
    destination = tmp_path/'release'
    resource = 'confonmr-resources/'
    retired = {resource+name for name in (
        'sobtop', 'sobtop.ini', 'atomtype', 'mol2_xyz', 'xyz2QC', 'bonded_param.dat',
        'assign_AT.dat', 'ATOMTYPE_AMBER.DEF', 'ATOMTYPE_GFF.DEF', 'CORR_NAME_TYPE.DAT',
        'LJ_param.dat', 'bondcrit.dat', 'multiwfn/tool', 'optional/molclus/molclus',
    )}
    excluded = retired | {'resources/08_coupling_shielding.gjf', 'resources/md01.mdp', 'tests/test_fixture.py',
                          '.github/workflows/test.yml', 'tools/build_deployments.py', 'tools/build_release.py',
                          'deploy/maintainer-notes.md'}
    deploy_guides = {f'deploy/{profile}/README.md' for profile in ('pbs', 'slurm', 'local')}
    files = {name: b'fixture\n' for name in build_release.REQUIRED_FILES | excluded | deploy_guides}
    files.update({
        'VERSION': b'V4.2\n',
        'submit.sh': b'#!/usr/bin/env bash\n',
        'run_nmr.pbs': b'#PBS -S /bin/bash\n',
        'tools/helper.py': b'# executable in the index\n',
        resource+'isostat': b'\x7fELFfixture',
        resource+'bin/crest': b'\x7fELFcrest',
        resource+'share/xtb/param_gfn2-xtb.txt': b'parameters\n',
        resource+'sources/crest-v2.12-source.tar.gz': b'original archive',
    })
    checksum = resource+'SHA256SUMS.txt'
    files[checksum] = ''.join(
        hashlib.sha256(data).hexdigest()+'  '+name[len(resource):]+'\n'
        for name, data in files.items() if name.startswith(resource)
    ).encode('utf-8')
    for name, data in files.items():
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    index = ''.join('{} {} 0\t{}\0'.format(
        '100755' if name == 'tools/helper.py' else '100644', 'a'*40, name) for name in sorted(files))

    def git(args, *, cwd):
        assert cwd == str(root)
        return {('status', '--porcelain'): b'', ('rev-parse', 'HEAD'): b'fixture-commit\n',
                ('ls-files', '--stage', '-z'): index.encode('utf-8')}[tuple(args[1:])]

    monkeypatch.setattr(build_release.subprocess, 'check_output', git)
    build_release.build(root, destination)
    prefix = 'Auto_ConfoNMR_V4.2'
    with zipfile.ZipFile(destination/(prefix+'_source.zip')) as source:
        assert {name.split('/', 1)[1] for name in source.namelist()} == set(files) | {'RELEASE_MANIFEST.json'}
        assert source.read(prefix+'/'+checksum) == files[checksum]
    with zipfile.ZipFile(destination/(prefix+'_runtime.zip')) as runtime:
        members = {info.filename.split('/', 1)[1]: info for info in runtime.infolist()}
        assert not excluded & members.keys()
        assert (build_release.REQUIRED_FILES | deploy_guides) <= members.keys()
        for name in ('submit.sh', 'run_nmr.pbs', 'run_nmr.slurm', 'run_nmr.local.sh', 'run_nmr_core.sh',
                     'tools/helper.py', resource+'isostat', resource+'bin/crest'):
            assert members[name].create_system == 3 and members[name].external_attr >> 16 == 0o755
        for name in ('VERSION', 'sampling.py', resource+'sources/crest-v2.12-source.tar.gz'):
            assert members[name].create_system == 3 and members[name].external_attr >> 16 == 0o644
        manifest = json.loads(runtime.read(prefix+'/RELEASE_MANIFEST.json'))
        assert set(manifest['files_sha256']) == members.keys() - {'RELEASE_MANIFEST.json'}
        filtered_checksum = runtime.read(prefix+'/'+checksum)
        assert b'sobtop' not in filtered_checksum and b'  isostat\n' in filtered_checksum
        assert manifest['files_sha256'][checksum] == hashlib.sha256(filtered_checksum).hexdigest()
    with tarfile.open(destination/(prefix+'_linux_resources.tar.gz')) as resources:
        members = {name.split('/', 1)[1] for name in resources.getnames()}
        assert members == {name for name in files if name.startswith(resource)} - retired | {'RELEASE_MANIFEST.json'}
        assert resources.getmember(prefix+'/'+resource+'isostat').mode == 0o755
        assert resources.extractfile(prefix+'/'+checksum).read() == filtered_checksum
    assert (root/(resource+'sources/crest-v2.12-source.tar.gz')).read_bytes() == b'original archive'


def test_release_refuses_dirty_git_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(build_release.subprocess, 'check_output', lambda *args, **kw: b' M VERSION\n')
    with pytest.raises(ValueError, match='reviewed source'):
        build_release.build(tmp_path, tmp_path/'output')
    assert not (tmp_path/'output').exists()


@pytest.mark.parametrize('private', ['config/cluster.json', 'config/dp5_runtime.json',
                                     'project/.local_jobs/job.json', 'workflow/.submission_uncertain.json'])
def test_release_refuses_tracked_private_runtime_data(tmp_path, monkeypatch, private):
    (tmp_path/'VERSION').write_text('V4.6.0\n', encoding='utf-8')
    responses = {('status', '--porcelain'): b'', ('rev-parse', 'HEAD'): b'commit\n',
                 ('ls-files', '--stage', '-z'): f'100644 {"a"*40} 0\t{private}\0'.encode()}
    monkeypatch.setattr(build_release.subprocess, 'check_output', lambda argv, **kw: responses[tuple(argv[1:])])
    with pytest.raises(ValueError, match='private site/runtime'):
        build_release.build(tmp_path, tmp_path/'output')
    assert not (tmp_path/'output').exists()


def test_resource_readme_matches_release_checksum_and_source_inventory():
    resources = Path(__file__).resolve().parents[1]/'confonmr-resources'
    readme = (resources/'README.md').read_bytes()
    sha256 = hashlib.sha256(readme).hexdigest()
    checksums = (resources/'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines()
    assert f'{sha256}  README.md' in checksums
    inventory = json.loads((resources/'SOURCES.json').read_text(encoding='utf-8'))
    assert {'file': 'README.md', 'bytes': len(readme), 'sha256': sha256} in inventory['files']
