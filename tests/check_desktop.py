"""B41 development rehearsal with two private desktop processes and visible windows.

This checks the packaged application, not a clean OS or an independent user trial.
"""
from collections import Counter
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic
from unittest.mock import patch
from urllib.parse import urlsplit


def practice(files):
    """Give practice data a distinct order so a stale import cannot pass."""
    from studio_requests import api_export_zip
    return api_export_zip(dict(
        candidates=[dict(id=k, sdf_text=files[f"inputs/{k}.sdf"], pdb_text=files[f"inputs/{k}.pdb"])
                    for k in "BA"],
        task_preset="standard_nmr",
        experiment_rows=[dict(signal=f"C{i}", nucleus="C", ppm=i, ppm_text=str(i))
                         for i in range(1, 8)]))["bytes"]


@contextmanager
def observation(root):
    """Observe Python launches and the GUI bindings, which bypass HTTP routing."""
    import local_desktop
    import local_windows_native
    import studio_control
    launches, actions = [], []
    original = subprocess.Popen.__init__
    handle = local_desktop.Assistant.handle

    def launch(self, args, *rest, **options):
        exe = Path(args[0])
        flags = list(args[1:])
        if exe.parent == root / "packages/playwright/driver" and exe.name in ("node", "node.exe"):
            label = "playwright"
        elif os.name == "nt" and exe == local_windows_native.launcher() and flags in (
                ["--version"], ["--status"], ["--help"], ["--list", "--quiet"],
                ["--list", "--quiet", "--running"]):
            label = "wsl " + " ".join(flags)
        elif (os.name == "nt" and exe.name == "powershell.exe" and
              flags[:4] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"] and
              "Get-CimInstance Win32_OptionalFeature" in flags[-1]):
            label = "host inventory"
        else:
            launches.append("unexpected")
            raise AssertionError("Unexpected child process")
        launches.append(label)
        return original(self, args, *rest, **options)

    def record(self, token, request):
        actions.append(request["action"])
        assert actions == ["inspect"]
        return handle(self, token, request)

    with ExitStack() as stack:
        stack.enter_context(patch.object(subprocess.Popen, "__init__", launch))
        stack.enter_context(patch.object(local_desktop.Assistant, "handle", record))
        blocked = {name: stack.enter_context(patch.object(cls, name, side_effect=AssertionError(name)))
                   for cls, name in ((local_windows_native, "install_system"),
                                     (local_desktop.WindowsSetup, "prepare"),
                                     (local_desktop.local_port.Target, "install"),
                                     (studio_control.LocalControl, "_project_request"))}
        counts = {}
        yield dict(python_launches=launches, local_actions=actions, calls=counts)
        counts.update({name: mock.call_count for name, mock in blocked.items()})
        assert actions == ["inspect"] and launches.count("playwright") == 1
        assert "unexpected" not in launches and not any(counts.values())


def exercise(root, samples, output, i, *, local_only=False):
    start = monotonic()
    sys.path.insert(0, str(root / "app"))
    import desktop_bootstrap
    meta = desktop_bootstrap.prepare()
    import desktop_host
    from portable_archive import read_zip
    from playwright.sync_api import expect
    import rdkit, numpy, openpyxl, matplotlib
    result = dict(platform=meta["platform"], python=meta["python"], browser=meta["chromium"],
                  libraries=meta["packages"], graphics_fallback="LD_LIBRARY_PATH" in os.environ, rounds=[])
    assert all(Path(m.__file__).resolve().is_relative_to(root) for m in sys.modules.values()
               if getattr(m, "__file__", None) and m.__name__ != "__main__"), "Outside package"
    diagnostics = output / "diagnostics.json"
    profile = Path.cwd()
    assert profile == Path.home().resolve() and profile.name.startswith("private-smoke-")
    exports = profile / "test-exports"
    if i == 1:
        link = desktop_bootstrap.shortcut(profile)
        assert link.is_file() and link.stat().st_size > 0
        if os.name != "nt":
            assert f'Exec="{root / "Auto-ConfoNMR"}"' in link.read_text("utf8") and os.access(link, os.X_OK)
        result["shortcut"] = link.name
        diagnostics.write_text(json.dumps(result, indent=2), "utf8")
    else:
        previous = json.loads(diagnostics.read_bytes())
        assert result == {k:v for k,v in previous.items() if k != "shortcut"}
        assert (profile / previous["shortcut"]).is_file()
    inputs = {k: (samples / (k+".sdf")).read_bytes() for k in "AB"}
    assert inputs["A"] != inputs["B"]
    saved = {p: p.read_bytes() for p in exports.iterdir()}
    assert len(saved) == 2*i-1
    with observation(root) as observed:
        events, errors = [], []
        outside = {"failed":0, "responses":0}
        failures, blocked = Counter(), Counter()
        def count_abort(kind):
            blocked[kind] += 1
        def observe(ctx, origin):
            def track(request, key=None):
                if request.url.startswith(origin + "/"):
                    if not key:
                        events.append(request.method + " " + urlsplit(request.url).path)
                elif key and request.url.startswith(("https://","http://")):
                    outside[key] += 1
                    if key == "failed":
                        failures[request.resource_type] += 1
            ctx.on("request", track)
            ctx.on("requestfailed", lambda request: track(request, "failed"))
            ctx.on("response", lambda response: track(response.request, "responses"))
            ctx.on("page", lambda p: p.on("pageerror", lambda e: errors.append(str(e))))
        with desktop_host.session(exports, observe=observe, on_blocked=count_abort) as (page, wizards, browser):
            page.set_default_timeout(13000)
            cdp = browser.new_browser_cdp_session()
            window = cdp.send("Browser.getWindowForTarget", {
                "targetId":page.context.new_cdp_session(page).send("Target.getTargetInfo")["targetInfo"]["targetId"]})
            agent = cdp.send("Browser.getVersion")["userAgent"]
            assert "Headless" not in agent and "Chrome/" in agent
            assert page.evaluate("document.visibilityState") == "visible"
            # Poll without compiling a string inside the application's document.
            deadline = monotonic() + 13
            while not page.evaluate("window.screenX > -32000 && window.screenY > -32000"):
                assert monotonic() < deadline, "Desktop window never became visible"
                page.wait_for_timeout(50)
            window["bounds"] = cdp.send("Browser.getWindowBounds", {"windowId":window["windowId"]})["bounds"]
            assert page.evaluate("""() => {
                const canvas = document.createElement('canvas'), ctx = canvas.getContext('2d');
                ctx.font = '32px sans-serif';
                const glyph = ch => {ctx.clearRect(0,0,300,150);ctx.fillText(ch,0,40);return canvas.toDataURL()};
                return new Set(['核','磁','共','振'].map(glyph)).size === 4;
            }"""), "Missing Chinese glyphs"
            if os.name == "nt":
                import ctypes
                pid, = [int(p["id"]) for p in cdp.send("SystemInfo.getProcessInfo")["processInfo"]
                        if p["type"]=="browser"]
                windows = []
                @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
                def visit(hwnd, _):
                    owner = ctypes.c_uint()
                    ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
                    if owner.value == pid and ctypes.windll.user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                        windows.append(hwnd)
                    return True
                ctypes.windll.user32.EnumWindows(visit, 0)
                assert windows, "No visible native browser window"
            assert browser.version == meta["chromium"] and window["bounds"]["width"] > 0
            assert page.input_value("#studioTarget") == "model"
            page.click("#langToggle")
            expect(page.locator("html")).to_have_attribute("lang", "en")
            page.click("#langToggle")
            expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
            assert observed["python_launches"] == ["playwright"] and not observed["local_actions"]
            page.screenshot(path=output / f"workbench-{i}.png", timeout=35000)
            page.click("#openEnvironment")
            expect(page.locator("#environmentHint")).not_to_have_text("", timeout=13000)
            assert len(wizards)==1, page.inner_text("#environmentHint")
            wizard = wizards[0]
            assert wizard.context != page.context and wizard.url.split('/')[2] != page.url.split('/')[2]
            expect(wizard.locator("#environment")).to_be_visible()
            expect(wizard.locator("#status")).to_contain_text("没有已登记")
            wizard.screenshot(path=output / f"wizard-{i}.png")
            assert page.evaluate("typeof window.localSetup") == "undefined"
            wizard.click("#localAssist summary")
            wizard.click("[data-local='inspect']")
            expect(wizard.locator("#localData")).to_be_visible(timeout=60000)
            expect(wizard.locator("#localReview")).to_be_hidden()
            wizard.locator("#localAssist").screenshot(path=output / f"local-{i}.png")
            wizard.reload()
            expect(wizard.locator("#environment")).to_be_visible()
            if local_only:
                # A second click on the current target focuses the open window.
                wizard.close()
            switches = ["local"] if local_only else ["pbs", "local"]
            for target in switches:
                page.bring_to_front()
                page.click(f"[data-target={target}]")
                page.click("#openEnvironment")
                expect(page.locator("#openEnvironment")).to_be_enabled()
                assert wizard.is_closed() and len(wizards)==1
                wizard = wizards[-1]
                expect(wizard.locator("#status")).to_contain_text("没有已登记")
                if local_only:
                    expect(wizard.locator("#recommendation")).to_contain_text("已登记")
                else:
                    assert ("远程 PBS" in wizard.inner_text("#recommendation")) == (target == "pbs")
            wizard.close()
            page.bring_to_front()
            page.click("#skipSetup")
            model_start = len(observed["python_launches"])
            page.set_input_files("#customFiles", [str(samples / (n + ".sdf")) for n in "AB"])
            expect(page.locator("#variants .card")).to_have_count(2)

            def export():
                if page.locator("#saved-file").count():
                    page.click("#saved-file")
                with page.expect_download() as info:
                    page.click("#exportZipBtn")
                data = info.value.path().read_bytes()
                assert info.value.suggested_filename == "confonmr_portable.zip"
                expect(page.locator("#saved-file")).to_be_visible()
                assert all(p.read_bytes() == content for p, content in saved.items())
                path, = set(exports.iterdir()) - saved.keys()
                assert path.suffix == ".zip" and path.read_bytes() == data
                expect(page.locator("#saved-file")).to_contain_text(str(path))
                saved[path] = data
                return data, path

            raw, path = export()
            (output / f"export-{i}.zip").write_bytes(raw)
            files = read_zip(raw, strict_transfer=True)
            project = json.loads(files["studio_export.json"])
            assert project["experiment"] is None and "assignments" not in project
            assert [r["id"] for r in project["candidates"]]==["A","B"]
            assert all(files[f"inputs/{k}.sdf"].encode() == inputs[k] for k in inputs)
            if i == 1:
                (profile / "first-download").write_text(path.name, "utf8")
            first = exports / (profile / "first-download").read_text("utf8")
            assert first in saved and saved[first] == (output / "export-1.zip").read_bytes()
            page.reload()
            page.click("#openSetup")
            page.set_input_files("#practiceZip", dict(name="practice.zip",
                                 mimeType="application/zip", buffer=practice(files)))
            expect(page.locator("#practiceNotice")).to_have_text("练习包已排除实验峰数 · 7")
            expect(page.locator("#originalBundle")).to_be_hidden()
            expect(page.locator("#nmrSummary")).to_have_text("未提供实验峰")
            page.locator("#setup").screenshot(path=output / f"practice-{i}.png")
            page.set_input_files("#importExportFile", str(first))
            expect(page.locator("#originalBundle")).to_be_visible()
            expect(page.locator("#practiceNotice")).to_have_text("")
            expect(page.locator("#variants .card")).to_have_count(2)
            targets = ["local", "portable", "model"] if local_only else ["local", "pbs", "portable", "model"]
            for target in targets:
                page.click(f"[data-target={target}]")
                expect(page.locator("#studioTarget")).to_have_value(target)
                expect(page.locator("#nmrSummary")).to_have_text("未提供实验峰")
            reopened = read_zip(export()[0], strict_transfer=True)
            assert reopened == files and len(files)==5
            assert len(observed["python_launches"]) == model_start
            assert not errors, errors
            assert not outside["responses"], outside
            outside.update(aborted_by_type=dict(blocked), failed_by_type=dict(failures))
            assert blocked == failures, outside
            assert not any(x in line for line in events for x in ("submit","dispatch","/runs","install","connect"))
            assert len(list(exports.glob("*.zip"))) == 2*i + 1
            assert events.count("POST /api/export-zip") == 2
            print("OK",i,window["bounds"],events,flush=True)
            row = dict(window=window["bounds"], headless=False,
                isolated=True, wizard_reloaded=True, switched=["local", *switches], outside=outside,
                candidates=2, peaks=0, distinct_cjk_glyphs=4, languages=["en", "zh-CN"],
                model_child_launches=len(observed["python_launches"]) - model_start,
                members={n:hashlib.sha256(s.encode()).hexdigest() for n,s in files.items()},
                identical=reopened==files, requests=events, errors=errors, observations=observed,
                restored_from_round=1, practice_excluded=7, targets=targets,
                exports_added=2, previous_files_preserved=2*i-1,
                source_sha256={k:hashlib.sha256(data).hexdigest() for k,data in inputs.items()})
            page.close()
    assert all((samples / (k+".sdf")).read_bytes() == data for k,data in inputs.items())
    assert not (profile / "Auto-ConfoNMR-local").exists()
    row["seconds"] = round(monotonic() - start, 2)
    with (output / f"round-{i}.json").open("x", encoding="utf8") as stream:
        json.dump(row, stream, indent=2)


def restart(root, samples, output, *, local_only=False):
    output.mkdir(exist_ok=False, parents=True)
    # Both launches share only this disposable home, never the user's Downloads.
    with tempfile.TemporaryDirectory(prefix="private-smoke-", ignore_cleanup_errors=True) as work:
        exports = Path(work) / "test-exports"
        exports.mkdir()
        with (exports / "confonmr_portable.zip").open("xb") as stream:
            stream.write(b"pre-existing download")
        env = dict(os.environ, HOME=work, USERPROFILE=work, MPLCONFIGDIR=work, PATH="",
                   PYTHONPATH=work, CONDA_PREFIX=work, PLAYWRIGHT_BROWSERS_PATH=work)
        for i in (1, 2):
            subprocess.run([sys.executable, "-ISB", "-X", "utf8", Path(__file__).resolve(),
                            root, samples, output, str(i), *(["--local-only"] if local_only else [])],
                           check=True, cwd=work, env=env)
    leftovers = [p.relative_to(work) for p in Path(work).rglob("*") if p.is_file()]
    assert all(os.name == "nt" and re.fullmatch(
               r"AppData/LocalLow/SogouPY/(?:LOG/APP/SGTool_\d+\.log|logs/SGTool/\d+/log\.txt)",p.as_posix())
               for p in leftovers), "Private test data left in profile"
    print("external input method logs retained", len(leftovers))
    result = json.loads((output / "diagnostics.json").read_bytes())
    result["rounds"] = [json.loads((output / f"round-{i}.json").read_bytes()) for i in (1, 2)]
    assert result["rounds"][0]["members"] == result["rounds"][1]["members"]
    result.update(process_restarts=1, clean_os=False, independent_user=False)
    (output / "result.json").write_text(json.dumps(result, indent=2), "utf8")


if __name__ == "__main__":
    assert __debug__
    paths = [Path(arg).resolve() for arg in sys.argv[1:4]]
    args = sys.argv[4:]
    local_only = args[-1:] == ["--local-only"]
    if local_only:
        args.pop()
    if not args:
        restart(*paths, local_only=local_only)
    else:
        assert args in (["1"], ["2"])
        exercise(*paths, int(args[0]), local_only=local_only)
