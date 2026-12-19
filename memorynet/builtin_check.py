"""Does what ships with Leswi work on a computer that has nothing else (本体清单 B2, Codex review 2026-12-06)?
Run by a publish from the tested copy, with the published runtime and an empty data folder (LOCALAPPDATA pointed at
a fresh folder): every built-in plugin is listed without a problem, every built-in MCP server starts and lists
the tools its plugin.json names, and one whose plugin.json has a "check" does it once: the browser opens a page
served here on 127.0.0.1 (listing tools never loads the files a first page needs). Prints one JSON line
{'ok': bool, 'problems': [...], 'servers': {...}}; exit 1 if not ok.
"""
import http.server
import json
import pathlib
import sys
import threading

from . import mcp_client
from .paths import data_dir
from .plugins import Plugins, _read_manifest

MARK = 'leswi-builtin-check-7f3a'
PAGE = f'<!doctype html><title>{MARK}</title><p>{MARK}</p>'.encode('utf-8')


class _Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


def _fill(value, page):
    if isinstance(value, str):
        return value.replace('{page}', page)
    if isinstance(value, dict):
        return {k: _fill(v, page) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, page) for v in value]
    return value


def check():
    plugins = Plugins(data_dir() / 'plugins')
    listed_plugins = {p['id']: p for p in plugins.all() if p['builtin']}
    problems = [f"{p['name']}：{p['problem']}" for p in listed_plugins.values() if p['problem']]
    servers = {}
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = f'http://127.0.0.1:{server.server_address[1]}/'
    try:
        for pid, entry in plugins.mcp_servers().items():
            bridge = mcp_client.Bridge({pid: entry}).start()
            try:
                listed = {t['name'][len(f'{mcp_client.PREFIX}{pid}__'):] for t in bridge.tools}
                missing = sorted(set(entry['tools']) - listed)
                servers[pid] = sorted(listed)
                problems += bridge.problems
                if not bridge.problems and missing:
                    problems.append(f"插件 {pid} 没有列出这些工具：{'、'.join(missing)}")
                probe = (_read_manifest(pathlib.Path(listed_plugins[pid]['folder'])).get('check')
                         if pid in listed_plugins else None)
                if not bridge.problems and not missing and isinstance(probe, dict):
                    got = bridge.call(f"{mcp_client.PREFIX}{pid}__{probe['tool']}", _fill(probe.get('arguments') or {}, page),
                                      seconds=120)
                    if MARK not in got:
                        problems.append(f"插件 {pid} 第一次用 {probe['tool']} 没成功：{got[:300]}")
            finally:
                bridge.close()
    finally:
        server.shutdown()
        server.server_close()
    return {'ok': not problems, 'problems': problems, 'servers': servers}


if __name__ == '__main__':
    result = check()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result['ok'] else 1)
