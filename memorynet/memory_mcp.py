"""The memory net as an MCP plugin for Claude and Codex (memory_tools.py says why).

A thin stdio plugin: each call is forwarded to the running Leswi over its local service, which answers it with
GroupChat.fulfil for the member and round the token belongs to. The plugin itself reads nothing: no database, no
files, no keys.

Standard library only (2026-11-19: importing the official SDK took 0.7 s of a 1.1-2 s start, paid by Claude and
Codex every round; the plugin's own work takes 0.04 s). It speaks the few MCP messages a tools-only server needs:
newline-delimited JSON-RPC on stdin/stdout, initialize, ping, tools/list and tools/call.

Run: python memory_mcp.py [folder]   with LESWI_MEMORY_URL and LESWI_MEMORY_TOKEN set by Leswi per round.
(The folder argument is the old SDK location; it is accepted and ignored.)
"""
import importlib.util
import json
import os
import pathlib
import sys
import threading
import types
import urllib.error
import urllib.request

# Load only the tool package, without importing memorynet's storage facade.
_package = types.ModuleType('leswi_memory')
_package.__path__ = [str(pathlib.Path(__file__).parent)]
sys.modules[_package.__name__] = _package
_spec = importlib.util.spec_from_file_location('leswi_memory.memory_tools', pathlib.Path(__file__).with_name('memory_tools.py'))
TOOLS = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = TOOLS
_spec.loader.exec_module(TOOLS)
URL, TOKEN = os.environ.get('LESWI_MEMORY_URL', ''), os.environ.get('LESWI_MEMORY_TOKEN', '')
SCOPE = os.environ.get('LESWI_MEMORY_SCOPE', '')
ENGLISH = os.environ.get('LESWI_MEMORY_ENGLISH') == '1'
# Newest first; a client asking for another version gets the newest and decides itself (MCP lifecycle rules).
VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
_out = threading.Lock()


def forward(name, arguments):
    if not URL or not TOKEN:
        return '错误：这一轮没有接上 Leswi 的记忆网。'
    body = json.dumps({'token': TOKEN, 'name': name, 'arguments': arguments}, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(URL, body, {'Content-Type': 'application/json'})
    try:
        limit = TOOLS.REVIEW_TEST_SECONDS + 10 if name == TOOLS.RUN_PROJECT_TESTS else 60
        with urllib.request.urlopen(request, timeout=limit) as response:
            return json.loads(response.read().decode('utf-8')).get('text', '')
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode('utf-8')).get('text') or '错误：记忆工具请求被拒绝。'
        except (ValueError, UnicodeError):
            return '错误：记忆工具请求被拒绝。'
    except Exception as exc:
        return f'错误：记忆网暂时连不上（{type(exc).__name__}）。'


def send(message):
    data = json.dumps(message, ensure_ascii=False).encode('utf-8') + b'\n'
    with _out:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def call(ident, params):
    name, arguments = params.get('name'), params.get('arguments') or {}
    text = forward(name, arguments) if name in TOOLS.REGISTRY.tools else '错误：没有这个记忆工具：' + str(name)
    send({'jsonrpc': '2.0', 'id': ident, 'result': {'content': [{'type': 'text', 'text': text}], 'isError': False}})


def handle(message):
    """One request or notification; notifications (no id) and responses get no answer."""
    if not isinstance(message, dict) or 'method' not in message or 'id' not in message:
        return
    ident, method, params = message['id'], message['method'], message.get('params') or {}
    if method == 'tools/call':
        threading.Thread(target=call, args=(ident, params), daemon=True).start()  # one slow lookup holds no other
        return
    if method == 'initialize':
        asked = params.get('protocolVersion')
        result = {'protocolVersion': asked if asked in VERSIONS else VERSIONS[0], 'capabilities': {'tools': {}},
                  'serverInfo': {'name': 'leswi-memory', 'version': '1'}}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': [{'name': t['name'], 'description': t['description'], 'inputSchema': t['parameters']}
                            for t in TOOLS.offered_tools(home=SCOPE == 'home', life=SCOPE == 'life',
                                                         review=SCOPE in ('review', 'plan-review', 'fork-review'), planner=SCOPE in ('plan', 'plan-review'),
                                                         forked=SCOPE in ('fork', 'fork-review'), english=ENGLISH)]}
    else:
        send({'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32601, 'message': 'Method not found: ' + str(method)}})
        return
    send({'jsonrpc': '2.0', 'id': ident, 'result': result})


def main():
    for raw in sys.stdin.buffer:
        if not raw.strip():
            continue
        try:
            message = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeError):
            send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})
            continue
        for one in message if isinstance(message, list) else [message]:
            handle(one)


if __name__ == '__main__':
    main()
