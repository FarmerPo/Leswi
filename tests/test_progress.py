"""Execution identity, public activity, controls and refresh recovery; no live AI or app data."""
import base64
import concurrent.futures
import datetime
import json
import pathlib
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import dashboard, progress, web_progress, worklog
from memorynet.accounting import Accounting
from memorynet.groupchat import GroupChat
from memorynet.net import MemoryNet
from memorynet.spaces import Spaces
from memorynet.web import WebApp
from tests.test_caretaker import FakeModels
from tests.test_groupchat import FakeMember


class StoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-progress-test-')
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        self.net = MemoryNet(self.folder / 'space')
        self.addCleanup(self.net.close)

    def create(self, member='codex', **options):
        return progress.create(self.net, member, 'project', '做一件事', **options)

    def work_journal(self, member='codex'):
        eid = self.create(member)
        token = progress.CURRENT.set((self.net, member, eid))
        try:
            return eid, worklog.Journal(self.net, member, 'project', 0, active=False)
        finally:
            progress.CURRENT.reset(token)

    def test_updates_keep_full_public_messages_in_order_without_changing_stages(self):
        eid, journal = self.work_journal()
        first = '我先检查\n' + '长说明' * 38
        def say(text, phase='commentary'):
            journal.event('codex', {'type': 'item.completed', 'item': {
                'type': 'agent_message', 'phase': phase, 'text': text}})
        say(first)
        journal.event('codex', {'type': 'item.started', 'item': {
            'type': 'command_execution', 'id': 'read', 'command': 'Get-Content a.py'}})
        say('找到原因了。<记忆>不要显示</记忆>')
        say('只给自己', 'analysis')
        say('正式答复', 'final_answer')
        journal.event('codex', {'type': 'item.completed', 'item': {
            'type': 'reasoning', 'text': '不能显示', 'content': []}})
        row = progress.view(self.net, progress.get(self.net, eid))
        self.assertEqual(row['phase'], '了解情况')
        self.assertNotIn(first, json.dumps(row, ensure_ascii=False))
        self.assertTrue(row['update_id'])
        updates = web_progress.updates(self.net, eid)
        self.assertEqual([u['text'] for u in updates], [first, '找到原因了。'])
        self.assertEqual(web_progress.updates(self.net, eid, updates[0]['id']), updates[1:])
        self.assertEqual(web_progress.updates(self.net, eid, updates[-1]['id']), [])
        self.assertEqual(updates[-1]['id'], row['update_id'])
        progress.finish(self.net, eid, '完成')
        self.assertEqual(web_progress.updates(self.net, eid), updates)
        reopened = MemoryNet(self.folder / 'space', read_only=True)
        self.addCleanup(reopened.close)
        self.assertEqual(web_progress.updates(reopened, eid), updates)
        self.assertIsNone(progress.view(self.net, progress.get(self.net, self.create()))['update_id'])

    def test_updates_use_completed_api_blocks_not_deltas_or_tool_payloads(self):
        eid, journal = self.work_journal('gpt')
        journal.activate()
        journal.event('gpt-stream', {'type': 'response.output_text.delta', 'delta': '片段'})
        journal.event('回复', [{'type': 'message', 'role': 'assistant',
                                'content': [{'type': 'output_text', 'text': '读完了'}]},
                               {'type': 'function_call', 'arguments': '不要显示'}])
        journal.event('回复', {'role': 'assistant', 'content': '开始验证', 'tool_calls': [{'id': 'a'}],
                               'reasoning_content': '不要显示'})
        journal.event('回复', {'role': 'assistant', 'content': '最终结论'})
        self.assertEqual([u['text'] for u in web_progress.updates(self.net, eid)], ['读完了', '开始验证'])

    def test_update_images_are_public_tool_results_bound_to_the_exact_execution(self):
        from tests.test_worklog import PNG
        from memorynet.gpt_tools import keep_shots
        eid, journal = self.work_journal('claude')
        other, _ = self.work_journal('claude')
        journal.activate()
        image = {'type': 'image', 'source': {'type': 'base64', 'data': base64.b64encode(PNG).decode()}}
        journal.event('claude', {'type': 'assistant', 'message': {'content': [
            {'type': 'thinking', 'text': '私密', 'data': image}, {'type': 'text', 'text': '看这里'}]}})
        journal.event('claude', {'type': 'user', 'message': {'content': [image]}})
        journal.event('claude', {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'a', 'content': [image]}]}})
        keep_shots(journal, [('截图.png', PNG, 'png')])
        with patch.object(worklog, 'IMAGE_LIMIT', 0):
            keep_shots(journal, [('未存.png', PNG, 'png')])
        journal.event('claude', {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': '完成'}]}})
        progress.metadata(self.net, eid, reply='完成')
        progress.finish(self.net, eid, '完成')
        rows = web_progress.updates(self.net, eid)
        self.assertEqual([r.get('text') for r in rows], ['看这里', None, None])
        self.assertTrue(all(r.get('image') for r in rows[1:]))
        self.assertEqual(web_progress.update_picture(self.net, eid, rows[1]['id']), (PNG, 'image/png'))
        with self.assertRaises(ValueError):
            web_progress.update_picture(self.net, other, rows[1]['id'])
        with self.assertRaises(ValueError):
            web_progress.update_picture(self.net, eid, rows[1]['id'] - 2)

    def test_codex_updates_only_link_images_from_public_tool_results(self):
        from tests.test_worklog import PNG
        eid, journal = self.work_journal()
        image = {'type': 'image', 'data': base64.b64encode(PNG).decode()}
        for result in [{'channel': 'analysis', 'content': [image]}, {'content': [image]}]:
            journal.event('codex', {'type': 'item.completed', 'item': {
                'type': 'mcp_tool_call', 'id': 'shot', 'tool': 'browser_take_screenshot',
                'arguments': {'example': image}, 'result': result}})
        updates = web_progress.updates(self.net, eid)
        self.assertEqual(len(updates), 1)
        self.assertEqual(web_progress.update_picture(self.net, eid, updates[0]['id'])[0], PNG)

    def test_failed_probe_and_background_wait_are_visible_during_model_output(self):
        eid = self.create('claude', started=10)
        token = progress.CURRENT.set((self.net, 'claude', eid))
        try:
            journal = worklog.Journal(self.net, 'claude', 'project', 0)
        finally:
            progress.CURRENT.reset(token)
        call = {'type': 'tool_use', 'id': 'probe', 'name': 'Bash',
                'input': {'command': 'godot --headless', 'description': '检查村庄生成'}}
        waiting = {'type': 'user', 'tool_use_result': {'backgroundTaskId': 'job'},
                   'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'probe', 'content': ''}]}}
        with patch.object(progress.time, 'time', return_value=20):
            journal.event('claude', call | {'type': 'assistant', 'message': {'content': [call]}})
        with patch.object(progress.time, 'time', return_value=22):
            journal.event('claude', waiting)
            progress.record(self.net, eid, progress.THINK, '正在思考')
        state = progress.view(self.net, progress.get(self.net, eid), at=52)
        self.assertEqual(state['tool_wait'], {'kind': '后台任务', 'label': '检查村庄生成', 'seconds': 30})
        with patch.object(progress.time, 'time', return_value=57):
            journal.event('claude', {'type': 'system', 'subtype': 'task_notification', 'task_id': 'job',
                                      'status': 'failed', 'summary': 'Godot 报错：字典没有 type 字段'})
        state = progress.view(self.net, progress.get(self.net, eid), at=60)
        self.assertIsNone(state['tool_wait'])
        self.assertEqual(state['tool_error']['label'], '检查村庄生成')
        self.assertEqual(state['tool_error']['detail'], 'Godot 报错：字典没有 type 字段')
        self.assertEqual(state['tool_error']['seconds'], 35)
        with patch.object(progress.time, 'time', return_value=63):
            progress.observe(self.net, eid, 'claude', call | {'id': 'retry'})
        state = progress.view(self.net, progress.get(self.net, eid), at=69)
        self.assertEqual(state['tool_wait'], {'kind': '工具', 'label': '检查村庄生成', 'seconds': 6})
        with patch.object(progress.time, 'time', return_value=75):
            progress.observe(self.net, eid, 'claude', {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'retry', 'is_error': True, 'content': 'SCRIPT ERROR: 缺字段'}]}})
        state = progress.view(self.net, progress.get(self.net, eid), at=80)
        self.assertIsNone(state['tool_wait'])
        self.assertEqual(state['tool_error']['detail'], 'SCRIPT ERROR: 缺字段')
        self.assertEqual(state['tool_error']['seconds'], 12)

    def test_background_tests_keep_their_own_clocks_and_wait_for_real_completion(self):
        eid = self.create('claude', started=10)

        def see(at, event):
            with patch.object(progress.time, 'time', return_value=at):
                progress.observe(self.net, eid, 'claude', event)

        def state():
            return progress.view(self.net, progress.get(self.net, eid), at=50)

        see(15, {'type': 'system', 'subtype': 'task_started', 'task_id': 'first', 'description': '下载'})
        see(18, {'type': 'tool_use', 'id': 't', 'name': 'Bash', 'input': {
            'command': 'python -B -m unittest tests.test_modes', 'description': '模式检查'}})
        launch = {'type': 'user', 'tool_use_result': {'backgroundTaskId': 'second'}, 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 't', 'content': '退出码 0'}]}}
        see(20, launch)
        see(25, {'type': 'system', 'subtype': 'task_started', 'task_id': 'second'})
        see(30, {'type': 'tool_use', 'id': 'foreground', 'name': 'Read', 'input': {'file_path': 'a.txt'}})
        running = state()
        self.assertEqual(running['tool_wait']['kind'], '工具')
        self.assertEqual(running['background_tasks'], [{'label': '下载', 'seconds': 35}, {'label': '模式检查', 'seconds': 30}])
        self.assertFalse(running['tests'][0]['done'])
        self.assertIsNone(running['tests'][0]['exit_code'])
        see(32, {'type': 'system', 'subtype': 'task_notification', 'task_id': 'second', 'status': 'failed'})
        see(33, launch)
        failed = state()
        self.assertEqual(failed['background_tasks'], [{'label': '下载', 'seconds': 35}])
        self.assertEqual(failed['tool_error']['label'], '模式检查')
        self.assertEqual(len(failed['tests']), 1)
        self.assertTrue(failed['tests'][0]['done'])
        self.assertEqual(failed['tests'][0]['background_state'], 'failed')
        self.assertIsNone(failed['tests'][0]['exit_code'])
        progress.finish(self.net, eid, '已停止')
        self.assertEqual(state()['background_tasks'], [])

    def test_running_and_saved_task_durations_exclude_two_sleeps(self):
        wall, slept = 100, 0
        with patch.object(progress.time, 'time', side_effect=lambda: wall), \
                patch.object(progress.task_clock, 'sleep_seconds', side_effect=lambda: slept):
            eid = self.create()
            wall = 104
            progress.record(self.net, eid, '了解情况', '读项目')
            wall = 108
            progress.record(self.net, eid, progress.THINK, '正在思考')

            slept = 679 * 60
            wall = 110 + slept
            waiting = progress.view(self.net, progress.get(self.net, eid))
            self.assertTrue(waiting['waking'])
            self.assertIsNone(waiting['pulse'])
            self.assertEqual((waiting['seconds'], waiting['phase_seconds'], waiting['inactive_seconds']), (10, 6, 2))
            wall = 112 + slept
            progress.record(self.net, eid, '动手改', '写文件')
            resumed = progress.view(self.net, progress.get(self.net, eid))
            self.assertFalse(resumed['waking'])
            self.assertEqual([s['seconds'] for s in resumed['segments'][:2]], [8, 0])

            slept += 600
            wall = 117 + slept
            progress.finish(self.net, eid, '完成')
            wall, slept = wall + 43200, slept + 43200
            saved = progress.view(self.net, progress.get(self.net, eid))
            self.assertEqual(saved['seconds'], 17)
            self.assertEqual([s['seconds'] for s in saved['segments'][:2]], [8, 5])
            self.assertFalse(saved['waking'])
            self.assertEqual(progress.task_clock.elapsed(100, 117), 17)

    def test_wrapped_commands_classify_reads_writes_and_tests_without_guessing_compounds(self):
        for exe in ('powershell.exe', r'C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe',
                    r'"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe"'):
            for inner, expected, said in (('Get-Content app.js -Encoding UTF8', '了解情况', '正在读：app.js'),
                                          ('rg pytest app.py', '了解情况', '正在搜索：「pytest」'),
                                          ('Set-Content app.js x', '动手改', '正在写：app.js'),
                                          ('python -B -m unittest tests.test_progress', '测试', '正在跑测试：tests.test_progress'),
                                          # reading around a test run is still a test run (one reading of the command)
                                          ('Get-Content a.py; python -m unittest', '测试', '正在跑测试：全部；正在读：a.py'),
                                          ('python -m unittest; Set-Content a.py x', '', '正在跑测试：全部；正在写：a.py'),
                                          ('npm run custom', '', '正在运行：npm run custom')):
                command = f'{exe} -Command "{inner}"'
                with self.subTest(command=command):
                    eid = self.create()
                    progress.observe(self.net, eid, 'codex', {'type': 'item.started', 'item': {
                        'id': 'c', 'type': 'command_execution', 'command': command}})
                    row = progress.view(self.net, progress.get(self.net, eid))
                    self.assertEqual(row['phase'], expected)
                    # The panel says it in words; the raw command stays in the record for the task details.
                    self.assertEqual(row['activity'], said)
                    stored = json.loads(self.net.db.execute('SELECT data FROM execution_events WHERE execution=?', (eid,)).fetchone()[0])
                    self.assertEqual(stored['command'], command)
                    self.assertEqual(bool(row['tests']), expected == '测试')

    def test_real_member_commands_are_said_in_words_without_wrapper_paths_or_escapes(self):
        # Real public commands: Codex (escaped argv, wrapped) and Claude (bare PowerShell), from this space's work records.
        cases = (
            (r'''"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "& 'C:\\Users\\30424\\AppData\\Local\\Python\\pythoncore-3.15-64\\python.exe' -B -m unittest tests.test_progress"''',
             '测试', '正在跑测试：tests.test_progress'),
            (r""""C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command 'Get-Content -Encoding UTF8 memorynet/groupchat.py | Select-Object -Skip 264 -First 45; Get-Content -Encoding UTF8 tests/test_web.py | Select-Object -Skip 130 -First 30'""",
             '了解情况', '正在读：groupchat.py、test_web.py'),
            (r'''"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "rg -n \"Ran .*tests in|FAILED|OK\" 'C:\\Users\\30424\\AppData\\Local\\Temp\\leswi-f34\\*.log'"''',
             '了解情况', '正在搜索：「Ran .*tests in|FAILED|OK」'),
            ('$v="C:\\Users\\30424\\AppData\\Local\\AIWorkbench\\MemoryNet-new\\app\\versions\\0.1.96\\memorynet\\routing.py"; '
             'Select-String -Path $v -Pattern "targets is not None" -Encoding UTF8 | % { "$($_.LineNumber): $($_.Line)" }',
             '', '正在搜索：「targets is not None」'),
            (r'''"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "& 'C:\\Users\\30424\\AppData\\Local\\Python\\pythoncore-3.15-64\\python.exe' -B -m memorynet.testrun"''',
             '测试', '正在跑测试：全套测试'),
            (r'''"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "Get-CimInstance Win32_Process -Filter 'ParentProcessId = 16576' | Select-Object CommandLine"''',
             '', '正在运行：Get-CimInstance Win32_Process -Filter'),
            # Quote concatenation ("'...'") inside the argv: fragments are not shown as commands.
            (r'''"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "Get-Content -LiteralPath 'C:\\Temp\\leswi-f34\\result.json' -Encoding UTF8; "'$nonemptyRounds = @(Get-Content -LiteralPath memorynet/rounds.py -Encoding UTF8 | Where-Object { $_.Trim() }).Count; Write-Output "web.py nonempty=$nonemptyWeb; rounds.py nonempty=$nonemptyRounds"; Get-Item -LiteralPath '"'C:\\Temp\\leswi-f34' | Select-Object FullName"''',
             '', '正在读：result.json'),
        )
        for command, phase, said in cases:
            with self.subTest(said=said):
                got_phase, activity, data = progress.tool_action('command_execution', {'command': command})
                self.assertEqual((got_phase, activity), (phase, said))
                self.assertEqual(data['command'], command)
                for raw in ('powershell', '\\\\', 'C:\\', '-Command'):
                    self.assertNotIn(raw, activity)
        long = 'Get-Content ' + ' '.join(f'C:\\project\\memorynet\\module_with_a_long_name_{i}.py' for i in range(12))
        self.assertLessEqual(len(progress.describe(long)), 80)
        self.assertIn('等 12 个', progress.describe(long))

    def test_chained_reads_with_redirection_or_substitution_are_not_called_reading(self):
        self.assertTrue(progress.read_only('Get-Content a.py; rg TODO b.py'))
        for command in ('Get-Content a.py > out.txt; rg TODO b.py', 'Get-Content a.py >> out.txt',
                        'rg TODO b.py 2> err.txt', 'Get-Content $(Set-Content c.py x; "a.py")',
                        'Get-Content @(Remove-Item c.py) a.py', 'Get-Content `\n a.py',
                        # A plain PowerShell parenthesised expression or script block runs its contents too.
                        'Get-Content (Set-Content c.py x)', 'Get-Content (Set-Content c.py x); rg TODO b.py',
                        'rg TODO b.py; Get-Content (Remove-Item c.py)', 'Get-ChildItem -Filter { Remove-Item c.py }',
                        'powershell.exe -Command "Get-Content (Set-Content c.py x); rg TODO b.py"',
                        'powershell.exe -Command "Get-Content a.py > out.txt; rg TODO b.py"'):
            with self.subTest(command=command):
                self.assertFalse(progress.read_only(command))
                self.assertEqual(progress.tool_action('command_execution', {'command': command})[0], '')

    def test_older_records_with_raw_paths_are_tidied_for_display(self):
        eid = self.create()
        progress.record(self.net, eid, '了解情况', '正在查看：C:\\\\Users\\\\30424\\\\project\\\\memorynet\\\\progress.py')
        self.assertEqual(progress.view(self.net, progress.get(self.net, eid))['activity'], '正在查看：progress.py')
        progress.record(self.net, eid, '', '命令（阶段未识别）：powershell.exe -Command "Get-Content a.py; git status"',
                        {'command': 'powershell.exe -Command "Get-Content a.py; git status"'})
        self.assertEqual(progress.view(self.net, progress.get(self.net, eid))['activity'], '正在读：a.py；正在运行：git status')
        self.assertEqual(progress.view(self.net, progress.get(self.net, eid))['activity_parts'],
                         [{'say': '正在读：', 'names': ['a.py']}, {'say': '正在运行：', 'names': ['git status']}])
        # An older line kept only as text stays one clause: the verb, then the rest as written.
        progress.record(self.net, eid, '了解情况', '正在读：a.py；正在读：删除.py')
        self.assertEqual(progress.view(self.net, progress.get(self.net, eid))['activity_parts'],
                         [{'say': '正在读：', 'names': ['a.py；正在读：删除.py']}])

    def test_older_records_tell_the_window_word_only_where_the_record_proves_it(self):
        """Older records (before the pieces were kept) in the English window (Codex 11-20): a command is read again, so
        its stand-in is known; an edit kept its files, so none named means 项目文件 was the window's word. A read or a
        search kept no argument: 资料 there may be a real name, so it stays as written."""
        def older(activity, data=None):
            eid = self.create()
            progress.record(self.net, eid, '了解情况', activity, data or {})
            return progress.view(self.net, progress.get(self.net, eid))['activity_parts']
        self.assertEqual(older('正在搜索：「关键词」', {'command': 'rg --version; rg 关键词'}), [{'say': '正在搜索：', 'names': ['「关键词」']}])
        self.assertEqual(older('正在搜索：「关键词」', {'command': 'rg'}), [{'say': '正在搜索：', 'none': '「关键词」'}])
        self.assertEqual(older('正在跑测试：全部', {'command': 'python -m unittest'}), [{'say': '正在跑测试：', 'none': '全部'}])
        self.assertEqual(older('正在改：项目文件', {'files': []}), [{'say': '正在改：', 'none': '项目文件'}])
        self.assertEqual(older('正在改：项目文件', {'files': ['项目文件']}), [{'say': '正在改：', 'names': ['项目文件']}])
        self.assertEqual(older('正在改：项目文件'), [{'say': '正在改：', 'names': ['项目文件']}])
        self.assertEqual(older('正在搜索：「资料」'), [{'say': '正在搜索：', 'names': ['「资料」']}])
        self.assertEqual(older('正在读：资料'), [{'say': '正在读：', 'names': ['资料']}])
        self.assertEqual(older('正在找文件：项目文件'), [{'say': '正在找文件：', 'names': ['项目文件']}])

    def test_activity_pieces_keep_names_whole_and_tell_stand_ins_apart(self):
        """The window reads these pieces, never the joined text (Codex 11-20: a name holding "；正在读：" was cut in two,
        and a real search for 资料 read as the stand-in)."""
        cases = (
            ('Read', {'file_path': 'C:\\p\\a.py；正在读：删除.py'}, [{'say': '正在读：', 'names': ['a.py；正在读：删除.py']}]),
            ('Grep', {'pattern': '保存；正在读：删除'}, [{'say': '正在搜索：', 'names': ['「保存；正在读：删除」']}]),
            ('Grep', {'pattern': '资料'}, [{'say': '正在搜索：', 'names': ['「资料」']}]),
            ('Grep', {}, [{'say': '正在搜索：', 'none': '「资料」'}]),
            ('Read', {}, [{'say': '正在读：', 'none': '资料'}]),
            ('Glob', {'pattern': '文件'}, [{'say': '正在找文件：', 'names': ['文件']}]),
            ('Edit', {'file_path': '设置；正在改：x.py'}, [{'say': '正在改：', 'names': ['设置；正在改：x.py']}]),
            ('command_execution', {'command': "Get-Content 'a.py；正在读：删除.py'"}, [{'say': '正在读：', 'names': ['a.py；正在读：删除.py']}]),
            ('command_execution', {'command': 'rg "保存；正在读：删除"'}, [{'say': '正在搜索：', 'names': ['「保存；正在读：删除」']}]),
            ('command_execution', {'command': 'rg 资料'}, [{'say': '正在搜索：', 'names': ['「资料」']}]),
            ('command_execution', {'command': 'Get-Content'}, [{'say': '正在读：', 'none': '文件'}]),
            ('command_execution', {'command': 'Get-Content 文件.md; python -m unittest'},
             [{'say': '正在跑测试：', 'none': '全部'}, {'say': '正在读：', 'names': ['文件.md']}]),
            # a stand-in first must not swallow the real name with the same text, in either order (Codex 11-20)
            ('command_execution', {'command': 'rg --version; rg 关键词'}, [{'say': '正在搜索：', 'names': ['「关键词」']}]),
            ('command_execution', {'command': 'rg 关键词; rg --version'}, [{'say': '正在搜索：', 'names': ['「关键词」']}]),
            ('command_execution', {'command': 'python -m unittest; python -m unittest 全部'}, [{'say': '正在跑测试：', 'names': ['全部']}]),
            ('command_execution', {'command': 'python -m unittest 全部; python -m unittest'}, [{'say': '正在跑测试：', 'names': ['全部']}]),        )
        for name, args, parts in cases:
            with self.subTest(name=name, args=args):
                eid = self.create()
                progress.observe(self.net, eid, '工具调用', {'id': 't', 'name': name, 'arguments': json.dumps(args)})
                row = progress.view(self.net, progress.get(self.net, eid))
                self.assertEqual(row['activity_parts'], parts)
                self.assertEqual(row['activities'][-1]['parts'], parts)
                # the joined text the Chinese window shows is the same line as before
                self.assertEqual(row['activity'], progress.line(parts))
                # a finished call keeps the pieces of the call it finishes
                progress.observe(self.net, eid, '工具结果', {'id': 't', 'name': name, 'output': '退出码 0'})
                self.assertEqual(progress.view(self.net, progress.get(self.net, eid))['activity_parts'], parts)
        many = progress.describe_parts('Get-Content ' + ' '.join(f'module_with_a_long_name_{i}.py' for i in range(12)))
        self.assertEqual(many[0]['more'], 12)
        self.assertLess(len(many[0]['names']), 12)

    def test_task_title_uses_her_what_or_the_message_without_leading_mentions(self):
        self.assertEqual(progress.title('@Claude 审核', ['claude', 'Claude']), '审核')
        self.assertEqual(progress.title('@Codex @GPT，一起看看 progress.js', ['Codex', 'GPT']), '一起看看 progress.js')
        self.assertEqual(progress.title('@小克看一下', ['小克']), '看一下')
        self.assertEqual(progress.title('修复面板\n\n第二行'), '修复面板 第二行')
        long = progress.title('@Claude ' + '进行中面板在真实窗口里看了，问题不少' * 5, ['Claude'])
        self.assertEqual(len(long), 40)
        self.assertTrue(long.endswith('…') and not long.startswith('@'))

    def test_task_status_follows_what_happened(self):
        cases = {}
        for status in ('完成', '已停止', '失败', '中断待核实'):
            eid = self.create()
            progress.finish(self.net, eid, status)
            cases[status] = eid
        live, review = self.create(), self.create(kind='review')
        progress.finish(self.net, review, '完成')
        shown = {r['id']: r['task_status'] for r in progress.recent(self.net)}
        self.assertEqual(shown[cases['完成']], '做完了')
        for status in ('已停止', '失败', '中断待核实'):
            self.assertEqual(shown[cases[status]], '已停止', status)
        self.assertEqual(shown[live], '进行中')
        # A review round that ended is done, not 审核中 forever (real case: "F第③④步复审退回一处").
        self.assertEqual(shown[review], '做完了')

    def test_handed_over_review_ends_when_the_review_round_ends(self):
        parent = self.create()
        progress.finish(self.net, parent, '完成')
        progress.metadata(self.net, parent, review_handoff=True)
        self.assertEqual(progress.recent(self.net)[0]['task_status'], '审核中')
        child = self.create('claude', kind='review', parent=parent)
        shown = {r['id']: r['task_status'] for r in progress.recent(self.net)}
        self.assertEqual((shown[parent], shown[child]), ('审核中', '审核中'))
        progress.finish(self.net, child, '完成')
        shown = {r['id']: r['task_status'] for r in progress.recent(self.net)}
        self.assertEqual((shown[parent], shown[child]), ('做完了', '做完了'))

    def test_prose_while_working_is_not_the_report_stage(self):
        eid = self.create('claude', started=0)
        progress.record(self.net, eid, '了解情况', '读文件', at=1)
        progress.observe(self.net, eid, 'claude', {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': '我先看看……'}]}})
        progress.observe(self.net, eid, 'codex', {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '我先看看'}})
        progress.record(self.net, eid, '测试', '跑测试', {'test': True, 'command': 'python -m unittest', 'call_id': 't'}, at=5)
        row = progress.view(self.net, progress.get(self.net, eid), at=8)
        self.assertEqual([s['state'] for s in row['segments']], ['完成', '未发生', '进行中', '未发生'])
        self.assertEqual(self.net.db.execute("SELECT count(*) FROM execution_events WHERE phase='写汇报'").fetchone()[0], 0)
        progress.record(self.net, eid, '写汇报', '已写好回复', at=9)
        row = progress.view(self.net, progress.get(self.net, eid), at=10)
        self.assertEqual([s['state'] for s in row['segments']], ['完成', '未发生', '完成', '进行中'])
        # Records written before this change: mid-work prose stored as 写汇报 is ignored, not shown as green.
        old = self.create('codex', started=0)
        progress.record(self.net, old, '了解情况', '读文件', at=1)
        progress.record(self.net, old, '写汇报', '正在写回复', at=2)
        progress.record(self.net, old, '动手改', '改文件', at=3)
        row = progress.view(self.net, progress.get(self.net, old), at=4)
        self.assertEqual([s['state'] for s in row['segments']], ['完成', '进行中', '未发生', '未发生'])

    def test_panel_scrubs_error_from_older_execution_metadata(self):
        eid = self.create()
        fake_key = 'sk-' + 'test1234' * 4
        raw = '模拟失败 <连接> ' + fake_key
        self.net.db.execute('UPDATE executions SET metadata=? WHERE id=?', (json.dumps({'error': raw}), eid))
        row = progress.recent(self.net)[0]
        self.assertEqual(row['metadata']['error'], progress.scrub(raw))
        self.assertNotIn(fake_key, row['metadata']['error'])

    def test_saved_assignment_failure_reason_is_scrubbed_for_the_panel(self):
        eid = self.create()
        reason = '合回失败 ' + 'sk-' + 'test1234' * 4
        progress.finish(self.net, eid, '失败')
        raw = json.dumps({'error': '', 'assignment_reason': reason})
        self.net.db.execute('UPDATE executions SET metadata=? WHERE id=?', (raw, eid))
        shown = progress.recent(self.net)[0]['metadata']
        self.assertEqual(shown['assignment_reason'], progress.scrub(reason))
        self.assertNotIn(reason, shown['assignment_reason'])

    def test_real_codex_command_record_from_work_770_is_displayed_as_a_compound(self):
        # Real public item.started command, work 770 step 574834. Never load a CLI session or credentials.
        command = r'''"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "Get-Content -LiteralPath 'C:\\Users\\30424\\.codex\\skills\\ponytail\\SKILL.md' -Encoding UTF8; rg -n 'MemoryNet|progress_control|test_build_activity|分层' 'C:\\Users\\30424\\.codex\\memories\\MEMORY.md'; Get-Content -LiteralPath AGENTS.md -Encoding UTF8; git status --short"'''
        phase, label, data = progress.tool_action('command_execution', {'command': command})
        self.assertEqual(phase, '')
        self.assertEqual(label, '正在读：SKILL.md、AGENTS.md；正在搜索：「MemoryNet|progress_cont…」；正在运行：git status --short')
        self.assertEqual(data['command'], command)
        self.assertFalse(data['test'])

    def test_reply_timing_uses_only_an_explicit_link_even_for_same_member_and_turn(self):
        old, new = self.create(), self.create()
        started = progress.get(self.net, old)['started']
        progress.record(self.net, old, '了解情况', '读文件', {'command': 'Get-Content app.py'}, at=started + 1)
        progress.update(self.net, old, reply_id=21, ended=started + 3)
        progress.update(self.net, new, reply_id=22, kind='review')
        full = progress.view(self.net, progress.get(self.net, old))
        with patch.object(progress, 'said_parts', side_effect=AssertionError('Reply timing does not format activity')):
            timing = progress.reply_timing(self.net, 21)
        self.assertEqual(timing['id'], old)
        self.assertEqual(timing['segments'], full['segments'])
        self.assertEqual(timing['seconds'], 3)
        self.assertEqual(progress.reply_timing(self.net, 22)['kind'], 'review')
        self.assertIsNone(progress.reply_timing(self.net, 23))

    def test_crash_during_manual_resend_returns_the_message_to_confirmation(self):
        eid = self.create()
        self.net.db.execute("INSERT INTO progress_inbox(id,member,execution,project,text,created,status) "
                            "VALUES('resend','codex',?,'project','尚未送达',1,'重新送出')", (eid,))
        progress.recover(self.net)
        self.assertEqual(self.net.db.execute("SELECT status FROM progress_inbox WHERE id='resend'").fetchone()[0], '待确认')

    def test_same_member_same_turn_and_parallel_members_have_distinct_ids(self):
        ids = []
        def run(member):
            eid = self.create(member)
            token = progress.CURRENT.set((self.net, member, eid))
            try:
                journal = worklog.Journal(self.net, member, 'project', self.net.turn)
                journal.event('工具调用', {'id': member, 'name': 'read_file', 'arguments': '{"path":"' + member + '.py"}'})
                ids.append(eid)
            finally:
                progress.CURRENT.reset(token)
        workers = [threading.Thread(target=run, args=(m,)) for m in ('codex', 'claude', 'codex')]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(len(set(ids)), 3)
        rows = progress.recent(self.net)
        for row in rows:
            self.assertIn(row['member'] + '.py', row['activity'])
            chapter = self.net.db.execute('SELECT member FROM work_chapters WHERE id=?', (row['chapter'],)).fetchone()
            self.assertEqual(chapter['member'], row['member'])

    def test_stage_reversal_preserves_time_but_invalidates_later_segments(self):
        eid = self.create(started=0)
        progress.record(self.net, eid, '了解情况', '读文件', at=1)
        progress.record(self.net, eid, '动手改', '改文件', {'files': ['app.js']}, at=3)
        progress.record(self.net, eid, '测试', '跑测试', {'test': True, 'command': 'python -m unittest', 'call_id': 't'}, at=6)
        progress.record(self.net, eid, '写汇报', '写说明', at=10)
        progress.record(self.net, eid, '动手改', '再改文件', at=12)
        row = progress.view(self.net, progress.get(self.net, eid), at=15)
        # Back to editing after a test and a report: a new round. What she did after the edit stays visible as 上一轮,
        # it does not vanish as if it never happened (user 2026-11-12: the bar going grey read as lost progress).
        self.assertEqual([s['state'] for s in row['segments']], ['完成', '进行中', '上一轮', '上一轮'])
        self.assertEqual(row['round'], 2)
        self.assertEqual([s['seconds'] for s in row['segments']], [2, 6, 4, 2])
        self.assertTrue(row['tests'][0]['before_latest_edit'])
        self.assertEqual(row['observed_files'], ['app.js'])
        self.assertEqual((row['seconds'], row['phase_seconds'], row['inactive_seconds']), (15, 3, 3))

    def test_only_direct_test_commands_are_classified(self):
        for command in ('python -B -m unittest tests.test_progress', 'pytest -q', 'npm test',
                        '& "C:\\Python\\python.exe" -B -m memorynet.testrun', "& 'C:\\Python\\python.exe' -m pytest",
                        'python -m unittest; echo done',
                        # 2026-11-12: real commands whose test stage never lit. Claude's (output shaped by a pipe) and
                        # DeepSeek's (the run assigned to a variable, then printed); both one reading with describe().
                        r'& C:\Users\a\python.exe -B -m unittest tests.test_progress tests.test_progress_ui 2>&1 | Select-Object -Last 5',
                        r"""cd C:\p; $env:PYTHONIOENCODING='utf-8'; $out = & 'C:\py\python.exe' -B -m memorynet.testrun 2>&1; $code = $LASTEXITCODE; $out | Select-Object -Last 60""",
                        r'$py="C:\py\python.exe"; Push-Location C:\t; & $py -B -m unittest tests.test_build',
                        # Claude's review 11-12: output kept in a log counts the same either way; -X takes a value
                        'python -m unittest tests.a > out.txt', 'python -m unittest tests.a 2>&1 | Out-File log.txt',
                        'python -m unittest tests.a | Tee-Object log.txt', 'python -X utf8 -m unittest tests.a'):
            self.assertTrue(progress.test_command(command), command)
        for command in ('echo pytest', 'python -c "print(\'pytest\')"', 'Write-Output "python -m unittest"',
                        'python -m unittest; Remove-Item x', 'python -m unittest; npm run build', '$x = "python -m unittest"',
                        'python -m unittest $(Set-Content a b)',
                        # Claude's review 11-12: a pipe that writes or deletes, and -m passed to a script, are not test runs
                        r'python -m unittest tests.a; Get-ChildItem $env:TEMP -Filter x* | Remove-Item -Recurse -Force',
                        'Get-Content a.py | Set-Content b.py; python -m unittest tests.a', 'python tools/x.py -m unittest',
                        'rg pytest app.py', 'npm run custom', 'Get-Content tests.py'):
            self.assertFalse(progress.test_command(command), command)
        self.assertEqual(progress.tool_action('command_execution', {'command': 'Get-Content app.js'})[0], '了解情况')
        self.assertEqual(progress.tool_action('command_execution', {'command': 'rg --files'})[0], '了解情况')

    def test_reused_tool_ids_keep_separate_test_runs(self):
        eid = self.create()
        for code in (1, 0):
            progress.observe(self.net, eid, '工具调用', {'id': 't', 'name': 'run_command', 'arguments': '{"command":"python -m unittest"}'})
            progress.observe(self.net, eid, '工具结果', {'id': 't', 'name': 'run_command', 'output': f'退出码 {code}\n完成'})
        self.assertEqual([r['exit_code'] for r in progress.recent(self.net)[0]['tests']], [1, 0])

    def test_claude_powershell_envelope_displays_commands_and_test_results(self):
        for command, phase, said in (('python -B -m unittest tests.test_progress', '测试', '正在跑测试：tests.test_progress'),
                                     ('npm run custom', '', '正在运行：npm run custom')):
            with self.subTest(command=command):
                eid = self.create('claude')
                progress.observe(self.net, eid, 'claude', {'type': 'assistant', 'message': {'content': [
                    {'type': 'tool_use', 'id': 'ps', 'name': 'PowerShell', 'input': {'command': command}}]}})
                row = progress.view(self.net, progress.get(self.net, eid))
                self.assertEqual(row['phase'], phase)
                self.assertEqual(row['activity'], said)
                progress.observe(self.net, eid, 'claude', {'type': 'user', 'message': {'content': [
                    {'type': 'tool_result', 'tool_use_id': 'ps', 'content': 'Process exited with code 0\n完成'}]}})
                row = progress.view(self.net, progress.get(self.net, eid))
                self.assertEqual(row['phase'], phase)
                self.assertEqual(row['activity'], said)
                self.assertEqual([t['exit_code'] for t in row['tests']], [0] if phase else [])


    def test_adapter_envelopes_and_unknown_commands_are_public_and_conservative(self):
        eid = self.create()
        for source, value in (
            ('codex', {'type': 'item.started', 'item': {'type': 'command_execution', 'id': 'c', 'command': 'python -m unittest'}}),
            ('codex', {'type': 'item.completed', 'item': {'type': 'command_execution', 'id': 'c', 'command': 'python -m unittest', 'exit_code': 1}}),
            ('claude', {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'r', 'name': 'Read', 'input': {'file_path': 'a.py'}}]}}),
            ('工具调用', {'id': 'x', 'name': 'run_command', 'arguments': '{"command":"npm run custom"}'}),
            ('工具结果', {'id': 'x', 'name': 'run_command', 'output': '退出码 0\n完成'}),
        ):
            progress.observe(self.net, eid, source, value)
        row = progress.view(self.net, progress.get(self.net, eid))
        self.assertEqual(row['phase'], '')
        self.assertIn('npm run custom', row['activity'])
        self.assertEqual(len(row['tests']), 1)
        self.assertEqual(row['tests'][0]['exit_code'], 1)
        self.assertEqual(progress.actions('工具结果', {'output': {'type': 'tool_use', 'name': 'Write'}})[0][0], '')
        self.assertEqual(progress.actions('codex', {'type': 'reasoning', 'text': '修改文件'}), [])

    def test_api_test_result_and_private_reasoning_never_leak(self):
        eid = self.create()
        token = progress.CURRENT.set((self.net, 'codex', eid))
        try:
            journal = worklog.Journal(self.net, 'codex', 'project', 1, active=False)
            journal.event('工具调用', {'id': 't', 'name': 'run_command', 'arguments': '{"command":"python -m unittest"}'})
            journal.event('工具结果', {'id': 't', 'name': 'run_command', 'output': '退出码 0\nRan 4 tests'})
            journal.event('gpt-stream', {'type': 'response.reasoning_text.delta', 'delta': 'PRIVATE_SENTINEL'})
            journal.event('gpt-stream', {'type': 'response.output_text.delta', 'item_id': 'a', 'delta': '完成'})
            journal.event('gpt-stream', {'type': 'response.output_text.delta', 'item_id': 'a', 'delta': '。'})
        finally:
            progress.CURRENT.reset(token)
        row = progress.recent(self.net)[0]
        self.assertEqual(row['tests'][0]['exit_code'], 0)
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(row))
        # Streamed text is not the report stage until the reply is recorded (_finish writes 写汇报).
        self.assertEqual(row['phase'], '测试')
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM execution_events WHERE phase=?', ('写汇报',)).fetchone()[0], 0)

    def test_recovery_retains_history_without_replaying_stop_or_inbox(self):
        eid = self.create()
        progress.update(self.net, eid, stop_deadline=time.time() + 5)
        self.net.db.execute('INSERT INTO progress_inbox(id,member,execution,project,text,created) VALUES(?,?,?,?,?,?)',
                            ('q', 'codex', eid, 'project', '插话', time.time()))
        progress.recover(self.net)
        row = progress.recent(self.net)[0]
        self.assertEqual(row['status'], '中断待核实')
        self.assertIsNone(row['stop_deadline'])
        self.assertEqual(self.net.db.execute('SELECT status FROM progress_inbox').fetchone()[0], '待确认')
        self.assertFalse(self.net.db.execute('SELECT 1 FROM originals').fetchone())

    def test_wal_snapshot_reopens_without_sidecars_and_keeps_execution(self):
        eid = self.create()
        progress.record(self.net, eid, '了解情况', '读文件')
        data = worklog.snapshot(self.net)
        self.assertEqual(data[18:20], bytes([1, 1]))
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.deserialize(data)
        self.assertEqual(db.execute('SELECT id FROM executions').fetchone()[0], eid)

    def test_billing_receipts_link_to_execution_instead_of_member_turn(self):
        eid = self.create()
        token = progress.CURRENT.set((self.net, 'codex', eid))
        try:
            account = Accounting(self.net, 'codex', 'chat')
        finally:
            progress.CURRENT.reset(token)
        class Connector:
            billing, base_url = 'api', 'https://example.invalid'
            def send(self, prompt, cancelled, **options):
                for _ in range(2):
                    options['usage']({'prompt_tokens': 12, 'completion_tokens': 2}, 'test-model')
                return '完成'
        account.send(Connector(), '问题')
        ids = json.loads(progress.get(self.net, eid)['metadata'])['usage_ids']
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(ids, [r[0] for r in self.net.db.execute('SELECT id FROM usage_ledger ORDER BY id')])

    def test_active_execution_is_not_evicted_by_the_recent_history_limit(self):
        old = self.create(started=0)
        new = self.create(started=1)
        progress.finish(self.net, new, '完成')
        self.assertEqual({r['id'] for r in progress.recent(self.net, limit=1)}, {old, new})


class ObservedMember(FakeMember):
    records_work = True
    can_read_project = True

    def __init__(self):
        super().__init__('Codex', reply='做完了')
        self.entered, self.gate, self.second = threading.Event(), threading.Event(), threading.Event()
        self.block = False

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            self.entered.set()
            if self.block and not self.gate.wait(5):
                raise RuntimeError('测试等待未释放')
        else:
            self.second.set()
        journal = options.get('journal')
        if journal:
            journal.event('工具调用', {'id': 'r', 'name': 'read_file', 'arguments': '{"path":"app.js"}'})
        return '做完了'


class ControlTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-progress-controls-')
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.member = ObservedMember()
        self.events = []
        self.chat = GroupChat(spaces=Spaces(self.root / 'app'), members={'codex': self.member, 'claude': FakeMember('Claude')},
                              models=FakeModels(), autosave_seconds=3600, on_event=lambda k, d: self.events.append((k, d)))
        self.chat.release_home = self.root / 'release'
        self.project = self.root / 'project'
        self.project.mkdir()
        self.chat.set_project(self.project)
        self.chat.start()
        self.addCleanup(self.chat.close)

    def take(self):
        entry = self.chat.busy['codex'] = {'task': '修复界面', 'started': time.time(), 'since': self.chat.net.record('user', '修复界面')}
        self.chat._taken({'codex': entry})
        return entry, entry['execution_id']

    def test_new_execution_invalidates_stop_with_a_persistent_notice(self):
        entry, eid = self.take()
        with patch('memorynet.progress_control.threading.Timer'):
            self.chat.stop_execution(eid)
            entry['progress_called'] = True
            self.chat._timed('codex', '继续', free=False)
        self.assertNotEqual(entry['execution_id'], eid)
        self.assertIn('停止没有生效：她已经开始了新的一步', json.loads(progress.get(self.chat.net, eid)['metadata'])['stop_notice'])
        self.assertTrue(any('停止没有生效' in n['text'] for n in self.chat.notices()))
        self.assertTrue(any(d.get('stop_invalidated') for k, d in self.events if k == 'notice'))
        self.assertFalse(self.chat._cancel('codex').is_set())
        self.chat._free('codex', entry)

    def test_pending_interjection_is_confirmable_when_disabled_at_the_end(self):
        entry, eid = self.take()
        self.chat.interject('codex', eid, '稍后继续', 'disabled')
        self.chat.enabled.discard('codex')
        self.chat._free('codex', entry)
        self.assertEqual(self.chat.progress_state()['inbox'][0]['status'], '待确认')
        with self.assertRaises(ValueError):
            self.chat.resolve_interjection('disabled')
        self.chat.resolve_interjection('disabled', delete=True)
        self.assertFalse(self.chat.progress_state()['inbox'])

    def test_confirmed_interjection_can_be_resent_to_current_execution_and_deleted_once(self):
        entry, eid = self.take()
        self.chat.interject('codex', eid, '保留全文', 'confirm')
        self.chat.net.db.execute("UPDATE progress_inbox SET status='待确认'")
        new = progress.create(self.chat.net, 'codex', str(self.project), '新任务')
        entry['execution_id'] = new
        app = WebApp(self.chat)
        app.act('progress_inbox', {'id': 'confirm'})
        row = self.chat.progress_state()['inbox'][0]
        self.assertEqual((row['execution'], row['status'], row['text']), (new, '排队中', '保留全文'))
        with self.assertRaises(ValueError):
            self.chat.resolve_interjection('confirm')
        self.chat._cancel('codex').set()
        self.chat._free('codex', entry)
        app.act('progress_inbox', {'id': 'confirm', 'delete': True})
        self.assertFalse(self.chat.progress_state()['inbox'])

    def test_real_engine_path_associates_reply_journal_and_accounting(self):
        self.chat.send('@Codex 看看 app.js')
        row = self.chat.progress_state()['executions'][0]
        self.assertEqual(row['status'], '完成')
        self.assertIsNotNone(row['reply_id'])
        self.assertIsNotNone(row['chapter'])
        self.assertEqual(self.chat.net.db.execute('SELECT execution FROM round_stats WHERE member=?', ('codex',)).fetchone()[0], row['id'])
        self.assertEqual(row['kind'], 'chat')
        self.assertIn('seconds', row['metadata'])
        self.assertEqual(row['metadata']['reply'], '做完了')
        self.assertEqual(row['phase'], '写汇报')

    def test_failure_reason_is_preserved_in_the_execution(self):
        self.chat.retry_waits = ()
        self.member.send = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('模拟服务断开 <连接>'))
        self.chat.send('@Codex 请回答')
        row = self.chat.progress_state()['members'][0]['last']
        self.assertEqual(row['status'], '失败')
        self.assertIn('模拟服务断开 <连接>', row['metadata']['error'])
        entry, eid = self.take()
        self.chat._timed('codex', '内部调用也可能失败', free=False)
        self.assertIn('模拟服务断开 <连接>', json.loads(progress.get(self.chat.net, eid)['metadata'])['error'])
        self.chat._free('codex', entry)

    def test_wake_disconnect_ends_the_execution_and_explains_it_without_replay(self):
        problem = progress.WakeTurnInterrupted('Codex 连接已关闭，没有收到本轮完成确认。')
        self.chat.retry_waits = (0, 0)
        with patch.object(self.member, 'send', side_effect=problem) as send:
            self.chat.send('@Codex 请回答')
        send.assert_called_once()
        row = self.chat.progress_state()['members'][0]['last']
        self.assertEqual(row['status'], '失败')
        self.assertIsNotNone(row['ended'])
        self.assertIsNone(row['pulse'])
        self.assertEqual(row['metadata']['error'], str(problem))
        self.assertTrue(any(k == 'error' and '唤醒后' in d['text'] for k, d in self.events))

    def test_finished_interjection_falls_back_without_queuing_or_duplicate_delivery(self):
        entry, eid = self.take()
        self.chat._free('codex', entry)
        app = WebApp(self.chat)
        body = {'member': 'codex', 'execution': eid, 'text': '普通消息全文', 'request_id': 'finished'}
        for _ in range(2):
            result = app.act('progress_interject', body)
            self.assertEqual((result['status'], result['member']), ('普通消息', 'codex'))
            self.assertEqual(result['notice'], '她已经做完了，作为普通消息发给她')
        self.assertFalse(self.chat.progress_state()['inbox'])
        self.assertFalse(self.member.prompts)
        later, _ = self.take()
        self.assertEqual(app.act('progress_interject', body)['status'], '普通消息')
        self.chat._free('codex', later)

    def test_finished_interjection_pins_its_original_project_lane_and_member_only_for_this_send(self):
        chat, app = self.chat, WebApp(self.chat)
        other = self.root / 'other'
        other.mkdir()
        for original in (str(self.project), ''):
            with self.subTest(original=original):
                chat.set_project(original)
                entry, eid = self.take()
                progress.metadata(chat.net, eid, lane='原来的附栏')
                chat.set_project(other)
                chat._free('codex', entry)
                body = dict(text='补充', member='codex', execution=eid)
                self.assertEqual(app.act('progress_interject', body)['status'], '普通消息')
                seen = []
                with patch.object(chat, '_space_thread', side_effect=lambda fn, **kw: fn()), \
                     patch.object(chat, 'send', side_effect=lambda text, **kw: seen.append(
                         (chat.project(), kw.get('lane'), kw.get('targets'), kw.get('talking_to')))):
                    app.act('send', dict(body, interjection=eid, targets=['claude'], lane='别处',
                                         project=chat.find_project(str(self.project))['id']))
                self.assertEqual(seen, [(original, '原来的附栏', ['codex'], 'codex')])
                self.assertEqual(chat.project(), str(other))

    def test_finished_interjection_retries_file_save_before_taking_idle_member(self):
        self.check_finished_interjection_retry(busy=False)

    def test_finished_interjection_retries_file_save_before_queuing_for_busy_member(self):
        self.check_finished_interjection_retry(busy=True)

    def check_finished_interjection_retry(self, busy):
        chat, app = self.chat, WebApp(self.chat)
        entry, eid = self.take()
        progress.metadata(chat.net, eid, lane='原附栏')
        ids = [app.upload('同名.txt', data, interjection_draft='mine')['id'] for data in (b'first', b'second')]
        body = dict(member='codex', execution=eid, text='补充两份资料', request_id='finished-files',
                    interjection_draft='mine', attachments=ids, space=chat.space_id)
        chat._free('codex', entry)
        other = self.root / 'other'
        other.mkdir()
        chat.set_project(other)
        if busy:
            active, _ = self.take()
        write = pathlib.Path.write_bytes

        def fail_second(path, data):
            if path.name.endswith('_2_同名.txt.mna'):
                raise OSError('模拟第二件写入失败')
            return write(path, data)

        def send():
            self.assertEqual(app.act('progress_interject', body)['status'], '普通消息')
            app.act('send', dict(body, interjection=eid, lane='别处', targets=['claude']))

        def originals():
            return [r[0] for r in chat.net.db.execute("SELECT id FROM originals WHERE speaker='user' AND lane='原附栏'")]

        # Both retries have been accepted by the window before either worker can claim the member.
        workers = []
        with patch.object(chat, '_space_thread', side_effect=lambda fn, *args, **kw: workers.append(lambda: fn(*args))):
            with patch.object(pathlib.Path, 'write_bytes', fail_second):
                send()
                workers.pop(0)()
            failure, = [e['data'] for e in app.hub.recent if e['kind'] == 'failed']
            self.assertIn('模拟第二件写入失败', failure['text'])
            self.assertFalse(failure['recorded'])
            self.assertEqual(failure['request_id'], body['request_id'])
            self.assertIs(chat.busy.get('codex'), active if busy else None)
            self.assertFalse(chat.lane_waiting('codex'))
            self.assertFalse(self.member.prompts)
            self.assertEqual([app.uploads[key].raw for key in ids], [b'first', b'second'])
            self.assertEqual(originals(), [])
            self.assertFalse(chat.history('原附栏')[0])
            self.assertFalse(list((chat.net.folder / 'attachments').glob('*.mna')))
            with self.assertRaisesRegex(ValueError, '发送编号'):
                app.act('send', dict(body, interjection=eid, attachments=ids[::-1]))
            with self.assertRaisesRegex(ValueError, '发送编号'):
                app.act('send', dict(body, interjection=eid, text='另一条消息'))
            send()
            send()
            start = threading.Barrier(2, timeout=5)

            def retry(work):
                start.wait()
                work()

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(retry, (workers.pop(0), workers.pop(0))))
            uid, = originals()
            self.assertEqual(chat.read_file(uid, 1), ('同名.txt', b'first'))
            self.assertEqual([e['data'] for e in app.hub.recent if e['kind'] == 'failed'], [failure])
            if busy:
                self.assertIs(chat.busy['codex'], active)
                self.assertFalse(self.member.prompts)
                self.assertEqual([item['user_id'] for item in chat.lane_waiting('codex')], [uid])
                chat._free('codex', active)
                workers.pop(0)()
        self.assertFalse(workers)
        self.assertFalse(chat.busy)
        self.assertFalse(chat.lane_waiting('codex'))
        self.assertEqual(originals(), [uid])
        self.assertEqual(chat.read_file(uid, 2), ('同名.txt', b'second'))
        self.assertFalse(app.uploads)
        self.assertFalse(app.interjection_sends)
        self.assertEqual([e['data']['id'] for e in app.hub.recent if e['kind'] == 'user'], [uid])
        sent, = [run for run in chat.progress_state()['executions'] if run['user_id'] == uid]
        self.assertEqual((sent['member'], sent['project']), ('codex', str(self.project)))
        self.assertEqual(chat.project(), str(other))
        prompt, = self.member.prompts
        self.assertIn('first', prompt)
        self.assertIn('second', prompt)
        self.assertEqual(prompt.count(body['text']), 1)
        self.assertFalse(chat.members['claude'].prompts)

    def test_finished_interjection_cancel_after_save_failure_releases_retry_with_uploads(self):
        chat, app = self.chat, WebApp(self.chat)
        entry, eid = self.take()
        chat._free('codex', entry)
        ids = [app.upload(name, b'content', interjection_draft='mine')['id'] for name in ('甲.txt', '乙.txt')]
        body = dict(space=chat.space_id, member='codex', interjection=eid, request_id='cancel', text='没发出的旧稿',
                    interjection_draft='mine', attachments=ids)
        before = chat.transcript()
        with patch.object(chat, '_space_thread', side_effect=lambda fn, **kw: fn()), \
                patch.object(chat, '_keep_attachments', side_effect=OSError('保存失败')):
            app.act('send', body)
        self.assertTrue(app.interjection_sends)
        app.window_action('progress_discard_uploads', dict(body, attachments=ids[1:]))
        self.assertFalse(app.interjection_sends)
        self.assertEqual(list(app.uploads), ids[:1])
        app.window_action('progress_discard_uploads', body)
        self.assertFalse(app.uploads)
        self.assertFalse(self.member.prompts)
        self.assertEqual(chat.transcript(), before)
        chat.send('另问一件事', targets=['codex'])
        self.assertNotIn(body['text'], self.member.prompts[0])
        reopened = MemoryNet(chat.net.folder, read_only=True)
        self.addCleanup(reopened.close)
        self.assertFalse(reopened.recovered)
        for original in reopened.care_recent_originals(10):
            self.assertNotIn(body['text'], reopened.care_original_text(original))

    def test_finished_interjection_edit_after_failure_only_records_the_final_draft(self):
        chat, app = self.chat, WebApp(self.chat)
        entry, eid = self.take()
        chat._free('codex', entry)
        ids = [app.upload(name, data, interjection_draft='mine')['id']
               for name, data in [('去掉.txt', b'discarded'), ('留下.txt', b'kept')]]
        body = dict(space=chat.space_id, member='codex', interjection=eid, request_id='first',
                    interjection_draft='mine', attachments=ids, text='这段不该发出去')
        with patch.object(chat, '_space_thread', side_effect=lambda fn, **kw: fn()):
            with patch.object(chat, '_keep_attachments', side_effect=OSError('保存失败')):
                app.act('send', body)
            app.window_action('progress_discard_uploads', dict(body, attachments=ids[:1]))
            app.act('send', dict(body, request_id='edited', text='只发修改稿', attachments=ids[1:]))
        prompt, = self.member.prompts
        self.assertNotIn(body['text'], prompt)
        self.assertEqual(prompt.count('只发修改稿'), 1)
        self.assertNotIn('discarded', prompt)
        self.assertIn('kept', prompt)
        self.assertEqual([text for member, text in chat.transcript() if member is None],
                         ['修复界面', '只发修改稿\n（附件：留下.txt）'])
        self.assertFalse(app.interjection_sends)
        self.assertFalse(app.uploads)

    def test_finished_interjection_rolls_back_partial_binding_and_failed_original_write(self):
        from memorynet import net

        chat, app = self.chat, WebApp(self.chat)
        entry, eid = self.take()
        chat._free('codex', entry)
        ids = [app.upload('同名.txt', data, interjection_draft='mine')['id'] for data in (b'first', b'second')]
        body = dict(space=chat.space_id, member='codex', interjection=eid, request_id='bind',
                    interjection_draft='mine', attachments=ids, text='提交失败的内容')
        rename = pathlib.Path.rename

        def fail_second(path, target):
            if target.name.endswith('_2_同名.txt.mna'):
                raise OSError('关联第二件失败')
            return rename(path, target)

        def fail_hook(*args):
            raise OSError('附栏登记失败')

        before = chat.transcript()
        with patch.object(chat, '_space_thread', side_effect=lambda fn, **kw: fn()):
            for error, fault in [('关联第二件失败', patch.object(pathlib.Path, 'rename', fail_second)),
                                 ('记录失败', patch.object(chat.net.originals, 'flush', side_effect=OSError('记录失败'))),
                                 ('附栏登记失败', patch.object(net, 'RECORD_HOOKS', [*net.RECORD_HOOKS, fail_hook]))]:
                with self.subTest(error=error), fault:
                    app.act('send', body)
                    failure = [e['data'] for e in app.hub.recent if e['kind'] == 'failed'][-1]
                    self.assertEqual((failure['text'], failure['recorded']), (error, False))
                    self.assertEqual(chat.transcript(), before)
                    self.assertFalse(list((chat.net.folder / 'attachments').iterdir()))
                    self.assertEqual(list(app.uploads), ids)
                    self.assertFalse(chat.busy or chat.lane_waiting('codex') or self.member.prompts)
                    reopened = MemoryNet(chat.net.folder, read_only=True)
                    self.addCleanup(reopened.close)
                    self.assertEqual(reopened.recovered, 0)
        chat.send('普通消息', targets=['codex'])
        self.assertNotIn(body['text'], self.member.prompts[0])
        self.assertNotIn(body['text'], chat.net.originals.raw(0).decode())
        self.assertFalse(chat.files_for(entry['since'] + 1))

    def test_finished_interjection_rechecks_removed_project_before_dispatch_without_consuming_files(self):
        chat, app = self.chat, WebApp(self.chat)
        entry, eid = self.take()
        chat._free('codex', entry)
        key = app.upload('补充.txt', b'one')['id']
        body = dict(member='codex', execution=eid, attachments=[key])
        self.assertEqual(app.act('progress_interject', body)['status'], '普通消息')
        chat.remove_project(str(self.project))
        with patch.object(chat, '_space_thread') as start:
            for action in ('send', 'progress_interject'):
                with self.assertRaisesRegex(ValueError, '原项目'):
                    app.act(action, dict(body, interjection=eid))
            start.assert_not_called()
        self.assertIn(key, app.uploads)

    def test_interjection_uploads_have_separate_budgets_and_only_release_their_own_draft(self):
        app = WebApp(self.chat)
        entry, eid = self.take()
        first = app.upload('满.txt', b'x' * 2000, interjection_draft='first')
        self.assertEqual(first['chars'], 2000)
        extra = app.upload('短.txt', b'abc', interjection_draft='first')
        self.assertEqual(extra['chars'], 0)
        other = app.upload('短.txt', b'abc', interjection_draft='second')
        ordinary = app.upload('短.txt', b'abc')
        self.assertEqual((other['chars'], ordinary['chars']), (3, 3))
        body = dict(space=self.chat.space_id, interjection_draft='first', attachments=[first['id']])
        app.window_action('progress_discard_uploads', dict(body, space='elsewhere'))
        self.assertIn(first['id'], app.uploads)
        with self.assertRaises(ValueError):
            app.act('progress_interject', dict(body, member='codex', execution=eid, attachments=[other['id']]))
        app.act('progress_interject', dict(body, member='codex', execution=eid, request_id='kept'))
        self.chat._cancel('codex').set()
        self.chat._free('codex', entry)
        for _ in range(2):
            app.window_action('progress_discard_uploads', dict(body, attachments=[
                f['id'] for f in (first, extra, other, ordinary)]))
        for uploads in (app.uploads, app.upload_spaces):
            self.assertEqual(set(uploads), {other['id'], ordinary['id']})
        self.assertEqual(self.chat.progress_state()['inbox'][0]['status'], '待确认')
        data, = self.chat.net.db.execute('SELECT data FROM progress_inbox_files').fetchone()
        self.assertEqual(self.chat.net.protector.open(data), b'x' * 2000)
        self.assertEqual(app.upload('短.txt', b'abc', interjection_draft='first')['chars'], 3)

    def test_interjection_second_archive_write_failure_never_replays_acknowledged_words(self):
        from memorynet.attachments import from_bytes
        from memorynet.progress_control import Inbox
        chat = self.chat
        entry, eid = self.take()
        inbox = Inbox(chat, chat.net, 'codex', eid, entry)
        chat.interject('codex', eid, '只收一次', 'heard', uploads={
            'a': from_bytes('同名.txt', b'one'), 'b': from_bytes('同名.txt', b'two')})
        write = pathlib.Path.write_bytes

        def fail_second(path, data):
            if path.name.endswith('_2_同名.txt.mna'):
                raise OSError('模拟第二个附件写入失败')
            return write(path, data)

        with patch.object(pathlib.Path, 'write_bytes', fail_second):
            inbox.delivered(['heard'])
            self.assertFalse(inbox.take())
            row, = chat.progress_state()['inbox']
            self.assertTrue(row['user_id'])
            self.assertEqual(row['status'], '已送达待保存')
            self.assertEqual(chat.net.db.execute('SELECT count(data) FROM progress_inbox_files').fetchone()[0], 2)
        with patch.object(chat, '_space_thread') as start:
            chat._free('codex', entry)
            chat._deliver_interjection('codex')
            start.assert_not_called()
        self.assertEqual(len(chat.transcript()), 2)
        self.assertEqual([d['id'] for k, d in self.events if k == 'user' and d.get('request_id') == 'heard'], [row['user_id']])
        self.assertEqual(chat.read_file(row['user_id'], 1), ('同名.txt', b'one'))
        self.assertEqual(chat.read_file(row['user_id'], 2), ('同名.txt', b'two'))
        self.assertEqual(chat.net.db.execute('SELECT count(data) FROM progress_inbox_files').fetchone()[0], 0)

    def test_deferred_interjection_reuses_record_and_completes_files_before_first_dispatch(self):
        from memorynet.attachments import from_bytes
        chat = self.chat
        entry, eid = self.take()
        chat.interject('codex', eid, '轮后再说', 'later', uploads={
            'a': from_bytes('甲.txt', b'one'), 'b': from_bytes('乙.txt', b'two')})
        with patch.object(chat, '_keep_attachments', side_effect=OSError('模拟保存失败')):
            chat._free('codex', entry)
        row, = chat.progress_state()['inbox']
        self.assertTrue(row['user_id'])
        self.assertEqual(row['status'], '待确认')
        self.assertFalse(self.member.prompts)
        done = threading.Event()
        chat.on_event = lambda k, d: done.set() if k == 'interjection_done' else None
        chat.resolve_interjection('later')
        self.assertTrue(done.wait(8))
        self.assertEqual(len(self.member.prompts), 1)
        self.assertEqual(chat.net.db.execute("SELECT count(*) FROM originals WHERE speaker='user'").fetchone()[0], 2)
        self.assertEqual(chat.read_file(row['user_id'], 1), ('甲.txt', b'one'))
        self.assertEqual(chat.read_file(row['user_id'], 2), ('乙.txt', b'two'))

    def test_received_interjection_reopens_for_save_only_even_after_a_persistent_failure(self):
        from memorynet.attachments import from_bytes
        from memorynet.progress_control import Inbox
        chat = self.chat
        entry, eid = self.take()
        chat.interject('codex', eid, '记在原栏', 'saved', uploads={'a': from_bytes('原件.txt', b'abc')})
        chat.interject('codex', eid, '一起收到', 'next', uploads={'b': from_bytes('另一件.txt', b'def')})
        with patch.object(chat, '_keep_files', side_effect=OSError('模拟空间不足')):
            inbox = Inbox(chat, chat.net, 'codex', eid, entry)
            inbox.delivered(['saved', 'next', 'saved'])
            self.assertFalse(inbox.take())
            chat._free('codex', entry)
        ids = dict(chat.net.db.execute('SELECT id,user_id FROM progress_inbox'))
        chat.close()
        reopened = GroupChat(spaces=Spaces(self.root / 'app'), members={'codex': self.member},
                             models=FakeModels(), autosave_seconds=3600)
        self.addCleanup(reopened.close)
        app = WebApp(reopened)
        self.assertEqual({r['id']: r['user_id'] for r in reopened.progress_state()['inbox']}, ids)
        with patch.object(reopened, '_space_thread') as start:
            for rid in ('saved', 'next'):
                with self.assertRaises(ValueError):
                    app.act('progress_inbox', {'id': rid})
                for _ in range(2):
                    app.act('progress_inbox', {'id': rid, 'save_only': True})
            start.assert_not_called()
        self.assertEqual(reopened.read_file(ids['saved'], 1), ('原件.txt', b'abc'))
        self.assertEqual(reopened.read_file(ids['next'], 1), ('另一件.txt', b'def'))
        self.assertEqual(len(reopened.transcript()), 3)
        self.assertFalse(reopened.progress_state()['inbox'])
        self.assertFalse(self.member.prompts)

    def test_stop_can_be_undone_and_requires_the_same_live_execution(self):
        entry, eid = self.take()
        with patch('memorynet.progress_control.threading.Timer') as timer:
            result = self.chat.stop_execution(eid)
            timer.assert_called_once()
            self.assertEqual(timer.call_args.args[0], 5)
            self.assertFalse(self.chat._cancel('codex').is_set())
            self.assertIsNotNone(result['deadline'])
            self.chat.stop_execution(eid, undo=True)
            timer.return_value.cancel.assert_called_once()
            self.assertIsNone(progress.get(self.chat.net, eid)['stop_deadline'])
        with patch.object(self.chat, 'stop_round') as stop:
            progress.update(self.chat.net, eid, stop_deadline=time.time() - 1)
            self.chat._free('codex', entry)
            later, later_id = self.take()
            self.chat._stop_execution_due(self.chat.net, 'codex', eid)
            stop.assert_not_called()
            self.assertNotEqual(eid, later_id)
            with self.assertRaises(ValueError):
                self.chat.stop_execution(eid)

    def test_early_stop_timer_arms_again_for_the_same_execution(self):
        entry, eid = self.take()
        progress.update(self.chat.net, eid, stop_deadline=time.time() + 1)
        with patch('memorynet.progress_control.threading.Timer') as timer:
            self.chat._stop_execution_due(self.chat.net, 'codex', eid)
            timer.assert_called_once()
            seconds, _callback, args = timer.call_args.args
            self.assertGreater(seconds, 0)
            self.assertEqual(args, (self.chat.net, 'codex', eid))
            self.assertFalse(self.chat._cancel('codex').is_set())
            self.chat._free('codex', entry)

    def test_due_stop_is_stopping_until_worker_releases(self):
        entry, eid = self.take()
        progress.update(self.chat.net, eid, stop_deadline=time.time() - 1)
        self.chat._stop_execution_due(self.chat.net, 'codex', eid)
        self.assertTrue(self.chat._cancel('codex').is_set())
        self.assertEqual(progress.get(self.chat.net, eid)['status'], '正在停止')
        self.chat._free('codex', entry)
        self.assertEqual(progress.get(self.chat.net, eid)['status'], '已停止')

    def test_second_stop_click_stops_the_same_execution_without_waiting_for_the_timer(self):
        entry, eid = self.take()
        with patch('memorynet.progress_control.threading.Timer') as timer:
            self.assertIsNotNone(self.chat.stop_execution(eid)['deadline'])
            self.assertFalse(self.chat._cancel('codex').is_set())
            self.assertIsNone(self.chat.stop_execution(eid)['deadline'])
            self.assertTrue(self.chat._cancel('codex').is_set())
            self.assertEqual(progress.get(self.chat.net, eid)['status'], '正在停止')
            timer.return_value.cancel.assert_called_once()
            self.chat.stop_execution(eid)
            timer.assert_called_once()
        self.chat._free('codex', entry)

    def test_immediate_stop_or_shutdown_cancels_pending_countdown(self):
        entry, eid = self.take()
        with patch('memorynet.progress_control.threading.Timer') as timer:
            self.chat.stop_execution(eid)
            self.chat.stop_round('codex')
            timer.return_value.cancel.assert_called_once()
            self.assertIsNone(progress.get(self.chat.net, eid)['stop_deadline'])
            self.assertNotIn('stop_timer', entry)

    def test_real_five_second_countdown_does_not_stop_early(self):
        entry, eid = self.take()
        self.chat.stop_execution(eid)
        self.assertFalse(self.chat._cancel('codex').wait(4))
        self.assertTrue(self.chat._cancel('codex').wait(5))
        self.assertEqual(progress.get(self.chat.net, eid)['status'], '正在停止')
        self.chat._free('codex', entry)
        self.assertEqual(progress.get(self.chat.net, eid)['status'], '已停止')

    def test_waiting_for_a_predecessor_does_not_age_the_next_members_work(self):
        chat = self.chat
        uid = chat.net.record('user', '分两步做')
        wall, slept = time.time(), 0
        plan = [{'成员': 'claude', '做什么': '准备', '只读': True},
                {'成员': 'codex', '做什么': '核对', '只读': True, '等谁': ['claude']}]

        def check_round(*args, **kwargs):
            nonlocal wall
            progress.metadata(chat.net, eid, call_started=wall)
            wall += 4
            task = next(m['execution'] for m in chat.progress_state()['members'] if m['member'] == 'codex')
            self.assertEqual((task['seconds'], task['phase_seconds'], task['inactive_seconds']), (4, 4, 4))
            self.assertEqual(task['pulse'], {'kind': 'model', 'seconds': 4})
            progress.update(chat.net, eid, reply_id=123)
            job['ok'] = True

        with patch.object(time, 'time', side_effect=lambda: wall), \
                patch.object(progress.task_clock, 'sleep_seconds', side_effect=lambda: slept), \
                patch.object(chat, '_space_thread'), patch.object(chat, '_round', side_effect=check_round):
            chat._offer_assignments(plan, ['claude', 'codex'], '分两步做', uid, delegated=True)
            first, job = chat.assignment_jobs
            eid = job['execution_id']
            slept = 600
            wall += 58 * 60 + slept
            first['ok'] = True
            chat._finish_assignment(first)
            chat.continue_build('codex', '分两步做', '核对', uid, job=job)
            timing = progress.reply_timing(chat.net, 123)
            self.assertEqual((timing['seconds'], timing['queue_seconds']), (4, 58 * 60))
            now = datetime.datetime.fromtimestamp(wall)
            stats = dashboard.duration_stats(chat.net, now - datetime.timedelta(hours=2), now)
            self.assertEqual(stats['total']['chat'], {'n': 1, 'seconds': 4})

    def test_file_wait_shows_just_this_wait_and_preserves_work_before_it(self):
        chat = self.chat
        wall, slept = time.time(), 0

        def release(_):
            nonlocal wall, slept
            slept += 300
            wall += 322
            card = next(m for m in chat.progress_state()['members'] if m['member'] == 'codex')
            self.assertTrue(card['waits'])
            self.assertEqual(card['execution']['seconds'], 22)
            chat._release_claim('claude')

        with patch.object(time, 'time', side_effect=lambda: wall), \
                patch.object(progress.task_clock, 'sleep_seconds', side_effect=lambda: slept), \
                patch.object(chat._cancel('codex'), 'wait', side_effect=release):
            _, eid = self.take()
            progress.record(chat.net, eid, '了解情况', '读项目')
            for _ in range(2):
                wall += 3
                chat.file_claims['claude'] = ['a.py']
                chat.claim_roots['claude'] = chat.project_key(self.project)
                self.assertEqual(chat._claim_builder('codex', ['a.py'], wait=True), 'codex')
                chat._release_claim('codex')
            wall += 4
            progress.update(chat.net, eid, reply_id=123)
            progress.finish(chat.net, eid, '完成')
            timing = progress.reply_timing(chat.net, 123)
            self.assertEqual((timing['seconds'], timing['queue_seconds'], timing['segments'][0]['seconds']), (10, 44, 10))

    def test_file_queue_reports_only_the_conflicting_files(self):
        entry, eid = self.take()
        self.chat.file_claims['claude'] = ['b.py']
        self.chat.claim_roots['claude'] = self.chat.project_key(self.project)
        self.assertIsNone(self.chat._claim_builder('codex', ['a.py', 'b.py'], wait=False))
        self.assertEqual(entry['progress_waits'][0]['files'], ['b.py'])
        self.assertEqual(entry['progress_waits'][0]['holder'], 'claude')
        self.assertIn('queue_seconds', json.loads(progress.get(self.chat.net, eid)['metadata']))
        self.chat._release_claim('claude')

    def test_interjection_is_targeted_deferred_and_idempotent_without_catchup_duplication(self):
        self.member.block = True
        done = threading.Event()
        original_events = self.chat.on_event
        def event(kind, data):
            original_events(kind, data)
            if kind == 'interjection_done':
                done.set()
        self.chat.on_event = event
        worker = threading.Thread(target=lambda: self.chat.send('@Codex 看代码'))
        worker.start()
        self.assertTrue(self.member.entered.wait(5))
        eid = self.chat.busy['codex']['execution_id']
        result = self.chat.interject('codex', eid, '补上这个要求', 'request-1')
        self.assertEqual(result, self.chat.interject('codex', eid, '补上这个要求', 'request-1'))
        self.assertEqual(len(self.member.prompts), 1)
        self.assertEqual(len(self.chat.transcript()), 1)
        self.member.gate.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertTrue(done.wait(5))
        self.assertEqual(len(self.member.prompts), 2)
        self.assertIn('补上这个要求', self.member.prompts[1])
        self.assertFalse(self.chat.members['claude'].prompts)
        self.assertEqual(self.chat.net.db.execute('SELECT status FROM progress_inbox').fetchone()[0], '已送达')
        self.assertFalse(any(k == 'catchup_start' for k, _ in self.events))

    def test_interjection_files_survive_stop_and_explicit_resend(self):
        from tests.test_attachments import PNG
        entry, eid = self.take()
        app = WebApp(self.chat)
        ids = [app.upload('参考.png', PNG)['id'], app.upload('要求.txt', '保留中文'.encode())['id']]
        body = dict(member='codex', execution=eid, attachments=ids, request_id='with-files')
        queued = app.act('progress_interject', body)
        self.assertEqual(queued['status'], '排队中')
        self.assertEqual(queued, app.act('progress_interject', body))
        self.assertFalse(set(ids) & app.uploads.keys())
        with self.assertRaises(ValueError):
            app.act('progress_interject', dict(body, attachments=ids[:1]))
        progress.finish(self.chat.net, eid, '已停止')
        self.chat.busy.pop('codex')
        self.chat._deliver_interjection('codex')
        row, = self.chat.progress_state()['inbox']
        self.assertEqual(row['status'], '待确认')
        self.assertEqual(row['files'], [{'name': '参考.png', 'image': True}, {'name': '要求.txt', 'image': False}])
        self.assertEqual(len(self.chat.transcript()), 1)
        reopened = WebApp(self.chat)
        done = threading.Event()
        self.chat.on_event = lambda k, d: done.set() if k == 'interjection_done' else self.events.append((k, d))
        with patch.object(self.member, 'send', wraps=self.member.send) as sent:
            reopened.act('progress_inbox', {'id': 'with-files'})
            self.assertTrue(done.wait(8))
            self.assertEqual(sent.call_args.kwargs['images'], [('参考.png', PNG, 'png')])
        self.assertIn('保留中文', self.member.prompts[-1])
        user, = [d for k, d in self.events if k == 'user' and d.get('request_id') == 'with-files']
        self.assertEqual(user['files'], ['参考.png', '要求.txt'])
        self.assertEqual(self.chat.read_file(user['id'], 1), ('参考.png', PNG))
        self.assertEqual(self.chat.read_file(user['id'], 2), ('要求.txt', '保留中文'.encode()))

    def test_interjection_rejects_lost_and_foreign_uploads_and_preserves_fallback(self):
        entry, eid = self.take()
        app = WebApp(self.chat)
        key = app.upload('要求.txt', b'do this')['id']
        body = dict(member='codex', execution=eid, text='注意', attachments=[key])
        app.upload_spaces[key] = 'elsewhere'
        with self.assertRaises(ValueError):
            app.act('progress_interject', body)
        app.upload_spaces[key] = self.chat.space_id
        with self.assertRaises(ValueError):
            app.act('progress_interject', dict(body, attachments=[key, 'missing']))
        self.assertFalse(self.chat.progress_state()['inbox'])
        self.chat._free('codex', entry)
        self.assertEqual(app.act('progress_interject', body)['status'], '普通消息')
        self.assertIn(key, app.uploads)

    def test_stopped_interjection_needs_confirmation_and_never_reaches_later_round(self):
        entry, eid = self.take()
        self.chat.interject('codex', eid, '原任务的补充', 'stopped-request')
        progress.update(self.chat.net, eid, stop_deadline=time.time() - 1)
        self.chat._stop_execution_due(self.chat.net, 'codex', eid)
        self.assertEqual(self.chat.progress_state()['inbox'][0]['status'], '待确认')
        self.chat._free('codex', entry)
        self.assertEqual(self.chat.progress_state()['inbox'][0]['status'], '待确认')
        self.chat._cancel('codex').clear()
        later, _ = self.take()
        with patch.object(self.chat, '_space_thread') as worker:
            self.chat._free('codex', later)
            worker.assert_not_called()
        self.assertEqual(self.chat.progress_state()['inbox'][0]['status'], '待确认')
        self.assertEqual(len(self.chat.transcript()), 2)
        self.assertFalse(self.member.prompts)

    def test_delivery_checks_original_execution_even_if_stop_did_not_free_it(self):
        entry, eid = self.take()
        self.chat.interject('codex', eid, '原任务的补充', 'orphan-request')
        progress.finish(self.chat.net, eid, '已停止')
        self.chat.busy.pop('codex')
        with patch.object(self.chat, '_space_thread') as worker:
            self.chat._deliver_interjection('codex')
            worker.assert_not_called()
        self.assertEqual(self.chat.progress_state()['inbox'][0]['status'], '待确认')
        self.assertEqual(len(self.chat.transcript()), 1)

    def test_resume_reuses_the_build_queue_and_carries_changes_and_checkpoint(self):
        entry, eid = self.take()
        self.member.can_change_files = True
        progress.update(self.chat.net, eid, kind='build')
        progress.metadata(self.chat.net, eid, build={'id': 12, 'before': 'old', 'after': 'new'}, changes={'modified': ['app.js']})
        self.chat._cancel('codex').set()
        self.chat._free('codex', entry)
        with patch.object(self.chat, '_space_thread') as worker:
            result = self.chat.resume_execution(eid)
            self.assertEqual(result['parent'], eid)
            job = self.chat.assignment_jobs[-1]
            self.assertEqual(job['progress_parent'], eid)
            self.assertIn('app.js', worker.call_args.args[2])
            self.assertIn('old', worker.call_args.args[2])
            self.assertIn('修复界面', worker.call_args.args[2])
            with self.assertRaises(ValueError):
                self.chat.resume_execution(eid)

    def test_readonly_resume_keeps_the_original_call_kind(self):
        entry, eid = self.take()
        self.chat._cancel('codex').set()
        self.chat._free('codex', entry)
        with patch.object(self.chat, '_space_thread'):
            self.chat.resume_execution(eid)
        new = self.chat.busy['codex']
        self.chat._taken({'codex': new})
        self.assertEqual(progress.get(self.chat.net, new['execution_id'])['kind'], 'chat')
        self.assertEqual(progress.get(self.chat.net, new['execution_id'])['parent'], eid)
        self.assertFalse(self.chat.assignment_jobs)
        self.chat._free('codex', new)
        with self.assertRaises(ValueError):
            self.chat.resume_execution(eid)

    def test_resume_failed_unbound_chat_keeps_the_full_request_lane_and_picture(self):
        from memorynet.attachments import Attachment
        from tests.test_attachments import PictureListTests

        lane = '画面草稿'
        text = '画面比例' * 60 + '，最后对照参考图。'
        user_id = self.chat.net.record('user', text, lane=lane)
        picture = PictureListTests.png(23)
        self.chat._keep_attachments(user_id, [Attachment('参考.png', picture, 'png')])
        eid = progress.create(self.chat.net, 'codex', '', text[:200], user_id)
        progress.finish(self.chat.net, eid, '失败')
        self.chat.net.record('user', '后来另外说的任务', lane='别的附栏')
        app = WebApp(self.chat)
        ended = threading.Event()
        original_events = self.chat.on_event

        def events(kind, data):
            original_events(kind, data)
            if kind == 'done':
                ended.set()

        self.chat.on_event = events
        with patch.object(self.member, 'send', wraps=self.member.send) as send:
            self.assertEqual(app.act('progress_resume', {'execution': eid})['parent'], eid)
            self.assertTrue(ended.wait(10))
            self.assertIn(text, send.call_args.args[0])
            self.assertEqual(send.call_args.kwargs['images'], [('参考.png', picture, 'png')])
        old = progress.get(self.chat.net, eid)
        resumed = progress.get(self.chat.net, json.loads(old['metadata'])['resumed_execution'])
        self.assertEqual((resumed['kind'], resumed['project'], resumed['user_id']), ('chat', '', user_id))
        self.assertEqual(json.loads(resumed['metadata'])['lane'], lane)
        self.assertEqual(self.chat.project(), str(self.project))
        self.assertFalse(self.chat.assignment_jobs)

    def test_resume_still_rejects_a_project_that_is_no_longer_registered(self):
        user_id = self.chat.net.record('user', '原项目的任务')
        removed = self.root / '未登记的项目'
        removed.mkdir()
        eid = progress.create(self.chat.net, 'codex', str(removed), '旧的项目任务', user_id)
        progress.finish(self.chat.net, eid, '失败')
        with self.assertRaisesRegex(ValueError, '原来的项目已不在清单'):
            self.chat.resume_execution(eid)
        self.assertFalse(self.chat.busy)

    def test_no_space_switch_while_a_resumed_round_still_ends(self):
        """Codex review 2026-11-22: a resumed round frees her before its done and build card; the space held from
        the click to its end (_space_thread), so a switch in between is refused."""
        entry, eid = self.take()
        self.chat._cancel('codex').set()
        self.chat._free('codex', entry)
        other = self.chat.spaces.create('另一空间')['id']
        tried, ended, shown = [], threading.Event(), self.chat.on_event

        def watch(kind, data):
            if kind == 'done':
                try:
                    self.chat.switch_space(other)
                    tried.append('switched')
                except RuntimeError:
                    tried.append('refused')
                ended.set()
            return shown(kind, data)
        self.chat.on_event = watch
        self.chat.resume_execution(eid)
        self.assertTrue(ended.wait(10))
        deadline = time.time() + 10
        while self.chat.space_holds and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(tried, ['refused'])

    def test_dispatched_assignment_is_persisted_before_running_and_retains_stop(self):
        self.member.can_change_files = True
        user_id = self.chat.net.record('user', '修复界面')
        with patch.object(self.chat, '_offer_build'):
            self.chat._offer_assignments([{'成员': 'codex', '做什么': '修复界面', '文件': ['app.js']}],
                                          ['codex'], '修复界面', user_id)
        job = self.chat.assignment_jobs[0]
        row = progress.get(self.chat.net, job['execution_id'])
        self.assertEqual(row['status'], '派出去')
        self.assertEqual(json.loads(row['metadata'])['claimed_files'], ['app.js'])
        job['stopped'].set()
        self.chat._finish_assignment(job)
        self.assertEqual(progress.get(self.chat.net, row['id'])['status'], '已停止')
        self.assertEqual(progress.view(self.chat.net, progress.get(self.chat.net, row['id']))['seconds'], 0)

    def test_registered_review_links_completed_execution_without_claiming_approval(self):
        entry, eid = self.take()
        self.chat._free('codex', entry)
        with patch.object(self.chat, '_deliver_calls'):
            self.chat._take_call('codex', 'claude', '审核界面', context={'kind': 'review', 'parent': eid})
        row = progress.view(self.chat.net, progress.get(self.chat.net, eid))
        self.assertEqual(row['phase'], '交审核')
        self.assertEqual(row['task_status'], '审核中')
        self.assertEqual(row['metadata']['handoff_target'], 'claude')
        self.assertNotIn('审核通过', json.dumps(row, ensure_ascii=False))

    def test_space_isolation_and_web_controls(self):
        app = WebApp(self.chat)
        entry, eid = self.take()
        with patch('memorynet.progress_control.threading.Timer'):
            app.act('progress_stop', {'execution': eid})
            app.act('progress_stop', {'execution': eid, 'undo': True})
        self.assertEqual(app.act('progress_interject', {'execution': eid, 'member': 'codex', 'text': '新要求'})['status'], '排队中')
        self.assertTrue(app.state()['progress']['inbox'])
        self.chat._cancel('codex').set()
        self.chat._free('codex', entry)
        old = self.chat.space_id
        new = self.chat.spaces.create('另一个空间')['id']
        self.chat.switch_space(new)
        self.assertEqual(self.chat.progress_state()['executions'], [])
        with self.assertRaises(ValueError):
            self.chat.stop_execution(eid)
        self.chat.switch_space(old)
        self.assertEqual(self.chat.progress_state()['inbox'][0]['status'], '待确认')
        self.assertEqual(self.chat.progress_state()['executions'][0]['id'], eid)


class AliveTests(unittest.TestCase):
    """2026-11-12, from the real window: a card said nothing while she thought, showed a temp script as her change,
    and named tools by their code names. Events below have the shapes found in this machine's records."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-progress-alive-')
        self.addCleanup(temp.cleanup)
        self.net = MemoryNet(pathlib.Path(temp.name) / 'space')
        self.addCleanup(self.net.close)

    def view(self, eid, at=None):
        return progress.view(self.net, progress.get(self.net, eid), at=at)

    def through_journal(self, member, source, event, at):
        """The real path: Journal.event strips private content (public_payload) before progress ever sees it."""
        eid = progress.create(self.net, member, 'project', '做一件事', started=0)
        progress.record(self.net, eid, '了解情况', '正在读：a.py', at=1)
        token = progress.CURRENT.set((self.net, member, eid))
        try:
            with patch('memorynet.progress.time.time', return_value=at):
                worklog.Journal(self.net, member, 'project', self.net.turn).event(source, event)
        finally:
            progress.CURRENT.reset(token)
        return eid

    def test_thinking_is_shown_only_as_that_and_how_long_never_what(self):
        # Events as the shells emit them, private content included; the record keeps a thinking block without its
        # content (Claude) and a reasoning item without its type (GPT). Shapes counted in this machine's records 11-12.
        for member, source, event in (
                ('claude', 'claude', {'type': 'stream_event', 'event': {'type': 'content_block_start', 'index': 0,
                                      'content_block': {'type': 'thinking', 'thinking': 'PRIVATE_SENTINEL', 'signature': ''}}}),
                ('claude', 'claude', {'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 0,
                                      'delta': {'type': 'thinking_delta', 'thinking': 'PRIVATE_SENTINEL'}}}),
                ('gpt', 'gpt-stream', {'type': 'response.output_item.added', 'output_index': 0,
                                       'item': {'type': 'reasoning', 'id': 'r', 'summary': [], 'encrypted_content': 'PRIVATE_SENTINEL'}})):
            with self.subTest(member=member, event=event):
                eid = self.through_journal(member, source, event, at=5)
                row = self.view(eid, at=9)
                self.assertEqual(row['pulse'], {'kind': 'think', 'seconds': 4})
                self.assertEqual(row['phase'], '了解情况')  # thinking is no stage of its own
                self.assertEqual(row['inactive_seconds'], 4)
                stored = ' '.join(r[0] for r in self.net.db.execute('SELECT metadata FROM executions WHERE id=?', (eid,)))
                self.assertNotIn('PRIVATE_SENTINEL', stored + json.dumps(row, ensure_ascii=False, default=str))
                # a tool of hers starting after it ends the thinking
                progress.record(self.net, eid, '动手改', '正在改：a.py', {'call_id': 'e'}, at=10)
                self.assertIsNone(self.view(eid, at=11)['pulse'])

    def test_no_private_thinking_is_claimed_where_the_record_keeps_no_trace_of_it(self):
        # Claude's review 11-12: Codex's nulls are turn events (thread.started / turn.started / turn.completed), not
        # reasoning; DeepSeek's reasoning_content is removed before the record. Neither is read as a thinking trace;
        # she still shows as thinking because no tool of hers runs (the next test).
        for member, source, event in (
                ('codex', 'codex', {'type': 'turn.completed', 'usage': {'input_tokens': 1}}),
                ('codex', 'codex', {'type': 'thread.started', 'thread_id': 't'}),
                ('deepseek', 'deepseek-stream', {'choices': [{'delta': {'reasoning_content': 'PRIVATE_SENTINEL'}}]})):
            with self.subTest(member=member, event=event):
                eid = self.through_journal(member, source, event, at=5)
                self.assertEqual(self.view(eid, at=9)['pulse']['kind'], 'model')
                self.assertNotIn('pulse', json.loads(progress.get(self.net, eid)['metadata']))

    def test_every_member_shows_thinking_while_no_tool_of_hers_runs(self):
        # User 2026-11-12: Codex and DeepSeek leave no thinking trace, yet the software knows when it is waiting for the
        # model: between a finished tool and the next action, or before the first one.
        for member, start, done in (
                ('codex', ('codex', {'type': 'item.started', 'item': {'id': 'c', 'type': 'command_execution', 'command': 'python -m unittest'}}),
                          ('codex', {'type': 'item.completed', 'item': {'id': 'c', 'type': 'command_execution', 'command': 'python -m unittest', 'exit_code': 0}})),
                ('deepseek', ('工具调用', {'id': 'r', 'name': 'read_file', 'arguments': '{"path":"a.py"}'}),
                             ('工具结果', {'id': 'r', 'name': 'read_file', 'output': 'x'}))):
            with self.subTest(member=member):
                eid = progress.create(self.net, member, 'project', '做一件事', started=0)
                self.assertEqual(self.view(eid, at=3)['pulse'], {'kind': 'model', 'seconds': 3})  # before the first step
                with patch('memorynet.progress.time.time', return_value=4):
                    progress.observe(self.net, eid, *start)
                self.assertIsNone(self.view(eid, at=9)['pulse'])  # her tool is running: that is what she is doing
                with patch('memorynet.progress.time.time', return_value=10):
                    progress.observe(self.net, eid, *done)
                self.assertEqual(self.view(eid, at=16)['pulse'], {'kind': 'model', 'seconds': 6})
                progress.finish(self.net, eid, '完成')
                self.assertIsNone(self.view(eid)['pulse'])  # an ended task thinks no more

    def test_no_thinking_while_sent_out_or_stopping(self):
        # Claude's review 11-12: a member sent out but waiting her turn, or being stopped, has no model at work.
        for status in ('派出去', '正在停止'):
            with self.subTest(status=status):
                eid = progress.create(self.net, 'codex', 'project', '做一件事', started=0)
                progress.update(self.net, eid, status=status)
                self.assertIsNone(self.view(eid, at=30)['pulse'])

    def test_what_she_says_while_working_is_one_line_and_never_a_report(self):
        eid = progress.create(self.net, 'claude', 'project', '做一件事', started=0)
        progress.record(self.net, eid, '了解情况', '正在读：a.py', at=1)
        progress.observe(self.net, eid, 'claude', {'type': 'assistant', 'message': {'content': [
            {'type': 'text', 'text': '先看了 a.py。\n\n**我先看看 app.js 怎么写的。**'}]}})
        row = self.view(eid)
        self.assertEqual(row['said'], '我先看看 app.js 怎么写的。')
        self.assertEqual(row['pulse']['kind'], 'talk')
        self.assertNotIn('完成', [s['state'] for s in row['segments'][3:]])  # 交付 does not light up
        progress.finish(self.net, eid, '完成')
        self.assertIsNone(self.view(eid)['said'])  # an ended card shows its result, not a passing remark

    def test_scratch_files_outside_the_project_are_not_her_changes(self):
        eid = progress.create(self.net, 'claude', 'project', '做一件事')
        progress.observe(self.net, eid, '开始', {'目录': r'C:\work\proj'})
        progress.observe(self.net, eid, 'claude', {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 'w', 'name': 'Write', 'input': {'file_path': r'C:\Users\a\AppData\Local\Temp\x\serve.py'}}]}})
        row = self.view(eid)
        self.assertEqual(row['observed_files'], [])
        self.assertEqual(row['activity'], '正在写项目外的临时文件：serve.py')
        progress.observe(self.net, eid, 'claude', {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 'e', 'name': 'Edit', 'input': {'file_path': r'C:\work\proj\memorynet\progress.py'}}]}})
        self.assertEqual(self.view(eid)['observed_files'], ['memorynet/progress.py'])

    def test_tools_are_named_in_words(self):
        self.assertEqual(progress.tool_action('mcp__playwright__browser_evaluate', {})[1], '正在用浏览器检查页面')
        self.assertEqual(progress.tool_action('mcp__playwright__browser_take_screenshot', {})[1], '正在给页面截图')
        self.assertEqual(progress.tool_action('ToolSearch', {})[1], '正在找可用的工具')
        # looking at a page or a picture she made is checking (检查), for any kind of task
        self.assertEqual(progress.tool_action('mcp__playwright__browser_take_screenshot', {})[0], '测试')
        self.assertEqual(progress.tool_action('view_image', {'path': 'out.png'})[0], '测试')
        self.assertEqual(progress.tool_action('some_new_tool', {})[1], '正在调用：some_new_tool')
        # Codex records an MCP call as one item naming the tool inside it.
        eid = progress.create(self.net, 'codex', 'project', '做一件事')
        progress.observe(self.net, eid, 'codex', {'type': 'item.started', 'item': {
            'id': 'm', 'type': 'mcp_tool_call', 'server': 'leswi-memory', 'tool': 'memory_search', 'arguments': {'query': 'x'}}})
        row = self.view(eid)
        self.assertEqual((row['phase'], row['activity']), ('了解情况', '正在翻记录'))

    def test_a_stopped_task_can_be_set_aside_but_a_running_one_cannot(self):
        from memorynet import web_progress
        chat = type('Chat', (), {'net': self.net})()
        running = progress.create(self.net, 'codex', 'project', '还在做')
        with self.assertRaises(ValueError):
            web_progress.act(chat, 'progress_dismiss', {'execution': running})
        stopped = progress.create(self.net, 'codex', 'project', '停下了')
        progress.finish(self.net, stopped, '已停止')
        self.assertEqual(web_progress.act(chat, 'progress_dismiss', {'execution': stopped}), {'ok': True})
        row = self.view(stopped)
        self.assertTrue(row['metadata']['dismissed'])
        self.assertEqual((row['status'], row['task_status']), ('已停止', '已停止'))  # only where it is shown changes

    def test_reading_after_a_check_keeps_the_stage_and_only_rework_is_a_new_round(self):
        # User + Claude's review 11-12: 第 N 轮 counts rework. Reading after a check is no rework: the bar stays at
        # 检查 and the line says what she reads; going back to edit is a new round.
        eid = progress.create(self.net, 'codex', 'project', '做一件事', started=0)
        for at, phase in ((1, '了解情况'), (2, '动手改'), (3, '测试'), (4, '了解情况')):
            progress.record(self.net, eid, phase, '读结果' if at == 4 else phase, at=at)
        row = self.view(eid, at=5)
        self.assertEqual([s['state'] for s in row['segments']], ['完成', '完成', '进行中', '未发生'])
        self.assertEqual((row['round'], row['phase'], row['activity']), (1, '测试', '读结果'))
        progress.record(self.net, eid, '动手改', '再改', at=6)
        row = self.view(eid, at=7)
        self.assertEqual([s['state'] for s in row['segments']], ['完成', '进行中', '上一轮', '未发生'])
        self.assertEqual(row['round'], 2)


if __name__ == '__main__':
    unittest.main()
