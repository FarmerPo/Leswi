import concurrent.futures
import json
import os
import subprocess
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.test_build import Base
from memorynet import changes, chat_continuity, gpt_tools, layers, memory_tools, process_tree
from memorynet.chat_continuity import Session
from memorynet.codex_guard import project_read, project_read_approval
from memorynet.connector_deepseek import APIMember, CHAT_MODEL, CHANGE_MODEL
from memorynet.connector_gpt import GPTConnector
from memorynet.gpt_tools import PROJECT_WRITE_TOOLS, ProjectTools


class ProjectGateTests(Base):
    def test_claude_writes_its_own_memory_folder_without_the_project_gate(self):
        memory = self.root / 'work' / 'claude' / 'memory' / 'scope'
        memory.mkdir(parents=True)
        session = object.__new__(Session)
        session._packet = Mock()
        session.memory_dir = memory.resolve()
        gate = Mock()
        gate.claude_tool.return_value = '无法确认项目外的文件，本轮未写入。'

        def check(tool, path):
            session._control({'request_id': 'request', 'request': {'subtype': 'hook_callback',
                'callback_id': 'project_guard', 'input': {'tool_name': tool, 'tool_input': {
                    'file_path': str(path), 'content': 'x', 'old_string': 'a', 'new_string': 'b'}}}}, gate)
            return session._packet.call_args.args[0]['response']['response']['hookSpecificOutput']['permissionDecision']

        self.assertEqual(check('Write', memory / 'note.md'), 'allow')
        self.assertEqual(check('Edit', memory / 'MEMORY.md'), 'allow')
        gate.claude_tool.assert_not_called()
        for tool, path in [('Write', memory / 'run.py'), ('Write', memory / 'deeper' / 'note.md'),
                           ('Write', memory / '..' / 'note.md'), ('Write', memory.parent / 'note.md'),
                           ('PowerShell', memory / 'note.md')]:
            self.assertEqual(check(tool, path), 'deny', (tool, path))
        session.memory_dir = None
        self.assertEqual(check('Write', memory / 'note.md'), 'deny')

    def test_managed_background_keeps_the_foreground_gate_and_command_rewrites(self):
        self.stub_checkpoints()
        chat = self.make({'claude': self.python_cli('claude')})
        entry = chat._register_task('claude', {'project_text': '后台下载并测试'})
        with chat._task_scope({'claude': entry}):
            gate = changes.ProjectGate(chat, 'claude', '')
        session = object.__new__(Session)
        session._packet = Mock()
        session.process = SimpleNamespace(_leswi_job=123)

        def check(shell, command, ident='call'):
            inputs = {'command': command, 'run_in_background': True, 'description': '后台检查'}
            session._control({'request_id': 'request', 'request': {'subtype': 'hook_callback',
                'callback_id': 'project_guard', 'tool_use_id': ident, 'input': {
                    'tool_name': shell, 'tool_input': inputs}}}, gate)
            return session._packet.call_args.args[0]['response']['response']['hookSpecificOutput']

        test = 'python -m unittest tests.test_modes'
        self.assertEqual(check('Bash', test)['permissionDecision'], 'deny')
        chat.set_power('claude', True)
        entry['project_readonly'] = True
        self.assertEqual(check('PowerShell', 'python download.py')['permissionDecision'], 'deny')
        entry.pop('project_readonly')
        self.assertEqual(check('Bash', test, ident=None)['permissionDecision'], 'deny')
        session.process._leswi_job = False
        self.assertEqual(check('Bash', test)['permissionDecision'], 'deny')
        session.process._leswi_job = 123
        with patch.object(gate, 'begin', return_value=(None, {'error': '存档失败'})):
            self.assertIn('存档失败', check('PowerShell', test)['permissionDecisionReason'])
        self.assertIsNone(gate.state)
        gate.problem = ''
        with patch.object(gate, 'begin', wraps=gate.begin) as begin:
            for shell, command, fragment in [('PowerShell', 'python download.py', 'Set-Location -LiteralPath'),
                                              ('Bash', test, '-B -m unittest tests.test_modes'),
                                              ('PowerShell', test, "'-B' '-m' 'unittest'"),
                                              ('Bash', 'python download.py', 'cd -- ')]:
                result = check(shell, command)
                self.assertEqual(result['permissionDecision'], 'allow', result)
                self.assertTrue(result['updatedInput']['run_in_background'])
                self.assertIn(fragment, result['updatedInput']['command'])
                self.assertEqual(result['updatedInput']['description'], '后台检查')
            begin.assert_called_once()
        entry['cancel'].set()
        self.assertEqual(check('PowerShell', test)['permissionDecision'], 'deny')
        gate.finish({})

    def test_unconfirmed_background_stop_does_not_create_an_after_snapshot(self):
        self.stub_checkpoints()
        chat = self.make({'claude': self.python_cli('claude')})
        chat.set_power('claude', True)
        entry = chat._register_task('claude', {'project_text': '后台检查'})
        with chat._task_scope({'claude': entry}):
            gate = changes.ProjectGate(chat, 'claude', '')
            self.assertEqual(gate(), '')
            session = object.__new__(Session)
            session.binding = session.folder = None
            session.background_gate, session.process = gate, Mock()
            with patch.object(chat_continuity, 'kill_tree', return_value=False), \
                    self.assertRaisesRegex(RuntimeError, '无法确认后台命令') as caught:
                session.close()
            outcome = {'error': caught.exception}
            with patch.object(gate.state[0], 'snapshot') as snapshot:
                gate.finish(outcome)
                snapshot.assert_not_called()
            self.assertFalse(chat.writers)
            self.assertNotIn('after', outcome['build'])
            self.assertIn('未建立改后存档', outcome['build']['problem'])

    @unittest.skipUnless(os.name == 'nt', 'Windows process jobs')
    def test_guarded_background_waits_for_the_writer_and_stops_its_tree_before_snapshot(self):
        base = self.python_cli('claude')
        chat = self.make({'claude': base})
        chat.set_power('claude', True)
        # A local CLI stand-in uses the real hook response, shell, Windows process tree and git checkpoints.
        script = r'''
import json, subprocess, sys
def emit(**event):
    print(json.dumps(event), flush=True)
input()
input()
shell = 'PowerShell'
command = ("for ($i=0; $i -lt 200 -and !(Test-Path -LiteralPath ../allow); $i++) { Start-Sleep -Milliseconds 25 }; "
           "Set-Content -LiteralPath done.txt -Value done")
emit(type='control_request', request_id='start', request=dict(subtype='hook_callback',
    callback_id='project_guard', input=dict(tool_name=shell, tool_use_id='call',
    tool_input=dict(command=command, run_in_background=True))))
answer = json.loads(input())['response']['response']['hookSpecificOutput']
if answer['permissionDecision'] != 'allow':
    emit(type='result', is_error=True, result=answer['permissionDecisionReason'])
    sys.exit()
actual = answer['updatedInput']
assert actual['run_in_background']
# An orphan can keep the session's output pipe open even after its parent exits.
proc = subprocess.Popen(['powershell', '-NoProfile', '-NonInteractive', '-Command', actual['command']],
                        stdin=subprocess.DEVNULL, stdout=None if sys.argv[1]=='exit' else subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
emit(type='result', result='stage')
emit(type='user', tool_use_result=dict(backgroundTaskId='job'),
     message=dict(content=[dict(type='tool_result', tool_use_id='call')]))
emit(type='assistant', message=dict(content=[dict(type='text', text='other work')]))
if sys.argv[1] == 'exit':
    sys.exit()
assert proc.wait() == 0
emit(type='system', subtype='task_notification', task_id='job', status='completed')
emit(type='result', result='finished')
input()
'''
        for mode in ('stop', 'exit', 'finish'):
            with self.subTest(mode=mode):
                base.args = lambda *a, **kw: ['-B', '-c', script, mode]
                entry = chat._register_task('claude', {'project_text': '后台检查'})
                chat._taken({'claude': entry})
                with chat._task_scope({'claude': entry}):
                    gate = changes.ProjectGate(chat, 'claude', '')
                    def observe(_source, raw):
                        if 'other work' in raw:
                            self.assertFalse((self.project / 'done.txt').exists())
                            self.assertTrue(chat.writers)
                            if mode == 'stop':
                                chat.stop_execution(entry['execution_id'])
                                chat.stop_execution(entry['execution_id'])
                            elif mode == 'finish':
                                (self.root / 'allow').touch()
                    call = chat_continuity.ChatCall(base, chat.claude_chats, 'test', 1, (), {})
                    prompt = layers.Layered('测试', '', [], '运行', claude_chat=True)
                    outcome = {}
                    try:
                        with patch.object(chat_continuity, 'kill_tree', wraps=process_tree.kill_tree) as stop_tree:
                            outcome['reply'] = call.send(prompt, entry['cancel'], read=str(self.project),
                                                         project_gate=gate, journal=SimpleNamespace(event=observe))
                    except RuntimeError as exc:
                        outcome['error'] = exc
                    finally:
                        self.assertEqual(stop_tree.call_count, 1, outcome)
                        job = stop_tree.call_args.args[0]._leswi_job
                        self.assertEqual(process_tree._job_active(process_tree._job_kernel(), job), 0)
                        gate.finish(outcome)
                        chat._release_task('claude', entry)
                    self.assertFalse(chat.writers)
                    if mode != 'finish':
                        self.assertIn('已停止' if mode == 'stop' else '会话已结束', str(outcome.get('error')))
                        self.assertFalse((self.project / 'done.txt').exists())
                    else:
                        self.assertEqual(outcome.get('reply'), 'finished', outcome)
                        self.assertIn('done.txt', outcome['build']['changes']['added'])
                        self.assertTrue(outcome['build']['after'])
                        gate.state[0].rollback(outcome['build']['before'], outcome['build']['after'])
                        self.assertFalse((self.project / 'done.txt').exists())

    def test_standalone_review_can_test_while_another_member_holds_a_claim(self):
        self.stub_checkpoints()
        chat = self.make({'codex': self.python_cli('codex'), 'claude': self.python_cli('claude'),
                          'gpt': GPTConnector('test-model')})
        chat.set_power('claude', True)
        self.assertEqual(chat._claim_builder('codex', ['readme.txt']), 'codex')
        self.addCleanup(chat._release_claim, 'codex')

        def review(member, prompt, stats, project, show=False):
            self.assertEqual(member, 'claude')
            self.assertIsNone(project)
            self.assertTrue(stats['readonly_round'])
            self.assertNotIn('project_gate', stats)
            self.assertEqual(chat.file_claims, {'codex': ['readme.txt']})
            if os.name == 'nt':
                tools = memory_tools.MemoryTools(chat, member, stats)
                self.assertIn('run_project_tests', {tool['name'] for tool in tools.tools})
            return '复核完成。'

        with (patch.object(chat, '_enter_writer', side_effect=AssertionError('验收拿了写锁')) as writer,
              patch.object(chat, 'converse', side_effect=review) as converse):
            chat._call_round('gpt', 'claude', '独立复核并跑验收测试', 1, chat.space_id, time.time(),
                             {'kind': 'review', 'lane': ''})
        writer.assert_not_called()
        converse.assert_called_once()
        self.assertEqual(chat.net.db.execute("SELECT status FROM executions WHERE kind='review'").fetchone()[0], '完成')

    def test_claude_can_list_large_chat_logs_during_another_members_write(self):
        chat = self.make({member: self.python_cli(member) for member in ('codex', 'claude')})
        chat.set_power('claude', True)
        self.assertEqual(chat._claim_builder('codex', ['readme.txt']), 'codex')
        self.addCleanup(chat._release_claim, 'codex')
        logs = self.root / '.claude' / 'projects'
        logs.mkdir(parents=True)
        with (logs / 'large.jsonl').open('wb') as stream:
            stream.truncate(2 * 1024 * 1024)
        (logs / 'small.jsonl').touch()
        entry = chat._register_task('claude', {'project_text': 'Claude Code 的聊天记录为什么这么大？'})
        expr = "@{N='MB';E={[math]::Round($_.Length/1MB,1)}}"
        rounded = "@{N='MB';E={[int]($_.Length/1MB)}}"
        head = 'Get-ChildItem "$env:USERPROFILE\\.claude\\projects" -Recurse -Filter *.jsonl | Where-Object Length -gt 100MB'
        commands = (f'{head} | Select-Object FullName, {expr}',
                    f'{head} | Sort-Object Length -Descending | Select-Object {rounded},FullName | Format-Table -AutoSize -Wrap')
        with (chat._task_scope({'claude': entry}), patch('pathlib.Path.home', return_value=self.root)):
            gate = changes.ProjectGate(chat, 'claude', '')
            with patch.object(gate, 'begin', return_value=(None, {'error': '写入需要排队'})) as begin:
                for command in commands:
                    update = {}
                    self.assertEqual(gate.claude_tool({'tool_name': 'PowerShell', 'tool_input': {'command': command}}, update), '')
                    self.assertIn('-LiteralPath', update['command'])
                    self.assertIn('-Filter', update['command'])
                    if os.name == 'nt':
                        read = update['command'].replace('-gt 100MB', '-gt 1MB')
                        result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', read],
                                                check=True, capture_output=True, timeout=15)
                        self.assertIn(b'large.jsonl', result.stdout)
                        self.assertNotIn(b'small.jsonl', result.stdout)
                begin.assert_not_called()
                for command in (commands[0] + ' | Remove-Item', commands[0].replace('*.jsonl', '*'),
                                commands[0].replace('\\projects"', '\\other"')):
                    self.assertEqual(gate.claude_tool({'tool_name': 'PowerShell', 'tool_input': {'command': command}}, {}),
                                     '写入需要排队')
                begin.assert_called_once()
        self.assertIsNone(gate.state)

    def test_claude_maximum_power_uses_one_gate_for_different_foreground_commands(self):
        self.stub_checkpoints()
        chat = self.make({'claude': self.python_cli('claude')})
        entry = chat._register_task('claude', {'project_text': '把旧文件夹改名，然后跑检查脚本。'})
        with chat._task_scope({'claude': entry}):
            gate = changes.ProjectGate(chat, 'claude', '')
        command = 'Rename-Item -LiteralPath old -NewName renamed'
        old = self.project / 'old'
        old.mkdir()
        (old / 'sample.txt').write_text('keep', encoding='utf-8')

        def check(tool, raw, **extra):
            update = {}
            reason = gate.claude_tool({'tool_name': tool, 'tool_input': {'command': raw, **extra}}, update)
            return reason, update

        self.assertIn('无法核对写入范围', check('PowerShell', command)[0])
        chat.set_power('claude', True)
        self.assertIn('前台', check('PowerShell', command, run_in_background=True)[0])
        self.assertIsNone(gate.state)
        reason, renamed = check('PowerShell', command)
        self.assertEqual(reason, '')
        self.assertIn(str(self.project.resolve()), renamed['command'])
        self.assertTrue(renamed['command'].endswith(command))
        state = gate.state
        self.assertIsNotNone(state)
        reason, script = check('Bash', 'python tools/check.py')
        self.assertEqual(reason, '')
        self.assertIn('python tools/check.py', script['command'])
        self.assertIs(gate.state, state)
        if os.name == 'nt':
            outside = self.root / 'outside'
            outside.mkdir()
            (outside / 'sample.txt').write_text('outside', encoding='utf-8')
            reason, external = check('PowerShell', f"Rename-Item -LiteralPath '{outside}' -NewName kept")
            self.assertEqual(reason, '')
            subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', renamed['command']],
                           cwd=self.root, check=True, capture_output=True, timeout=15)
            subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', external['command']],
                           cwd=self.root, check=True, capture_output=True, timeout=15)
            self.assertFalse(old.exists())
            self.assertEqual((self.project / 'renamed' / 'sample.txt').read_text(encoding='utf-8'), 'keep')
            self.assertFalse(outside.exists())
            self.assertEqual((self.root / 'kept' / 'sample.txt').read_text(encoding='utf-8'), 'outside')
        entry['cancel'].set()
        self.assertEqual(check('PowerShell', command), ('已停止。', {}))
        gate.finish({})

    def test_claude_maximum_power_does_not_execute_without_a_checkpoint(self):
        chat = self.make({'claude': self.python_cli('claude')})
        chat.set_power('claude', True)
        entry = chat._register_task('claude', {'project_text': '先看看怎么改。'})
        hook = {'tool_name': 'PowerShell', 'tool_input': {'command': 'New-Item -ItemType Directory sample'}}
        with chat._task_scope({'claude': entry}):
            gate = changes.ProjectGate(chat, 'claude', '')
            update = {}
            with patch.object(gate, 'begin', return_value=(None, {'error': '存档失败'})) as begin:
                self.assertIn('存档失败', gate.claude_tool(hook, update))
                begin.assert_called_once()
            self.assertEqual(update, {})
            self.assertIsNone(gate.state)

    def test_version_and_git_log_queries_do_not_open_the_write_gate(self):
        chat = self.make({'claude': self.python_cli('claude')})
        gate = changes.ProjectGate(chat, 'claude', '')
        with patch.object(gpt_tools, 'find_git', return_value='git.exe'), patch.object(gate, 'authorize') as authorize:
            for command, result in (('python --version', "'--version'"), ('git log -1 --oneline', "'-1' '--oneline'")):
                with self.subTest(command=command):
                    update = {}
                    hook = {'tool_name': 'PowerShell', 'tool_input': {'command': command}}
                    self.assertEqual(gate.claude_tool(hook, update), '')
                    self.assertIn(result, update['command'])
            authorize.assert_not_called()
        self.assertIsNone(gpt_tools.git_read_args('git log -1 --oneline > output.txt'))
        self.assertIsNone(gpt_tools.git_read_args('git log --oneline --show-signature'))

    def test_claude_status_uses_the_host_git_query_without_opening_write_gate(self):
        chat = self.make({'claude': self.python_cli('claude')})
        gate = changes.ProjectGate(chat, 'claude', '')
        git_argv = ['git.exe', '-C', self.project.as_posix(), '--no-optional-locks', 'status', '--short']
        session = object.__new__(Session)
        session._packet = Mock()
        with patch.object(gpt_tools, 'git_status_argv', return_value=git_argv) as status, \
                patch.object(gate, 'authorize') as authorize:
            session._control({'request_id': 'guard', 'request': {'subtype': 'hook_callback',
                'callback_id': 'project_guard', 'input': {'tool_name': 'PowerShell', 'tool_input': {
                    'command': 'git status --short', 'description': '查看状态'}}}}, gate)
            result = session._packet.call_args.args[0]['response']['response']['hookSpecificOutput']
            self.assertEqual(result['permissionDecision'], 'allow')
            self.assertEqual(result['updatedInput']['description'], '查看状态')
            self.assertIn("'--no-optional-locks' 'status' '--short'", result['updatedInput']['command'])
            self.assertIsNone(gate.state)
            status.assert_called_once_with(self.project.resolve(), ['--short'])
            authorize.assert_not_called()
            for command in ('git status; git add -A', 'git -c core.fsmonitor=true status', 'git status > result.txt'):
                update = {}
                self.assertIn('无法核对写入范围', gate.claude_tool({'tool_name': 'Bash',
                                                                  'tool_input': {'command': command}}, update))
                self.assertEqual(update, {})

    def test_claude_allow_named_unittests_only_after_authorization_and_checkpoint(self):
        chat = self.make({'claude': self.python_cli('claude')})
        gate = changes.ProjectGate(chat, 'claude', '')

        def check(command, **extra):
            update = {}
            reason = gate.claude_tool({'tool_name': 'Bash', 'tool_input': {'command': command, **extra}}, update)
            return reason, update

        command = 'python -B -m unittest -v tests.test_companion tests.test_architecture'
        with patch.object(gate, 'authorize', return_value='需要用户确认。') as authorize, \
                patch.object(gate, 'begin') as begin:
            self.assertIn('需要用户确认', check(command)[0])
            begin.assert_not_called()
            authorize.return_value = ''
            begin.return_value = (None, {'error': '存档失败'})
            self.assertEqual(check(command), ('存档失败', {}))
            self.assertIsNone(gate.state)
            gate.problem = ''
            begin.return_value = (object(), None)
            self.assertEqual(check(command)[0], '')
            self.assertIsNotNone(gate.state)
            self.assertIn('-B -m unittest -v tests.test_companion tests.test_architecture', check(command)[1]['command'])
            self.assertEqual(begin.call_count, 2)
            self.assertEqual(begin.call_args.kwargs, {'complete_checkpoint': True})
            for invalid in ('python -c "print(1)"', command + ' > out.txt', command + '; whoami', command + ' ../x.py'):
                with self.subTest(command=invalid):
                    self.assertIn('无法核对写入范围', check(invalid)[0])
                    self.assertEqual(check(invalid)[1], {})
            self.assertIn('前台', check(command, run_in_background=True)[0])

    def test_codex_recognizes_a_literal_utf8_read_of_the_selected_project(self):
        command = f"Get-Content -LiteralPath '{self.project / 'readme.txt'}'"
        self.assertTrue(project_read(command, self.project))
        self.assertTrue(project_read(command + ' -Encoding UTF8', self.project))
        for other in (
            f"Get-Content -LiteralPath '{self.root / 'readme.txt'}' -Encoding UTF8",
            command + ' -Encoding UTF8; Remove-Item readme.txt',
            command + ' -Encoding UTF8 | Set-Content readme.txt',
            command + '\n-Encoding UTF8',
            command.replace('Get-Content', 'Get-Item') + ' -Encoding UTF8',
        ):
            with self.subTest(command=other):
                self.assertFalse(project_read(other, self.project))

    def test_claude_powershell_test_directory_and_output_filter_keep_the_write_gate(self):
        chat = self.make({'claude': self.python_cli('claude')})
        gate = changes.ProjectGate(chat, 'claude', '')
        suite = 'python -m unittest tests.test_window_simplification_ui tests.test_architecture'
        command = f'cd "{self.project}"; {suite} 2>&1 | Select-Object -Last 25'

        def check(raw, **extra):
            update = {}
            reason = gate.claude_tool({'tool_name': 'PowerShell', 'tool_input': {'command': raw, **extra}}, update)
            return reason, update

        with patch.object(gate, 'authorize', return_value='需要用户确认。') as authorize, \
                patch.object(gate, 'begin', return_value=(object(), None)) as begin:
            for raw in (command.replace(str(self.project), str(self.root)), command + '; whoami',
                        command.replace('Select-Object -Last 25', 'Set-Content out.txt')):
                with self.subTest(raw=raw):
                    reason, update = check(raw)
                    self.assertTrue(reason)
                    self.assertEqual(update, {})
            self.assertIn('前台', check(command, run_in_background=True)[0])
            authorize.assert_not_called()
            self.assertIn('需要用户确认', check(command)[0])
            begin.assert_not_called()
            authorize.return_value = ''
            reason, update = check(command)
            self.assertEqual(reason, '')
            self.assertIn(f"Set-Location -LiteralPath '{self.project.resolve()}' -ErrorAction Stop", update['command'])
            self.assertIn("'-B' '-m' 'unittest' 'tests.test_window_simplification_ui' 'tests.test_architecture'", update['command'])
            self.assertIn('Select-Object -Last 25', update['command'])
            self.assertTrue(update['command'].endswith('; exit $LASTEXITCODE'))
            begin.assert_called_once()
            self.assertEqual(begin.call_args.kwargs, {'complete_checkpoint': True})

    def test_codex_approval_checks_the_whole_powershell_read(self):
        read = f"Get-Content -LiteralPath '{self.project / 'readme.txt'}' -Encoding UTF8"
        wire = '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -Command ' + json.dumps(read)
        action = {'type': 'unknown', 'command': read}
        params = {'command': wire, 'commandActions': [action]}
        self.assertTrue(project_read_approval(params, self.project))
        self.assertFalse(project_read_approval(dict(params, command=wire + ' ; Remove-Item readme.txt'), self.project))
        self.assertFalse(project_read_approval(dict(params, commandActions=[action, action]), self.project))
        self.assertFalse(project_read_approval(params, self.root / 'other'))

    def test_native_search_and_delivered_file_are_read_only(self):
        search = "rg --no-config -n -i 'panel|usage' readme.txt"
        wire = 'pwsh.exe -Command ' + json.dumps(search)
        params = {'command': wire, 'commandActions': [{'type': 'search', 'command': search}]}
        self.assertTrue(project_read_approval(params, self.project, cwd=self.project))
        self.assertFalse(project_read_approval(dict(params, command=wire + ' | Set-Content out.txt'),
                                               self.project, cwd=self.project))
        self.assertFalse(project_read(search, self.project, cwd=self.root))
        for command in (
            search + " '..'",
            search + " '--pre=python'",
            search.replace('-i', '-f'),
            search.replace("'panel|usage'", "'--pre=python'"),
            search.replace(' --no-config', ''),
            search + ' > out.txt',
        ):
            with self.subTest(command=command):
                self.assertFalse(project_read(command, self.project, cwd=self.project))
        delivered = (self.root / 'attachment.txt').resolve()
        read = f"Get-Content -LiteralPath '{delivered}' -TotalCount 1"
        self.assertFalse(project_read(read, self.project))
        self.assertTrue(project_read(read, self.project, attachments=(delivered,)))
        self.assertFalse(project_read(read.replace('attachment.txt', 'other.txt'), self.project, attachments=(delivered,)))

    def test_codex_allows_total_count_on_a_literal_project_read(self):
        command = f"Get-Content -LiteralPath '{self.project / 'readme.txt'}'"
        for options in ('-Encoding UTF8 -TotalCount 12', '-TotalCount 1 -Encoding UTF8', '-TotalCount 0'):
            with self.subTest(options=options):
                read = f'{command} {options}'
                wire = 'pwsh.exe -Command ' + json.dumps(read)
                params = {'command': wire, 'commandActions': [{'type': 'unknown', 'command': read}]}
                self.assertTrue(project_read(read, self.project))
                self.assertTrue(project_read_approval(params, self.project))
                self.assertFalse(project_read_approval(dict(params, command=wire + ' | Set-Content out.txt'), self.project))
        for read in (
            command + ' -TotalCount -1',
            command + ' -TotalCount 9223372036854775808',
            command + ' -TotalCount 1 -TotalCount 2',
            command + ' -TotalCount 1 -Tail 1',
            command + ' -TotalCount 1 | Set-Content out.txt',
            command.replace('Get-Content', 'Get-Item') + ' -TotalCount 1',
            f"Get-Content -LiteralPath '{self.root / 'elsewhere.txt'}' -TotalCount 1",
        ):
            with self.subTest(read=read):
                self.assertFalse(project_read(read, self.project))

    def test_codex_accepts_relative_project_reads_with_common_powershell_options(self):
        folder = self.project / '起点'
        folder.mkdir()
        path = folder / '像素车.md'
        path.write_text('基准', encoding='utf-8')
        for read in (
            "Get-Content -LiteralPath '起点/像素车.md' -Encoding UTF8",
            f"Get-Content -LiteralPath '{path}' -Encoding UTF8 -Tail 42",
            'Get-Content -Raw -Encoding UTF8 -LiteralPath "起点/像素车.md"',
        ):
            with self.subTest(read=read):
                wire = 'pwsh.exe -Command ' + json.dumps(read, ensure_ascii=False)
                params = {'command': wire, 'commandActions': [{'type': 'unknown', 'command': read}]}
                self.assertTrue(project_read_approval(params, self.project, cwd=self.project))
                self.assertFalse(project_read_approval(dict(params, command=wire + ' > out.txt'), self.project,
                                                       cwd=self.project))
        for value in ('../outside.txt', '/outside.txt', '起点/像素车.md:stream', '..'):
            self.assertFalse(project_read(f"Get-Content -LiteralPath '{value}' -Tail 1", self.project, cwd=self.project))
        self.assertFalse(project_read("Get-Content -LiteralPath 'readme.txt'", self.project, cwd=self.root))
        self.assertFalse(project_read('Get-Content -Raw -LiteralPath "$env:USERPROFILE/foo"', self.project, cwd=self.project))

    def test_failed_checkpoint_blocks_native_write(self):
        self.stub_checkpoints()
        chat = self.make({'codex': self.python_cli('codex')})
        chat.set_power('codex', True)
        self.assertIn('收到', chat.send('@Codex 只回复收到')['codex']['text'])
        with patch.object(changes, 'Shadow', return_value=SimpleNamespace(available=False)):
            chat.send('@Codex 开始制作')
        self.assertFalse((self.project / 'made_by_codex.txt').exists())
        self.assertIsNone(chat.last_build())
        self.assertFalse(chat.writers)

    def test_maximum_power_opens_the_gate_whatever_the_wording(self):
        # 2026-11-28: a local model judged "这么中断了" and "外头的已经做完了" as not authorizing work the user had
        # agreed to two messages earlier; with maximum power the member decides herself.
        self.stub_checkpoints()
        member = self.python_cli('codex')
        chat = self.make({'codex': member})
        chat.set_power('codex', True)
        outcomes = []

        def answer(_prompt, _cancelled=None, **options):
            gate = options['project_gate']
            outcomes.append((gate(), gate.state is not None))
            return '收到'

        with patch.object(member, 'send', side_effect=answer):
            for text in ('@Codex 这么中断了', '@Codex 外头的已经做完了', '@Codex 跑一下',
                         '@Codex 不是只读，继续修。', '@Codex 为什么又是只读？先把这步做完。'):
                chat.send(text, targets=['codex'])
        self.assertEqual(outcomes, [('', True)] * 5)
        outcomes.clear()
        with patch.object(member, 'send', side_effect=answer):
            for text in ('@Codex 更新 README', '@Codex Stop using read-only mode. Update the README.',
                         '@Codex 用只读文件做示例，然后 update the README。',
                         '@Codex 把只读模式的提示修一下',
                         '@Codex Use read-only files as examples and update the README',
                         "@Codex Don't use read-only mode today. Update the README."):
                chat.send(text, targets=['codex'])
        self.assertEqual(outcomes, [('', True)] * 6)
        chat.set_power('codex', False)
        member.max_power = False
        outcomes.clear()
        with patch.object(member, 'send', side_effect=answer):
            chat.send('@Codex 跑一下', targets=['codex'])
        [(reason, checkpoint)] = outcomes
        self.assertIn('需要用户确认', reason)
        self.assertFalse(checkpoint)
        tip = next(n for n in reversed(chat.notices(lane='')) if n['kind'] == 'tool_blocked')
        self.assertIn('Leswi 拦截了工具调用。本轮缺少写入授权。', tip['text'])
        self.assertEqual(chat.net.care_original_text(tip['after']), '@Codex 跑一下')

    def test_structured_readonly_stops_gate_and_direct_project_access(self):
        self.stub_checkpoints()
        member = self.python_cli('codex')
        chat = self.make({'codex': member})
        chat.set_power('codex', True)
        entry = {'project_action': 'at_tool', 'project_text': 'Update README', 'project_readonly': True}
        with chat._task_scope({'codex': entry}):
            gate = changes.ProjectGate(chat, 'codex', '')
            self.assertIn('本轮只读', gate.authorize())
            with patch.object(chat, 'converse', return_value='只读检查完成') as converse:
                chat._timed('codex', 'Update README')
            self.assertTrue(converse.call_args.args[2]['readonly_round'])
            self.assertNotIn('project_gate', converse.call_args.args[2])
            self.assertIsNone(converse.call_args.args[3])
            self.assertFalse(chat._full_round('codex'))
        self.assertIsNone(chat.last_build())

    def test_tool_write_waits_for_a_scoped_claim_and_can_be_stopped(self):
        self.stub_checkpoints()
        chat = self.make({'codex': self.python_cli('codex'), 'claude': self.python_cli('claude')})
        chat.set_power('codex', True)
        self.assertEqual(chat._claim_builder('claude', ['readme.txt']), 'claude')
        entry = chat._register_task('codex', {'project_text': '修改说明', 'lane': '乙'})
        with chat._task_scope({'codex': entry}):
            gate = changes.ProjectGate(chat, 'codex', '修改说明')
        waiting = threading.Event()
        original = chat._show_write_wait
        def show_wait(task, holder):
            original(task, holder)
            waiting.set()
        with (patch.object(chat, '_show_write_wait', side_effect=show_wait),
              concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool):
            result = pool.submit(gate)
            try:
                self.assertTrue(waiting.wait(5))
                self.assertEqual(entry['progress_waits'][0]['holder'], 'claude')
                self.assertFalse(chat.writers)
                self.assertIsNone(gate.state)
            finally:
                entry['cancel'].set()
            self.assertIn('已停止', result.result(timeout=5))
        self.assertEqual(chat.file_claims, {'claude': ['readme.txt']})
        self.assertFalse(entry.get('progress_waits'))
        chat._release_claim('claude')

    def test_gpt_uses_same_definitions_and_gates_only_mutations(self):
        gpt = GPTConnector('test-model')
        gate = Mock(return_value='本轮只读。')
        snapshots = []
        args = {'path': 'out.txt', 'content': '写入成功'}
        folder = self.project

        def respond(prompt, model, cancelled, images, tools, run_tool, **_options):
            snapshots.append(tools)
            if prompt == '只读':
                self.assertIn('原来的内容', run_tool('read_file', '{"path":"readme.txt"}'))
            else:
                result = run_tool('write_file', json.dumps(args))
                if prompt == '拒绝':
                    self.assertEqual(result, '本轮只读。')
                    self.assertFalse((folder / 'out.txt').exists())
                else:
                    self.assertTrue((folder / 'out.txt').is_file())
            return '收到'

        gpt._module = SimpleNamespace(respond_with_tools=respond)
        gpt.send('只读', read=folder, project_gate=gate)
        gate.assert_not_called()
        gpt.send('拒绝', read=folder, project_gate=gate)
        gate.assert_called_once()
        gate.return_value = ''
        gpt.send('写入', read=folder, project_gate=gate)
        self.assertEqual((folder / 'out.txt').read_text(encoding='utf-8'), '写入成功')
        self.assertEqual(snapshots, [snapshots[0]] * 3)
        self.assertTrue(PROJECT_WRITE_TOOLS <= {tool.get('name') for tool in snapshots[0]})

    def test_deepseek_switches_before_changing_files_and_keeps_tools(self):
        member = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com/v1', CHAT_MODEL, None)
        self.enterContext(patch.object(member.quota, 'spent'))
        gate = Mock(project=str(self.project), return_value='')
        gate.authorize.return_value = ''
        requests = []
        target = self.project / 'out.txt'

        def reply(body, *_):
            requests.append((body['model'], body['tools']))
            if len(requests) == 1:
                return {'content': '收到'}
            if len(requests) in (2, 3):
                self.assertFalse(target.exists())
                return {'tool_calls': [{'id': f'call-{len(requests)}', 'function': {
                    'name': 'write_file', 'arguments': '{"path":"out.txt","content":"已写"}'}}]}
            self.assertTrue(target.is_file())
            return {'content': '完成'}

        with patch.object(member, '_call', side_effect=reply):
            self.assertEqual(member.send('聊天', read=self.project, project_gate=gate), '收到')
            gate.assert_not_called()
            self.assertEqual(member.send('写入', read=self.project, project_gate=gate), '完成')

        self.assertEqual([model for model, _ in requests], [CHAT_MODEL, CHAT_MODEL, CHANGE_MODEL, CHANGE_MODEL])
        self.assertEqual([tools for _, tools in requests], [requests[0][1]] * len(requests))
        self.assertEqual(target.read_text(encoding='utf-8'), '已写')
        gate.authorize.assert_called_once()
        gate.assert_called_once()

    def test_deepseek_direct_tests_keep_the_chat_model_and_still_require_the_gate(self):
        member = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com/v1', CHAT_MODEL, None)
        gate = Mock(project=str(self.project), return_value='')
        gate.authorize.return_value = ''
        command = 'python -B -m unittest tests.test_example'
        models = []
        target = self.project / 'fixed.py'

        def reply(body, *_):
            models.append(body['model'])
            if len(models) == 4:
                self.assertEqual(target.read_text(encoding='utf-8'), 'OK = True')
                return {'content': '完成'}
            self.assertFalse(target.exists())
            name, args = ('run_command', {'command': command}) if len(models) == 1 else (
                'write_file', {'path': target.name, 'content': 'OK = True'})
            return {'tool_calls': [{'id': f'call-{len(models)}', 'function': {'name': name, 'arguments': json.dumps(args)}}]}

        def run_tests(**kwargs):
            gate.assert_called_once()
            self.assertEqual(kwargs['command'], command)
            return 'Ran 1 test in 0.001s\nOK'

        with patch.object(member, '_call', side_effect=reply), patch.object(ProjectTools, 'run_command', side_effect=run_tests) as run:
            self.assertEqual(member.send('先跑测试，再按要求修改', read=self.project, project_gate=gate), '完成')
        self.assertEqual(models, [CHAT_MODEL, CHAT_MODEL, CHANGE_MODEL, CHANGE_MODEL])
        run.assert_called_once()
        gate.authorize.assert_called_once()
        self.assertEqual(gate.call_count, 2)

        models.clear()
        gate.reset_mock()
        gate.return_value = '需要用户确认。'

        def denied(body, *_):
            models.append(body['model'])
            if len(models) == 1:
                return {'tool_calls': [{'id': 'call-test', 'function': {
                    'name': 'run_command', 'arguments': json.dumps({'command': command})}}]}
            self.assertIn('需要用户确认', body['messages'][-1]['content'])
            return {'content': '未运行'}

        with patch.object(member, '_call', side_effect=denied), patch.object(ProjectTools, 'run_command') as run:
            self.assertEqual(member.send('先跑测试', read=self.project, project_gate=gate), '未运行')
        self.assertEqual(models, [CHAT_MODEL, CHAT_MODEL])
        gate.assert_called_once()
        gate.authorize.assert_not_called()
        run.assert_not_called()
