"""B41. Check what Studio serves separately from the installed browser's traffic."""
from http.client import HTTPConnection
import unittest

import desktop_host
from portable_archive import read_zip
from studio_cases import case_zip
from studio_wizard import WIZARD
from test_studio_control import start
import web_studio as studio


def document(server, path):
    connection = HTTPConnection(*server.server_address[:2], timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


class OfflineStudio(unittest.TestCase):
    def test_html_policies_preserve_distinct_embedding_rules(self):
        ordinary = start(self)
        control = start(self, local_control=True)
        for server, path, expected in ((ordinary, "/", studio.PAGE), (ordinary, "/index.html", studio.PAGE),
                                       (control, "/wizard", WIZARD), (control, "/viewer", studio.VIEWER)):
            with self.subTest(path=path):
                status, headers, body = document(server, path)
                self.assertEqual(status, 200)
                self.assertEqual(body, expected.encode("utf-8"))
                self.assertEqual(headers["Referrer-Policy"], "no-referrer")
                policy = set(headers["Content-Security-Policy"].split("; "))
                common = {"default-src 'none'", "connect-src 'self'", "frame-src 'self'",
                          "base-uri 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'",
                          "img-src data: blob:", "form-action 'none'"}
                if server is control:
                    common.add("frame-ancestors 'none'")
                    self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
                else:
                    self.assertNotIn("Cross-Origin-Resource-Policy", headers)
                self.assertEqual(policy, common)

    def test_original_page_needs_no_outside_resources_during_portable_round_trip(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except ModuleNotFoundError as exc:
            if exc.name != "playwright":
                raise
            self.skipTest("install Playwright for the offline Studio check")

        server = start(self)
        status, headers, body = document(server, "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, studio.PAGE.encode("utf-8"))
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch(headless=True)
        self.addCleanup(browser.close)
        context = browser.new_context(service_workers="block")
        self.addCleanup(context.close)
        blocked, errors, requests = [], [], []

        def dispatch(route):
            # Replay the exact application document, independent of any host
            # modifications in transit. All API requests use the live listener.
            if route.request.url == server.url + "/":
                route.fulfill(status=status, headers=headers, body=body)
            else:
                desktop_host.route_local(route, server.url, blocked.append)

        context.route("**/*", dispatch)
        context.on("request", lambda request: requests.append(request.resource_type))
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""window.blockedDirectives = [];
            document.addEventListener('securitypolicyviolation', event => {
                window.blockedDirectives.push(event.effectiveDirective);
            });""")
        page.set_default_timeout(10000)
        page.goto(server.url)
        package = dict(name="model.zip", mimeType="application/zip", buffer=case_zip("merged"))
        for field, count in (("importExportFile", 7), ("practiceZip", 0), ("importExportFile", 7)):
            page.locator("#" + field).set_input_files(package)
            expect(page.locator("#" + field)).to_have_value("")
            expect(page.locator("#variants .card")).to_have_count(2)
            with page.expect_download() as download:
                page.click("#exportZipBtn")
            exported = read_zip(download.value.path().read_bytes(), strict_transfer=True)
            for name, rows in (("experiment.csv", count), ("assignments.csv", 2 * count)):
                if rows:
                    self.assertEqual(len(exported[name].splitlines()), rows + 1)
                else:
                    self.assertNotIn(name, exported)
        self.assertEqual(errors, [])
        self.assertEqual(page.evaluate("window.blockedDirectives"), [])
        self.assertEqual(blocked, [])
        self.assertEqual(requests.count("document"), 1)
        self.assertEqual(set(requests), {"document", "fetch"})
