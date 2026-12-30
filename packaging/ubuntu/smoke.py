"""Run the unsigned internal deb under an ordinary X11 test account.

The test needs Ubuntu's /usr/bin/python3, python3-gi, gir1.2-gtk-3.0,
x11-utils and a working X11 display. No package installation or elevation.
"""
import ctypes as c
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

os.environ.update(GDK_BACKEND="x11", NO_AT_BRIDGE="1", GSETTINGS_BACKEND="memory")
import gi
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkX11

ROOT = Path(__file__).resolve().parents[2]


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(*args):
    return subprocess.check_output(args, text=True)


class Key(c.Structure):
    _fields_ = [("type", c.c_int), ("serial", c.c_ulong), ("send_event", c.c_int),
                ("display", c.c_void_p), ("window", c.c_ulong), ("root", c.c_ulong),
                ("subwindow", c.c_ulong), ("time", c.c_ulong), ("xy", c.c_int * 4),
                ("state", c.c_uint), ("keycode", c.c_uint), ("same_screen", c.c_int),
                ("padding", c.c_ulong * 24)]


def mnemonic(window, letter):
    # Address the specific GTK dialog. Never synthesize global mouse or keyboard input.
    x = c.CDLL("libX11.so.6")
    x.XOpenDisplay.restype = c.c_void_p
    display = c.c_void_p(x.XOpenDisplay(None))
    assert display
    try:
        event = Key(display=display, window=window, root=x.XDefaultRootWindow(display),
                    state=8, keycode=x.XKeysymToKeycode(display, ord(letter)), same_screen=1)
        for kind in (2, 3):
            event.type = kind
            assert x.XSendEvent(display, window, 0, 1 << (kind - 2), c.byref(event))
        x.XSync(display, 0)
    finally:
        x.XCloseDisplay(display)


def dialog(process, title, screenshot, key=None, timeout=180):
    name = "Auto-ConfoNMR | " + title
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        assert process.poll() is None, ("Early setup exit", process.returncode)
        info = subprocess.run(["xwininfo", "-name", name], capture_output=True, text=True)
        if info.returncode == 0 and "IsViewable" in info.stdout:
            xid = int(re.search(r"Window id: (0x[0-9a-f]+)", info.stdout).group(1), 16)
            if key:
                pid = int(run("xprop", "-id", str(xid), "_NET_WM_PID").split("=")[1])
                assert os.getpgid(pid) == process.pid
            else:
                assert "confonmr-internal" in run("xprop", "-id", str(xid), "WM_COMMAND")
            time.sleep(0.35)
            win = GdkX11.X11Window.foreign_new_for_display(Gdk.Display.get_default(), xid)
            pix = Gdk.pixbuf_get_from_window(win, 0, 0, win.get_width(), win.get_height())
            assert pix and pix.savev(str(screenshot), "png", [], [])
            print(title, screenshot.name, key, flush=True)
            if key:
                mnemonic(xid, key)
            return
        time.sleep(0.2)
        if title not in ("Dependencies", "Repair"):
            err = subprocess.run(["xwininfo", "-name", "Auto-ConfoNMR | Repair"],
                                 capture_output=True, text=True)
            if err.returncode == 0:
                dialog(process, "Repair", screenshot.with_suffix(".error.png"), "o", 5)
                time.sleep(1)  # Let the private interpreter flush its diagnostic.
                raise RuntimeError("Unexpected repair dialog")
    raise TimeoutError(name)


@contextmanager
def launched(launcher, home, log):
    env = dict(HOME=str(home), PATH="", DISPLAY=os.environ["DISPLAY"], LANG="C.UTF-8",
               GDK_BACKEND="x11", GDK_CORE_DEVICE_EVENTS="1", NO_AT_BRIDGE="1",
               GSETTINGS_BACKEND="memory", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    if "XAUTHORITY" in os.environ:
        env["XAUTHORITY"] = os.environ["XAUTHORITY"]
    with log.open("xb") as stream:
        p = subprocess.Popen([launcher], cwd=home, env=env, start_new_session=True,
                             stderr=stream, stdout=stream)
        try:
            yield p
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGTERM)
                p.wait(timeout=10)


def inspect_deb(deb, stage, out):
    metadata = run("dpkg-deb", "--info", deb)
    (out / "metadata.txt").write_text(metadata)
    contents = run("dpkg-deb", "--contents", deb)
    (out / "contents.txt").write_text(contents)
    for line in contents.splitlines():
        mode, owner = line.split()[:2]
        assert mode in ("drwxr-xr-x", "-rw-r--r--", "-rwxr-xr-x") and owner == "root/root"
    assert run("dpkg-deb", "--field", deb, "Architecture").strip() == "amd64"
    deps = run("dpkg-deb", "--field", deb, "Depends").split(",")
    packages = {}
    for item in deps:
        name = item.split()[0]
        status = run("dpkg-query", "-W", "-f=${Status} ${Version}", name)
        assert status.startswith("install ok installed "), (name, status)
        packages[name] = status.split()[-1]
        if "(>=" in item:
            run("dpkg", "--compare-versions", packages[name], "ge", item.split()[-1].rstrip(")"))
    (out / "dependencies.json").write_text(json.dumps(packages, indent=2))
    run("dpkg-deb", "--raw-extract", deb, stage)
    assert list((stage / "DEBIAN").iterdir()) == [stage / "DEBIAN/control"]
    menu = stage / "usr/share/applications/confonmr-internal.desktop"
    assert "Terminal=false" in menu.read_text()
    command, = [line[5:] for line in menu.read_text().splitlines() if line.startswith("Exec=")]
    assert command == "/opt/confonmr-internal/setup"
    launcher = stage / command[1:]
    support = launcher.parent / "support"
    for source in [ROOT / "installer.py", ROOT / "packaging/maintain.py"]:
        assert sha(source) == sha(support / source.name), source
    image = launcher.parent / "image"
    assert json.loads((support / "files.json").read_bytes()) == {
        f.relative_to(image).as_posix(): sha(f) for f in image.rglob("*") if f.is_file()}
    return launcher


def rehearse(deb, home, system, samples, out):
    launcher = inspect_deb(deb, system, out)
    # Unprivileged extraction cannot reproduce root:root ownership. Mirror
    # the ordinary user's effective r-x access to the packaged font folder
    # so Jammy fontconfig uses the private HOME cache instead of writing .uuid.
    fonts = launcher.parent / "image/graphics/fonts"
    fonts.chmod(0o555)
    try:
        return exercise(launcher, home, samples, out)
    finally:
        fonts.chmod(0o755)


def exercise(launcher, home, samples, out):
    target = home / "Auto-ConfoNMR-app"
    pointer, shortcut = target / "active.json", home / "Auto-ConfoNMR.desktop"
    # Mock ldd only in a sibling test script. The actual installer stays unmodified.
    fault = launcher.with_name("missing-lib")
    fault.write_text(launcher.read_text().replace('/usr/bin/ldd "$binary"', 'echo "libgtk-3.so.0 => not found"'))
    fault.chmod(0o700)
    with launched(fault, home, out / "missing.log") as p:
        dialog(p, "Dependencies", out / "missing.png", timeout=15)
    assert "Missing shared library: libgtk-3.so.0" in (out / "missing.log").read_text()
    assert not target.exists()
    fault.unlink()
    landmark = home / "prior-project"
    landmark.write_bytes(b"synthetic")
    with launched(launcher, home, out / "install.log") as p:
        dialog(p, "Setup", out / "install.png", "o")
        dialog(p, "Ready", out / "ready.png", "n")
        assert p.wait(30) == 0
    key = json.loads(pointer.read_bytes())["manifest"]
    image = target / ("v-" + key[:16])
    assert shortcut.is_file() and str(image / "Auto-ConfoNMR") in shortcut.read_text()
    data = json.loads((image / "INTERNAL-TEST.json").read_bytes())
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", DISPLAY=os.environ["DISPLAY"], LANG="C.UTF-8",
               GDK_BACKEND="x11", NO_AT_BRIDGE="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    if "XAUTHORITY" in os.environ:
        env["XAUTHORITY"] = os.environ["XAUTHORITY"]
    with (out / "gui.log").open("xb") as log:
        subprocess.run([image / "runtime/bin/python3.12", "-ISB", "-X", "utf8",
                        ROOT / "tests/check_desktop.py", image, samples, out / "gui", "--local-only"],
                       env=env, cwd=home, timeout=240, check=True, stdout=log, stderr=log)
    gui = json.loads((out / "gui/result.json").read_bytes())
    with (out / "reports.log").open("xb") as log:
        subprocess.run([image / "runtime/bin/python3.12", "-ISB", "-X", "utf8",
                        ROOT / "tests/check_first_report.py", image, out / "reports"],
                       env=env, cwd=home, timeout=600, check=True, stdout=log, stderr=log)
    assert len(gui["rounds"]) == 2 and gui["process_restarts"] == 1
    for row in gui["rounds"]:
        assert row["identical"] and row["candidates"] == 2 and row["peaks"] == 0
        assert row["practice_excluded"] == 7 and not any(row["observations"]["calls"].values())
    for root in (image, launcher.parent / "image"):
        assert not (root / "graphics/fonts/.uuid").exists()
    with launched(launcher, home, out / "remove.log") as p:
        dialog(p, "Setup", out / "reopen.png", "n")
        dialog(p, "Remove", out / "remove.png", "o")
        assert p.wait(180) == 0
    assert not any(p.exists() for p in (shortcut, pointer, image))
    assert landmark.read_bytes() == b"synthetic"
    return dict(commit=data["commit"], manifest=key, desktop=data["desktop"], uid=os.getuid(),
                simulation="missing library", install=True, browser_rounds=2, removal=True,
                system_install=False, clean_os=False, production_release=False)


if __name__ == "__main__":
    if not __debug__ or os.getuid() == 0 or not os.environ.get("DISPLAY"):
        raise RuntimeError("Use an ordinary X11 test account and enable assertions")
    deb, pin, samples, evidence = sys.argv[1:]
    output = Path(evidence).resolve()
    output.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        cached = folder / "internal.deb"
        shutil.copyfile(deb, cached)
        assert sha(cached) == pin
        user = folder / "user"
        user.mkdir(mode=0o700)
        result = rehearse(cached, user, folder / "system", Path(samples).resolve(), output)
    assert not folder.exists()
    result.update(deb_sha256=pin, temporary_root_removed=True)
    (output / "result.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result))
