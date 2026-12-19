"""Round capabilities at the real loopback endpoint, with isolated test records."""
import http.client
import json
import os
import pathlib
import subprocess
import sys
import threading
from contextlib import closing
from unittest.mock import patch

from memorynet import chapters, connectors, memory_cli, memory_tools, paths, web, worklog
from memorynet.memory_cli import plugin
from memorynet.cli_tools import with_tools
from tests.test_build import Base


class ChannelTests(Base):
    def setUp(self):
        super().setUp()
        from tests.test_groupchat import FakeMember
        self.chat = self.make({'codex': FakeMember('Codex'), 'claude': FakeMember('Claude')})
        self.enterContext(patch.object(web, 'data_dir', return_value=self.root))
        self.app = web.WebApp(self.chat)
        self.app.attention_settings({'language': 'zh'})
        self.app.serve()
        self.addCleanup(self.app.server.server_close)
        self.addCleanup(self.app.server.shutdown)
        self.tokens = []
        self.addCleanup(lambda: [memory_tools.ROUNDS.close(t) for t in self.tokens])

    def token(self, member='codex'):
        token = memory_tools.ROUNDS.open(self.chat, member)
        self.tokens.append(token)
        return token

    def post(self, body, **headers):
        with closing(http.client.HTTPConnection('127.0.0.1', self.app.server.server_port, timeout=10)) as conn:
            conn.request('POST', '/api/memory_tool', json.dumps(body).encode('utf-8'), headers)
            result = conn.getresponse()
            return result.status, json.loads(result.read())

    def test_expired_random_and_app_tokens_cannot_read(self):
        token = self.token()
        request = {'token': token, 'name': 'memory_search', 'arguments': {'query': '测试'}}
        with patch.object(self.chat, 'fulfil', return_value='本轮记录') as fulfil:
            self.assertEqual(self.post(request), (200, {'text': '本轮记录'}))
            memory_tools.ROUNDS.close(token)
            for invalid in (token, 'guess', self.app.token, ''):
                status, result = self.post(dict(request, token=invalid), **{'X-Leswi-Token': self.app.token})
                self.assertEqual(status, 403)
                self.assertNotIn('本轮记录', result['text'])
            self.assertEqual(fulfil.call_count, 1)

    def test_body_cannot_switch_member_or_room_and_private_work_is_isolated(self):
        journal = worklog.Journal(self.chat.net, 'codex', self.project, 1)
        journal.append('工具结果', '公开的步骤', private='仅本人可见的思考')
        request = {'name': 'memory_open', 'arguments': {'chapter': f'工{journal.id}', 'member': 'codex'},
                   'member': 'codex', 'room': 'another'}
        own = self.post(dict(request, token=self.token('codex')))[1]['text']
        other = self.post(dict(request, token=self.token('claude')))[1]['text']
        self.assertIn('仅本人可见的思考', own)
        self.assertNotIn('仅本人可见的思考', other)
        with patch.object(self.chat, 'fulfil', return_value='固定窗口') as fulfil:
            self.post(dict(request, token=self.token('claude')))
            self.assertEqual(fulfil.call_args.args[0], 'claude')

    def test_work_record_opens_with_conclusion_and_accepts_direct_end_through_mcp(self):
        journal = worklog.Journal(self.chat.net, 'codex', self.project, 1)
        journal.append('开始', '开头的请求')
        journal.append('工具结果', '过程' * 10000)
        journal.finish('结尾的验收结论', '仅本人可见的错误')
        token = self.token('claude')
        for key in (f'工{journal.id}', f'工{journal.id}:结束'):
            status, result = self.post({'token': token, 'name': 'memory_open', 'arguments': {'chapter': key}})
            self.assertEqual(status, 200)
            self.assertIn('结尾的验收结论', result['text'])
            self.assertNotIn('仅本人可见的错误', result['text'])

    def test_browser_origin_and_rebound_host_are_refused_even_with_round_token(self):
        request = {'token': self.token(), 'name': 'memory_search', 'arguments': {'query': '测试'}}
        with patch.object(self.chat, 'fulfil') as fulfil:
            for headers in ({'Host': 'attacker.example'}, {'Origin': 'http://127.0.0.1'},
                            {'Origin': 'https://attacker.example'}):
                self.assertEqual(self.post(request, **headers)[0], 403)
            self.assertEqual(self.post([])[0], 400)
            fulfil.assert_not_called()

    def test_memory_capability_cannot_reach_the_sessions_other_tool_executor(self):
        session = memory_tools.MemoryTools(self.chat, 'codex')
        with patch.object(session, 'fallback') as fallback:
            token = memory_tools.ROUNDS.register(session)
            self.tokens.append(token)
            status, result = self.post({'token': token, 'name': 'run_command', 'arguments': {'command': 'anything'}})
            self.assertEqual(status, 400)
            self.assertIn('没有这个记忆工具', result['text'])
            fallback.assert_not_called()

    def test_closing_during_lookup_suppresses_result_and_rejects_next_call(self):
        token = self.token()
        entered, release = threading.Event(), threading.Event()
        result = []
        def fulfil(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return '关轮后不能送出的记录'
        request = {'token': token, 'name': 'memory_search', 'arguments': {'query': '测试'}}
        with patch.object(self.chat, 'fulfil', side_effect=fulfil):
            thread = threading.Thread(target=lambda: result.append(self.post(request)))
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                memory_tools.ROUNDS.close(token)
                self.assertEqual(self.post(request)[0], 403)
            finally:
                release.set()
                thread.join(5)
        self.assertEqual(result[0][0], 403)
        self.assertNotIn('关轮后不能送出的记录', result[0][1]['text'])

    def test_codex_request_opens_long_work_and_continues_through_real_mcp(self):
        self.stub_memory_runtime(sdk=True)
        journal = worklog.Journal(self.chat.net, 'codex', self.project, 1)
        journal.append('工具结果', '填' * worklog.PAGE_SIZE + '长记录的末尾')
        shim = self.root / 'codex.cmd'
        script = pathlib.Path(__file__).with_name('fake_memory_cli.py')
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding='utf-8')
        connector = connectors.CLIConnector('codex', exe=str(shim), timeout=30)
        connector.mcp_servers = {'other': {'command': 'unused'}}
        stats, receipts = {}, []
        session = memory_tools.MemoryTools(self.chat, 'codex', stats)
        with plugin(session, memory_tools.ROUNDS) as session.mcp_config:
            token = session.mcp_config['leswi-memory']['env']['LESWI_MEMORY_TOKEN']
            # Only the memory plugin receives the capability; the connector and parent environment do not.
            local = with_tools(connector, session)
            self.assertNotIn('LESWI_MEMORY_TOKEN', os.environ)
            self.assertNotIn('env', local.mcp_servers['other'])
            self.assertEqual(set(connector.mcp_servers), {'other'})
            with patch.object(connector, 'mcp_servers', {}):
                answer = connector.send(json.dumps({'chapter': f'工{journal.id}'}), tool_session=session,
                                        usage=lambda *receipt: receipts.append(receipt))
                self.assertEqual(connector.mcp_servers, {})
            self.assertIn('长记录的末尾', answer)
            self.assertEqual(stats['fetches'], 2)
            self.assertEqual(receipts[0][0]['input_tokens'], 10)
        self.assertEqual(self.post({'token': token, 'name': 'memory_open', 'arguments': {'chapter': '工1'}})[0], 403)
        self.assertEqual(list((self.root / 'appdata' / 'work' / 'codex').glob('mn-*')), [])

    def test_both_cli_forwarders_deliver_work_tool_calls_to_host(self):
        self.stub_memory_runtime(sdk=True)
        script = pathlib.Path(__file__).with_name('fake_memory_cli.py')
        original = self.chat.net.record('user', '测试三个工具')
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider):
                shim = self.root / f'{provider}.cmd'
                shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding='utf-8')
                connector = connectors.CLIConnector(provider, exe=str(shim), timeout=30)
                stats = {}
                session = memory_tools.MemoryTools(self.chat, provider, stats)
                prompt = json.dumps({'tools': [
                    ['skill_read', {'name': '画图'}], ['handoff', {'成员': '用户'}],
                    ['note_self', {'标题': 'MCP 自测', '内容': '只写调用者的库'}]]}, ensure_ascii=False)
                with plugin(session, memory_tools.ROUNDS) as session.mcp_config:
                    reply = connector.send(prompt, tool_session=session)
                    self.assertIn('[技能：画图]', reply)
                    self.assertEqual(reply.count('已登记'), 2)
                    self.assertFalse(chapters.own_notes(self.chat.net, provider))
                    self.assertFalse(self.chat.pending_calls)
                saved = self.chat._finish(provider, dict(stats, reply='请你决定。'), original)
                self.assertTrue(saved['handoff']['user'])
                self.assertTrue(self.chat.caretaker.wait_idle())
                self.assertEqual([note['body'] for note in chapters.own_notes(self.chat.net, provider)], ['只写调用者的库'])

    def test_drawing_and_unconfigured_cli_do_not_receive_memory(self):
        connector = connectors.CLIConnector('codex')
        session = type('Session', (), {'mcp_config': {'leswi-memory': {
            'command': 'python', 'args': [], 'env': {}, 'tools': [], 'approve': True}}})()
        self.assertIs(with_tools(connector, session, draw=True), connector)
        self.assertIs(with_tools(connector, None), connector)
        self.assertNotIn('leswi-memory', ' '.join(connector.args('out')))
        self.assertNotIn('leswi-memory', ' '.join(with_tools(connector, session).args('out', draw=True)))
        self.assertTrue(memory_tools.enabled(connector))
        claude = connectors.CLIConnector('claude')
        self.assertTrue(memory_tools.enabled(claude))  # connected after review (D, third part)
        connector.plain = claude.plain = True
        self.assertFalse(memory_tools.enabled(connector))
        self.assertFalse(memory_tools.enabled(claude))

    def test_mcp_action_schemas_and_calls_use_compatible_field_names(self):
        from memorynet.mcp_client import Bridge

        self.stub_memory_runtime(sdk=True)
        session = memory_tools.MemoryTools(self.chat, 'claude')
        with plugin(session, memory_tools.ROUNDS) as config:
            bridge = Bridge(config).start()
            try:
                tools = {tool['name']: tool['parameters'] for tool in bridge.tools}
                prefix = 'mcp__leswi-memory__'
                fields = tools[prefix + 'handoff']['properties']
                self.assertEqual(set(fields), {'member', 'what', 'review', 'reason', 'review_result', 'repair_files'})
                self.assertEqual((fields['repair_files']['type'], fields['repair_files']['items']),
                                 ('array', {'type': 'string'}))
                self.assertEqual(tools[prefix + 'note_self']['required'], ['title', 'body'])
                for name, args in (
                    ('handoff', {'member': 'codex', 'what': '检查结果', 'review': '单独审', 'reason': '需要复核'}),
                    ('note_self', {'title': '兼容性自测', 'body': '自己的记录'}),
                ):
                    self.assertIn('已登记', bridge.call(prefix + name, json.dumps(args, ensure_ascii=False)))
                invalid = {'title': '兼容性自测', 'body': '', '内容': '重复'}
                self.assertIn('错误', bridge.call(prefix + 'note_self', json.dumps(invalid, ensure_ascii=False)))
                self.assertFalse(chapters.own_notes(self.chat.net, 'claude'))
            finally:
                bridge.close()
        saved = self.chat._finish('claude', dict(session.stats, reply='工作完成。'), None)
        self.assertEqual((saved['handoff']['target'], saved['handoff']['tier']), ('codex', '单独审'))
        self.assertTrue(self.chat.caretaker.wait_idle())
        self.assertEqual([note['body'] for note in chapters.own_notes(self.chat.net, 'claude')], ['自己的记录'])

    def test_fork_action_tools_absent_and_refused_by_the_host(self):
        from memorynet.mcp_client import Bridge

        self.stub_memory_runtime(sdk=True)
        session = memory_tools.MemoryTools(self.chat, 'claude', {'forked': True, 'readonly_round': True})
        with plugin(session, memory_tools.ROUNDS) as config:
            bridge = Bridge(config).start()
            try:
                names = {tool['name'].rsplit('__', 1)[-1] for tool in bridge.tools}
                self.assertEqual(names, {tool['name'] for tool in session.tools})
                # Offered like the planner's list, so the cached prefix holds; refused below when called.
                self.assertTrue({'note_self', 'handoff', 'manage_work', 'open_item'} <= names)
                self.assertTrue({'memory_originals', 'skill_read', 'write_delivery_file'} <= names)
                for name in ('note_self', 'handoff', 'request_addon_install', 'open_item'):
                    body = {'token': config['leswi-memory']['env']['LESWI_MEMORY_TOKEN'], 'name': name}
                    self.assertIn('并行任务不能调用', str(memory_tools.ROUNDS.dispatch(body)[1]))
                    self.assertIn('并行任务', session.run(name, {}))
            finally:
                bridge.close()
        self.assertNotIn('registered_handoff', session.stats)
        self.assertNotIn('registered_notes', session.stats)

    def codex(self):
        shim = self.root / 'codex-native.cmd'
        script = pathlib.Path(__file__).with_name('fake_memory_cli.py')
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding='utf-8')
        connector = connectors.CLIConnector('codex', exe=str(shim), timeout=30)
        self.chat.members['codex'] = connector
        return connector

    def test_cli_each_call_counts_even_after_begin_reply_and_thirteenth_is_refused(self):
        self.codex()
        self.chat.net.set_setting('fetch_rounds', 0)
        token = self.token()
        request = {'token': token, 'name': 'memory_search', 'arguments': {'query': '测试'}}
        with patch.object(self.chat, 'fulfil', return_value='本轮记录') as fulfil:
            for _ in range(12):
                self.assertEqual(self.post(request), (200, {'text': '本轮记录'}))
            self.assertIn('次数用完', self.post(request)[1]['text'])
            self.assertEqual(fulfil.call_count, 12)
        self.chat.net.set_setting('fetch_cli_calls', 1)
        for arguments in ({}, '{', '[]', 'null'):
            session = memory_tools.MemoryTools(self.chat, 'codex')
            session.begin_reply()
            self.assertTrue(session.run('memory_search', arguments).startswith('错误：'))
            self.assertIn('次数用完', session.run('memory_search', {'query': '测试'}))

    def test_truncated_current_original_can_be_read_after_the_api_or_mcp_quota(self):
        chat = self.chat
        member = chat.members['codex']
        original = chat.net.record('user', '早先的问题')
        cut = chat.net.record('ai', '长' * 1000 + '只有全文才有的结论', member='codex')
        chat.net.record('user', '中间一句')
        recent, _ = chat.history()
        chat.net.set_setting('fetch_rounds', 1)
        chat.net.set_setting('fetch_cli_calls', 1)
        chat.net.set_setting('fetch_originals', 0)
        member.native_memory = True
        for cli in (False, True):
            with self.subTest(cli=cli):
                member.memory_per_call = cli
                stats = {'sent_chars': 0, 'fetches': 0}

                def answer(prompt, cancelled=None, **options):
                    session = options['tool_session']
                    if cli:
                        token = session.mcp_config['leswi-memory']['env']['LESWI_MEMORY_TOKEN']
                        def invoke(name, arguments):
                            return self.post({'token': token, 'name': name, 'arguments': arguments})[1]['text']
                    else:
                        invoke = session.run

                    self.assertNotIn('只有全文才有的结论', prompt)
                    invoke('memory_search', {'query': '别的事'})
                    value = invoke('memory_originals', {'ids': [cut]})
                    self.assertIn('只有全文才有的结论', value)
                    self.assertEqual(stats['fetches'], 1)
                    self.assertEqual(chat.net.reads.get('codex', 0), 0)
                    mixed = invoke('memory_originals', {'ids': [cut, original]})
                    self.assertIn('只有全文才有的结论', mixed)
                    self.assertIn('次数用完', mixed)
                    self.assertNotIn('早先的问题', mixed)
                    self.assertIn('次数用完', invoke('memory_originals', {'ids': [cut], 'scope': 'home'}))
                    return '结论已核对。'

                prompt = chat.prompt('codex', ['codex'], '补核一下', '', recent)
                with patch.object(member, 'send', side_effect=answer):
                    self.assertEqual(chat.converse('codex', prompt, stats), '结论已核对。')

    def test_legacy_request_can_restore_a_line_cut_by_the_total_context_budget(self):
        chat = self.chat
        member = chat.members['codex']
        original = chat.net.record('user', '长' * 260 + '总预算截掉的末尾')
        chat.net.set_setting('recent_chars', 140)
        chat.net.set_setting('fetch_rounds', 1)
        chat.net.set_setting('fetch_originals', 0)
        recent, _ = chat.history()
        prompt = chat.prompt('codex', ['codex'], '继续', '', recent)
        stats = {'sent_chars': 0, 'fetches': 0}
        replies = iter(('<取记忆>{"搜索":["旧事"]}</取记忆>',
                        f'<取记忆>{{"原话":[{original}]}}</取记忆>', '已核对。'))

        with patch.object(member, 'send', side_effect=lambda *a, **k: next(replies)) as send:
            self.assertEqual(chat.converse('codex', prompt, stats), '已核对。')
        self.assertIn(f'原话 #{original}', str(send.call_args_list[0].args[0]))
        self.assertNotIn('总预算截掉的末尾', str(send.call_args_list[0].args[0]))
        self.assertIn('总预算截掉的末尾', str(send.call_args.args[0]))
        self.assertEqual(stats['fetches'], 1)

    def test_cli_prompt_and_enforcement_follow_own_setting_without_changing_api_limit(self):
        from memorynet import memory_cli, settings_view
        from memorynet.connector_deepseek import APIMember
        from tests.test_usage_receipts import Keys
        self.codex()
        self.chat.members['deepseek'] = APIMember('deepseek', 'DeepSeek', 'http://127.0.0.1', 'test', Keys())
        self.chat.net.set_setting('fetch_rounds', 2)
        with patch.object(memory_cli, 'available', return_value=True):
            for limit in (0, 3, 15):
                self.chat.net.set_setting('fetch_cli_calls', limit)
                prompt = str(self.chat.prompt('codex', ['codex'], '翻记录', '', []))
                self.assertIn(f'每次记忆工具调用算 1 次，每轮最多 {limit} 次', prompt)
                self.assertNotIn('只算 1 次翻记录', prompt)
                session = memory_tools.MemoryTools(self.chat, 'codex')
                with patch.object(self.chat, 'fulfil', return_value='本轮记录') as fulfil:
                    for _ in range(limit):
                        self.assertEqual(session.run('memory_search', {'query': '测试'}), '本轮记录')
                    self.assertIn('次数用完', session.run('memory_search', {'query': '测试'}))
                    self.assertEqual(fulfil.call_count, limit)
            api = str(self.chat.prompt('deepseek', ['deepseek'], '翻记录', '', []))
            self.assertIn('只算 1 次翻记录，每轮最多 2 次', api)
            session = memory_tools.MemoryTools(self.chat, 'deepseek')
            with patch.object(self.chat, 'fulfil', return_value='接口记录'):
                session.begin_reply()
                for _ in range(13):
                    self.assertEqual(session.run('memory_search', {'query': '测试'}), '接口记录')
                self.assertEqual(session.count['memory'], 1)
        for fields in (web.FIELDS, settings_view.FIELDS):
            self.assertEqual(sum(key == 'fetch_cli_calls' for key, *_ in fields), 1)
        self.assertEqual(self.chat.net.setting('fetch_cli_calls'), 15)
        with patch.object(self.app, 'settings', return_value={}):
            self.app.act('settings', {'values': {'fetch_cli_calls': '7'}})
        self.assertEqual(self.chat.net.setting('fetch_cli_calls'), 7)
        self.assertEqual(self.chat.net.setting('fetch_rounds'), 2)

    def test_codex_auto_attaches_mcp_for_long_work_and_limit_then_revokes(self):
        self.stub_memory_runtime(sdk=True)
        connector = self.codex()
        journal = worklog.Journal(self.chat.net, 'codex', self.project, 1)
        journal.append('工具结果', '填' * worklog.PAGE_SIZE + '自动接入长记录的末尾')
        channel = memory_tools.ROUNDS
        tokens, sessions = [], []
        register = channel.register
        def remember(session):
            token = register(session)
            tokens.append(token)
            sessions.append(session)
            return token
        with patch.object(channel, 'register', side_effect=remember):
            for request, expected, fetches in (({'chapter': f'工{journal.id}'}, '自动接入长记录的末尾', 2),
                                               ({'calls': 13}, '次数用完', 13)):
                stats = {'sent_chars': 0, 'fetches': 0}
                answer = self.chat.converse('codex', json.dumps(request), stats)
                self.assertIn(expected, answer)
                self.assertEqual(stats['fetches'], fetches)
                self.assertTrue(sessions[-1].closed)
                self.assertEqual(self.post({'token': tokens[-1]})[0], 403)
            self.assertEqual(sessions[-1].count['memory'], 12)
            self.assertEqual(stats['limit_hits'], 1)
            with self.assertRaises(RuntimeError):
                self.chat.converse('codex', json.dumps({'chapter': f'工{journal.id}', 'fail': True}))
            self.assertTrue(sessions[-1].closed)
            self.assertEqual(self.post({'token': tokens[-1]})[0], 403)
        self.assertFalse(getattr(connector, 'mcp_servers', None))
        self.assertNotIn('LESWI_MEMORY_TOKEN', os.environ)
        self.assertEqual(list((self.root / 'appdata' / 'work' / 'codex').glob('mn-*')), [])

    def claude(self):
        shim = self.root / 'claude-native.cmd'
        script = pathlib.Path(__file__).with_name('fake_memory_cli.py')
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding='utf-8')
        connector = connectors.CLIConnector('claude', exe=str(shim), timeout=30)
        self.chat.members['claude'] = connector
        return connector

    def stub_memory_runtime(self, *, sdk=False):
        # Like test_release, link installed dependencies into an isolated runtime.
        # Junctions can be removed even while Windows has an SDK extension loaded.
        if sdk:
            installed = pathlib.Path(os.environ.get('MEMORYNET_RUNTIME') or paths.app_home() / 'runtime')
            for name in ('vendor', 'vendor-mcp'):
                self.assertTrue((installed / name).is_dir(), f'缺少测试依赖：{name}')
                link = self.root / name
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(installed / name)],
                               capture_output=True, check=True)
                self.addCleanup(os.rmdir, link)
            self.enterContext(patch.dict(os.environ, {'MEMORYNET_RUNTIME': str(self.root)}))

    def test_claude_plugin_config_is_per_request_and_its_tools_need_no_confirmation(self):
        connector = connectors.CLIConnector('claude')
        connector.mcp_servers = {'other': {'command': 'unused', 'args': [], 'env': {}, 'approve': False, 'tools': []}}
        session = type('Session', (), {'mcp_config': {'leswi-memory': {
            'command': 'python', 'args': [], 'env': {'LESWI_MEMORY_TOKEN': 'secret'}, 'tools': [], 'approve': True}}})()
        local = with_tools(connector, session)
        for read, write in ((None, False), (str(self.project), False), (None, True)):
            args = local.args(str(self.root / 'out'), write=write, read=read)
            allowed = args[args.index('--allowedTools') + 1].split(',')
            self.assertIn('mcp__leswi-memory', allowed)
            self.assertNotIn('mcp__other', allowed)
            self.assertIn('--strict-mcp-config', args)
            self.assertNotIn('secret', ' '.join(args))  # the capability stays in the call's own config file
        self.assertEqual(set(connector.mcp_servers), {'other'})
        self.assertNotIn('--mcp-config', ' '.join(local.args(str(self.root / 'out'), draw=True)))

    def test_claude_auto_attaches_the_same_channel_for_long_work_and_limit_then_revokes(self):
        self.stub_memory_runtime(sdk=True)
        connector = self.claude()
        journal = worklog.Journal(self.chat.net, 'claude', self.project, 1)
        journal.append('工具结果', '填' * worklog.PAGE_SIZE + 'Claude 长记录的末尾')
        self.chat.net.set_setting('fetch_cli_calls', 12)
        prompt = str(self.chat.prompt('claude', ['claude'], '翻记录', '', []))
        self.assertIn('每次记忆工具调用算 1 次，每轮最多 12 次', prompt)
        self.assertNotIn('<取记忆>{"搜索"', prompt)
        channel = memory_tools.ROUNDS
        tokens, sessions = [], []
        register = channel.register
        def remember(session):
            token = register(session)
            tokens.append(token)
            sessions.append(session)
            return token
        with patch.object(channel, 'register', side_effect=remember):
            for request, expected, fetches in (({'chapter': f'工{journal.id}'}, 'Claude 长记录的末尾', 2),
                                               ({'calls': 13}, '次数用完', 13)):
                stats = {'sent_chars': 0, 'fetches': 0}
                answer = self.chat.converse('claude', json.dumps(request), stats)
                self.assertIn(expected, answer)
                self.assertEqual(stats['fetches'], fetches)
                self.assertEqual(sessions[-1].member, 'claude')
                self.assertTrue(sessions[-1].closed)
                self.assertEqual(self.post({'token': tokens[-1]})[0], 403)
            self.assertEqual(sessions[-1].count['memory'], 12)
            with self.assertRaises(RuntimeError):
                self.chat.converse('claude', json.dumps({'chapter': f'工{journal.id}', 'fail': True}))
            self.assertTrue(sessions[-1].closed)
            self.assertEqual(self.post({'token': tokens[-1]})[0], 403)
        self.assertFalse(getattr(connector, 'mcp_servers', None))
        self.assertNotIn('LESWI_MEMORY_TOKEN', os.environ)
        self.assertEqual(list((self.root / 'appdata' / 'work' / 'claude').glob('mn-*')), [])

    def test_claude_repeated_old_tags_finish_at_the_cli_limit(self):
        self.stub_memory_runtime()
        connector = self.claude()
        self.chat.net.set_setting('fetch_rounds', 0)
        self.chat.net.set_setting('fetch_cli_calls', 3)
        with patch.object(connector, 'send', return_value='<取记忆>{"搜索":["旧标记不执行"]}</取记忆>') as send, \
                patch.object(self.chat, 'fulfil') as fulfil:
            answer = self.chat.converse('claude', '翻记录', {'sent_chars': 0, 'fetches': 0})
        self.assertIn('次数用完', answer)
        self.assertEqual(send.call_count, 4)
        fulfil.assert_not_called()
        self.assertTrue(send.call_args.kwargs['tool_session'].closed)

    def test_cli_without_channel_falls_back_and_does_not_open_capability(self):
        from memorynet import memory_cli
        connector = self.codex()
        with patch.object(memory_cli, 'available', return_value=False), patch.object(memory_tools.ROUNDS, 'register') as register:
            self.assertFalse(memory_tools.enabled(connector, self.chat))
            self.assertIn('<取记忆>', str(self.chat.prompt('codex', ['codex'], '翻记录', '', [])))
            with memory_tools.work_tools(self.chat, 'codex', {}, {'memory': 0}) as session:
                self.assertIsNone(session)
            register.assert_not_called()

    def test_cli_repeated_old_tags_finish_at_the_cli_limit_and_revoke_capability(self):
        self.stub_memory_runtime()
        connector = self.codex()
        legacy = '<取记忆>{"搜索":["旧标记不执行"]}</取记忆>'
        for api_limit, cli_limit in ((4, 12), (0, 12), (0, 0), (2, 15)):
            with self.subTest(api_limit=api_limit, cli_limit=cli_limit):
                self.chat.net.set_setting('fetch_rounds', api_limit)
                self.chat.net.set_setting('fetch_cli_calls', cli_limit)
                stats = {'sent_chars': 0, 'fetches': 0}
                with patch.object(connector, 'send', return_value=legacy) as send, \
                        patch.object(self.chat, 'fulfil') as fulfil:
                    answer = self.chat.converse('codex', '翻记录', stats)
                self.assertIn('次数用完', answer)
                self.assertNotIn('<取记忆>', answer)
                self.assertEqual(send.call_count, cli_limit + 1)
                self.assertEqual(stats['fetches'], cli_limit + 1)
                self.assertEqual(stats['limit_hits'], 1)
                fulfil.assert_not_called()
                session = send.call_args.kwargs['tool_session']
                self.assertEqual(session.count['memory'], cli_limit)
                self.assertTrue(session.closed)
                token = session.mcp_config['leswi-memory']['env']['LESWI_MEMORY_TOKEN']
                self.assertEqual(self.post({'token': token})[0], 403)
                if cli_limit:
                    self.assertIn('请用记忆工具', str(send.call_args.args[0]))

    def test_cli_old_tags_skills_and_picture_requests_have_room_for_a_final_answer(self):
        from memorynet.rounds import TAKE_ROUNDS, FIND_ROUNDS
        self.stub_memory_runtime()
        connector = self.codex()
        self.chat.net.set_setting('fetch_rounds', 4)
        self.chat.net.set_setting('fetch_cli_calls', 12)
        replies = (['<取记忆>{"搜索":["旧标记不执行"]}</取记忆>'] * 12
                   + ['<取记忆>{"技能":["不存在的技能"]}</取记忆>'] * 4
                   + ['<取图>{"图":["画廊999"]}</取图>'] * TAKE_ROUNDS
                   + ['<取图>{"找":"不存在的画"}</取图>'] * FIND_ROUNDS + ['按已有记录回答。'])
        with patch.object(connector, 'send', side_effect=replies) as send, \
                patch.object(self.chat, 'fulfil', return_value='没有这个技能') as fulfil:
            self.assertEqual(self.chat.converse('codex', '翻记录'), '按已有记录回答。')
        self.assertEqual(send.call_count, len(replies))
        self.assertEqual(fulfil.call_count, 4)
        self.assertTrue(all(call.args[1]['skills'] for call in fulfil.call_args_list))

    def test_drawing_uses_legacy_instructions_and_no_memory_capability(self):
        connector = self.codex()
        prompt = str(self.chat.prompt('codex', ['codex'], '画一只猫', '', [], style='draw'))
        self.assertNotIn('memory_search', prompt)
        self.assertIn('<取记忆>', prompt)
        self.chat.busy['codex'] = {'drawn': []}
        self.addCleanup(self.chat.busy.pop, 'codex', None)
        with patch.object(connector, 'send', side_effect=[
                '<取记忆>{"搜索":["猫"]}</取记忆>', '画好了。']) as send, \
                patch.object(self.chat, 'fulfil', return_value='猫的记录') as fulfil, \
                patch.object(memory_tools.ROUNDS, 'register') as register:
            self.assertEqual(self.chat.converse('codex', prompt), '画好了。')
        register.assert_not_called()
        self.assertEqual(fulfil.call_count, 1)
        for call in send.call_args_list:
            self.assertNotIn('tool_session', call.kwargs)
            self.assertEqual(call.kwargs['drawn'], [])
        self.assertNotIn('请用记忆工具', str(send.call_args.args[0]))

    def test_running_plugin_loses_access_as_soon_as_round_closes(self):
        self.stub_memory_runtime(sdk=True)
        from memorynet.mcp_client import Bridge
        session = memory_tools.MemoryTools(self.chat, 'codex')
        bridge = None
        try:
            with plugin(session, memory_tools.ROUNDS) as config:
                bridge = Bridge(config).start()
                self.assertIn('翻到的', bridge.call('mcp__leswi-memory__memory_search', '{"query":"测试"}'))
            self.assertIn('已经结束', bridge.call('mcp__leswi-memory__memory_search', '{"query":"测试"}'))
        finally:
            if bridge is not None:
                bridge.close()

    def test_plugin_capability_is_revoked_when_cli_fails_or_is_stopped(self):
        for error in (RuntimeError('调用失败'), RuntimeError('已停止。')):
            session = memory_tools.MemoryTools(self.chat, 'codex')
            with self.assertRaises(RuntimeError):
                with plugin(session, memory_tools.ROUNDS) as config:
                    token = config['leswi-memory']['env']['LESWI_MEMORY_TOKEN']
                    raise error
            self.assertTrue(session.closed)
            self.assertEqual(self.post({'token': token})[0], 403)
