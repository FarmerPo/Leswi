"""A member's round that hangs on a certain sign is cut and goes on, every time (user 2026-11-13: GPT waited 115
minutes on a command whose process was already gone; later the same day: a second hang no longer stops the round)."""
import json
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock

from memorynet import gpt_tools
from memorynet.gpt_tools import ProjectTools, beat, tool_loop


def call(command):
    return {'role': 'assistant', 'content': '', 'tool_calls': [
        {'id': 'c1', 'type': 'function', 'function': {'name': 'run_command', 'arguments': json.dumps({'command': command})}}]}


class StallTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.tools = ProjectTools(self.folder.name, commands=True, reach=True)
        self.cancelled = self.tools.cancelled = threading.Event()
        self.never = threading.Event()  # what the hung step waits on; set at the end so its thread can leave
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(self.never.set)

    def hung_after_exit(self, name, arguments):
        """The real command runs and its process ends; the result then never comes back."""
        self.tools.run(name, arguments)
        self.never.wait(30)
        return 'too late'

    def test_command_whose_process_ended_without_result_is_cut_and_the_round_goes_on(self):
        replies = [call('Write-Output hi'), {'content': '接着做完了。'}]
        history = [{'role': 'user', 'content': '跑一下'}]
        with mock.patch.object(gpt_tools, 'STALL_AFTER_EXIT', 0.5):
            started = time.monotonic()
            text = tool_loop(history, lambda _no_tools: replies.pop(0), self.cancelled, self.hung_after_exit)
        self.assertEqual(text, '接着做完了。')
        self.assertLess(time.monotonic() - started, 20)
        result = [h for h in history if h.get('role') == 'tool'][0]['content']
        self.assertIn('上一步卡住了', result)
        self.assertIn('已经中断，请接着做', result)

    def test_a_long_command_still_running_is_not_stuck(self):
        replies = [call('Start-Sleep -Seconds 3; Write-Output done'), {'content': '好了。'}]
        history = [{'role': 'user', 'content': '跑一下'}]
        with mock.patch.object(gpt_tools, 'STALL_AFTER_EXIT', 0.3):
            text = tool_loop(history, lambda _no_tools: replies.pop(0), self.cancelled, self.tools.run)
        self.assertEqual(text, '好了。')
        result = [h for h in history if h.get('role') == 'tool'][0]['content']
        self.assertTrue(result.startswith('退出码 0'), result)
        self.assertIn('done', result)

    def test_later_stalls_are_cut_too_and_the_round_goes_on(self):
        # User 2026-11-13: a second stall no longer stops the round; the user may stop it from 等你处理.
        replies = [call('Write-Output one'), call('Write-Output two'), call('Write-Output three'), {'content': '做完了。'}]
        records = []
        journal = mock.Mock()
        journal.append.side_effect = lambda kind, public=None, **_: records.append((kind, public))
        with mock.patch.object(gpt_tools, 'STALL_AFTER_EXIT', 0.3):
            text = tool_loop([{'role': 'user', 'content': '跑'}], lambda _no_tools: replies.pop(0), self.cancelled,
                             self.hung_after_exit, journal=journal)
        self.assertEqual(text, '做完了。')
        self.assertFalse(self.cancelled.is_set())
        self.assertEqual([(k, p['第几次'], p['步骤']) for k, p in records],
                         [('卡住', 1, '运行命令'), ('卡住', 2, '运行命令'), ('卡住', 3, '运行命令')])
        self.assertEqual({p['处理'] for _k, p in records}, {'已中断，接着做'})

    def test_stream_silent_for_minutes_is_cut_and_asked_again(self):
        sent = []

        def request(_no_tools):
            sent.append(1)
            if len(sent) == 1:
                generation = beat(self.cancelled)  # the stream opened, then nothing more
                self.never.wait(30)
                beat(self.cancelled, generation)  # an abandoned reader may not speak into the round
                return {'content': '旧的'}
            return {'content': '新的回答。'}
        history = [{'role': 'user', 'content': '问'}]
        with mock.patch.object(gpt_tools, 'SILENT_STREAM', 0.5):
            text = tool_loop(history, request, self.cancelled)
        self.assertEqual(text, '新的回答。')
        self.assertEqual(history[-1]['role'], 'user')
        self.assertIn('上一步卡住了', history[-1]['content'])

    def test_an_abandoned_stream_that_breaks_off_is_not_retried(self):
        sent, broke = [], threading.Event()

        def request(_no_tools):
            sent.append(1)
            if len(sent) == 1:
                beat(self.cancelled)  # the stream opened, then nothing more
                self.never.wait(30)
                broke.set()
                raise gpt_tools.RequestFailure('连接断开', retryable=True, retry_after=0)
            return {'content': '新的回答。'}
        with mock.patch.object(gpt_tools, 'SILENT_STREAM', 0.5):
            text = tool_loop([{'role': 'user', 'content': '问'}], request, self.cancelled)
        self.assertEqual(text, '新的回答。')
        self.never.set()  # the old stream now breaks off with a retryable error
        self.assertTrue(broke.wait(5))
        time.sleep(.5)  # a retry would have no delay
        self.assertEqual(len(sent), 2)
        self.assertFalse(self.cancelled.is_set())  # only the old request ended, not the round

    def test_a_stream_that_keeps_sending_is_not_stuck(self):
        def request(_no_tools):
            generation = beat(self.cancelled)
            for _ in range(10):
                time.sleep(.15)
                beat(self.cancelled, generation)
            return {'content': '慢慢写完。'}
        history = [{'role': 'user', 'content': '问'}]
        with mock.patch.object(gpt_tools, 'SILENT_STREAM', 0.5):
            self.assertEqual(tool_loop(history, request, self.cancelled), '慢慢写完。')
        self.assertEqual(len(history), 1)

    def test_a_plain_answer_without_a_stream_is_never_timed_by_words(self):
        def request(_no_tools):
            time.sleep(1)  # non-streamed: no words arrive until the end
            return {'content': '整段回答。'}
        with mock.patch.object(gpt_tools, 'SILENT_STREAM', 0.3):
            self.assertEqual(tool_loop([{'role': 'user', 'content': '问'}], request, self.cancelled), '整段回答。')


class CommandLineTest(unittest.TestCase):
    def test_cli_that_ended_while_a_child_holds_its_output_goes_on_with_what_it_wrote(self):
        self.check_held_pipe(journaled=True)

    def test_held_output_keeps_what_she_wrote_without_a_work_record(self):
        self.check_held_pipe(journaled=False)  # review 11-13: this path read nothing until the pipe closed

    def check_held_pipe(self, journaled):
        import os
        import sys
        from memorynet import paths
        from memorynet.connectors import CLIConnector
        here = pathlib.Path(__file__).resolve().parent
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = pathlib.Path(t.name)
        patcher = mock.patch.object(paths, 'APP_DATA', root / 'appdata')
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ['FAKE_CLI_LOG'] = str(root / 'seen.json')
        shim = root / 'claude.cmd'
        shim.write_text(f'@"{sys.executable}" "{here / "fake_cli.py"}" claude %*\r\n', encoding='utf-8')
        records = []
        journal = mock.Mock()
        journal.append.side_effect = lambda kind, public=None, **_: records.append((kind, public))
        with mock.patch.object(gpt_tools, 'STALL_AFTER_EXIT', 0.5):
            started = time.monotonic()
            text = CLIConnector('claude', exe=str(shim), timeout=60).send('HOLD_PIPE', journal=journal if journaled else None)
        self.assertLess(time.monotonic() - started, 12)  # the held pipe would keep it 15 s
        self.assertEqual(text, '收到：HOLD_PIPE')
        if journaled:
            self.assertEqual([(k, p['步骤']) for k, p in records if k == '卡住'], [('卡住', '等命令行结果')])


class PanelTest(unittest.TestCase):
    script = (pathlib.Path(__file__).resolve().parent.parent / 'memorynet' / 'webui' / 'progress.js').read_text('utf-8')

    def test_the_progress_card_says_she_was_stuck(self):
        self.assertIn('刚才卡住，已自动重试', self.script)
        self.assertIn('${stalledLine(e)}', self.script)

    def test_later_stalls_keep_one_reminder_with_the_count_and_a_stop_button(self):
        self.assertIn('executions.filter(stalledAgain)', self.script)
        self.assertIn("s['第几次'] > 1 && !e.ended", self.script)  # only while the round still runs
        self.assertIn('这一轮已卡住 ${esc(String(s[\'第几次\']))} 次', self.script)
        self.assertIn('<div class="row">${stopControls(e)}<small>', self.script)
        self.assertIn('const id = esc(e.id)', self.script)
        self.assertIn('<button data-stop="${id}"', self.script)
        self.assertIn("node.dataset.stalled = e.id", self.script)  # one per round, rebuilt on each refresh
        self.assertNotIn('已停下这一轮', self.script)

    def test_the_relay_line_says_she_was_stuck(self):
        self.assertEqual(self.script.count('stallNote('), 3)  # defined once, used on both kinds of relay line
        self.assertIn('已卡住 ${s[\'第几次\']} 次，自动重试中', self.script)


class CountTest(unittest.TestCase):
    def test_each_stall_in_a_round_counts_on_even_when_it_says_first(self):
        from memorynet import progress
        net = mock.Mock()
        net.lock = threading.Lock()
        store = {'metadata': '{}'}
        with mock.patch.object(progress, 'get', lambda _net, _eid: dict(store)), \
                mock.patch.object(progress, 'metadata', lambda _net, _eid, **f: store.update(metadata=json.dumps(f))), \
                mock.patch.object(progress, 'actions', lambda *_: []):
            for _ in range(3):  # a command-line member reports every stall as its first
                progress.observe(net, 'e1', '卡住', {'步骤': '等命令行结果', '分钟': 2, '第几次': 1})
        self.assertEqual(json.loads(store['metadata'])['stalled']['第几次'], 3)


if __name__ == '__main__':
    unittest.main()
