"""Standalone entry from a prepared desktop image (-ISB, no user packages)."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
_DLL_HANDLES = []


def checked(path, expected):
    if (not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1):
        raise ValueError("Missing or redirected member: " + path.name)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Changed member: " + path.name)


def library_path(browser, root, inspect=subprocess.run):
    """Only use a packaged fallback when ldd on the checked browser reports missing libs."""
    base = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    def missing(**env):
        result = inspect(["/usr/bin/ldd", str(browser)], env={**base, **env},
                         capture_output=True, text=True, timeout=20, check=True)
        return re.findall(r"^\s*(\S+) => not found", result.stdout, re.M)
    absent = missing()
    if not absent:
        return None
    if any(Path(name).name != name or not (root / name).is_file() for name in absent):
        raise RuntimeError("Unsupported graphics libraries: " + ", ".join(absent))
    if missing(LD_LIBRARY_PATH=str(root)):
        raise RuntimeError("Incomplete private graphics libraries")
    return str(root)


def prepare():
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode
            and Path(sys.prefix).resolve() == ROOT / "runtime"):
        raise RuntimeError("Use the private desktop launcher")
    data = json.loads((ROOT / "desktop.json").read_bytes())
    checked(ROOT / "runtime.json", data["runtime_sha256"])
    runtime = json.loads((ROOT / "runtime.json").read_bytes())
    if (runtime["platform"] != ("windows" if os.name == "nt" else "ubuntu")
            or runtime["python"] != platform.python_version() or data["schema"] != 1):
        raise RuntimeError("Wrong interpreter or platform")
    members = {**runtime["runtime"], **{"app/" + k:v for k,v in data["members"].items()}}
    for name in ("app", "runtime", "packages", "browsers", "graphics"):
        folder = ROOT / name
        if folder.resolve() != folder:
            raise ValueError("Redirected image directory")
        for p in folder.rglob("*"):
            if p.is_symlink() or p.is_junction():
                raise ValueError("Redirected image member")
            if p.is_file():
                checked(p, members.pop(p.relative_to(ROOT).as_posix()))
    if members:
        raise ValueError("Incomplete desktop image")
    for k in list(os.environ):
        if (k.upper().startswith(("PYTHON", "CONDA", "VIRTUAL_ENV", "PLAYWRIGHT_", "NODE_",
                                  "STUDIO_", "PBS_", "SSH_", "LD_", "MPL", "RDKIT", "QT_"))
                or k.lower().endswith("_proxy")):
            os.environ.pop(k)
    os.environ.update(PLAYWRIGHT_BROWSERS_PATH=str(ROOT / "browsers"), MPLBACKEND="Agg")
    if os.name == "nt":
        folder = ROOT / "runtime/Library/bin"
        _DLL_HANDLES.append(os.add_dll_directory(str(folder)))
        os.environ["PATH"] = os.pathsep.join([str(folder), str(Path(os.environ["SystemRoot"]) / "System32")])
    else:
        os.environ["PATH"] = "/usr/bin:/bin"
        os.environ["FONTCONFIG_FILE"] = str(ROOT / "graphics/fonts.conf")
        path = library_path(ROOT / runtime["browser"], ROOT / "graphics")
        if path:
            os.environ["LD_LIBRARY_PATH"] = path
    sys.path[:0] = [str(ROOT / "app"), str(ROOT / "packages")]
    return runtime


def shortcut(folder):
    """Create a movable link next to the launcher. Never write the system desktop."""
    folder = Path(folder).resolve(strict=True)
    if any(c in str(ROOT) for c in '\r\n%"'):
        raise ValueError("Move the desktop image to a plain path")
    if os.name == "nt":
        dest = folder / "Auto-ConfoNMR.lnk"
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        # Pass paths as data, including in folders containing spaces or apostrophes.
        script = """
$ErrorActionPreference='Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:LINK_DEST)
$link.TargetPath = $env:LINK_EXE
$link.Arguments = $env:LINK_ARGS
$link.WorkingDirectory = $env:LINK_ROOT
$link.Save()
$read = $shell.CreateShortcut($env:LINK_DEST)
if ($read.TargetPath -ne $env:LINK_EXE -or $read.Arguments -ne $env:LINK_ARGS) { throw 'Invalid link' }
"""
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                       env=dict(os.environ, LINK_ROOT=str(ROOT), LINK_DEST=str(dest),
                                LINK_EXE=str(ROOT/"runtime/python.exe"),
                                LINK_ARGS=f'-ISB -X utf8 "{ROOT / "app/desktop_bootstrap.py"}"'),
                       check=True, timeout=30)
    else:
        dest = folder / "Auto-ConfoNMR.desktop"
        path = str(ROOT / "Auto-ConfoNMR")
        if any(c in path for c in ("\\", "$", chr(96), "\t")):
            raise ValueError("Move the desktop image to a plain path")
        with dest.open("x", encoding="utf8") as out:
            out.write("[Desktop Entry]\nType=Application\nName=Auto-ConfoNMR\n"
                      f'Exec="{path}"\nTerminal=false\nCategories=Science;Chemistry;\n'
                      'Actions=PBS;\n\n[Desktop Action PBS]\nName=Open registered PBS site\n'
                      'Name[zh_CN]=打开已登记的 PBS 站点\n'
                      f'Exec="{path}-PBS"\n')
        dest.chmod(0o700)
    return dest


def launch():
    meta = prepare()
    import desktop_host
    if sys.argv[1:] == ["--check"]:
        from importlib.metadata import version
        import matplotlib, numpy, openpyxl, rdkit
        from rdkit import Chem
        from playwright.sync_api import sync_playwright
        if not Chem.MolFromSmiles("CO") or any(version(k) != v for k,v in meta["packages"].items()):
            raise RuntimeError("Missing or incompatible modelling libraries")
        with sync_playwright() as driver:
            if Path(driver.chromium.executable_path).resolve() != ROOT / meta["browser"]:
                raise RuntimeError("Unexpected browser")
        print(json.dumps({k:v for k,v in meta.items() if k != "runtime"}))
    elif sys.argv[1:] == ["--shortcut"]:
        print(shortcut(ROOT))
    elif sys.argv[1:] == ["--pbs"]:
        import pbs_live
        if pbs_live.choose_site():
            raise SystemExit(1)
    elif len(sys.argv) == 3 and sys.argv[1] == "--registration":
        # Only the trusted launcher may opt in. No site or credential is bundled.
        import pbs_live
        if pbs_live.main():
            raise SystemExit(1)
    elif len(sys.argv) == 1:
        desktop_host.main()
    else:
        raise ValueError("Unknown desktop action")


if __name__ == "__main__":
    try:
        launch()
    except Exception as exc:
        # Export a minimal, non-secret failure code. Never rewrite a user's project.
        with tempfile.NamedTemporaryFile(prefix="ConfoNMR-", suffix=".log", delete=False) as log:
            log.write(("Desktop start failed: " + type(exc).__name__ + "\n").encode("ascii"))
        print("启动失败。请重新解压已核验的同版完整样包，或打开旧版。"
              " / Extract a clean verified package to a new folder or reopen the prior version.\n"
              + log.name, file=sys.stderr)
        raise
