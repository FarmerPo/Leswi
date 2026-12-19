"""Replies appear while they are written (user request 2026-10-28), and nothing hidden ever shows while they do."""
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chatgpt_signin, connectors, paths
from tests.test_gpt_tools import stream
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from memorynet.members import APIMember
from memorynet.notes import hide_internals, visible_part
from test_caretaker import FakeModels

HERE = pathlib.Path(__file__).resolve().parent


class Writer:
    """A member that writes its answer in pieces, hidden blocks at the end as the rules say."""
    streams, label = True, 'Claude'

    def __init__(self, answer):
        self.answer = answer

    def send(self, prompt, cancelled=None, on_text=None, **o):
        for i in range(0, len(self.answer), 2):
            if on_text:
                on_text(self.answer[i:i + 2])
        return self.answer

    def status(self):
        return True, ''


class VisibleTests(unittest.TestCase):
    def test_ordinary_english_and_mixed_replies_stay_visible(self):
        for reply in ('I should decline the invitation because I already made plans.',
                      'I need to check whether the user wants the short version first. 然后我再发。',
                      'Use the operator flag to keep it simple.'):
            with self.subTest(reply=reply):
                self.assertEqual(visible_part(reply + '<记忆>'), reply)
                self.assertEqual(hide_internals(reply), reply)

    def test_handoff_markup_stays_out_of_replies_and_streams(self):
        reply = '核对好了。\n<handoff">\n<member>用户</member>\n<what>内部交接内容</what>\n</handoff>\n结果在附件里。'
        self.assertEqual(visible_part(reply), '核对好了。')
        self.assertEqual(visible_part('核对好了。<handoff"'), '核对好了。')
        self.assertEqual(hide_internals(reply), '核对好了。\n\n结果在附件里。')
        self.assertEqual(hide_internals('标签示例 `<handoff>x</handoff>`'), '标签示例 `<handoff>x</handoff>`')
        self.assertEqual(hide_internals('核对好了。\n<handoff>\n<what>尚未写完'), '核对好了。')

    def test_hidden_blocks_and_half_typed_tags_never_show(self):
        self.assertEqual(visible_part('好的，我记下了。<记忆>[{"种类":"决定"}]</记忆>'), '好的，我记下了。')
        self.assertEqual(visible_part('好的<记'), '好的')  # might be the start of <记忆>
        self.assertEqual(visible_part('好的\n<要动手>{"做什么":'), '好的')
        self.assertEqual(visible_part('if a < b 就交换'), 'if a < b 就交换')  # a real "<" stays once the text goes on
        self.assertEqual(visible_part('Operator instructions say keep it brief, I should'), '')  # leaked reasoning held back


class StreamTests(unittest.TestCase):
    def test_the_window_sees_an_english_reply_before_it_is_finished(self):
        with tempfile.TemporaryDirectory() as folder:
            answer = 'I need to check the backup. I will keep the original archive and test the copy.'
            chat = GroupChat(pathlib.Path(folder) / 'chat', members={'claude': Writer(answer + '<记忆>[]</记忆>')},
                             models=FakeModels(), autosave_seconds=3600).start()
            try:
                events = []
                chat.on_event = lambda kind, data: events.append((kind, data))
                with patch('memorynet.reply_stream.time.monotonic', side_effect=iter(range(10 ** 6))):
                    result = chat.send('Please check the backup.')['claude']
                before_reply = next(i for i, (kind, _) in enumerate(events) if kind == 'reply')
                shown = [data['text'] for kind, data in events[:before_reply] if kind == 'partial']
                self.assertIn('I need to check', shown)
                self.assertEqual(shown[-1], answer)
                self.assertEqual(result['text'], answer)
            finally:
                chat.caretaker.stop(save=False)
                chat.net.db.close()

    def test_round_entry_reuses_the_extracted_callbacks_without_a_wrapper(self):
        from memorynet import reply_stream, rounds
        self.assertIs(rounds.RoundsMixin._streamer, reply_stream._streamer)
        self.assertIs(rounds._OpeningObserver, reply_stream._OpeningObserver)

    def test_the_window_sees_the_reply_grow_but_never_a_hidden_block(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        answer = '存档建议用 SQLite，写一半断电也不会坏，读起来也快。' * 3 + '<记忆>[{"种类":"决定","标题":"存档用 SQLite","内容":"x"}]</记忆>'
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'claude': Writer(answer)}, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        with patch('memorynet.groupchat.time.monotonic', side_effect=(i for i in range(10 ** 6))):  # no throttling here
            result = chat.send('存档用什么')['claude']
        shown = [d['text'] for k, d in events if k == 'partial']
        self.assertGreater(len(shown), 5)  # it grew in steps
        self.assertTrue(all('<' not in s and '种类' not in s for s in shown))
        self.assertEqual(result['text'], answer.split('<记忆>')[0].strip())
        self.assertLess([k for k, _ in events].index('partial'), [k for k, _ in events].index('reply'))


class TailRefreshTests(unittest.TestCase):
    def setUp(self):
        from memorynet.rounds import RoundsMixin
        self.now, self.events, self.timers = [1.0], [], []
        events, timers = self.events, self.timers
        class Timer:
            def __init__(self, delay, callback):
                self.delay, self.callback, self.cancelled = delay, callback, False
                timers.append(self)
            def start(self):
                pass
            def cancel(self):
                self.cancelled = True
        self.enterContext(patch('memorynet.reply_stream.threading.Timer', Timer))
        self.enterContext(patch('memorynet.reply_stream.time.monotonic', lambda: self.now[0]))
        host = SimpleNamespace(developer_mode=lambda: False,
                               on_event=lambda kind, data: events.append((self.now[0], kind, data)))
        self.host = host
        self.stream = RoundsMixin._streamer(host, 'claude')
        self.addCleanup(self.stream.close)

    def burst(self):
        self.stream('我先')
        self.now[0] += 0.01
        self.stream('核对文件，')
        self.now[0] += 0.01
        self.stream('再跑测试。')
        self.assertEqual(len(self.timers), 1)  # Several throttled fragments share one pending refresh.
        self.assertAlmostEqual(self.timers[0].delay, 0.1)
        self.assertEqual(self.events[-1][2]['text'], '我先')

    def fire(self):
        self.now[0] += 0.1
        self.timers[-1].callback()

    def test_short_burst_with_no_later_text_gets_its_complete_tail(self):
        self.burst()
        self.fire()  # No new on_text call: the timer must catch the tail itself.
        self.assertEqual(self.events[-1][2]['text'], '我先核对文件，再跑测试。')
        self.assertGreaterEqual(self.events[-1][0] - self.events[-2][0], 0.08)

    def test_delayed_tail_keeps_the_execution_and_lane_captured_at_start(self):
        from memorynet.rounds import RoundsMixin

        origin = {'execution': 'first', 'lane': '甲'}
        callback = RoundsMixin._streamer(self.host, 'claude', origin=origin)
        self.addCleanup(callback.close)
        callback('先看文件，')
        callback('再检查。')
        origin.update(execution='another', lane='乙')
        self.fire()
        self.assertEqual(self.events[-1][2], {'member': 'claude', 'text': '先看文件，再检查。',
                                              'opening': False, 'execution': 'first', 'lane': '甲'})

    def test_first_tool_freezes_new_words_but_not_the_pending_opening_tail(self):
        self.burst()
        self.stream.freeze()
        self.stream('已经打开了，正在修改。')
        self.fire()
        self.assertEqual(self.events[-1][2]['text'], '我先核对文件，再跑测试。')

    def test_interjection_tail_is_a_complete_new_paragraph_and_then_freezes(self):
        self.burst()
        self.stream.freeze()
        self.stream('不要显示的进度。')
        self.stream.resume()
        self.stream('收到，')
        self.stream('改用第二种做法。')
        self.stream.freeze()
        self.stream('后续进度也不显示。')
        self.fire()
        self.assertEqual(self.events[-1][2]['text'], '我先核对文件，再跑测试。\n\n收到，改用第二种做法。')
        self.assertGreaterEqual(self.events[-1][0] - self.events[-2][0], 0.08)

    def test_each_new_interjection_starts_a_paragraph_even_before_the_next_tool(self):
        self.stream('先看文件。')
        self.stream.resume()
        self.stream('第一条收到了。')
        self.stream.resume()
        self.stream('第二条也收到了。')
        self.stream.freeze()
        self.fire()
        self.assertEqual(self.events[-1][2]['text'], '先看文件。\n\n第一条收到了。\n\n第二条也收到了。')

    def test_close_cancels_pending_refresh_and_ignores_even_an_already_started_timer(self):
        self.burst()
        self.stream.close()
        self.assertTrue(self.timers[-1].cancelled)
        self.fire()  # Simulate a timer that was already waiting for the lock when close() ran.
        self.stream.resume()
        self.stream('不得覆盖正式回复。')
        self.assertEqual(len(self.events), 1)

    def test_work_close_flushes_the_complete_opening_and_interjection_before_final_reply(self):
        from memorynet.rounds import RoundsMixin
        callback = RoundsMixin._streamer(self.host, 'claude', opening=True)
        self.addCleanup(callback.close)
        callback('先看')
        callback('文件。')
        callback.freeze()
        callback('不保留的进度。')
        callback.resume()
        callback('收到，')
        callback('照改。<记忆>[]</记忆>')
        callback.freeze()
        callback.close()  # No timer or further token arrives before the final reply.
        self.assertEqual(self.events[-1][2]['text'], '先看文件。\n\n收到，照改。')
        self.assertTrue(all(d['opening'] for _, _, d in self.events))
        self.assertTrue(self.timers[-1].cancelled)
        before = list(self.events)
        self.fire()
        callback.resume()
        callback('正式回复不能写回开工说明。')
        callback.close()
        self.assertEqual(self.events, before)

    def test_finish_removes_final_suffix_but_keeps_committed_and_live_acknowledgements(self):
        from memorynet.rounds import RoundsMixin
        for final in ('正式报告。', '正式\n\n报告。<记忆>[]</记忆>'):
            with self.subTest(final=final):
                callback = RoundsMixin._streamer(self.host, 'claude', opening=True)
                callback('先读文件。')
                callback.freeze()
                callback.resume()
                callback('第一条收到了。')
                callback.freeze()
                callback.resume()  # An interjection arrives in the final, tool-free step.
                callback('最后一条也收到了。\n\n')
                callback('正式报告。<记忆>[]</记忆>')
                callback.finish(final)
                callback.close()
                self.assertEqual(self.events[-1][2]['text'],
                                 '先读文件。\n\n第一条收到了。\n\n最后一条也收到了。')

    def test_finish_clears_a_final_only_bubble_and_never_trims_a_frozen_same_word(self):
        from memorynet.rounds import RoundsMixin
        callback = RoundsMixin._streamer(self.host, 'claude', opening=True)
        callback('正式报告。')
        callback.finish('正式报告。')
        callback.close()
        self.assertEqual(self.events[-1][2]['text'], '')
        self.assertTrue(self.events[-1][2]['held'])  # the window keeps the streamed words until the reply arrives
        callback = RoundsMixin._streamer(self.host, 'claude', opening=True)
        callback('重复的一句。')
        callback.freeze()
        callback.finish('重复的一句。')  # Not streamed as a final; preserve the committed opening.
        callback.close()
        self.assertEqual(self.events[-1][2]['text'], '重复的一句。')
        self.assertNotIn('held', self.events[-1][2])

    def test_words_frozen_beside_a_handoff_show_once_when_the_final_reply_carries_them(self):
        # Codex 2026-12-02: gpt_tools puts them at the head of the final reply, so the opening gives them up.
        from memorynet.rounds import RoundsMixin
        callback = RoundsMixin._streamer(self.host, 'deepseek', opening=True)
        callback('先看一下。')
        callback.freeze()
        callback.resume()
        callback('分析写完了，结论如下。')
        callback.freeze()
        callback.resume()
        callback('已经登记好。')
        callback.finish('分析写完了，结论如下。\n\n已经登记好。')
        callback.close()
        self.assertEqual(self.events[-1][2]['text'], '先看一下。')

    def test_silent_work_stream_leaves_no_partial_even_at_close(self):
        from memorynet.rounds import RoundsMixin
        callback = RoundsMixin._streamer(self.host, 'claude', opening=True)
        callback(' \n')
        callback.freeze()
        callback('只有工具后进度。')
        callback.close()
        self.assertEqual(self.events, [])

    def test_chat_partial_is_not_marked_as_a_retained_opening(self):
        self.stream('普通聊天。')
        self.assertFalse(self.events[-1][2]['opening'])

    def test_hidden_blocks_still_stay_hidden_in_delayed_refresh(self):
        self.stream('你好。')
        self.stream('<记忆>[{"种类":"自己"}]</记忆>')
        self.fire()
        self.assertEqual([data['text'] for _, _, data in self.events], ['你好。'])


class LiveTailTests(unittest.TestCase):
    def test_real_timer_finishes_a_burst_while_the_member_is_still_working(self):
        from memorynet.rounds import RoundsMixin
        complete, events = threading.Event(), []
        def event(kind, data):
            events.append((time.monotonic(), data['text']))
            if data['text'] == '先看文件，再检查。':
                complete.set()
        host = SimpleNamespace(developer_mode=lambda: False, on_event=event)
        callback = RoundsMixin._streamer(host, 'claude')
        try:
            start = time.monotonic()
            callback('先看文件，')
            callback('再检查。')
            callback.freeze()
            callback('工具后的进度不显示。')
            self.assertLess(time.monotonic() - start, 0.08)
            self.assertTrue(complete.wait(2), events)
            self.assertEqual(events[-1][1], '先看文件，再检查。')
            self.assertGreaterEqual(events[-1][0] - events[0][0], 0.08)
        finally:
            callback.close()


class ClaudeStreamTests(unittest.TestCase):
    def test_claude_hands_over_pieces_through_its_stream_json(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = pathlib.Path(t.name)
        patcher = patch.object(paths, 'APP_DATA', root / 'appdata')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enterContext(patch.dict(os.environ, {'FAKE_CLI_LOG': str(root / 'seen.json')}))
        shim = root / 'claude.cmd'
        shim.write_text(f'@"{sys.executable}" "{HERE / "fake_cli.py"}" claude %*\r\n', encoding='utf-8')
        claude = CLIConnector('claude', exe=str(shim), timeout=60)
        claude.max_power = True
        project = root / 'project'
        project.mkdir()
        for folder in (None, str(project)):
            with self.subTest(project=folder):
                pieces = []
                text = claude.send('你好', project=folder, on_text=pieces.append)
                seen = json.loads((root / 'seen.json').read_text(encoding='utf-8'))
                self.assertIn('--include-partial-messages', seen['args'])
                self.assertGreater(len(pieces), 1)
                self.assertEqual(''.join(pieces), text)
                if folder:
                    self.assertEqual(pathlib.Path(seen['cwd']).resolve(), project.resolve())
                    self.assertIn('--dangerously-skip-permissions', seen['args'])
        codex = CLIConnector('codex')
        self.assertTrue(codex.streams)  # The native app-server sends text deltas.
        codex.text_only = True
        self.assertFalse(codex.streams)  # The exec fallback still only gives the finished message.


class GPTStreamTests(unittest.TestCase):
    def test_real_connector_passes_project_deltas_from_responses(self):
        with tempfile.TemporaryDirectory() as folder:
            gpt = connectors.GPTConnector('gpt-test')
            gpt.max_power = True
            for project in (None, folder):
                with self.subTest(project=project):
                    body = stream({'type': 'response.output_text.delta', 'delta': '正在看。'},
                                  {'type': 'response.output_text.delta', 'delta': '处理好了。'},
                                  {'type': 'response.completed', 'response': {'status': 'completed'}})
                    pieces = []
                    with patch.object(chatgpt_signin, '_request', return_value=body), \
                            patch.object(chatgpt_signin, '_access', return_value='test-only'):
                        text = gpt.send('看看绑定项目', project=project, on_text=pieces.append)
                    self.assertEqual(pieces, ['正在看。', '处理好了。'])
                    self.assertEqual(text, ''.join(pieces))


class ApiStreamTests(unittest.TestCase):
    def test_server_sent_pieces_are_put_back_together_tool_calls_too(self):
        lines = [
            {'model': 'deepseek-flash', 'choices': [{'delta': {'content': '我先'}}]},
            {'choices': [{'delta': {'content': '看一下文件。'}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'c1', 'function': {'name': 'read_file', 'arguments': '{"pa'}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': 'th":"a.txt"}'}}]}}]},
        ]
        body = ''.join(f'data: {json.dumps(x, ensure_ascii=False)}\n\n' for x in lines) + 'data: [DONE]\n\n'
        pieces = []
        data = APIMember.read_stream(io.BytesIO(body.encode('utf-8')), pieces.append, threading.Event())
        message = data['choices'][0]['message']
        self.assertEqual((data['model'], message['content'], ''.join(pieces)), ('deepseek-flash', '我先看一下文件。', '我先看一下文件。'))
        self.assertEqual(message['tool_calls'][0]['function'], {'name': 'read_file', 'arguments': '{"path":"a.txt"}'})

    def test_keep_alive_without_content_gives_up_after_the_idle_limit(self):
        from memorynet.gpt_tools import RequestFailure
        now = [0.0]

        def lines(body):  # each line read moves the clock 100 s on
            for line in body:
                now[0] += 100
                yield line.encode('utf-8')
        stalled = [': keep-alive\n'] * 10 + ['data: [DONE]\n']
        with self.assertRaises(RequestFailure) as caught:
            APIMember.read_stream(lines(stalled), None, threading.Event(), idle=300, clock=lambda: now[0])
        self.assertTrue(caught.exception.retryable)
        # Keep-alives between real pieces are fine: the limit counts from the last data line.
        piece = 'data: ' + json.dumps({'choices': [{'delta': {'content': '好'}}]}) + '\n'
        mixed = [piece, ': keep-alive\n', ': keep-alive\n', piece, ': keep-alive\n', 'data: [DONE]\n']
        data = APIMember.read_stream(lines(mixed), None, threading.Event(), idle=300, clock=lambda: now[0])
        self.assertEqual(data['choices'][0]['message']['content'], '好好')


if __name__ == '__main__':
    unittest.main()
