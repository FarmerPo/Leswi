"""The round's project folder as a local web address (roadmap 79; 2026-11-06 plugins first).

Leswi only serves the files: a loopback server per project, under a random path, the same file checks as the
project tools. Opening, clicking, running scripts and screenshots are the browser plugin's (Playwright MCP in
mcp.json), which every member's shell has; Leswi's own Edge driver was deleted with this change.
"""
import atexit
import mimetypes
import os
import pathlib
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit


class Preview:
    def __init__(self, root, port=0):
        from .gpt_tools import ProjectTools
        self.files = ProjectTools(root, read_only=True)
        if not self.files.root.is_dir():
            raise ValueError('预览项目文件夹不存在。')
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.closed = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def handle(self):
                try:
                    super().handle()
                except ConnectionError:
                    pass  # a browser closes speculative connections when it is shut down

            def log_message(self, *args):
                pass

            def do_GET(self):
                if urlsplit(self.path).path == '/favicon.ico':  # every browser asks; a 403 read as a page error
                    self.send_response(204)
                    self.end_headers()
                    return
                origin = self.headers.get('Origin')  # browsers send it for some same-origin resources
                if origin and origin != owner.origin:
                    self.send_error(403, explain='拒绝其他网页访问')
                    return
                if (self.headers.get('Host') != f'127.0.0.1:{owner.server.server_port}'
                        or not urlsplit(self.path).path.startswith('/' + owner.token + '/')):
                    self.send_error(403, explain='预览地址不正确')
                    return
                try:
                    rel = unquote(urlsplit(self.path).path[len(owner.token) + 2:]) or 'index.html'
                    file = owner.files._path(rel)
                    if file.is_dir():
                        file = owner.files._path(file / 'index.html')
                    data = file.read_bytes()
                except (ValueError, OSError):
                    self.send_error(404, explain='没有这个项目文件')
                    return
                mime = mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
                if file.suffix in ('.js', '.mjs'):
                    mime = 'text/javascript'
                self.send_response(200)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.end_headers()
                self.wfile.write(data)

        try:
            self.server = ThreadingHTTPServer(('127.0.0.1', int(port)), Handler)
        except OSError:
            if not port:
                raise
            self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.url = self.origin + '/' + self.token + '/'
        self.serving = threading.Thread(target=self.server.serve_forever, daemon=True, name='leswi-preview')
        self.serving.start()

    def info(self):
        return {'project': str(self.files.root), 'url': self.url}

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
        self.server.shutdown()
        self.server.server_close()
        self.serving.join(timeout=5)


_sessions = {}
_lock = threading.RLock()


def session(project, port=0):
    key = os.path.normcase(str(pathlib.Path(project).resolve()))
    with _lock:
        if key not in _sessions or _sessions[key].closed:
            _sessions[key] = Preview(key, port)
        return _sessions[key]


def active(project):
    key = os.path.normcase(str(pathlib.Path(project).resolve()))
    with _lock:
        return key in _sessions and not _sessions[key].closed


def stop(project=None):
    key = os.path.normcase(str(pathlib.Path(project).resolve())) if project else None
    with _lock:
        sessions = [_sessions.pop(k) for k in list(_sessions) if key is None or key == k]
    for item in sessions:
        item.close()


def instruction(project, *, english=False):
    url = session(project).info()['url']
    if english:
        return (f'\n[Local preview] This round’s project is available at {url}. Append the page path, for example '
                f'{url}index.html. Use the browser plugin to open, click, run scripts, and take screenshots. '
                'Screenshots appear for the user and are recorded in the work log.')
    return (f'\n[本地网址] 本轮任务目录已开成本地网址：{url}（网页路径接在后面，如 {url}index.html）。'
            '打开、点击、执行脚本、截图用浏览器插件；截图会显示给用户，也记进工作过程。')


atexit.register(stop)
