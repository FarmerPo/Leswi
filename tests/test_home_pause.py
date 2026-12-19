"""The home has time only while it is open (user 2026-11-10): closing it is a pause -- nobody is woken, nothing goes on
by itself, the closed time is not lived at home; opened again, each one is told (at her next waking) what she had not
finished and how long ago she was last at home. Minimized or covered it is open. Fake members, temp folders only."""
import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

from memorynet import homenet, web
from tests import test_home_brake_acceptance as brake


class HomePauseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-pause-')
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        self.woken, self.notices = [], []
        self.home = self.open_home()
        self.addCleanup(lambda: self.home.close())
        self.page = self.home.open_page()

    def open_home(self):
        home = homenet.Home(self.folder, wake=lambda *args: self.woken.append(args))
        home.on_brake = self.notices.append
        return home

    def restart(self):
        self.home.close()
        self.home = self.open_home()

    def pending(self, member):
        with self.home.net(member).lock:
            return [r[0] for r in self.home.net(member).db.execute('SELECT text FROM home_pending ORDER BY id')]

    def status(self, command):
        return self.home.ledger.execute('SELECT status FROM commands WHERE id=?', (command,)).fetchone()[0]

    def test_closing_the_home_settles_her_walk_without_waking_and_tells_her_later(self):
        plan = self.home.submit_sequence('claude', [{'go': '书房'}, {'act': '坐下'}], '去书房坐下', '看书')
        command = plan['command']['id']
        self.home.keep_bodies(self.page, [{'member': 'claude', 'pos': [3, 4], 'yaw': 1.5}])
        self.home.close_page(self.page, destroyed=True)
        self.assertEqual(self.status(command), 'interrupted')
        self.assertEqual((self.woken, self.notices, self.home.wake_events('claude')), ([], [], []))
        note, = self.pending('claude')
        self.assertIn('走到书房', note)
        self.assertIn('家关上了', note)
        self.assertIn('剩余未执行：做动作坐下', note)
        self.assertEqual(self.home.suspension('claude')['status'], 'triggered')
        self.assertFalse(self.home.command_result(self.page, command, 'arrived')['accepted'])  # a late answer moves nothing
        # opened again she starts from nothing running: her next choice is not held up by the old walk
        self.page = self.home.open_page()
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.assertEqual(self.home.submit('claude', {'act': '挥手'})['status'], 'submitted')
        self.assertEqual(self.woken, [])

    def test_reopened_she_is_told_how_long_ago_and_the_closed_time_is_not_lived(self):
        start = time.time()
        self.home.keep_bodies(self.page, [{'member': 'claude', 'pos': [1, 2], 'yaw': 0}, {'member': 'gpt', 'pos': [5, 5], 'yaw': 0}])
        self.home.beat(start + 1)
        self.home.beat(start + 3)
        lived = self.home.home_clock()
        self.home.leave_home(at=start + 4)
        self.home._come_home(now=start + 4 + 2 * 86400)
        for member in ('claude', 'gpt'):
            note, = self.pending(member)
            self.assertIn('上次在家是2 天前', note)
            self.assertNotIn('意外', note)
        self.assertEqual(self.woken, [])
        self.home.beat(start + 4 + 2 * 86400 + 1)
        self.assertAlmostEqual(self.home.home_clock(), lived + 1, places=3)  # the two closed days are not in it

    def test_the_clock_leaves_out_a_sleeping_computer(self):
        start = self.home._setting('home_beat')
        before = self.home.home_clock()
        for at in (1, 2, 3):
            self.home.beat(start + at)
        self.assertEqual(self.home.home_clock() - before, 3)
        woke = start + 3 + homenet.BEAT_GAP + 50
        self.home.beat(woke)
        self.assertEqual(self.home.home_clock() - before, 3)
        self.home.beat(woke + 1)
        self.assertEqual(self.home.home_clock() - before, 4)

    def test_a_reload_closes_only_the_page_it_names(self):
        command = self.home.submit('gpt', {'go': '树下'})['id']
        self.home.open_page(previous_page='some-other-page', destroyed=True)
        self.assertEqual(self.status(command), 'result_unknown')  # (the same window reconnecting: as before)
        self.page = self.home.page
        other = self.home.submit('claude', {'go': '门口'})['id']
        self.home.open_page(previous_page=self.page, destroyed=True)  # its goodbye was lost: still a closing
        self.assertEqual(self.status(other), 'interrupted')
        self.assertEqual(self.home.wake_events('claude'), [])
        self.assertTrue(any('家关上了' in t for t in self.pending('claude')))

    def test_a_home_left_open_when_leswi_ended_is_told_as_lost_without_claiming_how_far(self):
        command = self.home.submit('deepseek', {'go': '石阶'})['id']
        self.home.keep_bodies(self.page, [{'member': 'deepseek', 'pos': [0, 0], 'yaw': 0}])
        self.restart()
        self.home.ledger.execute("UPDATE home_settings SET value=value-600 WHERE key='home_beat'")
        self.page = self.home.open_page()
        self.assertEqual(self.status(command), 'result_unknown')
        self.assertEqual((self.woken, self.home.wake_events('deepseek')), ([], []))
        lost, back = self.pending('deepseek')
        self.assertIn('做到哪一步不知道', lost)
        self.assertIn('上次家是意外关掉的', back)
        self.assertEqual(self.home.submit('deepseek', {'act': '挥手'})['status'], 'submitted')  # not held up by it

    def test_a_page_silent_past_the_wait_is_a_lost_home_not_a_waking(self):
        command = self.home.submit('claude', {'go': '树下'})['id']
        self.home.expire_commands(now=self.home.page_seen + self.home.command_timeout + 1)
        self.assertEqual(self.status(command), 'result_unknown')
        self.assertIsNone(self.home.page)
        self.assertEqual((self.woken, self.notices, self.home.wake_events('claude')), ([], [], []))
        self.assertIn('做到哪一步不知道', self.pending('claude')[0])

    def test_a_poll_after_the_computer_slept_is_not_taken_for_a_lost_page(self):
        command = self.home.submit('claude', {'go': '树下'})['id']
        self.home.page_seen -= self.home.command_timeout + 100  # nothing polled while the computer slept
        self.home.poll_commands(self.page)  # the page answers first thing on waking
        self.assertEqual(self.status(command), 'submitted')
        self.home.page_seen -= self.home.command_timeout + 100
        self.home.slept()  # Leswi's own watch noticed the sleep first
        self.home.expire_commands()
        self.assertEqual(self.status(command), 'submitted')

    def test_a_round_begun_before_the_home_closed_moves_nobody_after_it_opens_again(self):
        with self.home.command_round(gen=1):
            self.home.close_page(self.page, destroyed=True)
            self.page = self.home.open_page()
            with self.assertRaisesRegex(ValueError, '家关过一次'):
                self.home.submit('gpt', {'go': '门口'})
        self.assertEqual(self.home.poll_commands(self.page), [])
        with self.home.command_round(gen=1):  # a round of the home as it is now
            self.assertEqual(self.home.submit('gpt', {'go': '门口'})['status'], 'submitted')

    def test_a_round_begun_before_the_home_closed_cannot_wait_or_cancel_either(self):
        # (11-10, Codex's review: only walking was refused; an old round still changed what she waits for)
        current = self.home.wait('claude', '现在的打算', '读书', at=time.time() + 600)
        with self.home.command_round(gen=1):
            self.home.close_page(self.page, destroyed=True)
            self.page = self.home.open_page()
            for change in (lambda: self.home.wait('claude', '旧轮次', '吃饭', at=time.time() + 900),
                           lambda: self.home.wait('claude', '旧轮次', '吃饭', event='饭好了'),
                           lambda: self.home.cancel('claude'),
                           lambda: self.home.submit_sequence('claude', [{'go': '门口'}])):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, '家关过一次'):
                    change()
        plan = self.home.suspension('claude')
        self.assertEqual((plan['plan_id'], plan['status']), (current['plan_id'], 'pending'))

    def test_closing_is_told_as_a_pause_not_an_interruption(self):
        self.home.submit_sequence('gpt', [{'act': '挥手'}, {'go': '门口'}])
        self.home.close_page(self.page, destroyed=True)
        note, = self.pending('gpt')
        self.assertIn('家关上了，暂停在这里', note)
        self.assertNotIn('被打断', note)

    def test_where_each_one_stands_is_kept_across_a_restart_and_bad_entries_skipped(self):
        self.home.keep_bodies(self.page, [{'member': 'claude', 'pos': [1.234, -2], 'yaw': 0.5, 'stay': True},
                                          {'member': 'gpt', 'pos': ['x', 0], 'yaw': 0}, {'pos': [0, 0]}, 'bad',
                                          {'member': 'deepseek', 'pos': [float('nan'), 0], 'yaw': 0}])
        self.home.keep_bodies('not-this-page', [{'member': 'codex', 'pos': [0, 0], 'yaw': 0}])
        self.home.keep_bodies(self.page, 'not a list')
        self.restart()
        self.assertEqual(self.home.bodies(), [{'pos': [1.23, -2.0], 'yaw': 0.5, 'stay': True, 'member': 'claude'}])

    def test_the_bed_she_lies_on_is_kept_by_name(self):
        # (11-16, GPT's review: opened again she lies on that same bed, so its name goes with her place)
        self.home.keep_bodies(self.page, [{'member': 'gpt', 'pos': [1, 2], 'yaw': 0, 'pose': '躺下', 'bed': 'room-2-bed#1'}])
        self.restart()
        self.assertEqual(self.home.bodies(), [{'pos': [1.0, 2.0], 'yaw': 0.0, 'stay': False, 'pose': '躺下', 'bed': 'room-2-bed#1', 'member': 'gpt'}])

    def test_leave_twice_settles_once(self):
        self.home.submit('claude', {'act': '挥手'})
        self.assertEqual(self.home.leave_home(), ['claude'])
        self.assertEqual(self.home.leave_home(), [])  # Leswi closing after the window already said so
        self.assertEqual(len(self.pending('claude')), 1)

    def test_timeout_setting_persists_and_old_work_is_never_run_again_after_a_restart(self):
        # (kept from test_homecall's retired test_setting_is_validated_persistent_and_used_for_new_deadlines)
        self.home.command_timeout = 37
        self.home.submit('gpt', {'go': '树下'})
        at, deadline = self.home.ledger.execute('SELECT at,deadline FROM commands').fetchone()
        self.assertEqual(deadline - at, 37)
        self.restart()
        self.assertEqual(self.home.command_timeout, 37)
        self.page = self.home.open_page()
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.assertEqual(self.woken, [])


class HomeOverHttpTests(unittest.TestCase):
    setUp = brake.EngineBrakeAcceptanceTests.setUp
    close_engines = brake.EngineBrakeAcceptanceTests.close_engines
    request = brake.EngineBrakeAcceptanceTests.request

    def test_poll_keeps_bodies_and_the_next_session_hands_them_back(self):
        status, _ = self.request('poll', {'page': self.page, 'bodies': [{'member': 'claude', 'pos': [2, 3], 'yaw': 1, 'stay': True}]})
        self.assertEqual(status, 200)
        command = self.home.submit('claude', {'go': '树下'})
        status, _ = self.request('disconnect', {'page': self.page, 'destroyed': True})
        self.assertEqual(status, 200)
        self.assertEqual(self.home.ledger.execute('SELECT status FROM commands WHERE id=?', (command['id'],)).fetchone()[0], 'interrupted')
        self.assertFalse([kind for kind, _ in self.events if kind == 'home_brake'])  # closing is not a fault to report
        status, session = self.request('session', {})
        self.assertEqual(session['bodies'], [{'pos': [2.0, 3.0], 'yaw': 1.0, 'stay': True, 'member': 'claude'}])
        self.assertEqual(self.chat.home_queues['claude'].qsize(), 0)

    def test_results_sent_with_the_goodbye_are_kept_without_waking_and_start_no_next_step(self):
        # (11-10, Codex's review: an arrival sent as the window closed queued a waking, and could start the next step)
        plan = self.home.submit_sequence('claude', [{'go': '树下'}, {'act': '坐下'}], '去树下坐', '看天')
        status, _ = self.request('disconnect', {'page': self.page, 'destroyed': True,
                                                'results': [{'id': plan['command']['id'], 'status': 'arrived'}]})
        self.assertEqual(status, 200)
        rows = self.home.ledger.execute('SELECT status FROM commands WHERE member=?', ('claude',)).fetchall()
        self.assertEqual(rows, [('arrived',)])  # the sit was never started
        self.assertEqual(self.home.wake_events('claude'), [])
        self.assertEqual(self.chat.home_queues['claude'].qsize(), 0)
        self.assertFalse([kind for kind, _ in self.events if kind == 'home_brake'])
        with self.home.net('claude').lock:
            note, = [r[0] for r in self.home.net('claude').db.execute('SELECT text FROM home_pending')]
        self.assertIn('已到达', note)
        self.assertIn('剩余未执行：做动作坐下', note)

    def test_the_goodbye_carries_where_each_one_stands_and_her_pose(self):
        # (11-10, Codex's review: reopened, she stood where the last poll had her, not where the window closed)
        self.request('poll', {'page': self.page, 'bodies': [{'member': 'claude', 'pos': [2, 3], 'yaw': 1}]})
        status, _ = self.request('disconnect', {'page': self.page, 'destroyed': True, 'bodies': [
            {'member': 'claude', 'pos': [6, -1], 'yaw': 2, 'stay': True, 'pose': '坐下', 'hands': '看书'}]})
        self.assertEqual(status, 200)
        status, session = self.request('session', {})
        self.assertEqual(session['bodies'], [{'pos': [6.0, -1.0], 'yaw': 2.0, 'stay': True, 'pose': '坐下', 'hands': '看书',
                                              'member': 'claude'}])

    def test_a_chat_reply_begun_before_the_home_closed_moves_nobody(self):
        # (11-10, Codex's review: a chat round noted no stay, so its reply walked her after the home was reopened)
        def close_and_reopen_then_walk(prompt):
            self.request('disconnect', {'page': self.page, 'destroyed': True})
            self.page = self.request('session', {})[1]['page']
            return brake.tool('home_do', steps=[{'go': '树下'}])
        self.member.answers.extend([close_and_reopen_then_walk, '好。'])
        self.chat.converse('claude', '去树下吧')
        # (11-10, "家里就是家里，工作就是工作": a home call in a work reply is not run at all -- not asked about either)
        self.assertEqual(len(self.member.prompts), 1)
        self.assertEqual(self.home.ledger.execute("SELECT count(*) FROM commands WHERE member='claude'").fetchone()[0], 0)
        self.assertEqual(self.request('poll', {'page': self.page})[1]['commands'], [])

    def test_the_home_windows_requests_neither_keep_leswi_open_nor_stand_in_for_the_chat(self):
        self.app.last_seen = 0
        self.assertEqual(self.request('poll', {'page': self.page})[0], 200)
        self.assertEqual(self.app.last_seen, 0)
        self.assertTrue(web.home_request('/api/yard/poll') and web.home_request('/api/home'))
        self.assertFalse(web.home_request('/api/do/ping'))


class HomeWindowTests(unittest.TestCase):
    def app(self):
        class Server:
            server_port = 4321
        app = web.WebApp.__new__(web.WebApp)
        app.server, app.token, app.home_launched, app.launched = Server(), 'tok', -web.HOME_OPENING, []
        app.launch = app.launched.append
        app.yard_roster = lambda: {'members': [{'member': 'claude', 'name': 'Claude', 'body': 'b.vrm'}]}
        return app

    def test_one_home_window_asked_again_comes_to_the_front(self):
        app = self.app()
        with patch.object(web, 'focus_window', return_value=False) as focus:
            self.assertTrue(app.open_home()['opened'])
            self.assertTrue(app.open_home()['opening'])  # clicked again before its window is up: not a second one
        focus.assert_called_with(web.HOME_TITLE)
        url, = app.launched
        self.assertTrue(url.startswith('http://127.0.0.1:4321/yard/dyn.html?t=tok&home=1&roster='))
        self.assertIn('Claude', __import__('urllib.parse').parse.unquote(url))
        with patch.object(web, 'focus_window', return_value=True):
            self.assertTrue(app.open_home()['focused'])
        self.assertEqual(len(app.launched), 1)
        app.home_launched -= web.HOME_OPENING
        with patch.object(web, 'focus_window', return_value=False):
            self.assertTrue(app.open_home()['opened'])  # closed since: opened again
        self.assertEqual(len(app.launched), 2)

    def test_the_title_the_window_is_found_by_is_the_one_the_page_sets(self):
        page = (pathlib.Path(web.__file__).parent / 'webui' / 'yard' / 'dyn.html').read_text(encoding='utf-8')
        self.assertIn(f"document.title = '{web.HOME_TITLE}'", page)
        self.assertFalse(web.HOME_TITLE.startswith('Leswi'))  # (focus_window() for the chat must not pick the home)

    def test_the_chat_no_longer_lays_the_home_over_itself(self):
        root = pathlib.Path(web.__file__).parent / 'webui'
        app, index = (root / 'app.js').read_text(encoding='utf-8'), (root / 'index.html').read_text(encoding='utf-8')
        self.assertIn("act('home_window')", app)
        for gone in ('homeView', 'closeHome', '__yardSleep', 'inert = true'):
            self.assertNotIn(gone, app + index)


class YardTimeTests(unittest.TestCase):
    """dyn.html moves the bodies by real time, apart from drawing; checked in a real window by hand (see the report)."""
    def test_bodies_move_by_real_time_and_a_timer_moves_them_when_no_frame_comes(self):
        page = (pathlib.Path(web.__file__).parent / 'webui' / 'yard' / 'dyn.html').read_text(encoding='utf-8')
        loop = page[page.index('function frame()'):page.index('// buttons:')]
        self.assertIn('advance();', loop)
        self.assertNotIn('1 / 60; t +=', loop)  # (the old fixed step per frame)
        self.assertIn("if (!window.__pause && !frameRunning && performance.now() - frameEndedAt > 100 && performance.now() - simAt > 100) advance(false);", page)
        self.assertIn('finally { frameRunning = false; frameEndedAt = performance.now(); }', loop)
        self.assertNotIn('visibilitychange', page)  # hidden is not paused


if __name__ == '__main__':
    unittest.main()
