"""Expose the bounded tool catalog to native CLI MCP clients."""
import json
import os
import pathlib
import sys
import threading

if not __package__:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = 'memorynet'

from .mcp_client import Bridge
from .tool_catalog import APPROVAL_TOOL, CALL_TOOL, DEFINITION_LIMIT, ENTRIES, GET_TOOL, Catalog


def tool_list(servers):
    tools = [{'name': entry['name'], 'description': entry['description'], 'inputSchema': entry['parameters']}
             for entry in ENTRIES]
    if any(not entry['approve'] for entry in servers.values()):
        tools.append({**tools[-1], 'name': APPROVAL_TOOL,
                      'description': '调用需要运行器确认的插件工具。先用 get_tool_instructions 查定义。'})
    return tools


def text_result(text):
    return {'content': [{'type': 'text', 'text': text}], 'isError': text.startswith('错误：')}


class Server:
    def __init__(self, manifest):
        settings = json.loads(pathlib.Path(manifest).read_text(encoding='utf-8'))
        self.servers = settings['servers']
        for entry in self.servers.values():
            for field in ('env', 'secrets'):
                entry[field] = {key: os.environ.pop(var) for key, var in entry[field].items()}
        self.bridge = Bridge(self.servers, settings['cache'] or None)
        self.catalog = None
        self.cancelled = threading.Event()
        self.call_lock, self.output_lock = threading.Lock(), threading.Lock()

    def run(self, method, arguments):
        if method not in (GET_TOOL, CALL_TOOL, APPROVAL_TOOL):
            return text_result('错误：没有这个插件入口。')
        if self.catalog is None:
            self.bridge.start()
            self.catalog = Catalog(self.bridge.tools, self.bridge.call_raw, self.cancelled)
        if method == GET_TOOL:
            text = self.catalog.run_now(method, arguments)
            if self.bridge.problems and text.startswith(('错误：本轮没有', '没有找到', '没有更多')):
                text = (text + '\n' + '\n'.join(self.bridge.problems))[:DEFINITION_LIMIT]
            return text_result(text)
        name, data, problem = self.catalog.resolve(CALL_TOOL, arguments)
        if problem:
            return text_result(problem)
        plugin = name.split('__', 2)[1]
        if self.servers[plugin]['approve'] != (method == CALL_TOOL):
            return text_result('错误：请使用这个插件对应的调用入口。')
        result, note = self.catalog.run_with_note(name, data)
        result = text_result(result) if isinstance(result, str) else result.model_dump(
            mode='json', by_alias=True, exclude_none=True)
        if note:
            result['content'].append({'type': 'text', 'text': note})
        return result

    def answer(self, ident, **payload):
        line = json.dumps({'jsonrpc': '2.0', 'id': ident, **payload}, ensure_ascii=False).encode('utf-8')
        with self.output_lock:
            sys.stdout.buffer.write(line + b'\n')
            sys.stdout.buffer.flush()

    def call(self, ident, params):
        with self.call_lock:
            if self.cancelled.is_set():
                return
            try:
                result = self.run(params.get('name'), params.get('arguments') or {})
            except Exception as exc:
                result = text_result(f'错误：插件暂时不可用（{type(exc).__name__}）。')
            if not self.cancelled.is_set():
                self.answer(ident, result=result)

    def handle(self, request):
        if not isinstance(request, dict) or 'id' not in request:
            return
        ident, method, params = request['id'], request.get('method'), request.get('params') or {}
        if method == 'tools/call':
            threading.Thread(target=self.call, args=(ident, params), daemon=True).start()
        elif method == 'initialize':
            version = params.get('protocolVersion') or '2025-03-26'
            self.answer(ident, result={'protocolVersion': version, 'capabilities': {'tools': {}},
                                       'serverInfo': {'name': 'leswi-plugin-catalog', 'version': '1'}})
        elif method == 'tools/list':
            self.answer(ident, result={'tools': tool_list(self.servers)})
        elif method == 'ping':
            self.answer(ident, result={})
        else:
            self.answer(ident, error={'code': -32601, 'message': '没有这个 MCP 操作。'})

    def serve(self):
        try:
            for line in sys.stdin.buffer:
                try:
                    request = json.loads(line)
                except ValueError:
                    self.answer(None, error={'code': -32700, 'message': 'JSON 格式错误。'})
                    continue
                for item in request if isinstance(request, list) else [request]:
                    self.handle(item)
        finally:
            self.cancelled.set()
            self.bridge.close()


if __name__ == '__main__':
    Server(sys.argv[1]).serve()
