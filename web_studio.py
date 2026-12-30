"""Local-only browser studio for building Auto-ConfoNMR projects.

The server is a plain ``ThreadingHTTPServer`` bound to 127.0.0.1.  Every feature is
also exposed as a JSON endpoint so the workflow can be exercised without a browser
(see tests/test_v4_stage2.py).  No third-party frontend framework and no external
network asset is used.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
import socket
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from studio_control import LocalControl
from studio_reports import Download, MAX_REPORT, Member
from studio_pages import (FILE_PREFIX, REPORT_CONTENT, REPORT_CSP, REPORT_PREFIX, TASK_PRESET_LABELS,
                          VERSION, VIEWER, _demo_report_html, workbench)
# Preserve the historical Python entry points along with the URLs.
from studio_requests import (CLUSTER_STEPS, ROUTES, _BOOTSTRAP_SH, _assignment_svg, _cluster_commands,
                             _describe_molecule, _diastereotopic_ch2, _effective_methods, _heavy_mol,
                             _local_path, _readonly_structure_descriptors, _validate_and_build_bundle,
                             api_custom_candidate, api_enumerate, api_export_zip, api_import_export,
                             api_inspect, api_parse_nmr, api_prepare, api_suggest_atom_map)

PAGE = workbench(CLUSTER_STEPS)
MAX_BODY = 8*1024*1024
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
REPORT_ARTIFACTS = {
    'model_shift_results.csv', 'model_experiment.csv', 'model_assignments.csv',
    'ch2_experimental_peaks.csv', 'comparison_evidence.json', 'reproducibility_manifest.json',
    'module_exports/ann_pra/annpra_summary.csv', 'module_exports/spectra/spectrum_peaks.csv',
}


def _json_body(handler, *, portable_zip=False):
    sizes = handler.headers.get_all('Content-Length', [])
    if len(sizes) != 1 or handler.headers.get('Transfer-Encoding'):
        raise ValueError('需要明确的请求体长度')
    if handler.headers.get_content_type() != 'application/json':
        raise ValueError('请求体必须为 application/json')
    length = int(sizes[0])
    if length <= 0:
        raise ValueError('请求体为空')
    limit = MAX_BODY
    if portable_zip:
        from portable_archive import MAX_ZIP_BYTES
        # A single ZIP grows by 4/3 in transit. Keep the decoded archive
        # limit in read_zip and the normal JSON cap for all other payloads.
        limit = max(limit, 4 * ((MAX_ZIP_BYTES + 2) // 3) + 64)
    if length > limit:
        raise ValueError('请求体过大')
    payload = handler.rfile.read(length)
    if len(payload) != length:
        raise ValueError('请求体未接收完整')
    try:
        result = json.loads(payload.decode('utf-8'))
    except ValueError as exc:
        raise ValueError('请求体不是合法 JSON：'+str(exc))
    if not isinstance(result, dict):
        raise ValueError('请求体必须是 JSON 对象')
    if length > MAX_BODY and set(result) != {'zip_base64'}:
        raise ValueError('请求体过大')
    return result


def _report_artifact(name):
    return name in REPORT_ARTIFACTS or bool(re.fullmatch(r'dp5_single(?:_[A-Za-z0-9_-]+)?\.json', name))


def studio_policy(control, html=True):
    """Shared by the live listener and the desktop's static document check."""
    policy = "default-src 'none'; connect-src 'self'; base-uri 'none'"
    if control:
        policy += "; frame-ancestors 'none'"
    if html:
        policy += ("; frame-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                   "img-src data: blob:; form-action 'none'")
    headers = {'Content-Security-Policy': policy, 'Referrer-Policy': 'no-referrer'}
    if control:
        headers['Cross-Origin-Resource-Policy'] = 'same-origin'
    return headers


# ------------------------------------------------------------------------ server
class Handler(BaseHTTPRequestHandler):
    server_version = 'ConfoNMRStudio/1.0'
    timeout = 10

    def log_message(self, fmt, *args):  # keep the console readable
        pass

    def _send(self, status, body, content_type, report=False, attachment=None):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(status)
        binary = self.server.control is not None and attachment
        self.send_header('Content-Type', content_type if binary else content_type+'; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        # The ordinary workbench also runs in a user's browser, outside the
        # desktop host's network filter. Its scripts and styles ship inline.
        # Preserve legacy embedding and keep report documents sandboxed below.
        control = self.server.control is not None
        if control or (content_type == 'text/html' and not report):
            for name, value in studio_policy(control, content_type == 'text/html').items():
                self.send_header(name, value)
        if report:
            self.send_header('Content-Security-Policy', REPORT_CSP)
            self.send_header('Referrer-Policy', 'no-referrer')
        if attachment:
            self.send_header('Content-Disposition', f'attachment; filename="{attachment}"')
            if binary and content_type == 'application/zip':
                self.send_header('X-Content-SHA256', hashlib.sha256(data).hexdigest())
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Switching pages can abandon an in-flight status request. Never
            # retry it or suppress the loss of a write acknowledgement.
            if self.command != "GET":
                raise
            self.close_connection = True

    def _trusted_request(self, check_origin=False):
        hosts = self.headers.get_all('Host', [])
        origins = self.headers.get_all('Origin', [])
        if len(hosts) != 1 or (check_origin and len(origins) > 1):
            return False
        host = _http_origin('http://'+hosts[0])
        if host is None or host[2] != self.server.server_port:
            return False
        if host[1] not in self.server.allowed_hosts:
            if not self.server.allow_ip_hosts:
                return False
            try:
                ipaddress.ip_address(host[1])
            except ValueError:
                return False
        if check_origin and origins:
            origin = _http_origin(origins[0])
            return origin is not None and (origin == host or origin in self.server.allowed_origins)
        return True

    def _drain_rejected(self):
        # Drain a small body without parsing it so Windows can deliver the 403 before closing.
        size = self.headers.get('Content-Length', '')
        if self.command == 'POST' and re.fullmatch(r'[0-9]{1,4}', size) and int(size) <= 8192:
            self.connection.settimeout(0.5)
            try:
                self.rfile.read(int(size))
            except OSError:
                pass
            finally:
                self.connection.settimeout(self.timeout)

    def _reject_untrusted(self):
        self._drain_rejected()
        self._send(403, json.dumps({'ok': False, 'error': 'Host 或 Origin 未获允许'}, ensure_ascii=False),
                   'application/json')

    def _control_request(self):
        status, result = self.server.control.handle(self)
        if status >= 400 and not getattr(self, 'body_consumed', False):
            self._drain_rejected()
        if isinstance(result, str):
            return self._send(status, result, 'text/html')
        if result is None:
            return self._send(status, VIEWER, 'text/html')
        if isinstance(result, Download):
            return self._send(status, result.content, result.media, attachment=result.name)
        self._send(status, json.dumps(result), 'application/json')

    def do_GET(self):
        if self.server.control is not None:
            return self._control_request()
        if not self._trusted_request():
            self._reject_untrusted()
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path in ('/', '/index.html'):
            self._send(200, PAGE, 'text/html')
        elif path == '/demo-report':
            try:
                self._send(200, _demo_report_html(), 'text/html', report=True)
            except Exception as exc:
                self._send(500, json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False), 'application/json')
        elif path in ('/report', '/report-artifact'):
            artifact_request = path == '/report-artifact'
            params = urllib.parse.parse_qs(parsed.query)
            try:
                path = _local_path((params.get('path') or [''])[0])
                target = path
                root = self.server.report_root
                if target.suffix.lower() != '.html' or (
                        not (root in target.parents if root else target.name == '诊断报告.html')):
                    raise ValueError('报告应为诊断报告.html 或位于 --report-root 内')
                page = Member(target)
                if artifact_request:
                    name = (params.get('file') or [''])[0]
                    if not _report_artifact(name):
                        raise ValueError('报告附件类型不受支持')
                    artifact = target.parent/name
                    content = Member(artifact).read()
                else:
                    report = page.read().decode('utf-8')
                    def artifact_link(match):
                        name = match[1]
                        if not _report_artifact(name):
                            return match[0]
                        query = urllib.parse.urlencode({'path': str(target), 'file': name})
                        return 'href="/report-artifact?'+query.replace('&', '&amp;')+'"'
                    report = re.sub(r'href="([^"]+)"', artifact_link, report)
            except FileNotFoundError:
                self._send(404, json.dumps({'ok': False, 'error': '未找到报告文件'}, ensure_ascii=False), 'application/json')
                return
            except (ValueError, OSError, RuntimeError):
                self._send(400, json.dumps({'ok': False, 'error': '无法读取此报告或附件，请检查目录和文件类型。'},
                                           ensure_ascii=False), 'application/json')
                return
            if artifact_request:
                kind = 'text/csv' if artifact.suffix == '.csv' else 'application/json'
                self._send(200, content, kind, attachment=Path(name).name)
            else:
                self._send(200, report, 'text/html', report=True)
        else:
            self._send(404, json.dumps({'ok': False, 'error': '未知路径'}, ensure_ascii=False), 'application/json')

    def do_POST(self):
        if self.server.control is not None:
            return self._control_request()
        if not self._trusted_request(check_origin=True):
            self._reject_untrusted()
            return
        path = self.path.split('?')[0]
        if path == '/api/export-zip':
            try:
                payload = _json_body(self)
                zip_result = api_export_zip(payload)
            except TimeoutError:
                self.close_connection = True
                self._send(408, json.dumps({'ok': False, 'error': '读取请求体超时'}, ensure_ascii=False),
                           'application/json')
                return
            except Exception as exc:
                self._send(400, json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False),
                           'application/json')
                return
            self._send(200, zip_result['bytes'], 'application/zip', attachment=zip_result['filename'])
            return
        handler = ROUTES.get(path)
        if handler is None:
            self._send(404, json.dumps({'ok': False, 'error': '未知接口'}, ensure_ascii=False),
                       'application/json')
            return
        try:
            payload = _json_body(self, portable_zip=path in ('/api/import-export', '/api/portable-review'))
            result = handler(payload)
            status = 200
        except TimeoutError:
            self.close_connection = True
            result, status = {'ok': False, 'error': '读取请求体超时'}, 408
        except Exception as exc:
            result = {'ok': False, 'error': str(exc)}
            status = 400
        self._send(status, json.dumps(result, ensure_ascii=False), 'application/json')


def _http_origin(value):
    if not value or re.search(r'[\s\\,/?#@]', value.split('://', 1)[-1]):
        return None
    try:
        url = urllib.parse.urlsplit(value)
        if url.scheme in ('http', 'https') and url.hostname and url.netloc:
            return url.scheme, url.hostname.lower(), url.port or (443 if url.scheme == 'https' else 80)
    except ValueError:
        pass
    return None


class StudioServer(ThreadingHTTPServer):
    control = None

    def server_close(self):
        if self.control is not None:
            self.control.close()
        super().server_close()


class IPv6Server(StudioServer):
    address_family = socket.AF_INET6


def _browser_listener(server_cls, host, port):
    # A host's dynamic range can include browser-blocked ports (e.g. 6669).
    # Only retry OS choices. Explicit ports also serve non-browser clients.
    blocked = {1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566,
               *range(6665, 6670), 6697, 10080}
    for _ in range(16):
        server = server_cls((host, port), Handler)
        if port or (server.server_port >= 1024 and server.server_port not in blocked):
            return server
        server.server_close()
    raise OSError("Cannot allocate a browser-compatible port")


def create_server(host='127.0.0.1', port=0, *, allow_remote=False, allow_origins=(), report_root=None,
                  local_control=False):
    host = host.removeprefix('[').removesuffix(']').lower()
    if local_control and (host not in LOOPBACK_HOSTS or allow_remote or allow_origins or report_root is not None):
        raise ValueError('本机控制服务仅允许独立回环监听，不能配置远程、额外来源或报告目录')
    if host not in LOOPBACK_HOSTS and not allow_remote:
        raise ValueError('非回环地址需要显式设置 --allow-remote')
    origins = {_http_origin(value) for value in allow_origins}
    if None in origins or (not allow_remote and any(origin[1] not in LOOPBACK_HOSTS for origin in origins)):
        raise ValueError('无效的 --allow-origin')
    root = Path(report_root).expanduser().resolve() if report_root else None
    if root is not None and not root.is_dir():
        raise ValueError('--report-root 必须是有效目录')
    server_cls = IPv6Server if ':' in host else StudioServer
    if local_control and host == 'localhost':
        # Bind a literal loopback even if local name resolution is misconfigured.
        host = '127.0.0.1'
    server = _browser_listener(server_cls, host, int(port))
    server.allowed_hosts = LOOPBACK_HOSTS | {host} | {origin[1] for origin in origins}
    server.allow_ip_hosts = allow_remote and host in ('0.0.0.0', '::', '')
    server.allowed_origins = origins
    server.report_root = root
    url_host = '127.0.0.1' if host in ('0.0.0.0', '') else '::1' if host == '::' else host
    server.url = 'http://{}:{}'.format('['+url_host+']' if ':' in url_host else url_host, server.server_port)
    if local_control:
        server.url = server.url.removesuffix(':80')
        server.control = LocalControl(server.url)
    return server


def start_server(host='127.0.0.1', port=0, **options):
    server = create_server(host, port, **options)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, server.url


def main(argv=None):
    parser = argparse.ArgumentParser(description='Auto-ConfoNMR 本地建项工作台')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--allow-remote', action='store_true', help='显式允许绑定非回环地址')
    parser.add_argument('--allow-origin', action='append', default=[], help='额外允许的完整 Origin，可重复指定')
    parser.add_argument('--report-root', type=Path, help='把服务端报告预览限制在此目录下的 .html')
    args = parser.parse_args(argv)
    try:
        server = create_server(args.host, args.port, allow_remote=args.allow_remote,
                               allow_origins=args.allow_origin, report_root=args.report_root)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    url = server.url
    print('建项工作台已启动：'+url)
    print('按 Ctrl+C 结束；所有计算仍由 project_console.py / 01_submit.sh 负责。')
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':  # pragma: no cover
    main()
