"""Build the source, runtime and Linux resource archives from a clean Git commit."""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import zipfile


RESOURCE_PREFIX = 'confonmr-resources/'
SOURCE_ONLY_TOOLS = {'tools/build_deployments.py', 'tools/build_release.py'}
RUNTIME_DEPLOY_GUIDES = {f'deploy/{profile}/README.md' for profile in ('pbs', 'slurm', 'local')}
RETIRED_RESOURCES = {
    'sobtop', 'sobtop.ini', 'atomtype', 'mol2_xyz', 'xyz2QC', 'bonded_param.dat',
    'assign_AT.dat', 'ATOMTYPE_AMBER.DEF', 'ATOMTYPE_GFF.DEF', 'CORR_NAME_TYPE.DAT',
    'LJ_param.dat', 'bondcrit.dat',
}
REQUIRED_FILES = {
    'calibration_profiles.py', 'calibration.json', 'b97_3c_stx150.json',
    'ann_pra.py', 'annpra_posthoc.py', 'annpra_tables.py', 'docs/POSTPROCESS.md',
    'sampling.py', 'web_studio.py', 'stereo_enum.py', 'diagnostic_report.py',
    'nmr_assignment.py', 'coupling_methods.py', 'solvent_options.py', 'protocol_options.py',
    'scheduler_backend.py', 'run_nmr_core.sh', 'runtime_resources.py', 'site_doctor.py', 'runtime_environment.py',
    'scheduler_common.py', 'submission.py', 'scheduler_slurm.py', 'scheduler_local.py',
    'scheduler_extensions.py', 'local_runner.py', 'local_site.py',
    'run_nmr.pbs', 'run_nmr.slurm', 'run_nmr.local.sh', 'config/cluster.example.json',
    'config/cluster.slurm.example.json', 'config/cluster.local.example.json',
    'docs/MIGRATION.md', 'docs/SLURM_GUIDE.md', 'docs/LOCAL_LINUX.md', 'docs/AI_MIGRATION_DEBUG.md',
}


def _keep_runtime(name):
    resource = name.removeprefix(RESOURCE_PREFIX)
    # Keep the three deploy guides linked in the runtime README, not other deployment inputs.
    return (not name.startswith(('tests/', '.github/'))
            and (not name.startswith('deploy/') or name in RUNTIME_DEPLOY_GUIDES)
            and name not in SOURCE_ONLY_TOOLS
            and PurePosixPath(name).name != '08_coupling_shielding.gjf'
            and name not in ('resources/md01.mdp', 'resources/md02.mdp', 'resources/md03.mdp')
            and (resource == name or (resource not in RETIRED_RESOURCES
                                     and not resource.startswith(('multiwfn/', 'optional/molclus/')))))


def _filtered_files(files, resources_only=False):
    selected = {name: data for name, data in files.items()
                if _keep_runtime(name) and (not resources_only or name.startswith(RESOURCE_PREFIX))}
    checksum = RESOURCE_PREFIX+'SHA256SUMS.txt'
    if checksum in selected:
        lines = selected[checksum].decode('utf-8').splitlines(keepends=True)
        selected[checksum] = ''.join(
            line for line in lines if RESOURCE_PREFIX+line[66:].rstrip('\r\n') in selected
        ).encode('utf-8')
    return selected


def _archive_mode(name, data, git_mode):
    path = PurePosixPath(name)
    binary_tool = (not path.suffix and (data.startswith((b'\x7fELF', b'MZ'))
                                       or name == RESOURCE_PREFIX+'isostat'
                                       or path.parent == PurePosixPath(RESOURCE_PREFIX+'bin')))
    return 0o755 if path.suffix in ('.sh', '.pbs', '.slurm') or git_mode & 0o111 or binary_tool else 0o644


def _private_runtime_file(name):
    path = PurePosixPath(name)
    return ('.local_jobs' in path.parts or path.name in
            {'cluster_runtime.sh', 'submissions.tsv', '.submission_uncertain.json'}
            or path.parts[-2:] in (('config', 'cluster.json'), ('config', 'dp5_runtime.json')))


def _manifest(version, commit, files):
    return json.dumps({
        'version': version, 'source_commit': commit,
        'files_sha256': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }, ensure_ascii=False, indent=2).encode('utf-8')


def _write_zip(path, package_root, files, modes, meta):
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in {**files, 'RELEASE_MANIFEST.json': meta}.items():
            info = zipfile.ZipInfo(package_root+'/'+name)
            info.create_system = 3
            info.external_attr = _archive_mode(name, data, modes.get(name, 0)) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        for name, sha256 in json.loads(meta)['files_sha256'].items():
            assert hashlib.sha256(archive.read(package_root+'/'+name)).hexdigest() == sha256


def build(root, destination):
    root = Path(root).resolve()
    destination = Path(destination).resolve()

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=str(root))

    if git('status', '--porcelain').strip():
        raise ValueError('Commit the reviewed source before packaging')
    commit = git('rev-parse', 'HEAD').decode('utf-8').strip()
    version = (root/'VERSION').read_text(encoding='utf-8').strip()
    modes = {}
    for entry in git('ls-files', '--stage', '-z').decode('utf-8').split('\0'):
        if entry:
            header, name = entry.split('\t', 1)
            modes[name] = int(header.split()[0], 8)
    if any(map(_private_runtime_file, modes)):
        raise ValueError('Release inventory contains private site/runtime files; inspect the Git index')
    files = {name: (root/name).read_bytes() for name in modes}
    assert REQUIRED_FILES <= files.keys(), 'Missing release files: '+', '.join(sorted(REQUIRED_FILES-files.keys()))

    destination.mkdir(parents=True, exist_ok=True)
    package_root = 'Auto_ConfoNMR_'+version
    source_meta = _manifest(version, commit, files)
    runtime = _filtered_files(files)
    resources = _filtered_files(files, resources_only=True)
    assets = []
    for kind, contents, meta in [('source', files, source_meta), ('runtime', runtime, _manifest(version, commit, runtime))]:
        path = destination/(package_root+'_'+kind+'.zip')
        _write_zip(path, package_root, contents, modes, meta)
        assets.append(path)

    path = destination/(package_root+'_linux_resources.tar.gz')
    meta = _manifest(version, commit, resources)
    with tarfile.open(path, 'w:gz') as archive:
        for name, data in {**resources, 'RELEASE_MANIFEST.json': meta}.items():
            info = tarfile.TarInfo(package_root+'/'+name)
            info.size = len(data)
            info.mode = _archive_mode(name, data, modes.get(name, 0))
            archive.addfile(info, io.BytesIO(data))
    with tarfile.open(path, 'r:gz') as archive:
        for name, sha256 in json.loads(meta)['files_sha256'].items():
            with archive.extractfile(package_root+'/'+name) as handle:
                if hashlib.sha256(handle.read()).hexdigest() != sha256:
                    raise ValueError('Archive verification failed: '+name)
    assets.append(path)
    assets.sort()
    (destination/'SHA256SUMS.txt').write_text(
        ''.join(hashlib.sha256(f.read_bytes()).hexdigest()+'  '+f.name+'\n' for f in assets), encoding='utf-8')
    (destination/'RELEASE_MANIFEST.json').write_bytes(source_meta)
    print(json.dumps({'version': version, 'commit': commit,
                      'assets': [{'name': f.name, 'bytes': f.stat().st_size} for f in assets]}, indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    build(Path(__file__).resolve().parents[1],args.destination)
