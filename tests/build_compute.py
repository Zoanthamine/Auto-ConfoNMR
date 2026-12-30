"""Build the *private*, Linux x86-64 development sample from reviewed local bytes.

No downloading, package resolution, compilation or permission to redistribute.
Only the build host needs this file. See docs/local-compute.md.
"""
import argparse
import gzip
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = "73fcfbec536769f992e4c616dba726a2223fe8dcbe16330e0d6cdc308a91febf"
OBSERVATIONS = "12910fb06b0b3254872ea003d9dbc36ede4100482cda6050021ab0f40974b9bf"
RESOURCES = "85b8610af17c69d794078c97df921f1fc4ec7aeb1c6e41b6093185c69453501b"
SITE = "runtime/lib/python3.12/site-packages"
PACKAGES = set("""numpy pillow rdkit openpyxl et-xmlfile scipy matplotlib packaging contourpy
cycler fonttools kiwisolver pyparsing python-dateutil tzdata""".split())


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check(condition, name):
    if not condition:
        raise ValueError(f"Unreviewed or changed input: {name}")


def read(path, pin):
    check(digest(path) == pin, path)
    return json.loads(path.read_bytes())


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def put(root, profile, src, name, component, pin, executable=False):
    check(src.is_file() and not src.is_symlink() and name not in profile["files"], name)
    dest = root / name
    check(dest.resolve().is_relative_to(root), name)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with src.open("rb") as inp, dest.open("xb") as out:
        shutil.copyfileobj(inp, out)
    check(digest(dest) == pin, name)
    dest.chmod(0o700 if executable else 0o600)
    profile["files"][name] = dict(sha256=pin, bytes=dest.stat().st_size,
                                  component=component, executable=executable)


def package_files(folder, names, versions):
    remaining = names.copy()
    for dist in metadata.distributions(path=[str(folder)]):
        name = re.sub(r"[-_.]+", "-", dist.name.lower())
        if name not in remaining:
            continue
        check(dist.version == versions[name] and dist.files, name)
        remaining.remove(name)
        for item in dist.files:
            if (item.is_absolute() or ".." in item.parts or "__pycache__" in item.parts
                    or item.suffix in (".pyc", ".pyo", ".pth") or item.name == "direct_url.json"):
                continue
            src = folder / item
            check(src.resolve().is_relative_to(folder) and not src.is_symlink(), src)
            yield name, item, src
    check(not remaining, sorted(remaining))


def babel(root, profile, folder, observed):
    # Match B03's complete installed wheel fingerprint, including the ELF, plugins,
    # data and notices. Never copy the builder's absolute-shebang launcher.
    files = {}
    for _, item, src in package_files(folder, {"openbabel-wheel"}, profile["versions"]):
        if not item.hash:
            check(item.name == "RECORD", item)
            continue
        info = dict(sha256=digest(src), bytes=src.stat().st_size)
        with src.open("rb") as f:
            header = f.read(64)
        if header.startswith(b"\x7fELF"):
            check(header[4:6] == b"\x02\x01" and header[18:20] == b"\x3e\x00", item)
            info["format"] = "ELF-x86_64"
        elif header.startswith(b"#!"):
            info["format"] = "script"
        files[str(item)] = info
    expected = observed["packages"]["openbabel-wheel"]["installed"]
    check(hashlib.sha256(encode(files)).hexdigest() == expected["sha256"], "openbabel-wheel")
    for name, row in files.items():
        if (name.startswith(("openbabel/bin/", "openbabel/include/", "openbabel/lib/cmake/"))
                and name != "openbabel/bin/obabel"):
            continue
        binary = name == "openbabel/bin/obabel"
        if binary:
            check(row["sha256"] == observed["tools"]["obabel_binary"]["sha256"], name)
        put(root, profile, folder / name, "tools/" + name,
            "obabel" if binary else "openbabel-wheel", row["sha256"], binary)


def mpi_image(root, profile, source):
    """Only the reviewed portable trial component. Never use the system/user installation."""
    sys.path.insert(0, str(ROOT))
    import local_refine_mpi as mpi
    check("openmpi" not in profile["versions"], "duplicate MPI image")
    check(mpi.verify_tree(source, mpi=True) == mpi.MPI_PORTABLE_TREE, "portable MPI tree")
    base = root / "tools/openmpi-image"
    links, rows = {}, []
    for path in sorted(mpi._members(source, True)):
        name = path.relative_to(source).as_posix()
        rel = "tools/openmpi-image/" + name
        if path.is_symlink():
            value = links[name] = os.readlink(path)
            rows.append([name, "link", value])
            target = base / name
            target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            with target.open("xb") as file:
                file.write(value.encode("utf8"))
            target.chmod(0o600)
            profile["files"][rel] = dict(sha256=digest(target), bytes=target.stat().st_size,
                                         executable=False, component="openmpi")
        else:
            executable = bool(path.stat().st_mode & 0o111)
            sha = digest(path)
            put(root, profile, path, rel, "openmpi", sha, executable)
            rows.append([name, executable, sha])
    check(mpi.digest(rows) == mpi.MPI_PORTABLE_TREE, "changed MPI image")
    link_file = root / "tools/openmpi-links.json"
    with link_file.open("xb") as file:
        file.write(encode(links))
    link_file.chmod(0o600)
    profile["files"]["tools/openmpi-links.json"] = dict(
        sha256=digest(link_file), bytes=link_file.stat().st_size, executable=False, component="openmpi")
    profile["versions"]["openmpi"] = mpi.MPI
    profile["mpi_tree"] = mpi.MPI_PORTABLE_TREE


def runtime(root, args):
    observed = read(ROOT / "distribution/observations.json", OBSERVATIONS)["wsl"]
    desktop = read(args.desktop / "runtime.json", DESKTOP)
    lock = json.loads((ROOT / "distribution/locks/ubuntu-compute.json").read_bytes())["components"]
    keys = PACKAGES | {"python", "crest", "obabel", "openbabel-wheel", "isostat", "shermo", "xtb"}
    versions = {key: lock[key]["version"] for key in keys}
    check(desktop["platform"] == "ubuntu" and desktop["python"] == versions["python"], "CPython")
    profile = dict(schema=1, platform="linux-x86_64", production_release=False,
                   versions=versions, files={})
    root.mkdir(mode=0o700)
    for name, pin in desktop["runtime"].items():
        if name.startswith("runtime/"):
            src = args.desktop / name
            put(root, profile, src, name, "python", pin, name == "runtime/bin/python3.12")
    for package, item, src in package_files(args.desktop / "packages", PACKAGES, versions):
        pin = desktop["runtime"]["packages/" + str(item)]
        put(root, profile, src, SITE + "/" + str(item), package, pin)
    babel(root, profile, args.packages, observed)
    # Even the CLI format plugins depend on these X11 libraries through cairo.
    for soname in ("libXrender.so.1", "libX11.so.6", "libXext.so.6", "libXau.so.6", "libxcb.so.1",
                   "libXdmcp.so.6", "libbsd.so.0", "libmd.so.0"):
        put(root, profile, args.desktop / "graphics" / soname, "tools/deps/" + soname,
            "openbabel-wheel", desktop["runtime"]["graphics/" + soname])
    wrapper = root / "tools/obabel"
    wrapper.write_text("""#!/bin/sh
set -eu
base=${0%/*}
export BABEL_LIBDIR="$base/openbabel/lib/openbabel/3.1.0"
export BABEL_DATADIR="$base/openbabel/share/openbabel/3.1.0"
export LD_LIBRARY_PATH="$base/deps"
exec "$base/openbabel/bin/obabel" "$@"
""", encoding="ascii")
    wrapper.chmod(0o700)
    profile["files"]["tools/obabel"] = dict(sha256=digest(wrapper), bytes=wrapper.stat().st_size,
                                             component="obabel", executable=True)
    put(root, profile, args.crest, "tools/crest", "crest", observed["tools"]["crest"]["sha256"], True)
    base = ROOT / "confonmr-resources"
    check(digest(base / "SHA256SUMS.txt") == RESOURCES, "resource index")
    for line in (base / "SHA256SUMS.txt").read_text().splitlines():
        pin, name = line.split("  ")
        if name in ("README.md", "SOURCES.json"):
            continue
        component = ("shermo" if "Shermo" in name else
                     "isostat" if name == "isostat" or "Molclus" in name else "xtb")
        put(root, profile, base / name, "tools/" + name, component, pin,
            name in ("bin/Shermo", "isostat", "bin/xtb"))
    if args.mpi_root:
        mpi_image(root, profile, args.mpi_root)
    with record(root).open("xb") as stream:
        stream.write(encode(profile))
    print(json.dumps(dict(runtime=digest(record(root)), files=len(profile["files"]))))


def record(root):
    return root.with_name(root.name + ".runtime.json")


def assemble(root, args):
    profile = read(record(root), args.pin)
    check({str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir()}
          == profile["files"].keys(), "runtime inventory")
    for name, row in profile["files"].items():
        path = root / name
        check(path.resolve() == path and digest(path) == row["sha256"]
              and bool(path.stat().st_mode & 0o111) == row["executable"], name)
    if args.mpi_root:
        mpi_image(root, profile, args.mpi_root)
    index = json.loads((ROOT / "distribution/file-index.json").read_bytes())
    app = json.loads((ROOT / "distribution/manifests/remote.json").read_bytes())
    for name in app["files"]:
        put(root, profile, ROOT / name, "app/" + name, "application", index[name]["sha256"])
    for name in ("local_compute.py", "local_compute_checks.py", "local_target.py", "wsl_entry.py"):
        check(name in app["files"], name)
    profile["version"] = profile["versions"]["application"] = (root / "app/VERSION").read_text().strip()
    with (root / "compute.json").open("xb") as stream:
        stream.write(encode(profile))
    result = dict(pin=digest(root / "compute.json"), version=profile["version"],
                  files=len(profile["files"]), bytes=sum(x["bytes"] for x in profile["files"].values()))
    if args.archive:
        with args.archive.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", compresslevel=2,
                fileobj=raw, mtime=0) as zipped, tarfile.open(fileobj=zipped, mode="w|") as tar:
            for name in ["compute.json", *sorted(profile["files"])]:
                path = root / name
                item = tarfile.TarInfo(name)
                item.mode = path.stat().st_mode & 0o700
                item.size = path.stat().st_size
                with path.open("rb") as f:
                    tar.addfile(item, f)
        result.update(sha256=digest(args.archive), archive_bytes=args.archive.stat().st_size)
    print(json.dumps(result))


if __name__ == "__main__":
    os.umask(0o077)
    check(sys.platform == "linux" and platform.machine() == "x86_64" and os.getuid(), "target")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    stages = parser.add_subparsers(dest="stage", required=True)
    prepare = stages.add_parser("runtime")
    prepare.add_argument("root", type=Path)
    prepare.add_argument("--desktop", type=Path, required=True)
    prepare.add_argument("--packages", type=Path, required=True)
    prepare.add_argument("--crest", type=Path, required=True)
    build = stages.add_parser("assemble")
    build.add_argument("root", type=Path)
    build.add_argument("--pin", required=True)
    build.add_argument("--archive", type=Path)
    for stage in (prepare, build):
        stage.add_argument("--mpi-root", type=Path, help="Approved portable Open MPI trial component only")
    args = parser.parse_args()
    (runtime if args.stage == "runtime" else assemble)(args.root.resolve(), args)
