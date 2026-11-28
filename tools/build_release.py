"""Build the V3.1 source/runtime/resource archives from a clean Git commit."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import zipfile


def build(root, destination):
    root=Path(root).resolve();destination=Path(destination).resolve()
    def git(*args):return subprocess.check_output(['git',*args],cwd=str(root))
    if git('status','--porcelain').strip():raise ValueError('Commit the reviewed source before packaging')
    commit=git('rev-parse','HEAD').decode().strip()
    version=(root/'VERSION').read_text().strip()
    names=git('ls-files','-z').decode('utf-8').rstrip('\0').split('\0')
    files={name:(root/name).read_bytes() for name in names}
    assert 'config/cluster.json' not in files
    for name in ['ann_pra.py','annpra_posthoc.py','annpra_tables.py','docs/POSTPROCESS.md']:
        assert name in files
    destination.mkdir(parents=True,exist_ok=True)
    package_root='Auto_ConfoNMR_'+version
    metadata={'version':version,'source_commit':commit,'files_sha256':{
              name:hashlib.sha256(data).hexdigest() for name,data in files.items()}}
    meta=json.dumps(metadata,ensure_ascii=False,indent=2).encode('utf-8')
    for kind in ['source','runtime']:
        archive=destination/(package_root+'_'+kind+'.zip')
        with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as target:
            for name,data in files.items():
                if kind=='runtime' and (name.startswith('tests/') or name.startswith('.github/')):continue
                target.writestr(package_root+'/'+name,data)
            target.writestr(package_root+'/RELEASE_MANIFEST.json',meta)
    archive=destination/(package_root+'_linux_resources.tar.gz')
    with tarfile.open(archive,'w:gz') as target:
        for name,data in files.items():
            if not name.startswith('confonmr-resources/'):continue
            info=tarfile.TarInfo(package_root+'/'+name);info.size=len(data)
            info.mode=0o755 if not Path(name).suffix and '/sources/' not in name else 0o644
            target.addfile(info,io.BytesIO(data))
        info=tarfile.TarInfo(package_root+'/RELEASE_MANIFEST.json');info.size=len(meta)
        target.addfile(info,io.BytesIO(meta))
    assets=sorted(destination.glob(package_root+'_*'))
    (destination/'SHA256SUMS.txt').write_text(''.join(hashlib.sha256(f.read_bytes()).hexdigest()+'  '+f.name+'\n' for f in assets),encoding='utf-8')
    (destination/'RELEASE_MANIFEST.json').write_bytes(meta)
    for file in destination.glob('*.zip'):
        with zipfile.ZipFile(file) as archive:
            assert archive.testzip() is None
            for name in archive.namelist():
                if name.endswith('RELEASE_MANIFEST.json'):continue
                rel=name.split('/',1)[1]
                assert hashlib.sha256(archive.read(name)).hexdigest()==metadata['files_sha256'][rel]
    print(json.dumps({'version':version,'commit':commit,'assets':[{'name':f.name,'bytes':f.stat().st_size} for f in assets]},indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    build(Path(__file__).resolve().parents[1],args.destination)
