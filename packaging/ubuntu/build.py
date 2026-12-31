"""Build an unsigned Jammy desktop installer and its bilingual pre-install guide.

Run on Linux with Python 3.12. No downloads, root privileges or install hooks.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
import installer
from build_candidate import digest, read, require, verify_image


def unpack(kit, pin, image):
    # Verify and unpack the same private copy. A shared source may be on another volume.
    require(re.fullmatch("[a-f0-9]{64}", pin) and digest(kit) == pin, "Wrong Ubuntu kit digest")
    with tarfile.open(kit, "r|gz") as archive:
        for item in archive:
            name = Path(item.name)
            require(item.isfile() and not name.is_absolute() and ".." not in name.parts
                    and item.name == name.as_posix() and item.mode in (0o600, 0o700),
                    "Unexpected kit member")
            target = image / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, 1024 * 1024)
            target.chmod(0o755 if item.mode == 0o700 else 0o644)
    info = read(image / "INTERNAL-TEST.json")
    require(info["build"] == "INTERNAL-TEST" and info["production_release"] is False
            and info["pbs_sites"] == [] and info["platform"] == "ubuntu"
            and re.fullmatch("[0-9a-f]{40}", info["commit"])
            and info["desktop"] == digest(image / "desktop.json")
            and digest(image / "THIRD-PARTY.json") == digest(ROOT / "distribution/sbom.cdx.json"),
            "Wrong build identity, metadata or notices")
    desktop = verify_image(image, ROOT)
    installer._inventory()
    require(desktop["application"] == installer.DESKTOP_PIN
            and desktop["compute"]["pin"] == info["compute"]
            and desktop["version"] == info["version"] == (ROOT / "VERSION").read_text().strip(),
            "Mismatched application or compute image")
    return info


@contextmanager
def new_file(path):
    """Never replace an existing output, even if it appeared after preflight."""
    stream = path.open("xb")
    identity = os.fstat(stream.fileno())
    try:
        with stream:
            yield stream
    except BaseException:
        if os.path.lexists(path) and os.path.samestat(identity, path.lstat()):
            path.unlink()
        raise


def build(kit, pin, output, revision):
    require(sys.platform == "linux" and platform.machine() == "x86_64" and os.getuid() != 0,
            "Use an unprivileged x86-64 Linux builder")
    require(output.suffix == ".deb" and not os.path.lexists(output)
            and type(revision) is int and revision > 0,
            "Choose a new .deb file and positive internal revision")
    with tempfile.TemporaryDirectory() as work:
        stage = Path(work) / "stage"
        home = stage / "opt/confonmr-internal"
        archive = Path(work) / "reviewed.tar.gz"
        shutil.copyfile(kit, archive)
        info = unpack(archive, pin, home / "image")
        support = home / "support"
        support.mkdir()
        image = home / "image"
        index = {p.relative_to(image).as_posix(): digest(p)
                 for p in image.rglob("*") if p.is_file()}
        (support / "files.json").write_bytes(json.dumps(index, sort_keys=True).encode())
        for script in [ROOT / "installer.py", HERE.parent / "maintain.py"]:
            shutil.copyfile(script, support / script.name)
        shutil.copyfile(HERE / "setup.sh", home / "setup")
        (home / "setup").chmod(0o755)
        menu = stage / "usr/share/applications"
        menu.mkdir(parents=True)
        shutil.copyfile(HERE / "confonmr-internal.desktop", menu / "confonmr-internal.desktop")
        control = stage / "DEBIAN"
        control.mkdir()
        files = [p for p in stage.rglob("*") if p.is_file()]
        size = sum((p.stat().st_size + 1023) // 1024 for p in files)
        version = info["version"].replace("-rc", "~rc")
        require(re.fullmatch(r"\d+(\.\d+)*(~rc\d+)?", version), "Unsupported desktop version")
        version = f"{version}+internal{revision}"
        metadata = (HERE / "control.in").read_text("utf8").format(
            version=version, commit=info["commit"], size=size, kit=pin)
        (control / "control").write_text(metadata, "utf8")
        guide = output.with_name(f"{output.stem}.{version}.install.txt")
        require(not os.path.lexists(guide), "Choose a new installation guide path")
        instructions = (HERE / "install.txt").read_text("utf8")
        dependencies = re.search(r"^Depends: .+(?:\n[ \t].+)*", metadata, re.MULTILINE)
        require(instructions.strip() and dependencies, "Missing installation guidance or dependencies")
        # Public readability is required for an ordinary user of a root-owned /opt.
        for p in [stage, *stage.rglob("*")]:
            p.chmod(0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
            os.utime(p, (1704067200, 1704067200))
        result = Path(work) / "internal.deb"
        subprocess.run(["/usr/bin/dpkg-deb", "--root-owner-group", "-Zgzip", "-z1",
                        "--build", stage, result], check=True, stdout=subprocess.PIPE,
                       env=dict(SOURCE_DATE_EPOCH="1704067200", PATH="/usr/bin:/bin", LC_ALL="C"))
        sha = digest(result)
        text = (f"confonmr-internal {version}\ndeb SHA-256  {sha}\n\n"
                f"{instructions.rstrip()}\n\n直接系统依赖 / Direct system dependencies\n"
                f"{dependencies.group()}\n").encode("utf8")
        # The guide stays outside the deb so it can be read before installation.
        with new_file(guide) as note, new_file(output) as out, result.open("rb") as src:
            note.write(text)
            note.flush()
            shutil.copyfileobj(src, out, 1024 * 1024)
            out.flush()
            require(sha == digest(output), "Deb transfer incomplete")
            guide_sha = digest(guide)
            require(guide_sha == hashlib.sha256(text).hexdigest(), "Guide transfer incomplete")
        return dict(commit=info["commit"], version=version, sha256=sha, kit_sha256=pin,
                    bytes=output.stat().st_size, files=len(files), production_release=False,
                    install_guide=guide.name, install_guide_sha256=guide_sha)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("pin")
    parser.add_argument("output", type=Path)
    parser.add_argument("--revision", type=int, default=1)
    args = parser.parse_args()
    print(json.dumps(build(args.kit, args.pin, args.output, args.revision), sort_keys=True))
