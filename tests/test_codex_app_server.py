"""App-server wire protocol, fake subprocesses and disposable folders; no account access."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorynet import chapters, connector_codex, connectors, layers, progress, task_clock
from memorynet.attachments import Attachment
from memorynet.connector_codex import app_event
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from tests.test_build import Base
from tests.test_interjection_live import FakeInbox


SERVER = r'''
import json, os, pathlib, sys, time
def out(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)
def event(method, **params):
    out({'method': method, 'params': dict(threadId=thread, **params)})
requests = []
mode = os.environ.get('LESWI_FAKE_MODE', 'normal')
hooks = next((arg for arg in sys.argv if arg.startswith('hooks.PreToolUse=')), '')
thread = str(os.getpid()) if mode == 'continuity' else 'thread-1'
trace = pathlib.Path(os.environ['LESWI_FAKE_LOG'])
if mode == 'continuity':
    trace = trace.with_name('wire-' + thread + '.json')
turns = 0
for line in sys.stdin:
    request = json.loads(line)
    requests.append(request)
    trace.write_text(json.dumps(requests), encoding='utf-8')
    method, rid = request['method'], request.get('id')
    params = request.get('params', {})
    if method == 'initialize':
        out({'id': rid, 'result': {'userAgent': 'test'}})
    elif method == 'hooks/list' and hooks:
        command = json.JSONDecoder().raw_decode(hooks.split('command=', 1)[1])[0]
        hook = {'source': 'sessionFlags', 'enabled': True, 'command': command, 'matcher': 'Bash',
                'key': 'fake-guard', 'currentHash': 'fake-hash', 'eventName': 'preToolUse',
                'trustStatus': 'trusted' if any(arg.startswith('hooks.state=') for arg in sys.argv) else 'untrusted'}
        out({'id': rid, 'result': {'data': [{'hooks': [hook]}]}})
    elif method == 'config/read' and mode.startswith('prefix-'):
        features = {'multi_agent_v2': False} if mode == 'prefix-optout' else {}
        out({'id': rid, 'result': {'config': {'features': features, 'private': 'not-in-log'}}})
    elif method == 'thread/fork' and mode.startswith('prefix-'):
        if mode == 'prefix-old':
            out({'id': rid, 'error': {'code': -32601, 'message': 'no fork'}})
            continue
        seed = pathlib.Path(params['path'])
        trace.with_name('header.json').write_bytes(seed.read_bytes())
        thread = '00220022-0022-0022-0022-002200220022'
        info = dict(id=thread, ephemeral=mode != 'prefix-persistent', path=None, turns=[], cwd=params['cwd'],
                    cliVersion='0.177.4', modelProvider='openai', forkedFromId=params['threadId'])
        if mode == 'prefix-other': info['forkedFromId'] = thread
        if mode == 'prefix-history': info['turns'] = [{'id': 'other'}]
        out({'id': rid, 'result': dict(thread=info, model=params['model'], approvalPolicy=params['approvalPolicy'],
             approvalsReviewer='auto_review' if mode=='prefix-auto' else params['approvalsReviewer'],
             sandbox=dict(type='workspaceWrite' if mode=='prefix-write' else 'readOnly', networkAccess=False))})
    elif method == 'thread/start':
        event('thread/started', thread={'id': thread})
        out({'id': rid, 'result': {'thread': {'id': thread}, 'model': 'served-model'}})
    elif method == 'thread/inject_items':
        if mode in ('old-fork', 'bad-fork'):
            out({'id': rid, 'error': {'code': -32601 if mode=='old-fork' else -32603, 'message': 'no injection'}})
        else:
            out({'id': rid, 'result': {}})
    elif method == 'turn/start' and mode == 'continuity':
        turns += 1
        text = params['input'][0]['text']
        if turns > 1 and text.endswith('拒绝续接'):
            out({'id': rid, 'error': {'code': -32600, 'message': 'no thread'}})
            continue
        turn = {'id': f'turn-{turns}', 'status': 'inProgress'}
        out({'id': rid, 'result': {'turn': turn}})
        event('turn/started', turn=turn)
        if text.endswith('模拟压缩'):
            event('thread/compacted', turnId=turn['id'])
        event('item/completed', turnId=turn['id'], item={'id': 'answer', 'type': 'agentMessage', 'text': f'答复{turns}'})
        event('thread/tokenUsage/updated', turnId=turn['id'], tokenUsage={
            'total': {'inputTokens': turns * 30, 'cachedInputTokens': turns * 10, 'outputTokens': turns * 4}})
        event('turn/completed', turn=dict(turn, status='completed'))
        continue
    elif method == 'turn/start':
        out({'id': rid, 'result': {'turn': {'id': 'turn-1', 'status': 'inProgress'}}})
        event('turn/started', turn={'id': 'turn-1'})
        if mode == 'computer':
            def ask(rid, server='cua_repl', app='chrome.exe', name='Google Chrome', call=None, **overrides):
                env = 'local' if server == 'cua_repl' else None
                item = dict(type='mcpToolCall', id=rid, server=server, tool='js', environmentId=env,
                            pluginId='unified-computer-use@openai-bundled' if server == 'cua_repl' else None)
                event('item/started', turnId='turn-1', item=item)
                meta = dict(callId=call or rid, codex_approval_kind='mcp_tool_call', connector_id='computer-use',
                            tool_params={'app': app}, tool_params_display=[dict(name='app', value=name, display_name='App')],
                            persist=['session', 'always'], riskLevel='high')
                request = dict(threadId=thread, turnId='turn-1', serverName=server, environmentId=env,
                               message='Allow Codex to use '+name+'?', mode='form', _meta=meta,
                               requestedSchema={'type': 'object', 'properties': {}})
                request.update(overrides)
                out({'id': rid, 'method': 'mcpServer/elicitation/request', 'params': request})
                reply = json.loads(sys.stdin.readline())
                assert reply['id'] == rid
                requests.append(reply)
                event('item/completed', turnId='turn-1', item=item)
            ask('other', server='other')
            ask('old', turnId='turn-0')
            ask('wrong-thread', threadId='thread-2')
            ask('extra', requestedSchema={'type': 'object', 'properties': {'input': {'type': 'string'}}})
            ask('url', mode='url')
            ask('first')
            ask('expired', call='first')
            ask('remote', environmentId='remote')
            ask('malformed', app='fake\nchrome.exe')
            ask('again')
            ask('different', server='node_repl', app='notepad.exe', name='Notepad')
            trace.write_text(json.dumps(requests), encoding='utf-8')
        if mode == 'prefix-check':
            for typ in ('commandExecution', 'fileChange', 'permissions'):
                out({'id': typ, 'method': 'item/'+typ+'/requestApproval',
                     'params': {'threadId': thread, 'turnId': 'turn-1'}})
                decision = json.loads(sys.stdin.readline())
                assert decision['id'] == typ
                requests.append(decision)
            trace.write_text(json.dumps(requests), encoding='utf-8')
        if mode in ('project-read', 'project-write'):
            root = pathlib.Path(os.environ['LESWI_FAKE_PROJECT'])
            reading = mode == 'project-read'
            command = "Get-Content -LiteralPath '起点/像素车.md' -Encoding UTF8 -Tail 1"
            if not reading:
                command = "Set-Content -LiteralPath 'readme.txt' -Value changed"
            out({'id': 'approval', 'method': 'item/commandExecution/requestApproval',
                 'params': {'threadId': thread, 'turnId': 'turn-1', 'cwd': str(root),
                            'command': 'pwsh.exe -Command ' + json.dumps(command, ensure_ascii=False),
                            'commandActions': [{'type': 'unknown', 'command': command}]}})
            approval = json.loads(sys.stdin.readline())
            accepted = approval['result']['decision'] == 'accept'
            if accepted and not reading:
                (root / 'readme.txt').write_text('changed', encoding='utf-8')
            reply = ((root / '起点' / '像素车.md').read_text(encoding='utf-8') if reading else '假任务已修改文件')
            event('item/completed', turnId='turn-1', item={'id': 'answer', 'type': 'agentMessage',
                  'phase': 'final_answer', 'text': reply if accepted else '项目权限拒绝'})
            event('turn/completed', turn={'id': 'turn-1', 'status': 'completed'})
            continue
        event('item/started', item={'id': 'cmd', 'type': 'commandExecution', 'command': 'python -m unittest'})
        event('item/completed', item={'id': 'cmd', 'type': 'commandExecution', 'command': 'python -m unittest', 'exitCode': 0, 'aggregatedOutput': 'ok'})
        if mode == 'stream' or mode.startswith('wake-'):
            event('item/agentMessage/delta', turnId='old-turn', itemId='answer', delta='stale')
            event('item/agentMessage/delta', turnId='turn-1', itemId='answer', delta='do')
            deadline = time.monotonic() + 3
            while not trace.with_name('first-text').exists() and time.monotonic() < deadline:
                time.sleep(.01)
            assert trace.with_name('first-text').exists(), 'The first delta must be delivered before the final reply.'
            if mode == 'wake-eof':
                sys.exit(3)
            if mode == 'wake-failed':
                event('turn/completed', turn={'id': 'turn-1', 'status': 'failed',
                      'error': {'message': 'stream disconnected before completion'}})
                continue
            if mode == 'wake-terminal':
                event('error', turnId='turn-1', willRetry=False, error={'message': 'stream disconnected'})
                continue
            if mode == 'wake-recover':
                event('error', turnId='turn-1', willRetry=True, error={'message': 'Reconnecting'})
            event('item/agentMessage/delta', turnId='turn-1', itemId='answer', delta='ne')
        if mode == 'exit':
            sys.exit(3)
        if mode == 'hold':
            time.sleep(30)
        if mode in ('steer', 'reject', 'finish-before-ack'):
            continue
        if mode.startswith('draw'):
            root = pathlib.Path(os.environ['CODEX_HOME']) / 'generated_images'
            (root / 'thread-1').mkdir(parents=True)
            (root / 'other-thread').mkdir()
            for name in ('thread-1', 'other-thread'):
                (root / name / 'image.jpg').write_bytes(b'\xff\xd8\xff' + name.encode())
            if mode != 'draw':
                for name in ('other-thread', 'thread-1', 'thread-1'):
                    event('item/completed', turnId='turn-1', item={'id': name, 'type': 'imageGeneration',
                          'status': 'completed', 'savedPath': str(root / name / 'image.jpg')})
                deadline = time.monotonic() + 4
                while not trace.with_name('in-gallery').exists():
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Expected gallery entry before the text reply')
                    time.sleep(.01)
                if mode == 'draw-failure':
                    event('turn/completed', turn={'id': 'turn-1', 'status': 'failed', 'error': {'message': 'fake reply failure'}})
                    continue
    elif method == 'turn/steer':
        assert params['expectedTurnId'] == 'turn-1'
        assert params['threadId'] == 'thread-1'
        event('item/started', item={'id': 'edit', 'type': 'fileChange', 'changes': [{'path': 'a.py'}]})
        if mode == 'finish-before-ack':
            event('item/completed', item={'id': 'answer', 'type': 'agentMessage', 'text': 'done'})
            event('turn/completed', turn={'id': 'turn-1', 'status': 'completed'})
        time.sleep(.2)
        if mode == 'reject':
            out({'id': rid, 'error': {'code': -32600, 'message': 'no active turn'}})
        else:
            out({'id': rid, 'result': {'turnId': 'turn-1'}})
        if mode == 'finish-before-ack':
            continue
    else:
        continue
    if method not in ('turn/start', 'turn/steer'):
        continue
    event('item/completed', item={'id': 'note', 'type': 'agentMessage', 'text': 'working', 'phase': 'commentary'})
    event('item/completed', item={'id': 'answer', 'type': 'agentMessage', 'text': 'done', 'phase': 'final_answer'})
    event('thread/tokenUsage/updated', tokenUsage={'total': {'inputTokens': 30, 'cachedInputTokens': 10, 'outputTokens': 4}})
    event('turn/completed', turn={'id': 'turn-1', 'status': 'completed'})
'''


class AppServerTests(unittest.TestCase):
    def run_server(self, mode='normal', inbox=None, project=False, images=(), drawn=None, journal=None, cancelled=None, on_text=None):
        temp = tempfile.TemporaryDirectory(prefix='leswi-app-server-')
        self.addCleanup(temp.cleanup)
        self.root = root = pathlib.Path(temp.name)
        script = root / 'server.py'
        script.write_text(SERVER, encoding='utf-8')
        member = CLIConnector('codex', exe='codex.exe', model='asked-model', timeout=5)
        self.receipts, self.activities, self.arguments = [], [], []
        token = progress.INBOX.set(inbox)
        def cli_args(exe, args, stdin=True):
            self.arguments = args
            self.assertFalse(stdin)
            return [sys.executable, '-I', str(script)] + args
        try:
            with patch.dict(os.environ, {'LESWI_FAKE_MODE': mode, 'LESWI_FAKE_LOG': str(root / 'wire.json'),
                                         'CODEX_HOME': str(root / 'codex')}), \
                    patch.object(CLIConnector, 'workdir', return_value=root), \
                    patch.object(connectors, 'cli_args', side_effect=cli_args):
                prompt = layers.Layered('身份', '地点', [], '开工')
                if mode.startswith('prefix-'):
                    prefix = connector_codex.CachePrefix('00110011-0011-0011-0011-001100110011', str(root), member.model, member.model)
                    prompt = prompt._with(forked=True, guarded_prefix=True, codex_prefix=prefix)._with(tail='分支密文')
                if mode.endswith('-fork'):
                    prompt = prompt._with(forked=True, tail='正文[并行任务]引用'+'独立任务'+str(root), sample_at=len('正文[并行任务]引用'))
                self.text = member.send(prompt,
                    project=root if project else None, read=root, images=images, drawn=drawn,
                    progress=self.activities.append, usage=lambda *r: self.receipts.append(r),
                    journal=journal, cancelled=cancelled, on_text=on_text)
        finally:
            progress.INBOX.reset(token)
        return json.loads((root / 'wire.json').read_text(encoding='utf-8'))

    def test_computer_use_without_a_foreground_gate_is_declined(self):
        wire = self.run_server('computer')
        replies = [r['result']['action'] for r in wire if 'method' not in r]
        self.assertEqual(replies, ['decline'] * 11)

    def test_cache_identity_only_for_a_known_ephemeral_foreground(self):
        key = '00110011-0011-0011-0011-001100110011'
        info = dict(id=key, sessionId=key, ephemeral=True, cwd='project', cliVersion='0.177.4',
                    historyMode='paginated', modelProvider='openai')
        def identify(model=None, **fields):
            return connector_codex._prefix_identity(dict(thread=dict(info, **fields), model='model'), 'project', model)
        self.assertEqual(identify().served, 'model')
        self.assertEqual(identify('model').session, key)
        self.assertIsNone(identify('changed'))
        for diff in (dict(id='other'), dict(id='bad', sessionId='bad'), dict(ephemeral=False), dict(cwd='other'),
                     dict(path='private'), dict(historyMode='legacy'), dict(cliVersion='new'), dict(modelProvider='other')):
            self.assertIsNone(identify(**diff))

    @patch.object(connector_codex, 'by_key', return_value=False)
    def test_read_fork_uses_metadata_only_and_cannot_approve(self, _):
        wire = self.run_server('prefix-check')
        fork, = [p['params'] for p in wire if p.get('method') == 'thread/fork']
        self.assertTrue(fork['ephemeral'])
        self.assertEqual((fork['sandbox'], fork['approvalsReviewer']), ('read-only', 'user'))
        self.assertFalse(pathlib.Path(fork['path']).exists())
        header = json.loads((self.root/'header.json').read_bytes())
        self.assertEqual(header['type'], 'session_meta')
        meta = header['payload']
        self.assertEqual(set(meta), {'id','session_id','originator','cli_version','timestamp','cwd','source','model_provider','memory_mode'})
        self.assertEqual(meta['session_id'], '00110011-0011-0011-0011-001100110011')
        self.assertEqual(meta['id'], fork['threadId'])
        self.assertNotEqual(meta['session_id'], meta['id'])
        self.assertEqual(meta['cwd'], '.')
        for text in ('身份', '地点', '开工', '分支密文', 'not-in-log'):
            self.assertNotIn(text, json.dumps(header, ensure_ascii=False))
        turn, = [p['params'] for p in wire if p.get('method') == 'turn/start']
        self.assertIn('分支密文', turn['input'][0]['text'])
        self.assertNotIn(turn['threadId'], (meta['session_id'], meta['id']))
        self.assertEqual([p['result']['decision'] for p in wire if 'result' in p], ['decline', 'decline'])
        self.assertEqual(wire[-1]['error']['code'], -32601)
        self.assertEqual(len(self.receipts), 1)

    @patch.object(connector_codex, 'by_key', return_value=False)
    def test_read_fork_rejects_unverified_session_before_user_input(self, _):
        for mode in ('persistent', 'other', 'history', 'auto', 'write'):
            with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError, '只读权限'):
                self.run_server('prefix-' + mode)
            wire = json.loads((self.root/'wire.json').read_bytes())
            self.assertNotIn('turn/start', [p.get('method') for p in wire])

    @patch.object(connector_codex, 'by_key', return_value=False)
    def test_fork_setup_fallback_only_once_and_never_for_writers(self, _):
        for mode, writing in [('prefix-old', False), ('prefix-optout', False), ('prefix-skip', True)]:
            wire = self.run_server(mode, project=writing)
            methods = [p.get('method') for p in wire]
            self.assertEqual(methods.count('thread/fork'), int(mode == 'prefix-old'))
            self.assertEqual(methods.count('turn/start'), 1)
            start, = [p['params'] for p in wire if p.get('method') == 'thread/start']
            self.assertEqual(start['approvalPolicy'], 'never')
            self.assertEqual(start['sandbox'], 'danger-full-access' if writing else 'read-only')

    def test_worker_sends_one_turn_after_complete_history_or_missing_method(self):
        with patch.object(connector_codex, '_fork_environment', return_value='环境'):
            for mode in ('text-fork', 'old-fork'):
                wire = self.run_server(mode, project=True)
                self.assertEqual([m['method'] for m in wire][-3:], ['thread/start','thread/inject_items','turn/start'])
                shared, = wire[-2]['params']['items']
                self.assertEqual(shared['role'], 'user')
                self.assertEqual(shared['content'], [{'type':'input_text', 'text':'开工正文[并行任务]引用'}])
                inputs = wire[-1]['params']['input']
                self.assertEqual(inputs[-1], {'type':'text', 'text':'独立任务'+str(self.root)+'环境'})
                self.assertEqual(len(inputs), 2 if mode=='old-fork' else 1)
                self.assertEqual(len(self.receipts), 1)
            with self.assertRaisesRegex(RuntimeError, 'no injection'):
                self.run_server('bad-fork', project=True)
            wire = json.loads((self.root/'wire.json').read_text('utf8'))
            self.assertNotIn('turn/start', [m['method'] for m in wire])

    def test_optional_write_counter_is_differenced_only_with_a_baseline(self):
        counts = connector_codex._token_counts
        total = dict(inputTokens=100, cachedInputTokens=40, outputTokens=4)
        before, first = counts(dict(total, cacheWriteInputTokens=15), {})
        self.assertEqual(first['cache_write_input_tokens'], 15)
        second = dict(inputTokens=180, cachedInputTokens=90, outputTokens=8)
        self.assertEqual(counts(dict(second, cacheWriteInputTokens=22), before)[1],
                         dict(input_tokens=80,cached_input_tokens=50,output_tokens=4,cache_write_input_tokens=7))
        for bad in (None, -1, 8, 46, 500, 1.5, True):
            delta = counts(dict(second, cacheWriteInputTokens=bad), before)[1]
            self.assertEqual(delta, dict(input_tokens=80,cached_input_tokens=50,output_tokens=4))
        absent, _ = counts(total, {})
        self.assertNotIn('cache_write_input_tokens', counts(dict(second, cacheWriteInputTokens=24), absent)[1])
        self.assertEqual(counts(dict(total, cacheWriteInputTokens=0), {})[1]['cache_write_input_tokens'], 0)

    def test_native_chat_delivers_first_text_before_the_reply_is_complete(self):
        pieces = []
        def receive(piece):
            pieces.append(piece)
            if piece == 'do':
                (self.root / 'first-text').touch()
        self.run_server('stream', on_text=receive)
        self.assertEqual(pieces, ['do', 'ne'])
        self.assertEqual(self.text, 'done')
        self.assertTrue((self.root / 'first-text').is_file())

    def test_sleep_does_not_time_out_the_same_turn_and_confirmed_disconnects_end_it(self):
        for mode in ('wake-recover', 'wake-eof', 'wake-failed', 'wake-terminal'):
            slept = 0

            def receive(piece):
                nonlocal slept
                if piece == 'do':
                    slept = 679 * 60
                    (self.root / 'first-text').touch()

            with self.subTest(mode=mode), patch.object(task_clock, 'sleep_seconds', side_effect=lambda: slept), \
                    patch.object(connector_codex, 'time', SimpleNamespace(monotonic=lambda: time.monotonic() + slept)):
                if mode == 'wake-recover':
                    wire = self.run_server(mode, on_text=receive)
                    self.assertEqual(self.text, 'done')
                    self.assertEqual(sum(request['method'] == 'turn/start' for request in wire), 1)
                else:
                    with self.assertRaisesRegex(progress.WakeTurnInterrupted, '唤醒后.*(?:连接已关闭|stream disconnected)'):
                        self.run_server(mode, on_text=receive)

    def test_handshake_permissions_images_usage_and_final_reply(self):
        for write in (False, True):
            with self.subTest(write=write):
                wire = self.run_server(project=write, images=[('a.jpg', b'\xff\xd8\xff', 'jpg')])
                self.assertEqual([r['method'] for r in wire[:4]], ['initialize', 'initialized', 'thread/start', 'turn/start'])
                thread, turn = wire[2]['params'], wire[3]['params']
                self.assertEqual(thread['cwd'], str(self.root))
                self.assertEqual(thread['sandbox'], 'danger-full-access' if write else 'read-only')
                self.assertEqual(thread['approvalPolicy'], 'never')
                self.assertTrue(thread['ephemeral'])
                self.assertIn('身份', thread['developerInstructions'])
                self.assertEqual(thread['model'], 'asked-model')
                self.assertEqual(turn['input'][0], {'type': 'text', 'text': '开工'})
                image = pathlib.Path(turn['input'][1]['path'])
                self.assertEqual(turn['input'][1]['type'], 'localImage')
                self.assertFalse(image.exists())
                self.assertEqual(self.text, 'done')
                self.assertEqual(self.activities, ['运行命令'])
                self.assertEqual(self.receipts, [({'input_tokens': 30, 'cached_input_tokens': 10, 'output_tokens': 4}, 'served-model')])
                self.assertIn('app-server', self.arguments)
                self.assertNotIn('exec', self.arguments)

    def test_steer_is_sent_once_and_acknowledged_once(self):
        for mode in ('steer', 'finish-before-ack'):
            with self.subTest(mode=mode):
                inbox = FakeInbox([('r1', '改用方案二')])
                wire = self.run_server(mode, inbox)
                steer = [r for r in wire if r['method'] == 'turn/steer']
                self.assertEqual(len(steer), 1)
                self.assertEqual(steer[0]['params']['input'][0]['text'], progress.INTERJECTION + '改用方案二')
                self.assertEqual(inbox.got, ['r1'])

    def test_steer_includes_picture_bytes(self):
        import base64
        from tests.test_attachments import PNG
        inbox = FakeInbox([('r1', '看图', [('参考.png', PNG, 'png')])])
        wire = self.run_server('steer', inbox)
        turn, = [r['params'] for r in wire if r['method'] == 'turn/steer']
        self.assertEqual(turn['input'], [{'type': 'text', 'text': progress.INTERJECTION + '看图'},
                                         {'type': 'image', 'url': 'data:image/png;base64,' + base64.b64encode(PNG).decode()}])
        self.assertEqual(inbox.got, ['r1'])

    def test_rejected_steer_remains_in_existing_inbox(self):
        inbox = FakeInbox([('r1', '改用方案二')])
        self.run_server('reject', inbox)
        self.assertEqual(inbox.got, [])
        self.assertEqual(inbox.take(), [('r1', '改用方案二')])

    def test_slow_work_record_does_not_delay_sending_the_interjection(self):
        inbox, sent = FakeInbox([]), []
        owner = self
        class Journal:
            def event(self, source, raw):
                if sent or json.loads(raw).get('type') != 'item.started':
                    return
                inbox.items.append(('r1', '改用方案二'))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    try:
                        requests = json.loads((owner.root / 'wire.json').read_text(encoding='utf-8'))
                        if any(r['method'] == 'turn/steer' for r in requests):
                            sent.append(True)
                            return
                    except (OSError, ValueError):
                        pass
                    time.sleep(.01)
                owner.fail('保存工作记录时插话也必须能够送出')
        self.run_server('steer', inbox, journal=Journal())
        self.assertEqual(sent, [True])
        self.assertEqual(inbox.got, ['r1'])

    def test_drawing_collects_only_its_own_thread_and_does_not_take_interjections(self):
        drawn, inbox = [], FakeInbox([('r1', '工作插话')])
        wire = self.run_server('draw', inbox, drawn=drawn)
        self.assertEqual(wire[2]['params']['sandbox'], 'read-only')
        self.assertIn('features.image_generation=true', self.arguments)
        self.assertNotIn("web_search='live'", self.arguments)
        self.assertEqual(len(drawn), 1)
        self.assertEqual(drawn[0][1], b'\xff\xd8\xffthread-1')
        self.assertTrue((self.root / 'codex/generated_images/other-thread/image.jpg').exists())
        self.assertFalse((self.root / 'codex/generated_images/thread-1').exists())
        self.assertEqual(inbox.got, [])

    def test_journal_and_progress_get_the_existing_event_format(self):
        class Journal:
            def __init__(self):
                self.events = []
            def event(self, source, raw):
                self.events.append((source, json.loads(raw)))
        journal = Journal()
        self.run_server(journal=journal)
        command = next(e['item'] for _, e in journal.events if e.get('type') == 'item.completed' and e['item']['type'] == 'command_execution')
        self.assertEqual((command['aggregated_output'], command['exit_code']), ('ok', 0))
        self.assertEqual(app_event({'method': 'item/completed', 'params': {'item': {'type': 'mcpToolCall', 'id': 'm', 'server': 'memory', 'tool': 'memory_search'}}})['item']['type'], 'mcp_tool_call')

    def test_exit_and_cancellation_keep_usage_and_leave_interjection_pending(self):
        with self.assertRaisesRegex(RuntimeError, '完成确认'):
            self.run_server('exit')
        self.assertEqual(len(self.receipts), 1)
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaisesRegex(RuntimeError, '已停止'):
            self.run_server(cancelled=cancelled)
        self.assertEqual(len(self.receipts), 1)


class CodexContinuityTests(Base):
    def test_computer_use_requires_a_local_decision_for_each_app(self):
        self.stub_checkpoints()
        member = CLIConnector('codex', exe=sys.executable, model='fixture', timeout=10)
        chat = self.make({'codex': member})
        self.addCleanup(chat.codex_chats.close)
        chat.set_power('codex', True)
        script = self.root / 'server.py'
        script.write_text(SERVER, encoding='utf-8')
        trace = self.root / 'wire.json'
        env = dict(os.environ, LESWI_FAKE_MODE='computer', LESWI_FAKE_LOG=str(trace), CODEX_HOME=str(self.root / 'home'))
        with (patch.object(member, 'env', return_value=env),
              patch.object(connectors, 'cli_args', side_effect=lambda _exe, args, **_: [sys.executable, '-I', str(script), *args]),
              patch.object(chat, 'confirm_computer_use', create=True, side_effect=[True, False, False, True]) as ask):
            for first, other in [('accept', 'decline'), ('decline', 'accept')]:
                result = chat.send('@Codex 操作一下应用', targets=['codex'])['codex']
                self.assertEqual(result.get('text'), 'done', result)
                replies = [r for r in json.loads(trace.read_text(encoding='utf-8')) if 'method' not in r]
                self.assertEqual([r.get('result') for r in replies],
                                 [dict(action=a, content={} if a == 'accept' else None, _meta=None)
                                  for a in ['decline'] * 5 + [first] + ['decline'] * 3 + [first, other]])
            self.assertEqual([c.args[1:3] for c in ask.call_args_list],
                             [('Google Chrome', 'chrome.exe'), ('Notepad', 'notepad.exe')] * 2)
            chat.set_power('codex', False)
            result = chat.send('@Codex 只看一下', targets=['codex'])['codex']
            self.assertEqual(result.get('text'), 'done', result)
            self.assertEqual(ask.call_count, 4)
            replies = [r for r in json.loads(trace.read_text(encoding='utf-8')) if 'method' not in r]
            self.assertEqual([r['result']['action'] for r in replies], ['decline'] * 11)

    def test_project_read_reply_is_saved_and_finishes_while_real_writes_show_host_check(self):
        member = CLIConnector('codex', exe=sys.executable, model='fixture', timeout=10)
        chat = self.make({'codex': member})
        self.addCleanup(chat.codex_chats.close)
        chat.set_power('codex', True)
        sample = self.project / '起点' / '像素车.md'
        sample.parent.mkdir()
        sample.write_text('假的像素车基准', encoding='utf-8')
        script = self.root / 'server.py'
        script.write_text(SERVER, encoding='utf-8')
        checking, resume = threading.Event(), threading.Event()
        sent = []

        def snapshot(label):
            if label == '改动后':
                checking.set()
                if not resume.wait(10):
                    raise RuntimeError('测试未释放存档核对')
            return label

        shadow = SimpleNamespace(available=True, skipped=[], unsaved=[], snapshot=snapshot,
                                 changes=lambda *_: {'added': [], 'deleted': [], 'modified': ['readme.txt']})
        chat.on_event = lambda kind, data: sent.append(data) if kind == 'reply' else None
        env = dict(os.environ, LESWI_FAKE_MODE='project-read', LESWI_FAKE_PROJECT=str(self.project),
                   LESWI_FAKE_LOG=str(self.root / 'wire.json'), CODEX_HOME=str(self.root / 'codex-home'))
        with (patch.object(member, 'env', return_value=env),
              patch.object(connectors, 'cli_args', side_effect=lambda _exe, args, **_: [sys.executable, '-I', str(script), *args]),
              patch('memorynet.changes.Shadow', return_value=shadow) as checkpoint):
            # Explicit permission to read and write is retained. The read itself must not acquire a checkpoint.
            first = chat.send('@Codex 看一下起点里的像素车基准', targets=['codex'], lane='车厢')['codex']
            self.assertEqual(first.get('text'), '假的像素车基准', first)
            checkpoint.assert_not_called()
            with patch.object(member, 'env', return_value=dict(env, LESWI_FAKE_MODE='project-write')):
                with ThreadPoolExecutor(max_workers=1) as executor:
                    result = executor.submit(chat.send, '@Codex 更新项目说明', targets=['codex'], lane='车厢')
                    try:
                        self.assertTrue(checking.wait(10))
                        now = chat.progress_state()['executions'][0]
                        self.assertEqual(now['activity'], '已收到回复，正在核对项目改动')
                        self.assertIsNone(now['pulse'])
                    finally:
                        resume.set()
                    second = result.result(10)['codex']
            self.assertEqual(second.get('text'), '假任务已修改文件', second)

        self.assertEqual([row['text'] for row in sent], [first['text'], second['text']])
        for row, saved in zip(chat.progress_state()['executions'], (second, first), strict=True):
            self.assertEqual((row['status'], row['reply_id']), ('完成', saved['id']))
            self.assertIsNotNone(row['ended'])
            self.assertEqual(chapters.lane_of(chat.net, saved['id']), '车厢')
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), 'changed')
        self.assertFalse(chat.busy_members())

    def test_generated_picture_reaches_the_gallery_before_the_turn_ends(self):
        member = CLIConnector('codex', exe=sys.executable, model='fixture', timeout=6)
        chat = self.make({'codex': member}, project=False)
        self.addCleanup(chat.codex_chats.close)
        chat.gallery.thumbnailer = lambda _: b'thumbnail'
        script = self.root / 'server.py'
        script.write_text(SERVER, encoding='utf-8')
        for mode in ('draw-live', 'draw-failure'):
            with self.subTest(mode=mode):
                directory = self.root / mode
                directory.mkdir()
                ready = directory / 'in-gallery'
                prior = {item['id'] for item in chat.gallery.all()}
                early = []

                def observe(kind, data):
                    if kind == 'gallery_ready':
                        self.assertEqual(data['lane'], mode)
                        item, = [item for item in chat.gallery.all() if item['id'] not in prior]
                        self.assertIsNone(item['reply'])
                        self.assertEqual(chat.gallery.picture(item['id'])[0], b'\xff\xd8\xffthread-1')
                        early.append(item['id'])
                        ready.touch()

                chat.on_event = observe
                with patch.dict(os.environ, {'LESWI_FAKE_MODE': mode, 'LESWI_FAKE_LOG': str(directory / 'wire.json'),
                                             'CODEX_HOME': str(directory)}), \
                        patch.object(member, 'workdir', return_value=directory), \
                        patch.object(connectors, 'cli_args', return_value=[sys.executable, '-I', str(script)]):
                    result = chat.send('@Codex 画一张图', lane=mode)['codex']
                item_id, = early
                item, = [item for item in chat.gallery.all() if item['id'] not in prior]
                self.assertEqual(item['id'], item_id)
                self.assertTrue((directory / 'generated_images/other-thread/image.jpg').is_file())
                if mode == 'draw-live':
                    self.assertEqual(chat.gallery.for_reply(result['id']), [item])
                    self.assertEqual(chat.files_for(result['id']), [])
                else:
                    self.assertIn('fake reply failure', result['error'])
                    self.assertIsNone(item['reply'])

    def test_solo_chat_reuses_only_its_lane_and_falls_back_with_full_bookmarks(self):
        member = CLIConnector('codex', exe=sys.executable, model='fixture', timeout=6)
        chat = self.make({'codex': member}, project=False)
        other = GroupChat(self.root / 'other', members={'codex': member}, models=chat.models, autosave_seconds=3600).start()
        other.release_home = chat.release_home
        self.addCleanup(lambda: (other._stop_calls(), other.caretaker.stop(save=False), other.net.db.close()))
        heading = '之前聊过的：'
        a = '第 31 章：我放了蓝册'
        b = '第 42 章：用户放了红册'
        updated = '第 31 章：我换了蓝册的位置'
        side = '第 51 章：分支的书签'
        outside = '第 61 章：另一个空间的书签'
        chosen = {'开场': (31, a), '换话题': (42, b), '回来': (31, a),
                  '带图': (31, a), '模拟压缩': (31, updated), '压缩后再问': (31, updated), '拒绝续接': (31, updated),
                  '分支': (51, side), '另一空间': (61, outside)}

        def prepare(text, _members, _original):
            number, book = chosen[text]
            layout = SimpleNamespace(bookmark_groups=[(heading, {number: book})])
            return {'codex': layers.memory_payload(chapters.join_memory('固定的身份页', heading + '\n' + book), (),
                                                    layout)}

        script = self.root / 'server.py'
        script.write_text(SERVER, encoding='utf-8')
        env = dict(os.environ, LESWI_FAKE_MODE='continuity', LESWI_FAKE_LOG=str(self.root / 'wire.json'),
                   CODEX_HOME=str(self.root / 'codex-home'))
        launches = []
        paid = {'pxilab': {'url': 'http://127.0.0.1:1/', 'token': '', 'tools': [], 'approve': True,
                           'paid': True, 'label': 'PixelLab', 'when': 'always'}}

        def cli_args(_exe, args, stdin=False):
            launches.append(args)
            return [sys.executable, '-I', str(script)]

        for room in (chat, other):
            self.addCleanup(room.codex_chats.close)
            room.caretaker.chapters.online = None
            room.memory_tool_url = lambda: 'http://127.0.0.1:1/'
            self.enterContext(patch.object(room, '_prepare', side_effect=prepare))
            self.enterContext(patch.object(room, 'mcp_servers_for', return_value=paid))
        chat.net.record('user', '用户原话标记')
        chat.net.record('ai', '成员原话标记', member='codex')
        with patch.object(member, 'env', return_value=env), patch.object(connectors, 'cli_args', side_effect=cli_args):
            def send(room, text, lane='', attachments=()):
                return room.send(text, targets=['codex'], lane=lane, attachments=attachments)['codex']['text']
            self.assertEqual(send(chat, '开场'), '答复1')
            chat.net.record('ai', '中间的群聊', member='gpt')
            self.assertEqual(send(chat, '换话题'), '答复2')
            self.assertEqual(send(chat, '回来'), '答复3')
            from tests.test_attachments import PictureListTests
            picture = PictureListTests.png(23)
            self.assertEqual(send(chat, '带图', attachments=[Attachment('参考图.png', picture, 'png')]), '答复4')
            [pending] = [entry[0] for entry in chat.codex_chats.idle.values()]
            [folder] = pending.image_folders
            self.assertEqual((pathlib.Path(folder.name) / 'image-1.png').read_bytes(), picture)
            self.assertEqual(send(chat, '模拟压缩'), '答复5')
            self.assertFalse(pathlib.Path(folder.name).exists())
            self.assertEqual(send(chat, '压缩后再问'), '答复1')
            self.assertEqual(send(chat, '拒绝续接'), '答复1')
            self.assertEqual(send(chat, '分支', lane='side'), '答复1')
            self.assertEqual(send(other, '另一空间'), '答复1')

        self.assertEqual(len(launches), 5)
        for args in launches:
            self.assertFalse(any('mcp_servers.pxilab.' in arg for arg in args))
            self.assertIn('mcp_servers.leswi-plugin-catalog.required=true', args)
            self.assertFalse(any(arg.startswith('mcp_servers.pxilab.url=') for arg in args))
            self.assertTrue(any(arg.startswith('mcp_servers.leswi-plugin-catalog.command=') for arg in args))
            self.assertTrue(any(arg.startswith('mcp_servers.leswi-memory.') for arg in args))
        traces = [json.loads(path.read_text(encoding='utf-8')) for path in self.root.glob('wire-*.json')]
        def turns(trace):
            return [req['params']['input'][0]['text'] for req in trace if req['method'] == 'turn/start']
        main = next(trace for trace in traces if len(turns(trace)) == 5)
        first, second, revisited, pictured, changed = turns(main)
        inputs = [req['params']['input'] for req in main if req['method'] == 'turn/start']
        self.assertIn('带图', pictured)
        self.assertEqual([[x['type'] for x in items] for items in inputs],
                         [['text'], ['text'], ['text'], ['text', 'localImage'], ['text']])
        self.assertEqual(len({req['params']['threadId'] for req in main if req['method'] == 'turn/start'}), 1)
        developer = next(req['params']['developerInstructions'] for req in main if req['method'] == 'thread/start')
        self.assertIn('固定的身份页', developer)
        self.assertIn('PixelLab', developer)
        self.assertNotIn(a, developer)
        self.assertIn(a, first)
        self.assertRegex(first, r'我(?:（[^）]+）)?：成员原话标记')
        self.assertIn('用户原话标记', first)
        self.assertIn('中间的群聊', second)
        self.assertIn(b, second)
        self.assertNotIn('中间的群聊', revisited)
        self.assertIn('[本轮相关] 第 31 章', revisited)
        self.assertNotIn(a, revisited)
        self.assertIn('第 31 章书签更新，以本轮为准。\n' + updated, changed)
        self.assertNotIn('本轮交付文件夹：', developer)
        self.assertEqual(len({round.split('本轮交付文件夹：')[1].split('（')[0] for round in (first, second, revisited, pictured, changed)}), 5)
        recovery = next(trace for trace in traces if len(turns(trace)) == 2)
        self.assertIn(updated, turns(recovery)[0])
        full = next(trace for trace in traces if len(turns(trace)) == 1 and '拒绝续接' in turns(trace)[0])
        fallback = next(req['params']['developerInstructions'] for req in full if req['method'] == 'thread/start')
        self.assertNotIn(updated, fallback)
        self.assertIn(updated, turns(full)[0])
        self.assertIn('固定的身份页', fallback)
        for marker in (side, outside):
            wire = next(str(trace) for trace in traces if marker in str(trace))
            self.assertNotIn(updated, wire)
            self.assertNotIn('成员原话标记', wire)
        usage = chat.net.db.execute("SELECT hit, miss, output FROM usage_ledger WHERE member='codex' ORDER BY id").fetchall()
        self.assertEqual([tuple(row) for row in usage], [(10, 20, 4)] * 8)


if __name__ == '__main__':
    unittest.main()
