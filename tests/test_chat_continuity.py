"""Claude ordinary-chat continuity at the sending boundary."""
from contextlib import nullcontext
from io import BytesIO
import json
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memorynet import chat_continuity as chat, connector_claude, layers
from memorynet.connectors import CLIConnector
from memorynet.memory_tools import ROUNDS


class ClaudeContinuityTests(unittest.TestCase):
    def test_managed_launch_and_late_notifications_cannot_end_or_reopen_sibling_tasks(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        session._control = Mock(side_effect=['one', 'two'])
        answer = {'type': 'result', 'result': '全部结束'}
        start = {'type': 'system', 'subtype': 'task_started', 'task_id': 'a', 'tool_use_id': 'one'}
        frame = {'type': 'system', 'task_id': 'b', 'tool_use_id': 'two'}
        events = [
            {'type': 'control_request'}, {'type': 'control_request'}, start,
            dict(start, subtype='task_notification', status='completed'),
            {'type': 'result', 'result': '第二项还没收到启动回执'},
            {'type': 'user', 'tool_use_result': {'backgroundTaskId': 'a'},
             'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'one'}]}},
            dict(frame, subtype='task_progress'), {'type': 'result', 'result': '第二项还在跑'},
            dict(frame, subtype='task_updated', status='stopped'), answer]
        session.events = SimpleNamespace(get=Mock(side_effect=[(b'{}', event) for event in events]))
        result, _, _ = session._receive(threading.Event(), None, None, None, None, [], gate=SimpleNamespace(state=object()))
        self.assertIs(result, answer)

    def test_missing_background_receipt_does_not_keep_a_writer_forever(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude', timeout=10)
        session.base.build_timeout = 20
        session._control = Mock(return_value='job')
        clock = [0]
        def receive(timeout):
            if not clock[0]:
                clock[0] = 1
                return b'{}', {'type': 'control_request'}
            clock[0] = 22
            raise queue.Empty
        session.events = SimpleNamespace(get=receive)
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])), \
                self.assertRaisesRegex(RuntimeError, '后台任务'):
            session._receive(threading.Event(), None, None, None, None, [], gate=SimpleNamespace(state=object()))

    def test_safety_refusal_ends_the_live_turn_before_the_next_tool(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        denial = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'is_error': True,
            'content': 'This tool was stopped by the safety classifier.'}]}}
        fallback = {'type': 'control_request', 'request_id': 'later'}
        session.events = SimpleNamespace(get=Mock(side_effect=[(b'{}', denial), (b'{}', fallback)]))
        session._control = Mock()
        journal = Mock()
        with self.assertRaisesRegex(chat.ToolSafetyBlocked, '软件不会重试'):
            session._receive(threading.Event(), None, None, journal, None, [], gate=SimpleNamespace(state=None))
        session.events.get.assert_called_once()
        session._control.assert_not_called()
        journal.event.assert_called_once_with('claude', '{}')

    def test_ordinary_failed_tool_result_can_continue(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        failure = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'is_error': True,
            'content': 'The test fixture for the safety classifier was not found.'}]}}
        answer = {'type': 'result'}
        session.events = SimpleNamespace(get=Mock(side_effect=[(b'{}', failure), (b'{}', answer)]))
        self.assertIs(session._receive(threading.Event(), None, None, None, None, [])[0], answer)

    def test_interjection_after_a_stage_result_stays_in_the_background_turn(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        session._write = Mock()
        inbox = Mock()
        text = '先汇报已完成什么、现在在等什么'
        stage = {'type': 'result', 'result': '后台重跑，正在等结果。'}
        answer = {'type': 'result', 'result': '后台重跑已返回。'}
        clock = [0]
        frames = iter([
            (0, {'type': 'user', 'tool_use_result': {'backgroundTaskId': 'probe'}}),
            (1, stage),
            (12, None),
            (13, None),
            (14, json.loads(session.base.claude_message(chat.INTERJECTION + text, ()))),
            (15, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'probe', 'status': 'completed'}),
            (16, answer),
        ])

        def receive(timeout):
            clock[0], frame = next(frames)
            if clock[0] == 14:
                session._write.assert_called_once_with(chat.INTERJECTION + text)
                inbox.offered.assert_called_once_with('late')
                inbox.delivered.assert_not_called()
            if frame is None:
                raise queue.Empty
            return b'{}', frame

        inbox.take.side_effect = lambda skip: [] if 'late' in skip else [('late', text)]
        session.events = SimpleNamespace(get=receive)
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            result, _, reusable = session._receive(threading.Event(), None, None, None, inbox, [])
        self.assertIs(result, answer)
        self.assertFalse(reusable)
        inbox.delivered.assert_called_once_with(['late'])

    def test_live_image_replay_acknowledges_only_one_matching_message(self):
        from tests.test_attachments import PNG
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        session._write = Mock()
        inbox = Mock()
        images = [('参考.png', PNG, 'png')]
        inbox.take.return_value = [('picture', '补充', images)]
        replay = json.loads(session.base.claude_message(chat.INTERJECTION + '补充', images))
        session.events = SimpleNamespace(get=Mock(side_effect=[queue.Empty(), (b'{}', replay), (b'{}', {'type': 'result'})]))
        session._receive(threading.Event(), None, None, None, inbox, [])
        session._write.assert_called_once_with(chat.INTERJECTION + '补充', images)
        inbox.delivered.assert_called_once_with(['picture'])

    def test_stage_result_without_interjection_waits_for_the_last_background_task(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        stage = {'type': 'result', 'result': '两个探针仍在后台。'}
        clock = [0]
        grace = chat.BACKGROUND_FOLLOWUP_IDLE
        frames = iter([
            (0, {'type': 'user', 'tool_use_result': {'backgroundTaskId': 'one'}}),
            (1, {'type': 'system', 'subtype': 'task_started', 'task_id': 'two'}),
            (2, stage),
            (3, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'one', 'status': 'completed'}),
            (3 + grace, None),
            (4 + grace, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'two', 'status': 'failed'}),
            (2 + 2 * grace, {'type': 'keep_alive'}),
            (3 + 2 * grace, None),
            (4 + 2 * grace, None),
        ])

        def receive(timeout):
            clock[0], frame = next(frames)
            if frame is None:
                raise queue.Empty
            return b'{}', frame

        session.events = SimpleNamespace(get=receive)
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            result, _, reusable = session._receive(threading.Event(), None, None, None, None, [])
        self.assertIs(result, stage)
        self.assertFalse(reusable)
        self.assertEqual(clock[0], 4 + 2 * grace)

    def test_slow_background_followup_finishes_before_the_next_turn(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        stage = {'type': 'result', 'result': '探针仍在后台。'}
        closing = {'type': 'result', 'result': '探针已完成。'}
        next_answer = {'type': 'result', 'result': '第二轮的回答。'}
        delta = {'type': 'stream_event', 'event': {'type': 'content_block_delta',
                                                  'delta': {'type': 'text_delta', 'text': '探针'}}}
        clock = [0]
        frames = iter([
            (0, {'type': 'user', 'tool_use_result': {'backgroundTaskId': 'probe'}}),
            (1, stage),
            (2, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'probe', 'status': 'completed'}),
            (13, None),
            (17, delta),
            (33, None),
            (35, closing),
            (36, next_answer),
        ])

        def receive(timeout):
            clock[0], frame = next(frames)
            if frame is None:
                raise queue.Empty
            return b'{}', frame

        session.events = SimpleNamespace(get=receive)
        args = (threading.Event(), None, None, None, None, [])
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            result, _, reusable = session._receive(*args)
            self.assertIs(result, closing)
            self.assertTrue(reusable)
            self.assertIs(session._receive(*args)[0], next_answer)

    def test_background_followup_waits_for_the_matching_foreground_tool_result(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        stage = {'type': 'result', 'result': '探针仍在后台。'}
        closing = {'type': 'result', 'result': '探针已完成。'}
        next_answer = {'type': 'result', 'result': '第二轮的回答。'}
        clock = [0]
        frames = iter([
            (0, {'type': 'system', 'subtype': 'task_started', 'task_id': 'probe'}),
            (1, stage),
            (2, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'probe', 'status': 'completed'}),
            (3, {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'name': 'Bash', 'id': 'check'}]}}),
            (4, {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'unrelated'}]}}),
            (35, None),
            (43, {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'check'}]}}),
            (68, None),
            (69, closing),
            (70, next_answer),
        ])

        def receive(timeout):
            clock[0], frame = next(frames)
            if frame is None:
                raise queue.Empty
            return b'{}', frame

        session.events = SimpleNamespace(get=receive)
        args = (threading.Event(), None, None, None, None, [])
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            result, _, reusable = session._receive(*args)
            self.assertIs(result, closing)
            self.assertTrue(reusable)
            self.assertIs(session._receive(*args)[0], next_answer)

    def test_background_followup_waits_for_a_new_background_task(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        stage = {'type': 'result', 'result': '探针仍在后台。'}
        clock = [0]
        frames = iter([
            (0, {'type': 'system', 'subtype': 'task_started', 'task_id': 'first'}),
            (1, stage),
            (2, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'first', 'status': 'completed'}),
            (3, {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'name': 'Bash', 'id': 'rerun'}]}}),
            (4, {'type': 'user', 'tool_use_result': {'backgroundTaskId': 'second'}, 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'rerun'}]}}),
            (35, None),
            (44, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'second', 'status': 'completed'}),
            (73, None),
            (74, None),
        ])

        def receive(timeout):
            clock[0], frame = next(frames)
            if frame is None:
                raise queue.Empty
            return b'{}', frame

        session.events = SimpleNamespace(get=receive)
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            result, _, reusable = session._receive(threading.Event(), None, None, None, None, [])
        self.assertIs(result, stage)
        self.assertFalse(reusable)
        self.assertEqual(clock[0], 74)

    def test_real_tool_progress_at_the_original_deadline_allows_claude_to_finish(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        tool_result = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'file'}]}}
        answer = {'type': 'result'}
        clock = [0]
        frames = iter([(897, tool_result), (901, {'type': 'keep_alive'}), (908, answer)])

        def receive(timeout):
            clock[0], frame = next(frames)
            return b'', frame

        session.events = SimpleNamespace(get=receive)
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            self.assertIs(session._receive(threading.Event(), None, None, None, None, [])[0], answer)

    def test_active_chat_still_has_a_hard_time_limit(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        clock = [0]
        moments = iter((850, 1700, 2500, 3300, 3601))

        def receive(timeout):
            clock[0] = next(moments)
            return b'', {'type': 'assistant'}

        session.events = SimpleNamespace(get=receive)
        with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            with self.assertRaisesRegex(RuntimeError, '超时（60 分钟）'):
                session._receive(threading.Event(), None, None, None, None, [])

    def test_chat_deadline_only_applies_before_project_work_is_authorized(self):
        hook = {'type': 'control_request', 'request_id': 'write',
                'request': {'subtype': 'hook_callback', 'callback_id': 'project_guard',
                            'input': {'tool_name': 'Edit'}}}
        heartbeat = {'type': 'keep_alive'}
        answer = {'type': 'result'}
        for guarded, allowed, stopped, error in (
                (False, False, False, '超时（15 分钟）'),
                (True, False, False, '超时（15 分钟）'),
                (True, True, False, ''),
                (True, True, True, '已停止')):
            with self.subTest(guarded=guarded, allowed=allowed, stopped=stopped):
                session = object.__new__(chat.Session)
                session.base = CLIConnector('claude')
                session._packet = Mock()
                cancelled = threading.Event()
                clock = [0]
                frames = iter([(890, hook if guarded else heartbeat), (901, heartbeat), (902, answer)])
                gate = SimpleNamespace(state=None) if guarded else None

                def authorize(_input, _updated):
                    if allowed:
                        gate.state = object()  # The guard opens a checkpoint before giving permission.
                        return ''
                    return '本轮只读。'

                if gate:
                    gate.claude_tool = authorize

                def receive(timeout):
                    clock[0], frame = next(frames)
                    if stopped and frame is answer:
                        cancelled.set()
                        raise queue.Empty
                    return b'', frame

                session.events = SimpleNamespace(get=receive)
                with patch.object(chat, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
                    args = (cancelled, None, None, None, None, [])
                    if error:
                        with self.assertRaises(RuntimeError) as caught:
                            session._receive(*args, gate=gate)
                        self.assertIn(error, str(caught.exception))
                    else:
                        self.assertIs(session._receive(*args, gate=gate)[0], answer)
                if guarded:
                    packet = session._packet.call_args.args[0]
                    decision = packet['response']['response']['hookSpecificOutput']['permissionDecision']
                    self.assertEqual(decision, 'allow' if allowed else 'deny')
                else:
                    session._packet.assert_not_called()

    def prompt(self, books, other='我的原话\n\n[软件告诉你，只说这一次] 通知'):
        heading = '之前聊过的：'
        opening = heading + '\n' + '\n'.join(books.values()) + '\n\n' + other
        return layers.Layered('固定规则', opening,
                              [layers.RecentLine('GPT：旧话', 1), layers.Truncated('GPT：新话……', 2)],
                              '本轮消息', claude_chat=True, delivery_span=(0, len(opening)),
                              bookmark_groups=[(heading, books)])

    def test_sends_only_changed_bookmarks_and_unseen_recent_lines(self):
        a = '第 610 章：我原来保管 A'
        b = '第 620 章：我现在保管 B'
        prompt = self.prompt({610: a, 620: b})
        sent = chat.incremental(prompt, {1}, {610: a, 620: '旧 B', 630: '另一个话题'})
        system, message = connector_claude.chat_parts(sent)
        self.assertEqual(system, '固定规则')
        self.assertIn('[本轮相关] 第 610 章、第 620 章', message)
        self.assertIn('第 620 章书签更新，以本轮为准。\n' + b, message)
        self.assertIn('我的原话\n\n[软件告诉你，只说这一次] 通知', message)
        self.assertIn('GPT：新话……', message)
        for omitted in (a, 'GPT：旧话', '另一个话题'):
            self.assertNotIn(omitted, message)
        self.assertEqual(sent.truncated_originals, {2})
        self.assertIn(a, prompt.opening)

    def test_identifiers_survive_personalization_and_textual_fallback(self):
        raw = layers.RecentLine('Claude：原话', 17)
        own = raw.replace('Claude：', '我：')
        self.assertEqual((own, own.original), ('我：原话', 17))
        prompt = self.prompt({610: '第 610 章：A'})._with(bookmark_groups=[('内容不匹配', {610: '假文本'})])
        sent = chat.incremental(prompt, set(), {610: '假文本'})
        self.assertEqual(sent.opening, prompt.opening)

    def project_prompt(self, version, work):
        prompt = self.prompt({610: '第 610 章：我的验收码'})
        start = len(version) + 2
        end = start + len(prompt.opening)
        return prompt._with(opening=version + '\n\n' + prompt.opening + '\n\n' + work,
                            delivery_span=(start, end),
                            project_spans=(('software_version', 0, len(version)), ('recent_work', end + 2, end + 2 + len(work))))

    def test_project_material_is_only_omitted_when_the_delivered_text_matches(self):
        a = self.project_prompt('版本 A', '我完成了 A')
        b = self.project_prompt('版本 A', '我完成了 B')
        books = chat.bookmark_parts(a)[1]
        sent = chat.incremental(b, set(), books, a.project_material())
        self.assertEqual(sent.opening, '[本轮相关] 第 610 章\n\n我的原话\n\n[软件告诉你，只说这一次] 通知\n\n我完成了 B')
        start, end = sent.delivery_span
        self.assertEqual(sent.opening[end:], '\n\n我完成了 B')
        self.assertEqual(start, 0)
        self.assertIn('我完成了 A', chat.incremental(a, set(), books, b.project_material()).opening)
        self.assertIn('版本 A', a.opening)

    def test_compaction_requires_full_bookmarks_and_preserves_future_deltas(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        session.process = SimpleNamespace(poll=lambda: None)
        session.binding = SimpleNamespace(bind=lambda unused: nullcontext())
        session.session_id = None
        session.user_id = session.turns = session.generation = session.completed_generation = session.cost = 0
        session.seen, session.books = set(), {}
        session.project_material = {}
        session._write = Mock()
        frame = {'type': 'result', 'session_id': 'test', 'result': '收到'}
        session._receive = lambda *_: (frame, [json.dumps(frame).encode()], True)
        cancelled = SimpleNamespace(is_set=lambda: False)
        prompt = self.project_prompt('版本 A', '我完成了 A')._with(work_context=True)
        for index in (10, 11, 12, 13):
            if index == 12:
                session.generation += 1
            reply, keep = session.send(prompt, index, None, cancelled, None, None, None, None)
            self.assertEqual((reply, keep), ('收到', True))
        wire = [call.args[0] for call in session._write.call_args_list]
        self.assertEqual(['我的验收码' in message for message in wire], [True, False, True, False])
        for text in ('版本 A', '我完成了 A'):
            self.assertEqual([text in message for message in wire], [True, False, True, False])

    def test_a_picture_is_only_in_the_turn_that_uses_it(self):
        session = object.__new__(chat.Session)
        session.base = CLIConnector('claude')
        session.process = SimpleNamespace(poll=lambda: None, stdin=BytesIO())
        session.binding = SimpleNamespace(bind=lambda unused: nullcontext())
        session.session_id = None
        session.user_id = session.turns = session.generation = session.completed_generation = session.cost = 0
        session.seen, session.books = set(), {}
        session.project_material = {}
        frame = {'type': 'result', 'session_id': 'same', 'result': '收到'}
        session._receive = lambda *_: (frame, [json.dumps(frame).encode()], True)
        cancelled = SimpleNamespace(is_set=lambda: False)
        prompt = self.prompt({610: '第 610 章：我的验收码'})
        for user, images in ((10, ()), (11, [('参考图.png', b'test image', 'png')]), (12, ())):
            self.assertEqual(session.send(prompt, user, None, cancelled, None, None, None, None, images=images), ('收到', True))
        wire = [json.loads(line)['message']['content'] for line in session.process.stdin.getvalue().splitlines()]
        self.assertEqual([[b['type'] for b in parts] for parts in wire], [['text'], ['text', 'text', 'image'], ['text']])
        self.assertEqual(wire[1][1]['text'], '图片：参考图.png')
        self.assertEqual(wire[1][2]['source']['data'], 'dGVzdCBpbWFnZQ==')

    def test_idle_or_revoked_binding_cannot_use_either_round(self):
        tools = [{'name': 'memory_originals'}]
        memory = SimpleNamespace(tools=tools, closed=False, run=lambda *_: '第一轮',
                                 mcp_config={'leswi-memory': {'env': {'LESWI_MEMORY_TOKEN': 'fixture'}}})
        binding = chat.TurnBinding(memory)
        body = {'token': binding.token, 'name': 'memory_originals'}
        later = SimpleNamespace(tools=tools, closed=False, run=lambda *_: '第二轮')
        try:
            self.assertEqual(ROUNDS.dispatch(body)[0], 403)
            with binding.bind(memory):
                self.assertEqual(ROUNDS.dispatch(body), (200, {'text': '第一轮'}))
            self.assertEqual(ROUNDS.dispatch(body)[0], 403)
            with binding.bind(later):
                self.assertEqual(ROUNDS.dispatch(body), (200, {'text': '第二轮'}))
        finally:
            ROUNDS.close(binding.token)
        self.assertEqual(ROUNDS.dispatch(body)[0], 403)
