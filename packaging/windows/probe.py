"""Isolated Windows GUI replay. Only click this run's own installer windows."""
import argparse
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import Image

ui = c.WinDLL("user32")
gdi = c.WinDLL("gdi32")
kernel = c.WinDLL("kernel32")
kernel.OpenProcess.restype = ui.GetDlgItem.restype = ui.GetDC.restype = w.HANDLE
gdi.CreateCompatibleDC.restype = gdi.CreateCompatibleBitmap.restype = gdi.SelectObject.restype = w.HANDLE
enum_proc = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
ui.SetProcessDPIAware()


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def text(handle):
    buf = c.create_unicode_buffer(2048)
    ui.GetWindowTextW(w.HWND(handle), buf, len(buf))
    return buf.value


def executable(pid):
    """Return a canonical executable path for our explicitly named GUI windows."""
    handle = kernel.OpenProcess(0x1000, False, pid)
    if handle:
        try:
            buf = c.create_unicode_buffer(32768)
            n = w.DWORD(len(buf))
            if kernel.QueryFullProcessImageNameW(w.HANDLE(handle), 0, buf, c.byref(n)):
                return Path(buf.value).resolve()
        finally:
            kernel.CloseHandle(w.HANDLE(handle))


def windows(proc, scratch):
    result = {}

    @enum_proc
    def visit(hwnd, _):
        hwnd = w.HWND(hwnd)
        if not ui.IsWindowVisible(hwnd):
            return True
        pid = w.DWORD()
        ui.GetWindowThreadProcessId(hwnd, c.byref(pid))
        title = text(hwnd.value)
        if title.startswith("Auto-ConfoNMR | "):
            exe = executable(pid)
            if (pid.value == proc.pid or
                    (exe and exe.is_relative_to(scratch) and exe.name == "python.exe")):
                result[title.split(" | ", 1)[1]] = hwnd
        return True

    ui.EnumWindows(visit, 0)
    return result


def frame(hwnd, dest, *, transient=False):
    # A visible HWND can precede the first WM_PAINT. Never retain a blank
    # frame. A progress window can also close between enumeration and paint.
    deadline = time.monotonic() + 2
    while True:
        try:
            _capture(hwnd, dest)
            return True
        except AssertionError:
            if transient and not ui.IsWindow(hwnd):
                return False
            if time.monotonic() >= deadline:
                raise
            time.sleep(.05)


def _capture(hwnd, dest):
    # Print only the target HWND, never a screenshot of the user's desktop.
    rect = w.RECT()
    assert ui.GetWindowRect(hwnd, c.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    source = w.HDC(ui.GetDC(hwnd))
    dc = w.HDC(gdi.CreateCompatibleDC(source))
    bitmap = w.HBITMAP(gdi.CreateCompatibleBitmap(source, width, height))
    old = w.HGDIOBJ(gdi.SelectObject(dc, bitmap))
    try:
        assert ui.PrintWindow(hwnd, dc, 2)
        raw = c.create_string_buffer(width * height * 4)
        assert gdi.GetBitmapBits(bitmap, len(raw), raw) == len(raw)
        image = Image.frombytes("RGB", (width, height), raw.raw, "raw", "BGRX")
        assert any(lo != hi for lo, hi in image.getextrema())
        image.save(dest)
    finally:
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)
        ui.ReleaseDC(hwnd, source)


def replay(program, output, home, label, actions, expected=0):
    scratch = home / "temp"
    scratch.mkdir(exist_ok=True)
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC")}
    env.update(PATH=str(home / "empty"), HOME=str(home), USERPROFILE=str(home),
               APPDATA=str(home), LOCALAPPDATA=str(home), TMP=str(scratch), TEMP=str(scratch))
    events = []
    started = time.monotonic()
    proc = subprocess.Popen([str(program)], cwd=home, env=env, stdin=subprocess.DEVNULL)
    seen = set()
    while proc.poll() is None and time.monotonic() - started < 720:
        for title, hwnd in windows(proc, scratch).items():
            if title == "INTERNAL-TEST":
                stage = "copy" if events else "progress"
                if stage not in seen and frame(hwnd, output / f"{label}-{stage}.png", transient=True):
                    seen.add(stage)
                continue
            if title not in ("Setup", "Ready", "Repair", "Installer", "Remove"):
                continue
            if hwnd.value in seen:
                continue
            if actions and actions[0][0] == title and actions[0][1]:
                candidate = ui.GetDlgItem(hwnd, actions[0][1])
                if not candidate or not ui.IsWindowEnabled(w.HWND(candidate)):
                    if time.monotonic() - started < 120:
                        continue
                    ui.PostMessageW(hwnd, 0x10, 0, 0)
                    raise AssertionError(("Missing dialog control", actions[0]))
            seen.add(hwnd.value)
            frame(hwnd, output / f"{label}-{len(events)}-{title}.png")
            if not actions or actions[0][0] != title:
                ui.PostMessageW(hwnd, 0x10, 0, 0)
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    for dialog in windows(proc, scratch).values():
                        ui.PostMessageW(dialog, 0x10, 0, 0)
                    proc.wait(timeout=15)
                raise AssertionError((label, title, actions))
            _, command = actions.pop(0)
            if command == 0:  # Single-button MB_OK can use IDCANCEL on Windows 11.
                assert title == "Installer"
                events.append(dict(title=title, button="close"))
                assert ui.PostMessageW(hwnd, 0x10, 0, 0)
                continue
            button = ui.GetDlgItem(hwnd, command)
            assert button and ui.IsWindowEnabled(w.HWND(button)), (title, command)
            events.append(dict(title=title, button=command, seconds=round(time.monotonic()-started, 2)))
            assert ui.PostMessageW(w.HWND(button), 0x00F5, 0, 0)  # BM_CLICK
        time.sleep(0.08)
    assert proc.wait(timeout=10) == expected and not actions, (proc.returncode, actions)
    assert not list(scratch.glob("acn-*")), "Private extraction was not removed"
    print(json.dumps(dict(stage=label, events=events, rc=proc.returncode)), flush=True)
    return dict(events=events, rc=proc.returncode, progress="progress" in seen)


def studio(image, home, samples, output):
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "tests"))
    from build_candidate import verify_image
    verify_image(image, root)
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home),
               APPDATA=str(home), OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    for key in list(env):
        if key.lower().endswith("_proxy") or key.startswith(("PBS_", "STUDIO_", "SSH_", "LD_")):
            env.pop(key)
    with (output / "studio.log").open("xb") as log:
        subprocess.run([image / "runtime/python.exe", "-ISB", "-X", "utf8",
                        root / "tests/check_desktop.py", image, samples, output / "studio", "--local-only"],
                       env=env, cwd=home, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
    result = json.loads((output / "studio/result.json").read_bytes())
    with (output / "reports.log").open("xb") as log:
        subprocess.run([image / "runtime/python.exe", "-ISB", "-X", "utf8",
                        root / "tests/check_first_report.py", image, output / "reports"],
                       env=env, cwd=home, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
    assert result["process_restarts"] == 1 and len(result["rounds"]) == 2
    for row in result["rounds"]:
        assert row["candidates"] == 2 and row["peaks"] == 0 and row["practice_excluded"] == 7
        assert row["identical"] and not row["outside"]["responses"] and not row["errors"]
        assert not any(row["observations"]["calls"].values())
    return sha256(output / "studio/result.json")


def run(program, expected, output, samples):
    if not __debug__ or sha256(program) != expected:
        raise ValueError("Assertions and an independently checked installer digest are required")
    output.mkdir()
    result = dict(sha256=expected, empty_path=True, private_profile=True)
    with tempfile.TemporaryDirectory(prefix="acn-试装 ", ignore_cleanup_errors=True) as tmp:
        home = Path(tmp).resolve()
        (home / "empty").mkdir()
        app, link = home / "Auto-ConfoNMR-app", home / "Auto-ConfoNMR.lnk"
        bad = home / "bad.exe"
        shutil.copyfile(program, bad)
        with bad.open("r+b") as stream:
            stream.seek(-1, 2)
            b = stream.read(1)
            stream.seek(-1, 2)
            stream.write(bytes([b[0] ^ 1]))
        result["damaged"] = replay(bad, output, home, "bad", [("Installer", 0)], expected=1)
        bad.unlink()
        assert not app.exists() and not link.exists()
        result["cancel"] = replay(program, output, home, "cancel", [("Setup", 2)])
        assert not app.exists() and not link.exists()
        result["install"] = replay(program, output, home, "install", [("Setup", 1), ("Ready", 7)])
        assert app.is_dir() and link.is_file() and result["install"]["progress"]
        result["link"] = sha256(link)
        result["installed"] = sorted(p.name for p in app.iterdir())
        active = json.loads((app / "active.json").read_bytes())
        image = app / ("v-" + active["manifest"][:16])
        assert active["link"] == result["link"]
        result["active"] = active
        result["commit"] = json.loads((image / "INTERNAL-TEST.json").read_bytes())["commit"]
        result["studio"] = studio(image, home, samples, output)
        sentinels = {home / name: os.urandom(32) for name in ("project", "report", "license", "ledger", "ORCA")}
        for file, data in sentinels.items():
            file.write_bytes(data)
        result["remove"] = replay(program, output, home, "remove", [("Setup", 7), ("Remove", 1)])
        assert not image.exists() and not link.exists() and not (app / "active.json").exists()
        assert all(file.read_bytes() == data for file, data in sentinels.items())
        result["retained"] = {p.name: sha256(p) for p in sentinels}
        result["after_removal"] = sorted(p.name for p in app.iterdir())
        (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    assert sha256(program) == expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("output", type=Path)
    parser.add_argument("samples", type=Path, help="Two synthetic inputs named A.sdf and B.sdf")
    args = parser.parse_args()
    run(args.program.resolve(), args.sha256, args.output.absolute(), args.samples.resolve())
