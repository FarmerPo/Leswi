"""Several projects in one space (roadmap 20): the list, a project fixed per message and per job, claims and
writers kept apart by project, change lists and undo by project, and no undo over later changes."""
import json
import os
from contextlib import closing
import pathlib
import shutil
import subprocess
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_build import Base
from test_groupchat import FakeMember
from test_caretaker import FakeModels
from memorynet import chapters
from memorynet.checkpoint import Shadow, find_git
from memorynet.connectors import CLIConnector, GPTConnector
from memorynet.groupchat import GroupChat
from memorynet.members import APIMember, Registry, all_members


class PowerMember:
    """Maximum permissions. verdict: whose project she judges the message is, from the list in her prompt (her own
    judgement, user 2026-11-06: no separate judging call). This one: writes readme.txt when given write tools.
    Another listed one: touches nothing and ends with the switch block, as projects_note asks."""
    can_change_files = can_read_project = True
    max_power = True

    def __init__(self, label, verdict):
        self.label, self.verdict, self.calls = label, verdict, []

    def send(self, prompt, cancelled=None, **options):
        self.calls.append((prompt, options))
        other = isinstance(self.verdict, dict) and self.verdict.get('项目') not in (None, '当前')
        if other:
            return '这是另一个项目的事。<要动手>' + json.dumps(self.verdict, ensure_ascii=False) + '</要动手>'
        if options.get('project'):
            (pathlib.Path(options['project']) / 'readme.txt').write_text(self.label, encoding='utf-8')
        return '好'


class ProjectTests(Base):
    def setUp(self):
        super().setUp()
        self.other = self.root / 'leswi'
        self.other.mkdir()
        (self.other / 'readme.txt').write_text('Leswi', encoding='utf-8')

    def chat(self):
        chat = self.make({'claude': FakeMember('Claude', reply='好'), 'codex': FakeMember('Codex', reply='好')})
        for m in chat.members.values():
            m.can_change_files = True
        return chat

    @unittest.skipUnless(shutil.which('git'), 'git is not on PATH')
    def test_git_status_bypasses_write_gate_without_refreshing_index_or_running_filters(self):
        from memorynet.gpt_tools import ProjectTools

        git = shutil.which('git')

        def git_command(*args):
            return subprocess.run([git, *args], cwd=self.project, capture_output=True, check=True)

        git_command('init', '-q')
        git_command('config', 'filter.leswi-query.clean', 'echo leswi-filter-invoked >&2; cat')
        (self.project / '.gitattributes').write_text('status.txt filter=leswi-query\n', encoding='utf-8')
        status_file = self.project / 'status.txt'
        status_file.write_text('staged\n', encoding='utf-8')
        git_command('add', '--', 'status.txt', '.gitattributes')
        index = self.project / '.git' / 'index'
        saved = index.read_bytes(), index.stat().st_mtime_ns
        status_file.write_text('edited\n', encoding='utf-8')
        os.utime(status_file, ns=(status_file.stat().st_atime_ns, saved[1] + 2_000_000_000))
        self.assertIn(b'leswi-filter-invoked', git_command('--no-optional-locks', 'status', '--short').stderr)
        gate = Mock(return_value='需要用户确认')
        before_change = Mock(return_value='')
        tools = ProjectTools(self.project, commands=True, project_gate=gate, before_change=before_change)
        status = tools.run('run_command', json.dumps({'command': 'git status --short'}))
        self.assertIn('AM status.txt', status)
        self.assertNotIn('leswi-filter-invoked', status)
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), saved)
        gate.assert_not_called()
        before_change.assert_not_called()
        self.assertEqual(tools.run('run_command', json.dumps({'command': 'git status --short; echo extra'})), '需要用户确认')
        gate.assert_called_once_with()
        before_change.assert_called_once()

    def test_git_status_uses_bundled_git_without_a_path_entry(self):
        from memorynet.gpt_tools import ProjectTools
        from memorynet.paths import app_home

        runtime = pathlib.Path(os.environ.get('MEMORYNET_RUNTIME') or app_home() / 'runtime')
        git = runtime / 'vendor' / 'mingit' / 'cmd' / 'git.exe'
        if not git.is_file():
            self.skipTest('没有随软件安装的 Git')
        subprocess.run([str(git), 'init', '-q'], cwd=self.project, capture_output=True, check=True)
        gate = Mock(return_value='需要用户确认')
        tools = ProjectTools(self.project, commands=True, project_gate=gate)
        with patch.dict(os.environ, {'PATH': '', 'MEMORYNET_RUNTIME': str(runtime)}):
            result = tools.run('run_command', json.dumps({'command': 'git status --short'}))
        self.assertIn('退出码 0\n', result)
        self.assertIn('?? readme.txt', result)
        gate.assert_not_called()

    def test_unregistered_approval_pointer_is_hidden_after_a_guard_denial(self):
        member = GPTConnector()
        member.max_power = False
        chat = self.make({'gpt': member})
        events = []
        chat.on_event = lambda kind, data: events.append((kind, data))
        raw = '我已经核对了源码。点下面的确认卡后继续，不用重新交代范围。请点下面的卡。'

        def answer(_prompt, _cancelled=None, **options):
            self.assertIn('软件未因此登记确认卡', options['project_gate']())
            options['on_text'](raw)
            return raw

        with patch.object(member, 'send', side_effect=answer):
            reply = chat.send('@GPT 说一下刚才的改动范围。', targets=['gpt'])['gpt']
        self.assertEqual(reply['text'], '我已经核对了源码。')
        self.assertEqual(chat.build_request_cards(), [])
        self.assertFalse(any(kind == 'build_request' for kind, _ in events))
        shown = [data['text'] for kind, data in events if kind in ('partial', 'reply')]
        self.assertTrue(any(kind == 'partial' for kind, _ in events))
        self.assertTrue(all(text == '我已经核对了源码。' for text in shown))

    def test_ordinary_connectors_keep_the_project_and_open_the_gate_only_at_a_write(self):
        # Maximum power lets the member write without a second judge of the user's wording (user 2026-11-28).
        registry = Registry(self.root / 'fixture', keys=Mock())
        registry.add_preset('deepseek', 'fixture')
        chat = self.make(all_members(registry))
        chat.set_mode('auto')
        self.stub_checkpoints()

        for member, connector in chat.members.items():
            with self.subTest(member=member):
                connector.max_power = True
                calls = []

                def answer(_prompt, _cancelled=None, **options):
                    calls.append(options)
                    self.assertIsNotNone(options.get('project_gate'))
                    readonly_hint = f'我们的项目在 {self.project}，我能看里面的文件（只读）'
                    self.assertNotIn(readonly_hint, str(_prompt))
                    self.assertNotIn('这一轮你只能读项目，不能改文件', str(_prompt))
                    if len(calls) in (2, 3):
                        self.assertIn('本轮只读', options['project_gate']())
                    if len(calls) < 4:
                        self.assertIsNone(options['project_gate'].state)
                    else:
                        self.assertEqual(options['project_gate'](), '')
                        self.assertIsNotNone(options['project_gate'].state)
                        (self.project / f'{member}.txt').write_text(member, encoding='utf-8')
                    return '收到'

                with patch('memorynet.chat_continuity.for_round', return_value=connector), \
                        patch.object(connector, 'send', side_effect=answer):
                    chat.set_mode('auto')
                    for text in ('只回复收到', '只读查 readme', '只看别改。'):
                        chat.send(f'@{chat.label(member)} {text}')
                    chat.set_mode('discuss')
                    chat.send(f'@{chat.label(member)} 第二步直接动手改，不用再确认。')
                    self.assertEqual(chat.mode(), 'discuss')
                    self.assertTrue((self.project / f'{member}.txt').exists())
                self.assertEqual([(call.get('read'), call.get('project')) for call in calls],
                                 [(str(self.project), None)] * 4)
                self.assertEqual(chat.project(), str(self.project))
                self.assertEqual(chat.last_build()['member'], member)

    def test_claude_reuses_the_guarded_session_for_chat_and_read_then_closes_it_after_work(self):
        member = CLIConnector('claude', exe=sys.executable)
        member.max_power = True
        chat = self.make({'claude': member})
        self.stub_checkpoints()
        self.addCleanup(chat.claude_chats.close)
        chat.memory_tool_url = lambda: 'http://127.0.0.1:1/'
        seen = []

        def session(*args, guarded=False):
            self.assertTrue(guarded)
            fake = SimpleNamespace(signature=args[-1], seen=set(), user_id=0,
                                   process=SimpleNamespace(poll=lambda: None), close=Mock())

            def send(prompt, user_id, *_args, gate, **_options):
                self.assertTrue(gate)
                fake.user_id = user_id
                seen.append(fake)
                if '新建测试文件' in prompt.user:
                    self.assertEqual(gate(), '')
                    (self.project / 'made.txt').write_text('完成', encoding='utf-8')
                return '收到', True

            fake.send = send
            return fake

        with patch.object(member, 'env', return_value={}), \
                patch('memorynet.chat_continuity.Session', side_effect=session) as start:
            for message in ('你好', '只读 readme', '新建测试文件', '谢谢'):
                self.assertEqual(chat.send(message, targets=['claude'])['claude']['text'], '收到')
        self.assertEqual(start.call_count, 2)
        self.assertEqual(seen[:3], [seen[0]] * 3)
        self.assertIsNot(seen[0], seen[3])
        seen[0].close.assert_called_once()
        self.assertEqual(chat.last_build()['member'], 'claude')
        self.assertEqual(chat.project(), str(self.project))

    @unittest.skipUnless(find_git(), 'git is not installed on this machine')
    def test_claude_max_power_writes_outside_in_the_same_round_without_a_card(self):
        from memorynet.chat_continuity import Session

        member = CLIConnector('claude', exe=sys.executable)
        chat = self.make({'claude': member})
        chat.set_power('claude', True)
        target = self.root / '外部项目' / '说明.txt'
        self.enterContext(patch('memorynet.checkpoint.data_dir', return_value=self.root / 'checkpoints'))
        session = object.__new__(Session)
        session._packet = Mock()
        events = []
        chat.on_event = lambda kind, data: events.append((kind, data))
        active_during_write = []
        write_file = chat._write_external_file

        def check_progress(write):
            state = chat.progress_state()
            active_during_write.append([
                row['execution']['id'] for row in state['members'] + state['parallel'] if row['busy']
            ])
            return write_file(write)

        self.enterContext(patch.object(chat, '_write_external_file', side_effect=check_progress))

        def answer(_prompt, _cancelled, **options):
            gate = options['project_gate']
            def write(tool, **inputs):
                session._control({'request_id': 'guard', 'request': {'subtype': 'hook_callback',
                    'callback_id': 'project_guard', 'input': {'tool_name': tool, 'tool_input': {
                        'file_path': str(target), **inputs}}}}, gate)
                return session._packet.call_args.args[0]['response']['response']['hookSpecificOutput']['permissionDecisionReason']

            self.assertIn('已写入并核对存档', write('Write', content='第一版'))
            self.assertEqual(target.read_text(encoding='utf-8'), '第一版')
            self.assertIn('已写入并核对存档', write('Edit', old_string='第一版', new_string='第二版'))
            self.assertEqual(target.read_text(encoding='utf-8'), '第二版')
            return '收到'

        with patch('memorynet.chat_continuity.for_round', return_value=member), \
                patch.object(member, 'send', side_effect=answer) as send:
            reply = chat.send('@Claude 在外部项目中创建说明，然后改成第二版。', targets=['claude'])['claude']
        self.assertEqual(reply['text'], '收到')
        self.assertEqual(send.call_count, 1)
        eid = reply['execution_id']
        self.assertEqual(active_during_write, [[eid], [eid]])
        self.assertEqual([data['execution'] for kind, data in events if kind == 'working'], [eid])
        self.assertEqual([data['attention_execution'] for kind, data in events if kind == 'free'], [eid])
        self.assertEqual(chat.build_request_cards(), [])
        self.assertFalse(any(kind == 'build_request' for kind, _ in events))
        self.assertFalse(any(kind == 'notice' and value.get('kind') == 'tool_blocked' for kind, value in events))
        self.assertFalse(any(n['kind'] == 'tool_blocked' for n in chat.notices(lane='')))
        scopes = [row['file_scope'] for row in chat.net.db.execute('SELECT file_scope FROM builds')]
        self.assertEqual(scopes, ['外部项目/说明.txt', '说明.txt'])
        writes = [row['status'] for row in chat.net.db.execute("SELECT status FROM executions WHERE parent=?", (eid,))]
        self.assertEqual(writes, ['完成', '完成'])
        self.assertEqual(chat.project(), str(self.project))

    @unittest.skipUnless(find_git(), 'git is not installed on this machine')
    def test_claude_precheck_and_confirmed_external_file_use_separate_scopes(self):
        from memorynet.chat_continuity import Session

        member = CLIConnector('claude', exe=sys.executable)
        member.max_power = False
        chat = self.make({'claude': member})
        outside = self.root / 'desktop'
        outside.mkdir()
        neighbor = outside / 'unrelated.txt'
        neighbor.write_text('不属于确认目标', encoding='utf-8')
        target = outside / '测试' / '到此一游.txt'
        self.enterContext(patch('memorynet.checkpoint.data_dir', return_value=self.root / 'checkpoints'))
        session = object.__new__(Session)
        session._packet = Mock()

        def answer(_prompt, _cancelled, **options):
            gate = options['project_gate']

            def check(tool, inputs):
                session._control({'request_id': 'guard', 'request': {'subtype': 'hook_callback',
                    'callback_id': 'project_guard', 'input': {'tool_name': tool, 'tool_input': inputs}}}, gate)
                return session._packet.call_args.args[0]['response']['response']['hookSpecificOutput']

            read = "$d=[Environment]::GetFolderPath('Desktop'); $d; Test-Path (Join-Path $d '测试')"
            self.assertEqual(check('PowerShell', {'command': read})['permissionDecision'], 'allow')
            self.assertIsNone(gate.state)
            self.assertEqual(check('PowerShell', {'command': read + '; New-Item test'})['permissionDecision'], 'deny')
            blocked = check('Write', {'file_path': str(target), 'content': '到此一游\n'})
            self.assertEqual(blocked['permissionDecision'], 'deny')
            self.assertIn('等用户确认', blocked['permissionDecisionReason'])
            self.assertIsNone(gate.state)
            return '请确认实际目标。点下面的确认卡后继续。'

        with patch('memorynet.chat_continuity.for_round', return_value=member), \
                patch.object(member, 'send', side_effect=answer):
            reply = chat.send('@Claude 在桌面创建测试文件夹并写入到此一游。', lane='测试1')['claude']
        self.assertIn('点下面的确认卡', reply['text'])
        self.assertFalse(target.parent.exists())
        [card] = chat.build_request_cards()
        self.assertIn(str(target), card['what'])
        self.assertNotIn('external_write', card)
        with patch.object(chat, '_space_thread', side_effect=lambda fn, *args, **kw: fn(*args, **kw)):
            chat.answer_build(card['id'], True)
        self.assertEqual(target.read_text(encoding='utf-8'), '到此一游\n')
        build_row = chat.net.db.execute('SELECT * FROM builds').fetchone()
        self.assertEqual(build_row['project'], str(outside))
        self.assertEqual(build_row['file_scope'], '测试/到此一游.txt')
        shadow = Shadow(outside, scope=build_row['file_scope'])
        self.assertEqual(shadow._run('ls-tree', '-r', '--name-only', build_row['after']).splitlines(), [build_row['file_scope']])
        self.assertEqual(chat.project(), str(self.project))
        chat.rollback(build_row['id'])
        self.assertFalse(target.exists())
        self.assertEqual(neighbor.read_text(encoding='utf-8'), '不属于确认目标')

    def test_auto_claude_write_still_uses_the_existing_approval_without_max_power(self):
        member = CLIConnector('claude', exe=sys.executable)
        member.max_power = False
        chat = self.make({'claude': member})
        chat.set_mode('auto')
        verdict = {'方式': '单人', '成员': ['claude'], '本轮动作': '动手'}
        def answer(_prompt, _cancelled, **options):
            self.assertIn('需要用户确认', options['project_gate'].authorize())
            return '可以。<要动手>{"做什么":"改 readme"}</要动手>'

        with patch.object(chat.caretaker.models, 'chat_json', return_value=verdict), \
                patch('memorynet.chat_continuity.for_round', return_value=member), \
                patch.object(member, 'send', side_effect=answer) as send:
            chat.send('请改 readme')
        [card] = chat.build_request_cards()
        self.assertEqual((card['project'], card['what']), (str(self.project), '改 readme'))
        self.assertEqual(send.call_args.kwargs.get('read'), str(self.project))
        self.assertNotIn('project', send.call_args.kwargs)

    def test_gpt_and_claude_keep_their_own_history_when_reopened_with_api(self):
        registry = Registry(self.root / 'fixture', keys=Mock())
        for member in ('gpt', 'claude'):
            registry.set_hidden(member, False)

        def open_chat():
            members = all_members(registry)
            chat = GroupChat(self.root / 'container', members=members, models=FakeModels(), autosave_seconds=3600)
            chat.release_home = self.root / 'release-home'
            return chat.start()

        people = {'gpt': ('白羽', '我会先核对青岚原稿', '青岚备忘内容', '蓝钟放在书架上'),
                  'claude': ('杉影', '我会先核对松霞原稿', '松霞备忘内容', '纸鹤放在窗台上')}
        originals = {}
        with closing(open_chat()) as chat:
            self.assertIsInstance(chat.members['gpt'], GPTConnector)
            self.assertIsInstance(chat.members['claude'], CLIConnector)
            chat.set_project(self.project)
            chat.net.record('user', '请记住你们各自说的话。')
            for member, (name, identity, note, words) in people.items():
                chat.set_name(member, name)
                originals[member] = chat.net.record('ai', words, member=member)
                chapters.take_identity(chat.net, member, f'<我是谁>{identity}</我是谁>')
                chapters.add_note(chat.net, member, '自己的备忘', note, originals[member])

        registry.add_preset('openai', 'fixture')
        registry.add_preset('anthropic', 'fixture')
        with closing(open_chat()) as chat:
            self.assertEqual(chat.project(), str(self.project))
            for member, (name, identity, note, words) in people.items():
                with self.subTest(member=member):
                    connector = chat.members[member]
                    self.assertIsInstance(connector, APIMember)
                    self.assertEqual((connector.member_id, connector.label), (member, name))
                    other = 'claude' if member == 'gpt' else 'gpt'
                    requests = []

                    def answer(payload, _cancelled, *_):
                        requests.append(json.loads(json.dumps(payload)))
                        ids = [originals[member], originals[other]]
                        text = f'<取记忆>{{"原话":{json.dumps(ids)}}}</取记忆>' if len(requests) == 1 else '核对好了'
                        return {'role': 'assistant', 'content': text}

                    with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '闲聊'}), \
                            patch.object(connector, '_call', side_effect=answer):
                        result = chat.send(f'@{name} 核对你和另一位先前的原话', targets=[member])
                    self.assertEqual(result[member]['text'], '核对好了')
                    initial, followup = (request['messages'] for request in requests)
                    self.assertIn(identity, initial[0]['content'])
                    self.assertIn(note, initial[-1]['content'])
                    self.assertIn('[软件提供的当轮材料]', initial[-1]['content'])
                    self.assertTrue(all(people[other][2] not in message['content'] for message in initial))
                    self.assertTrue(any(message['role'] == 'assistant' and words in message['content'] for message in initial))
                    returned = followup[-1]['content']
                    self.assertIn(f'原话 #{originals[member]}（我，', returned)
                    self.assertIn(f'原话 #{originals[other]}（{people[other][0]}，', returned)
                    self.assertIn(words, returned)
                    self.assertIn(people[other][-1], returned)
                    self.assertTrue(all(chat.net.care_original_text(originals[m]) == data[-1] for m, data in people.items()))

    def test_list_keeps_one_entry_per_real_folder_and_old_binding_is_listed(self):
        chat = self.chat()
        self.assertEqual([p['folder'] for p in chat.projects()], [str(self.project.resolve())])
        game = chat.projects()[0]
        self.assertEqual(chat.add_project(str(self.project).upper())['id'], game['id'])  # same folder, other case
        self.assertEqual(chat.add_project(self.other / '..' / 'game')['id'], game['id'])
        leswi = chat.add_project(self.other, 'Leswi')
        self.assertEqual(len(chat.projects()), 2)
        self.assertEqual(leswi['name'], 'Leswi')
        with self.assertRaisesRegex(ValueError, '项目清单'):
            chat.find_project(str(self.root / 'elsewhere'))
        chat.choose_project(leswi['id'])
        self.assertEqual(chat.project(), leswi['folder'])
        chat.remove_project(leswi['id'])
        self.assertEqual(chat.project(), '')  # the default went with it
        self.assertFalse(chat.registered(self.other))
        self.assertTrue(chat.registered(self.project))

    def test_a_space_bound_before_the_list_gets_its_project_listed(self):
        chat = self.make({'claude': FakeMember('Claude', reply='好')}, project=False)
        chat.net._set_meta('project', str(self.project))  # what an older version wrote
        self.assertEqual([p['folder'] for p in chat.projects()], [str(self.project)])
        self.assertEqual(len(chat.projects()), 1)  # listed once, not on every read

    def test_a_message_keeps_its_project_and_becomes_the_default(self):
        chat = self.chat()
        leswi = chat.add_project(self.other, 'Leswi')
        seen = []
        with patch.object(chat, '_round', side_effect=lambda *a, **kw: seen.append(chat.project()) or {}):
            chat.send('看看', targets=['claude'], project=leswi['id'])
        self.assertEqual(seen, [leswi['folder']])
        self.assertEqual(chat.project(), leswi['folder'])  # the tag stays on it for the next message
        with self.assertRaisesRegex(ValueError, '项目清单'):
            chat.send('看看', targets=['claude'], project=str(self.root / 'elsewhere'))

    def test_pool_threads_of_a_round_see_its_project(self):
        chat = self.chat()
        leswi = chat.add_project(self.other)
        seen = []
        with chat.pinned(leswi['folder']):
            worker = threading.Thread(target=chat._carry(lambda: seen.append(chat.project())))
        worker.start()
        worker.join()
        self.assertEqual(seen, [leswi['folder']])
        self.assertEqual(chat.project(), str(self.project.resolve()))  # this thread is back on the default

    def test_a_queued_job_stays_on_its_project_after_a_switch_and_stops_when_it_is_removed(self):
        chat = self.chat()
        game = chat.project()
        leswi = chat.add_project(self.other)
        for removed in (False, True):
            job = {'ticket': ('claude', None), 'needs': [], 'project': game, 'queued_after': 0,
                   'done': threading.Event(), 'stopped': threading.Event(), 'ok': False}
            chat.assignment_jobs.append(job)
            chat.choose_project(leswi['id'])  # the user picked another project for the next message
            if removed:
                chat.remove_project(game)
            seen = []
            with patch.object(chat, '_continue_build', side_effect=lambda *a, **kw: seen.append(chat.project())):
                chat.continue_build('claude', '改', '改', 1, None, job)
            self.assertEqual(seen, [] if removed else [game])
            self.assertTrue(job['done'].is_set())

    def test_a_card_answered_later_runs_on_the_project_it_was_offered_for(self):
        chat = self.chat()
        game = chat.project()
        leswi = chat.add_project(self.other)
        with patch.object(chat, 'starts_directly', return_value=False):
            rid = chat._offer_build('claude', '改存档', '改存档', 1)
        chat.choose_project(leswi['id'])
        seen = []
        started = threading.Event()
        def run(*a, **kw):
            seen.append(chat.project())
            started.set()
        with patch.object(chat, '_continue_build', side_effect=run):
            chat.answer_build(rid, True)
            self.assertTrue(started.wait(10))
        self.assertEqual(seen, [game])

    def test_same_file_name_in_two_projects_does_not_lock_but_one_project_does(self):
        chat = self.chat()
        leswi = chat.add_project(self.other)
        with chat.pinned(chat.project()):
            self.assertEqual(chat._claim_builder('claude', ['readme.txt']), 'claude')
        with chat.pinned(leswi['folder']):
            self.assertEqual(chat._claim_builder('codex', ['readme.txt']), 'codex')  # another project: no clash
        chat._release_claim('codex')
        blocked = {}
        with chat.pinned(str(self.project).upper()):  # the same real folder written another way still clashes
            self.assertIsNone(chat._claim_builder('codex', ['README.txt'], blocked=blocked))
        self.assertIn('Claude', blocked['text'])
        chat._release_claim('claude')
        self.assertEqual(chat.claim_roots, {})
        self.assertEqual(chat.ticket_roots, {})

    def test_whole_project_work_in_one_project_does_not_hold_another(self):
        chat = self.chat()
        leswi = chat.add_project(self.other)
        with chat.pinned(chat.project()):
            self.assertEqual(chat._claim_builder('claude', None), 'claude')
        self.assertEqual(chat.building, 'claude')
        with chat.pinned(leswi['folder']):
            self.assertEqual(chat._claim_builder('codex', None), 'codex')
        chat._release_claim('claude')
        self.assertEqual(chat.building, 'codex')  # still one whole-project writer, in the other project
        chat._release_claim('codex')
        self.assertIsNone(chat.building)

    def test_a_project_being_changed_cannot_be_removed(self):
        chat = self.chat()
        with chat.pinned(chat.project()):
            chat._claim_builder('claude', ['readme.txt'])
        with self.assertRaisesRegex(RuntimeError, '正在改'):
            chat.remove_project(chat.project())
        chat._release_claim('claude')
        chat.remove_project(str(self.project))

    def test_writers_in_another_project_are_not_mixed_in(self):
        chat = self.chat()
        leswi = chat.add_project(self.other)
        chat.writers['codex'] = set()
        chat.writer_roots['codex'] = chat.project_key(leswi['folder'])
        with patch('memorynet.changes.Shadow') as shadow:
            shadow.return_value.available = True
            shadow.return_value.snapshot.side_effect = lambda label: label
            shadow.return_value.skipped = shadow.return_value.unsaved = []
            shadow.return_value.changes.return_value = {'added': [], 'modified': ['readme.txt'], 'deleted': []}
            with chat.pinned(chat.project()):
                outcome = chat._change('claude', '改', '改', action=lambda: {'reply': '好'}, quiet=True)
        self.assertEqual(outcome['build']['mixed'], '')
        self.assertEqual(chat.writers['codex'], set())

    def test_change_list_and_undo_follow_the_project_of_each_change(self):
        chat = self.chat()
        game = chat.project()
        leswi = chat.add_project(self.other)
        insert = ("INSERT INTO builds(turn, member, project, trigger, git, before, after, changes, ok, created) "
                  "VALUES(0,?,?,'改',1,'a','b','{\"modified\": [\"readme.txt\"]}',1,'2026-11-02 18:00:00')")
        chat.net.db.execute(insert, ('claude', game))
        chat.net.db.execute(insert, ('codex', leswi['folder']))
        game_id, leswi_id = [r[0] for r in chat.net.db.execute('SELECT id FROM builds ORDER BY id')]
        self.assertEqual(chat.last_build()['id'], game_id)  # picked now: the game, though Leswi changed last
        self.assertEqual([b['id'] for b in chat.builds_of(leswi['folder'])], [leswi_id])
        chat.choose_project(leswi['id'])
        with patch('memorynet.changes.Shadow') as shadow:
            shadow.return_value.rollback.return_value = {'modified': ['readme.txt']}
            chat.rollback(game_id)  # Leswi is picked; the game's change undoes in the game
        shadow.assert_called_once_with(game)
        self.assertEqual(chat.last_build(game)['rolled_back'], 1)
        self.assertEqual(chat.last_build()['rolled_back'], 0)

    def test_no_default_project_never_returns_another_projects_changes(self):
        chat = self.chat()
        chat.net.db.execute("INSERT INTO builds(turn, member, project, trigger, git, changes, ok, created) "
                            "VALUES(0,'claude',?,'改',0,'{}',1,'2026-11-02 18:00:00')", (chat.project(),))
        chat.set_project('')
        self.assertIsNone(chat.last_build())
        self.assertEqual(chat.builds_of(), [])
        self.assertEqual(len(chat.builds_of(str(self.project))), 1)

    def test_change_list_says_which_changes_can_be_undone(self):
        """Roadmap 25: the window shows 退回这次 only where the software would really undo (no checkpoint: no button)."""
        chat = self.chat()
        game = chat.project()
        rows = [("1,'a','b','{\"modified\": [\"readme.txt\"]}',0,''", True, ''),
                ("0,NULL,NULL,'{\"modified\": [\"readme.txt\"]}',0,''", False, '存档点'),
                ("1,'a','b','{\"modified\": [\"readme.txt\"]}',1,''", False, '已退回'),
                ("1,'a','b','{\"modified\": [\"readme.txt\"]}',0,'[\"codex\"]'", False, '混在一起'),
                ("1,'a','b','{\"added\": [], \"modified\": []}',0,''", False, '没有文件变化')]
        for values, _, _ in rows:
            chat.net.db.execute('INSERT INTO builds(turn, member, project, trigger, git, before, after, changes, rolled_back, '
                                f"shared, ok, created) VALUES(0,'claude',?,'改',{values},1,'2026-11-02 18:00:00')", (game,))
        listed = list(reversed(chat.builds_of()))
        for (_, undo, why), b in zip(rows, listed):
            self.assertEqual(b['undo'], undo, b)
            self.assertIn(why, b['why'])
        with self.assertRaisesRegex(RuntimeError, '存档点'):  # the same reason the software gives when asked anyway
            chat.rollback(listed[1]['id'])
        self.assertNotIn('git', listed[0])  # the checkpoints themselves stay in the software

    def test_each_missing_checkpoint_field_disables_undo_and_refuses_rollback(self):
        chat = self.chat()
        for git, before, after in ((0, 'a', 'b'), (1, None, 'b'), (1, 'a', None), (1, '', 'b'), (1, 'a', '')):
            with self.subTest(git=git, before=before, after=after):
                row = chat.net.db.execute(
                    'INSERT INTO builds(turn, member, project, trigger, git, before, after, changes, ok, created) '
                    'VALUES(0,?,?,?,?,?,?,?,1,?)',
                    ('claude', chat.project(), '改', git, before, after,
                     json.dumps({'modified': ['readme.txt']}), '2026-11-02 18:00:00'))
                build_id = row.lastrowid
                entry = next(b for b in chat.builds_of() if b['id'] == build_id)
                self.assertFalse(entry['undo'])
                self.assertIn('存档点', entry['why'])
                with patch('memorynet.changes.Shadow') as shadow:
                    with self.assertRaisesRegex(RuntimeError, '存档点'):
                        chat.rollback(build_id)
                    shadow.assert_not_called()
                self.assertEqual(chat.last_build()['rolled_back'], 0)

    def switching(self, reply):
        chat = self.chat()
        leswi = chat.add_project(self.other, 'Leswi')
        chat.members['claude'].reply = reply
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        with patch.object(chat, 'starts_directly', return_value=False):
            result = chat.send('这个横着的拖动栏，去看看', targets=['claude'])
        return chat, leswi, events, result

    def test_a_member_who_judges_it_is_another_project_gets_a_card_and_nothing_starts(self):
        chat, leswi, events, result = self.switching(
            '这是 Leswi 界面的事。<要动手>{"项目":"Leswi","做什么":"修聊天区的横向拖动栏"}</要动手>')
        game = str(self.project.resolve())
        prompt = chat.members['claude'].prompts[0]
        self.assertIn('[项目清单]', prompt)  # she was given the list to judge from
        self.assertIn('「Leswi」', prompt)
        self.assertNotIn('<要动手>', result['claude']['text'])
        self.assertIsNone(result['claude']['wants_build'])
        kinds = [k for k, _ in events]
        self.assertNotIn('build_request', kinds)  # not offered in the game
        card = next(d for k, d in events if k == 'switch_request')
        self.assertEqual((card['project'], card['name'], card['from'], card['what']),
                         (leswi['id'], 'Leswi', 'game', '修聊天区的横向拖动栏'))
        self.assertEqual(chat.project(), game)  # before the click nothing is switched
        offered = []
        with patch.object(chat, '_offer_build', side_effect=lambda *a, **kw: offered.append((a, chat.project()))):
            chat.answer_switch(card['id'], True)
        self.assertEqual(chat.project(), leswi['folder'])
        self.assertEqual(offered[0][0][:2], ('claude', '修聊天区的横向拖动栏'))
        self.assertEqual(offered[0][1], leswi['folder'])  # her request goes on in Leswi, through the usual permission
        with self.assertRaisesRegex(KeyError, '处理过'):
            chat.answer_switch(card['id'], True)

    def test_switch_proposal_does_not_start_other_actions_in_the_old_project(self):
        chat = self.chat()
        leswi = chat.add_project(self.other, 'Leswi')
        user_id = chat.net.record('user', '看看滚动条')
        reply = ('<要动手>{"项目":"Leswi","做什么":"修滚动条"}</要动手>'
                 '<分工>[{"成员":"claude","做什么":"改文件","文件":["readme.txt"]}]</分工>'
                 '<用技能>{"技能":"画图","请求":"画个滚动条"}</用技能>')
        with patch.object(chat, '_skill_blocks') as skills:
            result = chat._finish('claude', {'reply': reply}, user_id)
        self.assertEqual(result['switch']['project']['id'], leswi['id'])
        self.assertIsNone(result['assignments'])
        self.assertIsNone(result['wants_build'])
        skills.assert_not_called()

    def test_switch_cards_for_work_2400_and_2401_share_one_build(self):
        member = FakeMember('Claude')
        member.can_change_files = True
        member.provider = 'claude'
        chat = self.make({'claude': member}, project=False)
        self.stub_checkpoints()
        chat.add_project(self.other, 'MemoryNet-new')
        events, scheduled, called = [], [], []
        chat.on_event = lambda kind, data: events.append((kind, data))

        def draft(message, what, same=None):
            request = {'项目': 'MemoryNet-new', '做什么': what}
            if same:
                request['沿用'] = same
            member.reply = '<要动手>' + json.dumps(request, ensure_ascii=False) + '</要动手>'
            chat.send(message, targets=['claude'])
            return [data for kind, data in events if kind == 'switch_request'][-1]

        def approve(card):
            with patch.object(chat, 'starts_directly', return_value=True), patch.object(chat, '_space_thread') as queue:
                queue.side_effect = lambda target, *args: scheduled.append((target, args))
                return chat.answer_switch(card['id'], True)

        first = draft('请看附件。', 'Claude 普通聊天把“家里最近”从系统提示挪到本轮消息，用两轮短消息复测，对比改前改后第二轮的输入、缓存命中和写入，不发布')
        follow_up = draft('所以这个话需要发给外部 codex 吗', '把 Claude 普通聊天里的「家里最近」从系统提示挪进本轮消息，补测试，并对比改前改后的缓存数字', first['id'])
        follow_up_prompt = member.prompts[-1]
        completed_copy = draft('这张卡还是刚才那件事', '挪动家园近况，补回归', first['id'])
        new_task = draft('还需要改带项目的轮次', '把带项目轮的家园近况也挪进本轮消息')

        def build_once(prompt, cancelled=None, project=None, **options):
            called.append(str(prompt))
            if len(called) == 1:
                approve(follow_up)  # Work 2401's card was approved while work 2400 was running.
            (pathlib.Path(project) / 'readme.txt').write_text(str(len(called)), encoding='utf-8')
            return '改好了。'

        with patch.object(member, 'send', side_effect=build_once):
            approve(first)
            run, args = scheduled[0]
            run(*args)
            self.assertEqual(len(called), 1)
            approve(completed_copy)
            self.assertEqual(len(scheduled), 1)
            approve(new_task)
            self.assertEqual(len(scheduled), 2)
            run, args = scheduled[1]
            run(*args)

        self.assertEqual(len(called), 2)
        self.assertIn('带项目轮', called[-1])
        self.assertIn(first['id'], follow_up_prompt.message())
        self.assertNotIn(first['id'], follow_up_prompt.system())
        self.assertTrue(any('已经安排' in d['text'] for k, d in events if k == 'notice'))
        self.assertTrue(any('已经完成' in d['text'] for k, d in events if k == 'notice'))

    def test_declining_the_build_approval_releases_the_switch_task(self):
        chat = self.chat()
        project = chat.add_project(self.other, 'Leswi')
        first = chat._offer_switch('claude', {'project': project, 'what': '修拖动栏'}, '第一条', 1)
        switch = {'project': project, 'what': '修同一条拖动栏', 'same_task': first}
        duplicate = chat._offer_switch('claude', switch, '第二条', 2)
        retry = chat._offer_switch('claude', switch, '第三条', 3)
        with patch.object(chat, 'starts_directly', return_value=False):
            chat.answer_switch(first, True)
            chat.answer_switch(duplicate, True)
            [build_card] = chat.build_request_cards()
            self.assertEqual(build_card['user_id'], 1)
            chat.answer_build(build_card['id'], False)
            chat.answer_switch(retry, True)
            [new_card] = chat.build_request_cards()
            self.assertEqual(new_card['user_id'], 3)

    def test_not_switching_changes_nothing(self):
        chat, leswi, events, _ = self.switching('<要动手>{"项目":"leswi"}</要动手>')  # any case; no 做什么: talk only
        card = next(d for k, d in events if k == 'switch_request')
        with patch.object(chat, '_offer_build') as offer:
            chat.answer_switch(card['id'], False)
            self.assertEqual(chat.project(), str(self.project.resolve()))
            chat.switch_requests[card['id']] = dict(card, text='', user_id=1)
            chat.answer_switch(card['id'], True)  # switched, but nothing to do there
        offer.assert_not_called()
        self.assertEqual(chat.project(), leswi['folder'])

    def test_naming_this_project_or_an_unlisted_one_never_switches(self):
        chat, _, events, result = self.switching('<要动手>{"项目":"game","做什么":"改存档"}</要动手>')
        self.assertEqual(result['claude']['wants_build'], '改存档')  # this round's own project: the usual request
        self.assertNotIn('switch_request', [k for k, _ in events])
        self.assertIn('build_request', [k for k, _ in events])
        chat, _, events, result = self.switching('<要动手>{"项目":"别的游戏","做什么":"改"}</要动手>')
        self.assertIsNone(result['claude']['wants_build'])
        kinds = [k for k, _ in events]
        self.assertNotIn('switch_request', kinds)
        self.assertNotIn('build_request', kinds)
        self.assertTrue(any('不在项目清单里' in d.get('text', '') for k, d in events if k == 'notice'))

    def powered(self, verdict):
        """Maximum permissions on, a fake checkpoint store, members that write readme.txt whenever given write tools."""
        checkpoint = patch('memorynet.changes.Shadow')
        shadow = checkpoint.start().return_value
        self.addCleanup(checkpoint.stop)
        shadow.available = True
        shadow.snapshot.side_effect = lambda label: label
        shadow.skipped = shadow.unsaved = []
        shadow.changes.side_effect = lambda before, after: {
            'added': [], 'deleted': [],
            'modified': ['readme.txt'] if (self.project / 'readme.txt').read_text(encoding='utf-8') != '原来的内容' else []}
        member = PowerMember('Claude', verdict)
        chat = self.make({'claude': member})
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        return chat, member, events

    def test_max_power_judges_the_project_herself_in_her_own_round(self):
        """User 2026-11-06 (E1): no extra tool-less call per member per round asking "which project" (any failure or
        non-JSON made the round read-only). She has the list in her prompt; naming another listed project makes the
        switch card, as before; she was told to touch nothing first."""
        chat, member, events = self.powered({'项目': 'Leswi', '做什么': '修聊天区的横向拖动栏'})
        leswi = chat.add_project(self.other, 'Leswi')
        result = chat.send('这个横着的拖动栏，去修一下', targets=['claude'])
        self.assertEqual(len(member.calls), 1)  # her round itself, nothing before it
        prompt, options = member.calls[0]
        self.assertIn('[项目清单]', prompt)
        self.assertIn('不要读写、不要改任何文件', prompt)
        self.assertNotIn('只判断', prompt)
        self.assertEqual(options.get('project'), str(self.project.resolve()))
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')
        self.assertIsNone(chat.last_build())  # her round changed nothing, so nothing is recorded (2026-11-11: no order round from words)
        self.assertFalse(any('这一轮已经在' in d.get('text', '') for k, d in events if k == 'notice'))
        card = next(d for k, d in events if k == 'switch_request')
        self.assertEqual((card['project'], card['what']), (leswi['id'], '修聊天区的横向拖动栏'))
        self.assertNotIn('<要动手>', result['claude']['text'])
        with patch.object(chat, '_offer_build') as offer:
            chat.answer_switch(card['id'], True)
        self.assertEqual(offer.call_args.args[:2], ('claude', '修聊天区的横向拖动栏'))
        self.assertEqual(chat.project(), leswi['folder'])

    def test_max_power_works_at_once_when_it_is_this_project(self):
        chat, member, events = self.powered({'项目': '当前'})
        chat.add_project(self.other, 'Leswi')
        chat.send('把 readme 改一下', targets=['claude'])
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), 'Claude')
        self.assertEqual(len(member.calls), 1)
        self.assertEqual(member.calls[0][1].get('project'), str(self.project.resolve()))
        self.assertNotIn('switch_request', [k for k, _ in events])

    def test_an_order_starts_without_an_extra_judging_call(self):
        chat, member, events = self.powered({'项目': '当前'})
        chat.add_project(self.other, 'Leswi')
        chat._build('claude', '改 readme', '改 readme')
        self.assertEqual(len(member.calls), 1)
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), 'Claude')

    def test_one_project_needs_no_judging(self):
        chat, member, _ = self.powered({'项目': '当前'})
        chat.send('把 readme 改一下', targets=['claude'])
        self.assertEqual(len(member.calls), 1)
        self.assertNotIn('[项目清单]', member.calls[0][0])
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), 'Claude')

    def test_one_project_and_it_picked_needs_no_list(self):
        chat = self.chat()
        self.assertEqual(chat.projects_note(), '')
        chat.set_project('')
        self.assertIn('没选项目', chat.projects_note())


@unittest.skipUnless(find_git(), 'git 不可用')
class AlternatingTests(Base):
    """Roadmap 24: one space, the game and Leswi changed in turn with real checkpoints. Asks before writing into the
    other project, each change stays on its project, each project's checkpoints and undo stay its own."""

    def setUp(self):
        super().setUp()
        self.other = self.root / 'leswi'
        self.other.mkdir()
        (self.other / 'readme.txt').write_text('Leswi', encoding='utf-8')

    def read(self, folder):
        return (folder / 'readme.txt').read_text(encoding='utf-8')

    def test_game_and_leswi_in_turn(self):
        member = PowerMember('Claude', {'项目': '当前'})
        chat = self.make({'claude': member})
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        game = chat.project()
        leswi = chat.add_project(self.other, 'Leswi')
        game_id = chat.projects()[0]['id']

        chat.send('把 readme 改一下', targets=['claude'], project=leswi['id'])  # tagged Leswi: changes Leswi only
        self.assertEqual((self.read(self.other), self.read(self.project)), ('Claude', '原来的内容'))
        member.label = 'game change'
        chat.send('游戏的 readme 也改一下', targets=['claude'], project=game_id)  # back to the game
        self.assertEqual((self.read(self.other), self.read(self.project)), ('Claude', 'game change'))
        [leswi_build] = chat.builds_of(leswi['folder'])
        [game_build] = chat.builds_of(game)
        self.assertNotEqual(leswi_build['id'], game_build['id'])
        self.assertEqual((leswi_build['project'], game_build['project']), (leswi['folder'], game))
        for changed in (leswi_build, game_build):
            self.assertEqual(changed['changes'], {'added': [], 'modified': ['readme.txt'], 'deleted': []})
        self.assertTrue(leswi_build['undo'] and game_build['undo'], (leswi_build, game_build))  # not marked mixed
        self.assertEqual(chat.last_build()['id'], game_build['id'])

        # the game is picked, she judges the next thing is Leswi's: a card, nothing written anywhere (she judges in her
        # own round from the list; no separate judging call since 2026-11-06)
        member.label = 'unexpected write'
        member.calls.clear()
        events.clear()
        member.verdict = {'项目': 'Leswi', '做什么': '修聊天区的横向拖动栏'}
        chat.send('那个横着的拖动栏，去修一下', targets=['claude'])
        self.assertEqual((self.read(self.other), self.read(self.project)), ('Claude', 'game change'))
        self.assertEqual(len(member.calls), 1)
        cards = [d for k, d in events if k == 'switch_request']
        self.assertEqual(len(cards), 1)
        self.assertEqual((cards[0]['project'], cards[0]['what']), (leswi['id'], member.verdict['做什么']))
        self.assertNotIn('build_request', {k for k, _ in events})
        # her order round still leaves its record (an order's round always does), with nothing changed in it
        changed = [b for b in chat.builds_of(game) + chat.builds_of(leswi['folder']) if any(b['changes'].values())]
        self.assertEqual(len(changed), 2)
        self.assertEqual(chat.project(), game)

        # undo Leswi's change while the game is picked: only Leswi goes back, the game's change stays undoable
        chat.rollback(leswi_build['id'])
        self.assertEqual((self.read(self.other), self.read(self.project)), ('Leswi', 'game change'))
        self.assertTrue(next(b for b in chat.builds_of(game) if b['id'] == game_build['id'])['undo'])
        chat.rollback(game_build['id'])
        self.assertEqual((self.read(self.other), self.read(self.project)), ('Leswi', '原来的内容'))
        self.assertEqual([b['rolled_back'] for b in chat.builds_of(leswi['folder']) + chat.builds_of(game)
                          if any(b['changes'].values())], [1, 1])


@unittest.skipUnless(find_git(), 'git 不可用')
class LaterChangeTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = pathlib.Path(t.name)
        self.project = root / 'game'
        self.project.mkdir()
        (self.project / 'a.txt').write_text('一', encoding='utf-8')
        (self.project / 'gone.txt').write_text('留着', encoding='utf-8')
        self.shadow = Shadow(self.project, store=root / 'store')

    def change(self):
        before = self.shadow.snapshot('改动前')
        (self.project / 'a.txt').write_text('二', encoding='utf-8')
        (self.project / 'new.txt').write_text('新', encoding='utf-8')
        (self.project / 'gone.txt').unlink()
        return before, self.shadow.snapshot('改动后')

    def test_untouched_since_undoes_as_before(self):
        before, after = self.change()
        self.assertEqual(self.shadow.changed_since(before, after), [])
        self.shadow.rollback(before, after)
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), '一')
        self.assertFalse((self.project / 'new.txt').exists())
        self.assertTrue((self.project / 'gone.txt').exists())

    def test_a_file_changed_again_is_not_overwritten_and_nothing_is_undone(self):
        for later in ('modified', 'added', 'recreated', 'removed'):
            with self.subTest(later=later):
                self.setUp()
                before, after = self.change()
                name = {'modified': 'a.txt', 'added': 'new.txt', 'recreated': 'gone.txt', 'removed': 'a.txt'}[later]
                if later == 'removed':
                    (self.project / name).unlink()
                else:
                    (self.project / name).write_text('后来的', encoding='utf-8')
                self.assertEqual(self.shadow.changed_since(before, after), [name])
                with self.assertRaisesRegex(RuntimeError, '又被改过.*' + name):
                    self.shadow.rollback(before, after)
                # nothing was undone, the later work is still there
                self.assertEqual((self.project / 'new.txt').read_text(encoding='utf-8'), '后来的' if later == 'added' else '新')
                if later != 'removed':
                    self.assertEqual((self.project / name).read_text(encoding='utf-8'), '后来的')


if __name__ == '__main__':
    unittest.main()
