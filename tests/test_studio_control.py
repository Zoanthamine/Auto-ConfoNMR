"""T34. Exercise the HTTP boundary with disposable, loopback-only listeners."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection, HTTPMessage
import json
from pathlib import Path
import socket
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import web_studio as studio


REVOKE = "/api/session/revoke"


def request(server, method, path, headers, body=b""):
    conn = HTTPConnection(*server.server_address[:2], timeout=5)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for key, value in headers:
            conn.putheader(key, value)
        conn.endheaders(body)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def start(case, **options):
    server = studio.create_server(**options)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    case.addCleanup(server.server_close)
    case.addCleanup(thread.join)
    case.addCleanup(server.shutdown)
    return server


class ListenerTests(unittest.TestCase):
    def test_disconnect_during_get_ends_response_without_retry(self):
        from unittest.mock import Mock
        for method, error in [("GET", ConnectionAbortedError), ("GET", BrokenPipeError),
                              ("GET", ConnectionResetError), ("POST", ConnectionAbortedError),
                              ("GET", OSError)]:
            with self.subTest(method=method, error=error):
                handler = Mock(command=method, close_connection=False)
                handler.wfile.write.side_effect = error()
                if method == "GET" and error != OSError:
                    studio.Handler._send(handler, 200, "{}", "application/json")
                    self.assertIs(handler.close_connection, True)
                else:
                    with self.assertRaises(error):
                        studio.Handler._send(handler, 200, "{}", "application/json")
                handler.wfile.write.assert_called_once_with(b"{}")

    def test_old_modelling_keeps_optional_origin_and_explicit_extra_origin(self):
        extra = "https://model.example"
        old = start(self, allow_remote=True, allow_origins=[extra])
        headers = [("Host", old.url[7:]), ("Content-Type", "application/json"), ("Content-Length", "2")]
        with patch.dict(studio.ROUTES, {"/api/inspect": lambda body: {"ok": True}}):
            for origin, code in [(None, 200), (extra, 200), (old.url, 200), ("null", 403)]:
                fields = headers + ([("Origin", origin)] if origin else [])
                self.assertEqual(request(old, "POST", "/api/inspect", fields, b"{}")[0], code)
        self.assertEqual(request(old, "POST", REVOKE, headers, b"{}")[0], 404)
        self.assertIsNone(old.control)

    def test_explicit_remote_origin_or_preview_settings_cannot_enable_control(self):
        for options in [dict(host="0.0.0.0", allow_remote=True), dict(host="::", allow_remote=True),
                        dict(host="192.0.2.1"), dict(allow_remote=True),
                        dict(allow_origins=["http://localhost"]), dict(report_root=Path.cwd())]:
            with self.subTest(options=options), patch.object(socket.socket, "bind") as bind:
                with self.assertRaises(ValueError):
                    studio.create_server(local_control=True, **options)
                bind.assert_not_called()

    def test_only_explicit_control_listener_accepts_a_session(self):
        old = start(self)
        new = start(self, local_control=True)
        token = new.control.issue("alice")
        rid = new.control.register("alice", "project")
        for server, code in [(old, 404), (new, 200)]:
            fields = [("Host", server.url[7:]), ("Authorization", "Bearer " + token)]
            self.assertEqual(request(server, "GET", "/api/resources/" + rid, fields)[0], code)

    def test_closing_invalidates_host_handles_and_old_tokens(self):
        with studio.create_server(local_control=True) as first:
            token = first.control.issue("alice")
            rid = first.control.register("alice", "project")
        with self.assertRaises(RuntimeError):
            first.control.issue("alice")
        with self.assertRaises(RuntimeError):
            first.control.register("alice", "site")
        new = start(self, local_control=True, port=first.server_port)
        for credential, code in [(token, 403), (new.control.issue("alice"), 404)]:
            fields = [("Host", new.url[7:]), ("Authorization", "Bearer " + credential)]
            self.assertEqual(request(new, "GET", "/api/resources/" + rid, fields)[0], code)


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.server = start(self, local_control=True)
        self.control = self.server.control
        self.token = self.control.issue("alice")
        self.rid = self.control.register("alice", "report")
        self.path = "/api/resources/" + self.rid
        self.fields = [("Host", self.server.url[7:]), ("Authorization", "Bearer " + self.token)]
        self.write = self.fields + [("Origin", self.server.url), ("Content-Length", "0")]

    def get(self, path=None, fields=None):
        return request(self.server, "GET", path or self.path, self.fields if fields is None else fields)

    def reject(self, cases):
        with ExitStack() as stack:
            calls = [stack.enter_context(patch(target)) for target in
                     ("builtins.open", "io.open", "os.open", "os.mkdir", "os.replace", "os.remove",
                      "subprocess.Popen", "os.system", "web_studio._json_body", "web_studio._demo_report_html")]
            for i, (method, path, fields, body) in enumerate(cases):
                with self.subTest(case=i, method=method):
                    code, data = request(self.server, method, path, fields, body)
                    self.assertIn(code, (403, 404))
                    self.assertFalse(self.token.encode() in data)
                    self.assertFalse(any(mock.called for mock in calls))
                    self.assertEqual(self.get()[0], 200, "denial consumed a live session")

    def test_listener_endpoint_and_peer_must_all_be_local(self):
        local = self.server.server_address
        for index, address in enumerate(["0.0.0.0", "192.0.2.1", "192.0.2.2"]):
            with self.subTest(endpoint=index):
                headers = HTTPMessage()
                fields = self.write.copy()
                fields[1] = ("Authorization", "Bearer " + self.control.issue("alice"))
                for key, value in fields:
                    headers[key] = value
                endpoints = [local, local, local]
                endpoints[index] = (address, local[1])
                handler = SimpleNamespace(
                    command="POST", path=REVOKE, headers=headers, client_address=endpoints[2],
                    server=SimpleNamespace(server_address=endpoints[0]),
                    connection=SimpleNamespace(getsockname=lambda: endpoints[1]))
                self.assertEqual(self.control.handle(handler)[0], 403)
                self.assertEqual(self.get(fields=fields[:2])[0], 200)

    def test_missing_empty_merged_or_duplicate_security_headers(self):
        cases = []
        for index in range(3):
            key, value = self.write[index]
            rest = self.write[:index] + self.write[index+1:]
            for change in [[], [(key, "")], [(key, " ")], [(key, value + "," + value)],
                           [(key, value), (key.lower(), value)], [(key, value), (key, "")]]:
                cases.append(("POST", REVOKE, rest + change, b""))
                if index != 2 or change:
                    cases.append(("GET", self.path, rest + change, b""))
        self.reject(cases)

    def test_exact_authority_and_same_origin_even_on_read_when_present(self):
        port = self.server.server_port
        cases = []
        for index, variants in [
            (0, ["localhost:" + str(port), "127.0.0.1", "127.0.0.1:0", "[::1]:" + str(port),
                 "127.0.0.1:" + str(port + 1), self.server.url[7:] + "."]),
            (1, ["Bearer invalid", "Basic " + self.token, self.token, "Bearer  " + self.token]),
            (2, ["null", "http://localhost:" + str(port), self.server.url + "/", self.server.url + "?",
                 self.server.url.replace("http:", "https:"), "https://model.example", self.server.url + " "]),
        ]:
            for value in variants:
                fields = self.write.copy()
                fields[index] = (fields[index][0], value)
                cases.extend([("POST", REVOKE, fields, b""), ("GET", self.path, fields, b"")])
        self.reject(cases)

    def test_reject_body_ambiguity_and_query_before_any_mutation(self):
        cases = [("POST", REVOKE, self.write[:-1] + change, body) for change, body in [
            ([], b""), ([("Content-Length", "")], b""), ([("Content-Length", "2")], b"{}"),
            ([("Content-Length", "0")] * 2, b""), ([("Content-Length", "0"), ("Transfer-Encoding", "")], b""),
            ([("Transfer-Encoding", "chunked")], b"0\r\n\r\n")]]
        self.reject(cases + [("POST", REVOKE + "?owner=alice", self.write, b""),
                             ("GET", self.path + "?owner=alice", self.fields, b"")])

    def test_only_registered_owner_sees_minimal_metadata(self):
        status, data = self.get()
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"kind": "report", "id": self.rid})
        foreign = self.control.register("bob", "report")
        absent = self.get("/api/resources/" + "0"*32)
        self.assertEqual(absent[0], 404)
        self.assertEqual(self.get("/api/resources/" + foreign), absent)
        self.reject([("GET", "/api/resources/" + foreign, self.fields + [("X-Owner", "bob")], b""),
                     ("GET", self.path, [self.fields[0], ("Authorization", "Bearer " + self.control.issue("bob"))], b"")])
        with self.assertRaises(ValueError):
            self.control.register("alice", "../private")
        with self.assertRaises(ValueError):
            self.control.issue("")

    def test_listener_isolation_expiry_and_reissue(self):
        other = start(self, local_control=True)
        rid = other.control.register("alice", "report")
        fields = [("Host", other.url[7:]), self.fields[1]]
        self.assertEqual(request(other, "GET", "/api/resources/" + rid, fields)[0], 403)
        with patch("studio_control.monotonic", return_value=100) as clock:
            token = self.control.issue("alice", ttl=5)
            fields = [self.fields[0], ("Authorization", "Bearer " + token)]
            clock.return_value = 104
            self.assertEqual(self.get(fields=fields)[0], 200)
            clock.return_value = 105
            self.reject([("GET", self.path, fields, b""), ("POST", REVOKE, fields + self.write[2:], b"")])
        self.assertEqual(self.get()[0], 200)

    def test_concurrent_revocation_is_single_use_and_scoped_to_session(self):
        second = self.control.issue("alice")
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: request(self.server, "POST", REVOKE, self.write)[0], range(4)))
        self.assertEqual(sorted(results), [200, 403, 403, 403])
        self.assertEqual(self.get()[0], 403)
        self.assertEqual(self.get(fields=[self.fields[0], ("Authorization", "Bearer " + second)])[0], 200)

    def test_no_fallback_to_modelling_reports_or_execution(self):
        reads = ["/demo-report", "/report", "/report-artifact", "/api/session", "/api/runs"]
        writes = [*studio.ROUTES, "/api/export-zip", "/api/session", "/api/sites/probe", "/api/projects/create",
                  "/api/runs", "/api/runs/example/cancel", "/api/runs/example/retry"]
        self.reject([("GET", path, self.fields, b"") for path in reads] +
                    [("POST", path, self.write, b"") for path in writes])
