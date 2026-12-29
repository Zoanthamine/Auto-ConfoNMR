"""B02 manual offline test. Only streams generated zero-filled TAR data into a disposable Linux root."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "prototypes/transfer/send.ps1"


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run():
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "synthetic sample.tar"
        data = Path(tmp) / "zeros.bin"
        with data.open("xb") as f:
            f.truncate(500 * 1024 * 1024)
        info = tarfile.TarInfo("zeros.bin")
        info.size = data.stat().st_size
        with tarfile.open(archive, "x") as tar, data.open("rb") as f:
            tar.addfile(info, f)
        size = archive.stat().st_size
        original = (sha(archive), archive.stat().st_mtime_ns, size)
        print("source", original, flush=True)
        for name, path, cap, limit, code in (
                ("space",archive,0,1,20), ("cancel",archive,size//2,size,21),
                ("retry",archive,0,size,0), ("bad_digest",TOOL,0,size,21)):
            start = time.monotonic()
            cmd = [shutil.which("pwsh"),"-NoProfile","-NonInteractive","-File",str(TOOL),
                   "-Archive",str(path),"-ExpectedSha256",original[0],"-CancelAfter",str(cap),
                   "-SpaceLimit",str(limit)]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, timeout=180)
            print(name, round(time.monotonic()-start,3), proc.returncode, proc.stdout, flush=True)
            assert proc.returncode == code
            receipt = json.loads(proc.stdout)
            assert receipt["activated"] == int(not code)
            assert receipt["sent"] == receipt["received"] == (0 if code==20 else cap or path.stat().st_size)
            if code == 0:
                assert receipt["digest"] == original[0]
            assert (sha(archive), archive.stat().st_mtime_ns, archive.stat().st_size) == original
        print("Source unchanged, four assertions sets passed. No extraction, installation or job.")

if __name__ == "__main__":
    if not __debug__ or sys.platform != "win32":
        raise SystemExit("Use Windows with assertions enabled")
    run()
