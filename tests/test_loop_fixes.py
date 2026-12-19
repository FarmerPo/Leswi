"""The work loops Leswi runs for GPT and DeepSeek, and the CLI timeout (user approved the list 2026-11-06):
long tool results keep head and tail with the cut said in words; a command that leaves a server running no longer
hangs the round; work ending on an empty answer or on the step cap gets a report in words instead of an error; a
timed-out CLI round keeps the words written so far."""
import contextlib
import json
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock
from unittest.mock import patch

from memorynet import chatgpt_signin, connectors, gpt_tools
from memorynet.gpt_tools import ProjectTools, clip
from memorynet.members import APIMember


class ClosingTextTests(unittest.TestCase):
    def test_a_reply_to_a_background_notice_does_not_hide_her_report(self):
        # 2026-11-07: Claude's house report was lost; her reply to a background-task notice came after it and was
        # the run's last "result".
        def said(*blocks):
            return json.dumps({'type': 'assistant', 'message': {'content': list(blocks)}}, ensure_ascii=False)
        out = '\n'.join([
            said({'type': 'text', 'text': '先看一下文件。'}, {'type': 'tool_use', 'name': 'Read', 'input': {}}),
            said({'type': 'text', 'text': '房子重做好了：花架往前伸，地板放低。'}),
            json.dumps({'type': 'user', 'message': {'content': [{'type': 'text', 'text': '<task-notification>…'}]}}),
            said({'type': 'text', 'text': '这条后台通知是我自己关掉的临时服务。'}),
            json.dumps({'type': 'result', 'result': '这条后台通知是我自己关掉的临时服务。'}, ensure_ascii=False)])
        closing = connectors._closing_text(out)
        self.assertEqual(closing, '房子重做好了：花架往前伸，地板放低。\n\n这条后台通知是我自己关掉的临时服务。')
        self.assertNotIn('先看一下文件', closing)  # words before her last tool use are work, not the report
        self.assertEqual(connectors._closing_text('{"type":"result","result":"ok"}'), '')


class ClipTests(unittest.TestCase):
    def test_short_text_is_untouched(self):
        self.assertEqual(clip('abc', 10), 'abc')

    def test_long_text_keeps_head_and_tail_and_says_so(self):
        text = 'HEAD' + 'x' * 1000 + 'TAIL-ERROR'
        cut = clip(text, 100)
        self.assertTrue(cut.startswith('HEAD'))
        self.assertTrue(cut.endswith('TAIL-ERROR'))
        self.assertIn('中间省略', cut)
        self.assertIn('分段读', cut)


class CommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-loop-')
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.tools = ProjectTools(self.root, commands=True)

    def test_output_and_exit_code(self):
        out = self.tools.run_command('Write-Output 你好; exit 3', 30)
        self.assertTrue(out.startswith('退出码 3'))
        self.assertIn('你好', out)

    def test_a_command_that_leaves_a_child_running_does_not_hang_the_round(self):
        started = time.monotonic()
        out = self.tools.run_command('Start-Process powershell -NoNewWindow -ArgumentList "-NoProfile","-Command","Start-Sleep 60"; '
                                     'Write-Output started; Start-Sleep 60', 5)
        self.assertLess(time.monotonic() - started, 30)
        self.assertIn('超时（5 秒）', out)
        self.assertIn('started', out)
        # 2026-11-26: it returns only once the child has exited too; a child still exiting kept the folder it ran
        # in open, and removing it failed with WinError 32. A folder some process works in cannot be renamed.
        moved = self.root.with_name(self.root.name + '-moved')
        self.root.rename(moved)
        moved.rename(self.root)

    def test_kill_tree_says_whether_the_children_really_exited(self):
        # 2026-11-26 (GPT's review): a wait that timed out or failed was taken as "exited", so a caller would report
        # everything stopped while a child could still hold the folder.
        class Kernel:
            def __init__(self, answer):
                self.WaitForSingleObject, self.CloseHandle = self, unittest.mock.Mock()
                self.TerminateProcess = unittest.mock.Mock()
                self.answer, self.argtypes, self.restype = answer, None, None

            def __call__(self, handle, ms):
                return self.answer
        proc = unittest.mock.Mock(pid=4242)
        for answer, confirmed in ((0, True), (0x102, False), (0xFFFFFFFF, False)):
            kernel = Kernel(answer)
            with patch('memorynet.process_tree._descendants', return_value=[11, 12]), \
                    patch('subprocess.run'), patch('ctypes.WinDLL', return_value=kernel):
                self.assertIs(gpt_tools.kill_tree(proc, wait=1), confirmed, hex(answer))
            self.assertEqual(sorted(c.args[0] for c in kernel.CloseHandle.call_args_list), [11, 12])  # always freed
        # The command itself not exiting in time is not a success either, and the handles are still freed.
        kernel = Kernel(0)
        stuck = unittest.mock.Mock(pid=4242, wait=unittest.mock.Mock(side_effect=subprocess.TimeoutExpired('x', 1)))
        with patch('memorynet.process_tree._descendants', return_value=[11]), \
                patch('subprocess.run'), patch('ctypes.WinDLL', return_value=kernel):
            self.assertFalse(gpt_tools.kill_tree(stuck, wait=1))
        kernel.CloseHandle.assert_called_once_with(11)
        # Children that could not be listed cannot be confirmed gone.
        with patch('memorynet.process_tree._descendants', side_effect=OSError), patch('subprocess.run'):
            self.assertFalse(gpt_tools.kill_tree(unittest.mock.Mock(pid=4242), wait=1))

    def test_kill_tree_waits_for_a_child_that_exits_late(self):
        # A real process that ends 1.5 s later stands in for a child still exiting after taskkill: kill_tree waits
        # for it and says so; one that outlives the limit comes back unconfirmed, without hanging.
        import ctypes
        import sys
        from ctypes import wintypes as w
        k = ctypes.WinDLL('kernel32')
        k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE

        def child(seconds):
            late = subprocess.Popen([sys.executable, '-c', f'import time; time.sleep({seconds})'])
            self.addCleanup(lambda: (late.kill(), late.wait()))
            return late, k.OpenProcess(0x00100000, False, late.pid)  # SYNCHRONIZE
        for seconds, wait, confirmed in ((1.5, 10, True), (60, 0.5, False)):
            # counted from before the child starts: its 1.5 s all fall inside (12-04: counted from after the command
            # started, a slow start under a full test run left 0.5 s and the check failed now and then)
            started = time.monotonic()
            late, handle = child(seconds)
            command = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
            self.addCleanup(command.wait)
            with patch('memorynet.process_tree._descendants', return_value=[handle]):
                self.assertIs(gpt_tools.kill_tree(command, wait=wait), confirmed)
            spent = time.monotonic() - started
            if confirmed:
                self.assertIsNotNone(late.poll())
                self.assertGreater(spent, 1.4)
            else:
                self.assertIsNone(late.poll())
                self.assertLess(spent, 8)

    def test_a_bad_timeout_value_falls_back(self):
        self.assertTrue(self.tools.run_command('Write-Output ok', 'soon').startswith('退出码 0'))

    def test_stop_ends_a_running_command(self):
        # 2026-11-09: maximum permissions allow long command timeouts, but 停止 must not wait for them.
        tools = ProjectTools(self.root, commands=True, reach=True, free=True)
        tools.cancelled = threading.Event()
        threading.Timer(1.5, tools.cancelled.set).start()
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, '已停止'):
            tools.run_command('Start-Sleep 120', 600)
        self.assertLess(time.monotonic() - started, 20)
        # Through run(), as the work loop calls it: the stop comes back in words and the loop's own check ends it.
        tools.cancelled = threading.Event()
        threading.Timer(1.5, tools.cancelled.set).start()
        out = tools.run('run_command', json.dumps({'command': 'Start-Sleep 120', 'timeout_seconds': 600}))
        self.assertIn('已停止', out)

    def test_api_member_hands_its_stop_to_the_tools(self):
        member = APIMember.__new__(APIMember)
        seen = {}
        stop = threading.Event()

        def loop(messages, request, cancelled, run_tool, **_kw):
            seen['cancelled'] = run_tool.__self__.cancelled
            return 'ok'
        with patch('memorynet.gpt_tools.tool_loop', loop), \
                patch.object(APIMember, 'model_for', lambda *a: 'm'), \
                patch.object(APIMember, 'messages', lambda *a: []):
            member.max_power, member.label = True, 'DeepSeek'
            member._send('hi', stop, str(self.root), (), None, None, None, None)
        self.assertIs(seen['cancelled'], stop)

    def test_a_stopped_round_does_not_start_another_command(self):
        self.tools.cancelled = threading.Event()
        self.tools.cancelled.set()
        with patch('subprocess.Popen') as launch:
            with self.assertRaisesRegex(RuntimeError, '已停止'):
                self.tools.run_command('Write-Output should-not-run')
        launch.assert_not_called()

    def test_stop_ends_the_commands_child_too(self):
        self.tools.cancelled = threading.Event()
        pid_file = self.root / 'child.pid'

        def stop_when_started():
            deadline = time.monotonic() + 10
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.tools.cancelled.set()

        stopper = threading.Thread(target=stop_when_started)
        stopper.start()
        try:
            with self.assertRaisesRegex(RuntimeError, '已停止'):
                self.tools.run_command(
                    "$child = Start-Process powershell -WindowStyle Hidden -PassThru "
                    "-ArgumentList '-NoProfile','-NonInteractive','-Command','Start-Sleep 120'; "
                    "$child.Id | Set-Content -Encoding UTF8 child.pid; Start-Sleep 120", 60)
        finally:
            stopper.join(15)
            if pid_file.exists():
                pid = int(pid_file.read_text(encoding='utf-8-sig').strip())
                self.addCleanup(subprocess.run, ['taskkill', '/PID', str(pid), '/T', '/F'],
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertTrue(pid_file.exists(), 'child command did not start')
        result = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command',
             f'Get-Process -Id {pid} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id'],
            capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.stdout.strip(), b'', 'child command survived the stop')


class PartialTextTests(unittest.TestCase):
    def test_claude_and_codex_lines(self):
        claude = [json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': '改了 a.py'}]}}).encode()]
        codex = [json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '改了 b.py'}}).encode(), b'not json']
        self.assertEqual(connectors._partial_text(claude), '改了 a.py')
        self.assertEqual(connectors._partial_text(codex), '改了 b.py')
        self.assertEqual(connectors._partial_text([]), '')


class DeepSeekLoopTests(unittest.TestCase):
    def member(self):
        return APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'deepseek-chat', None)

    def test_work_ending_on_an_empty_answer_gets_a_report(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-loop-')
        self.addCleanup(temp.cleanup)
        project = pathlib.Path(temp.name)
        replies = [{'role': 'assistant', 'tool_calls': [{'id': 'a', 'function': {'name': 'list_files', 'arguments': '{}'}}]},
                   {'role': 'assistant', 'content': ''},
                   {'role': 'assistant', 'content': '改了 x，没验证。'}]
        seen = []

        def call(body, cancelled, *args):
            seen.append(json.loads(json.dumps(body)))
            return replies[len(seen) - 1]

        member = self.member()
        with patch.object(member, '_call', call):
            self.assertEqual(member.send('改', project=str(project)), '改了 x，没验证。')
        self.assertIn('没有写字', seen[-1]['messages'][-1]['content'])
        self.assertEqual(seen[-1]['tool_choice'], 'none')

    def test_an_empty_answer_without_any_work_is_still_an_error(self):
        member = self.member()
        with patch.object(member, '_call', lambda *a: {'role': 'assistant', 'content': ''}):
            with self.assertRaisesRegex(RuntimeError, '空回复'):
                member.send('你好')

    def test_change_rounds_have_the_command_tool_without_maximum_permissions(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-loop-')
        self.addCleanup(temp.cleanup)
        project = pathlib.Path(temp.name)
        seen = []
        member = self.member()
        with patch.object(member, '_call', lambda body, *a: seen.append(body) or {'role': 'assistant', 'content': '好'}):
            member.send('改', project=str(project))
        self.assertIn('run_command', {t['function']['name'] for t in seen[0]['tools']})
        self.assertNotIn('get_tool_instructions', {t['function']['name'] for t in seen[0]['tools']})


class GPTLoopTests(unittest.TestCase):
    def run_script(self, script, max_steps=3):
        payloads = []

        @contextlib.contextmanager
        def sent(url, payload, *args):
            payloads.append(json.loads(json.dumps(payload)))
            yield None

        replies = iter(script)
        with patch.object(chatgpt_signin, '_sent', sent), \
                patch.object(chatgpt_signin, '_consume_items', lambda *a: next(replies)):
            result = chatgpt_signin.respond_with_tools('改', 'gpt-x', threading.Event(), tools=[{'type': 'web_search'}],
                                                      run_tool=lambda name, args: '结果', max_steps=max_steps)
        return result, payloads

    @staticmethod
    def call(i):
        return '', [{'type': 'function_call', 'name': 'list_files', 'arguments': '{}', 'call_id': f'c{i}'}]

    def test_the_step_cap_ends_with_a_report_not_an_error(self):
        result, payloads = self.run_script([self.call(0), self.call(1), self.call(2), ('改了两处，没验证。', [])])
        self.assertTrue(result.startswith('（工具已用满 3 轮'))
        self.assertIn('改了两处，没验证。', result)
        self.assertEqual(payloads[-1]['tool_choice'], 'none')

    def test_work_ending_on_an_empty_answer_gets_a_report(self):
        result, payloads = self.run_script([self.call(0), ('', []), ('做完了。', [])])
        self.assertEqual(result, '做完了。')
        self.assertIn('没有写字', json.dumps(payloads[-1], ensure_ascii=False))

    def test_change_rounds_get_sixty_steps_and_commands(self):
        connector = connectors.GPTConnector() if hasattr(connectors, 'GPTConnector') else None
        if connector is None:
            self.skipTest('no GPTConnector here')
        temp = tempfile.TemporaryDirectory(prefix='leswi-loop-')
        self.addCleanup(temp.cleanup)
        project = temp.name
        seen = {}
        stop = threading.Event()

        class Module:
            @staticmethod
            def respond_with_tools(prompt, model, cancelled, images, tools, run_tool, **options):
                seen.update(tools=[t.get('name') for t in tools], cancelled=run_tool.__self__.cancelled, **options)
                return '好'

        with patch.object(type(connector), 'module', lambda self: Module):
            connector.send('改', cancelled=stop, project=project)
        self.assertEqual(seen['max_steps'], connectors.CHANGE_STEPS)
        self.assertIn('run_command', seen['tools'])
        self.assertIs(seen['cancelled'], stop)


if __name__ == '__main__':
    unittest.main()
