"""Build a private B05 development image from reviewed *local* inputs only.

runtime <empty-target> --deps ... --browsers ...
assemble <prepared-target>     (from the reviewed application checkout)
No compiler, system installation, WSL invocation or shell command is part of the image.
"""
import argparse
import base64
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WIN = sys.platform == "win32"
SYSTEM = "windows" if WIN else "ubuntu"
PREFIX = Path(sys.prefix)
STDLIB = Path("Lib" if WIN else "lib/python3.12")
PYTHON = "python.exe" if WIN else "bin/python3.12"
BROWSER = "chrome-win64/chrome.exe" if WIN else "chrome-linux64/chrome"
LIB = "x86_64-linux-gnu"
PACKAGES = set("""numpy pillow rdkit openpyxl et-xmlfile scipy matplotlib packaging contourpy
cycler fonttools kiwisolver pyparsing python-dateutil tzdata greenlet playwright""".split())


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical(name):
    return re.sub("[-_.]+", "-", name.lower())


def copy(src, dest):
    if not src.is_file() or src.is_symlink() or dest.exists():
        raise ValueError(f"Unsafe or duplicate input: {src.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    if not WIN:
        dest.chmod(0o700 if src.stat().st_mode & 0o111 else 0o600)


def tree(folder, dest, skip=()):
    for src in sorted(folder.rglob("*")):
        rel = src.relative_to(folder)
        if (rel.parts[0] in skip or "__pycache__" in rel.parts or src.suffix in (".pyc", ".pyo")
                or src.is_dir()):
            continue
        copy(src, dest / rel)


def interpreter(dest):
    tree(PREFIX / STDLIB, dest / STDLIB, {"site-packages", "test", "ensurepip", "idlelib"})
    copy(PREFIX / PYTHON, dest / PYTHON)
    if WIN:
        for mask in ("*.dll", "LICENSE_PYTHON.txt", "DLLs/*.pyd", "DLLs/*.dll", "Library/bin/*.dll"):
            for src in PREFIX.glob(mask):
                copy(src, dest / src.relative_to(PREFIX))
    else:
        for src in PREFIX.glob("lib/*.so*"):
            if not (src.is_file() and src.resolve().is_relative_to(PREFIX)):
                continue
            # Keep SONAMEs, but no links back to a builder's interpreter.
            copy(src.resolve(), dest / src.relative_to(PREFIX))
        for name in ("LICENSE.txt", "LICENSE_PYTHON.txt"):
            if (PREFIX / name).exists():
                copy(PREFIX / name, dest / name)


def packages(dest, deps, locks):
    """Only install wheel RECORD entries under the package root. Verify source bytes."""
    remaining = PACKAGES.copy()
    for folder in [*deps, PREFIX / STDLIB / "site-packages"]:
        for dist in metadata.distributions(path=[str(folder)]):
            name = canonical(dist.name)
            if name not in remaining:
                continue
            if dist.version != locks[name]["version"] or not dist.files:
                raise ValueError(f"{name} differs from the {SYSTEM} lock")
            for part in dist.files:
                key = Path(part)
                if (".." in key.parts or key.is_absolute() or "__pycache__" in key.parts
                        or key.suffix in (".pyc", ".pyo", ".pth") or key.name == "direct_url.json"):
                    continue  # no bin scripts, builder paths or interpreter hooks
                src = folder / key
                if not src.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("Package path outside input")
                if part.hash:
                    h = base64.urlsafe_b64encode(bytes.fromhex(digest(src))).rstrip(b"=").decode()
                    if part.hash.mode != "sha256" or h != part.hash.value:
                        raise ValueError(f"Package hash mismatch for {part}")
                elif key.name != "RECORD":
                    raise ValueError(f"Unhashed package member {part}")
                copy(src, dest / key)
            remaining.remove(name)
    if remaining:
        raise ValueError(f"Missing packages: {remaining}")


def linux_graphics(chrome, fallback):
    """Stage user-space dependencies from the designated build host for offline fallback."""
    res = subprocess.run(["/usr/bin/ldd", str(chrome)], env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                         capture_output=True, text=True, check=True)
    if "not found" in res.stdout:
        raise ValueError("Incomplete GUI build host: " + res.stdout)
    for soname, path in re.findall(r"^\s+(\S+) => (/\S+) ", res.stdout, re.M):
        if (soname.split(".")[0] in {"libc", "libm", "libpthread", "libdl", "librt", "libresolv",
                                      "libutil", "libnss_files", "libanl"} or "/" in soname):
            continue
        src = Path(path).resolve()
        if src.parent in (Path("/usr/lib") / LIB, Path("/lib") / LIB):
            copy(src, fallback / soname)


def inventory(root, folders):
    return {p.relative_to(root).as_posix(): digest(p) for name in folders
            for p in sorted((root / name).rglob("*")) if p.is_file()}


def linux_fonts(source, graphics):
    """Use the font and attribution from Ubuntu fonts-wqy-zenhei 0.9.45-8, offline."""
    if source is None:
        raise ValueError("Supply --font-root with the extracted Ubuntu font package")
    for name, expected in (
        ("fonts/truetype/wqy/wqy-zenhei.ttc", "79c18ebe7b811951e8311bad7103ebeae8c337ed9988ea69e8a78a66cfe029b9"),
        ("doc/fonts-wqy-zenhei/copyright", "d183af7db6d782fe7009eeafef0cef67099ef50ef18dd81513de8004b0361cb7")):
        src = source / "usr/share" / name
        if digest(src) != expected:
            raise ValueError("Unexpected font package")
        copy(src, graphics / "fonts" / src.name)
    (graphics / "fonts.conf").write_text(
        '<?xml version="1.0"?><fontconfig><include>/etc/fonts/fonts.conf</include>'
        '<dir prefix="relative">fonts</dir></fontconfig>\n', "utf8")


def runtime(root, deps, browsers, font_root=None):
    if platform.machine().lower() not in ("x86_64", "amd64") or sys.platform not in ("linux", "win32"):
        raise ValueError("Expected x86-64 Linux/Windows")
    locks = json.loads((ROOT / "distribution/locks" / (SYSTEM + "-desktop.json")).read_bytes())["components"]
    if platform.python_version() != locks["python"]["version"]:
        raise ValueError("Wrong CPython version")
    root.mkdir(mode=0o700, parents=True)
    interpreter(root / "runtime")
    packages(root / "packages", deps, locks)
    record = json.loads((root / "packages/playwright/driver/package/browsers.json").read_bytes())
    chrome, = [b for b in record["browsers"] if b["name"] == "chromium"]
    if (chrome["browserVersion"] != locks["chromium"]["version"]
            or not locks["chromium"]["source"].endswith(" " + chrome["revision"])):
        raise ValueError("Driver/browser mismatch")
    directory = "chromium-" + chrome["revision"]
    tree(browsers / directory, root / "browsers" / directory)
    exe = root / "browsers" / directory / BROWSER
    if not exe.is_file():
        raise ValueError("Missing full graphical Chromium")
    if not WIN:
        linux_graphics(exe, root / "graphics")
        linux_fonts(font_root, root / "graphics")
    profile = dict(schema=1, platform=SYSTEM, python=platform.python_version(),
                   browser=exe.relative_to(root).as_posix(), chromium=chrome["browserVersion"],
                   packages={p: locks[p]["version"] for p in sorted(PACKAGES)},
                   runtime=inventory(root, ["runtime", "packages", "browsers", "graphics"]))
    (root / "runtime.json").write_text(json.dumps(profile, sort_keys=True), "utf8")
    print(len(profile["runtime"]), digest(root / "runtime.json"))


def attach_compute(root, archive, pin):
    """Pair the approved application with one local, independently pinned compute kit."""
    import tarfile
    from local_windows_channel import _bundle
    if not pin or not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("Expected the reviewed compute manifest digest")
    target = root / "compute.tar.gz"
    copy(archive, target)
    sha = digest(target)
    with target.open("rb") as stream:
        size = _bundle(stream, sha, pin)
    with tarfile.open(target, "r|gz") as stream:
        member = next(iter(stream))
        if member.name != "compute.json":
            raise ValueError("Compute manifest must be first")
        profile = json.load(stream.extractfile(member))
    files = json.loads((ROOT/"distribution/manifests/remote.json").read_bytes())["files"]
    if (profile["version"] != (ROOT/"VERSION").read_text().strip()
            or {n[4:] for n in profile["files"] if n.startswith("app/")} != set(files)
            or any(profile["files"]["app/"+n]["sha256"] != digest(ROOT/n) for n in files)):
        raise ValueError("Compute peer and desktop are from different sources")
    return dict(pin=pin, sha256=sha, bytes=target.stat().st_size, expanded=size)


def launchers(windows):
    """Only fixed actions. Do not forward shell arguments or embed a site's registration."""
    if windows:
        template = (b'@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\n'
                    b'"%~dp0runtime\\python.exe" -ISB -X utf8 "%~dp0app\\desktop_bootstrap.py"@ACTION@\r\n'
                    b'if errorlevel 1 pause\r\n')
    else:
        template = (b'#!/bin/sh\nset -eu\numask 077\ncd -P -- "$(/usr/bin/dirname -- "$0")"\n'
                    b'exec "$PWD/runtime/bin/python3.12" -ISB -X utf8 "$PWD/app/desktop_bootstrap.py"@ACTION@\n')
    return {name + (".cmd" if windows else ""): template.replace(b"@ACTION@", action)
            for name, action in (("Auto-ConfoNMR", b""), ("Create-Shortcut", b" --shortcut"),
                                 ("Auto-ConfoNMR-PBS", b" --pbs"))}


def assemble(root, pin, archive=None, compute_pin=None, previous_pin=None):
    sys.path.insert(0, str(ROOT))
    import installer
    if not pin or digest(root / "runtime.json") != pin:
        raise ValueError("Private runtime changed")
    profile = json.loads((root / "runtime.json").read_bytes())
    if (profile["platform"] != SYSTEM or inventory(root, ["runtime", "packages", "browsers", "graphics"])
            != profile["runtime"]):
        raise ValueError("Runtime payload mismatch")
    _, files = installer._inventory()
    app = root / "app"
    app.mkdir(mode=0o700)
    for name in files:
        copy(ROOT / name, app / name)
    installer._verify_tree(app, files)
    data = dict(schema=1, platform=SYSTEM, version=(app / "VERSION").read_text().strip(),
                python=profile["python"], runtime_sha256=pin, application=installer.DESKTOP_PIN,
                members={name: row["sha256"] for name, row in files.items()})
    if archive or compute_pin:
        data["compute"] = attach_compute(root, archive, compute_pin)
        if previous_pin:
            if not re.fullmatch("[0-9a-f]{64}", previous_pin):
                raise ValueError("Unrecognized rollback pin")
            data["compute"]["previous_pin"] = previous_pin
    (root / "desktop.json").write_text(json.dumps(data, sort_keys=True), "utf8")
    for name, contents in launchers(WIN).items():
        entry = root / name
        with entry.open("xb") as output:
            output.write(contents)
        if not WIN:
            entry.chmod(0o700)
    launcher = root / ("Auto-ConfoNMR.cmd" if WIN else "Auto-ConfoNMR")
    print(json.dumps({**{k:v for k,v in data.items() if k != "members"}, "files":len(files),
                      "launcher":digest(launcher), "index":digest(root / "desktop.json")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("runtime","assemble"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--deps", type=Path, action="append", default=[])
    parser.add_argument("--browsers", type=Path)
    parser.add_argument("--font-root", type=Path)
    parser.add_argument("--pin")
    parser.add_argument("--compute", type=Path)
    parser.add_argument("--compute-pin")
    parser.add_argument("--previous-compute-pin")
    a = parser.parse_args()
    if a.stage == "runtime":
        runtime(a.root.resolve(), a.deps, a.browsers, a.font_root)
    else:
        assemble(a.root.resolve(), a.pin, a.compute, a.compute_pin, a.previous_compute_pin)
