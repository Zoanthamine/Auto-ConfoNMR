"""Offline internal assembly from a pinned source tree, runtime and compute image.

These files are for private tests only. No package acquisition, user installation,
release signing or changing the production trust policy occurs in this command.
"""
from argparse import ArgumentParser
from pathlib import Path
import gzip
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_desktop import SYSTEM, WIN, ROOT, assemble, digest, inventory, copy, launchers

NOTICE = "INTERNAL-TEST"
RUNTIMES = {
    "windows": "b763408891dfde1e39604f3c1821e45168320f755ccfe67668a6194f8abd70a4",
    "ubuntu": "73fcfbec536769f992e4c616dba726a2223fe8dcbe16330e0d6cdc308a91febf",
}
BLOCKED = re.compile(rb"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?:ssh-ed25519|ssh-rsa)\s+AAAA"
                     rb"|[A-Z]:[\\/](?:users|codex)[\\/]|/mnt/[a-z]/codex/|/home/[\w.-]+/"
                     rb"|(?:lab\.invalid|\.pbs\.test)\b|SIMULATION_ONLY|simlab[./\\]|confonmr-sim-[\w]+")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def read(path):
    return json.loads(path.read_bytes())


def check_content(path, name):
    require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1, "irregular member")
    require(not name.startswith(("tests/", "config/", "prototypes/")), "private directory")
    data = path.read_bytes()
    require(not BLOCKED.search(data) and not re.search(rb"sim-cpu|pbs-sim-v1|mpi-mismatch|test-register", data),
            "prohibited content in " + name)


def verify_image(image, source):
    desktop = read(image / "desktop.json")
    profile = read(image / "runtime.json")
    require(desktop["runtime_sha256"] == digest(image / "runtime.json") == RUNTIMES[SYSTEM],
            "wrong runtime")
    require(profile["platform"] == SYSTEM and profile["runtime"] == inventory(
        image, ["runtime", "packages", "graphics", "browsers"]), "missing or altered dependency")
    require((image / profile["browser"]).is_file() and (image / "packages/playwright").is_dir(),
            "browser or driver not packaged")
    dist = source / "distribution"
    spec = read(dist / "manifests/desktop.json")
    index = read(dist / "file-index.json")
    expected = {name: index[name]["sha256"] for name in spec["files"]}
    require(desktop["members"] == expected, "entry manifest does not match the candidate")
    for name, sha in expected.items():
        member = image / "app" / name
        check_content(member, name)
        require(digest(member) == sha == digest(source / name), "different application")
    require({"LICENSE", "LICENSE_NOTICE.md", "desktop_bootstrap.py"} <= expected.keys(),
            "missing notices or bootstrap")
    compute = desktop["compute"]
    require(compute["sha256"] == digest(image / "compute.tar.gz"), "different compute image")
    actual = {p.relative_to(image).as_posix() for p in image.rglob("*") if not p.is_dir()}
    entries = launchers(WIN)
    expected_files = set(profile["runtime"]) | {"app/" + n for n in expected} | set(entries) | {
        "runtime.json", "desktop.json", "compute.tar.gz", NOTICE + ".json", "THIRD-PARTY.json"}
    require(actual == expected_files, "unexpected or missing deliverable")
    for name, content in entries.items():
        require((image / name).read_bytes() == content and (WIN or os.access(image / name, os.X_OK)),
                "unexpected desktop launcher")
    return desktop


def pack(image, dest):
    """Stable POSIX tar or Windows zip. Never include host names or timestamps."""
    names = sorted(p.relative_to(image).as_posix() for p in image.rglob("*") if not p.is_dir())
    with dest.open("xb") as stream:
        if WIN:
            with zipfile.ZipFile(stream, mode="w") as out:
                for name in names:
                    item = zipfile.ZipInfo(name)
                    item.create_system = 0
                    item.compress_type = zipfile.ZIP_STORED if name == "compute.tar.gz" else zipfile.ZIP_DEFLATED
                    with out.open(item, "w") as target, (image/name).open("rb") as src:
                        shutil.copyfileobj(src, target, 1024*1024)
        else:
            with gzip.GzipFile(filename="", mode="wb", compresslevel=2, fileobj=stream, mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode="w|") as out:
                    for name in names:
                        item = tarfile.TarInfo(name)
                        meta = (image/name).stat()
                        item.size = meta.st_size
                        item.mode = 0o700 if meta.st_mode & stat.S_IXUSR else 0o600
                        with (image/name).open("rb") as src:
                            out.addfile(item, src)
    return len(names)


def build(opts):
    require(re.fullmatch("[0-9a-f]{40}", opts.commit), "full source commit required")
    with zipfile.ZipFile(opts.source) as source:
        require(source.comment == opts.commit.encode(), "source commit differs")
        names = [m.filename for m in source.infolist() if not m.is_dir()]
        require(len(names) == len(set(names)) and "tests/build_candidate.py" in names,
                "source inventory differs")
        for name in names:
            member = ROOT/name
            require(member.resolve().is_relative_to(ROOT) and member.read_bytes() == source.read(name),
                    "source bytes differ")
    runtime = opts.runtime.resolve()
    pin = RUNTIMES[SYSTEM]
    require(digest(runtime/"runtime.json") == pin, "unreviewed runtime")
    suffix = "zip" if WIN else "tar.gz"
    dest = opts.out.resolve() / f"ConfoNMR-{NOTICE}-{opts.commit[:12]}-{SYSTEM}-x64.{suffix}"
    require(not dest.exists(), "refusing to replace an archive")
    with tempfile.TemporaryDirectory() as temp:
        image = Path(temp).resolve() / "image"
        image.mkdir()
        copy(runtime/"runtime.json", image/"runtime.json")
        for name in read(image/"runtime.json")["runtime"]:
            copy(runtime/name, image/name)
        assemble(image, pin, opts.compute, opts.pin, opts.previous)
        info = dict(build=NOTICE, commit=opts.commit, platform=SYSTEM, scope="private-local-only",
                    version=(ROOT/"VERSION").read_text().strip(), production_release=False,
                    desktop=digest(image/"desktop.json"), compute=opts.pin,
                    minimum="Windows 11 x64 + WSL2 Ubuntu 22.04 for compute" if WIN else "Ubuntu 22.04 x86_64",
                    notices="app/LICENSE_NOTICE.md", pbs_sites=[], protocol=3)
        (image/(NOTICE + ".json")).write_bytes(json.dumps(info, sort_keys=True).encode())
        copy(ROOT/"distribution/sbom.cdx.json", image/"THIRD-PARTY.json")
        verify_image(image, ROOT)
        dest.parent.mkdir(parents=True, exist_ok=True)
        result = dict(info, files=pack(image, dest), bytes=dest.stat().st_size, name=dest.name, sha256=digest(dest))
        print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    os.umask(0o077)
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--compute", type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--source", required=True, type=Path, help="reviewed git archive")
    parser.add_argument("--out", type=Path, required=True)
    build(parser.parse_args())
