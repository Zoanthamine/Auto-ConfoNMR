"""Build a versioned PBS pilot archive using only the reviewed source files."""
import argparse
import gzip
import hashlib
import io
from pathlib import Path
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
from runtime_files import _read_member, runtime_paths
from pbs_live_ssh import STATION, REPORT_MODULES

DIRECTORY = 'Auto-ConfoNMR-V6.2-PBS'
INSTALL = {'00_v62.sh', 'v62_setup.py', 'v62_request.py', 'config/cluster.example.json',
           'docs/V6.2-kernel.zh-CN.md', 'requirements.txt', 'packaging/pbs/README.md', 'docs/V5_ORCA7.md',
           'docs/pbs-project.md', 'docs/pbs-reports.md'}
INSTALL.update(name + '.py' for name in STATION | REPORT_MODULES)


def build(out):
    """Keep private files outside membership even in an already configured installation."""
    files = {name: _read_member(ROOT, name) for name in sorted(runtime_paths(pbs=True) | INSTALL)}
    files['README.md'] = files.pop('packaging/pbs/README.md')
    files['code.sha256'] = ''.join(hashlib.sha256(data).hexdigest()+'  '+name+'\n'
                                   for name, data in files.items()).encode('ascii')
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode='wb', mtime=0, filename='') as stream:
        with tarfile.open(fileobj=stream, mode='w') as tar:
            for name, data in files.items():
                info = tarfile.TarInfo(DIRECTORY+'/'+name)
                info.mode = 0o755 if name.endswith(('.sh', '.pbs')) else 0o644
                # A stable, non-epoch date avoids false warnings from older GNU tar.
                info.mtime = 1704067200
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as tar:
        if tar.getnames() != [DIRECTORY+'/'+name for name in files]:
            raise ValueError('Unexpected archive contents')
        for name, data in files.items():
            if tar.extractfile(DIRECTORY+'/'+name).read() != data:
                raise ValueError('Archive mismatch in '+name)
    digest = hashlib.sha256(raw).hexdigest()
    with out.open('xb') as f:
        f.write(raw)
    return digest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='New .tar.gz destination')
    target = parser.parse_args().archive
    print(build(target)+'  '+target.name)
