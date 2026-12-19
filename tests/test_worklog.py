"""Work records stay append-only, private by author, and outside memory search."""
import base64
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest.mock import patch

from memorynet import chapters, chatgpt_signin, connectors, fetch, paths, portable, preview, progress, worklog
from memorynet.connectors import CLIConnector, GPTConnector
from memorynet.gpt_tools import ProjectTools, tool_loop
from memorynet.members import APIMember
from memorynet.net import MemoryNet
from memorynet.groupchat import GroupChat
from tests.test_caretaker import FakeModels

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=')


class PayloadTests(unittest.TestCase):
    def test_stream_keys_ignore_transport_metadata_but_keep_text_boundaries(self):
        cases = [
            ('claude', {'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 0,
                'delta': {'type': 'text_delta', 'text': '一'}}},
             {'uuid': 'a', 'session_id': 'a', 'api_message_id': 'a'},
             [('index', 1), ('type', 'thinking_delta')]),
            ('gpt-stream', {'type': 'response.output_text.delta', 'item_id': 'msg1',
                'output_index': 0, 'content_index': 0, 'delta': '一'},
             {'sequence_number': 1, 'obfuscation': 'a'},
             [('type', 'response.reasoning_text.delta'), ('item_id', 'msg2'),
              ('output_index', 1), ('content_index', 1), ('summary_index', 1)]),
            ('deepseek-stream', {'id': 'msg1', 'choices': [
                {'index': 0, 'delta': {'content': '一'}, 'finish_reason': None}]},
             {'created': 1, 'system_fingerprint': 'a'},
             [('id', 'msg2'), ('index', 1), ('field', 'reasoning_content')]),
        ]
        import copy
        for source, event, metadata, boundaries in cases:
            with self.subTest(source=source):
                first = dict(event, **metadata)
                second = dict(event, **{k: 'changed' for k in metadata})
                original = copy.deepcopy(first)
                key = worklog.text_delta(source, first)[0]
                self.assertEqual(key, worklog.text_delta(source, second)[0])
                self.assertEqual(first, original)
                for field, value in boundaries:
                    changed = copy.deepcopy(first)
                    if source == 'claude':
                        target = changed['event']['delta'] if field == 'type' else changed['event']
                        if field == 'type':
                            target['thinking'] = target.pop('text')
                    elif source == 'deepseek-stream' and field != 'id':
                        target = changed['choices'][0]
                        if field == 'field':
                            target['delta'] = {value: '一'}
                        else:
                            target[field] = value
                    else:
                        target = changed
                    if field != 'field':
                        target[field] = value
                    self.assertNotEqual(key, worklog.text_delta(source, changed)[0], field)

    def test_a_tool_schema_with_a_type_property_is_kept_not_crashed(self):
        # 2026-11-06: GPT's work round died with "unhashable type: 'dict'" on Playwright's screenshot tool schema.
        schema = {'name': 'browser_take_screenshot', 'parameters': {'type': 'object', 'properties': {
            'type': {'type': 'string', 'enum': ['png', 'jpeg']}}}}
        self.assertEqual(worklog.public_payload(schema), schema)
        self.assertIsNone(worklog.public_payload({'type': 'reasoning', 'text': '想'}))
        self.assertEqual(worklog.public_payload([{'type': 'response.reasoning_text.delta'}, {'type': 'message'}]),
                         [{'type': 'message'}])


class WorkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-work-test-')
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.project = self.root / '项目'
        self.project.mkdir()
        self.net = MemoryNet(self.root / 'net')
        self.addCleanup(self.net.close)

    def journal(self, member='codex', project=None, **options):
        return worklog.Journal(self.net, member, project or self.project, 1, **options)

    def read(self, journal, member='claude'):
        return worklog.open_chapter(self.net, member, f'工{journal.id}', str)

    def test_raw_thoughts_and_encrypted_items_are_only_returned_to_the_author(self):
        cases = [
            ('deepseek', {'content': '查看源码', 'reasoning_content': '私人的明文思考', 'tool_calls': []}),
            ('gpt', [{'type': 'reasoning', 'encrypted_content': 'opaque-original-ciphertext'},
                     {'type': 'function_call', 'name': 'read_file', 'arguments': '{"path":"a.py"}'}]),
            ('codex', {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': '官方程序的思考'}}),
            ('claude', {'type': 'assistant', 'message': {'content': [
                {'type': 'thinking', 'thinking': '官方程序的思考', 'signature': 'signature-original'},
                {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': 'a.py'}}]}}),
            ('claude', {'type': 'stream_event', 'event': {'type': 'content_block_delta',
                'delta': {'type': 'thinking_delta', 'thinking': '流式思考'}}}),
        ]
        for member, event in cases:
            with self.subTest(member=member, event=event):
                journal = self.journal(member)
                raw = json.dumps(event, ensure_ascii=False, indent=2)
                journal.event(member, raw)
                public, own = self.read(journal, 'other'), self.read(journal, member)
                for secret in ('私人的明文思考', 'opaque-original-ciphertext', '官方程序的思考',
                               'signature-original', '流式思考'):
                    self.assertNotIn(secret, public)
                self.assertIn(raw, own)

    def test_unknown_native_events_fail_closed_and_no_tool_chat_leaves_no_chapter(self):
        journal = self.journal(active=False)
        journal.event('codex', {'type': 'unknown', 'text': '未知的私密字段'})
        journal.finish('普通聊天')
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM work_chapters').fetchone()[0], 0)
        journal = self.journal()
        journal.event('codex', 'unknown unstructured thinking')
        self.assertNotIn('unstructured', self.read(journal))
        self.assertIn('unstructured', self.read(journal, 'codex'))

    def test_lazy_read_round_keeps_comments_before_the_first_action(self):
        journal = self.journal(active=False)
        journal.event('codex', {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '先看入口'}})
        self.assertIsNone(journal.id)
        journal.event('codex', {'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'rg entry'}})
        journal.finish('入口已核对')
        text = self.read(journal)
        self.assertLess(text.index('先看入口'), text.index('rg entry'))

    def test_responses_native_web_search_activates_a_readonly_project_round(self):
        journal = self.journal('gpt', active=False)
        journal.event('gpt-stream', {'type': 'response.output_item.done', 'item': {
            'type': 'web_search_call', 'action': {'type': 'search', 'query': '测试资料'}}})
        journal.finish('资料已核对')
        self.assertIsNotNone(journal.id)
        self.assertIn('测试资料', self.read(journal))

    def test_both_api_loops_keep_unfolded_results_and_final_reasoning(self):
        for responses in (False, True):
            journal = self.journal('gpt' if responses else 'deepseek')
            count = 0
            def request(no_tools):
                nonlocal count
                count += 1
                if responses:
                    return ('结束', [{'type': 'reasoning', 'encrypted_content': 'private-final'}] +
                        ([{'type': 'function_call', 'call_id': '1', 'name': 'read_file', 'arguments': '{}'}]
                         if count == 1 else []))
                return {'content': '结束', 'reasoning_content': 'private-final', 'tool_calls':
                    [{'id': '1', 'function': {'name': 'read_file', 'arguments': '{}'}}] if count == 1 else []}
            tool_loop([], request, threading.Event(), lambda *a: '读取结果' * 20000,
                      responses=responses, journal=journal)
            stored = self.net.db.execute("SELECT * FROM work_steps WHERE chapter=? AND kind='工具结果'", (journal.id,)).fetchone()
            self.assertIn('读取结果' * 20000, worklog.step_value(self.net, stored, own=False))
            self.assertNotIn('private-final', self.read(journal, 'other'))
            self.assertIn('private-final', self.read(journal, journal.member))

    def test_recent_bookmarks_are_project_scoped_bounded_and_not_searchable(self):
        for i in range(4):
            journal = self.journal()
            journal.finish(f'已完成第{i}件事' + '总结内容' * 2000)
        other = self.journal(project=self.root / '别的项目')
        other.finish('不该出现在当前项目')
        text = worklog.recent(self.net, self.project, str)
        self.assertLessEqual(len(text), worklog.RECENT_LIMIT)
        self.assertEqual(text.count(' · codex：'), 3)
        mine = worklog.recent(self.net, self.project, str, reader='codex')  # her own work reads 我 (user 2026-11-19)
        self.assertEqual((mine.count(' · 我：'), mine.count(' · codex：')), (3, 0))
        self.assertEqual(worklog.recent(self.net, self.project, str, reader='gpt').count(' · codex：'), 3)
        self.assertNotIn('第0件事', text)
        self.assertNotIn('不该出现在', text)
        self.assertEqual(chapters.search(self.net, '总结内容'), [])
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM originals').fetchone()[0], 0)
        self.assertFalse(self.net.db.execute("SELECT 1 FROM main.sqlite_master WHERE name='work_steps'").fetchone())

    def test_recent_uses_the_latest_ending_and_keeps_work_still_underway(self):
        with patch.object(worklog, 'now', return_value='2026-11-24T12:00:00.000+00:00'):
            stale = self.journal()
            stale.finish('旧工作已结束')
            continued = self.journal()
            continued.finish('最初的结论')
        with patch.object(worklog, 'now', return_value='2026-11-25T12:00:00.000+00:00'):
            continued.finish('后来的结论')
            continued.append('宿主核对', {'状态': '已核对'})
            underway = self.journal()
        text = worklog.recent(self.net, self.project, str, since='2026-11-25T10:00:00+00:00', reader='codex')
        self.assertEqual(text, f'[这个项目最近的工作]\n工{underway.id} · 我：未收尾，可翻过程。\n工{continued.id} · 我：后来的结论')

    def test_numbered_pages_reconstruct_every_large_result_without_repeating_actions(self):
        journal = self.journal()
        text = ''.join(f'{i:06d} 内容\n' for i in range(6000))
        journal.append('工具结果', {'内容': text})
        journal.finish('完成')
        key, pieces = f'工{journal.id}', []
        import re
        for _ in range(20):
            page = worklog.open_chapter(self.net, 'other', key, str)
            self.assertLess(len(page), chapters.OPEN_CHARS + 1000)
            pieces.append(page)
            match = re.search(r'接着翻：(工[\d:]+)', page)
            if not match:
                break
            key = match[1]
        else:
            self.fail('分页没有结束')
        joined = ''.join(p.split('\n', 1)[1].split('\n本步还有内容')[0].split('\n后面还有步骤')[0] for p in pieces)
        self.assertTrue(json.dumps({'内容': text}, ensure_ascii=False) in joined, '分页重组后内容不一致')
        request, problems = fetch.parse(f'<取记忆>{{"章节":["{key}",12]}}</取记忆>')
        self.assertEqual(request['chapters'], [key, 12])
        self.assertFalse(problems)

    def test_thousands_of_old_steps_open_with_the_beginning_and_last_finish(self):
        journal = self.journal()
        journal.append('开始', '开头的请求')
        for i in range(4726):
            journal.append('工具结果', f'过程{i}：' + '内容' * 100)
        journal.finish('最后一步的实际结论')
        # Host verification can follow the model's finish; it must not hide it.
        worklog.host_result(self.net, journal.id, {'核对': '已核对'})
        before = worklog.snapshot(self.net)
        first = self.read(journal)
        self.assertIn('开头的请求', first)
        self.assertIn('最后一步的实际结论', first)
        self.assertLess(len(first), worklog.PAGE_SIZE + 1000)
        self.assertIn(f'工{journal.id}:结束', first)
        tail = worklog.open_chapter(self.net, 'claude', f'工{journal.id}:结束', str)
        self.assertIn('最后一步的实际结论', tail)
        self.assertNotIn('过程0', tail)
        self.assertEqual(before, worklog.snapshot(self.net), '读取旧记录不能回填或修改')

    def test_first_page_of_a_lookup_record_lists_tools_before_raw_streams(self):
        journal = self.journal()
        journal.append('开始', '工作配置：轻量验收')
        journal.append('claude', '原始过程' + '流' * worklog.PAGE_SIZE)
        journal.tool_result('memory_search', '搜索结果全文', kind='翻记录', arguments={'query': '工作配置'})
        tool_step = self.net.db.execute("SELECT id FROM work_steps WHERE chapter=? AND kind='翻记录'", (journal.id,)).fetchone()[0]
        journal.finish('最后的验收结论')
        before = worklog.snapshot(self.net)
        first = self.read(journal, 'codex')
        self.assertIn('工作配置：轻量验收', first)
        self.assertIn('最后的验收结论', first)
        self.assertIn('memory_search（已返回）', first)
        self.assertIn(f'工{journal.id}:0', first)
        detail = f'工{journal.id}:{tool_step - 1}'
        self.assertIn(detail, first)
        self.assertNotIn('原始过程', first)
        self.assertNotIn('搜索结果全文', first)
        self.assertIn('原始过程', worklog.open_chapter(self.net, 'codex', f'工{journal.id}:0', str))
        self.assertIn('搜索结果全文', worklog.open_chapter(self.net, 'codex', detail, str))
        self.assertNotIn('搜索结果全文', worklog.open_chapter(self.net, 'claude', detail, str))
        self.assertEqual(before, worklog.snapshot(self.net))

    def test_long_finish_and_process_both_keep_their_continuation(self):
        journal = self.journal()
        journal.append('工具结果', '过程开头' + '过' * 12000 + '过程末尾')
        journal.finish('结论开头' + '结' * 12000 + '结论末尾')
        first = self.read(journal)
        self.assertIn('过程开头', first)
        self.assertIn('结论开头', first)
        import re
        keys = re.findall(r'接着翻：(工[\d:]+)', first)
        self.assertEqual(len(keys), 1)
        tail_key, pieces = f'工{journal.id}:结束', []
        for _ in range(5):
            page = worklog.open_chapter(self.net, 'claude', tail_key, str)
            self.assertLess(len(page), worklog.PAGE_SIZE + 1000)
            pieces.append(page)
            match = re.search(r'接着翻：(工\d+:结束:\d+)', page)
            if not match:
                break
            tail_key = match[1]
        self.assertIn('结论末尾', ''.join(pieces))
        self.assertNotIn('过程末尾', ''.join(pieces))

    def test_stream_fragments_share_one_step_without_losing_a_character(self):
        pieces = [f'{i}中\n🙂 ' for i in range(3000)]
        cases = {
            'claude': lambda text, i: {'type': 'stream_event', 'uuid': f'event-{i}',
                'session_id': f'session-{i}', 'api_message_id': f'message-{i}', 'event': {
                'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}}},
            'gpt-stream': lambda text, i: {'type': 'response.output_text.delta', 'item_id': 'msg1',
                                         'output_index': 0, 'content_index': 0, 'sequence_number': i,
                                         'obfuscation': f'noise-{i}', 'delta': text},
            'deepseek-stream': lambda text, i: {'id': 'msg1', 'choices': [
                {'index': 0, 'delta': {'content': text}, 'finish_reason': None}]},
        }
        for source, event in cases.items():
            with self.subTest(source=source):
                journal = self.journal(source.split('-')[0])
                for i, text in enumerate(pieces):
                    journal.event(source, event(text, i))
                # No finish is needed for received fragments to be readable/durable.
                readonly = MemoryNet(self.net.folder, read_only=True)
                try:
                    from memorynet.worklog import step_value
                    row = readonly.db.execute('SELECT * FROM work_steps WHERE chapter=?', (journal.id,)).fetchone()
                    value = json.loads(step_value(readonly, row, False))
                    if source == 'claude':
                        merged = value['event']['delta']['text']
                    elif source == 'gpt-stream':
                        merged = value['delta']
                    else:
                        merged = value['choices'][0]['delta']['content']
                    self.assertEqual(merged, ''.join(pieces))
                finally:
                    readonly.close()
                journal.event('工具调用', {'name': 'run_command', 'arguments': '{}'})
                journal.event('工具结果', {'output': '命令输出'})
                journal.event(source, event('下一段', 0))
                journal.finish('结论')
                rows = self.net.db.execute('SELECT kind FROM work_steps WHERE chapter=? ORDER BY id', (journal.id,)).fetchall()
                self.assertEqual([r['kind'] for r in rows], [source, '工具调用', '工具结果', source, '结束'])

    def test_deepseek_null_fields_still_stream_and_nothing_is_stored_twice(self):
        # 12-08: DeepSeek's "reasoning_content": null made every character its own step, and dropped nulls made
        # almost every step store a second, identical private copy.
        journal = self.journal('deepseek')
        def chunk(field, text):
            other = 'reasoning_content' if field == 'content' else 'content'
            return {'id': 'msg1', 'object': 'chat.completion.chunk', 'choices': [{'index': 0, 'logprobs': None,
                    'finish_reason': None, 'delta': {field: text, other: None}}]}
        for text in ('PRIVATE_', '想', '法'):
            journal.event('deepseek-stream', chunk('reasoning_content', text))
        for text in ('看', '代', '码'):
            journal.event('deepseek-stream', chunk('content', text))
        journal.finish('完成')
        rows = self.net.db.execute('SELECT kind,public,private FROM work_steps WHERE chapter=? ORDER BY id',
                                   (journal.id,)).fetchall()
        self.assertEqual([r['kind'] for r in rows], ['deepseek-stream', 'deepseek-stream', '结束'])
        self.assertTrue(rows[0]['private'])
        self.assertEqual(rows[1]['private'], '')
        self.assertEqual(self.net.db.execute("SELECT count(*) FROM work_fragments WHERE private!=''").fetchone()[0], 2)
        public, own = self.read(journal, 'other'), self.read(journal, 'deepseek')
        self.assertIn('看代码', public)
        self.assertNotIn('PRIVATE_', public)
        self.assertIn('PRIVATE_想法', own)

    def test_released_0_1_278_still_reads_new_records_after_a_fallback(self):
        # Codex 12-08: Leswi may fall back to the released version, which must still open what this version wrote.
        def text_delta_0_1_278(source, value):  # copied from 0.1.278 memorynet/worklog.py, do not update
            if not isinstance(value, dict):
                return None
            path = None
            fields = {'text_delta': 'text', 'thinking_delta': 'thinking', 'input_json_delta': 'partial_json'}
            if source == 'claude' and value.get('type') == 'stream_event':
                event = value.get('event') or {}
                delta = event.get('delta') or {}
                if event.get('type') == 'content_block_delta' and delta.get('type') in fields:
                    path = ('event', 'delta', fields[delta['type']])
            elif source == 'gpt-stream' and (value.get('type') in ('response.output_text.delta',
                    'response.function_call_arguments.delta') or str(value.get('type', '')).startswith('response.reasoning')):
                path = ('delta',)
            elif source == 'deepseek-stream' and len(value.get('choices') or []) == 1:
                delta = value['choices'][0].get('delta') or {}
                fields = set(delta) & {'content', 'reasoning_content'}
                if len(fields) == 1 and not delta.get('tool_calls'):
                    path = ('choices', 0, 'delta', fields.pop())
            if path is None:
                return None
            target = value
            for part in path[:-1]:
                target = target[part]
            text = target.get(path[-1])
            return (path, text) if isinstance(text, str) else None
        def step_value_0_1_278(row, own):
            value = row['private'] if own and row['private'] else row['public']
            fragments = self.net.db.execute('SELECT public,private FROM work_fragments WHERE step=? ORDER BY id',
                                            (row['id'],)).fetchall()
            if not fragments:
                return value
            merged = json.loads(value)
            piece = text_delta_0_1_278(row['kind'], merged)
            if piece is None:
                return value
            texts = [piece[1]]
            for fragment in fragments:
                data = json.loads(fragment['private'] if own and fragment['private'] else fragment['public'])
                texts.append(text_delta_0_1_278(row['kind'], data)[1])
            target = merged
            for part in piece[0][:-1]:
                target = target[part]
            target[piece[0][-1]] = ''.join(texts)
            return json.dumps(merged, ensure_ascii=False)
        cases = {
            'claude': lambda field, text: {'type': 'stream_event', 'uuid': 'u', 'session_id': 's', 'event': {
                'type': 'content_block_delta', 'index': 0 if field == 'text' else 1,
                'delta': {'type': f'{field}_delta', field: text}}},
            'gpt-stream': lambda field, text: {'type': 'response.output_text.delta' if field == 'text'
                else 'response.reasoning_summary_text.delta', 'item_id': field, 'sequence_number': 1, 'delta': text},
            'deepseek-stream': lambda field, text: {'id': 'msg1', 'object': 'chat.completion.chunk', 'choices': [
                {'index': 0, 'delta': {'content': text if field == 'text' else None,
                                       'reasoning_content': text if field == 'thinking' else None}}]},
        }
        for source, chunk in cases.items():
            with self.subTest(source=source):
                journal = self.journal(source.split('-')[0])
                for text in ('PRIVATE_', '想', '法'):
                    journal.event(source, chunk('thinking', text))
                for text in ('看', '代', '码'):
                    journal.event(source, chunk('text', text))
                closing = source == 'deepseek-stream'
                if closing:  # Codex 12-08: the empty closing chunk was merged and lost finish_reason and usage.
                    end = chunk('text', '')
                    end['choices'][0]['finish_reason'] = 'length'
                    end['usage'] = {'total_tokens': 4321}
                    journal.event(source, end)
                journal.finish('完成')
                rows = self.net.db.execute('SELECT * FROM work_steps WHERE chapter=? ORDER BY id', (journal.id,)).fetchall()
                self.assertEqual(len(rows), 4 if closing else 3)
                for own in (False, True):
                    old = ''.join(step_value_0_1_278(row, own) for row in rows)
                    self.assertEqual(old, ''.join(worklog.step_value(self.net, row, own) for row in rows))
                    self.assertIn(json.dumps('看代码', ensure_ascii=False), old)
                    self.assertEqual(json.dumps('PRIVATE_想法', ensure_ascii=False) in old, own)
                    if closing:
                        self.assertIn('"finish_reason": "length"', old)
                        self.assertIn('"total_tokens": 4321', old)

    def test_streamed_tool_arguments_share_one_step_per_call(self):
        # 2026-11-11: GPT's function_call_arguments.delta and Claude's input_json_delta were one step per piece.
        pieces = ['{"pa', 'th": "a', '.py"}']
        cases = {
            'claude': (lambda text, i, block: {'type': 'stream_event', 'uuid': f'event-{i}', 'session_id': f's-{i}',
                'event': {'type': 'content_block_delta', 'index': block,
                          'delta': {'type': 'input_json_delta', 'partial_json': text}}},
                       lambda value: value['event']['delta']['partial_json']),
            'gpt-stream': (lambda text, i, block: {'type': 'response.function_call_arguments.delta',
                'item_id': f'fc{block}', 'output_index': block, 'sequence_number': i, 'obfuscation': f'n-{i}', 'delta': text},
                           lambda value: value['delta']),
        }
        for source, (event, merged) in cases.items():
            with self.subTest(source=source):
                journal = self.journal(source.split('-')[0])
                for i, text in enumerate(pieces):
                    journal.event(source, event(text, i, 1))
                for i, text in enumerate(pieces):  # a second call: its own step
                    journal.event(source, event(text, i + 10, 2))
                rows = self.net.db.execute('SELECT * FROM work_steps WHERE chapter=? ORDER BY id', (journal.id,)).fetchall()
                self.assertEqual(len(rows), 2)
                for row in rows:
                    self.assertEqual(merged(json.loads(worklog.step_value(self.net, row, False))), '{"path": "a.py"}')
                # Text and arguments of the same block index stay apart.
                key = worklog.text_delta(source, event('x', 0, 1))[0]
                text = (worklog.text_delta('claude', {'type': 'stream_event', 'event': {'type': 'content_block_delta',
                        'index': 1, 'delta': {'type': 'text_delta', 'text': 'x'}}}) if source == 'claude' else
                        worklog.text_delta(source, {'type': 'response.output_text.delta', 'item_id': 'fc1',
                                                    'output_index': 1, 'delta': 'x'}))[0]
                self.assertNotEqual(key, text)

    def test_lazy_streams_keep_block_boundaries_and_private_text_private(self):
        journal = self.journal('claude', active=False)
        from itertools import count
        sequence = count()
        def delta(text, index=0, thinking=False):
            i = next(sequence)
            return {'type': 'stream_event', 'uuid': f'event-{i}', 'session_id': f'session-{i}',
                'api_message_id': f'message-{i}', 'event': {'type': 'content_block_delta', 'index': index,
                'delta': {'type': 'thinking_delta', 'thinking': text} if thinking else {'type': 'text_delta', 'text': text}}}
        journal.event('claude', delta('先'))
        journal.event('claude', delta('看'))
        journal.event('claude', delta('PRIVATE_A', 1, True))
        journal.event('claude', delta('PRIVATE_B', 1, True))
        self.assertIsNone(journal.id)
        journal.event('工具调用', {'name': 'read_file'})
        journal.event('claude', delta('再看', 0))
        journal.finish('完成')
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM work_steps WHERE chapter=?', (journal.id,)).fetchone()[0], 5)
        public, own = self.read(journal, 'other'), self.read(journal, 'claude')
        self.assertIn('先看', public)
        self.assertNotIn('PRIVATE_', public)
        self.assertIn('PRIVATE_APRIVATE_B', own)

    def test_stream_raw_events_remain_append_only_and_survive_reopen(self):
        journal = self.journal('claude')
        events = [{'type': 'stream_event', 'uuid': f'event-{i}', 'session_id': f'session-{i}',
                   'api_message_id': f'message-{i}', 'event': {'type': 'content_block_delta', 'index': 0,
                   'delta': {'type': 'text_delta', 'text': text}}} for i, text in enumerate(('一\n', '字🙂', '不丢'))]
        for event in events:
            journal.event('claude', event)
        rows = self.net.db.execute('SELECT public FROM work_steps WHERE chapter=?', (journal.id,)).fetchall()
        fragments = self.net.db.execute('SELECT public,private FROM work_fragments ORDER BY id').fetchall()
        # 12-08: the first event keeps its metadata; continuations keep only the type markers and text, stored once.
        self.assertEqual([json.loads(r[0]) for r in rows], events[:1])
        self.assertEqual([(json.loads(r[0]), r[1]) for r in fragments], [
            ({'type': 'stream_event', 'event': {'type': 'content_block_delta',
                                                'delta': {'type': 'text_delta', 'text': text}}}, '')
            for text in ('字🙂', '不丢')])
        import sqlite3
        for sql in ("UPDATE work_fragments SET public='new'", 'DELETE FROM work_fragments'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.net.db.execute(sql)
        self.net.close()
        self.net = MemoryNet(self.root / 'net')
        self.addCleanup(self.net.close)
        text = self.read(journal)
        self.assertIn(json.dumps('一\n字🙂不丢', ensure_ascii=False), text)

    def test_end_requests_work_through_native_tools_and_legacy_fetch_with_privacy(self):
        journal = self.journal()
        journal.append('开始', '开头')
        journal.append('工具结果', '过' * 20000)
        journal.finish('结论', 'PRIVATE_ERROR')
        from memorynet import memory_tools
        for key in (f'工{journal.id}:结束', f'工{journal.id}:结束:10'):
            request, problems = fetch.parse(f'<取记忆>{{"章节":["{key}"]}}</取记忆>')
            self.assertEqual(request['chapters'], [key])
            self.assertFalse(problems)
            request, problems = memory_tools.request_for('memory_open', {'chapter': key})
            self.assertEqual(request['chapters'], [key])
            self.assertFalse(problems)
        own = worklog.open_chapter(self.net, 'codex', f'工{journal.id}:结束', str)
        public = worklog.open_chapter(self.net, 'claude', f'工{journal.id}:结束', str)
        self.assertIn('PRIVATE_ERROR', own)
        self.assertNotIn('PRIVATE_ERROR', public)
        unfinished = self.journal()
        self.assertIn('还没有结束', worklog.open_chapter(self.net, 'claude', f'工{unfinished.id}:结束', str))

    def test_old_readonly_records_without_fragment_table_still_open(self):
        journal = self.journal()
        journal.append('开始', '旧记录')
        journal.finish('旧结论')
        # Simulate a pre-change work database, entirely in the test's temporary space.
        self.net.db.execute('DROP TABLE work_fragments')
        readonly = MemoryNet(self.net.folder, read_only=True)
        self.addCleanup(readonly.close)
        self.assertIn('旧记录', worklog.open_chapter(readonly, 'claude', f'工{journal.id}', str))
        self.assertIn('旧结论', worklog.open_chapter(readonly, 'claude', f'工{journal.id}:结束', str))

    def test_screenshots_stay_with_steps_and_total_cap_cannot_be_bypassed_by_inline_images(self):
        journal = self.journal('claude')
        event = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'content': [
            {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png',
                                      'data': base64.b64encode(PNG).decode()}}]}]}}
        with patch.object(worklog, 'IMAGE_LIMIT', len(PNG)):
            journal.event('claude', event)
            journal.event('claude', event)
        rows = self.net.db.execute('SELECT id,image FROM work_steps WHERE image IS NOT NULL').fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(worklog.picture(self.net, journal.id, rows[0]['id']), PNG)
        all_text = str([tuple(r) for r in self.net.db.execute('SELECT public,private FROM work_steps')])
        self.assertNotIn(base64.b64encode(PNG).decode(), all_text)
        self.assertIn('已达总上限', all_text)
        self.assertIn('工图', self.read(journal))

    def test_work_db_survives_chat_restore_and_roundtrips_readonly_and_export(self):
        old = self.net.snapshot()
        journal = self.journal()
        step = journal.append('截图', {'说明': '中文截图'}, image=PNG)
        journal.finish('原样交活的总结')
        before = [tuple(r) for r in self.net.db.execute('SELECT * FROM work_steps')]
        self.net.close()
        self.net.file.write_bytes(old)
        self.net = MemoryNet(self.root / 'net')
        self.addCleanup(self.net.close)
        self.assertEqual(before, [tuple(r) for r in self.net.db.execute('SELECT * FROM work_steps')])
        readonly = MemoryNet(self.root / 'net', read_only=True)
        self.addCleanup(readonly.close)
        self.assertIn('原样交活', worklog.open_chapter(readonly, 'claude', f'工{journal.id}', str))
        with self.assertRaisesRegex(RuntimeError, '只读'):
            worklog.Journal(readonly, 'codex', self.project, 1)
        files, _ = portable._space_files(self.net)
        portable._install_space(files, self.root / 'import', self.net.protector)
        imported = MemoryNet(self.root / 'import')
        self.addCleanup(imported.close)
        self.assertEqual(worklog.picture(imported, journal.id, step), PNG)

    def test_a_plugin_screenshot_is_kept_in_her_work_record(self):
        # 2026-11-06: the browser plugin replaced Leswi's preview tool, which used to keep its screenshots here.
        journal = self.journal()

        class Shots:
            def take_images(self):
                return [('插件截图.png', PNG, 'png')]

        runner = ProjectTools(self.project, commands=True)
        runner.journal, runner.bridge = journal, Shots()
        self.assertEqual(len(runner.take_images()), 1)
        step = self.net.db.execute('SELECT id FROM work_steps WHERE image IS NOT NULL').fetchone()[0]
        self.assertEqual(worklog.picture(self.net, journal.id, step), PNG)

    def test_official_cli_process_output_is_captured_for_both_members(self):
        fixture = pathlib.Path(__file__).with_name('fake_cli.py')
        for provider in ('codex', 'claude'):
            journal = self.journal(provider)
            connector = CLIConnector(provider, exe=sys.executable)
            with patch.object(paths, 'APP_DATA', self.root / 'app'), \
                 patch.dict(os.environ, {'FAKE_CLI_LOG': str(self.root / 'seen.json')}), \
                 patch.object(connectors, 'cli_args', side_effect=lambda exe, args, stdin=True: [sys.executable, '-B', str(fixture), provider, *args]):
                answer = connector.send('WORK_LOG_EVENTS', project=self.project, journal=journal)
            journal.finish(answer)
            public, own = self.read(journal, 'other'), self.read(journal, provider)
            self.assertIn('readme.txt', public)
            self.assertIn('退出码', public)
            self.assertNotIn('NATIVE_PRIVATE', public)
            self.assertIn('NATIVE_PRIVATE', own)

    def test_gpt_and_deepseek_adapters_pass_the_journal_to_the_real_shared_loop(self):
        deepseek = APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'test', None)
        journal = self.journal('deepseek')
        messages = [{'content': '', 'reasoning_content': 'API_PRIVATE', 'tool_calls': [
            {'id': 'x', 'function': {'name': 'read_file', 'arguments': '{"path":"a.txt"}'}}]},
            {'content': '看完了', 'reasoning_content': 'API_PRIVATE_FINAL'}]
        (self.project / 'a.txt').write_text('中文内容', encoding='utf-8')
        with patch.object(deepseek, '_call', side_effect=messages):
            self.assertEqual(deepseek.send('查看', read=self.project, journal=journal), '看完了')
        self.assertIn('中文内容', self.read(journal, 'other'))
        self.assertNotIn('API_PRIVATE', self.read(journal, 'other'))
        streams = []
        for item in ({'type': 'function_call', 'call_id': 'x', 'name': 'read_file', 'arguments': '{"path":"a.txt"}'},
                     {'type': 'reasoning', 'encrypted_content': 'GPT_PRIVATE_FINAL'}):
            events = [{'type': 'response.output_item.done', 'item': item}, {'type': 'response.completed'}]
            if item['type'] == 'reasoning':
                events.insert(0, {'type': 'response.output_text.delta', 'delta': '看完了'})
            streams.append(io.BytesIO(''.join('data: ' + json.dumps(e) + '\n\n' for e in events).encode()))
        gpt = GPTConnector(model='test')
        journal = self.journal('gpt')
        with patch.object(gpt, 'module', return_value=chatgpt_signin), patch.object(chatgpt_signin, '_sent', side_effect=streams):
            self.assertEqual(gpt.send('查看', read=self.project, journal=journal), '看完了')
        self.assertIn('中文内容', self.read(journal, 'other'))
        self.assertNotIn('GPT_PRIVATE_FINAL', self.read(journal, 'other'))
        self.assertIn('GPT_PRIVATE_FINAL', self.read(journal, 'gpt'))

    def test_groupchat_stores_one_chapter_across_fetch_calls_and_protects_fetched_thinking(self):
        source = self.journal('codex')
        source.event('codex', {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'FETCH_PRIVATE'}})
        source.append('读文件', {'文件': 'original.py'})
        source.finish('先前的交活总结')
        class Member:
            label, records_work, can_read_project = 'Codex', True, True
            calls = 0
            def send(inner, prompt, cancelled=None, journal=None, **options):
                inner.calls += 1
                if inner.calls == 1:
                    journal.event('工具调用', {'name': 'read_file', 'arguments': '{}'})
                    return f'<取记忆>{{"章节":["工{source.id}"]}}</取记忆>'
                self.assertIn('FETCH_PRIVATE', str(prompt))
                return '已经核对过。<记忆>[]</记忆>收尾说明。'
        with patch.object(paths, 'APP_DATA', self.root / 'app'):
            chat = GroupChat(self.net.folder, members={'codex': Member()}, models=FakeModels())
        self.addCleanup(chat.net.close)
        self.addCleanup(lambda: preview.stop(self.project))
        chat.set_project(self.project)
        result = chat._timed('codex', '核对', project=self.project, free=False)
        self.assertNotIn('error', result)
        self.assertEqual(chat.net.db.execute('SELECT count(*) FROM work_chapters').fetchone()[0], 2)
        latest = chat.net.db.execute('SELECT max(id) FROM work_chapters').fetchone()[0]
        text = worklog.open_chapter(chat.net, 'claude', f'工{latest}', str)
        self.assertNotIn('FETCH_PRIVATE', text)
        self.assertIn('已经核对过。收尾说明。', chat.recent_changes('codex'))
        request, problems = fetch.parse(f'<取记忆>{{"章节":["工{source.id}"]}}</取记忆>')
        self.assertIn('original.py', chat.fulfil('claude', request, problems, 1))
        self.assertNotIn('FETCH_PRIVATE', chat.fulfil('claude', request, problems, 1))
        step = source.append('截图', {'说明': '截图'}, image=PNG)
        from memorynet.attachments import take_request
        keys, problems, full = take_request(f'<取图>{{"图":["工图{source.id}-{step}"]}}</取图>')
        _, pictures = chat.take_pictures(keys, problems, full=full)
        self.assertEqual(pictures[0][1], PNG)

    def test_groupchat_failure_keeps_finished_steps_and_an_error_bookmark(self):
        class Member:
            label, records_work = 'Codex', True
            def send(inner, prompt, cancelled=None, journal=None, **options):
                journal.event('工具调用', {'name': 'run_command', 'arguments': '{"command":"test"}'})
                journal.event('工具结果', {'output': '退出码 1，断言失败'})
                raise RuntimeError('已停止。')
        with patch.object(paths, 'APP_DATA', self.root / 'app'):
            chat = GroupChat(self.root / 'failed-net', members={'codex': Member()}, models=FakeModels())
        self.addCleanup(chat.net.close)
        self.addCleanup(lambda: preview.stop(self.project))
        chat.set_project(self.project)
        result = chat._timed('codex', '测试', project=self.project, free=False)
        self.assertIn('error', result)
        text = worklog.open_chapter(chat.net, 'claude', '工1', str)
        self.assertIn('断言失败', text)
        self.assertIn('异常或停止', text)
        self.assertIn('本轮异常或停止', chat.recent_changes())

    def test_work_tools_without_a_project_get_one_number_and_keep_private_results_private(self):
        class Member:
            label, records_work, native_memory = 'GPT', True, True
            def send(inner, prompt, cancelled=None, tool_session=None, journal=None, **options):
                if '只聊天' in prompt:
                    return '收到'
                value = tool_session.run('memory_search', {'query': '纸船'})
                self.assertIn('仅作者可读的试验笔记', value)
                journal.event('工具调用', {'id': 'test-call', 'name': 'mcp__test__lookup', 'arguments': '{"query":"试验参数"}'})
                journal.event('工具结果', {'id': 'test-call', 'name': 'mcp__test__lookup', 'output': '插件的试验结果'})
                return '工作完成'

        with patch.object(paths, 'APP_DATA', self.root / 'app'):
            chat = GroupChat(self.root / 'unbound-net', members={'gpt': Member()}, models=FakeModels())
        self.addCleanup(chat.net.close)
        chapters.add_note(chat.net, 'gpt', '纸船', '仅作者可读的试验笔记', None)
        speech_only = chat._timed('gpt', '只聊天', free=False)
        self.assertIsNone(speech_only.get('work_chapter'))
        user_id = chat.net.record('user', '请查资料')
        outcome = chat._timed('gpt', '请查资料', free=False)
        self.assertNotIn('error', outcome)
        self.assertEqual(outcome['work_chapter'], 1)
        saved = chat._finish('gpt', outcome, user_id)
        self.assertEqual(progress.reply_timing(chat.net, saved['id'])['chapter'], 1)
        public = worklog.open_chapter(chat.net, 'claude', '工1', str)
        own = worklog.open_chapter(chat.net, 'gpt', '工1', str)
        for name in ('memory_search', 'mcp__test__lookup'):
            self.assertIn(name, public)
        self.assertIn('已返回', public)
        for detail in ('仅作者可读的试验笔记', '试验参数', '插件的试验结果'):
            self.assertIn(detail, own)
            self.assertNotIn(detail, public)
        request, problems = fetch.parse('<取记忆>{"章节":["工1"]}</取记忆>')
        self.assertIn('mcp__test__lookup', chat.fulfil('gpt', request, problems, 1))

    def test_open_ending_includes_appended_host_verification(self):
        journal = self.journal()
        journal.finish('成员汇报')
        before = self.net.db.execute('SELECT id, kind, public FROM work_steps WHERE chapter=?', (journal.id,)).fetchall()
        worklog.host_result(self.net, journal.id, {'实际文件变化': {'modified': ['确认后的.txt']}, '状态': '完成'})
        worklog.host_result(self.net, journal.id, {'已合回': ['确认后的.txt'], '未合回': ['冲突.txt']})

        tail = worklog.open_chapter(self.net, journal.member, f'工{journal.id}:结束', str)
        self.assertIn('成员汇报', tail)
        self.assertIn('实际文件变化', tail)
        self.assertIn('未合回', tail)
        self.assertIn('冲突.txt', tail)
        self.assertEqual(self.net.db.execute('SELECT id, kind, public FROM work_steps WHERE id=?', (before[0]['id'],)).fetchall(),
                         before)

    def test_projectless_trace_records_actual_cli_and_api_outcomes(self):
        claude = worklog.Journal(self.net, 'claude', '', 1, active=False)
        claude.event('claude', {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 'lookup', 'name': 'WebSearch', 'input': {'query': '私下测试词'}}]}})
        claude.event('claude', {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'lookup', 'is_error': True, 'content': '服务拒绝本次调用'}]}})
        claude.finish('查过了')
        public = self.read(claude, 'gpt')
        self.assertIn('WebSearch', public)
        self.assertIn('未成功', public)
        self.assertNotIn('私下测试词', public)
        self.assertIn('服务拒绝本次调用', self.read(claude, 'claude'))

        gpt = worklog.Journal(self.net, 'gpt', '', 2, active=False)
        replies = iter(({'tool_calls': [{'id': 'blocked', 'function': {'name': 'read_file', 'arguments': '{}'}}]},
                        {'content': '收尾'}))
        tool_loop([], lambda _: next(replies), threading.Event(), journal=gpt)
        gpt.finish('收尾')
        public = self.read(gpt)
        self.assertIn('read_file', public)
        self.assertIn('未执行', public)
        self.assertNotIn('工具调用', public)

    def test_previous_steps_cannot_be_updated_or_deleted(self):
        journal = self.journal()
        journal.append('工具结果', {'结果': '原文'})
        import sqlite3
        for sql in ('UPDATE work_steps SET public=\'new\'', 'DELETE FROM work_steps',
                    'UPDATE work_chapters SET member=\'other\'', 'DELETE FROM work_chapters'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.net.db.execute(sql)

    def test_interrupted_api_streams_keep_the_thinking_already_received(self):
        journal = self.journal('gpt')
        event = {'type': 'response.reasoning_summary_text.delta', 'delta': 'PARTIAL_GPT_PRIVATE'}
        stream = io.BytesIO(('data: ' + json.dumps(event) + '\n\n').encode())
        with self.assertRaises(RuntimeError):
            chatgpt_signin._consume_items(stream, threading.Event(), journal=journal)
        self.assertIn('PARTIAL_GPT_PRIVATE', self.read(journal, 'gpt'))
        self.assertNotIn('PARTIAL_GPT_PRIVATE', self.read(journal, 'other'))
        journal = self.journal('deepseek')
        event = {'choices': [{'delta': {'reasoning_content': 'PARTIAL_DS_PRIVATE'}}]}
        stream = io.BytesIO(('data: ' + json.dumps(event) + '\n').encode())
        with self.assertRaises(RuntimeError):
            APIMember.read_stream(stream, None, threading.Event(), journal=journal)
        self.assertIn('PARTIAL_DS_PRIVATE', self.read(journal, 'deepseek'))
        self.assertNotIn('PARTIAL_DS_PRIVATE', self.read(journal, 'other'))

    def test_tool_results_remain_recorded_when_the_next_tool_raises(self):
        journal = self.journal()
        reply = {'content': '先查看再改', 'tool_calls': [
            {'id': '1', 'function': {'name': 'read_file', 'arguments': '{}'}},
            {'id': '2', 'function': {'name': 'write_file', 'arguments': '{}'}}]}
        def run(name, args):
            if name == 'write_file':
                raise RuntimeError('模拟磁盘故障')
            return '已经读到的结果'
        with self.assertRaisesRegex(RuntimeError, '磁盘故障'):
            tool_loop([], lambda _: reply, threading.Event(), run, journal=journal)
        journal.finish('', '模拟磁盘故障')
        text = self.read(journal)
        self.assertIn('已经读到的结果', text)
        self.assertIn('异常或停止', text)
        self.assertIn('模拟磁盘故障', self.read(journal, 'codex'))

    def test_errors_cannot_republish_private_thoughts_in_public_bookmarks(self):
        journal = self.journal('claude')
        journal.event('claude', {'type': 'result', 'is_error': True, 'result': 'ERROR_PRIVATE_THOUGHT'})
        journal.finish('', 'failure: ERROR_PRIVATE_THOUGHT')
        self.assertNotIn('ERROR_PRIVATE_THOUGHT', self.read(journal, 'other'))
        self.assertNotIn('ERROR_PRIVATE_THOUGHT', worklog.recent(self.net, self.project, str))
        self.assertIn('ERROR_PRIVATE_THOUGHT', self.read(journal, 'claude'))


if __name__ == '__main__':
    unittest.main()
