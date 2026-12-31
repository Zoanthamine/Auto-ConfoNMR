"""Package a verified INTERNAL-TEST Windows desktop ZIP as a per-user GUI."""
import argparse
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def sha256(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_zip(archive, expected):
    if sha256(archive) != expected:
        raise ValueError("Use the reviewed Windows desktop ZIP and its SHA-256")
    with zipfile.ZipFile(archive) as z:
        seen = set()
        total = 0
        for item in z.infolist():
            name = item.filename
            # Only the canonical, file-only format from tests/build_candidate.py.
            if (not re.fullmatch(r"[A-Za-z0-9_.+ /-]{1,160}", name) or item.create_system != 0
                    or item.extra or item.external_attr & 0x410 or item.flag_bits != 0
                    or name.casefold() in seen or any(
                        not part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                        for part in name.split("/"))):
                raise ValueError("Unrecognized or duplicate ZIP member: " + name)
            seen.add(name.casefold())
            total += item.file_size
        info = json.loads(z.read("INTERNAL-TEST.json"))
        desktop = z.read("desktop.json")
        runtime = json.loads(z.read("runtime.json"))
        if (info["platform"] != "windows" or info["build"] != "INTERNAL-TEST"
                or info["production_release"] is not False or info["pbs_sites"] != []
                or info["desktop"] != hashlib.sha256(desktop).hexdigest()
                or info["compute"] != json.loads(desktop)["compute"]["pin"]
                or not {"runtime/python.exe", runtime["browser"], "app/desktop_bootstrap.py",
                        "Auto-ConfoNMR.cmd", "Auto-ConfoNMR-PBS.cmd", "Create-Shortcut.cmd",
                        "app/LICENSE_NOTICE.md", "compute.tar.gz"} <= set(z.namelist())):
            raise ValueError("A complete, private Windows desktop is required")
        return info["commit"], total


def build(archive, expected, destination):
    commit, expanded = check_zip(archive, expected)
    if destination.suffix.lower() != ".exe" or destination.exists():
        raise ValueError("Choose a new EXE filename")
    support = [ROOT / "installer.py", HERE.parent / "maintain.py"]
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        work = Path(temp)
        # Compile the sizes and digest into the stub. Refuse a changed source
        # even if it was replaced between inventory validation and appending.
        scripts = [p.read_bytes() for p in support]
        lengths = [archive.stat().st_size, *(len(data) for data in scripts)]
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256")
        if digest.hexdigest() != expected:
            raise ValueError("Kit changed during assembly")
        for data in scripts:
            digest.update(data)
        pins = ("constexpr long long sizes[] = {" + ", ".join(map(str, lengths)) + "};\n"
                "constexpr long long expanded = " + str(expanded) + ";\n"
                "constexpr BYTE expected[] = {" + ", ".join(map(str, digest.digest())) + "};\n")
        (work / "pins.h").write_text(pins, "ascii")
        (work / "gui.rc").write_text('1 24 "asInvoker.manifest"\n', "ascii")
        shutil.copyfile(HERE / "asInvoker.manifest", work / "asInvoker.manifest")
        shutil.copyfile(HERE / "bootstrap.cpp", work / "bootstrap.cpp")
        subprocess.run(["windres.exe", "gui.rc", "gui.o"], cwd=work, check=True)
        subprocess.run(["g++.exe", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O2", "-s",
                        "-static", "-municode", "-mwindows", "-Wl,--no-insert-timestamp",
                        "-frandom-seed=confonmr", "bootstrap.cpp", "gui.o", "-lbcrypt", "-ladvapi32",
                        "-lcomctl32", "-lgdi32", "-o", "entry.exe"], cwd=work, check=True)
        exe = work / "entry.exe"
        offset = exe.stat().st_size
        with exe.open("ab") as out, archive.open("rb") as src:
            shutil.copyfileobj(src, out, 1024 * 1024)
            for data in scripts:
                out.write(data)
        with exe.open("rb") as stream:
            stream.seek(offset)
            check = hashlib.sha256()
            while chunk := stream.read(1024 * 1024):
                check.update(chunk)
        if check.digest() != digest.digest():
            raise ValueError("Embedded payload changed during assembly")
        # On Windows rename fails if another build has already published this name.
        exe.rename(destination)
    return dict(commit=commit, kit=expected, sha256=sha256(destination), name=destination.name,
                bytes=destination.stat().st_size, expanded=expanded, production_release=False,
                support={p.name: hashlib.sha256(b).hexdigest() for p, b in zip(support, scripts)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.kit.resolve(), args.sha256, args.destination.absolute()), sort_keys=True))
