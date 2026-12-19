"""Explicit member handoffs, registered reviewers and safety cards. Fake members, no network."""
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import gpt_tools, memory_tools
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels
from test_groupchat import FakeMember


def handoff(what, target='claude'):
    return '<交给>' + json.dumps({'成员': target, '做什么': what}, ensure_ascii=False) + '</交给>'


class Talking(FakeMember):
    """A member that takes the group's options and answers with the words she was given."""
    def __init__(self, name, reply=None):
        super().__init__(name, reply=reply)
        self.offered = []

    def send(self, prompt, cancelled=None, **options):
        self.offered.append(options)
        return super().send(prompt, cancelled)


class NoToolTests(unittest.TestCase):
    def test_the_call_tool_is_gone(self):
        # 减掉 (user 2026-11-06): the tool, its description and the wrapper that carried it.
        for name in ('CALL_TOOL', 'with_calls'):
            self.assertFalse(hasattr(gpt_tools, name), name)

    def test_a_member_is_offered_no_call_tool(self):
        offered = [t['name'] for t in gpt_tools.PROJECT_TOOLS + gpt_tools.READ_TOOLS]
        self.assertNotIn('call_member', offered)


class AtTests(unittest.TestCase):
    def make(self, members):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        events = []
        chat = GroupChat(pathlib.Path(temp.name) / 'c', members=members, models=FakeModels(),
                         on_event=lambda kind, data: events.append((kind, data)), autosave_seconds=3600,
                         lit_score=0.35, warm_score=0.25)
        chat.release_home = pathlib.Path(temp.name) / 'release-home'
        chat.start()
        self.addCleanup(chat.close)
        return chat, events

    def test_close_timeout_keeps_the_database_open_for_the_running_call(self):
        chat, _ = self.make({'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')})
        entered, finish = threading.Event(), threading.Event()
        errors = []
        def blocked(*args):
            entered.set()
            finish.wait(5)
            try:
                chat.net.db.execute('SELECT 1').fetchone()
            except Exception as exc:
                errors.append(exc)
        stop_calls = chat._stop_calls
        with patch.object(chat, '_call_round', side_effect=blocked), \
                patch.object(chat, '_stop_calls', side_effect=lambda: stop_calls(timeout=0.02)), \
                patch.object(chat.net, 'close', wraps=chat.net.close) as closed:
            chat._take_call('deepseek', 'claude', '接手')
            chat._deliver_calls('deepseek')
            self.assertTrue(entered.wait(3))
            try:
                chat.close()
                closed.assert_not_called()
                self.assertEqual(chat.net.db.execute('SELECT 1').fetchone()[0], 1)
            finally:
                finish.set()
                chat.call_worker.join(3)
        self.assertFalse(chat.call_worker.is_alive())
        self.assertEqual(errors, [])

    def test_close_waits_for_a_call_then_closes_the_database(self):
        chat, _ = self.make({'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')})
        with patch.object(chat.net, 'close', wraps=chat.net.close) as closed:
            chat.close()
            closed.assert_called_once()
        self.assertFalse(chat.call_worker.is_alive())

    def test_an_empty_second_room_has_its_own_call_worker_and_stop_signal(self):
        from memorynet.spaces import Spaces
        with tempfile.TemporaryDirectory() as folder:
            chat = GroupChat(spaces=Spaces(pathlib.Path(folder)),
                             members={'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')},
                             models=FakeModels(), autosave_seconds=3600).start()
            self.addCleanup(chat.close)
            other = chat.room(chat.spaces.create('空白空间')['id'])
            try:
                self.assertEqual(other.transcript(), [])
                self.assertIsNot(chat.call_queue, other.call_queue)
                self.assertIsNot(chat.call_stop, other.call_stop)
                arrived = threading.Event()
                with patch.object(other, '_call_round', side_effect=lambda *a: arrived.set()), \
                        patch.object(chat, '_call_round') as wrong_room:
                    other._call_at('deepseek', handoff('@Claude 看这里'))
                    other._deliver_calls('deepseek')
                    self.assertTrue(arrived.wait(3))
                    wrong_room.assert_not_called()
                    self.assertTrue(other._stop_calls(timeout=3))
                    self.assertFalse(chat.call_stop.is_set())
            finally:
                chat.close()




    def test_a_reply_with_only_a_code_example_never_queues_a_call(self):
        chat, events = self.make({'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')})
        chat._call_at('claude', '比如发 `@DeepSeek 去院子里走到桌子旁边`')
        self.assertEqual(chat.pending_calls, {})
        self.assertFalse([data for kind, data in events if kind == 'call'])

    def test_history_speakers_are_who_spoke_here_removed_ones_included(self):
        chat, _ = self.make({'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')})
        self.assertEqual(chat.spoken_members(), [])  # a new user: nobody listed before anyone answered
        chat.net.record('ai', '旧回答。', member='gemini')  # removed since: no longer a member
        chat.net.record('user', '你好')
        chat.net.record('ai', '在。', member='claude')
        self.assertEqual(chat.spoken_members(), ['claude', 'gemini'])  # deepseek never spoke
        chat.net.record('ai', '我也在。', member='deepseek')
        self.assertEqual(chat.spoken_members(), ['deepseek', 'claude', 'gemini'])  # members first, in their order

    def test_history_speakers_follow_what_the_history_shows(self):
        # review 2026-12-10: a member with only private drafts was offered and her view was empty
        from memorynet import chapters
        chat, _ = self.make({'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')})
        chat.net.set_setting('dev_mode', False)
        chat.net.record('ai', '内部意见。', member='deepseek', session=chapters.PRIVATE)
        chat.net.record('ai', '在。', member='claude')
        self.assertEqual(chat.spoken_members(), ['claude'])
        self.assertEqual(chat.history_page('deepseek'), [])
        chat.net.set_setting('dev_mode', True)  # the developer sees drafts, in the list as in the history
        self.assertEqual(chat.spoken_members(), ['deepseek', 'claude'])
        self.assertTrue(chat.history_page('deepseek'))
        chat.net.set_setting('dev_mode', False)
        self.assertEqual(chat.spoken_members(), ['claude'])
        chat.net.record('ai', '公开说一句。', member='deepseek')
        self.assertEqual(chat.spoken_members(), ['deepseek', 'claude'])

    def test_history_speakers_wait_for_the_first_companion_bubble(self):
        # review 2026-12-10: a delayed companion reply was recorded, nothing was out yet, and she was already listed
        chat, _ = self.make({'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')})
        held = chat.net.record('ai', '第一句\n第二句', member='mia',
                               life_delivery={'parts': ['第一句', '第二句'], 'shown': 0, 'due': 0})
        self.assertEqual(chat.spoken_members(), [])
        self.assertEqual(chat.history_page('mia'), [])
        chat.net.record('ai', '在。', member='claude')  # a later row moves the cache past the held one
        self.assertEqual(chat.spoken_members(), ['claude'])
        self.assertTrue(chat.net.move_life_delivery(held, 1, 0, 'waiting'))
        self.assertEqual(chat.spoken_members(), ['claude', 'mia'])
        self.assertTrue(chat.history_page('mia'))
        never = chat.net.record('ai', '没发出', member='nora', life_delivery={'parts': ['没发出'], 'shown': 0, 'due': 0})
        self.assertTrue(chat.net.move_life_delivery(never, 0, 0, 'interrupted'))  # stopped before her first line
        self.assertEqual(chat.spoken_members(), ['claude', 'mia'])

    def test_dsml_is_hidden_in_new_replies_and_old_history_even_in_developer_mode(self):
        block = ('<｜DSML｜function_calls><｜DSML｜invoke name="read_file">x.py'
                 '</｜DSML｜invoke></｜DSML｜function_calls>')
        for dev in (False, True):
            chat, events = self.make({'deepseek': Talking('DeepSeek', reply='完成。' + block)})
            chat.net.set_setting('dev_mode', dev)
            old = chat.net.record('ai', '旧说明。' + block, member='deepseek')
            user = chat.net.record('user', '格式原文：' + block)
            self.assertIn('DSML', chat.net.care_original_text(old))
            self.assertEqual(chat.transcript(), [('deepseek', '旧说明。'), (None, '格式原文：' + block)])
            self.assertEqual(chat.history_page()[1]['text'], '旧说明。')
            self.assertEqual(chat.net.care_original_text(user), '格式原文：' + block)
            chat.send('继续')
            replies = [d['text'] for k, d in events if k == 'reply']
            self.assertEqual(replies[-1], '完成。')
            self.assertIn('DSML', chat.net.care_original_text(old))



    def test_a_name_without_at_wakes_nobody(self):
        other = Talking('Claude')
        chat, events = self.make({'deepseek': Talking('DeepSeek', reply='我请 Claude 看一下'),
                                  'claude': other})
        chat.send('你好')
        time.sleep(0.8)
        self.assertFalse([d for kind, d in events if kind == 'call'])
        self.assertFalse([p for p in other.prompts if '叫你来接手' in p])

    def test_the_call_waits_until_her_own_round_is_written_down(self):
        chat, _ = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        chat.busy['deepseek'] = {'task': '动手'}
        with patch.object(chat, '_call_round') as called:
            chat._call_at('deepseek', handoff('@Claude 看这里'))
            called.assert_not_called()  # her round is still running
            chat._deliver_calls('deepseek')
            deadline = time.time() + 10
            while time.time() < deadline and not called.called:
                time.sleep(0.02)
        self.assertTrue(called.called)
        self.assertEqual(called.call_args[0][:3], ('deepseek', 'claude', '@Claude 看这里'))

    def test_prose_user_mention_keeps_an_explicit_member_handoff(self):
        for route in ('tool', 'tag', 'return_to', 'no_handoff', 'explicit_user', 'needs_decision'):
            with self.subTest(route=route):
                chat, events = self.make({'claude': FakeMember('Claude'), 'codex': FakeMember('Codex')})
                entry = chat.busy['claude'] = {'task': '返修', 'call_hop': 1, 'lane': '复验'}
                body = '@用户 返修结果已经写好。'
                stats = {}
                if route in ('tool', 'return_to', 'needs_decision'):
                    if route == 'return_to':
                        entry['return_to'] = 'codex'
                    tool = memory_tools.MemoryTools(chat, 'claude', stats)
                    self.assertIn('已登记', tool.run('handoff', {'成员': 'codex', '做什么': '请复验'}))
                if route == 'tag':
                    body += handoff('请复验', 'codex')
                if route == 'explicit_user':
                    body += handoff('请决定', '用户')
                if route == 'needs_decision':
                    body += '<接力结果>{"需拍板":true}</接力结果>'

                saved = chat._finish('claude', dict(stats, reply=body), None)
                sent = threading.Event()
                expect_delivery = route in ('tool', 'tag', 'return_to')
                with patch.object(chat, '_call_round', side_effect=lambda *_args, **_kwargs: sent.set()) as deliver:
                    chat._wind_down('claude', '', saved, 0)
                    if expect_delivery:
                        self.assertTrue(sent.wait(5), events)
                        self.assertEqual(deliver.call_args.args[:2], ('claude', 'codex'))
                        self.assertIn('请复验', deliver.call_args.args[2])
                    else:
                        deliver.assert_not_called()
                calls = [data for kind, data in events if kind == 'call']
                stops = [data for kind, data in events if kind == 'call_stopped']
                if expect_delivery:
                    self.assertEqual([(call['to'], call['lane']) for call in calls], [('codex', '复验')])
                    self.assertFalse(any(stop['reason'] == '交给用户等决定' for stop in stops))
                else:
                    self.assertEqual(calls, [])
                    self.assertEqual([stop['reason'] for stop in stops], ['交给用户等决定'])
                    if route == 'needs_decision':
                        self.assertIn('本棒需要用户决定', stops[0]['detail'])

    def test_she_does_not_wake_herself(self):
        chat, events = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        chat._call_at('deepseek', '@DeepSeek 我自己来')
        self.assertEqual(chat.pending_calls, {})

    def test_too_long_a_chain_with_no_word_from_the_user_asks(self):
        chat, events = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        chat.pending_calls['deepseek'] = [('claude', '@deepseek 再看', chat.CALL_CHAIN + 1)]
        with patch.object(chat, '_call_round') as called:
            chat._deliver_calls('deepseek')
            time.sleep(0.1)
        called.assert_not_called()
        # 2026-11-09: no longer a passing line but a card (call_held) saying who should go on, with one button
        held = [d for kind, d in events if kind == 'call_held']
        self.assertEqual(len(held), 1)
        notices = [held[0]['text']]
        self.assertTrue(notices)
        self.assertIn('次数到了', notices[-1])   # 停下来问用户，不是自己接着叫
        self.assertEqual(held[0]['what'], '@deepseek 再看')
        self.assertEqual((held[0]['from'], held[0]['to'], held[0]['what']), ('deepseek', 'claude', '@deepseek 再看'))
        self.assertIn('Claude', notices[-1])
        # kept for a reload: the line, and the card while the call is held
        self.assertEqual([(n['kind'], n['text']) for n in chat.notices()], [('call_held', notices[-1])])
        self.assertEqual([c['id'] for c in chat.held_call_cards()], [held[0]['id']])

    def test_the_held_call_goes_out_once_on_the_users_click(self):
        chat, events = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        chat.pending_calls['deepseek'] = [('claude', '@Claude 复核 atomic.py', chat.CALL_CHAIN + 1)]
        with patch.object(chat, '_call_round') as called:
            chat._deliver_calls('deepseek')
            card = [d for kind, d in events if kind == 'call_held'][0]
            chat.resume_call(card['id'])
            with self.assertRaises(ValueError):  # a second click (or another window) sends nothing more
                chat.resume_call(card['id'])
            deadline = time.time() + 10
            while time.time() < deadline and not called.called:
                time.sleep(0.02)
            time.sleep(0.2)
        self.assertEqual(called.call_count, 1)
        self.assertEqual(called.call_args[0][:3], ('deepseek', 'claude', '@Claude 复核 atomic.py'))
        self.assertEqual(called.call_args[0][3], 1)  # her click is her word: a fresh chain
        self.assertEqual([d['id'] for kind, d in events if kind == 'call_resumed'], [card['id']])
        self.assertEqual(chat.held_call_cards(), [])
        with self.assertRaises(ValueError):
            chat.resume_call('no-such-call')

    def spaced(self):
        """A chat with a space list: space A open, space B made beside it."""
        from memorynet.spaces import Spaces
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        chat = GroupChat(spaces=Spaces(pathlib.Path(temp.name)),
                         members={'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')},
                         models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(chat.close)
        return chat, chat.space_id, chat.spaces.create('B 空间')['id']

    def wait_called(self, called):
        deadline = time.time() + 10
        while time.time() < deadline and not called.called:
            time.sleep(0.02)
        time.sleep(0.2)

    def test_a_held_call_stays_in_its_space_across_a_switch(self):
        # found 2026-11-09 (GPT's review): A's card showed in B, and B's click sent A's handover in B
        chat, a, b = self.spaced()
        with patch.object(chat, '_call_round') as called:
            chat._hold_call('deepseek', 'claude', '@Claude 复核 atomic.py', chat.CALL_CHAIN + 1)
            card = chat.held_call_cards()[0]
            chat.switch_space(b)
            self.assertEqual(chat.held_call_cards(), [])
            chat.switch_space(a)
            self.assertEqual([c['id'] for c in chat.held_call_cards()], [card['id']])
            chat.resume_call(card['id'])
            self.wait_called(called)
        self.assertEqual(called.call_count, 1)
        self.assertEqual(called.call_args[0][:4], ('deepseek', 'claude', '@Claude 复核 atomic.py', 1))
        self.assertEqual(chat.held_call_cards(), [])

    def test_an_old_card_sent_from_another_space_goes_nowhere_and_stays(self):
        chat, a, b = self.spaced()
        with patch.object(chat, '_call_round') as called:
            chat._hold_call('deepseek', 'claude', '@Claude 复核 atomic.py', chat.CALL_CHAIN + 1)
            card = chat.held_call_cards()[0]
            chat.switch_space(b)
            with self.assertRaises(ValueError):  # the server refuses, not only the window hiding it
                chat.resume_call(card['id'])
            time.sleep(0.3)
            called.assert_not_called()
            chat.switch_space(a)
            self.assertEqual([c['id'] for c in chat.held_call_cards()], [card['id']])  # not lost in A
            chat.resume_call(card['id'])
            self.wait_called(called)
        self.assertEqual(called.call_count, 1)

    def test_two_open_rooms_keep_their_own_held_calls(self):
        chat, a, b = self.spaced()
        other = chat.room(b)
        try:
            self.assertIsNot(chat.held_calls, other.held_calls)
            with patch.object(chat, '_call_round') as here, patch.object(other, '_call_round') as there:
                chat._hold_call('deepseek', 'claude', 'A 的交代', chat.CALL_CHAIN + 1)
                other._hold_call('claude', 'deepseek', 'B 的交代', chat.CALL_CHAIN + 1)
                mine, theirs = chat.held_call_cards(), other.held_call_cards()
                self.assertEqual([c['what'] for c in mine], ['A 的交代'])
                self.assertEqual([c['what'] for c in theirs], ['B 的交代'])
                with self.assertRaises(ValueError):
                    other.resume_call(mine[0]['id'])
                with self.assertRaises(ValueError):
                    chat.resume_call(theirs[0]['id'])
                time.sleep(0.3)
                here.assert_not_called()
                there.assert_not_called()
                self.assertEqual([c['id'] for c in chat.held_call_cards()], [mine[0]['id']])
                self.assertEqual([c['id'] for c in other.held_call_cards()], [theirs[0]['id']])
                other.resume_call(theirs[0]['id'])
                self.wait_called(there)
                here.assert_not_called()
            self.assertEqual(there.call_args[0][:3], ('claude', 'deepseek', 'B 的交代'))
        finally:
            chat.close()

    def spaced_with(self, events):
        """Like spaced(), with Claude a real (fake) member whose prompts are seen and the window's events caught."""
        from memorynet.spaces import Spaces
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        claude = Talking('Claude')
        chat = GroupChat(spaces=Spaces(pathlib.Path(temp.name)),
                         members={'deepseek': Talking('DeepSeek'), 'claude': claude}, models=FakeModels(),
                         on_event=lambda kind, data: events.append((kind, data)), autosave_seconds=3600).start()
        self.addCleanup(chat.close)
        return chat, claude, chat.space_id, chat.spaces.create('B 空间')['id']

    def test_a_clicked_card_queued_before_a_switch_does_not_run_in_the_new_space(self):
        # found 2026-11-09 (GPT's review, 20:39): clicked in A, switched to B before the worker took it, run in B
        events = []
        chat, claude, a, b = self.spaced_with(events)
        chat._hold_call('deepseek', 'claude', '@Claude 复核 atomic.py', chat.CALL_CHAIN + 1)
        card = chat.held_call_cards()[0]
        real, taken, go, ran = chat._call_round, threading.Event(), threading.Event(), threading.Event()
        def held_back(*item):  # the worker has it but has not started it yet
            taken.set()
            go.wait(10)
            try:
                real(*item)
            finally:
                ran.set()
        with patch.object(chat, '_call_round', side_effect=held_back):
            chat.resume_call(card['id'])
            self.assertTrue(taken.wait(5))
            chat.switch_space(b)
            go.set()
            self.assertTrue(ran.wait(10))
        self.assertFalse(claude.prompts, 'A 的交代在 B 里被接收了')
        self.assertNotIn('claude', chat.busy)
        self.assertEqual(chat.held_call_cards(), [])  # no card of A in B
        self.assertTrue([d for k, d in events if k == 'notice' and '没有发出' in d['text']])
        chat.switch_space(a)
        back = chat.held_call_cards()
        self.assertEqual([c['what'] for c in back], ['@Claude 复核 atomic.py'])  # kept in A, not used up
        self.assertIn(back[0]['text'], [n['text'] for n in chat.notices() if n['kind'] == 'call_held'])  # the window shows it
        chat.resume_call(back[0]['id'])
        deadline = time.time() + 20
        while time.time() < deadline and not (claude.prompts and 'claude' not in chat.busy):
            time.sleep(0.02)
        self.assertEqual(len(claude.prompts), 1)
        self.assertIn('复核 atomic.py', claude.prompts[0])

    def test_a_call_written_in_a_space_left_before_delivery_is_not_queued_here(self):
        events = []
        chat, claude, a, b = self.spaced_with(events)
        chat._call_at('deepseek', handoff('@Claude 看这里'))
        chat.switch_space(b)
        with patch.object(chat, '_call_round') as called:
            chat._deliver_calls('deepseek')
            time.sleep(0.3)
        called.assert_not_called()
        self.assertTrue(chat.call_queue.empty())
        chat.switch_space(a)
        self.assertEqual([c['what'] for c in chat.held_call_cards()], ['@Claude 看这里'])

    def test_a_switch_while_the_call_waits_for_her_keeps_it_out_of_the_new_space(self):
        events = []
        chat, claude, a, b = self.spaced_with(events)
        chat.busy['claude'] = {'task': '正忙'}
        worker = threading.Thread(target=chat._call_round, args=('deepseek', 'claude', '看这里', 1, a, time.time()))
        worker.start()
        deadline = time.time() + 5
        while time.time() < deadline and not [d for k, d in events if k == 'notice' and '排着队' in d['text']]:
            time.sleep(0.02)
        with chat.busy_lock:  # she is free and the space is switched before the waiting call looks again
            del chat.busy['claude']
            chat.switch_space(b)
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertFalse(claude.prompts, 'A 的交代在 B 里被接收了')
        chat.switch_space(a)
        self.assertEqual([c['what'] for c in chat.held_call_cards()], ['看这里'])

    def test_a_switch_back_after_the_lock_said_no_does_not_let_it_run(self):
        # found 2026-11-09 (GPT's review, 21:10): the lock found B and did not take her; switched back to A before the
        # worker went on, the space was read again outside the lock and the call ran with her not marked busy
        events = []
        chat, claude, a, b = self.spaced_with(events)
        real, worker_box = chat.busy_lock, []
        decided, go = threading.Event(), threading.Event()

        class Pausing:  # the same lock; the worker stops right after it lets go of it the first time
            def acquire(self, *args, **kwargs):
                return real.acquire(*args, **kwargs)

            def release(self):
                real.release()

            def __enter__(self):
                real.acquire()
                return self

            def __exit__(self, *exc):
                real.release()
                # only the lock of the round's own space check, not the ones of helpers it calls before
                mine = sys._getframe(1).f_code.co_name == '_call_round'
                if mine and worker_box and threading.current_thread() is worker_box[0] and not decided.is_set():
                    decided.set()
                    go.wait(10)
                return False

        chat.switch_space(b)
        chat.busy_lock = Pausing()
        errors = []
        def run():
            try:
                chat._call_round('deepseek', 'claude', '看这里', 1, a, time.time())
            except Exception as exc:  # e.g. the UnboundLocalError of the old code
                errors.append(exc)
        worker = threading.Thread(target=run)
        worker_box.append(worker)
        worker.start()
        self.assertTrue(decided.wait(5))   # the lock saw B and did not take her
        chat.busy_lock = real
        chat.switch_space(a)              # back to A before the worker goes on
        go.set()
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertFalse(claude.prompts, '锁里已经拒了，切回来又被放行了')
        self.assertNotIn('claude', chat.busy)
        self.assertEqual([c['what'] for c in chat.held_call_cards()], ['看这里'])  # a card of A, still clickable
        chat.resume_call(chat.held_call_cards()[0]['id'])
        deadline = time.time() + 20
        while time.time() < deadline and not (claude.prompts and 'claude' not in chat.busy):
            time.sleep(0.02)
        self.assertEqual(len(claude.prompts), 1)

    def test_a_late_handover_says_when_it_was_written_and_asks_to_check(self):
        # 2026-11-09: GPT's 18:44 handover reached DeepSeek at 19:29 looking fresh. No expiry, only the time said.
        other = Talking('Claude')
        chat, _ = self.make({'deepseek': Talking('DeepSeek'), 'claude': other})
        written = time.time() - 45 * 60
        chat._call_round('deepseek', 'claude', '旧的交代', 1, chat.space_id, written)
        self.assertIn(time.strftime('%H:%M', time.localtime(written)), other.prompts[-1])
        self.assertIn('过了 45 分钟', other.prompts[-1])
        self.assertIn('先核对', other.prompts[-1])
        self.assertIn('旧的交代', other.prompts[-1])
        chat._call_round('deepseek', 'claude', '新的交代', 1, chat.space_id, time.time())
        self.assertNotIn('先核对', other.prompts[-1])
        self.assertIn('写下的交代', other.prompts[-1])

    def test_two_handovers_between_the_same_two_both_arrive(self):
        # Not one replacing the other: two unrelated things between the same pair are both still wanted.
        chat, _ = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        with patch.object(chat, '_call_round') as called:
            chat._call_at('deepseek', handoff('@Claude 甲件'))
            chat._call_at('deepseek', handoff('@Claude 乙件'))
            chat._deliver_calls('deepseek')
            deadline = time.time() + 10
            while time.time() < deadline and called.call_count < 2:
                time.sleep(0.02)
            time.sleep(0.2)
        self.assertEqual([c[0][2] for c in called.call_args_list], ['@Claude 甲件', '@Claude 乙件'])

    def test_a_refused_card_is_not_used_up(self):
        chat, events = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        chat._hold_call('deepseek', 'claude', '@Claude 复核', chat.CALL_CHAIN + 1)
        card = chat.held_call_cards()[0]
        away = chat.members.pop('claude')
        try:
            with self.assertRaises(ValueError):
                chat.resume_call(card['id'])
        finally:
            chat.members['claude'] = away
        self.assertEqual([c['id'] for c in chat.held_call_cards()], [card['id']])  # still there, still clickable
        with patch.object(chat, '_call_round') as called:
            chat.resume_call(card['id'])
            self.wait_called(called)
        self.assertEqual(called.call_count, 1)

    def test_the_relay_sheets_reviewer_is_called_when_that_leg_is_done(self):
        chat, events = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        rid = chat.relay.create('项目', [{'member': 'deepseek', 'reviewer': 'claude', '做什么': '搭好 atomic.py'}])
        job = {'relay': (rid, 0), 'ok': True, 'ticket': ('deepseek',), 'needs': [],
               'done': threading.Event(), 'stopped': threading.Event(), 'request': None}
        with patch.object(chat, '_deliver_calls'):
            chat._finish_assignment(job)
        calls = [d for kind, d in events if kind == 'call']
        self.assertEqual([(c['from'], c['to']) for c in calls], [('deepseek', 'claude')])
        self.assertIn('验收人', calls[0]['what'])
        self.assertIn('搭好 atomic.py', calls[0]['what'])

    def test_a_failed_leg_does_not_call_the_reviewer(self):
        chat, events = self.make({'deepseek': FakeMember('DeepSeek'), 'claude': FakeMember('Claude')})
        rid = chat.relay.create('项目', [{'member': 'deepseek', 'reviewer': 'claude', '做什么': '搭建'}])
        job = {'relay': (rid, 0), 'ok': False, 'ticket': ('deepseek',), 'needs': [], 'reason': '失败了',
               'done': threading.Event(), 'stopped': threading.Event(), 'request': None}
        with patch.object(chat, '_deliver_calls'):
            chat._finish_assignment(job)
        self.assertFalse([d for kind, d in events if kind == 'call'])

    def test_the_called_member_answers_what_was_handed_over(self):
        other = Talking('Claude')
        chat, events = self.make({'deepseek': Talking('DeepSeek'), 'claude': other})
        chat.busy['deepseek'] = {'task': '动手'}
        chat._call_at('deepseek', handoff('@Claude 看 memorynet/atomic.py 和它的测试'))
        chat._deliver_calls('deepseek')
        deadline = time.time() + 20
        while time.time() < deadline and not (other.prompts and 'claude' not in chat.busy):
            time.sleep(0.02)
        self.assertTrue(other.prompts, '被叫的人没被叫起来')
        self.assertIn('看 memorynet/atomic.py 和它的测试', other.prompts[-1])
        self.assertIn('DeepSeek', other.prompts[-1])
        self.assertNotIn('claude', chat.busy)  # freed again after her round
        kinds = [kind for kind, _data in events]
        self.assertIn('reply', kinds)

    def test_a_stop_from_an_old_round_does_not_drop_a_new_call(self):
        # 2026-11-07: Codex had been stopped earlier; Claude's later @Codex said "这一棒没有发出" all the same
        other = Talking('Codex')
        chat, events = self.make({'claude': Talking('Claude'), 'codex': other})
        chat._cancel('codex').set()  # stopped long ago, that round is over
        chat._call_at('claude', handoff('@Codex 灯光和昼夜轮到你了', 'codex'))
        chat._deliver_calls('claude')
        for _ in range(200):
            if other.prompts:
                break
            time.sleep(0.02)
        self.assertTrue(other.prompts, '旧的停止把新的接力挡住了')
        self.assertFalse(any('没有发出' in str(data) for _kind, data in events))

    def test_a_stop_before_the_round_means_she_is_not_woken(self):
        other = Talking('Claude')
        chat, events = self.make({'deepseek': Talking('DeepSeek'), 'claude': other})
        chat._call_at('deepseek', handoff('@Claude 看这里'))
        chat._cancel('claude').set()  # the user pressed stop
        chat._call_round('deepseek', 'claude', '@Claude 看这里', 1)
        self.assertFalse(other.prompts)
        self.assertNotIn('claude', chat.busy)

    def test_a_busy_member_gets_the_call_once_she_is_free(self):
        # User 2026-11-06: a call to a busy member used to be dropped ("这一棒没送到"); now it waits its turn, and she
        # is still never woken twice: nothing reaches her while she is busy, the handover comes once she is free.
        other = Talking('Claude')
        chat, events = self.make({'deepseek': Talking('DeepSeek'), 'claude': other})
        chat.busy['claude'] = {'task': '正忙'}
        worker = threading.Thread(target=chat._call_round, args=('deepseek', 'claude', '看这里', 1))
        worker.start()
        time.sleep(1.5)
        self.assertFalse(other.prompts)
        self.assertTrue([d for kind, d in events if kind == 'notice' and '排着队' in d['text']])
        with chat.busy_lock:
            del chat.busy['claude']
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(other.prompts), 1)
        self.assertIn('看这里', str(other.prompts[0]))


if __name__ == '__main__':
    unittest.main()
