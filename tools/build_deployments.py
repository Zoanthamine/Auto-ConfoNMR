"""Derive separate deployment editions without changing the base runtime code."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
from tempfile import TemporaryDirectory
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PROFILES = {'pbs': 'config/cluster.example.json', 'slurm': 'config/cluster.slurm.example.json',
            'local': 'config/cluster.local.example.json'}
MANIFEST = 'RELEASE_MANIFEST.json'
BASE_MANIFEST = 'BASE_RUNTIME_MANIFEST.json'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2)+'\n').encode('utf-8')


def _deployment_snapshot(root):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=str(root))

    if git('status', '--porcelain', '--untracked-files=all', '--ignore-submodules=none').strip():
        raise ValueError('Use a clean Git checkout of the reviewed deployment commit')
    commit = git('rev-parse', 'HEAD').decode('ascii').strip()
    paths = ('VERSION', 'README.md', *(f'deploy/{profile}/README.md' for profile in PROFILES))
    files = {name: git('show', f'{commit}:{name}') for name in paths}
    version = files.pop('VERSION').decode('utf-8').strip()
    return commit, version, files


def _inventory_matches(archive, prefix, names):
    actual = archive.namelist()
    return len(actual) == len(names) and set(actual) == {prefix+name for name in names}


def _read_base(base, expected_version):
    prefix = 'Auto_ConfoNMR_'+expected_version+'/'
    with zipfile.ZipFile(base) as archive:
        base_manifest_bytes = archive.read(prefix+MANIFEST)
        base_manifest = json.loads(base_manifest_bytes)
        if base_manifest['version'] != expected_version:
            raise ValueError('The release version and deployment guides must match')
        hashes = base_manifest['files_sha256']
        if MANIFEST in hashes or not _inventory_matches(archive, prefix, hashes.keys() | {MANIFEST}):
            raise ValueError('Base runtime contents differ from its member inventory')
        invalid = {'config/deployment.example.json', 'DEPLOYMENT.md', BASE_MANIFEST}
        files, modes = {}, {}
        for name, sha in hashes.items():
            if any(part in ('', '.', '..') for part in name.split('/')) or '\\' in name or ':' in name:
                raise ValueError('Unsafe base archive member')
            path = PurePosixPath(name)
            if (name in invalid or name.startswith('tests/') or '.local_jobs' in path.parts
                    or path.name in {'cluster_runtime.sh', 'submissions.tsv', '.submission_uncertain.json'}
                    or path.parts[-2:] in (('config', 'cluster.json'), ('config', 'dp5_runtime.json'))):
                raise ValueError('Use the generic runtime archive, not a site or source archive')
            content = archive.read(prefix+name)
            if digest(content) != sha:
                raise ValueError('Base archive member differs from its recorded SHA256: '+name)
            files[name] = content
            modes[name] = archive.getinfo(prefix+name).external_attr >> 16
    if not set(PROFILES.values()) <= files.keys():
        raise ValueError('Base runtime does not contain all generic deployment templates')
    if files.get('VERSION', b'').decode('utf-8').strip() != expected_version:
        raise ValueError('Base runtime VERSION differs from the deployment version')
    return base_manifest['source_commit'], base_manifest_bytes, files, modes


def _write_edition(output, prefix, members, modes):
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(prefix+name)
            info.create_system = 3
            info.external_attr = modes[name] << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)


def _verify_edition(output, prefix, hashes, modes):
    with zipfile.ZipFile(output) as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError('Deployment ZIP CRC verification failed: '+bad_member)
        if not _inventory_matches(archive, prefix, hashes):
            raise ValueError('Deployment ZIP contents differ from its member inventory')
        for name, sha in hashes.items():
            info = archive.getinfo(prefix+name)
            if digest(archive.read(info)) != sha:
                raise ValueError('Deployment ZIP SHA256 verification failed: '+name)
            if info.create_system != 3 or info.external_attr >> 16 != modes[name]:
                raise ValueError('Deployment ZIP mode verification failed: '+name)


def build(base, destination, *, root=ROOT):
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError('Choose a new destination; existing editions are not overwritten')
    deployment_commit, expected_version, deployment_files = _deployment_snapshot(root)
    base_runtime_commit, base_manifest_bytes, files, modes = _read_base(base, expected_version)
    prefix = 'Auto_ConfoNMR_'+expected_version+'/'

    files[BASE_MANIFEST] = base_manifest_bytes
    files.update(deployment_files)

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.deployments-', dir=destination.parent) as work:
        staging = Path(work)/'editions'
        staging.mkdir()
        sums = []
        for profile, template in PROFILES.items():
            guide = files[f'deploy/{profile}/README.md'].decode('utf-8')
            members = {**files, 'DEPLOYMENT.md': guide.replace('](../../', '](').encode('utf-8'),
                       'config/deployment.example.json': files[template]}
            hashes = {name: digest(data) for name, data in members.items()}
            manifest = {'version': expected_version, 'base_runtime_commit': base_runtime_commit,
                        'deployment_commit': deployment_commit, 'deployment_profile': profile,
                        'deployment_edits': 'Documentation and template only; not tested separately',
                        'files_sha256': hashes}
            members[MANIFEST] = json_bytes(manifest)
            output = staging/f'Auto_ConfoNMR_{expected_version}_deploy_{profile}.zip'
            member_modes = {name: modes.get(name, 0o644) for name in members}
            _write_edition(output, prefix, members, member_modes)
            _verify_edition(output, prefix, {**hashes, MANIFEST: digest(members[MANIFEST])}, member_modes)
            sums.append(f'{digest(output.read_bytes())}  {output.name}')
        (staging/'SHA256SUMS.txt').write_text('\n'.join(sums)+'\n', encoding='ascii')
        staging.rename(destination)
    print('\n'.join(sums))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path, help='Generic runtime ZIP of the deployment version')
    parser.add_argument('destination', type=Path, help='New output directory')
    args = parser.parse_args()
    build(args.base, args.destination)
