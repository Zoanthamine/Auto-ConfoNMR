"""B02 Windows harness. Each simulated observation starts a new process."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def run(program, output):
    output.mkdir()
    digest = hashlib.sha256(program.read_bytes()).hexdigest()
    events = []
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp)
        (p / "probe.flag").touch()
        app = p / "Auto-ConfoNMR-Preview"
        pending = app / "pending"
        (p / "empty").mkdir()
        env = {"PATH": str(p / "empty"), "SystemRoot": os.environ["SystemRoot"],
               "WINDIR": os.environ["WINDIR"], "TEMP": tmp, "TMP": tmp, "LOCALAPPDATA": tmp,
               "USERPROFILE": tmp, "APPDATA": tmp}
        assert not shutil.which("python", path=env["PATH"])
        launcher = p / "FirstScreen.exe"
        shutil.copyfile(program, launcher)

        def check(label, action, expected):
            result = subprocess.run([str(launcher), "--probe-" + action], cwd=tmp, env=env,
                                    stdin=subprocess.DEVNULL, timeout=15)
            event = dict(screen=label, action=action, expected=expected, observed=result.returncode - 10)
            events.append(event)
            print(json.dumps(event), flush=True)
            assert result.returncode == 10 + expected
            frame = p / "screen.bmp"
            assert frame.read_bytes()[:2] == b"BM"
            shutil.copyfile(frame, output / (label + ".bmp"))
            frame.unlink()

        check("01-install", "next", 1)
        launcher = app / "Auto-ConfoNMR-preview.exe"
        assert digest == hashlib.sha256(launcher.read_bytes()).hexdigest()
        check("02-choose", "next", 2)
        check("03-decline", "decline", 6)
        check("04-model", "next", 1)
        check("05-reopen", "next", 2)
        check("06-allow", "next", 3)
        original = pending.read_bytes()
        check("07-pending", "show", 3)
        assert pending.read_bytes() == original
        for key, bad in [("08-wrong-user", "S-1-"), ("09-wrong-target", "Ubuntu-simulation"),
                         ("10-wrong-version", "preview/1")]:
            changed = original.replace(bad.encode("utf-16-le"), b"?\0")
            assert changed != original
            pending.write_bytes(changed)
            check(key, "show", 7)
            assert pending.read_bytes() == changed
        pending.write_bytes(original)
        check("11-reboot-simulation", "next", 4)
        check("12-initialize", "next", 5)
        check("13-ready", "show", 5)
    (output / "steps.json").write_text(json.dumps(dict(
        sha256=digest, mode="isolated, simulated WSL", events=events), indent=2), encoding="utf8")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    ap = argparse.ArgumentParser()
    ap.add_argument("program", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    run(args.program.resolve(), args.output.resolve())
