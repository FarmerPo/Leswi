"""HTTP framing and the loopback-only, round-authorized memory endpoint."""
import ipaddress
import json
import secrets
from http.server import BaseHTTPRequestHandler

from .memory_tools import ROUNDS


def handler_base(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def _allowed(self, query):
            host = (self.headers.get('Host') or '').split(':')[0]
            if host not in ('127.0.0.1', 'localhost'):
                return False
            given = self.headers.get('X-Leswi-Token') or (query.get('t') or [''])[0]
            return secrets.compare_digest(given, app.token)

        def _allowed_download(self, path, query):
            from .web_files import download_allowed
            return ((self.headers.get('Host') or '').split(':')[0] in ('127.0.0.1', 'localhost')
                    and download_allowed(app.token, path, query))

        def _send(self, code, body, kind='application/json; charset=utf-8', extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path != '/api/memory_tool':
                return self._post()
            if self.headers.get('Transfer-Encoding'):
                self.close_connection = True
                return self._send(403, {'text': '错误：没有翻记忆的权限。'})
            try:
                length = int(self.headers.get('Content-Length') or 0)
                if not 0 < length <= 65536:
                    raise ValueError()
                raw = self.rfile.read(length)
                # Drain the bounded body before closing, so Windows delivers the refusal instead of resetting TCP.
                host = (self.headers.get('Host') or '').split(':')[0]
                if (host not in ('127.0.0.1', 'localhost') or
                        not ipaddress.ip_address(self.client_address[0]).is_loopback or self.headers.get('Origin')):
                    self.close_connection = True
                    return self._send(403, {'text': '错误：没有翻记忆的权限。'})
                # The app token never authorizes this route; only an open round can.
                body = json.loads(raw.decode('utf-8'))
                if not isinstance(body, dict):
                    raise ValueError()
            except (ValueError, UnicodeError):
                self.close_connection = True
                return self._send(400, {'text': '错误：记忆工具请求格式不正确。'})
            return self._send(*ROUNDS.dispatch(body))

    return Handler
