"""Doing something together at home (user 2026-11-14, the home route's twelfth piece; homegather.py).

Real Home/HomeRound code with a scene as the open page would send it; no model and no page, so this is not real-member
or window acceptance. Every database lives in the system temporary directory.
"""
import pathlib
import tempfile
import threading
import types
import unittest

from memorynet import homecall, homegather, homenet, web_yard

ACTIONS = ['挥手', '坐下', '牵手', '拥抱']


class YardApp(web_yard.YardApp):
    """The yard endpoints over the test's own Home (no server, no window), wired as yard_engine wires the real one."""
    def __init__(self, home):
        members = dict.fromkeys(('claude', 'gpt', 'codex', 'deepseek'))
        self._homenet, self.home_lock, self.yard_said = home, threading.RLock(), []
        self.chat = types.SimpleNamespace(work_members=members, companions={})
        home.on_told = self._yard_told

    def yard_engine(self):
        return self._homenet

    def yard_roster(self):
        return {'members': [{'member': m} for m in self.chat.work_members]}


def person(member, x, z, where='客厅'):
    return {'member': member, 'where': where, 'pose': '', 'walking': False, 'pos': [x, z]}


class TogetherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-together-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.woken, self.told = [], []
        self.home = homenet.Home(pathlib.Path(temp.name), wake=lambda m, r, g=0: self.woken.append((m, r)))
        self.addCleanup(self.home.close)
        self.home.on_told = self.told.append
        self.page = self.home.open_page()
        self.scene([person('claude', 0, 0), person('gpt', 1, 0), person('codex', 6, 0), person('deepseek', 2, 0, '院子里')])

    def scene(self, people):
        self.home.keep_scene(self.page, {'places': ['客厅'], 'rooms': [], 'people': people, 'user': None, 'things': []})

    def call(self, member):
        return homecall.HomeRound(self.home, member, ACTIONS, perceivers=lambda: homegather.hearers(self.home, member))

    def pending(self, member):
        return self.home.take_pending(member)

    def test_yard_hearing_crosses_place_names_but_not_walls(self):
        me = person('claude', 0, 6.3, '前门')
        me['audible'] = ['gpt', 'deepseek', 'codex', 'absent']
        self.scene([me, person('gpt', 0, 4.9, '前面空地'), person('deepseek', 0, 0),
                    person('codex', 0, -2.7, '前门'), person('behind', 0, 6, '前门')])
        self.assertEqual(homegather.hearers(self.home, 'claude'), {'gpt': '听清', 'deepseek': '听见'})
        me['audible'] = []
        self.scene([me, person('gpt', 0, 6, '前门')])
        self.assertEqual(homegather.hearers(self.home, 'claude'), {})

    def command(self, member):
        return self.home.ledger.execute("SELECT id,payload FROM commands WHERE member=? AND status='submitted' "
                                        'ORDER BY rowid DESC', (member,)).fetchone()

    def test_inviting_everyone_tells_each_and_wakes_her_by_her_own_list(self):
        self.call('gpt').run('home_plan', {'step': '读书', 'focus': True})  # focused: only user and world may wake her
        said = self.call('claude').run('home_invite', {'who': '大家', 'what': '拍照', 'where': '客厅'})
        self.assertIn('邀请发出去了', said)
        self.assertEqual(sorted(m for m, _ in self.woken), ['codex', 'deepseek'])  # gpt is focused: not woken
        self.assertIn('Claude邀请', self.pending('gpt'))  # ...but it waits for her next waking
        self.assertNotIn('claude', [m for m, _ in self.woken])
        refused = self.call('claude').run('home_invite', {'who': ['小明'], 'what': '喝茶'})
        self.assertTrue(refused.startswith('错误'), refused)
        self.assertTrue(self.call('claude').run('home_invite', {'who': ['gpt']}).startswith('错误'))  # what is needed

    def test_each_one_decides_and_the_inviter_is_told_as_it_is(self):
        self.call('claude').run('home_invite', {'who': ['gpt', 'codex'], 'what': '喝茶'})
        self.woken.clear()
        gpt = self.call('gpt')
        said = gpt.run('home_answer', {'to': 'claude', 'answer': '来'})
        self.assertIn('回了Claude：来', said)
        self.assertTrue(gpt.suspended)  # her body goes: the round ends as any home_do does
        command, payload = self.command('gpt')
        self.assertIn('"go": "claude"', payload)  # no place given: to the inviter's side
        self.assertIn(('claude', 'GPT回了你的邀请（喝茶）：来。GPT来；Codex还没回。'), self.woken)
        codex = self.call('codex')
        self.assertEqual(codex.run('home_answer', {'to': 'claude', 'answer': '晚点来'}), '回了Claude：晚点来。')
        self.assertFalse(codex.suspended)
        self.assertTrue(self.call('codex').run('home_answer', {'to': 'claude', 'answer': '走开'}).startswith('错误'))
        self.home.command_result(self.page, command, 'arrived')
        self.assertIn('GPT到了（喝茶）。GPT到了；Codex晚点来。都回过话了。', self.pending('claude'))
        self.assertIn('回了Claude：走开了', self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '走开'})
                      .replace('走开。', '走开了'))
        self.assertTrue(self.call('gpt').run('home_answer', {'to': 'codex', 'answer': '来'}).startswith('错误'))

    def test_a_walk_that_does_not_get_there_is_told_too(self):
        self.call('claude').run('home_invite', {'who': ['gpt'], 'what': '拍照', 'where': '客厅'})
        self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '来'})
        command, payload = self.command('gpt')
        self.assertIn('"go": "客厅"', payload)
        self.home.command_result(self.page, command, 'failed', '路被挡住了，没走到。')
        self.assertIn('GPT答应了来（拍照），但没走到：路被挡住了', self.pending('claude'))

    def test_the_users_invitation_is_answered_in_the_yard(self):
        invited, missing = homegather.invite(self.home, 'user', ['claude', 'gpt'], '大家过来拍照了')
        self.assertEqual((invited, missing), (['claude', 'gpt'], []))
        self.assertEqual(sorted(m for m, _ in self.woken), ['claude', 'gpt'])
        self.call('claude').run('home_answer', {'to': 'user', 'answer': '不来'})
        self.assertEqual(self.told, ['Claude回了你的邀请（大家过来拍照了）：不来。Claude不来；GPT还没回。'])
        self.assertIsNone(self.command('claude'))  # not coming: her body stays

    def test_two_together_she_goes_first_and_the_other_decides(self):
        refused = self.call('claude').run('home_do', {'steps': [{'act': '牵手'}]})
        self.assertTrue(refused.startswith('错误') and '两个人' in refused, refused)
        self.assertTrue(self.call('claude').run('home_do', {'steps': [{'act': '牵手', 'target': 'user'}]}).startswith('错误'))
        self.call('claude').run('home_do', {'steps': [{'act': '牵手', 'target': 'gpt'}]})
        self.assertNotIn('gpt', [m for m, _ in self.woken])  # not asked until she stands there
        self.assertTrue(self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '接'}).startswith('错误'))
        command, _ = self.command('claude')
        self.home.command_result(self.page, command, 'done', '走到了GPT跟前，等她自己决定接不接。')
        self.assertIn('Claude走到你跟前，想牵你的手', self.pending('gpt'))
        self.assertIn('gpt', [m for m, _ in self.woken])
        self.woken.clear()
        self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '接'})
        answer, payload = self.command('gpt')
        self.assertIn('"act": "接"', payload)
        self.home.command_result(self.page, answer, 'done', '接了，两个人在一起了。')
        # (ready to wake her: it rides with her waking already on its way, one at a time -- dispatch_wakes)
        self.assertEqual(self.home.ledger.execute("SELECT auto_ready FROM wake_events WHERE member_id='claude' "
                                                  "AND route_id='together'").fetchall(), [(1,)])
        self.assertIn('GPT接了', self.pending('claude'))

    def test_she_may_say_no(self):
        self.call('claude').run('home_do', {'steps': [{'act': '拥抱', 'target': 'gpt'}]})
        self.home.command_result(self.page, self.command('claude')[0], 'done')
        self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '不接'})
        self.home.command_result(self.page, self.command('gpt')[0], 'done', '摇了摇头，没接。')
        self.assertIn('GPT没接（你想抱抱她），摇了摇头。', self.pending('claude'))

    def test_said_near_is_heard_and_to_everyone_wakes_who_hears_the_words(self):
        self.call('claude').run('home_say', {'text': '看镜头'})
        self.assertIn('Claude说：看镜头', self.pending('gpt'))  # 1 m: the words
        self.assertIn('Claude在说话，听不清', self.pending('codex'))  # 6 m: a voice
        self.assertEqual(self.pending('deepseek'), '')  # elsewhere: nothing
        self.assertEqual(self.woken, [])  # said to no one: nobody woken
        self.call('claude').run('home_say', {'text': '一起笑一个', 'to': '大家'})
        self.assertEqual([m for m, _ in self.woken], ['gpt'])

    def test_answering_while_her_body_is_under_way_links_once_it_starts(self):
        self.call('claude').run('home_invite', {'who': ['gpt'], 'what': '喝茶'})
        self.call('gpt').run('home_do', {'steps': [{'go': '客厅'}]})
        old, _ = self.command('gpt')
        changed = homecall.HomeRound(self.home, 'gpt', ACTIONS, replace=True)
        self.assertIn('先停下手上那件', changed.run('home_answer', {'to': 'claude', 'answer': '来'}))
        for stop in self.home.poll_cancellations(self.page):
            self.home.confirm_cancel(self.page, stop)
        new, payload = self.command('gpt')
        self.assertNotEqual(new, old)
        self.home.command_result(self.page, new, 'arrived')
        self.assertIn('GPT到了（喝茶）', self.pending('claude'))

    def test_saying_no_on_the_way_stops_the_walk_and_no_arrival_is_told(self):
        # (Codex's review 11-14: the old walk went on, and "到了" was told beside "不来")
        self.call('claude').run('home_invite', {'who': ['gpt'], 'what': '喝茶'})
        self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '来'})
        walk, _ = self.command('gpt')
        said = self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '不来'})
        self.assertIn('走过去的路停下了', said)
        self.assertEqual(self.home.poll_cancellations(self.page), [walk])
        self.pending('claude')
        self.home.command_result(self.page, walk, 'arrived')  # (the page got there before it heard the stop)
        self.assertNotIn('到了', self.pending('claude'))
        self.assertEqual(homegather.where_all(self.home, homegather._latest(self.home, 'claude', 'gpt')['id']),
                         'GPT不来。都回过话了。')

    def test_saying_no_while_the_walk_waits_for_the_old_body_drops_it(self):
        self.call('claude').run('home_invite', {'who': ['gpt'], 'what': '喝茶'})
        self.call('gpt').run('home_do', {'steps': [{'go': '院子里'}]})
        homecall.HomeRound(self.home, 'gpt', ACTIONS, replace=True).run('home_answer', {'to': 'claude', 'answer': '来'})
        self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '不来'})
        for stop in self.home.poll_cancellations(self.page):
            self.home.confirm_cancel(self.page, stop)
        self.assertIsNone(self.command('gpt'))  # the queued walk there never starts

    def test_leaving_somewhere_else_is_not_told_as_arriving(self):
        # (Codex's review 11-14: "GPT到了（喝茶）。GPT走开了")
        self.call('claude').run('home_invite', {'who': ['gpt'], 'what': '喝茶'})
        self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '来'})
        self.home.command_result(self.page, self.command('gpt')[0], 'arrived')
        self.pending('claude')
        self.call('gpt').run('home_answer', {'to': 'claude', 'answer': '走开', 'go': '院子里'})
        self.assertIn('GPT回了你的邀请（喝茶）：走开。GPT走开了', self.pending('claude'))
        away, payload = self.command('gpt')
        self.assertIn('"go": "院子里"', payload)
        self.home.command_result(self.page, away, 'arrived')
        self.assertNotIn('到了', self.pending('claude'))

    def test_the_users_invitation_from_the_yard_and_the_answers_back_there(self):
        app = YardApp(self.home)
        self.assertRaises(ValueError, app.yard_happened, {'kind': 'invite', 'text': '', 'members': ['claude']})
        self.assertRaises(ValueError, app.yard_happened, {'kind': 'invite', 'text': '来', 'members': ['小明']})
        sent = app.yard_happened({'kind': 'invite', 'text': '大家过来拍照了', 'members': ['claude', 'codex']})
        self.assertEqual(sent['invited'], ['claude', 'codex'])
        self.assertEqual(sorted(m for m, _ in self.woken), ['claude', 'codex'])  # gpt was not ticked
        self.assertIn('用户邀请Claude、Codex一起：大家过来拍照了', self.pending('claude'))
        self.call('codex').run('home_answer', {'to': 'user', 'answer': '晚点来'})
        told = app.yard_command('poll', {'page': self.page})['told']
        self.assertEqual(told, ['Codex回了你的邀请（大家过来拍照了）：晚点来。Claude还没回；Codex晚点来。'])
        self.assertEqual(app.yard_command('poll', {'page': self.page})['told'], [])  # each told once

    def test_the_tools_are_in_the_instruction(self):
        text = homecall.instruction()
        self.assertIn('home_invite', text)
        self.assertIn('home_answer', text)
        self.assertNotIn('牵手', text)  # (the action names are never listed, user 11-09)


if __name__ == '__main__':
    unittest.main()
