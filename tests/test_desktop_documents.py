"""B41/B44. Each desktop navigation must use the current listener's static response."""
import unittest
from unittest.mock import Mock, patch

from desktop_host import route_desktop
from test_studio_control import start
from test_studio_offline import document
import web_studio


def navigation(url, method="GET", *, navigate=True):
    request = Mock(url=url, method=method, headers={}, resource_type="document")
    request.is_navigation_request.return_value = navigate
    return Mock(request=request)


class DesktopDocuments(unittest.TestCase):
    def test_only_exact_navigation_on_its_own_listener_uses_document_delivery(self):
        workbench = start(self)
        control = start(self, local_control=True)
        for server, path, method, navigate in (
                (workbench, "/wizard", "GET", True), (control, "/", "GET", True),
                (workbench, "/?x", "GET", True), (control, "/viewer?x", "GET", True),
                (workbench, "/report", "GET", True), (control, "/api/reports/id", "GET", True),
                (workbench, "/", "POST", True), (control, "/wizard", "GET", False)):
            with self.subTest(path=path):
                route = navigation(server.url + path, method, navigate=navigate)
                route_desktop(route, server)
                route.continue_.assert_called_once_with()
                route.fulfill.assert_not_called()
                route.abort.assert_not_called()
        blocked = []
        other = navigation(control.url + "/wizard")
        route_desktop(other, workbench, blocked.append)
        other.abort.assert_called_once_with()
        self.assertEqual(blocked, ["document"])
        foreign = navigation(control.url + "/wizard")
        foreign.request.headers["origin"] = workbench.url
        route_desktop(foreign, control)
        foreign.abort.assert_called_once_with()

    def test_document_error_change_or_shutdown_never_reuses_a_previous_page(self):
        server = start(self, local_control=True)
        url = server.url + "/viewer"
        first = navigation(url)
        route_desktop(first, server)
        first.fulfill.assert_called_once()

        def rejected():
            route = navigation(url)
            route_desktop(route, server)
            route.abort.assert_called_once_with()
            route.fulfill.assert_not_called()
            route.continue_.assert_not_called()

        for status, body in ((503, web_studio.VIEWER), (200, "!" + web_studio.VIEWER[1:])):
            with patch.object(web_studio.Handler, "do_GET",
                              lambda handler: handler._send(status, body, "text/html")):
                rejected()
        original = web_studio.Handler.send_header

        def missing_policy(handler, name, value):
            if name != "Content-Security-Policy":
                original(handler, name, value)

        with patch.object(web_studio.Handler, "send_header", missing_policy):
            rejected()
        server.shutdown()
        server.server_close()
        rejected()

    def test_chromium_navigation_and_reload_match_listener_without_external_requests(self):
        try:
            from playwright.sync_api import sync_playwright
        except ModuleNotFoundError as exc:
            if exc.name != "playwright":
                raise
            self.skipTest("install Playwright for the desktop document check")

        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch()
        self.addCleanup(browser.close)
        for control, paths in ((False, ("/", "/index.html")), (True, ("/wizard", "/viewer"))):
            server = start(self, local_control=control)
            context = browser.new_context(service_workers="block")
            self.addCleanup(context.close)
            blocked, errors = [], []
            context.route("**/*", lambda route: route_desktop(route, server, blocked.append))
            page = context.new_page()
            page.set_default_timeout(10000)
            page.on("pageerror", lambda err: errors.append(str(err)))
            for path in paths:
                with self.subTest(path=path):
                    status, headers, body = document(server, path)
                    self.assertEqual(status, 200)
                    for visit in (lambda: page.goto(server.url + path), page.reload):
                        response = visit()
                        self.assertEqual(response.status, status)
                        self.assertEqual(response.body(), body)
                        for name in ("Content-Security-Policy", "Referrer-Policy", "Cross-Origin-Resource-Policy",
                                     "Cache-Control", "X-Content-Type-Options", "Content-Type"):
                            self.assertEqual(response.headers.get(name.lower()), headers.get(name))
            if control:
                self.assertEqual(page.evaluate("async () => (await fetch('/api/environment')).status"), 403)
            self.assertEqual(blocked, [])
            self.assertEqual(errors, [])
