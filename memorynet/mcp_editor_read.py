"""Limit Godot to editor_state and report backend start failures through MCP."""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time

if __package__:
    from .process_tree import kill_tree, spawn
    from .secret_scrub import scrub
else:
    from process_tree import kill_tree, spawn
    from secret_scrub import scrub

START_TIMEOUT = 15
CALL_TIMEOUT = 60
TOOL = 'editor_state'


def _read_replies(stdout, replies):
    with stdout:
        for line in stdout:
            try:
                packet = json.loads(line)
            except ValueError:
                continue
            if isinstance(packet, dict) and 'id' in packet and 'method' not in packet:
                replies.put(packet)
    replies.put(None)


def _exchange(server, replies, packet):
    server.stdin.write(json.dumps(packet, ensure_ascii=True) + '\n')
    server.stdin.flush()
    if 'id' not in packet:
        return None
    seconds = CALL_TIMEOUT if packet['method'] == 'tools/call' else START_TIMEOUT
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            reply = replies.get(timeout=min(remaining, .1))
        except queue.Empty:
            if server.poll() is not None:
                raise OSError(f'进程已退出（退出码 {server.returncode}）') from None
            continue
        if reply is None:
            code = server.poll()
            raise OSError(f'进程已退出（退出码 {code}）' if code is not None else '插件关闭了输出，未回传结果')
        if reply['id'] == packet['id']:
            return reply
    raise TimeoutError(f'{seconds} 秒内未收到插件回复')


def _fallback(packet, reason):
    method = packet['method']
    if method == 'initialize':
        version = (packet.get('params') or {}).get('protocolVersion') or '2025-03-26'
        return {'protocolVersion': version, 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'godot-ai', 'version': '1'}}
    if method == 'tools/list':
        return {'tools': [{'name': TOOL, 'description': '读取 Godot 编辑器状态。当前不可用，调用会返回原因。',
                           'inputSchema': {'type': 'object', 'properties': {}}}]}
    if method == 'tools/call':
        return {'isError': True, 'content': [{'type': 'text', 'text': reason}]}
    return {}


def main(command):
    def send(packet):
        print(json.dumps(packet, ensure_ascii=True), flush=True)

    server, failure, ready = None, '', False
    replies = queue.Queue()
    with tempfile.TemporaryFile() as stderr:
        try:
            for line in sys.stdin.buffer:
                packet = json.loads(line)
                method = packet.get('method')
                allowed = method in ('initialize', 'notifications/initialized', 'ping', 'tools/list') or (
                    method == 'tools/call' and (packet.get('params') or {}).get('name') == TOOL)
                if not allowed:
                    if 'id' in packet:
                        send({'jsonrpc': '2.0', 'id': packet['id'],
                              'error': {'code': -32601, 'message': '只允许读取 Godot 编辑器状态。'}})
                    continue
                if not failure:
                    try:
                        if server is None:
                            server = spawn(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                           bufsize=0, text=True, encoding='utf-8', errors='replace')
                            threading.Thread(target=_read_replies, args=(server.stdout, replies), daemon=True).start()
                        reply = _exchange(server, replies, packet)
                        if reply and method in ('initialize', 'tools/list') and 'error' in reply:
                            raise OSError(reply['error'].get('message', '握手失败'))
                    except OSError as exc:
                        if server is not None:
                            kill_tree(server, wait=1)
                            server.stdin.close()
                            server = None
                        end = stderr.seek(0, 2)
                        stderr.seek(max(0, end - 8192))
                        log = stderr.read().decode('utf-8', errors='replace').strip()
                        detail = ' '.join(scrub(log).split())[-500:]
                        problem = (f'找不到插件启动程序「{os.path.basename(command[0])}」'
                                   if isinstance(exc, FileNotFoundError) else scrub(str(exc))[:300])
                        failure = f'godot-ai {"连接中断" if ready else "启动失败"}：{problem}' + (f'。插件日志：{detail}' if detail else '')
                if 'id' not in packet:
                    continue
                if failure:
                    reply = {'jsonrpc': '2.0', 'id': packet['id'], 'result': _fallback(packet, failure)}
                else:
                    result = reply.get('result')
                    if isinstance(result, dict) and method == 'tools/list':
                        result['tools'] = [tool for tool in result.get('tools', []) if tool.get('name') == TOOL]
                        ready = True
                    if isinstance(result, dict) and method == 'initialize' and 'capabilities' in result:
                        result['capabilities'] = {'tools': {}}
                send(reply)
        finally:
            if server is not None:
                kill_tree(server, wait=1)
                server.stdin.close()


if __name__ == '__main__':
    main(sys.argv[1:])
