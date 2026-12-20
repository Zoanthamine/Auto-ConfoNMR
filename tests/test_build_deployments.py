"""Deployment editions derive from a base ZIP and a separate Git snapshot."""
import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile

import pytest


SPEC = importlib.util.spec_from_file_location('confonmr_build_deployments',
                                              Path(__file__).resolve().parents[1]/'tools/build_deployments.py')
build_deployments = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_deployments)

VERSION = 'V4.6.0'
PREFIX = 'Auto_ConfoNMR_'+VERSION+'/'
BASE_COMMIT = '1'*40
DEPLOYMENT_COMMIT = '2'*40
STATUS = ('status', '--porcelain', '--untracked-files=all', '--ignore-submodules=none')


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _base_zip(path, extra=None):
    files = {'VERSION': b'V4.6.0\n', 'README.md': b'base readme\n',
             'run_nmr_core.sh': b'#!/bin/bash\n', 'docs/MIGRATION.md': b'migration\n'}
    files.update({template: profile.encode('ascii') for profile, template in build_deployments.PROFILES.items()})
    files.update(extra or {})
    manifest = json.dumps({'version': VERSION, 'source_commit': BASE_COMMIT,
                           'files_sha256': {name: _digest(data) for name, data in files.items()}}).encode('utf-8')
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in {**files, 'RELEASE_MANIFEST.json': manifest}.items():
            info = zipfile.ZipInfo(PREFIX+name)
            info.create_system = 3
            info.external_attr = (0o755 if name == 'run_nmr_core.sh' else 0o644) << 16
            archive.writestr(info, data)
    return manifest, files


def _git_fixture(tmp_path, monkeypatch, *, status=b''):
    root = tmp_path/'repo'
    root.mkdir()
    (root/'README.md').write_text('unused working-tree bytes', encoding='utf-8')
    files = {'VERSION': b'V4.6.0\n', 'README.md': b'committed deployment readme\n'}
    files.update({f'deploy/{profile}/README.md':
                  f'{profile}: [guide](../../docs/MIGRATION.md) and [template](../../{template})\n'.encode('utf-8')
                  for profile, template in build_deployments.PROFILES.items()})
    calls = []

    def git(argv, *, cwd):
        assert cwd == str(root) and argv[0] == 'git'
        args = tuple(argv[1:])
        calls.append(args)
        if args == STATUS:
            return status
        if args == ('rev-parse', 'HEAD'):
            return DEPLOYMENT_COMMIT.encode('ascii')+b'\n'
        operation, qualified = args
        commit, name = qualified.split(':', 1)
        assert operation == 'show' and commit == DEPLOYMENT_COMMIT
        return files[name]

    monkeypatch.setattr(build_deployments.subprocess, 'check_output', git)
    return root, files, calls


@pytest.mark.parametrize('status', [b' M README.md\n', b'M  README.md\n', b'?? deploy/pbs/README.md\n'])
def test_deployments_require_clean_checkout(tmp_path, monkeypatch, status):
    root, _, calls = _git_fixture(tmp_path, monkeypatch, status=status)
    out = tmp_path/'out'
    with pytest.raises(ValueError, match='clean Git checkout'):
        build_deployments.build(tmp_path/'unused.zip', out, root=root)
    assert calls == [STATUS]
    assert not out.exists()


def test_deployments_identify_both_sources_and_preserve_runtime(tmp_path, monkeypatch):
    root, committed, _ = _git_fixture(tmp_path, monkeypatch)
    base = tmp_path/'runtime.zip'
    original_manifest, original = _base_zip(base)
    base_bytes = base.read_bytes()
    out = tmp_path/'out'
    build_deployments.build(base, out, root=root)
    checksums = []
    for profile, template in build_deployments.PROFILES.items():
        output = out/f'Auto_ConfoNMR_{VERSION}_deploy_{profile}.zip'
        checksums.append(f'{_digest(output.read_bytes())}  {output.name}')
        with zipfile.ZipFile(output) as archive:
            assert archive.read(PREFIX+'BASE_RUNTIME_MANIFEST.json') == original_manifest
            manifest = json.loads(archive.read(PREFIX+'RELEASE_MANIFEST.json'))
            assert manifest['base_runtime_commit'] == BASE_COMMIT
            assert manifest['deployment_commit'] == DEPLOYMENT_COMMIT
            assert 'source_commit' not in manifest
            assert manifest['deployment_profile'] == profile
            hashes = manifest['files_sha256']
            assert set(archive.namelist()) == {PREFIX+name for name in hashes.keys() | {'RELEASE_MANIFEST.json'}}
            assert all(_digest(archive.read(PREFIX+name)) == sha for name, sha in hashes.items())
            assert hashes['README.md'] != json.loads(original_manifest)['files_sha256']['README.md']
            assert archive.read(PREFIX+'README.md') == committed['README.md']
            assert archive.read(PREFIX+'config/deployment.example.json') == original[template]
            for source_profile in build_deployments.PROFILES:
                guide = f'deploy/{source_profile}/README.md'
                assert archive.read(PREFIX+guide) == committed[guide]
            guide = archive.read(PREFIX+'DEPLOYMENT.md')
            assert b'](docs/MIGRATION.md)' in guide and b']('+template.encode('ascii')+b')' in guide
            assert b'../../' not in guide
            script = archive.getinfo(PREFIX+'run_nmr_core.sh')
            assert script.create_system == 3 and script.external_attr >> 16 == 0o755
            assert archive.read(script) == original['run_nmr_core.sh']
            assert archive.getinfo(PREFIX+'DEPLOYMENT.md').external_attr >> 16 == 0o644
    assert (out/'SHA256SUMS.txt').read_text(encoding='ascii').splitlines() == checksums
    assert base.read_bytes() == base_bytes


@pytest.mark.parametrize('damage, message', [('crc', 'CRC verification'), ('sha', 'SHA256 verification'),
                                              ('mode', 'mode verification')])
def test_deployments_do_not_publish_a_failed_zip(tmp_path, monkeypatch, damage, message):
    root, _, _ = _git_fixture(tmp_path, monkeypatch)
    base = tmp_path/'runtime.zip'
    _base_zip(base)
    out = tmp_path/'out'
    write = build_deployments._write_edition
    if damage == 'crc':
        monkeypatch.setattr(zipfile.ZipFile, 'testzip', lambda self: PREFIX+'DEPLOYMENT.md')
    else:
        def damaged_write(output, prefix, members, modes):
            if 'deploy_slurm' in output.name:
                if damage == 'sha':
                    members = {**members, 'README.md': b'different data written with a valid CRC'}
                else:
                    modes = {**modes, 'run_nmr_core.sh': 0o644}
            write(output, prefix, members, modes)

        monkeypatch.setattr(build_deployments, '_write_edition', damaged_write)
    with pytest.raises(ValueError, match=message):
        build_deployments.build(base, out, root=root)
    assert not out.exists()
    assert not list(tmp_path.glob('.deployments-*'))


@pytest.mark.parametrize('private', ['config/cluster.json', 'config/dp5_runtime.json'])
def test_deployments_refuse_actual_site_configuration(tmp_path, monkeypatch, private):
    root, _, _ = _git_fixture(tmp_path, monkeypatch)
    base = tmp_path/'runtime.zip'
    _base_zip(base, {private: b'private site configuration'})
    out = tmp_path/'out'
    with pytest.raises(ValueError, match='generic runtime archive'):
        build_deployments.build(base, out, root=root)
    assert not out.exists()


def test_deployments_refuse_inconsistent_base_version(tmp_path, monkeypatch):
    root, _, _ = _git_fixture(tmp_path, monkeypatch)
    base = tmp_path/'runtime.zip'
    _base_zip(base, {'VERSION': b'V4.5.0\n'})
    out = tmp_path/'out'
    with pytest.raises(ValueError, match='Base runtime VERSION differs'):
        build_deployments.build(base, out, root=root)
    assert not out.exists()


def test_deployments_do_not_overwrite_existing_editions(tmp_path):
    out = tmp_path/'out'
    out.mkdir()
    checksum = out/'SHA256SUMS.txt'
    checksum.write_bytes(b'original checksums\n')
    with pytest.raises(ValueError, match='not overwritten'):
        build_deployments.build(tmp_path/'unused.zip', out, root=tmp_path)
    assert checksum.read_bytes() == b'original checksums\n'
