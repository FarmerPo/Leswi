import json
import zipfile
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
from memorynet import build, connectors, paths
from memorynet.checkpoint import Shadow, diff, find_git, scan
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels
from test_settings_stats import Echo

HERE = pathlib.Path(__file__).resolve().parent


class DetectionTests(unittest.TestCase):
    def test_no_words_are_read_as_an_order(self):
        # User 2026-11-11: "请用记忆工具打开工作记录 工678" hit 开工 and started GPT's change round.
        for name in ('wants_change', 'ACT', 'HOLD', 'RESUME'):
            self.assertFalse(hasattr(build, name), name)
        for text in ('请用记忆工具打开工作记录 工678', '公开工资表', '开工了吗？', '接着做', '继续改'):
            with self.subTest(text=text):
                self.assertFalse(build.wants_resume(text))

    def test_her_own_request_to_go_on_with_a_cut_off_change(self):
        _, what = build.take_request('好。<要动手>{"做什么":"补完存档","接着做":true}</要动手>')
        self.assertEqual(what, build.RESUME_MARK + ' 补完存档')
        self.assertTrue(build.wants_resume('原话\n（你看过后打算：' + what + '）'))
        self.assertEqual(build.take_request('<要动手>{"做什么":"接着做完存档"}</要动手>')[1], '接着做完存档')
        self.assertFalse(build.wants_resume('接着做完存档'))
        self.assertIn('"接着做":true', build.ASK_HOW)


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        patcher = patch.object(paths, 'APP_DATA', self.root / 'appdata')
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ['FAKE_CLI_LOG'] = str(self.root / 'seen.json')
        self.project = self.root / 'game'
        self.project.mkdir()
        (self.project / 'readme.txt').write_text('原来的内容', encoding='utf-8')

    def fake(self, provider):
        shim = self.root / f'{provider}.cmd'
        shim.write_text(f'@"{sys.executable}" "{HERE / "fake_cli.py"}" {provider} %*\r\n', encoding='utf-8')
        return CLIConnector(provider, exe=str(shim), timeout=60)

    def python_cli(self, provider):
        # CLI shim/PowerShell delivery is covered by test_groupchat.CLITests.
        connector = CLIConnector(provider, exe=sys.executable, timeout=60)
        args = connector.args
        connector.args = lambda *a, **kw: ['-B', str(HERE / 'fake_cli.py'), provider, *args(*a, **kw)]
        return connector

    def stub_checkpoints(self):
        # Routing and merge tests need file differences, not another git integration run.
        # ShadowTests and ChangeRoundTests retain real checkpoint and rollback coverage.
        def shadow(project):
            snapshots = []
            def snapshot(label):
                snapshots.append(scan(project))
                return str(len(snapshots) - 1)
            return SimpleNamespace(available=True, skipped=[], unsaved=[],
                                   snapshot=snapshot,
                                   changes=lambda before, after: diff(snapshots[int(before)], snapshots[int(after)]))
        self.enterContext(patch('memorynet.changes.Shadow', side_effect=shadow))

    def make(self, members, project=True):
        chat = GroupChat(self.root / 'container', members=members, models=FakeModels(), autosave_seconds=3600)
        chat.release_home = self.root / 'release-home'
        chat.start()
        self.addCleanup(lambda: (chat._stop_calls(), chat.caretaker.stop(save=False), chat.net.db.close()))
        if project:
            chat.set_project(self.project)
        return chat

    @staticmethod
    def agree(chat):
        """The user's 同意 on every waiting card. Codex's maximum permissions are a switch like everyone's since
        2026-11-22, off at first, so her change waits for it too (it used to start at once)."""
        for card in chat.build_request_cards():
            try:
                chat.answer_build(card['id'], True)
            except KeyError:
                pass

    def wait_built(self, chat, seconds=60):
        """The change round she asked for runs on its own thread after the user's 同意."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            Base.agree(chat)  # (test_release borrows this method for its own tests)
            row = chat.last_build()
            if row and row['after'] is not None and not chat.busy_members():
                return row
            time.sleep(0.2)
        self.fail('她没有接着动手')


class RoutingTests(Base):
    """User 2026-11-11: being allowed to change files and being asked to are apart. A change round starts only from a
    member's own <要动手> (at once with maximum permissions, else a card) or the user's 同意 on a waiting card."""

    fake = Base.python_cli

    def setUp(self):
        super().setUp()
        self.stub_checkpoints()

    def kinds(self, chat):
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        return events

    def test_words_alone_never_start_a_change_round(self):
        chat = self.make({'codex': self.fake('codex'), 'gpt': Echo()})
        chat.set_power('codex', True)
        self.assertTrue(chat.starts_directly('codex'))  # switched on: her yes would start at once
        chat.set_power('codex', False)  # but a full round would write anyway: words alone are checked without it
        events = self.kinds(chat)
        for text in ('请用记忆工具打开工作记录 工678', '公开工资表', '开工了吗？', '接着做上次没做完的'):
            with self.subTest(text=text):
                plan = chat.change_plan(text, ['codex', 'gpt'])
                self.assertIsNone(plan['member'])
                self.assertEqual(plan['able'], ['codex'])  # may ask (<要动手>), is not told to change
                with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '只读'}):
                    chat.send('Codex，' + text)
        kinds = [k for k, _ in events]
        self.assertNotIn('build_start', kinds)
        self.assertNotIn('build_request', kinds)
        self.assertIsNone(chat.last_build())
        self.assertFalse((self.project / 'made_by_codex.txt').exists())
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')
        seen = json.loads((self.root / 'seen.json').read_text(encoding='utf-8'))
        self.assertEqual(seen['thread']['sandbox'], 'read-only')
        self.assertIn('用户明确要求改文件或运行命令时', seen['prompt'])
        self.assertIn('软件会先核对权限和存档', seen['prompt'])

    def test_her_request_starts_at_once_with_maximum_permissions_else_a_card(self):
        chat = self.make({'codex': self.fake('codex')})
        events = self.kinds(chat)
        self.assertFalse(chat.starts_directly('codex'))  # a switch like everyone's, off at first (2026-11-22)
        chat.set_power('codex', True)
        self.assertTrue(chat.starts_directly('codex'))
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('Codex，开始制作')
        self.wait_built(chat)
        self.assertTrue((self.project / 'made_by_codex.txt').exists())
        self.assertIn('build_done', [k for k, _ in events])  # switched on, she changes in the round itself, like everyone
        self.assertNotIn('build_request', [k for k, _ in events])

        chat = self.make({'codex': self.fake('codex'), 'claude': self.fake('claude')})
        events = self.kinds(chat)
        self.assertFalse(chat.starts_directly('claude'))  # her maximum permissions are off
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('Claude 开始制作')
        card = next(d for k, d in events if k == 'build_request')
        self.assertEqual(card['member'], 'claude')
        self.assertNotIn('build_start', [k for k, _ in events])
        self.assertFalse((self.project / 'made_by_claude.txt').exists())
        chat.answer_build(card['id'], False)

    def test_no_project_means_no_change_at_all(self):
        chat = self.make({'codex': self.fake('codex')}, project=False)
        self.assertEqual(chat.change_plan('开始制作', ['codex']), {'member': None, 'able': [], 'request': ''})
        chat.send('开始制作')
        self.assertFalse((self.project / 'made_by_codex.txt').exists())

    def test_the_container_folder_cannot_be_the_project(self):
        chat = self.make({'codex': self.fake('codex')}, project=False)
        with self.assertRaisesRegex(ValueError, '记忆容器'):
            chat.set_project(self.root)
        with self.assertRaisesRegex(ValueError, '不存在'):
            chat.set_project(self.root / 'nope')


class ChangeRoundTests(Base):
    fake = Base.python_cli

    def test_build_activity_is_available_while_working_and_cleared_afterwards(self):
        release = self.root / 'cli.release'
        self.enterContext(patch.dict(os.environ, {'FAKE_CLI_RELEASE': str(release)}))
        chat = self.make({'codex': self.fake('codex')})
        events = []
        received = threading.Event()
        def on_event(kind, data):
            events.append((kind, data))
            if kind == 'build_progress':
                received.set()
        chat.on_event = on_event
        self.enterContext(patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}))
        worker = threading.Thread(target=lambda: chat.send('Codex 开始制作 LIVE_PROGRESS'))
        self.addCleanup(worker.join)
        worker.start()
        try:
            deadline = time.time() + 20
            while not received.wait(0.2) and time.time() < deadline:
                self.agree(chat)  # her change waits for the user's 同意 (Codex's switch is off at first)
            self.assertTrue(received.is_set())
            state = chat.busy_members()['codex']['build_progress']
            self.assertEqual(state['activity'], '运行命令')
            self.assertGreaterEqual(state['updated'], state['started'])
        finally:
            release.touch()
        worker.join(20)
        self.assertFalse(worker.is_alive())
        self.wait_built(chat)  # her change round runs on its own thread after her <要动手>
        self.assertNotIn('codex', chat.busy_members())
        self.assertIn('build_done', [kind for kind, _ in events])

    def test_only_the_chosen_member_touches_the_project_and_changes_are_recorded(self):
        events = []
        chat = self.make({'codex': self.fake('codex'), 'claude': self.fake('claude')})
        chat.on_event = lambda k, d: events.append((k, d))
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            asked = chat.send('Codex 看到了吧，开始制作')  # maximum permissions off: she asks at the action
        self.assertFalse((self.project / 'made_by_codex.txt').exists())
        self.assertIsNone(asked['codex'].get('build'))
        self.assertNotIn('<要动手>', asked['codex']['text'])  # the request is a card, not words in the chat
        seen = json.loads((self.root / 'seen.json').read_text(encoding='utf-8'))
        self.assertIn(build.ASK_REQUEST, seen['prompt'])
        self.assertNotIn('这一轮你只能读项目，不能改文件', seen['prompt'])
        card = next(d for k, d in events if k == 'build_request')
        self.assertEqual((card['member'], card['what']), ('codex', '按用户说的改'))
        chat.answer_build(card['id'], True)  # the user clicks 同意
        self.wait_built(chat)
        self.assertTrue((self.project / 'made_by_codex.txt').exists())
        self.assertFalse((self.project / 'made_by_claude.txt').exists())  # Claude only discussed
        built = chat.last_build()
        self.assertEqual(json.loads(built['changes']), {'added': ['made_by_codex.txt'], 'deleted': [], 'modified': ['readme.txt']})
        self.assertIn('build_start', [k for k, _ in events])
        row = chat.last_build()
        self.assertEqual((row['member'], row['ok'], row['git']), ('codex', 1, int(bool(find_git()))))

    def test_claude_changes_files_with_edit_tools_but_no_shell(self):
        chat = self.make({'claude': self.fake('claude')})
        # Maximum permissions off: a clear request to write still needs her card.
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('Claude 帮我改一下 readme')
        self.assertFalse((self.project / 'made_by_claude.txt').exists())
        [card] = chat.build_request_cards()
        chat.answer_build(card['id'], True)
        self.wait_built(chat)
        self.assertTrue((self.project / 'made_by_claude.txt').exists())
        args = self.fake('claude').args('x', write=True)
        # 2026-11-06 (user approved the list): an approved change round can also run commands, so she can run the
        # tests herself; still no --dangerously-skip-permissions without maximum permissions.
        self.assertIn('--tools=Read,Edit,Write,Glob,Grep,Bash', args)
        self.assertIn('acceptEdits', args)
        self.assertNotIn('--dangerously-skip-permissions', args)



    def test_codex_full_access_only_in_a_change_round(self):
        codex = self.fake('codex')
        self.assertIn('danger-full-access', codex.args('x', write=True))
        self.assertIn('read-only', codex.args('x'))
        self.assertNotIn('workspace-write', codex.args('x', write=True))  # its sandbox locks the user out of new files

    def test_prompts_tell_each_member_its_part(self):
        members = {'codex': self.fake('codex'), 'claude': Echo()}
        chat = self.make(members)
        chat.send('开始制作')
        self.assertIn('这次只聊天和讨论，我不能改用户的文件', members['claude'].prompts[-1])
        self.wait_built(chat)
        self.assertEqual(len(members['claude'].prompts), 1)  # her change round is hers alone
        seen = (self.root / 'seen.json').read_text(encoding='utf-8')
        self.assertIn('用户要求你（Codex）修改项目', seen)
        self.assertIn(str(self.project).replace('\\', '\\\\'), seen)

    @unittest.skipUnless(find_git(), 'git is not installed on this machine')
    def test_a_change_round_can_be_undone_exactly(self):
        chat = self.make({'codex': self.fake('codex')})
        (self.project / 'untouched.txt').write_text('我自己的文件', encoding='utf-8')
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('开始制作')
        built = self.wait_built(chat)
        self.assertEqual((built['git'], bool(built['before']), bool(built['after'])), (1, True, True))
        self.assertTrue((self.project / 'made_by_codex.txt').exists())
        chat.rollback(built['id'])
        self.assertFalse((self.project / 'made_by_codex.txt').exists())
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')
        self.assertEqual((self.project / 'untouched.txt').read_text(encoding='utf-8'), '我自己的文件')
        self.assertFalse((self.project / '.git').exists())  # the project itself never gets a .git
        with self.assertRaisesRegex(RuntimeError, '已经退回过'):
            chat.rollback(built['id'])

    def test_without_git_changes_are_listed_but_cannot_be_undone(self):
        # found 2026-10-30: this was skipped on every machine with git, so the no-checkpoint path never ran.
        # Hide every place find_git looks (PATH, the bundled MinGit, candidate dirs, Program Files); the real git is untouched.
        real_which = paths.shutil.which
        nowhere = self.root / 'no-git'
        with patch.object(paths.shutil, 'which', lambda name, *a, **k: None if name in ('git', 'git.exe') else real_which(name, *a, **k)), \
                patch.object(paths, 'runtime_dir', return_value=nowhere), \
                patch.object(paths, 'candidate_dirs', return_value=[]), \
                patch.dict(os.environ, {'ProgramFiles': str(nowhere)}):
            self.assertIsNone(find_git())
            chat = self.make({'codex': self.fake('codex')})
            with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
                chat.send('开始制作')
            deadline = time.time() + 60  # her change round runs on its own thread; no checkpoint to wait on here
            while time.time() < deadline and (not chat.last_build() or chat.busy_members() or chat.build_waiters):
                self.agree(chat)
                time.sleep(0.2)
            built = chat.last_build()
            self.assertEqual((built['member'], built['ok'], built['git']), ('codex', 1, 0))
            self.assertEqual((built['before'], built['after']), (None, None))
            self.assertEqual(json.loads(built['changes']), {'added': ['made_by_codex.txt'], 'deleted': [], 'modified': ['readme.txt']})
            self.assertEqual((self.project / 'made_by_codex.txt').read_text(encoding='utf-8'), 'ok')
            edited = (self.project / 'readme.txt').read_text(encoding='utf-8')
            self.assertTrue(edited.startswith('原来的内容\nedited by codex'))  # the fake may be called again after echoing a tag
            with self.assertRaisesRegex(RuntimeError, '没有存档点'):
                chat.rollback(built['id'])
            self.assertTrue((self.project / 'made_by_codex.txt').exists())  # nothing was undone
            self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), edited)


class ScanTests(unittest.TestCase):
    def test_scan_and_diff(self):
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t)
            (p / 'a.txt').write_text('1')
            (p / '.godot').mkdir()
            (p / '.godot' / 'cache.bin').write_text('x')
            before = scan(p)
            (p / 'a.txt').write_text('22')
            (p / 'b.txt').write_text('new')
            self.assertEqual(diff(before, scan(p)), {'added': ['b.txt'], 'deleted': [], 'modified': ['a.txt']})
            self.assertNotIn('.godot/cache.bin', before)


@unittest.skipUnless(find_git(), 'git is not installed on this machine')
class ShadowTests(unittest.TestCase):
    def test_checkpoint_rollback_without_touching_the_project_git(self):
        with tempfile.TemporaryDirectory() as t:
            project, store = pathlib.Path(t) / 'game', pathlib.Path(t) / 'store'
            project.mkdir()
            (project / 'keep.txt').write_text('原来')
            (project / 'gone.txt').write_text('会被删')
            shadow = Shadow(project, store=store)
            before = shadow.snapshot('改动前')
            (project / 'keep.txt').write_text('被改了')
            (project / 'gone.txt').unlink()
            (project / 'new.txt').write_text('新加的')
            after = shadow.snapshot('改动后')
            self.assertEqual(shadow.changes(before, after), {'added': ['new.txt'], 'deleted': ['gone.txt'], 'modified': ['keep.txt']})
            shadow.rollback(before, after)
            self.assertEqual((project / 'keep.txt').read_text(), '原来')
            self.assertTrue((project / 'gone.txt').exists())
            self.assertFalse((project / 'new.txt').exists())
            self.assertFalse((project / '.git').exists())

    def test_test_scratch_folders_stay_out_of_checkpoints(self):
        # found 2026-10-29: a test temp file vanished mid `git add` and the whole checkpoint failed
        with tempfile.TemporaryDirectory() as t:
            project, store = pathlib.Path(t) / 'game', pathlib.Path(t) / 'store'
            for folder in ('.test-tmp/run', '.codex-test-tmp', 'sub/.test-tmp'):
                (project / folder).mkdir(parents=True)
                (project / folder / 'seg-000029.tmp').write_text('x')
            (project / 'keep.txt').write_text('原来')
            shadow = Shadow(project, store=store)
            before = shadow.snapshot('改动前')
            self.assertEqual(shadow._run('ls-files').split(), ['keep.txt'])
            self.assertEqual(sorted(scan(project)), ['keep.txt'])
            (project / '.test-tmp' / 'run' / 'more.tmp').write_text('y')
            after = shadow.snapshot('改动后')
            self.assertEqual(shadow.changes(before, after), {'added': [], 'deleted': [], 'modified': []})

    def test_older_store_that_tracked_scratch_folders_lets_go_of_them(self):
        with tempfile.TemporaryDirectory() as t:
            project, store = pathlib.Path(t) / 'game', pathlib.Path(t) / 'store'
            (project / '.test-tmp').mkdir(parents=True)
            (project / '.test-tmp' / 'old.tmp').write_text('x')
            (project / 'keep.txt').write_text('原来')
            shadow = Shadow(project, store=store)
            with patch('memorynet.checkpoint.SKIP_DIRS', {'.git'}):
                before = shadow.snapshot('旧版存档')
            self.assertIn('.test-tmp/old.tmp', shadow._run('ls-files').split())
            (project / 'keep.txt').write_text('被改了')
            after = shadow.snapshot('改动后')
            self.assertEqual(shadow._run('ls-files').split(), ['keep.txt'])
            self.assertEqual(shadow.changes(before, after), {'added': [], 'deleted': [], 'modified': ['keep.txt']})
            shadow.rollback(before, after)
            self.assertEqual((project / 'keep.txt').read_text(), '原来')
            self.assertTrue((project / '.test-tmp' / 'old.tmp').exists())

    def test_file_vanishing_mid_checkpoint_is_retried(self):
        # any member's scratch folder can hit this, not just the names in SKIP_DIRS
        with tempfile.TemporaryDirectory() as t:
            project, store = pathlib.Path(t) / 'game', pathlib.Path(t) / 'store'
            (project / 'tmp_test').mkdir(parents=True)
            (project / 'tmp_test' / 'seg.tmp').write_text('x')
            (project / 'keep.txt').write_text('原来')
            shadow = Shadow(project, store=store)
            real, calls = shadow._exec, []

            def flaky(*args):
                calls.append(args)
                if args[0] == 'add' and sum(a[0] == 'add' for a in calls) == 1:
                    (project / 'tmp_test' / 'seg.tmp').unlink()  # the member's test cleans up while git is reading
                    return type('R', (), {'returncode': 128, 'stdout': b'',
                                          'stderr': b"error: open(\"tmp_test/seg.tmp\"): No such file or directory\nfatal: adding files failed\n"})()
                return real(*args)
            with patch.object(shadow, '_exec', flaky), patch('memorynet.checkpoint.RETRY_WAIT', 0):
                before = shadow.snapshot('改动前')
            self.assertTrue(before)
            self.assertEqual(shadow.unsaved, [])
            self.assertEqual(shadow._run('ls-files').split(), ['keep.txt'])
            self.assertEqual(sum(a[0] == 'add' for a in calls), 2)

    def test_unchanged_project_reuses_the_last_checkpoint(self):
        # user decision 2026-11-02: chat rounds checkpoint before every answer; nothing changed, nothing new is saved
        with tempfile.TemporaryDirectory() as t:
            project, store = pathlib.Path(t) / 'game', pathlib.Path(t) / 'store'
            project.mkdir()
            (project / 'keep.txt').write_text('原来')
            shadow = Shadow(project, store=store)
            first = shadow.snapshot('改动前')
            self.assertEqual(shadow.snapshot('改动后'), first)
            self.assertEqual(shadow.snapshot('改动前'), first)
            self.assertEqual(shadow._run('rev-list', '--count', 'HEAD').strip(), '1')
            (project / 'keep.txt').write_text('被改了')
            second = shadow.snapshot('改动后')
            self.assertNotEqual(second, first)
            self.assertEqual(shadow.changes(first, second), {'added': [], 'deleted': [], 'modified': ['keep.txt']})
            self.assertEqual(shadow.changes(second, shadow.snapshot('改动前')), {'added': [], 'deleted': [], 'modified': []})

    def test_large_files_found_from_git_status_and_kept_out_while_large(self):
        with tempfile.TemporaryDirectory() as t:
            project, store = pathlib.Path(t) / 'game', pathlib.Path(t) / 'store'
            (project / 'art').mkdir(parents=True)
            (project / 'keep.txt').write_text('原来')
            (project / 'art' / 'big.png').write_bytes(b'x' * 2000)
            shadow = Shadow(project, store=store)
            with patch('memorynet.checkpoint.MAX_FILE', 1000), \
                    patch('memorynet.checkpoint.scan', side_effect=AssertionError('no full scan')):
                before = shadow.snapshot('改动前')
                self.assertEqual(shadow.skipped, ['art/big.png'])
                (project / 'later.bin').write_bytes(b'y' * 2000)
                after = shadow.snapshot('改动后')  # the earlier one stays skipped though git no longer lists it
                self.assertEqual(shadow.skipped, ['art/big.png', 'later.bin'])
                (project / 'art' / 'big.png').write_bytes(b'small')
                shadow.snapshot('改动后')
                self.assertEqual(shadow.skipped, ['later.bin'])
            self.assertEqual(sorted(shadow._run('ls-files').split()), ['art/big.png', 'keep.txt'])
            self.assertEqual(shadow.changes(before, after), {'added': [], 'deleted': [], 'modified': []})

    @unittest.skipUnless(os.name == 'nt', 'locks a file with the Windows API')
    def test_unreadable_file_does_not_sink_the_checkpoint(self):
        import ctypes
        with tempfile.TemporaryDirectory() as t:
            project, store = pathlib.Path(t) / 'game', pathlib.Path(t) / 'store'
            project.mkdir()
            (project / 'keep.txt').write_text('原来')
            (project / 'locked.txt').write_text('别的程序开着')
            kernel = ctypes.windll.kernel32
            kernel.CreateFileW.restype = ctypes.c_void_p
            handle = kernel.CreateFileW(str(project / 'locked.txt'), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, no sharing
            self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
            shadow = Shadow(project, store=store)
            try:
                with patch('memorynet.checkpoint.RETRY_WAIT', 0):
                    before = shadow.snapshot('改动前')
            finally:
                kernel.CloseHandle(ctypes.c_void_p(handle))
            self.assertEqual(shadow.unsaved, ['locked.txt'])
            self.assertEqual(shadow._run('ls-files').split(), ['keep.txt'])
            (project / 'keep.txt').write_text('被改了')
            after = shadow.snapshot('改动后')
            self.assertEqual(shadow.unsaved, [])
            # it was already there, just unreadable: not reported as new, and rollback leaves it alone
            self.assertEqual(shadow.changes(before, after), {'added': [], 'deleted': [], 'modified': ['keep.txt']})
            shadow.rollback(before, after)
            self.assertEqual((project / 'keep.txt').read_text(), '原来')
            self.assertEqual((project / 'locked.txt').read_text(), '别的程序开着')


class OthersChangedTests(Base):
    """User 2026-11-03: a claimed file someone else changed meanwhile is merged by line with the bundled git (only a
    real clash is left out and told to both); a chat round changing the project directly is told afterwards who
    else changed what; new chat writers wait for a publish to finish."""

    fake = Base.python_cli

    def setUp(self):
        super().setUp()
        self.stub_checkpoints()

    def chat(self):
        return self.make({'codex': self.fake('codex'), 'claude': self.fake('claude')})

    def outcome(self):
        return dict(reply='做好了', prompt_chars=0, sent_chars=0, fetches=0, seconds=0.0)

    def lines(self, *rows):
        return ''.join(r + '\n' for r in rows)

    def alongside(self, chat):
        """Claude holds another file of the project meanwhile."""
        chat.file_claims['claude'] = ['elsewhere.txt']
        chat.claim_roots['claude'] = chat.project_key(self.project)

    def test_an_unspecified_claim_can_write_any_project_file(self):
        chat = self.chat()
        chat._claim_builder('codex')
        self.assertIsNone(chat.file_claims['codex'])  # the whole project is hers
        def write(member, prompt, project):
            self.assertNotIn('认领范围', str(prompt))
            (pathlib.Path(project) / 'WORKLOG.md').write_text('记一笔', encoding='utf-8')
            return self.outcome()
        with patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
        self.assertNotIn('error', result)
        self.assertEqual((self.project / 'WORKLOG.md').read_text(encoding='utf-8'), '记一笔')
        self.assertFalse(result.get('unmerged_files'))

    def test_a_queued_job_keeps_its_scope_with_an_independent_or_dependent_step(self):
        chat = self.chat()
        self.alongside(chat)
        chat._claim_builder('codex', ['readme.txt'])
        self.assertEqual(chat.file_claims['codex'], ['readme.txt'])
        chat._release_claim('codex')
        chat._release_claim('claude')
        other = {'ticket': ('claude', ['b.txt']), 'needs': [], 'project': str(self.project),
                 'done': threading.Event(), 'stopped': threading.Event()}
        mine = {'ticket': ('codex', ['readme.txt']), 'needs': [], 'project': str(self.project),
                'done': threading.Event(), 'stopped': threading.Event()}
        after = {'ticket': ('claude', ['c.txt']), 'needs': [mine], 'project': str(self.project),
                 'done': threading.Event(), 'stopped': threading.Event()}
        for queued in ([other, after], [after]):
            with self.subTest(queued=len(queued)):
                chat.assignment_jobs[:] = [mine, *queued]
                chat.claim_queue[:] = [step['ticket'] for step in chat.assignment_jobs]
                self.assertEqual(chat._claim_builder('codex', ['readme.txt'], job=mine), 'codex')
                self.assertEqual(chat.file_claims['codex'], ['readme.txt'])
                self.assertIsNone(chat.building)
                chat._release_claim('codex')
        chat.assignment_jobs.clear()
        chat.claim_queue.clear()

    def test_merge_lines_merges_apart_and_refuses_the_same_lines(self):
        if not find_git():
            self.skipTest('没有 git')
        base = self.lines('一', '二', '三', '四')
        merged = build.merge_lines(base.encode(), self.lines('一改', '二', '三', '四').encode(),
                                   self.lines('一', '二', '三', '四改').encode())
        self.assertEqual(merged.decode(), self.lines('一改', '二', '三', '四改'))
        self.assertIsNone(build.merge_lines(base.encode(), self.lines('甲', '二', '三', '四').encode(),
                                            self.lines('乙', '二', '三', '四').encode()))

    def test_an_outside_edit_on_other_lines_is_merged_by_line(self):
        if not find_git():
            self.skipTest('没有 git')
        chat = self.chat()
        (self.project / 'readme.txt').write_text(self.lines('一', '二', '三', '四', '五'), encoding='utf-8')
        self.alongside(chat)
        chat._claim_builder('codex', ['readme.txt', 'other.txt'])
        def write(member, prompt, project):
            work = pathlib.Path(project)
            (work / 'readme.txt').write_text(self.lines('一改', '二', '三', '四', '五'), encoding='utf-8')
            (work / 'other.txt').write_text('新文件', encoding='utf-8')
            (self.project / 'readme.txt').write_text(self.lines('一', '二', '三', '四', '五改'), encoding='utf-8')
            return self.outcome()
        with patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
        self.assertNotIn('error', result)
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), self.lines('一改', '二', '三', '四', '五改'))
        self.assertEqual((self.project / 'other.txt').read_text(encoding='utf-8'), '新文件')
        self.assertEqual(result['unmerged_files'], [])

    def test_a_clash_on_the_same_lines_is_left_alone_and_both_are_told(self):
        if not find_git():
            self.skipTest('没有 git')
        chat = self.chat()
        notices = []
        chat.on_event = lambda k, d: notices.append(d['text']) if k == 'notice' else None
        (self.project / 'readme.txt').write_text(self.lines('一', '二'), encoding='utf-8')
        self.alongside(chat)
        chat._claim_builder('codex', ['readme.txt', 'other.txt'])
        def write(member, prompt, project):
            work = pathlib.Path(project)
            (work / 'readme.txt').write_text(self.lines('一 Codex', '二'), encoding='utf-8')
            (work / 'other.txt').write_text('新文件', encoding='utf-8')
            (self.project / 'readme.txt').write_text(self.lines('一 Claude', '二'), encoding='utf-8')
            chat.net.db.execute("INSERT INTO builds(turn, member, project, trigger, git, changes, ok, created) "
                                "VALUES(0,'claude',?,'',0,?,1,?)", (str(self.project),
                                json.dumps({'added': [], 'deleted': [], 'modified': ['readme.txt']}),
                                time.strftime('%Y-%m-%d %H:%M:%S')))
            return self.outcome()
        with patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
        self.assertNotIn('error', result)
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), self.lines('一 Claude', '二'))
        self.assertEqual((self.project / 'other.txt').read_text(encoding='utf-8'), '新文件')  # the rest went in
        self.assertEqual(result['unmerged_files'], ['readme.txt'])
        archive = pathlib.Path(result['unmerged_archive'])
        self.assertTrue(archive.is_file())
        with zipfile.ZipFile(archive) as saved:
            self.assertEqual(saved.read('files/readme.txt').decode().replace('\r\n', '\n'), self.lines('一 Codex', '二'))
            self.assertEqual(saved.read('base/readme.txt').decode().replace('\r\n', '\n'), self.lines('一', '二'))
            self.assertEqual(saved.read('project/readme.txt').decode().replace('\r\n', '\n'), self.lines('一 Claude', '二'))
        self.assertIn(str(archive), chat.notices_block('codex'))
        self.assertTrue(archive.is_relative_to(self.project))
        chat._claim_builder('codex', ['other.txt'])
        def read_archive(member, prompt, project):
            copied = pathlib.Path(project) / archive.relative_to(self.project)
            self.assertEqual(copied.read_bytes(), archive.read_bytes())
            return self.outcome()
        with patch.object(chat, '_timed', side_effect=read_archive):
            self.assertNotIn('error', chat._build('codex', '', ''))
        self.assertTrue(any('改到了同一处' in t and 'Claude' in t and 'Codex' in t for t in notices))
        told = {r['member'] for r in chat.net.db.execute("SELECT member FROM notices WHERE member<>'' AND told=0")}
        self.assertEqual(told, {'claude', 'codex'})

    def test_merge_base_is_the_copy_even_if_the_project_changes_during_copy(self):
        import shutil
        chat = self.chat()
        (self.project / 'readme.txt').write_text(self.lines('一', '二', '三', '四', '五'), encoding='utf-8')
        self.alongside(chat)
        chat._claim_builder('codex', ['readme.txt'])
        copy = shutil.copytree
        def copy_then_edit(source, destination, **kwargs):
            result = copy(source, destination, **kwargs)
            if pathlib.Path(source) == self.project:
                (self.project / 'readme.txt').write_text(self.lines('一', '二', '三', '四', '用户改五'), encoding='utf-8')
            return result
        def write(member, prompt, project):
            (pathlib.Path(project) / 'readme.txt').write_text(self.lines('成员改一', '二', '三', '四', '五'), encoding='utf-8')
            return self.outcome()
        with patch.object(shutil, 'copytree', side_effect=copy_then_edit), patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
        self.assertNotIn('error', result)
        self.assertEqual(result['unmerged_files'], [])
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), self.lines('成员改一', '二', '三', '四', '用户改五'))

    def test_failed_archive_preserves_the_working_copy(self):
        chat = self.chat()
        self.alongside(chat)
        chat._claim_builder('codex', ['readme.txt'])
        works = []
        def write(member, prompt, project):
            work = pathlib.Path(project)
            works.append(work)
            (work / 'readme.txt').write_text('未合回的内容', encoding='utf-8')
            (self.project / 'readme.txt').write_text('别人的内容', encoding='utf-8')
            return self.outcome()
        try:
            with patch.object(chat, '_timed', side_effect=write), patch.object(chat, '_archive_unmerged', side_effect=OSError('模拟磁盘错误')):
                result = chat._build('codex', '', '')
            self.assertEqual(result['unmerged_files'], ['readme.txt'])
            self.assertEqual((works[0] / 'readme.txt').read_text(encoding='utf-8'), '未合回的内容')
            self.assertIn(str(works[0]), chat.notices_block('codex'))
        finally:
            if works:
                # Only the test's own copy, created in the system temporary directory.
                self.assertEqual(works[0].parent.parent, pathlib.Path(tempfile.gettempdir()))
                self.assertTrue(works[0].parent.name.startswith('leswi-build-'))
                chat._drop_copy(str(works[0].parent))


    def test_direct_chat_test_finishes_while_external_publish_is_running(self):
        from memorynet import release
        publishing_home = self.root / 'publishing-app'
        publishing_home.mkdir()
        (publishing_home / 'release.lock').write_text(str(os.getpid()), encoding='utf-8')
        results = []
        with patch.object(release, 'app_home', return_value=publishing_home), \
                patch.object(release, 'publishing', wraps=release.publishing) as publishing:
            chat = self.chat()
            def write(*args, **kwargs):
                (self.project / 'readme.txt').write_text('测试改动', encoding='utf-8')
                return self.outcome()
            with patch.object(chat, '_timed', side_effect=write):
                worker = threading.Thread(target=lambda: results.append(chat._free_change('codex', '', '')))
                worker.start()
                try:
                    worker.join(20)
                    self.assertFalse(worker.is_alive(), '测试不应等待外部发布结束')
                    self.assertTrue(release.publishing(publishing_home))
                    self.assertNotIn('error', results[0])
                    self.assertFalse(results[0].get('project_held'))
                    self.assertIsNotNone(results[0].get('build'))
                    self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '测试改动')
                    self.assertEqual(publishing.call_args_list[0].args, (self.root / 'release-home',))
                finally:
                    chat._cancel('codex').set()
                    worker.join()
            self.assertFalse(worker.is_alive())


    def test_a_direct_change_says_afterwards_who_else_changed_what(self):
        chat = self.chat()
        began = time.strftime('%Y-%m-%d %H:%M:%S')
        mine = {'modified': ['readme.txt', 'a.py'], 'added': [], 'deleted': []}
        record = {'project': str(self.project), 'changes': mine, 'shared': [], 'id': 0}
        self.assertEqual(chat._direct_clash('claude', record, began), '')  # nobody else on it
        chat.net.db.execute("INSERT INTO builds(turn, member, project, trigger, git, changes, ok, created) "
                            "VALUES(0,'codex',?,'',0,?,1,?)", (str(self.project),
                            json.dumps({'added': [], 'deleted': [], 'modified': ['a.py']}), began))
        chat.file_claims['codex'] = ['readme.txt']
        chat.claim_roots['codex'] = chat.project_key(self.project)
        chat.release_pending = 1
        try:
            said = chat._direct_clash('claude', dict(record, shared=['codex']), began)
        finally:
            chat.release_pending = 0
            chat.file_claims.clear()
            chat.claim_roots.clear()
        self.assertIn('Claude 和 Codex 同时在聊天里直接改项目，两人都改了：a.py', said)
        self.assertIn('Codex 正按分工在改这些文件，Claude 刚在聊天里直接改到了：readme.txt', said)
        self.assertNotIn('只提醒，没有拦下', said)

    def test_clash_lines_are_kept_once_when_the_window_also_keeps_notices(self):
        # found 2026-11-09: each "同时在改" / "没有合并" line showed twice, kept by the room and again by the window
        from memorynet.web import WebApp
        chat = self.chat()
        chat.on_event = lambda k, d: WebApp.keep_event(chat, k, d)
        chat._tell_clash('codex', ['readme.txt'], time.strftime('%Y-%m-%d %H:%M:%S'))
        self.assertEqual(sum('没有合并' in n['text'] for n in chat.notices()), 1)
        def write(*args, **kwargs):
            (self.project / 'readme.txt').write_text('聊天里改', encoding='utf-8')
            return self.outcome()
        with patch.object(chat, '_timed', side_effect=write), \
                patch.object(chat, '_direct_clash', return_value='Claude 和 Codex 同时在聊天里直接改项目'):
            chat._free_change('claude', '', '')
        self.assertEqual(sum('同时在聊天里直接改项目' in n['text'] for n in chat.notices()), 1)


if __name__ == '__main__':
    unittest.main()
