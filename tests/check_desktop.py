"""Exercise a prepared B05 image with its private Python and real, windowed browser."""
import hashlib
import json
import os
import re
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit


def exercise(root, samples, output):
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
    output.mkdir(exist_ok=False, parents=True)
    link = desktop_bootstrap.shortcut(Path.home())
    assert link.is_file() and link.stat().st_size > 0
    if os.name != "nt":
        assert f'Exec="{root / "Auto-ConfoNMR"}"' in link.read_text("utf8") and os.access(link, os.X_OK)
    result["shortcut"] = link.name
    (output / "diagnostics.json").write_text(json.dumps(result, indent=2), "utf8")
    for i in (1, 2):
        events, errors = [], []
        outside = {"failed":0, "responses":0}
        def observe(ctx, origin):
            def track(request, key=None):
                if request.url.startswith(origin + "/"):
                    if not key:
                        events.append(request.method + " " + urlsplit(request.url).path)
                elif key and request.url.startswith(("https://","http://")):
                    outside[key] += 1
            ctx.on("request", track)
            ctx.on("requestfailed", lambda request: track(request, "failed"))
            ctx.on("response", lambda response: track(response.request, "responses"))
            ctx.on("page", lambda p: p.on("pageerror", lambda e: errors.append(str(e))))
        exports = Path.home() / "Downloads" / ("export-" + str(i))
        with desktop_host.session(exports, observe=observe) as (page, wizards, browser):
            page.set_default_timeout(13000)
            cdp = browser.new_browser_cdp_session()
            window = cdp.send("Browser.getWindowForTarget", {
                "targetId":page.context.new_cdp_session(page).send("Target.getTargetInfo")["targetInfo"]["targetId"]})
            agent = cdp.send("Browser.getVersion")["userAgent"]
            assert "Headless" not in agent and "Chrome/" in agent
            assert page.evaluate("document.visibilityState") == "visible"
            page.wait_for_function("window.screenX > -32000 && window.screenY > -32000")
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
            page.screenshot(path=output / f"workbench-{i}.png", timeout=35000)
            page.click("#openEnvironment")
            page.wait_for_function("document.getElementById('environmentHint').textContent.length > 0")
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
            for target in ("pbs", "local"):
                page.bring_to_front()
                page.click(f"[data-target={target}]")
                page.click("#openEnvironment")
                expect(page.locator("#openEnvironment")).to_be_enabled()
                assert wizard.is_closed() and len(wizards)==1
                wizard = wizards[-1]
                expect(wizard.locator("#status")).to_contain_text("没有已登记")
                assert ("远程 PBS" in wizard.inner_text("#recommendation")) == (target == "pbs")
            wizard.close()
            page.bring_to_front()
            page.click("#skipSetup")
            page.set_input_files("#customFiles", [str(samples / (n + ".sdf")) for n in "AB"])
            expect(page.locator("#variants .card")).to_have_count(2)
            def export():
                with page.expect_download() as info:
                    page.click("#exportZipBtn")
                data = info.value.path().read_bytes()
                expect(page.locator("#saved-file")).to_be_visible()
                paths = list(exports.glob("*.zip"))
                assert any(f.read_bytes()==data for f in paths)
                return data
            raw = export()
            (output / f"export-{i}.zip").write_bytes(raw)
            files = read_zip(raw)
            project = json.loads(files["studio_export.json"])
            assert project["experiment"] is None and "assignments" not in project
            assert [r["id"] for r in project["candidates"]]==["A","B"]
            page.reload()
            page.set_input_files("#importExportFile", str(output / f"export-{i}.zip"))
            expect(page.locator("#variants .card")).to_have_count(2)
            reopened = read_zip(export())
            assert reopened == files and len(files)==5
            assert not errors, errors
            assert not outside["responses"], outside
            assert not any(x in line for line in events for x in ("submit","dispatch","/runs","install","connect"))
            assert len(list(exports.glob("*.zip")))==2
            print("OK",i,window["bounds"],events,flush=True)
            result["rounds"].append(dict(window=window["bounds"], headless=False,
                isolated=True, wizard_reloaded=True, switched=["local","pbs","local"], outside=outside,
                candidates=2, peaks=0, distinct_cjk_glyphs=4,
                members={n:hashlib.sha256(s.encode()).hexdigest() for n,s in files.items()},
                identical=reopened==files, requests=events, errors=errors))
            page.close()
    assert result["rounds"][0]["members"] == result["rounds"][1]["members"]
    (output / "result.json").write_text(json.dumps(result, indent=2), "utf8")


if __name__ == "__main__":
    assert __debug__
    # A system input method may keep its own log open under the temporary profile.
    with tempfile.TemporaryDirectory(prefix="private-smoke-", ignore_cleanup_errors=True) as work:
        os.environ.update(HOME=work, USERPROFILE=work, MPLCONFIGDIR=work, PATH="",
                          PYTHONPATH=work, CONDA_PREFIX=work, PLAYWRIGHT_BROWSERS_PATH=work)
        previous = Path.cwd()
        try:
            os.chdir(work)
            exercise(*map(Path, sys.argv[1:]))
        finally:
            os.chdir(previous)
    leftovers = [p.relative_to(work) for p in Path(work).rglob("*") if p.is_file()]
    assert all(os.name == "nt" and re.fullmatch(
               r"AppData/LocalLow/SogouPY/(?:LOG/APP/SGTool_\d+\.log|logs/SGTool/\d+/log\.txt)",p.as_posix())
               for p in leftovers), "Private test data left in profile"
    print("external input method logs retained", len(leftovers))
