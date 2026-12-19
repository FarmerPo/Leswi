"""What the user does to her at home wakes her (user 2026-11-14, the home route's fifth piece).

Locked here:
  - each touch (摸头、摸脸、牵手、抱起、从后面搂住), a knock and a stare she sees wakes her, once;
  - several one after another: the first wakes her, the rest wait for that round and then come as one waking, one line,
    in order, with how it was left ("抱起，又放下");
  - letting go only joins the line, and coming up to her (she turns round) is only kept;
  - a stare from where she cannot see, or anything she did not perceive, wakes nobody and tells her nothing;
  - a touch wakes her even focused; a knock or a stare, focused and not to be woken by the user, waits with the rest;
  - woken and answered, what she had pending is still there;
  - held, she has her own way down ("下来") among her actions;
  - opening the home wakes each one in it once, and a reconnect or a reload wakes nobody more -- nor loses that waking
    when it comes before the first poll.

Real Home/YardApp.yard_happened/GroupChat home rounds; the member's answers are scripted, so this is not a real-model or
real-window check. Every database lives in the system temporary directory.
"""
import threading
import time
import types
import unittest
from unittest.mock import patch

from memorynet import homenet, homeuser, web_yard
from tests.test_home_do_and_wait import tool
from tests.test_home_one_call import Base


class App(web_yard.YardApp):
    """The yard endpoints over the test's own Home and chat (no server, no window)."""
    def __init__(self, home, chat):
        self._homenet, self.chat, self.view, self.home_lock, self.yard_said = home, chat, chat, threading.RLock(), []

    def yard_engine(self):
        return self._homenet

    def yard_roster(self):
        return {'members': [{'member': m} for m in self.chat.work_members]}


class UserWakeTests(Base):
    def setUp(self):
        super().setUp()
        self.app = App(self.home, self.chat)

    def tell(self, kind, what=None, saw=True, **more):
        view = {'saw': saw, 'felt': kind in ('touched', 'released'), 'heard': kind == 'knock', 'who': 'user' if saw else None}
        body = {'kind': kind, 'target': 'claude', 'perceivers': {'claude': view}, **more}
        if what:
            body['what'] = what
        return self.app.yard_happened(body)

    def run_next(self, answer='嗯。'):
        item, = self.queued()
        self.member.answers.append(answer)
        self.chat._home_round(item['home'], item['reason'], item['gen'], item['epoch'], item.get('stay'),
                              queued=item['queued'])
        return self.member.prompts[-1]

    def test_each_touch_a_knock_and_a_stare_wake_her_once(self):
        for kind, what, said in [('touched', 'head', '摸了摸我的头'), ('touched', 'face', '摸了摸我的脸'),
                                 ('touched', 'hand', '牵起了我的手'), ('touched', 'carry', '把我抱了起来'),
                                 ('touched', 'back', '从后面搂住了我'), ('knock', None, '敲了敲我的房门'),
                                 ('stared', None, '在近处看了我一会儿')]:
            with self.subTest(kind=kind, what=what):
                self.assertTrue(self.tell(kind, what)['woken'])
                prompt = self.run_next()
                self.assertIn('用户' + said, prompt)
                self.assertIn('叫醒你的是：用户来找你', prompt)
                self.assertEqual(self.queued(), [])  # once: nothing more is waiting to wake her

    def test_a_touch_unseen_is_felt_without_knowing_who(self):
        self.tell('touched', 'back', saw=False)
        prompt = self.run_next()
        self.assertIn('有人从后面搂住了我', prompt)
        self.assertNotIn('用户从后面', prompt)
        self.assertIn('叫醒你的是：有人来找你', prompt)

    def test_what_follows_waits_for_her_round_and_comes_as_one_line_in_order(self):
        self.tell('touched', 'carry')
        self.tell('touched', 'head')  # before her waking was taken up: it joins the first one
        self.assertEqual(len(self.chat.home_queues['claude'].queue), 1)

        def meanwhile(prompt):  # while she is answering, the user goes on
            self.tell('released', 'carry')
            self.tell('touched', 'hand')
            self.tell('touched', 'face')
            return '嗯。'
        first = self.run_next(meanwhile)
        self.assertIn('用户把我抱了起来，又摸了摸我的头（最后：还被抱着，想下来可以做动作“下来”）', first)
        second = self.run_next()  # one waking for all three, after the first round
        self.assertIn('用户把我放了下来，又牵起了我的手，又摸了摸我的脸（最后：还牵着手）', second)
        self.assertEqual(second.count('牵起了我的手'), 1)
        self.assertEqual(self.queued(), [])
        self.assertEqual(len(self.member.prompts), 2)

    def test_letting_go_alone_and_coming_up_to_her_wake_nobody_but_are_told_next_time(self):
        self.assertFalse(self.tell('released', 'carry')['woken'])
        self.app.yard_happened({'kind': 'approached', 'target': 'claude',
                                'perceivers': {'claude': {'saw': True, 'who': 'user'}}})
        self.assertEqual(self.queued(), [])
        told = self.home.take_pending('claude')
        self.assertIn('感觉到：用户把Claude放了下来\n', told)
        self.assertIn('用户走到Claude跟前，Claude转了过来', told)

    def test_a_stare_she_cannot_see_or_anything_she_did_not_perceive_wakes_nobody(self):
        self.assertFalse(self.tell('stared', saw=False)['woken'])
        self.assertFalse(self.app.yard_happened({'kind': 'knock', 'target': 'claude', 'perceivers': {}})['woken'])
        self.assertEqual(self.queued(), [])
        self.assertNotIn('看了', self.home.take_pending('claude'))

    def test_a_touch_right_after_a_stare_joins_its_line(self):
        self.tell('stared')
        self.tell('touched', 'head')
        self.assertIn('用户在近处看了我一会儿，又摸了摸我的头', self.run_next())
        self.assertEqual(self.queued(), [])

    def test_unknown_things_are_refused(self):
        for body in [{'kind': 'touched', 'what': 'kiss', 'target': 'claude'}, {'kind': 'touched', 'target': 'claude'},
                     {'kind': 'released', 'what': 'head', 'target': 'claude'},
                     {'kind': 'touched', 'what': ['head'], 'target': 'claude'}]:
            with self.assertRaises(ValueError):
                self.app.yard_happened(body)
        with self.assertRaises(KeyError):
            self.app.yard_happened({'kind': 'stared', 'target': 'nobody'})

    def test_focused_away_from_the_user_a_knock_or_stare_waits_with_the_rest(self):
        self.home.plan('claude', '想事情', focus=['gpt'])
        self.assertFalse(self.tell('knock')['woken'])
        self.assertFalse(self.tell('stared')['woken'])
        self.assertEqual(self.queued(), [])
        self.home.wake_event('claude', 'addressed', {'message': 1}, 'GPT找你', 'message', '1')
        prompt = self.run_next()
        self.assertIn('用户敲了敲我的房门，又在近处看了我一会儿', prompt)

    def test_a_touch_wakes_her_even_focused_away_from_the_user(self):
        self.home.plan('claude', '想事情', focus=['gpt'])  # (user 11-14: touched, she is woken however focused)
        self.assertTrue(self.tell('touched', 'head')['woken'])
        self.assertIn('用户摸了摸我的头', self.run_next())
        self.assertEqual(self.queued(), [])

    def test_woken_and_answered_her_pending_wait_and_plan_are_still_there(self):
        at = time.time() + 300
        self.home.wait('claude', '躺一会儿', '起来看书', at=at)
        before = self.home.suspension('claude')
        self.tell('touched', 'face')
        self.run_next(tool('home_say', text='嗯？', to='user'))
        after = self.home.suspension('claude')
        self.assertEqual((after['plan_id'], after['status'], after['wake_condition']),
                         (before['plan_id'], 'pending', before['wake_condition']))
        self.assertIn('躺一会儿', self.home.plan('claude'))
        self.assertEqual(self.home.due(now=at + 1), ['claude'])  # and it still rings when its time comes

    def test_held_she_can_get_down_herself(self):
        view = types.SimpleNamespace(members={}, sibling=None, home_wake=None)
        app = web_yard.YardApp()
        app.view, app.chat, app.home_lock, app._homenet = view, types.SimpleNamespace(
            spaces=None, models=None, _online_writer=None, label=str), threading.RLock(), self.home
        app.hub = types.SimpleNamespace(put=lambda *a: None)
        app.yard_root = web_yard.STATIC
        app.yard_engine()
        self.assertIn(homeuser.GET_DOWN, view.home_actions)
        self.assertEqual(view.home_actions.count(homeuser.GET_DOWN), 1)
        self.assertIn('挥手', view.home_actions)


class OpenHomeWakesEachOnceTests(unittest.TestCase):
    MEMBERS = ['claude', 'gpt', 'deepseek', 'codex']

    def setUp(self):
        import pathlib
        import tempfile
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-open-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.wakes = []
        self.home = homenet.Home(pathlib.Path(temp.name) / 'home', wake=lambda m, reason, gen=0: self.wakes.append((m, reason)))
        self.addCleanup(self.home.close)

    def deliver(self):
        for member in self.MEMBERS:  # each one's waking taken up, as her round does
            text, batch = self.home.take_pending(member, with_batch=True)
            if batch:
                self.home.record_input(member, text, batch)

    def test_opening_wakes_each_once_and_a_reconnect_or_reload_wakes_nobody(self):
        page = self.home.open_page(arriving=self.MEMBERS)
        self.assertEqual(self.wakes, [])  # not before the yard has said where everyone is
        homeuser.welcome(self.home, page)
        self.assertEqual(sorted(m for m, _ in self.wakes), sorted(self.MEMBERS))
        self.assertTrue(all(reason == homeuser.HOME_AGAIN for _, reason in self.wakes))
        homeuser.welcome(self.home, page)
        self.assertEqual(len(self.wakes), 4)
        self.deliver()
        again = self.home.open_page(arriving=self.MEMBERS)  # the same window reconnecting
        homeuser.welcome(self.home, again)
        reload = self.home.open_page(again, destroyed=True, arriving=self.MEMBERS)  # reloaded
        homeuser.welcome(self.home, reload)
        self.assertEqual(len(self.wakes), 4)

    def test_a_reconnect_before_the_first_poll_keeps_the_coming_home_and_wakes_each_once(self):
        page = self.home.open_page(arriving=self.MEMBERS)
        again = self.home.open_page(arriving=self.MEMBERS)  # reconnected before the yard said where everyone is
        homeuser.welcome(self.home, page)  # the lost page's poll: nobody
        self.assertEqual(self.wakes, [])
        reload = self.home.open_page(again, destroyed=True, arriving=self.MEMBERS)  # and reloaded, still no poll
        homeuser.welcome(self.home, reload)
        self.assertEqual(sorted(m for m, _ in self.wakes), sorted(self.MEMBERS))
        self.deliver()
        later = self.home.open_page(reload, arriving=self.MEMBERS)
        homeuser.welcome(self.home, later)
        homeuser.welcome(self.home, reload)
        self.assertEqual(len(self.wakes), 4)

    def test_closed_a_while_and_opened_again_each_wakes_once_more(self):
        page = self.home.open_page(arriving=self.MEMBERS)
        homeuser.welcome(self.home, page)
        self.deliver()
        self.home.close_page(page, destroyed=True)
        with self.home.ledger:
            self.home._set('home_closed_at', time.time() - homenet.AWAY_TOLD - 5)
        page = self.home.open_page(arriving=self.MEMBERS)
        homeuser.welcome(self.home, page)
        self.assertEqual(sorted(m for m, _ in self.wakes[4:]), sorted(self.MEMBERS))

    def test_over_http_the_first_poll_wakes_everyone_in_the_yard(self):
        chat = types.SimpleNamespace(work_members=dict.fromkeys(self.MEMBERS), companions={}, space_id='')
        app = App(self.home, chat)
        page = app.yard_command('session', {})['page']
        self.assertEqual(self.wakes, [])
        app.yard_command('poll', {'page': page})
        app.yard_command('poll', {'page': page})
        self.assertEqual(sorted(m for m, _ in self.wakes), sorted(self.MEMBERS))


if __name__ == '__main__':
    unittest.main()
