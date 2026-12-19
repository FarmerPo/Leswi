"""B of the wake chain (WAKE_TERMS 11.1): how a member says "go and do this little string" and "wait this long or
for this event", and the three groupchat.py wires that carry it in the call layer.

Real Home/HomeRound/GroupChat code only; model answers are scripted, so this is not real-member or visual acceptance.
Every database lives in the system temporary directory.
"""
import json
import pathlib
import tempfile
import time
import unittest
from collections import deque
from unittest.mock import patch

from memorynet import connectors, groupchat, homecall, homenet, homescene, paths
from tests.test_caretaker import FakeModels

ACTIONS = ['挥手', '点头', '害羞', '坐下']


def tool(name, **arguments):
    return '<家中工具>' + json.dumps({'name': name, 'arguments': arguments}, ensure_ascii=False) + '</家中工具>'


class ScriptedMember:
    def __init__(self, label):
        self.label, self.prompts, self.answers = label, [], deque()

    def send(self, prompt, cancelled=None):
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError('Unexpected model invocation: ' + self.label)
        answer = self.answers.popleft()
        return answer(prompt) if callable(answer) else answer

    def status(self):
        return True, '隔离测试成员'


class ToolExpressionTests(unittest.TestCase):
    """home_do / home_wait as the member's own words, through the real tool boundary."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-do-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        folder = pathlib.Path(temp.name)
        self.wakes, self.notices = [], []
        self.home = homenet.Home(folder, wake=lambda *args: self.wakes.append(args))
        self.home.on_brake = self.notices.append
        self.addCleanup(self.home.close)
        self.page = self.home.open_page()
        self.call = homecall.HomeRound(self.home, 'claude', ACTIONS)
        self.now = time.time()

    def commands(self):
        return self.home.poll_commands(self.page)

    def test_custom_motion_is_one_step_with_one_receipt(self):
        keys = [{'t': 0.4, '头歪': 12, '右肩外': 30}, {'t': 1.2, '头歪': -5, '右手腕转': 15}]
        step = {'act': '自创', 'keys': keys, 'expression': 'smile', 'target': 'user'}
        self.assertIn('已提交', self.call.run('home_do', {'steps': [{'go': '前门'}, step]}))
        self.home.command_result(self.page, self.commands()[0]['id'], 'arrived')
        self.assertEqual(self.wakes, [])
        command, = self.commands()
        self.assertEqual({k: command[k] for k in step}, step)
        self.home.command_result(self.page, command['id'], 'done')
        self.assertEqual(len(self.wakes), 1)
        self.assertIn('自创', homecall.instruction())
        self.assertLess(len(homecall.instruction()), 1800)

    def test_bad_custom_motion_leaves_previous_plan_alone(self):
        old = self.home.wait('claude', '等一会儿', '看书', at=self.now + 300, now=self.now)
        good = {'t': 1, '头歪': 4}
        for keys in [None, [], [None], [{'t': 1}], [good, good], [good, dict(good, t=0.8)],
                     [dict(good, t=12)], [dict(good, t=float('nan'))], [dict(good, t=True)],
                     [dict(good, 头歪=170)], [dict(good, 头歪=float('inf'))], [dict(good, 头歪='3')],
                     [dict(good, 下沉=2)], [dict(good, __proto__={})], [dict(good, t=i / 5) for i in range(18)]]:
            with self.subTest(keys=keys):
                result = self.call.run('home_do', {'steps': [{'go': '门'}, {'act': '自创', 'keys': keys}]})
                self.assertTrue(result.startswith('错误'), result)
        self.assertIn('错误', self.call.run('home_do', {'steps': [{'act': '挥手', 'keys': [good]}]}))
        self.assertEqual(self.home.suspension('claude')['plan_id'], old['plan_id'])
        self.assertEqual(self.commands(), [])

    def test_a_little_string_of_body_steps_is_asked_for_once_and_wakes_at_its_end(self):
        # (11-10: no furniture moving until the yard can do it -- a string with one is refused whole)
        self.assertIn('不能搬家具', self.call.run('home_do', {'steps': [{'go': '房间'}, {'move': '椅子', 'to': '床边'}]}))
        self.assertEqual(self.call.out, [])
        text = self.call.run('home_do', {'steps': [{'go': '房间'}, {'act': '坐下'}, {'act': '挥手'}],
                                         'intent': '回房间坐下，挥挥手', 'then': '看书'})
        self.assertIn('已提交', text)
        self.assertIn('3 步', text)
        self.assertTrue(self.call.suspended)
        plan = self.home.suspension('claude')
        self.assertEqual((plan['kind'], plan['intent_text'], plan['on_wake_intent']),
                         ('body_sequence', '回房间坐下，挥挥手', '看书'))
        self.assertEqual([c['status'] for c in self.call.out], ['submitted'])
        self.assertEqual(self.commands()[0]['go'], '房间')
        for index, status in enumerate(('arrived', 'done', 'done')):
            self.home.command_result(self.page, self.commands()[0]['id'], status)
            self.assertEqual(len(self.wakes), 1 if index == 2 else 0)  # a step is not a waking; the end is
        event, = self.home.wake_events('claude')
        self.assertEqual(event['reason'], 'completed')
        self.assertIn('3/3', event['result'])

    def test_a_wrong_action_name_submits_nothing_and_offers_the_few_it_could_be(self):
        text = self.call.run('home_do', {'steps': [{'go': '房间'}, {'act': '挥挥'}], 'intent': '挥手', 'then': ''})
        self.assertIn('没有这个动作', text)
        self.assertIn('挥手', text)
        self.assertFalse(self.call.suspended)
        self.assertEqual(self.call.out, [])
        self.assertIsNone(self.home.suspension('claude'))
        self.assertEqual(self.commands(), [])

    def test_bad_steps_are_refused_without_touching_the_old_suspension(self):
        old = self.home.wait('claude', '等一会儿', '看书', at=self.now + 300, now=self.now)
        for steps in ([], [{'go': '门', 'act': '挥手'}], [{'move': '椅子'}], ['挥手']):
            with self.subTest(steps=steps):
                self.assertIn('错误', self.call.run('home_do', {'steps': steps}))
                self.assertEqual(self.home.suspension('claude')['plan_id'], old['plan_id'])
        self.assertIn('错误', self.call.run('home_do', {}))
        self.assertEqual(self.home.poll_cancellations(self.page), [])

    def test_waiting_for_minutes_is_one_suspension_and_rings_once(self):
        text = self.call.run('home_wait', {'intent': '睡一会儿', 'then': '起来看书', 'minutes': 5})
        self.assertIn('5 分钟后', text)
        self.assertIn('起来看书', text)
        self.assertTrue(self.call.suspended)
        plan = self.home.suspension('claude')
        self.assertEqual((plan['kind'], plan['intent_text'], plan['on_wake_intent']), ('wait', '睡一会儿', '起来看书'))
        at = plan['wake_condition']['at']
        self.assertAlmostEqual(at, time.time() + 300, delta=30)
        self.assertEqual(self.home.due(at - 1), [])
        self.assertEqual(self.home.due(at), ['claude'])
        self.assertEqual(self.home.due(at + 1), [])
        self.assertEqual(self.home.wake_events('claude')[0]['reason'], 'time_due')
        self.assertIn('起来看书', self.home.waking('claude', '', '', '时间到了'))

    def test_waiting_for_an_event_is_refused_since_nothing_would_ever_say_it_came(self):
        # (user 2026-11-10: "等某件事" went -- the old test is in tests/retired/home_is_home_2026_11_10.py)
        text = self.call.run('home_wait', {'intent': '等书送来', 'then': '读书', 'event': '书到了'})
        self.assertIn('不能等某件事', text)
        self.assertIsNone(self.home.suspension('claude'))

    def test_zero_negative_and_vague_lengths_are_refused_on_the_spot(self):
        old = self.home.wait('claude', '原来的等待', '看书', at=self.now + 300, now=self.now)
        for bad in (0, -5, 0.0, float('nan'), float('inf'), 'abc', True):
            with self.subTest(minutes=bad):
                text = self.call.run('home_wait', {'intent': '等', 'then': '看书', 'minutes': bad})
                self.assertIn('错误', text)
                self.assertEqual(self.home.suspension('claude')['plan_id'], old['plan_id'])
        for args in ({'intent': '等', 'then': '看书'},  # neither
                     {'intent': '','then': '看书', 'minutes': 5}, {'intent': '等', 'then': '', 'minutes': 5}):
            with self.subTest(args=args):
                self.assertIn('错误', self.call.run('home_wait', args))
        self.assertEqual(self.home.wake_events('claude'), [])  # a refused setting never wakes her
        self.assertEqual(self.home.due(self.now + 301), ['claude'])  # and the old wait is still the old wait

    def test_a_body_whose_stop_is_unconfirmed_keeps_the_new_wait_out(self):
        self.call.run('home_do', {'steps': [{'go': '门口'}]})
        command = self.commands()[0]['id']
        self.home.command_result(self.page, command, 'result_unknown')
        text = self.call.run('home_wait', {'intent': '等', 'then': '看书', 'minutes': 5})
        self.assertIn('新挂起尚未建立', text)
        self.assertEqual(self.home.suspension('claude')['kind'], 'body_sequence')

    def test_a_paused_member_is_told_instead_of_raising(self):
        self.home.pause(True)
        with self.home.command_round():
            self.assertIn('错误', self.call.run('home_wait', {'intent': '等', 'then': '看书', 'minutes': 5}))
            self.assertIn('错误', self.call.run('home_do', {'steps': [{'act': '挥手'}]}))
        self.assertEqual(self.commands(), [])

    def test_a_round_from_before_a_pause_cannot_change_the_later_suspension(self):
        # GPT's blocking find, carried down to B: the round that was open when the user paused must not touch what
        # she waits on after the resume. Same lock-and-epoch check the backend applies to submit/wait.
        self.home.pause(True)
        self.home.pause(False)  # one pause moved the epoch past the round below
        fresh = self.home.wait('claude', '恢复后的新等待', '看书', at=self.now + 300, now=self.now)
        stale = self.home.automation()['epoch'] - 1
        with self.home.command_round(0, stale):
            self.assertIn('错误', self.call.run('home_wait', {'intent': '旧轮次', 'then': '看书', 'minutes': 5}))
            self.assertIn('错误', self.call.run('home_do', {'steps': [{'act': '挥手'}]}))
            self.assertFalse(self.call.suspended, '一条都没算交出去')
        self.assertEqual(self.home.suspension('claude')['plan_id'], fresh['plan_id'])  # the new wait is untouched
        self.assertEqual(self.commands(), [])  # no body was sent for her either
        self.assertEqual(self.home.wake_events('claude'), [])  # and being refused woke nobody
        self.assertIn('恢复后不补跑', self.notices[0]['text'])  # it was said, not swallowed
        with self.home.command_round(0, self.home.automation()['epoch']):  # the round that is current still works
            self.assertIn('记下了', self.call.run('home_wait', {'intent': '现在', 'then': '看书', 'minutes': 5}))

    def test_the_instructions_offer_both_new_expressions_and_still_hide_the_names(self):
        text = homecall.instruction()
        self.assertIn('home_do', text)
        self.assertIn('home_wait', text)
        self.assertIn('steps', text)
        self.assertIn('minutes', text)
        self.assertIn('home_do', homecall.ADMITTED)
        self.assertIn('home_wait', homecall.ADMITTED)
        for action in ACTIONS:
            self.assertNotIn(action, text)


class CallLayerWiringTests(unittest.TestCase):
    """groupchat.py: one submission a home round, no turn quota, and the delivery pairing with recovery."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-wire-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        for target in (paths, groupchat):
            patcher = patch.object(target, 'APP_DATA' if target is paths else 'data_dir',
                                   self.folder if target is paths else (lambda: self.folder))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.member = ScriptedMember('Claude')
        self.chat = groupchat.GroupChat(folder=self.folder / 'work', members={'claude': self.member},
                                        models=FakeModels())
        self.wakes = []
        self.home = homenet.Home(self.folder / 'home', wake=lambda *args: self.wakes.append(args))
        self.addCleanup(self.home.close)
        self.home.open_page()
        self.chat.home_backend, self.chat.home_actions = self.home, list(ACTIONS)
        patcher = patch.object(self.chat, '_home_worker_start')
        self.worker_start = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.chat.close)
        self.events = []
        self.chat.on_event = lambda kind, data: self.events.append((kind, dict(data)))

    def commands(self):
        return self.home.poll_commands(self.home.page)

    def test_one_home_round_submits_once_and_lets_the_body_go_on(self):
        self.member.answers.extend([tool('home_do', steps=[{'go': '房间'}, {'act': '坐下'}],
                                         intent='回房间坐下', then='看书') + tool('home_do', steps=[{'go': '门口'}]),
                                    '好，等回报。'])
        self.chat._home_round('claude', '收到回报')
        # (11-10: one call -- the yard took the first, the round ended and the second was not run; old in tests/retired)
        self.assertEqual(len(self.member.prompts), 1)
        pending = self.commands()
        self.assertEqual(len(pending), 1)
        self.assertEqual((pending[0]['go'], pending[0]['status']), ('房间', 'submitted'))
        self.assertEqual(self.home.poll_cancellations(self.home.page), [])  # her own body was not asked to stop
        plan = self.home.suspension('claude')
        self.assertEqual((plan['status'], len(plan['steps'])), ('pending', 2))
        self.assertFalse(self.chat.call_workers)
        self.assertFalse([data for kind, data in self.events if kind == 'error'], self.events)

    def test_no_turn_quota_but_a_runaway_guard_stops_the_round_and_says_why(self):
        self.member.answers.extend([tool('home_find', what='打招呼')] * 10)
        brakes = []
        self.home.on_brake = brakes.append
        with patch.object(homescene, 'HOME_TURNS', 3):
            self.chat._home_round('claude', '收到回报')
        self.assertEqual(len(self.member.prompts), 3)
        self.assertEqual(len(brakes), 1)
        self.assertIn('停不下来', brakes[0]['text'])
        self.assertIn('没有动', brakes[0]['text'])
        self.assertEqual(self.commands(), [])
        self.assertIsNone(self.home.suspension('claude'))

    def test_receipts_are_delivered_with_their_batch_and_rescued_after_a_failed_write(self):
        self.home.wake_event('claude', 'addressed', {'message': 1}, 'CLAUDE_ONLY_RECEIPT', 'message', '1',
                             dispatch=False)
        # (11-10: given at her home waking only -- "家里就是家里，工作就是工作"; it used to ride a work round)
        self.member.answers.extend(['这次没拿到。', '这次拿到了。'])
        with patch.object(self.home, 'record_input', side_effect=OSError('disk full')):
            self.chat._home_round('claude', '看看家里')
        self.assertFalse(any('CLAUDE_ONLY_RECEIPT' in str(p) for p in self.member.prompts))  # not before it is written
        self.assertEqual(self.home.wake_events('claude')[0]['status'], 'pending')
        self.assertTrue([data for kind, data in self.events if kind == 'error'])
        # Her round is over (it frees her itself): the stuck batch is recovered, not left to block her.
        self.assertEqual(len(self.wakes), 1)
        text, batch = self.home.take_pending('claude', with_batch=True)
        self.assertIn('CLAUDE_ONLY_RECEIPT', text)
        self.home.record_input('claude', text, batch)
        self.assertEqual(self.home.wake_events('claude')[0]['status'], 'delivered')
        self.assertFalse(self.home.recover_wakes('claude'))  # delivered once, never said twice

    def test_counted_receipts_use_the_batch_so_the_ledger_is_acknowledged(self):
        self.home.wake_event('claude', 'addressed', {'message': 1}, 'CLAUDE_ONLY_RECEIPT', 'message', '1',
                             dispatch=False)
        self.member.answers.append('收到了。')
        self.chat._home_round('claude', '看看家里')  # (11-10: at her home waking, not in a work round)
        self.assertIn('CLAUDE_ONLY_RECEIPT', self.member.prompts[-1])
        self.assertEqual(self.home.wake_events('claude')[0]['status'], 'delivered')
        net = self.home.net('claude')
        sessions = [row[0] for row in net.db.execute('SELECT session FROM originals WHERE member=?',
                                                     (groupchat.chapters.HOME_INPUT,))]
        self.assertEqual(len(sessions), 1)
        self.assertTrue(sessions[0].startswith('home-wake:'))


if __name__ == '__main__':
    unittest.main()
