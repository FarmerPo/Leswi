"""D foundation: real local HTTP and disposable records, scripted model choices, no live accounts."""
from http.server import HTTPServer
import json
import re
import threading
from unittest.mock import patch

from memorynet import chapters, connectors, homenet, memory_tools, worklog
from memorynet.members import APIMember
from memorynet.tool_registry import Registry
from tests.test_build import Base
from tests.test_members import FakeAPI
from tests.test_usage_receipts import Keys, Answer, DEEPSEEK_USAGE
from tests.test_auxiliary_usage import Paid
from tests.test_home_do_and_wait import ACTIONS, tool


def call(name, arguments, cid='c1'):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'id': cid, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False)}}]}


class FoundationTests(Base):
    def chat(self):
        member = APIMember('deepseek', 'DeepSeek', 'http://127.0.0.1', 'test', Keys())
        chat = self.make({'deepseek': member}, project=False)
        self.said = chat.net.record('user', '存档先备份，蓝盒子里有三份备份。')
        chapters.index_originals(chat.net)
        return chat, member

    def test_registry_has_one_definition_entry_and_failure_for_each_tool(self):
        registry = memory_tools.REGISTRY
        # write_delivery_file: members hand finished documents back as files (documents batch 2026-11-14).
        self.assertEqual(set(registry.tools), {'memory_search', 'memory_open', 'memory_originals', 'write_delivery_file',
                                               'skill_read', 'manage_work', 'handoff', 'note_self', 'open_item',
                                               'chat_import_files', 'search_chat_sources', 'preview_chat_sample',
                                               'request_chat_import', 'request_addon_install', 'run_project_tests'})
        for name, item in registry.tools.items():
            self.assertTrue(callable(item.execute))
            self.assertTrue(item.failure)
            if name.startswith('memory_'):  # reading the memory has argument rules and a permission line
                self.assertIn('参数', item.description)
                self.assertIn('无权', item.description)
        with self.assertRaisesRegex(ValueError, '重复'):
            Registry([registry.tools['memory_search']] * 2)
        definitions = registry.definitions()
        definitions[0]['parameters']['properties'].clear()
        self.assertIn('query', registry.definitions()[0]['parameters']['properties'])

    def test_provider_preparation_keeps_layered_prompt_and_drawing_context(self):
        from memorynet import connector_codex, connector_claude
        from tests.test_layers import sample
        prompt = sample()
        output = self.root / 'last.txt'
        for drawn in (False, True):
            member = connectors.CLIConnector('codex', exe='C:/program.exe')
            with patch.object(connector_codex, 'native_codex', return_value=member.exe):
                _, system, message = connector_codex.prepare(
                    member, prompt, True, prompt.system(), prompt.message(), member.exe, str(self.root), output,
                    [], [], None, None, drawn, False, {})
            self.assertEqual((system, message), (prompt.system(), prompt.message()))
        member = connectors.CLIConnector('claude', exe='C:/program.exe')
        _, system, message = connector_claude.prepare(
            member, prompt, True, prompt.system(), prompt.message(), member.exe, str(self.root), output,
            [], [], None, None, False, False, {})
        self.assertEqual(system.read_text(encoding='utf-8'), prompt.system())
        self.assertEqual(message, prompt.message())

    def test_native_search_open_and_originals_return_into_the_same_http_conversation(self):
        chat, member = self.chat()
        # Exercise memory tools without the optional bundled web search plugin.
        if chat.plugins.get('search'):
            chat.plugins.set_state('search', False)
        with chat.net.lock:
            chat.net.db.execute('INSERT INTO chapters(id, first_round, last_round, created, updated) VALUES(1,?,?,?,?)',
                                (self.said, self.said, '2026-11-11', '2026-11-11'))
            chat.net.db.execute('INSERT INTO chapter_rounds VALUES(1,?)', (self.said,))
        server = HTTPServer(('127.0.0.1', 0), FakeAPI)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        member.base_url = f'http://127.0.0.1:{server.server_port}'
        FakeAPI.seen, FakeAPI.status = [], 200
        FakeAPI.script = [call(name, args, f'm{i}') for i, (name, args) in enumerate([
            ('memory_search', {'query': '备份'}), ('memory_open', {'chapter': '1'}),
            ('memory_originals', {'ids': [self.said]})])]
        FakeAPI.script.append({'role': 'assistant', 'content': '蓝盒子里有三份备份。'})
        stats = {'sent_chars': 0, 'fetches': 0}
        prompt = chat.prompt('deepseek', ['deepseek'], '备份在哪里？', '', [])
        self.assertNotIn('"搜索"', str(prompt))
        self.assertIn('memory_search', str(prompt))
        self.assertEqual(chat.converse('deepseek', prompt, stats), '蓝盒子里有三份备份。')
        self.assertEqual(len(FakeAPI.seen), 4)
        self.assertEqual(stats['fetches'], 3)
        bodies = [item['body'] for item in FakeAPI.seen]
        # A chat without a project still reads files, read only.
        self.assertEqual({t['function']['name'] for t in bodies[0]['tools']},
                         memory_tools.NAMES | {'list_files', 'read_file', 'search_project'})
        self.assertNotIn('[MCP 插件工具目录]', bodies[0]['messages'][0]['content'])
        for index, body in enumerate(bodies[1:]):
            result = body['messages'][-1]
            self.assertEqual((result['role'], result['tool_call_id']), ('tool', f'm{index}'))
            self.assertIn('蓝盒子', result['content'])
        self.assertEqual(len([m for m in bodies[-1]['messages'] if m['role'] == 'user']), 1)

    def test_native_work_actions_flow_through_deepseek_tool_calls(self):
        chat, member = self.chat()
        asked = [('skill_read', {'name': '画图'}), ('handoff', {'成员': '用户'}),
                 ('note_self', {'标题': '自测', '内容': '接口回来的笔记'})]
        replies = [call(name, args, str(i)) for i, (name, args) in enumerate(asked)]
        replies.append({'role': 'assistant', 'content': '请你决定。'})
        seen = []

        def request(payload, *_args, **_kwargs):
            seen.append(json.loads(json.dumps(payload)))
            return replies.pop(0)

        with patch.object(member, '_call', side_effect=request):
            outcome = chat._timed('deepseek', '测试三个工具')
        self.assertNotIn('error', outcome)
        tools = seen[0]['tools']
        self.assertTrue(memory_tools.WORK_ONLY <= {tool['function']['name'] for tool in tools})
        for payload, expected in zip(seen[1:], ('[技能：画图]', '已登记', '已登记'), strict=True):
            self.assertIn(expected, payload['messages'][-1]['content'])
        saved = chat._finish('deepseek', outcome, self.said)
        self.assertTrue(saved['handoff']['user'])
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertEqual([note['body'] for note in chapters.own_notes(chat.net, 'deepseek')], ['接口回来的笔记'])

    def test_native_work_record_pagination_has_no_legacy_tag_and_can_continue(self):
        chat, _ = self.chat()
        for within_step in (True, False):
            with self.subTest(within_step=within_step):
                journal = worklog.Journal(chat.net, 'codex', self.project, 1)
                if within_step:
                    journal.append('工具结果', '填' * worklog.PAGE_SIZE + '末尾内容')
                else:
                    for _ in range(40):
                        journal.append('工具结果', '步骤内容')
                    journal.append('工具结果', '末尾内容')
                session = memory_tools.MemoryTools(chat, 'deepseek')
                page = session.run('memory_open', {'chapter': f'工{journal.id}'})
                self.assertNotIn('<取记忆>', page)
                self.assertIn('本步还有内容' if within_step else '后面还有步骤', page)
                self.assertNotIn('末尾内容', page)
                cursor = re.search(r'接着翻：(工\d+(?::\d+){1,2})', page)
                self.assertIsNotNone(cursor)
                continued = session.run('memory_open', {'chapter': cursor[1]})
                self.assertNotIn('<取记忆>', continued)
                self.assertIn('末尾内容', continued)

    def test_native_request_includes_batch_examples_and_once_per_reply_instruction(self):
        chat, member = self.chat()
        prompt = chat.prompt('deepseek', ['deepseek'], '找几处相关记录', '', [])
        with patch.object(member, '_call', return_value={'content': '好了。'}) as request:
            self.assertEqual(chat.converse('deepseek', prompt), '好了。')
        sent = '\n'.join(m['content'] for m in request.call_args.args[0]['messages'])
        self.assertIn('一次回复里可以同时调用多个工具（例如几次搜索一起发，或几章一起打开），'
                      '只算 1 次翻记录，每轮最多 4 次，次数用完会说明。', sent)

    def test_native_plugin_directory_is_the_tail_of_the_system_message(self):
        # Toggling a plugin must only change the tail; who she is and her memories stay a cacheable prefix.
        chat, member = self.chat()
        plugin_tool = {'type': 'function', 'name': 'mcp__test__shot', 'description': '截一张图。',
                       'parameters': {'type': 'object', 'properties': {}}}

        class Bridge:
            tools = [plugin_tool]

            def __init__(self, *args):
                pass

            def start(self):
                return self

            def take_images(self):
                return []

            def close(self):
                pass

        member.mcp_servers = {'test': {'command': 'not-run'}}
        prompt = chat.prompt('deepseek', ['deepseek'], '找几处相关记录', '', [])
        with patch('memorynet.mcp_client.Bridge', Bridge), \
                patch.object(member, '_call', return_value={'content': '好了。'}) as request:
            self.assertEqual(member.send(prompt, read=str(self.root)), '好了。')
        system = request.call_args.args[0]['messages'][0]['content']
        head, _, tail = system.partition('[MCP 插件工具目录]')
        self.assertIn('memory_search', head)
        self.assertIn('test：截一张图', tail)
        self.assertNotIn('mcp__test__shot', tail)
        self.assertNotIn('\n\n', tail.strip())

    def test_native_open_events_distinguish_work_records_from_chat_chapters(self):
        chat, _ = self.chat()
        session = memory_tools.MemoryTools(chat, 'deepseek')
        with patch.object(chat, 'fulfil', return_value='记录'), patch.object(chat, 'on_event') as event:
            for key in ('工693', '工693:3', '工693:3:4000', '12'):
                self.assertEqual(session.run('memory_open', {'chapter': key}), '记录')
        self.assertEqual([c.args[1]['request'] for c in event.call_args_list if c.args[0] == 'fetch'],
                         ['打开 工作记录 工693', '打开 工作记录 工693:3',
                          '打开 工作记录 工693:3:4000', '打开 第 12 章'])

    def test_native_request_instruction_follows_the_round_limit_setting(self):
        chat, member = self.chat()
        for limit in (2, 6):
            with self.subTest(limit=limit):
                chat.net.set_setting('fetch_rounds', limit)
                prompt = chat.prompt('deepseek', ['deepseek'], '找几处相关记录', '', [])
                with patch.object(member, '_call', return_value={'content': '好了。'}) as request:
                    self.assertEqual(chat.converse('deepseek', prompt), '好了。')
                sent = '\n'.join(m['content'] for m in request.call_args.args[0]['messages'])
                self.assertIn(f'只算 1 次翻记录，每轮最多 {limit} 次，次数用完会说明。', sent)
                self.assertNotIn('每轮最多 4 次', sent)

    def test_invalid_unknown_and_execution_errors_have_tool_reports(self):
        chat, _ = self.chat()
        session = memory_tools.MemoryTools(chat, 'deepseek')
        for args in ('[1]', 'null', '{', {'query': ''}):
            self.assertTrue(session.run('memory_search', args).startswith('错误：'))
        self.assertIn('没有这个工具', session.run('erase_memory', {}))
        self.assertEqual(session.number, 0)
        with patch.object(chat, 'fulfil', side_effect=ValueError('private record')):
            report = session.run('memory_search', {'query': '备份'})
        self.assertIn('ValueError', report)
        self.assertNotIn('private record', report)

    def test_native_and_legacy_skill_fetches_share_the_same_limit(self):
        chat, member = self.chat()
        chat.fetch_rounds = 2
        count, stats = {'memory': 1}, {}
        session = memory_tools.MemoryTools(chat, 'deepseek', stats, count)
        self.assertIn('蓝盒子', session.run('memory_search', {'query': '备份'}))
        self.assertEqual(count['memory'], 2)
        self.assertIn('次数用完', session.run('memory_originals', {'ids': [self.said]}))
        self.assertEqual(stats['limit_hits'], 1)

    def test_originals_keep_the_read_quota_and_private_thought_fence(self):
        chat, _ = self.chat()
        other = chat.net.record('ai', '别人的私密想法', member='claude', session=chapters.PRIVATE)
        session = memory_tools.MemoryTools(chat, 'deepseek')
        result = session.run('memory_originals', {'ids': [other]})
        self.assertNotIn('别人的私密想法', result)
        self.assertIn('不在你能看的记录里', result)
        chat.net._read_quota = 0
        self.assertIn('额度已用完', session.run('memory_originals', {'ids': [self.said]}))

    def test_session_is_closed_after_success_failure_or_stop(self):
        chat, member = self.chat()
        sessions = []

        def answer(prompt, cancelled, tool_session=None, **options):
            sessions.append(tool_session)
            if len(sessions) == 2:
                raise RuntimeError('断开')
            return '好了。'

        with patch.object(member, 'send', answer):
            self.assertEqual(chat.converse('deepseek', '查一下'), '好了。')
            with self.assertRaisesRegex(RuntimeError, '断开'):
                chat.converse('deepseek', '查一下')
        self.assertTrue(all(s.closed for s in sessions))
        self.assertIn('已经结束', sessions[0].run('memory_search', {'query': '备份'}))
        session = memory_tools.MemoryTools(chat, 'deepseek')
        chat._cancel('deepseek').set()
        with self.assertRaisesRegex(RuntimeError, '已停止'):
            session.run('memory_search', {'query': '备份'})

    def test_files_and_memory_tools_coexist_without_enabling_file_writes(self):
        chat, member = self.chat()
        chat.set_project(self.project)
        seen, replies = [], iter([
            call('memory_search', {'query': '备份'}),
            call('write_file', {'path': 'readme.txt', 'content': 'wrong'}),
            {'content': '只能读。'}])

        def request(body, cancelled, *args):
            seen.append(json.loads(json.dumps(body)))
            return next(replies)

        with patch.object(member, '_call', request):
            self.assertEqual(chat.converse('deepseek', '查看', project=None), '只能读。')
        self.assertIn('只能读', seen[-1]['messages'][-1]['content'])
        names = {t['function']['name'] for t in seen[0]['tools']}
        self.assertTrue(memory_tools.NAMES | {'read_file', 'list_files', 'search_project'} <= names)
        self.assertFalse({'write_file', 'replace_in_file', 'run_command'} & names)
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')

    def test_other_members_keep_the_text_entry_and_receive_no_tool_session(self):
        chat, _ = self.chat()
        legacy_gpt = connectors.GPTConnector()
        # GPT now supports native tools; retain every assertion for an older, unsupported backend.
        legacy_gpt._module = type('LegacyGPT', (), {'respond': lambda *args, **options: '你好'})()
        for key, member in [('claude', connectors.CLIConnector('claude')), ('codex', connectors.CLIConnector('codex')),
                            ('gpt', legacy_gpt), ('custom', APIMember('custom', '新人', 'http://127.0.0.1', 'x', Keys()))]:
            chat.members[key] = member
            with patch.object(member, 'send', return_value='你好') as send:
                self.assertEqual(chat.converse(key, '你好'), '你好')
            self.assertNotIn('tool_session', send.call_args.kwargs)
            self.assertIn('"搜索"', chat.tools_block(member=key))

    def test_old_memory_tag_is_not_executed_by_native_sample(self):
        chat, member = self.chat()
        with patch.object(member, 'send', side_effect=['<取记忆>{"搜索":["备份"]}</取记忆>', '好了。']), \
                patch.object(chat, 'fulfil') as fulfil:
            self.assertEqual(chat.converse('deepseek', '查一下'), '好了。')
        fulfil.assert_not_called()

    def test_old_tag_retry_counts_toward_four_replies_without_failing_the_round(self):
        for repeat_legacy in (False, True):
            with self.subTest(repeat_legacy=repeat_legacy):
                chat, member = self.chat()
                legacy = {'content': '<取记忆>{"搜索":["旧标记不执行"]}</取记忆>'}
                replies = iter([legacy] * 5 if repeat_legacy else [legacy] + [
                    call('memory_search', {'query': f'备份{i}'}, f'm{i}') for i in range(4)
                ] + [{'content': '按已有记录回答。'}])
                seen = []

                def request(body, *args):
                    seen.append(json.loads(json.dumps(body)))
                    return next(replies)

                stats = {'sent_chars': 0, 'fetches': 0}
                with patch.object(member, '_call', request), patch.object(chat, 'fulfil', return_value='结果') as fulfil:
                    answer = chat.converse('deepseek', '查一下', stats)
                self.assertIn('请用记忆工具', seen[1]['messages'][-1]['content'])
                self.assertEqual(fulfil.call_count, 0 if repeat_legacy else 3)
                self.assertEqual([c.args[3] for c in fulfil.call_args_list], [] if repeat_legacy else [2, 3, 4])
                self.assertEqual(stats['fetches'], 5)
                self.assertEqual(stats['limit_hits'], 1)
                if repeat_legacy:
                    self.assertIn('次数用完', answer)
                    self.assertEqual(len(seen), 5)
                else:
                    self.assertEqual(answer, '按已有记录回答。')
                    self.assertIn('次数用完', seen[-1]['messages'][-1]['content'])

    def test_each_native_request_keeps_its_receipt_including_streamed_tool_calls(self):
        chat, member = self.chat()
        member.base_url = 'https://api.deepseek.com'
        messages = [call('memory_search', {'query': '备份'}), {'content': '三份备份。'}]
        responses = iter(Answer(events=[{'model': 'test', 'choices': [{'delta': message}]},
                                       {'choices': [], 'usage': DEEPSEEK_USAGE}]) for message in messages)
        with patch('urllib.request.urlopen', side_effect=lambda *a, **kw: next(responses)):
            stats = {'sent_chars': 0, 'fetches': 0}
            self.assertEqual(chat.converse('deepseek', '查备份', stats, show=True), '三份备份。')
        with chat.net.lock:
            rows = chat.net.db.execute('SELECT kind,receipt,retry FROM usage_ledger').fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['kind'] == 'chat' and not r['retry'] for r in rows))
        self.assertEqual([json.loads(r['receipt']) for r in rows], [DEEPSEEK_USAGE] * 2)

    def test_parallel_calls_in_one_reply_cannot_exceed_the_fetch_limit(self):
        chat, member = self.chat()
        chat.fetch_rounds = 1
        batch = call('memory_search', {'query': '备份'})
        batch['tool_calls'] += call('memory_originals', {'ids': [self.said]}, 'c2')['tool_calls']
        replies = iter([batch, {'content': '只有一份结果。'}])
        seen = []
        def request(body, *args):
            seen.append(json.loads(json.dumps(body)))
            return next(replies)
        with patch.object(member, '_call', request):
            stats = {'sent_chars': 0, 'fetches': 0}
            chat.converse('deepseek', '查一下', stats)
        self.assertIn('蓝盒子', seen[-1]['messages'][-1]['content'])
        self.assertEqual(stats['fetches'], 1)
        self.assertEqual(stats.get('limit_hits', 0), 0)

    def test_multiple_native_calls_count_once_per_reply_with_a_limit_of_four(self):
        chat, member = self.chat()
        batches = []
        for i in range(5):
            batch = call('memory_search', {'query': f'备份{i}'}, f's{i}')
            batch['tool_calls'] += call('memory_originals', {'ids': [self.said]}, f'o{i}')['tool_calls']
            batches.append(batch)
        replies, seen = iter(batches + [{'content': '查完了。'}]), []

        def request(body, *args):
            seen.append(json.loads(json.dumps(body)))
            return next(replies)

        stats = {'sent_chars': 0, 'fetches': 0}
        with patch.object(member, '_call', request), patch.object(chat, 'fulfil', return_value='蓝盒子') as fulfil:
            self.assertEqual(chat.converse('deepseek', '查一下', stats), '查完了。')
        self.assertEqual([c.args[3] for c in fulfil.call_args_list], [1, 1, 2, 2, 3, 3, 4, 4])
        for body in seen[1:5]:
            self.assertTrue(all('蓝盒子' in m['content'] for m in body['messages'][-2:]))
        self.assertTrue(all('次数用完' in m['content'] for m in seen[-1]['messages'][-2:]))
        self.assertEqual(stats['fetches'], 5)
        self.assertEqual(stats['limit_hits'], 1)

    def test_routing_keeps_project_progress_and_resets_it_for_memory(self):
        chat, _ = self.chat()
        session = memory_tools.MemoryTools(chat, 'deepseek')
        class Files:
            made_progress = True
            def run(self, name, arguments):
                return '改好了'
        run = session.bind(Files().run)
        self.assertEqual(run('write_file', '{}'), '改好了')
        self.assertTrue(run.__self__.made_progress)
        self.assertIn('蓝盒子', run('memory_search', {'query': '备份'}))
        self.assertFalse(run.__self__.made_progress)

    def test_home_keeps_its_work_ledger_with_home_purpose_and_no_work_tools(self):
        class NativePaid(Paid):
            native_memory = True
        member = NativePaid()
        chat = self.make({'deepseek': member}, project=False)
        home = homenet.Home(self.root / 'home')
        self.addCleanup(home.close)
        home.open_page()
        chat.home_backend, chat.home_actions = home, list(ACTIONS)
        member.answer = tool('home_say', text='在家。')
        with patch.object(member, 'send', wraps=member.send) as send:
            chat._home_round('deepseek', '用户叫你')
        session = send.call_args.kwargs['tool_session']
        self.assertEqual({t['name'] for t in session.tools}, set(memory_tools.LOOKUPS))
        self.assertIsNone(session.fallback)
        with chat.net.lock:
            rows = chat.net.db.execute('SELECT member,kind FROM usage_ledger').fetchall()
        self.assertEqual([tuple(r) for r in rows], [('deepseek', '在家')])
        with home.net('deepseek').lock:
            tables = {r[0] for r in home.net('deepseek').db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('usage_ledger', tables)
