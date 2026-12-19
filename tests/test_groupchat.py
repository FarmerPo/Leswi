import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import build, chapters, connectors, paths
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels

HERE = pathlib.Path(__file__).resolve().parent


class CLITests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        patcher = patch.object(paths, 'APP_DATA', self.root / 'appdata')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = self.root / 'seen.json'
        os.environ['FAKE_CLI_LOG'] = str(self.log)
        os.environ['OPENAI_API_KEY'] = 'should-not-pass'
        self.addCleanup(os.environ.pop, 'OPENAI_API_KEY', None)

    def fake(self, provider):
        # A .cmd shim, like the npm installs: exercises the PowerShell stdin path.
        shim = self.root / f'{provider}.cmd'
        shim.write_text(f'@"{sys.executable}" "{HERE / "fake_cli.py"}" {provider} %*\r\n', encoding='utf-8')
        return CLIConnector(provider, exe=str(shim), timeout=20)

    def test_prompt_reaches_the_tool_intact_through_stdin_in_a_neutral_folder(self):
        tricky = '第一行\n引号"与\'单引号 & | % ^ < > $env:PATH `反引号\n最后一行：你好'
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider):
                reply = self.fake(provider).send(tricky)
                seen = json.loads(self.log.read_text(encoding='utf-8'))
                self.assertEqual(seen['prompt'].rstrip('\r\n'), tricky)
                self.assertEqual(reply.strip(), '收到：最后一行：你好')
                self.assertFalse(seen['api_key'])
                self.assertEqual(pathlib.Path(seen['cwd']).resolve(), (self.root / 'appdata' / 'work' / provider).resolve())
                self.assertEqual(list((self.root / 'appdata' / 'work' / provider).iterdir()), [])  # temp output removed
        self.assertIn('read-only', self.fake('codex').args('x'))  # phase 3: Codex may not change files

    def test_login_status_is_shown_in_chinese(self):
        self.assertEqual(CLIConnector.status_text(True, 'Logged in using ChatGPT'), '已登录 · ChatGPT 账号')
        self.assertEqual(CLIConnector.status_text(True, 'Logged in using an API key'), '已登录 · API 密钥')
        self.assertEqual(CLIConnector.status_text(False, 'Not logged in'), '未登录')

    @unittest.skipUnless(os.name == 'nt', 'the official one-line installers are for Windows')
    def test_login_installs_the_missing_command_line_first(self):
        # user 12-09: not installed -> the same sign-in window installs the official program, then logs in
        for provider, url, login in (('claude', 'https://claude.ai/install.ps1', 'claude auth login'),
                                     ('codex', 'https://chatgpt.com/codex/install.ps1', 'codex login')):
            with self.subTest(provider=provider), patch.object(connectors, 'resolve', return_value=None), \
                    patch.object(connectors.subprocess, 'Popen') as popen:
                self.assertIs(CLIConnector(provider).login(), popen.return_value)  # the sign-in follows this window
                args = popen.call_args.args[0]
                self.assertEqual(args[:2], ['powershell.exe', '-NoExit'])
                script = args[-1]
                # logs in only once the command is there; otherwise the window says so and closes (Codex 12-09)
                self.assertLess(script.index(f'irm {url} | iex'), script.index(f'Get-Command {provider}'))
                self.assertLess(script.index(f'Get-Command {provider}'), script.index(f'& {login}'))
                self.assertLess(script.index(f'& {login}'), script.index('exit 1'))
                # Codex's installer would ask "Start Codex now?" and hold the login up
                self.assertEqual(script.find("$env:CODEX_NON_INTERACTIVE = '1'") == 0, provider == 'codex')
        # Codex 12-09: a name with a quote broke the whole script; the install's end is a file, not the command on disk
        for name in ("Lily's Claude", 'Claude’s'):
            with self.subTest(name=name), patch.object(connectors, 'resolve', return_value=None), \
                    patch.object(connectors.subprocess, 'Popen') as popen:
                member = CLIConnector('claude')
                member.label = name
                window = member.login()
                script = popen.call_args.args[0][-1]
            with self.subTest(name=name):
                parse = subprocess.run(
                    ['powershell.exe', '-NoProfile', '-Command',
                     '[Console]::InputEncoding = [Text.Encoding]::UTF8; $e = $null; '
                     '[void][Management.Automation.Language.Parser]::ParseInput([Console]::In.ReadToEnd(), [ref]$null, [ref]$e); '
                     '$e.Count'], input=script.encode('utf-8'), capture_output=True, timeout=60)
                self.assertEqual(parse.stdout.strip(), b'0', parse.stderr)
                ended = re.search(r"New-Item -ItemType File -Force -Path '([^']+)'", script).group(1)
                self.assertLess(script.index('| iex'), script.index(ended))
                self.assertTrue(window.installing())
                pathlib.Path(ended).touch()
                self.assertFalse(window.installing())
                self.assertFalse(os.path.exists(ended), 'the end file was left in the temp folder')
                self.assertFalse(window.installing())
        with patch.object(connectors.subprocess, 'Popen') as popen:  # installed: only the login, as before
            self.assertIsNone(CLIConnector('codex', exe='C:/x/codex.exe').login())
            self.assertEqual(popen.call_args.args[0], ['cmd.exe', '/k', 'C:/x/codex.exe', 'login'])

    def test_failure_is_reported_with_the_tools_own_message(self):
        with self.assertRaisesRegex(RuntimeError, 'quota exhausted'):
            self.fake('claude').send('FAIL')

    def test_status_probe_does_not_replace_the_last_send_record(self):
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider):
                connector = self.fake(provider)
                connector.send('只读检查')
                sent = self.log.read_bytes()
                self.assertFalse(connector.status()[0])
                self.assertEqual(self.log.read_bytes(), sent)

    def test_stop_kills_the_tool(self):
        stop = threading.Event()
        threading.Timer(1.0, stop.set).start()
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, '已停止'):
            self.fake('codex').send('SLEEP', stop)
        self.assertLess(time.monotonic() - started, 10)

    def live_cli(self, provider):
        # Test pipe delivery independently of PowerShell startup; other CLI tests cover the shim.
        release = self.root / f'{provider}.release'
        self.enterContext(patch.dict(os.environ, {'FAKE_CLI_RELEASE': str(release)}))
        connector = CLIConnector(provider, exe=sys.executable, timeout=20)
        args = connector.args
        connector.args = lambda *a, **kw: ['-B', str(HERE / 'fake_cli.py'), provider, *args(*a, **kw)]
        return connector, release

    def test_build_activity_arrives_before_cli_finishes(self):
        for provider, expected in [('codex', '运行命令'), ('claude', '查看项目文件')]:
            with self.subTest(provider=provider):
                connector, release = self.live_cli(provider)
                received, stop = threading.Event(), threading.Event()
                activities, answers, errors = [], [], []
                def progress(activity):
                    activities.append(activity)
                    received.set()
                def send():
                    try:
                        answers.append(connector.send('LIVE_PROGRESS', stop, project=self.root, progress=progress))
                    except Exception as exc:
                        errors.append(exc)
                worker = threading.Thread(target=send)
                worker.start()
                try:
                    self.assertTrue(received.wait(10))
                    self.assertTrue(worker.is_alive())
                    self.assertFalse(release.exists())
                finally:
                    release.touch()
                    if not received.is_set():
                        stop.set()
                    worker.join(10)
                    if worker.is_alive():
                        stop.set()
                        worker.join()
                        self.fail('CLI 线程没有结束')
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(activities, [expected])
                self.assertTrue(answers)
        self.assertIsNone(CLIConnector.activity({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'reading'}]}}))

    def test_activity_is_delivered_before_a_slow_journal_write(self):
        for provider, expected in [('codex', '运行命令'), ('claude', '查看项目文件')]:
            with self.subTest(provider=provider):
                connector, cli_release = self.live_cli(provider)
                stop = threading.Event()
                received, saving, release = threading.Event(), threading.Event(), threading.Event()
                activities, answers, errors = [], [], []
                class Journal:
                    def event(self, source, value):
                        saving.set()
                        if not release.wait(20):
                            raise RuntimeError('test journal was not released')
                def notify(activity):
                    activities.append(activity)
                    received.set()
                def send():
                    try:
                        answers.append(connector.send('LIVE_PROGRESS', stop, project=self.root,
                                                      progress=notify, journal=Journal()))
                    except Exception as exc:
                        errors.append(exc)
                worker = threading.Thread(target=send)
                worker.start()
                try:
                    self.assertTrue(saving.wait(10))
                    self.assertTrue(received.is_set(), 'saving a work record must not delay the activity callback')
                    self.assertTrue(worker.is_alive())
                    self.assertFalse(cli_release.exists())
                finally:
                    release.set()
                    cli_release.touch()
                    if not saving.is_set():
                        stop.set()
                    worker.join(10)
                    if worker.is_alive():
                        stop.set()
                        worker.join()
                        self.fail('CLI 线程没有结束')
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(activities, [expected])
                self.assertTrue(answers)


class FakeMember:
    def __init__(self, name, barrier=None, fail=False, reply=None):
        self.label, self.barrier, self.fail, self.reply = name, barrier, fail, reply
        self.prompts, self.spans = [], []

    def send(self, prompt, cancelled=None):
        start = time.monotonic()
        self.prompts.append(prompt)
        if self.barrier:
            self.barrier.wait()  # a member called one after another can never pass this
        if self.fail:
            raise RuntimeError(self.label + ' 额度用完')
        self.spans.append((start, time.monotonic()))
        return self.reply or f'我是{self.label}。<记忆>[{{"种类":"事实","标题":"{self.label}看过这条消息","内容":"测试"}}]</记忆>'

    def status(self):
        return True, '可用'


class SlowModels(FakeModels):
    def __init__(self, delay):
        super().__init__()
        self.delay = delay

    def embed(self, texts, query=False):
        if query:
            time.sleep(self.delay)
        return super().embed(texts, query)


class GroupChatTests(unittest.TestCase):
    def make(self, members, models=None):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        events = []
        chat = GroupChat(pathlib.Path(t.name) / 'c', members=members, models=models or FakeModels(),
                         on_event=lambda k, d: events.append((k, d)), autosave_seconds=3600,
                         lit_score=0.35, warm_score=0.25)
        chat.release_home = pathlib.Path(t.name) / 'release-home'
        chat.start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat, events

    def test_context_trace_distinguishes_preparation_and_each_members_delivery(self):
        codex, claude = FakeMember('Codex'), FakeMember('Claude', fail=True)
        chat, events = self.make({'codex': codex, 'claude': claude})
        chat.net.set_setting('dev_mode', 1)
        private = '只有连接收到的上下文里才有这段正文'
        original = chat.net.record('user', private)
        with patch.object(chat.caretaker, '_prelight', side_effect=lambda _text, done, uid: (
                chat.caretaker.turn_originals.update({uid: [(original, 1)]}), done.set())):
            chat.net.set_setting('recent_rounds', 0)
            chat.send('帮我回想', targets=['codex', 'claude'])
        prepare = next(data['trace'] for kind, data in events if kind == 'memory')
        deliveries = {data['member']: data for kind, data in events if kind == 'memory_delivery'}
        self.assertEqual(set(prepare['members']), {'codex', 'claude'})
        self.assertIn(f'原话 #{original}', prepare['members']['codex'])
        self.assertTrue(deliveries['codex']['confirmed'])
        self.assertFalse(deliveries['claude']['confirmed'])
        for data in deliveries.values():
            self.assertEqual(data['round'], prepare['round'])
            self.assertIn(original, data['sources'][0]['originals'])
            self.assertNotIn(private, repr(data))
        self.assertIn(private, codex.prompts[0])

        events.clear()
        chat.net.set_setting('dev_mode', 0)
        chat.send('正常聊天', targets=['codex'])
        self.assertIsNone(next(data['trace'] for kind, data in events if kind == 'memory'))
        self.assertFalse(any(kind == 'memory_delivery' for kind, _ in events))

    def test_drawing_traces_only_the_memory_that_survives_prompt_trimming(self):
        drawer = FakeMember('Codex', reply='画好了。')
        drawer.can_draw = True
        drawer.send = lambda prompt, *_args, **_options: drawer.prompts.append(prompt) or '画好了。'
        chat, events = self.make({'codex': drawer})
        chat.net.set_setting('dev_mode', 1)
        chat.net.set_setting('recent_rounds', 0)
        first = chat.net.record('ai', '\r\n 保留的原话正文' + '前' * 175, member='codex', lane='旧对话')
        second = chat.net.record('user', '后面的原话正文', lane='旧对话')
        lane = '画图附栏'
        chapter_ids = []
        for title, summary in (('前面的章节', ''), ('后面的章节', '乙' * 600)):
            original = chat.net.record('user', title, lane=lane)
            chapter = chat.net.db.execute(
                'INSERT INTO chapters(title, line, first_round, last_round, rounds, written, created, updated) '
                "VALUES(?, ?, ?, ?, 1, 1, '', '')", (title, summary, original, original)).lastrowid
            chat.net.db.execute('INSERT INTO chapter_rounds VALUES(?, ?)', (chapter, original))
            chapter_ids.append(chapter)
        chat.net.db.execute('UPDATE chapters SET line=? WHERE id=?',
                            (f'提到另一个编号\r\n第 {chapter_ids[1]} 章 引用\n' + '甲' * 320, chapter_ids[0]))

        def prelight(_text, done, uid):
            chat.caretaker.turn_originals[uid] = [(first, 1), (second, 1)]
            done.set()

        with (patch.object(chat.caretaker, '_prelight', side_effect=prelight),
              patch.object(chapters, 'own_quote', return_value='　我当时说：“固定的测试引语。”')):
            with patch.object(chat, 'DRAW_MEMORY_CHARS', 3000):
                chat.send('画一张图', way=('draw', ['codex']), fresh=True, lane=lane)
            full_prompt = drawer.prompts[-1]
            self.assertIn(f'原话 #{first}（我，', full_prompt)
            memory_heading = '[可能相关的记忆，只作参考]\n'
            before_first_body = full_prompt.index('保留的原话正文') - full_prompt.index(memory_heading) - len(memory_heading)
            for cap, expected_chapters, expected_originals in (
                    (120, chapter_ids[:1], []), (before_first_body, chapter_ids, []),
                    (before_first_body + 1, chapter_ids, [first]), (1200, chapter_ids, [first]),
                    (3000, chapter_ids, [first, second])):
                with self.subTest(cap=cap), patch.object(chat, 'DRAW_MEMORY_CHARS', cap):
                    events.clear()
                    chat.send('画一张图', way=('draw', ['codex']), fresh=True, lane=lane)
                    prompt = drawer.prompts[-1]
                    self.assertIn('前面的章节', prompt)
                    self.assertEqual('后面的章节' in prompt, chapter_ids[1] in expected_chapters)
                    excerpt = prompt.split(memory_heading, 1)[1].split('\n\n[', 1)[0]
                    self.assertEqual(excerpt[before_first_body:before_first_body + 1], '保' if first in expected_originals else '')
                    self.assertEqual('后面的原话正文' in prompt, second in expected_originals)
                    prepared = next(data['trace'] for kind, data in events if kind == 'memory')
                    self.assertIn(f'原话 #{second}', prepared['members']['codex'])
                    deliveries = [data for kind, data in events if kind == 'memory_delivery']
                    self.assertEqual(len(deliveries), 1)
                    data = deliveries[0]
                    self.assertEqual((data['member'], data['round'], data['lane'], data['confirmed']),
                                     ('codex', prepared['round'], lane, True))
                    self.assertEqual(data['sources'][0]['chapters'], expected_chapters)
                    self.assertEqual(data['sources'][0]['originals'], expected_originals)
                    self.assertNotIn('保留的原话正文', repr(data))

    def test_chat_tool_pictures_are_collected_into_the_reply_and_gallery(self):
        member = FakeMember('codex', reply='图给你。')
        collected = []
        png = b'\x89PNG fake'
        def take_drawn(since, pictures):
            collected.append(since)
            pictures.append(('chat.png', png, 'png'))
        member.take_drawn, member.can_draw = take_drawn, True
        chat, events = self.make({'codex': member})
        chat.gallery.thumbnailer = lambda raw: b'thumb'
        result = chat.send('你好')['codex']
        item = chat.gallery.all()[0]
        self.assertEqual(item['reply'], result['id'])
        self.assertEqual(chat.gallery.picture(item['id'])[0], png)
        reply = next(d for k, d in events if k == 'reply')
        self.assertTrue(reply['drew'])
        self.assertEqual(reply['gallery'][0]['id'], item['id'])
        self.assertFalse(reply['asked_to_draw'])
        self.assertEqual(len(collected), 1)

    def test_a_member_who_cannot_draw_never_takes_codex_pictures(self):
        # Review 67: Claude's connector has take_drawn too (shared class); her chat must not take or clear Codex's folder.
        claude = FakeMember('claude', reply='我看看。')
        called = []
        claude.take_drawn = lambda since, pictures: called.append(since)
        claude.can_draw = False
        chat, events = self.make({'claude': claude})
        chat.send('你好')
        self.assertEqual(called, [])
        self.assertEqual(chat.gallery.all(), [])
        self.assertFalse(CLIConnector('claude').can_draw)
        self.assertTrue(CLIConnector('codex').can_draw)

    def test_four_approved_drawings_wait_for_a_busy_member_and_continue_after_failure(self):
        self._check_approved_drawings(fail_second=True)

    def test_four_approved_drawings_all_complete_in_order(self):
        self._check_approved_drawings()

    def _check_approved_drawings(self, fail_second=False):
        entered, release = threading.Event(), threading.Event()
        calls = []
        class Drawer(FakeMember):
            can_draw = True
            def send(self, prompt, cancelled=None, **options):
                if 'drawn' not in options:
                    if not entered.is_set():
                        entered.set()
                        if not release.wait(5):
                            raise RuntimeError('测试没有释放聊天')
                    return '无'
                calls.append(str(prompt))
                if fail_second and len(calls) == 2:
                    raise RuntimeError('测试第二张失败')
                options['drawn'].append(('a.png', b'\x89PNG fake', 'png'))
                return '画好了。'
        chat, events = self.make({'codex': Drawer('codex')})
        chat.gallery.thumbnailer = lambda raw: b'thumb'
        workers, errors = [], []
        def run(action):
            try:
                action()
            except Exception as exc:
                errors.append(exc)
        worker = threading.Thread(target=lambda: run(lambda: chat.send('你好')))
        worker.start()
        workers.append(worker)
        self.assertTrue(entered.wait(5))
        for n in range(4):
            rid = str(n)
            chat.skill_requests[rid] = {'label': 'Claude', 'request': f'申请{n}', 'count': 1}
            worker = threading.Thread(target=lambda rid=rid: run(lambda: chat.answer_skill(rid, True)))
            worker.start()
            workers.append(worker)
            with chat.draw_ready:
                self.assertTrue(chat.draw_ready.wait_for(lambda: len(chat.draw_queue) == n + 1, timeout=5))
        self.assertEqual(calls, [])
        release.set()
        for worker in workers:
            worker.join(10)
            self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 4)
        for n, prompt in enumerate(calls):
            self.assertIn(f'申请{n}', prompt)
        self.assertEqual(len(chat.gallery.all()), 3 if fail_second else 4)
        self.assertEqual(chat.draw_queue, [])
        self.assertFalse(chat.busy_members())
        if fail_second:
            self.assertTrue(any(k == 'error' and '测试第二张失败' in d['text'] for k, d in events))

    def test_a_picture_drawn_during_joint_discussion_is_delivered_publicly(self):
        codex = FakeMember('codex', reply='我的建议。')
        pictures = [('draft.png', b'\x89PNG fake', 'png')]
        def collect(since, drawn):
            drawn.extend(pictures)
            pictures.clear()
        codex.take_drawn, codex.can_draw = collect, True
        chat, events = self.make({'codex': codex, 'claude': FakeMember('claude')})
        chat.gallery.thumbnailer = lambda raw: b'thumb'
        held = threading.Event()
        on_event = chat.on_event
        chat.on_event = lambda k, d: (on_event(k, d), held.set() if k == 'call_held' else None)
        chat.send('一起商量', way=('discuss', ['codex', 'claude']))
        self.assertTrue(held.wait(5))
        self.assertTrue(chat._stop_calls())
        self.assertEqual(len(chat.gallery.all()), 1)
        delivered = [d for k, d in events if k == 'reply' and d['drew']]
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]['member'], 'codex')

    def test_stopping_cancels_an_approved_drawing_waiting_for_the_member(self):
        chat, events = self.make({'codex': FakeMember('codex')})
        chat.busy['codex'] = {'task': '正在聊天'}
        chat.skill_requests['a'] = {'label': 'Claude', 'request': '画一张', 'count': 1}
        worker = threading.Thread(target=lambda: chat.answer_skill('a', True, 'codex'))
        worker.start()
        with chat.draw_ready:
            self.assertTrue(chat.draw_ready.wait_for(lambda: bool(chat.draw_queue), timeout=5))
        chat.stop_round('codex')
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(chat.draw_queue, [])
        self.assertEqual(chat.gallery.all(), [])

    def test_old_originals_and_explicit_fetch_use_local_time(self):
        from memorynet.groupchat import _local, said_at
        chat, events = self.make({'codex': FakeMember('codex')})
        oid = chat.net.record('user', '旧决定')
        stamp = '2026-11-02T01:30:00+00:00'
        chat.net.db.execute('UPDATE originals SET created=? WHERE id=?', (stamp, oid))
        local = datetime.datetime.fromisoformat(stamp).astimezone()
        self.assertEqual(_local(stamp), local)
        self.assertEqual(_local(stamp[:19]), local)
        fetched = chat._originals('codex', [oid])[0]
        self.assertIn(said_at(stamp), fetched)
        chat.caretaker.turn_originals[oid + 1] = [(oid, 1.0)]
        with patch.object(chat.net, 'care_recent_rounds', return_value=[]):
            self.assertIn(said_at(stamp), chat.old_originals(oid + 1))

    def test_old_originals_read_her_own_lines_as_mine(self):
        # User 2026-11-19: what she said before is her own words, so she reads "我", not her name.
        chat, events = self.make({'codex': FakeMember('codex'), 'claude': FakeMember('claude')})
        chat.net.record('user', '叫我小鱼')
        said = chat.net.record('ai', '好，以后叫你小鱼', member='claude')
        uid = chat.net.record('user', '你还记得叫我什么吗')
        chat.caretaker.turn_originals[uid] = [(said, 1.0)]
        with patch.object(chat.net, 'care_recent_rounds', return_value=[]):
            block = chat.old_originals(uid)  # the real block; prelight in _prepare would refill turn_originals
        with patch.object(chat, 'old_originals', return_value=block):
            out = chat._prepare('你还记得叫我什么吗', ['codex', 'claude'], uid)
        self.assertIn(f'原话 #{said}（我，', out['claude'])
        name = chat.label('claude')
        self.assertNotIn(f'原话 #{said}（{name}，', out['claude'])
        self.assertIn(f'原话 #{said}（{name}，', out['codex'])

    def test_everyone_answers_at_the_same_time_and_notes_are_split_off(self):
        barrier = threading.Barrier(3, timeout=5)
        members = {m: FakeMember(m, barrier) for m in ('codex', 'claude', 'gpt')}
        chat, events = self.make(members)
        results = chat.send('大家好')
        spans = [s for m in members.values() for s in m.spans]
        self.assertLess(max(s for s, _ in spans), min(e for _, e in spans))
        self.assertTrue(all('<记忆>' not in r['text'] for r in results.values()))
        self.assertTrue(chat.caretaker.wait_idle(30))
        # New architecture (2026-10-31): only notes a member writes about herself are kept; these were about the message
        self.assertEqual(chat.net.db.execute('SELECT count(*) FROM self_notes').fetchone()[0], 0)
        originals = [chat.net.care_original_text(i) for i in range(1, 5)]
        self.assertTrue(all('<记忆>' not in o for o in originals))

    def test_a_failing_member_is_reported_and_never_recorded_as_speaking(self):
        chat, events = self.make({'codex': FakeMember('codex'), 'claude': FakeMember('claude', fail=True)})
        results = chat.send('在吗')
        self.assertIn('额度用完', results['claude']['error'])
        self.assertEqual([r[0] for r in chat.net.db.execute('SELECT member FROM originals WHERE speaker="ai"')], ['codex'])
        self.assertIn('error', [k for k, _ in events])

    def test_the_member_spoken_to_answers_not_the_one_talked_about(self):
        members = {m: FakeMember(m) for m in ('codex', 'claude', 'gpt')}
        chat, _ = self.make(members)
        cases = {'GPT，刚才 Claude 说了什么': ['gpt'],          # the real case: Claude is only the topic
                 'GPT 和 Codex：你们觉得 Claude 的方案怎么样': ['codex', 'gpt'],
                 'codex还有gpt  你觉得刚刚claude说的如何': ['codex', 'gpt'],   # the user's own example
                 'Codex 以及 GPT，评价一下 Claude': ['codex', 'gpt'],
                 'Codex/GPT 看看 Claude 写的': ['codex', 'gpt'],
                 '@Claude 看一下 GPT 的回答': ['claude'],
                 '让 Claude 和 Codex 讨论一下': ['codex', 'claude'],  # no one addressed first: everyone mentioned
                 '大家好': ['codex', 'claude', 'gpt']}
        for text, expect in cases.items():
            with self.subTest(text=text):
                self.assertEqual(chat.invited(text), expect)

    def test_members_are_told_who_answers_alongside_them(self):
        # version 0.2 (user 2026-10-31: "要改就大刀阔斧的改"): the rule "don't explain how the group works" is gone;
        # she is still told the fact of this round
        members = {m: FakeMember(m) for m in ('codex', 'claude')}
        chat, _ = self.make(members)
        chat.send('大家好')
        prompt = members['codex'].prompts[-1]
        self.assertIn('这次 claude 也在答', prompt)  # version 0.2: in her own voice, in the opening
        self.assertNotIn('不要向用户解释群聊是怎么运作的', prompt)

    def test_naming_a_member_invites_only_that_member(self):
        members = {m: FakeMember(m) for m in ('codex', 'claude', 'gpt')}
        chat, _ = self.make(members)
        self.assertEqual(list(chat.send('Claude 你怎么看')), ['claude'])
        self.assertEqual(sorted(chat.send('codex 和 gpt 来一下')), ['codex', 'gpt'])

    def test_the_next_round_sees_the_conversation_and_this_rounds_memories(self):
        members = {m: FakeMember(m) for m in ('codex', 'claude')}
        chat, _ = self.make(members)
        chat.net.record('user', '存档又丢了')
        chat.send('第一句话')
        chat.send('存档又出问题了')
        prompt = members['codex'].prompts[-1]
        self.assertIn('第一句话', prompt)
        self.assertIn('我是claude', prompt)  # another member's earlier answer
        # The new architecture (2026-10-31) sends no card tray: the words themselves come, by rounds.
        self.assertNotIn('#N', prompt)
        # no original numbers in the recent chat since 2026-10-31; when it was said since 2026-11-02
        self.assertRegex(prompt, r'(^|\n)用户（\d\d:\d\d）：存档又丢了')
        self.assertIn('<记忆>', prompt)  # the "本轮值得记的" instruction
        self.assertIn('这次 claude 也在答', prompt)  # fake members' labels are their ids
        self.assertIn('<取记忆>', prompt)  # phase 4A: fetching is offered because the engine fulfils it

    def test_every_line_says_when_it_was_said_and_nothing_more(self):
        # user 2026-11-02: "只做一件事：给每条聊天标上它真实的时间" — the user's line this time too; no "现在", no pauses
        members = {'codex': FakeMember('codex')}
        chat, _ = self.make(members)
        now = datetime.datetime.now().astimezone()
        for text, ago in (('昨天的事', datetime.timedelta(days=1, hours=3)), ('早上好', datetime.timedelta(0))):
            row = chat.net.record('user', text)
            created = (now - ago).astimezone(datetime.timezone.utc).isoformat(timespec='seconds')
            chat.net.db.execute('UPDATE originals SET created=? WHERE id=?', (created, row))
        chat.send('现在几点')
        prompt = members['codex'].prompts[-1]
        recent = prompt.recent
        yesterday = now - datetime.timedelta(days=1, hours=3)
        self.assertIn(f'用户（{yesterday:%m-%d %H:%M}）：昨天的事', recent)  # another day: with its date
        self.assertTrue(any(re.fullmatch(r'用户（\d\d:\d\d）：早上好', line) for line in recent), recent)  # today: the time alone
        said = chat.net.db.execute("SELECT created FROM originals WHERE speaker='user' ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertTrue(str(prompt).endswith(f'用户（{datetime.datetime.fromisoformat(said).astimezone():%H:%M}）：现在几点'))
        for gone in ('刚才：', '现在：', '隔了'):
            self.assertNotIn(gone, prompt)

    def test_when_a_line_was_said_is_short(self):
        from memorynet.groupchat import headed, said_at
        now = datetime.datetime(2026, 11, 2, 9, 30).astimezone()
        utc = lambda *a: datetime.datetime(*a).astimezone().astimezone(datetime.timezone.utc).isoformat()
        self.assertEqual(said_at(utc(2026, 11, 2, 9, 13), now=now), '09:13')  # today: the time alone
        self.assertEqual(said_at(utc(2026, 11, 1, 22, 8), now=now), '11-01 22:08')  # another day: the date too
        self.assertEqual(said_at(utc(2025, 12, 31, 23, 0), now=now), '2025-12-31 23:00')  # another year: the year too
        self.assertEqual(said_at('坏的时间', now=now), '')  # an unreadable time is left out, the line still comes
        self.assertEqual(headed('用户', ''), '用户')
        self.assertEqual(headed('用户', '09:13'), '用户（09:13）')
        self.assertEqual(headed('Claude（汇总大家的想法）', '09:13'), 'Claude（汇总大家的想法，09:13）')

    def test_prelighting_waits_for_the_invited_lane_not_a_busy_other_lane(self):
        chat, events = self.make({'codex': FakeMember('codex'), 'claude': FakeMember('claude')})
        gate, entered = threading.Event(), threading.Event()
        prelight = chat.caretaker._prelight
        def blocked(text, done, original):
            if text == 'blocked lane':
                entered.set()
                gate.wait(5)
                done.set()
            else:
                prelight(text, done, original)
        with patch.object(chat.caretaker, '_prelight', side_effect=blocked):
            chat.caretaker.prelight('blocked lane', member='codex')
            try:
                self.assertTrue(entered.wait(2))
                chat.send('你好', targets=['claude'])
                self.assertTrue(next(d for k, d in events if k == 'memory')['caught_up'])
                self.assertFalse(chat.caretaker.wait_prelit('codex', 0))
            finally:
                gate.set()
                self.assertTrue(chat.caretaker.wait_idle(5))

    def test_a_joint_trial_uses_each_lane_without_recording_its_input(self):
        chat, _ = self.make({'codex': FakeMember('codex'), 'claude': FakeMember('claude')})
        with patch.object(chat.caretaker, 'observe_user') as observe, \
                patch.object(chat.caretaker, 'prelight', wraps=chat.caretaker.prelight) as prelight, \
                patch.object(chat.caretaker, 'wait_prelit', wraps=chat.caretaker.wait_prelit) as wait:
            chat._prepare('试聊', ['codex', 'claude'], 0, isolated=True)
        observe.assert_not_called()
        self.assertEqual([c.kwargs['member'] for c in prelight.call_args_list], ['codex', 'claude'])
        self.assertEqual([c.args[0] for c in wait.call_args_list], ['codex', 'claude'])
        self.assertTrue(all(0 <= c.args[1] <= chat.wait for c in wait.call_args_list))

    def test_model_choices_are_wired_and_maximum_permissions_start_the_change_round_at_once(self):
        # User 2026-11-06 (E3): with maximum permissions a member whose change model differs from her chat model no
        # longer answers read-only first; the full round starts at once with her change model (or the pinned one).
        from memorynet.members import APIMember
        member = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        member.max_power = True
        seen = []
        member._call = lambda body, *args, **kwargs: seen.append(body['model']) or {'content': '你好'}
        chat, _ = self.make({'deepseek': member})
        project = chat.root / 'project'
        project.mkdir()
        chat.set_project(project)
        shadow = MagicMock()
        shadow.return_value.available = True
        for model in ('deepseek-flash', 'deepseek-v4-pro', ''):
            chat.set_model_choice('deepseek', model, '')
            self.assertEqual(member.pinned, bool(model))
            with patch('memorynet.changes.Shadow', shadow), \
                    patch.object(chat, '_change', side_effect=lambda m, prompt, trigger, action=None, quiet=False, prepared=None: action()) as change:
                self.assertEqual(chat._timed('deepseek', '你好')['reply'], '你好')
            change.assert_called_once()
            self.assertEqual(seen[-1], model or 'deepseek-v4-pro')
        chat.set_model_choice('deepseek', 'deepseek-flash', '')
        fresh = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        again = GroupChat(chat.net.folder, members={'deepseek': fresh}, models=FakeModels())
        try:
            self.assertTrue(fresh.pinned)
            self.assertEqual(fresh.model_for(project=str(chat.root)), 'deepseek-flash')
        finally:
            again.net.db.close()
        chat.set_model_choice('deepseek', '', '')
        chat._timed('deepseek', '已批准动手', project=str(project))
        self.assertEqual(seen[-1], 'deepseek-v4-pro')

    def test_leftover_change_tags_are_cleaned_in_stream_and_final_chat(self):
        member = FakeMember('codex', reply='你好</ 要动手 >')
        chat, events = self.make({'codex': member})
        stream = chat._streamer('codex')
        stream('你好</ 要动手 >')
        self.assertEqual(next(d['text'] for k, d in events if k == 'partial'), '你好')
        result = chat.send('你好')['codex']
        self.assertEqual(result['text'], '你好')
        self.assertFalse(result.get('wants_build'))
        self.assertEqual(chat.history_page('all')[0]['text'], '你好')

    def test_waits_at_most_the_configured_time_for_prelighting(self):
        chat, events = self.make({'codex': FakeMember('codex')}, SlowModels(1.5))
        started = time.monotonic()
        chat.send('你好')
        memory = next(d for k, d in events if k == 'memory')
        self.assertFalse(memory['caught_up'])
        self.assertLess(memory['waited_ms'], 650)  # at most 0.5 s (user decision 2026-10-29), never the model's 1.5 s
        self.assertLess(time.monotonic() - started, 1.4)

    def test_prelighting_that_finishes_in_time_reaches_this_very_turn(self):
        chat, events = self.make({'codex': FakeMember('codex')}, SlowModels(0.05))
        src = chat.net.record('user', 'x')
        # New architecture (2026-10-31): what pre-lighting finds by meaning is a chapter, found by no shared words here.
        chapter = chat.net.db.execute("INSERT INTO chapters(title, first_round, last_round, rounds, written, created, updated) "
                                      "VALUES('存档系统容易丢数据', ?, ?, 1, 1, '', '')", (src, src)).lastrowid
        chat.net.db.execute('INSERT INTO chapter_rounds VALUES(?,?)', (chapter, src))
        chat.caretaker.chapter_vectors.put(chapter, chat.caretaker.models.embed(['存档丢数据怎么办 存档 丢数据'])[0])
        self.assertTrue(chat.caretaker.wait_idle(30))
        chat.send('存档丢数据怎么办')
        memory = next(d for k, d in events if k == 'memory')
        self.assertTrue(memory['caught_up'])
        self.assertIn(chapter, memory['lit'])


class GateMember(FakeMember):
    """Its first answer waits until the test opens the gate (or it is stopped): a member busy with work."""
    def __init__(self, name, replies):
        super().__init__(name)
        self.gate, self.entered, self.replies = threading.Event(), threading.Event(), list(replies)

    def send(self, prompt, cancelled=None):
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            self.entered.set()
            while not self.gate.wait(.05):
                if cancelled is not None and cancelled.is_set():
                    raise RuntimeError('已停止。')
        return self.replies.pop(0) if self.replies else '好的'


class BusyMemberTests(unittest.TestCase):
    make = GroupChatTests.make

    def start_busy(self, chat, text):
        worker = threading.Thread(target=lambda: self.busy_result.update(chat.send(text)), daemon=True)
        self.busy_result = {}
        worker.start()
        return worker

    def test_idle_members_keep_chatting_and_a_named_busy_member_answers_once_free(self):
        claude = GateMember('claude', ['做完了：改好了存档', '无'])
        chat, events = self.make({'codex': FakeMember('codex', reply='你好'), 'claude': claude})
        worker = self.start_busy(chat, 'Claude 帮我改存档')
        self.assertTrue(claude.entered.wait(5))
        self.assertEqual(list(chat.busy_members()), ['claude'])
        self.assertEqual(chat.send('Codex 你好')['codex']['text'], '你好')     # answered while Claude works
        self.assertEqual(chat.send('Claude 在吗'), {})                         # busy: not answered now
        busy = [d for k, d in events if k == 'busy']
        self.assertEqual(busy[-1]['members'], ['claude'])
        self.assertIn('帮我改存档', busy[-1]['tasks']['claude'])
        self.assertEqual(len(claude.prompts), 1)
        claude.gate.set()
        worker.join(10)
        self.assertEqual(self.busy_result['claude']['text'], '做完了：改好了存档')
        self.assertEqual(busy[-1]['queued'], ['claude'])  # what was said to her waits and is answered once she is free
        deadline = time.time() + 10
        while (len(claude.prompts) < 2 or chat.busy_members()) and time.time() < deadline:
            time.sleep(0.05)
        self.assertIn('Claude 在吗', claude.prompts[1])
        self.assertNotIn('[你刚忙完的事]', claude.prompts[1])  # no look back after work (user 2026-11-22)
        self.assertEqual(len(claude.prompts), 2)
        self.assertEqual(chat.busy_members(), {})
        self.assertIn(('free', {'member': 'claude', 'attention_execution': self.busy_result['claude']['execution_id']}), events)

    def test_no_review_when_nothing_was_said_meanwhile(self):
        claude = GateMember('claude', ['好'])
        claude.gate.set()
        chat, events = self.make({'codex': FakeMember('codex'), 'claude': claude})
        chat.send('大家好')
        self.assertEqual(len(claude.prompts), 1)  # peers answering the same message do not count
        self.assertNotIn('catchup_start', [k for k, _ in events])

    def test_stopping_one_member_leaves_the_others_working(self):
        claude = GateMember('claude', [])
        chat, events = self.make({'codex': FakeMember('codex', reply='在'), 'claude': claude})
        worker = self.start_busy(chat, 'Claude 慢慢想')
        self.assertTrue(claude.entered.wait(5))
        chat.stop_round('claude')
        worker.join(10)
        self.assertIn('已停止', self.busy_result['claude']['error'])
        self.assertEqual(chat.send('Codex 在吗')['codex']['text'], '在')
        self.assertEqual(chat.busy_members(), {})

    def test_only_one_member_changes_the_project_at_a_time(self):
        chat, events = self.make({'codex': FakeMember('codex'), 'claude': FakeMember('claude')})
        # who changes is decided before (change_plan); claiming only checks that nobody else is changing right now
        chat.building = 'codex'
        self.assertIsNone(chat._claim_builder('claude'))
        self.assertIn('codex 正在改项目', next(d for k, d in events if k == 'build_blocked')['text'])
        chat.building = None
        self.assertEqual(chat._claim_builder('claude'), 'claude')
        self.assertEqual(chat.building, 'claude')
        with patch.object(chat, '_change', return_value={}):
            chat._build('claude', '', '')
        self.assertIsNone(chat.building)

    def test_the_builders_task_comes_after_what_stays_the_same(self):
        # found 2026-11-19: the task sat among the rules, so GPT's cache missed from there on at every round's first step
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat, _ = self.make({'claude': FakeMember('claude', reply='在')})
        chat.set_project(t.name)
        one, two = (chat.prompt('claude', ['claude'], '就这样', '', [], builder='claude',
                                change={'member': 'claude', 'request': task}) for task in ('改按钮颜色', '加自动备份'))
        self.assertEqual(one.base, two.base)
        self.assertIn('[本轮动手]', one.base)
        self.assertIn('要做的是：改按钮颜色', one.opening)
        self.assertNotIn('改按钮颜色', one.base)

    def test_the_one_held_back_is_told_who_holds_the_project(self):
        # found 2026-11-01: the "codex 正在改项目" line went only to the window, so she still said "我去改"
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        members = {'codex': FakeMember('codex', reply='在'), 'claude': FakeMember('claude', reply='在')}
        chat, _ = self.make(members)
        chat.set_project(t.name)
        invited = ['claude', 'codex']
        plain = {m: chat.prompt(m, invited, '改按钮', '', [], change={'member': 'claude', 'able': []}) for m in invited}
        chat.building = 'codex'
        asked = chat.net.record('user', '改按钮')
        chat._round('改按钮', invited, asked, [], {'count': 0, 'chars': 0}, change={'member': 'claude', 'able': [], 'request': ''})
        line = '[被挡住] 我这轮本来可以改项目，但 codex 正拿着项目，我被挡住了，这轮改不了文件。'
        self.assertIn(line, members['claude'].prompts[-1])
        self.assertNotIn('[被挡住]', members['codex'].prompts[-1])
        held = {'member': 'claude', 'able': [], 'blocked': line}
        # nothing else in her prompt changes, and the others' prompts not at all; it rides in the part that
        # changes, so the part that stays the same is reused (2026-11-19)
        told = chat.prompt('claude', invited, '改按钮', '', [], change=held)
        self.assertEqual(told.base, plain['claude'].base)
        self.assertIn(line, told.opening)
        self.assertEqual(told.replace('\n\n' + line, '', 1), plain['claude'])
        self.assertEqual(chat.prompt('codex', invited, '改按钮', '', [], change=held), plain['codex'])
        chat.building, chat.release_pending = None, 1  # publishing: no member holds it, the software does
        chat._round('改按钮', invited, asked, [], {'count': 0, 'chars': 0}, change={'member': 'claude', 'able': [], 'request': ''})
        for member in members.values():
            self.assertIn('[本轮只读] 正在打包发布', member.prompts[-1])
            self.assertIn('这轮不能改文件', member.prompts[-1])
        chat.release_pending, told = 0, {}
        self.assertEqual(chat._claim_builder('claude', blocked=told), 'claude')  # free again: nothing to tell
        self.assertEqual(told, {})
        chat._release_claim('claude')

    def test_publishing_chat_without_maximum_permission_explains_and_does_not_offer_changes(self):
        for external in (False, True):
            with self.subTest(external=external):
                member = FakeMember('claude', reply='照常回答<要动手>{"做什么":"改按钮"}</要动手>')
                member.can_change_files = True
                chat, events = self.make({'claude': member})
                project = tempfile.TemporaryDirectory()
                self.addCleanup(project.cleanup)
                chat.set_project(project.name)
                chat.release_pending = 0 if external else 1
                with patch('memorynet.groupchat.release.publishing', return_value=external), \
                        patch.object(chat, '_offer_build') as offer, \
                        patch.object(chat, '_claim_builder', wraps=chat._claim_builder) as claim:
                    result = chat.send('Claude 改一下按钮')
                self.assertEqual(result['claude']['text'], '照常回答')
                self.assertIsNone(result['claude']['wants_build'])
                self.assertIn('[本轮只读] 正在打包发布', member.prompts[-1])
                self.assertIn('这轮不能改文件', member.prompts[-1])
                self.assertIsNone(claim.call_args.args[0])
                offer.assert_not_called()
                self.assertNotIn('build_blocked', [k for k, _ in events])
                self.assertIsNone(chat.last_build())


class HistoryPageTests(unittest.TestCase):
    make = GroupChatTests.make

    def test_pages_by_view_newest_first(self):
        chat, _ = self.make({'codex': FakeMember('codex', reply='C'), 'gpt': FakeMember('gpt', reply='G')})
        for i in range(30):
            chat.send(f'第{i}句')
        chat.net.record('ai', '大家商量好的结论', member='claude', session='joint')
        first = chat.history_page('all', limit=10)
        self.assertEqual(first[0]['text'], '大家商量好的结论')
        older = chat.history_page('all', before=first[-1]['id'], limit=10)
        self.assertLess(older[0]['id'], first[-1]['id'])
        only_gpt = chat.history_page('gpt', limit=100)
        self.assertEqual({(m['member'], m['text']) for m in only_gpt}, {('gpt', 'G')})
        self.assertEqual(len(only_gpt), 30)
        self.assertEqual([m['text'] for m in chat.history_page('joint')], ['大家商量好的结论'])
        self.assertIsNone(chat.history_page('all', before=first[0]['id'], limit=200)[-1]['member'])  # the very first: the user

    def test_search_finds_every_message_not_only_a_loaded_page(self):
        """User 2026-11-17: Ctrl+F in the history found only the loaded page."""
        chat, _ = self.make({'codex': FakeMember('codex', reply='Codex 说 OK'), 'gpt': FakeMember('gpt', reply='G')})
        chat.send('最早那句：石阶怎么做')
        for i in range(70):
            chat.send(f'第{i}句')
        self.assertEqual([m['text'] for m in chat.search_history('石阶')], ['最早那句：石阶怎么做'])  # beyond a page of 50
        self.assertEqual(chat.search_history('  ', 'all'), [])
        hits = chat.search_history('ok')  # letter case aside, newest first
        self.assertEqual(len(hits), 71)
        self.assertGreater(hits[0]['id'], hits[-1]['id'])
        self.assertEqual({m['member'] for m in hits}, {'codex'})
        self.assertEqual(chat.search_history('ok', 'gpt'), [])  # the view's member only
        self.assertEqual(chat.search_history('ok', 'gallery'), [])  # the gallery holds drawings, no words, like history_page
        chat.net.record('ai', '后来才说的石阶', member='gpt')
        self.assertEqual([m['text'] for m in chat.search_history('石阶')], ['后来才说的石阶', '最早那句：石阶怎么做'])  # new words too
        chat.SEARCH_MAX = 5
        self.assertEqual(len(chat.search_history('句')), 5)
        chat.net.record('ai', '她自己想的石阶', member='claude', session=chapters.PRIVATE)
        self.assertNotIn('她自己想的石阶', [m['text'] for m in chat.search_history('石阶')])  # private thinking stays hers

    def test_overlapping_searches_keep_each_message_once(self):
        """Review 2026-11-17: the window server answers on many threads; two searches at once each appended the same
        rows, so one sentence showed two or three times and pushed real hits past the limit."""
        chat, _ = self.make({'codex': FakeMember('codex')})
        for i in range(40):
            chat.net.record('ai', f'石阶第{i}块', member='codex')
        read = chat.net.care_original
        def slow(oid):
            time.sleep(0.002)
            return read(oid)
        chat.net.care_original = slow
        found = []
        threads = [threading.Thread(target=lambda: found.append(chat.search_history('石阶'))) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for hits in found:
            self.assertEqual(len(hits), 40)
            self.assertEqual(len({m['id'] for m in hits}), 40)
        self.assertEqual(len(chat._search_cache['rows']), 40)


class FlakyMember(FakeMember):
    """Fails with the given errors first, then answers."""
    def __init__(self, name, errors):
        super().__init__(name, reply='终于连上了')
        self.errors = list(errors)

    def send(self, prompt, cancelled=None, project=None):
        self.prompts.append(prompt)
        if self.errors:
            raise RuntimeError(self.errors.pop(0))
        return self.reply


class DisconnectTests(unittest.TestCase):
    make = GroupChatTests.make

    def test_a_disconnect_in_chat_is_retried_and_logged(self):
        member = FlakyMember('codex', ['Codex 调用失败（退出码 1）：stream disconnected before completion', 'ECONNRESET'])
        chat, events = self.make({'codex': member})
        chat.retry_waits = (0.01, 0.01)
        self.assertEqual(chat.send('你好')['codex']['text'], '终于连上了')
        self.assertEqual([d['attempt'] for k, d in events if k == 'retry'], [1, 2])
        logged = chat.recent_errors()
        self.assertEqual([(e['stage'], e['attempt'], e['retried']) for e in reversed(logged)], [('chat', 1, 1), ('chat', 2, 1)])
        self.assertIn('stream disconnected', logged[-1]['text'])

    def test_gives_up_after_the_retries_and_says_so(self):
        chat, events = self.make({'codex': FlakyMember('codex', ['connection reset'] * 5)})
        chat.retry_waits = (0.01, 0.01)
        self.assertIn('connection reset', chat.send('你好')['codex']['error'])
        error = next(d for k, d in events if k == 'error')
        self.assertEqual(error['attempts'], 3)
        self.assertEqual(len(chat.recent_errors()), 3)

    def test_login_quota_and_stop_are_not_retried(self):
        for text in ('未登录', 'usage limit reached, try again later', '已停止。', 'Claude 超时（900 秒）。', 'Claude 超时（60 分钟）。','429 rate limit: connection'):
            with self.subTest(text=text):
                chat, events = self.make({'codex': FlakyMember('codex', [text])})
                chat.retry_waits = (0.01, 0.01)
                self.assertIn('error', chat.send('你好')['codex'])
                self.assertNotIn('retry', [k for k, _ in events])
                self.assertEqual(chat.recent_errors()[0]['retried'], 0)

    def test_a_cut_off_change_round_is_not_retried_but_can_be_resumed(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        project = pathlib.Path(t.name) / 'game'
        project.mkdir()

        class Builder(FlakyMember):
            can_change_files = True
            asks = ''  # her read-only answer; a change round starts only from her own <要动手> (user 2026-11-11)

            def send(self, prompt, cancelled=None, project=None, **options):
                if not project:
                    self.prompts.append(prompt)
                    return '好的。' + self.asks
                self.changes = getattr(self, 'changes', 0) + 1
                if self.changes == 1:  # writes half the work, then the connection drops
                    (pathlib.Path(project) / 'save.gd').write_text('半成品', encoding='utf-8')
                return super().send(prompt, cancelled, project)

        def settled(changes):
            """The change round runs on its own thread after her answer."""
            deadline = time.time() + 20
            while time.time() < deadline and (getattr(member, 'changes', 0) < changes or chat.busy_members()
                                              or chat.build_waiters):
                time.sleep(0.05)
            self.assertEqual(getattr(member, 'changes', 0), changes)
            self.assertFalse(chat.busy_members())

        member = Builder('codex', ['stream disconnected'])
        chat, events = self.make({'codex': member})
        chat.retry_waits = (0.01, 0.01)
        chat.set_project(project)
        member.asks = '<要动手>{"做什么":"加自动备份"}</要动手>'
        chat.send('帮我改存档系统，加自动备份')
        settled(1)  # files may be half changed: never retried by itself
        self.assertTrue(next(d for k, d in events if k == 'error')['resumable'])
        trigger = chat.unfinished_build()['trigger']
        self.assertIn('帮我改存档系统，加自动备份', trigger)
        member.asks = ''
        chat.send('接着做')  # the words alone start nothing
        time.sleep(0.3)
        settled(1)
        self.assertEqual(chat.unfinished_build()['trigger'], trigger)
        member.asks = '<要动手>{"做什么":"接着做完自动备份","接着做":true}</要动手>'
        chat.send('那就接着做')
        settled(2)
        prompt = member.prompts[-1]
        self.assertIn('[接着做]', prompt)
        self.assertIn('帮我改存档系统，加自动备份', prompt)  # the original request, not just "接着做"
        self.assertIn('save.gd', prompt)                     # what the software recorded
        self.assertIsNone(chat.unfinished_build())           # the resumed round finished
        self.assertEqual(chat.last_build()['trigger'], trigger)
        # 2026-11-11: the software's [接着做完] mark showed in front of 做什么; the user sees only the task.
        said = [d['text'] for k, d in events if k == 'notice' and '接着做完自动备份' in d.get('text', '')]
        self.assertTrue(said)
        self.assertFalse([t for t in said if build.RESUME_MARK in t])
        with patch.object(chat, 'starts_directly', return_value=False):
            rid = chat._offer_build('codex', build.RESUME_MARK + ' 接着做完自动备份', '那就接着做', None)
        card = next(d for k, d in events if k == 'build_request')
        self.assertEqual(card['what'], '接着做完自动备份')
        self.assertEqual(chat.build_request_cards()[0]['what'], '接着做完自动备份')
        self.assertTrue(build.wants_resume(chat.build_requests[rid]['what']))  # the software still knows

    def test_cut_off_change_and_resume_are_isolated_from_external_publish(self):
        from memorynet import release
        with tempfile.TemporaryDirectory() as folder:
            publishing_home = pathlib.Path(folder)
            (publishing_home / 'release.lock').write_text(str(os.getpid()), encoding='utf-8')
            with patch.object(release, 'app_home', return_value=publishing_home), \
                    patch.object(release, 'publishing', wraps=release.publishing) as publishing:
                self.assertTrue(release.publishing(publishing_home))
                self.test_a_cut_off_change_round_is_not_retried_but_can_be_resumed()
                self.assertTrue(release.publishing(publishing_home))
                self.assertTrue(all(c.args[0] is not None for c in publishing.call_args_list))


class VisitTests(unittest.TestCase):
    """Roadmap 35 (user decision 2026-11-02 21:53): she goes over as her whole self; the one doing it may ask her twice,
    about six lines in all; what she says and hears there is kept word for word on both sides, once."""
    import test_meet
    PRIVATE = test_meet.CardTests.PRIVATE
    setUp = test_meet.CardTests.setUp
    ask = test_meet.CardTests.ask
    goods = test_meet.DeliveryTests.goods
    round = test_meet.DeliveryTests.round
    finish = test_meet.DeliveryTests.finish
    del test_meet

    def start(self):
        _, cards = self.ask()
        sid = cards[0]['id']
        self.life.answer_slip(sid, True)
        member, what, text, user_id = self.offered.call_args.args[:4]
        return sid, (member, text, what, user_id, self.offered.call_args.kwargs.get('files'), self.offered.call_args.kwargs['job'])

    def doer_round(self, call):
        """The doer's first round of the slip, with the round itself stood in for: what it was told and shown."""
        seen = {}
        def round_(text, members, *args, **kwargs):
            seen.update(text=text, images=list(self.work.busy[members[0]].get('images') or []))
        # the round's end (goods home or the slip closed) is played separately, with finish()
        with patch.object(self.work, '_round', round_), patch.object(self.work, '_finish_assignment'):
            self.work.continue_build(*call)
        return seen

    def asking(self, questions=('要什么颜色？', '要多大？', '还有吗？')):
        questions = iter(questions)
        def send(prompt, cancelled=None, **options):
            self.codex.prompts.append(str(prompt))
            return f'<问她>{next(questions)}</问她>'
        self.codex.send = send

    def kept(self, net, session):
        with net.lock:
            rows = net.db.execute('SELECT id, member FROM originals WHERE session=? ORDER BY id', (session,)).fetchall()
        return [(r['member'], net.care_original_text(r['id'])) for r in rows]

    def test_her_memory_goes_with_her(self):
        from memorynet import companion, own
        own.save_identity(self.life.net, 'dafeiyu', '我最喜欢下雨天在窗边发呆。', None)
        companion.take_mood(self.life.net, 'dafeiyu', '<心情>{"心情":"有点委屈","强度":0.6,"原因":"用户被老板骂了"}</心情>')
        sid, call = self.start()
        self.model.replies = ['嗨，我是大肥鱼，想要一套拍水表情！']
        self.doer_round(call)
        greeting = str(self.model.prompts[-1][0])
        self.assertIn('[你在串门]', greeting)
        self.assertIn(self.PRIVATE, greeting)           # the life chat came along
        self.assertIn('我最喜欢下雨天在窗边发呆', greeting)  # her own page
        self.assertIn('有点委屈', greeting)               # her mood
        self.assertIn('由你自己判断', greeting)
        self.assertNotIn('一句都不要提', greeting)

    def test_two_questions_at_most_and_every_line_is_kept_on_both_sides(self):
        from memorynet import chapters
        from memorynet.groupchat import AT_WORK, VISIT, VISIT_LINES
        sid, call = self.start()
        self.asking()
        self.model.replies = ['嗨，我想要一套拍水表情！', '蓝色的！', '水花大一点！']
        seen = self.doer_round(call)
        self.assertEqual(len(self.codex.prompts), 2)  # asked twice, then not called again for the visit
        said = [('dafeiyu', '嗨，我想要一套拍水表情！'), ('codex', '要什么颜色？'), ('dafeiyu', '蓝色的！'),
                ('codex', '要多大？'), ('dafeiyu', '水花大一点！')]
        self.assertEqual(self.kept(self.work.net, VISIT), said)    # the work members remember it
        self.assertEqual(self.kept(self.life.net, AT_WORK), said)  # and so does she, word for word, marked 在工作群
        self.assertLess(len(said), VISIT_LINES)                    # her thanks still fits in
        self.assertIn('问满了', seen['text'])
        self.assertIn('拿不准的写进交货单', seen['text'])
        self.assertIn('水花大一点！', seen['text'])
        # no picture of her this time: said so, not pretended
        self.assertEqual(seen['images'], [])
        self.assertIn('没带上', seen['text'])
        self.assertTrue(any('没带上她的头像' in d['text'] for k, d in self.events if k == 'notice'))
        shown = [d for k, d in self.events if k == 'reply' and d.get('session') == VISIT]
        self.assertEqual(len(shown), 5)
        # back home she can find what was said there and tell it herself
        chapters.index_originals(self.life.net)  # what the caretaker does in the background
        found = str(chapters.search_originals(self.life.net, '水花', self.life.label, reader='dafeiyu'))
        self.assertIn('水花大一点', found)
        self.model.replies = ['今天我去工作群啦。']
        self.life.send('今天去哪儿玩了？')
        home = str(self.model.prompts[-1][0])
        self.assertIn('我（在工作群', home)
        self.assertIn('要什么颜色？', home)

    def test_her_current_picture_goes_along_as_the_reference(self):
        png = b'\x89PNG\r\n\x1a\n' + b'\x01' * 16
        (self.root / 'avatars').mkdir()
        (self.root / 'avatars' / 'dafeiyu.png').write_bytes(png)
        sid, call = self.start()
        self.model.replies = ['嗨，照我头像画就好！']
        seen = self.doer_round(call)
        self.assertEqual(seen['images'], [('dafeiyu.png', png, 'png')])
        self.assertIn('要画她就照着画', seen['text'])
        self.assertEqual(self.model.prompts[-1][1]['images'], [('dafeiyu.png', png, 'png')])
        self.assertIn('附的图是你现在的头像', str(self.model.prompts[-1][0]))
        lines = self.work.meetings.get(sid)['visit']['lines']  # no question: one line back, and the visit is over
        self.assertEqual([(l['who'], l['text']) for l in lines], [('dafeiyu', '嗨，照我头像画就好！'), ('codex', '好的。')])

    def test_cut_off_and_run_again_nothing_is_kept_twice(self):
        from memorynet.groupchat import AT_WORK, VISIT
        sid, call = self.start()
        self.asking()
        answers = iter(['嗨，我想要一套拍水表情！', RuntimeError('断线了'), '蓝色的！', '水花大一点！'])
        def her(prompt, cancelled=None, **options):
            self.model.prompts.append((prompt, options))
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.model.send = her
        seen = self.doer_round(call)
        self.assertIn('串门没说完', ' '.join(d['text'] for k, d in self.events if k == 'notice'))
        self.assertIn('要什么颜色？', seen['text'])  # the round went on with what was said
        self.assertEqual(len(self.kept(self.life.net, AT_WORK)), 2)
        # a line in the book whose recording was cut off is recorded once, however often it is retried
        self.work._visit_change(sid, lambda v: v['lines'].append({'who': 'codex', 'text': '还在吗？'}))
        self.work._visit_record(sid)
        self.work._visit_record(sid)
        self.assertEqual([t for _, t in self.kept(self.life.net, AT_WORK)].count('还在吗？'), 1)
        self.assertEqual([t for _, t in self.kept(self.work.net, VISIT)].count('还在吗？'), 1)
        # the visit run again goes on from there: she answers, nothing said before is asked or kept again
        self.work._visit('codex', self.work.meetings.get(sid), None)
        texts = [t for _, t in self.kept(self.life.net, AT_WORK)]
        self.assertEqual(texts.count('嗨，我想要一套拍水表情！'), 1)
        self.assertEqual(texts.count('要什么颜色？'), 1)
        self.assertEqual(texts, [t for _, t in self.kept(self.work.net, VISIT)])
        self.assertTrue(self.work.meetings.get(sid)['visit']['done'])

    def test_visit_retry_keeps_the_model_and_effort_of_the_original_reply(self):
        from memorynet.groupchat import AT_WORK, VISIT
        sid, call = self.start()
        guest = self.work.companions['dafeiyu']
        guest.effort_of = lambda: ''
        self.model.effort = 'high'
        self.model.billing, self.model.base_url = 'api', 'https://example.test'

        def say(prompt, cancelled=None, usage=None, **options):
            usage(None, 'served-model')
            self.model.last_model = 'another-model'
            guest.sent_effort = 'medium'
            return '我的表情想要蓝色。'

        with patch.object(self.model, 'send', say), \
             patch.object(self.life.net, 'record', side_effect=OSError('life save interrupted')):
            self.doer_round(call)
        first = self.work.meetings.get(sid)['visit']['lines'][0]
        self.assertTrue(first.get('work'))
        self.assertFalse(first.get('life'))

        self.model.last_model = 'later-model'
        guest.sent_effort = None
        self.work._visit_record(sid)
        self.work._visit_record(sid)
        for net, session in ((self.work.net, VISIT), (self.life.net, AT_WORK)):
            rows = net.db.execute('SELECT model, effort FROM originals WHERE session=?', (session,)).fetchall()
            self.assertEqual([tuple(row) for row in rows], [('served-model', '')], session)

    def test_an_old_visit_resumes_with_the_metadata_already_kept_on_the_work_side(self):
        from memorynet.groupchat import AT_WORK, VISIT
        sid, _call = self.start()
        text = '刚说完就断了。'
        after = self.work.net.db.execute('SELECT max(id) FROM originals').fetchone()[0] or 0
        self.work._visit_change(sid, lambda v: v['lines'].append(
            {'who': 'codex', 'text': text, 'work_after': after}))
        self.work.net.record('ai', text, member='codex', session=VISIT, model='original-model', effort='low')
        self.codex.last_model, self.codex.effort = 'later-model', 'high'

        self.work._visit_record(sid)
        self.work._visit_record(sid)
        for net, session in ((self.work.net, VISIT), (self.life.net, AT_WORK)):
            rows = net.db.execute('SELECT model, effort FROM originals WHERE session=?', (session,)).fetchall()
            self.assertEqual([tuple(row) for row in rows], [('original-model', 'low')], session)

    def test_cut_off_right_after_a_line_is_kept_it_is_still_kept_once(self):
        # Codex's review of roadmap 35: the line went into the net, the run stopped before its id reached the book
        from memorynet.groupchat import AT_WORK, VISIT
        sid, _call = self.start()
        for net, session in ((self.work.net, VISIT), (self.life.net, AT_WORK)):
            text = f'刚说完就断了（{session}）'
            self.work._visit_change(sid, lambda v, text=text: v['lines'].append({'who': 'codex', 'text': text}))
            record = net.record
            def cut(*args, **kwargs):
                record(*args, **kwargs)
                raise RuntimeError('程序被关了')
            with patch.object(net, 'record', cut), self.assertRaises(RuntimeError):
                self.work._visit_record(sid)
            self.work._visit_record(sid)
            self.work._visit_record(sid)
            for side_net, side in ((self.work.net, VISIT), (self.life.net, AT_WORK)):
                self.assertEqual([t for _, t in self.kept(side_net, side)].count(text), 1, (session, side))
        lines = self.work.meetings.get(sid)['visit']['lines']
        self.assertTrue(all(line.get('work') and line.get('life') for line in lines))
        # the same words said again later are a new line, kept again
        self.work._visit_change(sid, lambda v: v['lines'].append({'who': 'codex', 'text': f'刚说完就断了（{VISIT}）'}))
        self.work._visit_record(sid)
        self.assertEqual([t for _, t in self.kept(self.work.net, VISIT)].count(f'刚说完就断了（{VISIT}）'), 2)

    def test_she_thanks_them_there_and_tells_the_user_at_home_once(self):
        from memorynet.groupchat import AT_WORK, VISIT, VISIT_LINES
        sid, call = self.start()
        self.model.replies = ['嗨，我想要一套拍水表情！']
        self.doer_round(call)
        (self.project / 'art').mkdir()
        (self.project / 'art' / 'splash.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 32)
        self.round('codex', sid, self.goods())
        self.model.replies = ['谢谢 Codex！我带回去啦。', '你要的拍水表情到啦！']
        self.finish(call[-1])  # her round finished well: the goods go home
        entry = self.work.meetings.get(sid)
        self.assertEqual(entry['state'], 'told')
        self.assertTrue(entry['visit']['thanked'])
        self.assertEqual(self.kept(self.work.net, VISIT)[-1], ('dafeiyu', '谢谢 Codex！我带回去啦。'))
        self.assertEqual(self.kept(self.life.net, AT_WORK)[-1], ('dafeiyu', '谢谢 Codex！我带回去啦。'))
        self.assertLessEqual(len(entry['visit']['lines']), VISIT_LINES)
        self.assertIn('你去工作群当面要的', str(self.model.prompts[-1][0]))  # at home she tells it herself
        self.assertIn(('dafeiyu', '你要的拍水表情到啦！'), self.kept(self.life.net, 'proactive'))
        self.work._visit_thanks(self.work.meetings.get(sid))  # asked again: no second thanks
        self.assertEqual([t for _, t in self.kept(self.life.net, AT_WORK)].count('谢谢 Codex！我带回去啦。'), 1)


if __name__ == '__main__':
    unittest.main()
