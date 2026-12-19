"""GPT native memory: scripted Responses streams, real disposable work records, no account access."""
import base64
from contextlib import contextmanager
import json
import re
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memorynet import chapters, chatgpt_signin, connectors, memory_tools, worklog
from memorynet.gpt_tools import CHANGE_STEPS, WEB_SEARCH
from tests.test_build import Base
from tests.test_gpt_tools import stream


def function(name, arguments, cid):
    return {'type': 'function_call', 'id': 'fc_' + cid, 'call_id': cid, 'name': name,
            'arguments': json.dumps(arguments, ensure_ascii=False)}


def response(*items, text='', usage=None):
    events = [{'type': 'response.output_item.done', 'item': item} for item in items]
    if text:
        events.append({'type': 'response.output_text.delta', 'delta': text})
    events.append({'type': 'response.completed', 'response': {'status': 'completed', 'model': 'gpt-test',
                   'usage': usage or {'input_tokens': 10, 'output_tokens': 3, 'total_tokens': 13}}})
    return stream(*events)


class GPTMemoryTests(Base):
    def chat(self):
        member = connectors.GPTConnector('gpt-test')
        chat = self.make({'gpt': member}, project=False)
        self.said = chat.net.record('user', '存档先备份，蓝盒子里有三份备份。')
        chapters.index_originals(chat.net)
        return chat, member

    @contextmanager
    def requests(self, script):
        sent = []

        def request(url, data=None, token=None, form=False):
            sent.append(json.loads(json.dumps(data, ensure_ascii=False)))
            return script(len(sent) - 1, sent[-1])

        # No real credentials or network requests are read, even when converse builds its normal prompt.
        with patch.object(chatgpt_signin, '_request', request), patch.object(chatgpt_signin, '_access', return_value='test-only'):
            yield sent

    def test_long_work_record_opens_and_continues_in_the_same_responses_history(self):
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
                reasoning = {'type': 'reasoning', 'id': 'rs_work', 'encrypted_content': 'opaque', 'summary': []}
                opening = function('memory_open', {'chapter': f'工{journal.id}'}, 'open')
                continued = []

                def script(index, body):
                    if index == 0:
                        return response(reasoning, opening)
                    report = body['input'][-1]
                    self.assertEqual(report['type'], 'function_call_output')
                    self.assertNotIn('<取记忆>', report['output'])
                    if index == 1:
                        self.assertEqual(report['call_id'], 'open')
                        self.assertNotIn('末尾内容', report['output'])
                        self.assertIn('本步还有内容' if within_step else '后面还有步骤', report['output'])
                        cursor = re.search(r'接着翻：(工\d+(?::\d+){1,2})', report['output'])
                        self.assertIsNotNone(cursor)
                        continued.append(function('memory_open', {'chapter': cursor[1]}, 'continue'))
                        return response(continued[-1])
                    self.assertEqual(index, 2)
                    self.assertEqual(report['call_id'], 'continue')
                    self.assertIn('末尾内容', report['output'])
                    return response(text='已经读到末尾。')

                stats = {'sent_chars': 0, 'fetches': 0}
                with self.requests(script) as sent:
                    prompt = chat.prompt('gpt', ['gpt'], '打开长工作记录并接着翻', '', [])
                    self.assertIn('memory_open', str(prompt))
                    self.assertEqual(chat.converse('gpt', prompt, stats), '已经读到末尾。')
                self.assertEqual(stats['fetches'], 2)
                self.assertEqual(len(sent), 3)
                # A chat without a project still reads files, read only.
                self.assertEqual({t['name'] for t in sent[0]['tools'] if t['type'] == 'function'},
                                 memory_tools.NAMES | {'list_files', 'read_file', 'search_project'})
                self.assertNotIn('[MCP 插件工具目录]', sent[0]['instructions'])
                self.assertEqual(sent[0]['tools'][0], WEB_SEARCH)
                for tool in sent[0]['tools'][1:]:
                    self.assertNotIn('function', tool)  # Responses definitions, not Chat Completions wrappers.
                self.assertIn(reasoning, sent[1]['input'])
                self.assertIn(opening, sent[1]['input'])
                self.assertIn(continued[0], sent[2]['input'])
                self.assertEqual([i['call_id'] for i in sent[2]['input'] if i.get('type') == 'function_call_output'],
                                 ['open', 'continue'])
                self.assertFalse(sent[0]['store'])

    def test_multiple_calls_count_once_and_a_later_reply_uses_the_next_setting_allowance(self):
        chat, _ = self.chat()
        for limit in (1, 2, 0):
            with self.subTest(limit=limit):
                chat.net.set_setting('fetch_rounds', limit)
                batches = [
                    [function('memory_search', {'query': '备份'}, 'search'),
                     function('memory_originals', {'ids': [self.said]}, 'original')],
                    [function('memory_search', {'query': '蓝盒子'}, 'next')],
                    [function('memory_originals', {'ids': [self.said]}, 'last')],
                ]
                stats, numbers = {'sent_chars': 0, 'fetches': 0}, []
                original = chat.fulfil

                def fulfil(member, request, problems, number, stats):
                    numbers.append(number)
                    return original(member, request, problems, number, stats)

                def script(index, body):
                    if index < len(batches):
                        return response(*batches[index])
                    return response(text='按现有记录回答。')

                with self.requests(script) as sent, patch.object(chat, 'fulfil', fulfil):
                    prompt = chat.prompt('gpt', ['gpt'], '同时搜索和读原话，再翻下一处', '', [])
                    self.assertEqual(chat.converse('gpt', prompt, stats), '按现有记录回答。')
                outputs = [i for i in sent[-1]['input'] if i.get('type') == 'function_call_output']
                self.assertEqual([i['call_id'] for i in outputs], ['search', 'original', 'next', 'last'])
                self.assertEqual(numbers, [1, 1, 2] if limit == 2 else [1, 1] if limit == 1 else [])
                self.assertEqual(stats['fetches'], 3)
                self.assertEqual(stats['limit_hits'], 3 - limit)
                for out in outputs[:2]:
                    self.assertIn('次数用完' if limit == 0 else '蓝盒子', out['output'])
                self.assertIn('次数用完', outputs[-1]['output'])
                initial = sent[0].get('instructions', '') + json.dumps(sent[0]['input'], ensure_ascii=False)
                self.assertIn(f'每轮最多 {limit} 次', initial)
                self.assertNotIn('每轮最多 4 次', initial)

    def test_memory_and_legacy_skill_calls_share_one_round_budget(self):
        chat, _ = self.chat()
        chat.net.set_setting('fetch_rounds', 2)

        def script(index, body):
            if index == 0:
                return response(function('memory_search', {'query': '备份'}, 'first'))
            if index == 1:
                return response(text='<取记忆>{"技能":["不存在的测试技能"]}</取记忆>')
            if index == 2:
                return response(function('memory_search', {'query': '蓝盒子'}, 'over'))
            self.assertIn('次数用完', body['input'][-1]['output'])
            return response(text='不再翻记录。')

        stats = {'sent_chars': 0, 'fetches': 0}
        with self.requests(script):
            self.assertEqual(chat.converse('gpt', '先搜索再读技能', stats), '不再翻记录。')
        self.assertEqual(stats['fetches'], 3)
        self.assertEqual(stats['limit_hits'], 1)

    def test_native_work_actions_register_through_responses_and_run_at_finish(self):
        chat, _ = self.chat()

        def script(index, body):
            if index == 0:
                self.assertTrue(memory_tools.WORK_ONLY <= {tool.get('name') for tool in body['tools']})
                return response(function('skill_read', {'name': '画图'}, 'read'),
                                function('handoff', {'成员': '用户'}, 'pass'),
                                function('note_self', {'标题': 'GPT 自测', '内容': '测试内容'}, 'note'))
            outputs = {i['call_id']: i['output'] for i in body['input'] if i.get('type') == 'function_call_output'}
            self.assertIn('[技能：画图]', outputs['read'])
            self.assertIn('已登记', outputs['pass'])
            self.assertIn('已登记', outputs['note'])
            self.assertFalse(chapters.own_notes(chat.net, 'gpt'))
            return response(text='请你看看。')

        with self.requests(script):
            outcome = chat._timed('gpt', '测试三个工具')
        self.assertEqual(outcome['fetches'], 1)
        self.assertNotIn('error', outcome)
        saved = chat._finish('gpt', outcome, self.said)
        self.assertTrue(saved['handoff']['user'])
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertEqual([note['body'] for note in chapters.own_notes(chat.net, 'gpt')], ['测试内容'])

    def test_mixed_memory_files_plugins_screenshots_receipts_and_cleanup(self):
        chat, member = self.chat()
        png = b'\x89PNG\r\n\x1a\n' + b'0' * 32
        shot = ('测试截图.png', png, 'png')
        plugin_tool = {'type': 'function', 'name': 'mcp__test__shot', 'parameters': {'type': 'object', 'properties': {}}}
        member.mcp_servers = {'test': {'command': 'not-run'}}
        for mode in ('chat', 'read', 'project'):
            with self.subTest(mode=mode):
                pending, closed, ran, receipts, chunks = [], [], [], [], []

                class Bridge:
                    tools = [plugin_tool]

                    def __init__(self, *args):
                        pass

                    def start(self):
                        return self

                    def call(self, name, arguments):
                        ran.append((name, arguments))
                        pending.append(shot)
                        return '附了一张图'

                    def take_images(self):
                        images = list(pending)
                        pending.clear()
                        return images

                    def close(self):
                        closed.append(True)

                calls = [function('memory_search', {'query': '备份'}, 'mem'),
                         function(plugin_tool['name'], {}, 'shot')]
                if mode != 'chat':
                    calls.insert(1, function('read_file', {'path': 'readme.txt'}, 'file'))

                def script(index, body):
                    if index == 0:
                        names = {t['name'] for t in body['tools'] if t['type'] == 'function'}
                        self.assertTrue(memory_tools.NAMES <= names)
                        self.assertTrue({'get_tool_instructions', 'call_tool'} <= names)
                        self.assertNotIn(plugin_tool['name'], names)
                        directory = {line.split('：', 1)[0] for line in body['instructions'].splitlines() if '：' in line}
                        self.assertIn('test', directory)
                        self.assertNotIn(plugin_tool['name'], body['instructions'])
                        self.assertTrue(memory_tools.NAMES.isdisjoint(directory))
                        # The plugin directory is the tail, so the memory prefix stays cacheable.
                        head, _, tail = body['instructions'].partition('[MCP 插件工具目录]')
                        self.assertTrue(head.strip())
                        self.assertNotIn('\n\n', tail.strip())
                        self.assertEqual('run_command' in names, mode == 'project')
                        return response(*calls)
                    self.assertEqual(index, 1)
                    history = body['input']
                    outputs = [i for i in history if i.get('type') == 'function_call_output']
                    self.assertEqual([i['call_id'] for i in outputs], [c['call_id'] for c in calls])
                    self.assertIn('蓝盒子', outputs[0]['output'])
                    if mode != 'chat':
                        self.assertIn('原来的内容', outputs[1]['output'])
                    self.assertEqual(history[-1]['content'][1]['image_url'],
                                     'data:image/png;base64,' + base64.b64encode(png).decode('ascii'))
                    return response(text='看完了。')

                session = memory_tools.MemoryTools(chat, 'gpt')
                options = {mode: self.project} if mode != 'chat' else {}
                with self.requests(script), patch('memorynet.mcp_client.Bridge', Bridge):
                    self.assertEqual(member.send(chat.prompt('gpt', ['gpt'], '看记录、文件和截图', '', []),
                                                 tool_session=session,
                                                 usage=lambda data, model: receipts.append((data, model)),
                                                 on_text=chunks.append, **options), '看完了。')
                self.assertEqual(session.count['memory'], 1)
                self.assertEqual(len(receipts), 2)  # One usage callback for EACH request, including the tool-only reply.
                self.assertTrue(all(model == 'gpt-test' and data['total_tokens'] == 13 for data, model in receipts))
                if mode != 'project':
                    self.assertIn('看完了。', ''.join(chunks))
                self.assertEqual(ran, [(plugin_tool['name'], '{}')])
                self.assertEqual(closed, [True])
                self.assertEqual(member.take_shots(), [shot])
                self.assertEqual(member.take_shots(), [])

    def test_plugin_is_closed_even_when_a_later_response_fails(self):
        chat, member = self.chat()
        bridge = Mock(tools=[])
        bridge.start.return_value = bridge
        bridge.take_images.return_value = []
        member.mcp_servers = {'test': {}}
        session = memory_tools.MemoryTools(chat, 'gpt')

        def script(index, body):
            if index == 0:
                return response(function('memory_search', {'query': '备份'}, 'mem'))
            raise RuntimeError('测试中断')

        with self.requests(script), patch('memorynet.mcp_client.Bridge', return_value=bridge):
            with self.assertRaisesRegex(RuntimeError, '测试中断'):
                member.send('翻记录', read=self.project, tool_session=session)
        bridge.close.assert_called_once_with()

    def test_draw_and_plain_writer_never_receive_memory_tools(self):
        _, member = self.chat()
        session = Mock()
        job = Mock()
        job.result.return_value = ['test-drawing']
        bridge = Mock()
        bridge.submit.return_value = job
        drawn = []
        with patch('memorynet.chatgpt_web.bridge', return_value=bridge), \
                patch.object(chatgpt_signin, 'respond_with_tools', side_effect=AssertionError('drawing used tools')):
            self.assertEqual(member.send('画画', drawn=drawn, tool_session=session), '画好了。')
        self.assertEqual(drawn, ['test-drawing'])
        session.bind.assert_not_called()
        member.plain = True
        self.assertFalse(memory_tools.enabled(member))
        with patch.object(chatgpt_signin, 'respond', return_value='仅书签'), \
                patch.object(chatgpt_signin, 'respond_with_tools', side_effect=AssertionError('writer used tools')):
            self.assertEqual(member.send('写书签', tool_session=session), '仅书签')
        session.bind.assert_not_called()

    def test_unsupported_backend_keeps_legacy_markers_without_tool_session(self):
        chat, member = self.chat()
        replies = iter(['<取记忆>{"搜索":["备份"]}</取记忆>', '蓝盒子里有三份备份。'])

        def legacy(prompt, model, cancelled, images=(), effort='', usage=None):
            return next(replies)

        member._module = SimpleNamespace(respond=Mock(wraps=legacy))
        self.assertFalse(memory_tools.enabled(member))
        stats = {'sent_chars': 0, 'fetches': 0}
        prompt = chat.prompt('gpt', ['gpt'], '找备份', '', [])
        self.assertNotIn('memory_search', str(prompt))
        with patch.object(chat, 'fulfil', wraps=chat.fulfil) as fulfil:
            self.assertEqual(chat.converse('gpt', prompt, stats), '蓝盒子里有三份备份。')
        self.assertEqual(stats['fetches'], 1)
        self.assertEqual(fulfil.call_count, 1)
        self.assertTrue(all('tool_session' not in call.kwargs for call in member._module.respond.call_args_list))

    def test_memory_wrapper_keeps_change_loop_cap_and_command_progress(self):
        chat, member = self.chat()
        session = memory_tools.MemoryTools(chat, 'gpt')
        observed = {}

        def loop(history, request, cancelled, run_tool, **options):
            observed.update(options)
            runner = run_tool.__self__
            self.assertTrue(runner.commands)
            with patch.object(runner.runner, 'run_command', return_value='检查通过') as command:
                self.assertEqual(run_tool('run_command', '{"command":"test"}'), '检查通过')
                command.assert_called_once_with(command='test')
            return '检查完毕。'

        with patch.object(chatgpt_signin, 'tool_loop', loop):
            self.assertEqual(member.send('检查', project=self.project, tool_session=session), '检查完毕。')
        self.assertTrue(observed['responses'])
        self.assertEqual(observed['max_steps'], CHANGE_STEPS)
