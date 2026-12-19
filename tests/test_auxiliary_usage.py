"""Auxiliary model calls keep real-shaped receipts in disposable ledgers; no service is called."""
import pathlib
import subprocess
import threading
import unittest
from unittest.mock import Mock, PropertyMock, call, patch

from memorynet import avatar_draw, checkpoint, groupchat, homenet, release, usage_ledger
from memorynet.spaces import Spaces
from memorynet.accounting import Accounting
from memorynet.watch import Watcher
from tests.test_build import Base
from tests.test_caretaker import FakeModels
from tests.test_companion import write_persona
from tests.test_home_do_and_wait import ACTIONS, tool
from tests.test_usage_receipts import DEEPSEEK_USAGE, Keys, Paying


class Paid(Paying):
    can_draw = True
    native_memory = False  # This receipt-only stand-in has no native tool loop.

    def __init__(self):
        super().__init__(Keys())
        self.answer = '在的，橙色'

    def status(self):
        return True, '离线替身'

    def send(self, prompt, cancelled=None, usage=None, drawn=None, **options):
        if usage is not None:
            usage(DEEPSEEK_USAGE, self.model, sent=self.model, at='2026-11-10T10:00:00+08:00')
        if drawn is not None:
            drawn.append(('image.jpg', b'\xff\xd8\xffpicture', 'jpg'))
        return self.answer


class AuxiliaryUsageTests(Base):
    def chat(self, life=False):
        member = Paid()
        if life:
            write_persona(self.root)
            chat = groupchat.GroupChat(members={'deepseek': member, 'codex': Paid()}, models=FakeModels(),
                                       spaces=Spaces(self.root), autosave_seconds=3600)
            for name in ('topics', 'self_life', 'diary'):
                chat.pulse.features(name, False)
            self.addCleanup(chat.close)
            chat.plugins.set_state('dafeiyu', True)
            chat.refresh_companions()
        else:
            chat = self.make({'deepseek': member}, project=False)
        return chat, member

    def rows(self, net):
        with net.lock:
            usage_ledger.ensure(net.db)
            return usage_ledger.rows(net.db)

    def test_bookmark_and_each_comparison_call_are_recorded(self):
        chat, member = self.chat()
        # This receipt-only service has no real capability catalog; declare its test model explicitly.
        from memorynet.model_choices import option
        chat.model_options['deepseek'] = [option(member.model, ('low', 'high'))]
        chat._online_writer('写书签')
        result = chat.compare_models('deepseek', '同一个问题', ['version-a', 'version-b'])
        self.assertTrue(all('text' in item for item in result))
        rows = self.rows(chat.net)
        self.assertEqual(sorted(r['model'] for r in rows), ['deepseek-flash', 'version-a', 'version-b'])
        self.assertTrue(all(r['member'] == 'deepseek' and r['kind'] == 'chat' for r in rows))

    def test_home_waking_and_its_immediate_retry_each_have_a_receipt(self):
        chat, member = self.chat()
        home = homenet.Home(self.root / 'home')
        self.addCleanup(home.close)
        home.open_page()
        chat.home_backend, chat.home_actions = home, list(ACTIONS)
        member.answer = tool('home_do', steps=[{'act': '不存在的动作'}])
        chat._home_round('deepseek', '用户叫你')
        self.assertEqual(len(self.rows(chat.net)), 3)

    def test_proactive_and_both_sides_of_a_visit_keep_their_own_ledgers(self):
        chat, member = self.chat(life=True)
        chat.companion_say('dafeiyu', '想聊聊', space_id=chat.spaces.single_of('dafeiyu')['id'])
        entry = {'id': 'test-visit', 'member': 'dafeiyu', 'slip': {'需求': '画张图'}}
        with patch.object(chat, '_visit_talk', return_value=''):
            chat._guest_say(entry, '道谢', doer='codex', what='图')
            chat._doer_say('codex', entry, {'asked': 0}, None)
        with chat._her_net('dafeiyu') as (net, _):
            rows = self.rows(net)
            self.assertEqual([(r['member'], r['billing']) for r in rows], [('dafeiyu', 'api')] * 2)
        self.assertEqual([r['member'] for r in self.rows(chat.net)], ['codex'])

    def test_a_normal_companion_round_keeps_the_borrowed_models_receipt(self):
        chat, member = self.chat(life=True)
        chat.switch_space(chat.spaces.single_of('dafeiyu')['id'])
        chat.send('大肥鱼，你好')
        rows = self.rows(chat.net)
        self.assertEqual([(r['member'], r['model']) for r in rows], [('dafeiyu', 'deepseek-flash')])

    def test_life_photo_and_avatar_drawing_keep_draw_receipts(self):
        chat, member = self.chat(life=True)
        space = chat.spaces.single_of('dafeiyu')['id']
        chat.switch_space(space)
        chat.photo_album('dafeiyu', upload=b'\xff\xd8\xfforiginal')
        with patch.object(chat, 'drawers', return_value=['codex']):
            chat._make_photo('dafeiyu', ('开心', False, True), space)
        self.assertIsNotNone(chat.net.db.execute("SELECT id FROM originals WHERE session='selfie'").fetchone())
        def send(conn, prompt, cancelled=None, drawn=None, usage=None, **options):
            usage(None, 'image-model')
            drawn.append(('image.png', b'avatar', 'png'))
        with patch.object(avatar_draw, 'resolve', return_value='codex.exe'), \
                patch.object(avatar_draw.CLIConnector, 'send', send):
            self.assertEqual(avatar_draw.draw('大肥鱼', account=Accounting(chat.net, 'codex', 'draw')), b'avatar')
        rows = self.rows(chat.net)
        self.assertEqual([(r['member'], r['kind'], r['billing']) for r in rows],
                         [('codex', 'draw', 'api'), ('codex', 'draw', 'subscription')])
        self.assertIn('回执', rows[-1]['missing'])

    def test_health_checks_and_automatic_repair_are_recorded(self):
        chat, member = self.chat()
        member.can_change_files = True
        chat.members['codex'] = member
        watcher = Watcher(chat, state_file=self.root / 'watch.json', source=lambda: self.project)
        self.assertEqual(watcher.health('deepseek'), [])
        with patch.object(release, 'unfinished', return_value=None), \
                patch.object(checkpoint, 'Shadow', return_value=Mock(available=False)), \
                patch.object(checkpoint, 'scan', return_value={}), patch.object(checkpoint, 'diff', return_value={}):
            self.assertEqual(watcher.repair({}, {'deepseek': ['离线测试']})['stage'], 'nothing_changed')
        self.assertEqual([(r['member'], r['kind']) for r in self.rows(chat.net)],
                         [('deepseek', 'chat'), ('deepseek', 'chat'), ('codex', 'build')])

    def test_health_and_repair_continue_when_accounting_fails(self):
        chat, member = self.chat()
        member.can_change_files = True
        chat.members['codex'] = member
        watcher = Watcher(chat, state_file=self.root / 'watch.json', source=lambda: self.project,
                          publish=Mock(return_value={'ok': True, 'version': '0.1.99'}))
        def send(prompt, cancelled=None, **options):
            answer = Paid.send(member, prompt, cancelled, **options)
            if 'project' in options:
                (pathlib.Path(options['project']) / 'readme.txt').write_text('修好了', encoding='utf-8')
            return answer
        for failure in (
                patch.object(type(chat.net), 'turn', new_callable=PropertyMock, side_effect=RuntimeError('turn unavailable')),
                patch.object(usage_ledger, 'ensure', side_effect=RuntimeError('ledger unavailable')),
                patch.object(usage_ledger, 'record', side_effect=RuntimeError('ledger write failed'))):
            with self.subTest(failure=failure.attribute):
                (self.project / 'readme.txt').write_text('原来的内容', encoding='utf-8')
                chat.net.usage_ready = False
                with failure, patch.object(member, 'send', side_effect=send) as sent:
                    self.assertEqual(watcher.health('deepseek'), [])
                    self.assertTrue(watcher.repair({}, {'deepseek': ['离线测试']})['ok'])
                    self.assertEqual(sent.call_count, 3)
                self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '修好了')
        self.assertEqual(watcher.publish.call_count, 3)
        self.assertEqual(self.rows(chat.net), [])

    def test_local_interfaces_are_skipped_and_callbacks_keep_the_original_net(self):
        chat, member = self.chat()
        for host in ('http://127.0.0.1:1234', 'http://localhost:1234', 'http://[::1]:1234'):
            member.base_url = host
            with patch.object(member, 'send', return_value='好的') as send:
                Accounting(chat.net, 'deepseek', 'chat').send(member, '你好')
                self.assertNotIn('usage', send.call_args.kwargs)
        chat.send('你好')
        self.assertEqual(self.rows(chat.net), [])
        member.base_url = 'https://api.example.com'
        net = chat.net
        account = Accounting(net, 'deepseek', 'chat')
        with patch.object(chat, 'net', Mock()):
            account.send(member, '你好')
        self.assertEqual(len(self.rows(net)), 1)

    def test_failed_timed_out_and_stopped_calls_each_keep_one_row_and_their_stats(self):
        chat, member = self.chat()
        chat.retry_waits = []
        for text in ('额度用完', '调用超时（1 秒）', '已停止。'):
            with self.subTest(text=text):
                turn = chat.net.new_turn()
                def send(prompt, cancelled=None, usage=None, **options):
                    usage(None, member.model)
                    raise RuntimeError(text)
                with patch.object(member, 'send', send):
                    outcome = chat._timed('deepseek', '你好', free=False)
                chat._record_stats('deepseek', outcome, {'count': 2, 'chars': 10}, 20)
                rows = [r for r in self.rows(chat.net) if r['turn'] == turn]
                self.assertEqual(len(rows), 1)
                self.assertIsNone(rows[0]['receipt'])
                self.assertFalse(rows[0]['retry'])
                self.assertEqual(str(outcome['error']), text)
                error, = chat.net.db.execute('SELECT * FROM errors WHERE turn=?', (turn,)).fetchall()
                self.assertEqual((error['text'], error['retried']), (text, 0))
                stats, = chat.net.db.execute('SELECT * FROM round_stats WHERE turn=?', (turn,)).fetchall()
                self.assertEqual((stats['ok'], stats['recent_chars'], stats['memory_chars']), (0, 10, 20))

    def test_a_retry_keeps_both_actual_calls_without_double_counting(self):
        chat, member = self.chat()
        chat.retry_waits = [0]
        calls = []
        def send(prompt, cancelled=None, usage=None, **options):
            calls.append(prompt)
            usage(DEEPSEEK_USAGE if len(calls) > 1 else None, member.model)
            if len(calls) == 1:
                raise RuntimeError('connection reset')
            return '好的'
        with patch.object(member, 'send', send):
            self.assertNotIn('error', chat.send('你好')['deepseek'])
        self.assertEqual(len(calls), 2)
        self.assertEqual([r['retry'] for r in self.rows(chat.net)], [False, True])
        self.assertEqual([(r['attempt'], r['retried']) for r in chat.recent_errors()], [(1, 1)])
        self.assertEqual(chat.net.db.execute('SELECT count(*), ok FROM round_stats').fetchone()[:], (1, 1))

    def test_memory_followups_and_inner_requests_keep_separate_receipts(self):
        chat, member = self.chat()
        replies = iter(['<取记忆>{"搜索":["地图"]}</取记忆>', '好的'])
        def send(prompt, cancelled=None, usage=None, **options):
            usage(DEEPSEEK_USAGE, member.model)
            return next(replies)
        with patch.object(member, 'send', send):
            chat.send('你好')
        rows = self.rows(chat.net)
        self.assertEqual([(r['turn'], r['retry']) for r in rows], [(chat.net.turn, False)] * 2)
        self.assertEqual(chat.net.db.execute('SELECT fetches FROM round_stats').fetchone()[0], 1)
        def tools(prompt, cancelled=None, usage=None, **options):
            usage(DEEPSEEK_USAGE, member.model)
            usage(DEEPSEEK_USAGE, member.model)
            return '好的'
        with patch.object(member, 'send', tools):
            Accounting(chat.net, 'deepseek', 'chat').send(member, '你好')
        self.assertEqual(len(self.rows(chat.net)), 4)

    def test_usage_errors_and_stats_keep_the_started_library_and_turn(self):
        chat, member = self.chat()
        net, turn = chat.net, chat.net.turn
        outcome = chat._timed('deepseek', '你好', free=False)
        net.new_turn()
        other = groupchat.MemoryNet(self.root / 'other')
        self.addCleanup(other.close)
        with patch.object(chat, 'net', other):
            outcome['_accounting'].send(member, '接着回答')
            outcome['_accounting'].error('chat', 1, False, RuntimeError('测试错误'))
            chat._record_stats('deepseek', outcome, {'count': 0, 'chars': 0}, 0)
        self.assertEqual([r['turn'] for r in self.rows(net)], [turn, turn])
        self.assertEqual([r[0] for r in net.db.execute('SELECT turn FROM errors')], [turn])
        self.assertEqual([r[0] for r in net.db.execute('SELECT turn FROM round_stats')], [turn])
        self.assertEqual(self.rows(other), [])
        self.assertEqual(other.db.execute('SELECT count(*) FROM errors').fetchone()[0], 0)
        self.assertEqual(other.db.execute('SELECT count(*) FROM round_stats').fetchone()[0], 0)


class PageTimeoutTests(unittest.TestCase):
    def test_timeout_kills_the_started_edge_tree_and_has_no_unbounded_wait(self):
        """The page gets its own bounded time and a timeout is a failure that says where it stopped. Ending the whole
        Edge tree (also when its parent left first) and the bounded output wait moved into yard_server.run_tree on
        2026-11-13 (Claude, reviewed by GPT); tests/test_yard_edge_cleanup.py checks those with real processes, so this
        no longer imitates the old taskkill call it replaced."""
        from tests import test_yard_first_person as page, yard_server
        run = page.YardFirstPersonTests()
        overran = yard_server.Overran('<body>partly</body>', 'edge log', 'could not end one process')
        with patch.object(yard_server, 'run_tree', side_effect=overran) as tree:
            with self.assertRaises(AssertionError) as caught:
                run.run_page('edge', '', 'OK', timeout=7, cold=True)
        self.assertIn('院子页面 7 秒内没有完成', str(caught.exception))
        self.assertIn('could not end one process', str(caught.exception))
        tree.assert_called_once()
        self.assertEqual(tree.call_args.args[1], 7)  # the page's own limit reaches the tree runner
        self.assertIsInstance(tree.call_args.kwargs['finished'], threading.Event)
        self.assertFalse(any(arg == '--dump-dom' or arg.startswith('--timeout=') for arg in tree.call_args.args[0]))
        # The callback and the Python deadline replace both browser time limits; no retry starts a second browser.


if __name__ == '__main__':
    unittest.main()
