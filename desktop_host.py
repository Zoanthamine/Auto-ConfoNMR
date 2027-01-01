"""B05. Local, GUI-only host. No station profiles, job grant or control data from the page."""
from contextlib import contextmanager
import getpass
from http.client import HTTPConnection, HTTPException
import os
from pathlib import Path
import shutil
import sys
import tempfile
from uuid import uuid4


def identity():
    if os.name == "nt":
        import ctypes
        buf, count = ctypes.create_unicode_buffer(257), ctypes.c_ulong(257)
        if not ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(count)):
            raise PermissionError("No desktop identity")
        name = buf.value
    else:
        import pwd
        if os.geteuid() != os.getuid() or os.getuid() == 0:
            raise PermissionError("Use the interactive desktop account")
        name = pwd.getpwuid(os.getuid()).pw_name
    if not name or getpass.getuser().casefold() != name.casefold():
        raise PermissionError("Desktop account changed")
    return name


def save_export(download, folder):
    """Persist browser downloads before the private context is destroyed."""
    source = download.path()
    if not source:
        raise RuntimeError("Could not complete export")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.resolve(strict=True) != folder:
        raise ValueError("Expected an ordinary personal export directory")
    suffix = Path(download.suggested_filename).suffix.lower()
    if suffix not in {".zip", ".sdf", ".csv", ".json", ".mol", ".pdb", ".xyz", ".txt", ".sha256",
                      ".html", ".xlsx", ".pdf", ".png", ".svg"}:
        suffix = ".bin"
    prefix = ("Auto-ConfoNMR-settings-" if download.suggested_filename == "Auto-ConfoNMR-settings.json"
              else "ConfoNMR-")
    destination = folder / (prefix + uuid4().hex[:12] + suffix)
    with source.open("rb") as src:
        dst = destination.open("xb")
        try:
            with dst:
                shutil.copyfileobj(src, dst)
        except OSError:
            destination.unlink(missing_ok=True)
            raise
    return destination


def approved(source, page, url, owner, target):
    return (source.get("page") is page and source.get("frame") is page.main_frame
            and page.url == url + "/" and page.main_frame.url == page.url
            and target in ("model", "portable", "local", "pbs") and identity() == owner)


def route_local(route, origin, on_blocked=None):
    """Keep each window on its own service. Diagnostic hooks only get a resource type."""
    request = route.request
    if request.url.startswith(origin + "/"):
        route.continue_()
        return
    route.abort()
    if on_blocked is not None and request.url.startswith(("http://", "https://")):
        on_blocked(request.resource_type)


def _desktop_document(server, path):
    """Read each navigation from the bound listener. Never cache a successful page."""
    import web_studio
    control = server.control is not None
    if path == "/wizard":
        from studio_wizard import WIZARD
        markup = WIZARD
    else:
        markup = web_studio.VIEWER if control else web_studio.PAGE
    expected = markup.encode("utf-8")
    headers = {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(expected)),
               "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               **web_studio.studio_policy(control)}
    host, port = server.socket.getsockname()[:2]
    if host not in ("127.0.0.1", "::1"):
        raise ValueError("Expected the desktop listener")
    connection = HTTPConnection(host, port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if (response.status != 200 or "Transfer-Encoding" in response.headers
                or any(response.headers.get_all(k) != [v] for k, v in headers.items())):
            raise ValueError("Unexpected Studio document response")
        body = response.read()
        if body != expected or server.fileno() < 0:
            raise ValueError("Studio document changed")
        return headers, body
    finally:
        connection.close()


def route_desktop(route, server, on_blocked=None):
    """Deliver only Studio shells directly. APIs and report data keep their normal checks."""
    request = route.request
    paths = ("/wizard", "/viewer") if server.control is not None else ("/", "/index.html")
    path = request.url.removeprefix(server.url)
    if (not request.url.startswith(server.url + "/") or path not in paths
            or request.method != "GET" or not request.is_navigation_request()):
        return route_local(route, server.url, on_blocked)
    if request.headers.get("origin", server.url) != server.url:
        return route.abort()
    try:
        headers, body = _desktop_document(server, path)
    except (HTTPException, OSError, ValueError):
        return route.abort()
    route.fulfill(status=200, headers=headers, body=body)


def bind_settings(page, url, owner, root=None, *, limits=None):
    """Only the exact workbench window may review or change personal preferences."""
    from settings_transfer import SettingsTransfer

    def guard():
        if page.is_closed() or page.url != url + "/" or page.main_frame.url != page.url or identity() != owner:
            raise PermissionError("expired")

    transfer = SettingsTransfer(root, guard=guard, limits=limits)

    def invoke(source, payload):
        try:
            if type(payload) is not dict or not approved(source, page, url, owner, "model"):
                raise PermissionError("expired")
            guard()
            result = transfer.handle(payload)
            guard()
            return result
        except Exception:
            transfer.invalidate()
            return {"ok": False, "code": "expired"}

    def navigated(frame):
        if frame is page.main_frame:
            transfer.invalidate()

    page.on("framenavigated", navigated)
    page.on("close", lambda *_: transfer.invalidate())
    page.expose_binding("desktopSettings", invoke)


@contextmanager
def session(exports, *, projects=None, observe=None, on_blocked=None, remote_panel=None, headless=False,
            settings_root=None):
    from playwright.sync_api import sync_playwright
    import web_studio
    import studio_setup
    from v62_desktop import Models
    models = Models(exports)
    owner = identity()
    with sync_playwright() as driver:
        # A new user-data directory is allocated and reclaimed by Playwright.
        browser = driver.chromium.launch(headless=headless, args=["--disable-background-networking",
            "--disable-component-update", "--disable-sync", "--no-first-run", "--disable-gpu",
            "--disable-backgrounding-occluded-windows", "--disable-features=CalculateNativeWinOcclusion"])
        servers, wizards = [], []
        def start(control):
            server, thread, _ = web_studio.start_server(local_control=control)
            servers.append((server, thread))
            return server
        def context(server):
            ctx = browser.new_context(service_workers="block", no_viewport=True)
            ctx.route("**/*", lambda route: route_desktop(route, server, on_blocked))
            if observe is not None:
                observe(ctx, server.url)
            return ctx
        try:
            workbench = start(False)
            page = context(workbench).new_page()
            current_target = None
            diagnosis = None

            def current_limits():
                if diagnosis and current_target == "local" and wizards and not wizards[-1].is_closed():
                    return diagnosis()

            def open_wizard(source, target="local"):
                nonlocal current_target, diagnosis
                if not approved(source, page, workbench.url, owner, target):
                    return False
                target = "pbs" if target == "pbs" else "local"
                if wizards and current_target == target and not wizards[-1].is_closed():
                    wizards[-1].bring_to_front()
                    return True
                diagnosis = None
                if wizards:
                    wizards.pop().context.close()
                if len(servers) > 1:
                    old, thread = servers.pop()
                    old.shutdown()
                    thread.join()
                    old.server_close()
                if target == "pbs" and remote_panel is not None:
                    # Only a trusted Python host can supply the panel. It has
                    # no local-control service, browser binding or network.
                    ctx = browser.new_context(offline=True, service_workers="block")
                    try:
                        wizard = ctx.new_page()
                        def guard():
                            if (wizard.is_closed() or wizard.url != "about:blank" or page.is_closed()
                                    or not approved(source, page, workbench.url, owner, target)
                                    or page.input_value("#studioTarget") != "pbs"):
                                raise PermissionError("Expired desktop session")
                        guard()
                        remote_panel(wizard, guard)
                        guard()
                        current_target = target
                        wizards.append(wizard)
                    except Exception:
                        ctx.close()
                        raise
                    return True
                server = start(True)
                ctx = context(server)
                wizard = ctx.new_page()
                try:
                    if not approved(source, page, workbench.url, owner, target):
                        raise PermissionError("Expired desktop session")
                    if projects is not None and target == "local":
                        server.control.enable_projects(owner, projects)
                    elif target == "local":
                        import local_desktop
                        diagnosis = local_desktop.bind(wizard, server, owner, identity, settings_root=settings_root)
                    def export_report(popup, download):
                        if popup.url == server.url + "/viewer" and identity() == owner:
                            try:
                                name = save_export(download, exports).name
                            except Exception:
                                name = None
                            if not popup.is_closed() and popup.url == server.url + "/viewer":
                                popup.evaluate("""name => {
                                    const en = document.documentElement.lang === 'en';
                                    document.getElementById('savedDownload').textContent = name
                                      ? (en ? 'Saved in Downloads/Auto-ConfoNMR · ' : '已保存到下载目录 Auto-ConfoNMR · ') + name
                                      : (en ? 'Save failed. Check Downloads.' : '保存失败，请检查下载目录。');
                                }""", name)
                    ctx.on("page", lambda popup: popup.on("download", lambda d: export_report(popup, d)))
                    models.bind(wizard, server, owner, identity)
                    studio_setup.connect(wizard, server, owner, target, identify=identity)
                    current_target = target
                    wizards.append(wizard)
                except Exception:
                    ctx.close()
                    raise
                return True
            def downloaded(download):
                try:
                    if page.url != workbench.url + "/" or identity() != owner:
                        raise PermissionError("Unexpected export origin")
                    dest = save_export(download, exports)
                    message = str(dest)
                except Exception:
                    message = "保存失败，请检查个人下载目录并重新导出。 / Check Downloads and try again."
                if not page.is_closed() and page.url == workbench.url + "/":
                    page.evaluate("""text => {
                        document.getElementById('saved-file')?.remove()
                        const b=document.createElement('button')
                        b.id='saved-file'; b.textContent=text+'  ×'; b.onclick=()=>b.remove()
                        b.style.cssText='position:fixed;bottom:12px;right:12px;z-index:9999;background:#163d40;color:white;padding:10px;max-width:85vw;overflow-wrap:anywhere'
                        document.body.appendChild(b)
                    }""", message)
            bind_settings(page, workbench.url, owner, settings_root, limits=current_limits)
            page.expose_binding("requestEnvironment", open_wizard)
            page.on("download", downloaded)
            response = page.goto(workbench.url + "/")
            if not response or not response.ok or page.url != workbench.url + "/":
                raise RuntimeError("Studio did not open")
            yield page, wizards, browser
        finally:
            try:
                models.close()
                browser.close()
            finally:
                for server, thread in servers:
                    server.shutdown()
                    thread.join()
                    server.server_close()


def main():
    with tempfile.TemporaryDirectory(prefix="confonmr-window-") as tmp:
        os.environ["MPLCONFIGDIR"] = tmp
        with session(Path.home() / "Downloads" / "Auto-ConfoNMR") as (page, wizards, browser):
            while browser.is_connected():
                active = [p for p in [page, *wizards] if not p.is_closed()]
                if not active:
                    break
                try:
                    active[-1].wait_for_event("close", timeout=0)
                except Exception:
                    if not active[-1].is_closed() and browser.is_connected():
                        raise


if __name__ == "__main__":
    main()
