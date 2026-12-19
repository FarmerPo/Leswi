"""Scripted CLI tool selection; the MCP process and HTTP requests are real."""
import json
import pathlib
import re
import sys
import tomllib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet.mcp_client import Bridge


def scripted(text):
    """The test's request is the JSON at the start of the prompt; the software may add lines after it (the delivery
    instruction every call carries since 2026-11-14)."""
    return json.JSONDecoder().raw_decode(text.lstrip())[0]


args = sys.argv[1:]
settings = {}
for i, arg in enumerate(args[:-1]):
    if arg != '-c':
        continue
    value = tomllib.loads(args[i + 1])
    def merge(target, source):
        for key, item in source.items():
            if isinstance(item, dict):
                merge(target.setdefault(key, {}), item)
            else:
                target[key] = item
    merge(settings, value)
rpc = 'app-server' in args
if rpc:
    for raw in sys.stdin.buffer:
        message = json.loads(raw)
        method, rid = message['method'], message.get('id')
        if method == 'initialize':
            print(json.dumps({'id': rid, 'result': {}}), flush=True)
        elif method == 'thread/start':
            print(json.dumps({'id': rid, 'result': {'thread': {'id': 'memory-thread'}}}), flush=True)
        elif method == 'turn/start':
            request = scripted(message['params']['input'][0]['text'])
            print(json.dumps({'id': rid, 'result': {'turn': {'id': 'turn-1'}}}), flush=True)
            break
else:
    request = scripted(sys.stdin.buffer.read().decode('utf-8'))
claude = '--mcp-config' in args
if claude:  # Claude: a config file, and the memory tools must be allowed to run without asking
    allowed = args[args.index('--allowedTools') + 1].split(',')
    if 'mcp__leswi-memory' not in allowed or '--strict-mcp-config' not in args:
        sys.exit(4)
    config = json.loads(pathlib.Path(args[args.index('--mcp-config') + 1]).read_text(encoding='utf-8'))
    entry = config['mcpServers']['leswi-memory']
else:
    entry = settings['mcp_servers']['leswi-memory']
entry.update(approve=True, tools=[], when='always', note='')
bridge = Bridge({'leswi-memory': entry}).start()
try:
    if request.get('tools'):
        page = '\n'.join(bridge.call('mcp__leswi-memory__' + name, json.dumps(args, ensure_ascii=False))
                         for name, args in request['tools'])
    elif request.get('calls'):
        page = '\n'.join(bridge.call('mcp__leswi-memory__memory_search', '{"query":"测试"}')
                         for _ in range(request['calls']))
    else:
        page = bridge.call('mcp__leswi-memory__memory_open', json.dumps({'chapter': request['chapter']}))
    cursor = re.search(r'接着翻：(工\d+(?::\d+){1,2})', page)
    if cursor:
        page += '\n' + bridge.call('mcp__leswi-memory__memory_open', json.dumps({'chapter': cursor[1]}))
    if request.get('fail'):
        sys.exit(3)
    if claude:
        print(json.dumps({'type': 'result', 'result': page, 'usage': {'input_tokens': 10, 'output_tokens': 4}},
                         ensure_ascii=False))
    elif rpc:
        print(json.dumps({'method': 'item/completed', 'params': {'threadId': 'memory-thread', 'item': {
            'type': 'agentMessage', 'id': 'answer', 'text': page}}}), flush=True)
        print(json.dumps({'method': 'thread/tokenUsage/updated', 'params': {'threadId': 'memory-thread',
            'tokenUsage': {'total': {'inputTokens': 10, 'cachedInputTokens': 0, 'outputTokens': 4}}}}), flush=True)
        print(json.dumps({'method': 'turn/completed', 'params': {'threadId': 'memory-thread',
            'turn': {'id': 'turn-1', 'status': 'completed'}}}), flush=True)
    else:
        pathlib.Path(args[args.index('--output-last-message') + 1]).write_text(page, encoding='utf-8')
        print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 4}}))
finally:
    bridge.close()
