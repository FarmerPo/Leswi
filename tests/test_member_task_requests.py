"""Exercise both CLI wire formats with isolated child processes in place of paid services."""
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from memorynet import attachments, claude_memory, connectors, deliveries, layers, mcp_list, memory_cli, memory_tools
from memorynet.member_tasks import ForkMaterial
from tests.test_build import Base
from tests.test_attachments import PNG


CLI = r'''
import base64, json, os, re, sys
from pathlib import Path

root, provider = Path(__file__).parent, sys.argv[1]
uid = str(os.getpid())
codex = provider == 'codex'
turn = 0
injected = []
def out(**data):
    print(json.dumps(data), flush=True)
def event(method, **params):
    out(method=method, params=dict(threadId=uid, turnId=str(turn), **params))
def answer(text, images):
    data = dict(pid=uid, system=system, text=text, images=images, cwd=str(Path.cwd()), write=write)
    data['order'] = [b['type'] for b in blocks]
    if codex:
        data.update(config=config, actual_cwd=actual_cwd, parts=blocks, injected=len(injected))
        data['limits'] = [flag for flag in sys.argv if flag in (
            'features.multi_agent=false', 'features.multi_agent_v2=false', 'mcp_servers.leswi-memory.required=true')]
    else:
        data['limits'] = sys.argv[sys.argv.index('--disallowedTools')+1].split(',') if '--disallowedTools' in sys.argv else []
        data['auto'] = json.loads(sys.argv[sys.argv.index('--settings')+1])['autoMemoryEnabled']
        assert data['auto'] == (os.environ.get('CLAUDE_CODE_DISABLE_AUTO_MEMORY') != '1')
    (root / f'call-{uid}-{turn}.json').write_text(json.dumps(data), encoding='utf8')
    if '[并行结果]' in text:
        return '统一汇报。<交给>{"成员":"无人","做什么":"不要执行"}</交给>'
    if '[并行任务]' in text:
        i = re.search('制作第([0-9])份', text)[1]
        if write:
            Path(i + '.txt').write_text(i, encoding='utf8')
        return '交付第' + i + '份。<交给>{"成员":"无人","做什么":"不要执行"}</交给>'
    if '前台继续' in text:
        return '仍在前台。'
    if '[附件资料，共' not in text:
        key = re.search(r'(附件\d+-\d+) ·', text)[1]
        return '<取附件>' + json.dumps({'文件':key}) + '</取附件>'
    if len(images) == 1:
        return (root / 'take').read_text(encoding='utf8')
    if codex:
        event('item/completed', item=dict(type='commandExecution', id='read', command='rg 编号 sample',
              aggregatedOutput='查到的配色是松绿', exitCode=0))
    else:
        out(type='assistant', message={'content':[dict(type='tool_use', name='Read', id='read', input={'file_path':'sample'})]})
        out(type='user', message={'content':[dict(type='tool_result', tool_use_id='read', content='查到的配色是松绿')]})
    jobs = [{'编号':str(i), '成员':provider, '做什么':'制作第%d份'%i, **(
            {'只读': True} if (root / 'readonly').exists() and i == 2 else {'文件':[str(i)+'.txt']})} for i in range(3)]
    return '开始分工。<分工>' + json.dumps(jobs) + '</分工>'

for line in sys.stdin.buffer:
    msg = json.loads(line)
    if not codex:
        if msg['type'] == 'control_request' and msg['request_id']=='project_guard':
            assert msg['request']['hooks']['PreToolUse'][0]['matcher']=='Write|Edit|Bash|PowerShell'
            out(type='control_response',response=dict(request_id='project_guard',subtype='success'))
        if msg['type'] != 'user':
            continue
        turn += 1
        system = Path(sys.argv[sys.argv.index('--append-system-prompt-file')+1]).read_text(encoding='utf8')
        write = '--dangerously-skip-permissions' in sys.argv
        assert '--no-session-persistence' in sys.argv
        if not write and '--permission-prompt-tool' not in sys.argv:
            assert '--tools=Read,Glob,Grep,WebSearch,WebFetch,ToolSearch' in sys.argv
        if '--permission-prompt-tool' in sys.argv and '[并行任务]' in str(msg['message']):
            asked = json.loads(sys.argv[sys.argv.index('--settings')+1])['permissions']['ask']
            for name in ('Write', 'Edit', 'Bash', 'PowerShell'):
                assert name in asked
                for subtype in ('hook_callback', 'can_use_tool'):
                    out(type='control_request', request_id=name, request=dict(subtype=subtype,
                        callback_id='project_guard', input={'tool_name': name}))
                    response=json.loads(sys.stdin.buffer.readline())['response']['response']
                    if subtype=='hook_callback':
                        assert response['hookSpecificOutput']['permissionDecision']=='deny'
                    else:
                        assert response['behavior']=='deny'
        blocks = msg['message']['content']
        texts = [b['text'] for b in blocks if b['type']=='text' and not b['text'].startswith('图片：')]
        result = answer(''.join(texts), [b['source']['data'] for b in blocks if b['type']=='image'])
        out(type='result', session_id=uid, result=result, usage={'input_tokens':20,'output_tokens':2})
        continue
    method, ident, params = msg['method'], msg.get('id'), msg.get('params', {})
    if method == 'initialize':
        out(id=ident, result={})
    elif method == 'hooks/list':
        arg = next(a for a in sys.argv if a.startswith('hooks.PreToolUse='))
        command = json.JSONDecoder().raw_decode(arg.split('command=', 1)[1])[0]
        hook = dict(source='sessionFlags', enabled=True, command=command, matcher='Bash', eventName='preToolUse',
                    key='local', currentHash='test', trustStatus='trusted')
        out(id=ident, result={'data':[{'hooks':[hook]}]})
    elif method == 'thread/start':
        assert params['ephemeral']
        config, actual_cwd = params.get('config', {}), params['cwd']
        system, write = params['developerInstructions'], params['sandbox']=='danger-full-access'
        out(id=ident, result={'thread':{'id':uid}, 'model':'fixture'})
    elif method == 'thread/inject_items':
        assert params['threadId']==uid and not turn and not injected and write
        shared, = params['items']
        assert shared['type']=='message' and shared['role']=='user'
        for b in shared['content']:
            assert b['type'] in ('input_text','input_image')
            injected.append(dict(type='text',text=b['text']) if b['type']=='input_text' else dict(type='image',url=b['image_url']))
        out(id=ident,result={})
    elif method == 'turn/start':
        assert params['threadId']==uid
        turn += 1
        out(id=ident, result={'turn':{'id':str(turn)}})
        blocks = injected + params['input']
        text = ''.join(b['text'] for b in blocks if b['type']=='text')
        result = answer(text, [base64.b64encode(Path(b['path']).read_bytes()).decode() if b['type']=='localImage'
                              else b['url'].split(',',1)[1] for b in blocks if b['type'] in ('localImage', 'image')])
        event('item/completed', item={'id':'answer','type':'agentMessage','text':result})
        event('thread/tokenUsage/updated', tokenUsage={'total':{'inputTokens':20*turn,'outputTokens':2*turn}})
        event('turn/completed', turn={'id':str(turn),'status':'completed'})
'''


class MemberTaskRequests(Base):
    def exercise(self, provider, mixed=False, plain=False):
        from memorynet.watch import _png
        first, second = (_png(), _png((2, 4, 6))) if plain else (PNG, PNG+b'2')
        script = self.root / 'cli.py'
        script.write_text(CLI, encoding='utf8')
        if mixed:
            (self.root / 'readonly').touch()
        connector = connectors.CLIConnector(provider, exe=sys.executable, model='fixture', timeout=10)
        connector.managed_memory = True
        self.enterContext(patch.dict(claude_memory._CHECKS, {claude_memory.fingerprint(sys.executable): (True, True)}))
        connector.workdir = lambda: self.root
        env = {k: os.environ[k] for k in ('SystemRoot', 'TEMP', 'TMP') if k in os.environ}
        connector.env = lambda: dict(env, CODEX_HOME=str(self.root / 'fake-home'))
        self.enterContext(patch.object(connectors.CLIConnector, 'by_key', False))
        self.enterContext(patch.object(connectors, 'cli_args', lambda exe, args, **kw:
                                        [sys.executable, '-I', '-B', str(script), provider, *args]))
        room = self.make({provider: connector, 'other': self.fake('claude')})
        self.addCleanup(room.codex_chats.close)
        self.addCleanup(room.claude_chats.close)
        self.stub_checkpoints()
        room.set_mode('free')
        room.set_all_power(True)
        room.memory_tool_url = lambda: 'http://127.0.0.1:1/'
        events = []
        room.on_event = lambda kind, data: events.append((kind, data))
        source = room.net.record('user', '当轮翻到的编号是丁七', lane='资料')
        room._keep_files(source, [('补充图.png', second)])
        (self.root / 'take').write_text(f'<取图>{{"图":["图{source}-1"],"原图":true}}</取图>', encoding='utf8')
        room.net.record('user', '样品用双线圆边', lane='制作')
        sessions, scopes = [], []
        plugin = memory_cli.plugin

        @contextmanager
        def capture(tools, channel):
            with plugin(tools, channel) as config:
                entry = room._task_entry(provider)
                sessions.append((entry, tools))
                planning = bool(entry.get('parallel_plan'))
                # A worker is offered the planner's list, so the cached prefix holds.
                self.assertEqual('manage_work' in {t['name'] for t in tools.tools}, planning or tools.forked)
                if tools.forked:
                    if entry.get('progress_job'):
                        self.assertIn('[同批其他项]', tools.run('manage_work', {}))
                    self.assertIn('并行任务不能调用', tools.run('manage_work', {'action': 'stop'}))
                    for name in ('note_self', 'handoff', 'open_item'):
                        self.assertIn('并行任务不能调用', tools.run(name, {}))
                self.assertEqual(config['leswi-memory']['env'].get('LESWI_MEMORY_SCOPE') in ('plan', 'plan-review'), planning)
                if entry.get('parallel_plan') and len(sessions) == 1:
                    status, result = channel.dispatch({'name': 'memory_originals', 'arguments': {'ids': [source]},
                                                       'token': config['leswi-memory']['env']['LESWI_MEMORY_TOKEN']})
                    self.assertEqual(status, 200)
                    self.assertIn('编号是丁七', result['text'])
                yield config

        def args(*a, **kw):
            scopes.append(claude_memory.SCOPE.get())
            return original(*a, **kw)

        original = connectors.CLIConnector.args
        self.enterContext(patch.object(connectors.CLIConnector, 'args', args))
        self.enterContext(patch.object(memory_cli, 'plugin', capture))
        self.enterContext(patch.object(room.net, 'own_space', '临时空间', create=True))
        files = [attachments.from_bytes('样品.txt', ('细节用铜扣' + '甲'*6000).encode()),
                 attachments.from_bytes('样品.png', first)]
        reply = room.send('@' + connector.label + ' 按样品分三批。', lane='制作', attachments=files)
        self.assertNotIn('error', reply[provider], str(reply)[:800])
        end = time.monotonic()+20
        while (room.assignment_jobs or room.space_holds) and time.monotonic() < end:
            time.sleep(.02)
        self.assertFalse(room.assignment_jobs or room.space_holds, str(events)[-1000:])
        self.assertIn('仍在前台', room.send('@' + connector.label + ' 前台继续', lane='制作')[provider]['text'])
        calls = [json.loads(p.read_text(encoding='utf8')) for p in self.root.glob('call-*.json')]
        branches = [c for c in calls if '[并行任务]' in c['text']]
        summaries = [c for c in calls if '[并行结果]' in c['text']]
        self.assertEqual(len(branches), 3, str(events)[-1200:])
        self.assertEqual(len(summaries), 1)
        self.assertEqual([d['text'] for k, d in events if k == 'reply' and '统一汇报' in d['text']], ['统一汇报。'])
        summary = summaries[0]
        self.assertFalse(summary['write'])
        self.assertNotIn('不要执行', summary['text'])
        for i in range(3):
            self.assertEqual(summary['text'].count(f'交付第{i}份'), 1)
        front = next(c for c in calls if '前台继续' in c['text'])
        plan = next(c for c in calls if '按样品分三批' in c['text'] and len(c['images']) == 2 and c not in branches+summaries)
        self.assertEqual(front['pid'], plan['pid'])
        for field, minimum in [('system', 1100), ('text', 6100)]:
            columns = zip(*(c[field] for c in [plan, *branches, summary]))
            prefix = plan[field][:next((i for i, col in enumerate(columns) if len(set(col)) > 1), None)]
            self.assertGreaterEqual(len(prefix), minimum, (field, len(prefix), plan[field][len(prefix):][:90],
                                                           branches[0][field][len(prefix):][:90]))
            if field == 'text':
                self.assertIn('细节用铜扣', prefix)
                self.assertNotIn('leswi-input-', prefix)
        self.assertIn('open_item', plan['system'])
        for c in branches + summaries:  # the worker is the planner: same fixed instructions, same cache
            # An isolated writer sees her copy in place of the project, as a single member's scoped change does.
            # An isolated writer sees her copy in place of the project, as a single member's scoped change does.
            self.assertEqual(c['system'].replace(c['cwd'], str(self.project)) if c['write'] else c['system'], plan['system'])
        for c in calls:
            if provider == 'codex':
                optimized = c in branches and c['write'] and os.name == 'nt'
                self.assertEqual(c['injected'], 3 if optimized and plain else 0)
                if optimized:
                    self.assertEqual(c['actual_cwd'], c['cwd'])
                    if plain:
                        self.assertEqual(c['order'], ['text', 'image', 'image', 'text'])
                        self.assertIn('细节用铜扣', c['parts'][0]['text'])
                        self.assertNotIn('[并行任务]', c['parts'][0]['text'])
                        self.assertIn('[并行任务]', c['parts'][-1]['text'])
                        self.assertIn(c['cwd'], c['parts'][-1]['text'])
                    else:
                        self.assertEqual(c['order'], ['text', 'localImage', 'localImage'])
                    self.assertEqual(c['config'], {'include_environment_context': False})
                    self.assertRegex(c['text'], r'Windows · PowerShell · \d{4}-\d\d-\d\d UTC[+-]\d{4}')
                else:
                    self.assertNotIn('include_environment_context', c['config'])
                    self.assertNotIn('Windows · PowerShell ·', c['text'])
            if provider == 'claude' and c in branches:
                self.assertEqual(c['order'], ['text', 'text', 'image', 'text', 'image', 'text'])
            if provider == 'codex' and c in branches + summaries:
                self.assertEqual(c['limits'], ['mcp_servers.leswi-memory.required=true'])
            else:
                self.assertFalse(c['limits'])
            for tag in ('<附图>', '<重发附件>'):
                self.assertIn(tag, c['system'])
            self.assertIn('write_delivery_file', c['system'])
        if provider == 'claude':
            self.assertTrue(front['auto'] and plan['auto'])
            self.assertFalse(any(c['auto'] for c in branches+[summary]))
        self.assertNotIn('查到的配色是松绿', front['text'])
        self.assertNotIn('编号是丁七', front['text'])
        self.assertEqual(len({c['pid'] for c in branches+[summary, front]}), 5)
        self.assertTrue(all(t.closed for _, t in sessions))
        writers = [c for c in branches if c['write']]
        self.assertEqual(len(writers), 2 if mixed else 3)
        for c in writers:
            # A branch is the lead: same text, same real project, no private copy (user 2026-12-15).
            self.assertEqual(Path(c['cwd']), self.project)
            self.assertNotIn('独立副本', c['text'])
            self.assertIn('直接在项目里改', c['text'].partition('[并行任务]')[2])
            i = re.search('制作第([0-9])份', c['text'])[1]
            self.assertEqual((self.project / f'{i}.txt').read_text(encoding='utf8'), i)
        if mixed:
            self.assertFalse((self.project / '2.txt').exists())
        for pattern, group in [(r'本轮交付文件夹：([^（]+)', branches+[summary]),
                               (r'本轮实验文件夹：([^（]+)', writers),
                               (r' · ([^\n]+样品.txt)', branches+[summary])]:
            paths = {Path(re.search(pattern, c['text'])[1]) for c in group}
            self.assertEqual(len(paths), len(group))
            self.assertTrue(all(not p.exists() for p in paths))
        self.assertEqual(len({c['text'].partition('[并行任务]')[0] for c in branches}), 1)
        for c in branches+[summary]:
            self.assertEqual(c['images'], plan['images'])
            self.assertEqual(len(set(c['images'])), 2)
            self.assertEqual(c['text'].count('leswi-input-'), 1)
            self.assertEqual(c['text'].count('leswi-delivery-'), 1)
            for piece in ('样品用双线圆边', '按样品分三批', '细节用铜扣', '编号是丁七', '查到的配色是松绿'):
                self.assertIn(piece, c['text'])
            # The planner's grants stay in the text; memory_tools refuses them when a worker calls.
            self.assertIn('open_item', c['system'])
            self.assertIn('不再分工', c['text'].partition('[并行任务]')[2] or '不再分工')
            if not c['write']:
                self.assertNotIn('本轮实验文件夹：', c['text'])
        self.assertEqual(sum(scope is None for scope in scopes), 4)
        planned = [[t['name'] for t in tools.tools] for entry, tools in sessions if entry.get('parallel_plan')]
        for entry, tools in sessions:
            if tools.forked:  # the planner's list, so the cached prefix holds; actions are refused when called
                self.assertIn([t['name'] for t in tools.tools], planned)
            elif not entry.get('parallel_plan'):
                self.assertFalse(memory_tools.ACTIONS.intersection(t['name'] for t in tools.tools))

    def test_codex_three_writers_shared_plain_pngs(self):
        self.exercise('codex', plain=True)

    def test_codex_environment_requires_an_isolated_writer_and_an_explicit_path(self):
        from memorynet.connector_codex import _fork_environment
        connector = connectors.CLIConnector('codex')
        connector.forked = True
        options = dict(write=True, one_shot=True, gate=None, resumed=False, draw=False)
        for override in (dict(write=False), dict(one_shot=False), dict(gate=object()), dict(resumed=True), dict(draw=True)):
            self.assertFalse(_fork_environment(connector, self.project, str(self.project), **(options | override)))
        self.assertFalse(_fork_environment(connector, self.project, '没有路径', **options))
        connector.forked = False
        self.assertFalse(_fork_environment(connector, self.project, str(self.project), **options))

    def test_codex_inline_keeps_unusual_files_on_the_native_path(self):
        import struct
        import zlib
        from memorynet.connector_codex import _inline_samples
        from memorynet.watch import _png
        png = _png()
        info = b'tEXtComment\0private'
        metadata = struct.pack('>I', len(info)-4) + info + struct.pack('>I', zlib.crc32(info))
        prompt = layers.Layered('系统', user='公共', tail='任务', forked=True, sample_at=0)
        def blocks(data, kind='png'):
            return _inline_samples((prompt, [('sample', data, kind)]), '公共任务', ['image-1.png'], '环境')
        self.assertEqual(blocks(png)[0]['text'], '公共')
        self.assertIsNone(blocks(png[:33] + metadata + png[33:]))
        self.assertIsNone(blocks(png + b'private'))
        self.assertIsNone(blocks(png, 'jpg'))
        self.assertIsNone(blocks(png[:16] + (1025).to_bytes(4) + png[20:]))
        self.assertIsNone(blocks(png + bytes(1024 * 1024)))

    def test_sample_offset_survives_project_redirect_and_quoted_headers(self):
        import threading
        from contextlib import nullcontext
        from memorynet import chatgpt_signin, connector_deepseek
        common = '文档引用[并行任务]原项目中的话'
        prompt = layers.Layered('系统', user='说明', tail=common + '私有任务原项目', forked=True, sample_at=len(common))
        prompt = layers.extend(layers.replace(prompt, '原项目', '更长的副本路径'), '私有材料')
        images = [('样品.png', PNG, 'png')]
        api = connector_deepseek.APIMember('a', 'a', 'http://localhost', 'test', None, vision=True)
        content = api.messages(prompt, images)[-1]['content']
        sent = []
        def transmit(url, payload, *args):
            sent.append(payload['input'][-1]['content'])
            return nullcontext(None)
        with patch.object(chatgpt_signin, '_sent', transmit), patch.object(chatgpt_signin, '_consume_items', return_value=('好', [])):
            chatgpt_signin.respond_with_tools(prompt, 'fixture', threading.Event(), images)
        for blocks, kind in [(content, 'image_url'), (sent[0], 'input_image')]:
            self.assertEqual(len(blocks), 3)
            self.assertEqual(blocks[1]['type'], kind)
            self.assertEqual(blocks[0]['text'], '说明文档引用[并行任务]更长的副本路径中的话')
            self.assertEqual(blocks[2]['text'], '私有任务更长的副本路径私有材料')
        from memorynet.member_tasks import MemberTasksMixin
        for fetched in ([], ['本项新取的资料']):
            again = MemberTasksMixin._with_fetched(prompt, {}, fetched, '', private_images=True)
            self.assertEqual(len(api.messages(again, images)[-1]['content']), 2)
            self.assertIsNotNone(prompt.sample_at)
        self.assertEqual(len(api.messages(prompt._with(sample_at=None), images)[-1]['content']), 2)
        api.vision = False
        self.assertIn('私有任务更长的副本路径私有材料', api.messages(prompt, images)[-1]['content'])

    def test_codex_three_writers(self):
        self.exercise('codex')

    def test_claude_three_writers(self):
        self.exercise('claude')

    def test_codex_read_and_write(self):
        self.exercise('codex', mixed=True)

    def test_claude_worker_requires_guard_ack_before_input(self):
        from memorynet.chat_continuity import ReadOnlyClaude, Session
        from unittest.mock import Mock
        import queue
        import threading
        for response in (None, {'type': 'control_response', 'response': {'request_id': 'project_guard', 'subtype': 'error'}}):
            session = Session.__new__(Session)
            CLI = connectors.CLIConnector('claude')
            session.events, session.base = queue.Queue(), CLI
            session.events.put((b'', response))
            session.send, session.close = Mock(), Mock()
            with patch('memorynet.chat_continuity.Session', return_value=session), patch.object(CLI, 'env', return_value={}), \
                    patch.object(CLI, 'executable', return_value='fixture'), self.assertRaisesRegex(RuntimeError, '未发送任务'):
                ReadOnlyClaude(CLI).send(layers.Layered('只读', user='不发送'), threading.Event(), read=self.root)
            session.send.assert_not_called()
            session.close.assert_called_once()

    def test_claude_read_and_write(self):
        self.exercise('claude', mixed=True)

    def test_no_memory_channel_keeps_plugin_restrictions_and_foreground_tools(self):
        connector = connectors.CLIConnector('claude')
        connector.max_power = True
        connector.mcp_cache = self.root / 'cache'
        plugin = dict(command='fixture', args=[], env={}, approve=True, tools=['read'])
        def args(local, *_):
            return local.args(self.root / 'last.txt', write=True)
        with mcp_list.request(connector, {'local': plugin}), patch.object(connectors.CLIConnector, '_send', args), \
                patch.object(mcp_list, 'known_tools', return_value=[{'name': 'read'}, {'name': 'edit'}]):
            for forked in (False, True, False):
                flags = connector.send(layers.Layered('固定', user='[并行任务]', forked=forked))
                self.assertEqual(flags.count('--disallowedTools'), 1)
                hidden = flags[flags.index('--disallowedTools')+1].split(',')
                self.assertIn('mcp__local__edit', hidden)
                self.assertNotIn('Agent', hidden)
                self.assertIn('mcp__local__read', flags)

    def test_delivery_instructions_in_both_languages(self):
        for english in (True, False):
            text = deliveries.instructions(True, True, english)
            for phrase in ('<重发附件>', 'write_delivery_file', '25 MB', '100 MB', 'gallery' if english else '画廊'):
                self.assertIn(phrase, text)

    def test_duplicate_reads_do_not_displace_new_material_or_edit_planner(self):
        text = '固定样品甲' * 6000
        fetched = [text, text]
        material = ForkMaterial(fetched, None, None)
        material.add('Read', text)
        material.add('Read', '乙' * 50000)
        material.add('Read', '尾部确认')
        self.assertFalse(material.truncated)
        self.assertEqual(material.text().count(text), 1)
        self.assertEqual(material.text(planner=True).count(text), 2)
        self.assertIn('尾部确认', material.text())
        fetched.append('尾部确认')
        self.assertEqual(material.text().count('尾部确认'), 1)
        self.assertEqual(fetched, [text, text, '尾部确认'])

    def test_only_completed_reads_and_text_are_shared(self):
        material = ForkMaterial([], None, None)
        for tool, expected in [('Read', True), ('Write', False), ('Bash', False)]:
            material.observe('claude', {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': tool, 'name': tool, 'input': {'description': '仅请求'}},
                {'type': 'thinking', 'thinking': '仅思考'}]}})
            material.observe('claude', {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': tool, 'content': tool + '的结果'}]}})
            self.assertEqual(tool + '的结果' in material.text(), expected)
        material.observe('codex', {'type': 'item.completed', 'item': {'type': 'command_execution',
                         'command': 'rg xyz', 'exit_code': 1, 'aggregated_output': '失败的命令'}})
        material.observe('工具调用', {'id': 'cmd', 'name': 'run_command', 'arguments': {'command': 'rg 样品'}})
        material.observe('工具结果', {'id': 'cmd', 'name': 'run_command', 'output': '退出码 0\n找到了样品'})
        self.assertIn('找到了样品', material.text())
        material.observe('codex', {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'server': 'catalog',
                         'result': {'content': [{'type': 'text', 'text': '查询文本'}, {'type': 'image', 'data': '图片内容'}]}}})
        material.add('memory_open', '查询文本')
        self.assertEqual(material.text().count('查询文本'), 1)
        for value in ['仅请求', '仅思考', '失败的命令', '图片内容']:
            self.assertNotIn(value, material.text())
        material.observe('工具结果', {'id': 'test', 'name': 'read_file', 'output': '甲'*60000 + '溢出'})
        self.assertIn('工具资料已截断', material.text())
        self.assertNotIn('溢出', material.text())
