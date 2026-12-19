"""At her desk (user 2026-11-15, 在桌前干活, first stage): called by the work group, what she was doing at home stops, her
body is at her desk, nothing at home wakes her while she works, and when that work is over she is woken at home once,
with one line in her home net. A closed home moves nobody: only the line.

Real Home and GroupChat code; no model is called, so this is not real-member or window acceptance. Every database lives
in the system temporary directory.
"""
import pathlib
import re
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import groupchat, homedesk, homefocus, homenet, homescene, homeuser, paths
from tests.test_caretaker import FakeModels
from tests.test_home_focus import Member

ACTIONS = ['挥手', '坐下']


def until(ok, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ok():
            return True
        time.sleep(0.02)
    return ok()


class DeskHomeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-desk-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.woken = []
        self.home = homenet.Home(pathlib.Path(temp.name), wake=lambda m, r, g=0: self.woken.append((m, r)))
        self.addCleanup(self.home.close)
        self.home.open_page()

    def pending(self, member='claude'):
        return [r[0] for r in self.home.net(member).db.execute('SELECT text FROM home_pending ORDER BY id')]

    def mine(self, member='claude'):
        net = self.home.net(member)
        return [net.care_original_text(r[0]) for r in net.db.execute("SELECT id FROM originals WHERE speaker='ai' ORDER BY id")]

    def test_a_wait_stops_half_way_and_is_told_and_nothing_new_is_taken(self):
        self.home.wait('claude', '躺一会儿', '起来看书', at=time.time() + 600)
        self.assertTrue(homedesk.go(self.home, 'claude'))
        self.assertFalse(homedesk.go(self.home, 'claude'))  # (a second work round: already there, nothing again)
        self.assertEqual(self.home.suspension('claude')['status'], 'cancelled')
        self.assertEqual(self.pending(), ['工作群叫你去桌前干活，家里等着的事停在了半路：躺一会儿。'])
        self.assertEqual(homedesk.listed(self.home)[0]['member'], 'claude')
        with self.assertRaisesRegex(ValueError, '桌前'):
            self.home.submit_sequence('claude', [{'go': '客厅'}])
        self.assertEqual(self.home.due(time.time() + 3600), [])  # her alarm does not ring while she works

    def test_a_body_under_way_is_asked_to_stop_and_its_ending_wakes_her_only_once_home(self):
        command = self.home.submit_sequence('claude', [{'go': '客厅'}], '去客厅')['command']['id']
        homedesk.go(self.home, 'claude')
        self.assertEqual(self.home.poll_cancellations(self.home.page), [command])
        self.home.confirm_cancel(self.home.page, command)
        homeuser.user_did(self.home, 'touched', 'claude', '摸了摸Claude的头', {'claude': '看见'})
        self.assertEqual(self.woken, [])  # neither the stop nor the user's touch wakes her at her desk
        self.assertEqual(self.pending(), [])  # (the stop itself tells it: no second line for it)
        line = homedesk.back(self.home, 'claude')
        self.assertRegex(line, r'^我在桌前干了一阵工作群的活（\d\d:\d\d到\d\d:\d\d）$')
        self.assertIn(line, self.mine())
        self.assertTrue(self.home.dispatch_wakes('claude'))  # home again: what came is there for her one waking
        self.assertEqual(len(self.woken), 1)
        told = self.home.take_pending('claude')
        self.assertIn('摸了摸', told)
        self.assertIn('被打断', told)

    def test_a_closed_home_moves_nothing_and_keeps_only_the_line(self):
        self.home.wait('claude', '躺一会儿', '起来看书', at=time.time() + 600)
        self.home.leave_home('closed')
        self.assertTrue(homedesk.go(self.home, 'claude'))
        self.assertFalse(self.home.desks['claude']['shown'])
        self.assertEqual(self.home.suspension('claude')['status'], 'pending')  # (kept for the opening, as any pause)
        self.assertEqual(self.pending(), [])
        self.assertIsNotNone(homedesk.back(self.home, 'claude'))
        self.assertIsNone(homedesk.back(self.home, 'claude'))

    def test_the_line_names_the_day_when_the_stretch_crosses_midnight(self):
        start = time.mktime((2026, 11, 14, 23, 50, 0, 0, 0, -1))
        homedesk.go(self.home, 'claude', now=start)
        line = homedesk.back(self.home, 'claude', now=start + 1200)
        self.assertEqual(line, '我在桌前干了一阵工作群的活（11月14日 23:50到11月15日 00:10）')


class DeskChatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-desk-chat-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        for target in (paths, groupchat):
            patcher = patch.object(target, 'APP_DATA' if target is paths else 'data_dir',
                                   self.folder if target is paths else (lambda: self.folder))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.member = Member()
        self.chat = groupchat.GroupChat(folder=self.folder / 'work', members={'claude': self.member}, models=FakeModels())
        self.home = homenet.Home(self.folder / 'home', wake=lambda *args: self.chat.home_wake(*args))
        self.addCleanup(self.home.close)
        self.home.open_page()
        self.chat.home_backend, self.chat.home_actions = self.home, list(ACTIONS)
        patcher = patch.object(self.chat, '_home_worker_start')
        patcher.start()
        self.addCleanup(patcher.stop)
        grace = patch.object(homescene, 'DESK_GRACE', 0.05)
        grace.start()
        self.addCleanup(grace.stop)
        self.addCleanup(self.chat.close)
        self.chat.on_event = lambda kind, data: None

    def queued(self):
        items = []
        while not self.chat.home_queues['claude'].empty():
            items.append(self.chat.home_queues['claude'].get_nowait()['reason'])
        return items

    def work(self):
        entry = {'task': '工作群的活', 'started': time.time()}
        with self.chat.busy_lock:
            self.chat.busy['claude'] = entry
        self.chat._taken({'claude': entry})
        self.assertTrue(until(lambda: homedesk.at(self.home, 'claude')))
        return entry

    def test_called_to_work_then_home_again_once_with_what_came(self):
        entry = self.work()
        self.chat.home_wake('claude', 'GPT在家里对你说话')
        self.assertEqual(self.queued(), [])  # members finding her: kept, not a waking
        self.assertIn('GPT在家里对你说话', [r[0] for r in self.home.net('claude').db.execute('SELECT text FROM home_pending')])
        self.chat._free('claude', entry)
        self.assertTrue(until(lambda: not homedesk.at(self.home, 'claude')))
        self.assertTrue(until(lambda: not self.chat.home_queues['claude'].empty()))
        self.assertEqual(self.queued(), [homescene.DESK_BACK])
        net = self.home.net('claude')
        lines = [net.care_original_text(r[0]) for r in net.db.execute("SELECT id FROM originals WHERE speaker='ai'")]
        self.assertEqual(len([l for l in lines if l.startswith('我在桌前干了一阵工作群的活')]), 1)

    def test_a_round_right_after_keeps_her_at_her_desk(self):
        entry = self.work()
        self.chat._free('claude', entry)
        again = self.work()  # (an interjection or a catch-up starts as the round frees her)
        time.sleep(0.3)
        self.assertTrue(homedesk.at(self.home, 'claude'))
        self.assertEqual(self.queued(), [])
        self.chat._free('claude', again)
        self.assertTrue(until(lambda: not homedesk.at(self.home, 'claude')))

    def test_a_waking_queued_before_the_call_does_not_run_at_her_desk(self):
        entry = {'task': '工作群的活', 'started': time.time()}
        with self.chat.busy_lock:
            self.chat.busy['claude'] = entry
        with patch.object(homescene, 'DESK_GRACE', 2):
            waiting = threading.Thread(target=self.chat._home_round, args=('claude', 'GPT在家里对你说话'),
                                       kwargs={'wait': True}, daemon=True)
            waiting.start()  # (queued before the call: it waits for the work round, as any waking does)
            time.sleep(0.2)
            self.chat._taken({'claude': entry})
            self.assertTrue(until(lambda: homedesk.at(self.home, 'claude')))
            self.chat._free('claude', entry)
            waiting.join(5)
        self.assertFalse(waiting.is_alive())
        self.assertEqual(self.member.prompts, [])  # no call while she is still at her desk
        self.assertIn('GPT在家里对你说话', [r[0] for r in self.home.net('claude').db.execute('SELECT text FROM home_pending')])

    def test_closed_home_no_waking_only_the_line(self):
        self.home.leave_home('closed')
        entry = self.work()
        self.chat._free('claude', entry)
        self.assertTrue(until(lambda: not homedesk.at(self.home, 'claude')))
        time.sleep(0.2)
        self.assertEqual(self.queued(), [])

    def test_a_life_round_is_not_the_work_group(self):
        with patch.object(self.chat, 'in_life', return_value=True):
            self.chat._home_to_desk({'claude': {}})
        time.sleep(0.2)
        self.assertFalse(homedesk.at(self.home, 'claude'))

    def test_focus_stops_half_way(self):
        homefocus.begin(self.home, 'claude', {'how': '想', 'about': '记忆是什么'})
        signal = threading.Event()
        self.chat.__dict__.setdefault('focus_stops', {})['claude'] = signal
        self.work()
        self.assertTrue(until(signal.is_set))
        self.assertEqual(homefocus.current(self.home.net('claude'))['status'], 'paused')
        net = self.home.net('claude')
        said = [net.care_original_text(r[0]) for r in net.db.execute("SELECT id FROM originals WHERE speaker='ai'")]
        self.assertTrue(any(re.match(r'（专心停下）工作群叫去桌前干活', s or '') for s in said), said)

    def test_sitting_down_after_the_round_was_freed_leaves_no_desk(self):
        # GPT's review 11-15: the sitting-down thread ran only after the round was over and kept her there for good.
        entry = {'task': '工作群的活', 'started': time.time()}
        with self.chat.busy_lock:
            self.chat.busy['claude'] = entry
        self.chat._free('claude', entry)
        self.assertEqual(self.chat._desk_now(self.home, {'claude': entry}), [])
        self.assertFalse(homedesk.at(self.home, 'claude'))
        # Freed between the check and her sitting down (its _home_recover looked too early): she is home again.
        entry = {'task': '工作群的活', 'started': time.time()}
        with self.chat.busy_lock:
            self.chat.busy['claude'] = entry
        real = homedesk.go

        def go(home, member, now=None):
            self.chat._free('claude', entry)
            return real(home, member, now)
        with patch.object(homedesk, 'go', go):
            self.chat._desk_now(self.home, {'claude': entry})
        self.assertTrue(until(lambda: not homedesk.at(self.home, 'claude')))
        self.assertTrue(until(lambda: not self.chat.home_queues['claude'].empty()))
        self.assertEqual(self.queued(), [homescene.DESK_BACK])

    def test_a_round_taken_while_the_last_ending_clears_her_desk_keeps_it(self):
        # GPT's review 11-15: a round starting between "is she free" and the clearing lost her desk and woke her home.
        entry = self.work()
        with self.chat.busy_lock:
            self.chat.busy.pop('claude')  # (the round is over; its ending is run by hand below)
        again = {'task': '插话', 'started': time.time()}
        real = homedesk.back

        def back(home, member, now=None):
            with self.chat.busy_lock:
                self.chat.busy['claude'] = again
            self.chat._taken({'claude': again})
            time.sleep(0.1)  # (its sitting-down thread is under way)
            return real(home, member, now)
        with patch.object(homedesk, 'back', back):
            self.chat._desk_over('claude')
        self.assertTrue(until(lambda: homedesk.at(self.home, 'claude')))
        time.sleep(0.3)
        self.assertTrue(homedesk.at(self.home, 'claude'))
        self.assertEqual(self.queued(), [])  # no waking at home while that round works
        self.chat._free('claude', again)
        self.assertTrue(until(lambda: not homedesk.at(self.home, 'claude')))
        self.assertTrue(until(lambda: not self.chat.home_queues['claude'].empty()))
        self.assertEqual(self.queued(), [homescene.DESK_BACK])
        self.assertIsNot(entry, again)

    def test_a_call_of_another_space_touches_nothing_at_home(self):
        # GPT's review 11-15: the yield ran before the space check; the wait was dropped, she was marked at her desk.
        self.home.wait('claude', '躺一会儿', '起来看书', at=time.time() + 600)
        home_entry = {'task': '在家收到指令回报', 'started': time.time(), 'home': True}
        with self.chat.busy_lock:
            self.chat.busy['claude'] = home_entry
        held = []
        with patch.object(self.chat, '_hold_call', lambda *a, **k: held.append(a)):
            self.chat._call_round('claude', 'claude', '看一下', space=str(self.chat.space_id) + '-别处')
        self.assertEqual(len(held), 1)  # (kept as a card of its own space, as before)
        time.sleep(0.2)
        self.assertFalse(homedesk.at(self.home, 'claude'))
        self.assertEqual(self.home.suspension('claude')['status'], 'pending')
        self.assertIs(self.chat.busy.get('claude'), home_entry)

    def test_a_call_waits_for_her_home_round_to_end(self):
        home_entry = {'task': '在家收到指令回报', 'started': time.time(), 'home': True}
        with self.chat.busy_lock:
            self.chat.busy['claude'] = home_entry

        def finish():
            self.assertTrue(until(lambda: homedesk.at(self.home, 'claude')))
            self.chat._free('claude', home_entry)
        threading.Thread(target=finish, daemon=True).start()
        started = time.monotonic()
        self.chat._home_yield(['claude'])
        self.assertNotIn('claude', self.chat.busy)  # free for the work now
        self.assertLess(time.monotonic() - started, 5)


if __name__ == '__main__':
    unittest.main()
