"""The sign-in box's backend (web_login): one sign-in per member, one look for "check again", the list before the box."""

import threading
import time
import unittest

from memorynet import web_login


class Member:
    def __init__(self, ok=False, blocking=False):
        self.ok, self.logins, self.looks = ok, 0, 0
        self.gate = threading.Event()
        if not blocking:
            self.gate.set()

    def login(self, emit=None):
        self.logins += 1
        self.gate.wait(10)
        if isinstance(self.ok, Exception):
            raise self.ok

    def status(self):
        self.looks += 1
        return (self.ok is True), 'x'


class Window:  # the install window's process: None while it is open
    code, ended = None, False  # ended: its installer has returned

    def poll(self):
        return self.code

    def installing(self):
        return not self.ended


class Installing(Member):  # its command line is not installed yet: login opens the install window
    def __init__(self):
        super().__init__()
        self.ready, self.checks, self.window = False, 0, None

    def login(self, emit=None):
        super().login(emit)
        return self.window

    def installed(self):
        self.checks += 1
        return self.ready


class Web:
    def __init__(self):
        self.seen, self.checked = [], []
        self.hub = self

    def put(self, kind, data):
        self.seen.append((kind, dict(data)))

    def room_notice(self, space, text):
        pass

    def record_status(self, m, ok, text):
        self.seen.append(('record', {'member': m, 'ok': ok}))

    def check_members(self, only=None, waits=None):
        self.checked.append(only)


class Chat:
    def __init__(self, m, member):
        self.work_members, self.companions, self.space_id = {m: member}, {}, 's'

    def label(self, m):
        return m


def until(test, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.02)
    return False


class WebLoginTest(unittest.TestCase):
    def setUp(self):
        web_login._jobs.clear()

    def steps(self, web, ticket):
        return [d for kind, d in web.seen if kind == 'login_step' and d['ticket'] == ticket]

    def test_reopened_box_follows_her_open_window(self):
        member, web = Member(), Web()
        chat = Chat('codex', member)
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'a'})
        self.assertTrue(until(lambda: member.looks >= 1))
        time.sleep(0.1)  # its first look has answered: it is waiting now
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'b'})  # Leswi's box closed and opened again
        self.assertTrue(self.steps(web, 'b')[0].get('retry'), 'the box cannot start over if her window was closed')
        member.ok = True  # she finishes in the window opened the first time; its next look (5 s) tells this box
        self.assertTrue(until(lambda: any(d.get('ok') for d in self.steps(web, 'b')), 8))
        self.assertEqual(member.logins, 1, 'a second official window was opened')
        self.assertFalse(any(d.get('done') for d in self.steps(web, 'a')))

    def test_sign_in_again_replaces_the_waiting(self):
        member, web = Member(), Web()
        chat = Chat('codex', member)
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'a'})
        self.assertTrue(until(lambda: member.looks >= 1))
        time.sleep(0.1)  # its first look has answered: it is waiting now
        member.ok = True  # signed in by the time "sign in again" is clicked
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'b', 'again': True})
        self.assertTrue(until(lambda: any(d.get('ok') for d in self.steps(web, 'b'))))
        time.sleep(0.2)
        self.assertEqual(member.logins, 2)
        self.assertFalse(any(d.get('done') for d in self.steps(web, 'a')), 'the old waiting still reported')
        self.assertEqual(member.looks, 2, 'the old waiting kept asking')
        self.assertEqual(web_login._jobs, {})
        # the member list hears this same answer before the box closes
        kinds = [kind for kind, d in web.seen if kind == 'record' or d.get('ok')]
        self.assertEqual(kinds, ['record', 'login_step'])

    def test_replaced_waiting_drops_its_late_answer(self):
        member, web = Member(), Web()
        chat = Chat('claude', member)
        replaced = threading.Event()
        status = member.status

        def slow_status():  # the old waiting's look returns only after a newer sign-in took its place
            answer = status()
            if member.looks == 1:
                web_login.start(web, chat, {'member': 'claude', 'ticket': 'b', 'check': True})
                replaced.set()
            return answer
        member.status = slow_status
        web_login.start(web, chat, {'member': 'claude', 'ticket': 'a'})
        self.assertTrue(until(lambda: any(d.get('done') for d in self.steps(web, 'b'))))
        time.sleep(0.2)
        self.assertTrue(replaced.is_set())
        self.assertFalse(any(d.get('done') for d in self.steps(web, 'a')), 'the replaced waiting still reported')
        self.assertEqual([kind for kind, _ in web.seen].count('record'), 1, 'the replaced waiting reached the member list')

    def test_check_again_asks_once(self):
        member, web = Member(), Web()
        web_login.start(web, Chat('claude', member), {'member': 'claude', 'ticket': 'c', 'check': True})
        self.assertTrue(until(lambda: any(d.get('done') for d in self.steps(web, 'c'))))
        done = [d for d in self.steps(web, 'c') if d.get('done')][0]
        self.assertEqual((member.logins, member.looks, done['ok'], done.get('failed')), (0, 1, False, None))
        self.assertEqual([kind for kind, _ in web.seen].count('record'), 1)

    def test_sign_in_during_a_look_opens_her_window(self):
        member, web = Member(), Web()
        chat = Chat('codex', member)
        asked, answer = threading.Event(), threading.Event()
        status = member.status

        def slow_status():  # the "check again" look is still out when the box is closed and "sign in" clicked
            if member.looks == 0:
                asked.set()
                answer.wait(5)
            return status()
        member.status = slow_status
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'a', 'check': True})
        self.assertTrue(asked.wait(5))
        member.ok = True  # that look would come back signed in
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'b'})
        self.assertTrue(until(lambda: member.logins == 1), 'no official window was opened')
        answer.set()
        self.assertTrue(until(lambda: any(d.get('ok') for d in self.steps(web, 'b'))))
        time.sleep(0.2)
        self.assertFalse(any(d.get('retry') for d in self.steps(web, 'b')), 'the box followed the look')
        self.assertFalse(any(d.get('done') for d in self.steps(web, 'a')), 'the replaced look still reported')
        self.assertEqual([kind for kind, _ in web.seen].count('record'), 1)

    def test_box_opened_during_her_sign_in_follows_it(self):
        member, web = Member(ok=True, blocking=True), Web()
        chat = Chat('gpt', member)
        web_login.start(web, chat, {'member': 'gpt', 'ticket': 'a'})
        self.assertTrue(until(lambda: member.logins == 1))
        web_login.start(web, chat, {'member': 'gpt', 'ticket': 'b'})
        self.assertTrue(self.steps(web, 'b'), 'the new box was told nothing')
        member.gate.set()
        self.assertTrue(until(lambda: any(d.get('ok') for d in self.steps(web, 'b'))))
        self.assertEqual(member.logins, 1, 'a second sign-in was opened')

    def test_install_then_sign_in_in_the_same_window(self):
        member, web, window = Installing(), Web(), Window()
        member.window = window
        web_login.start(web, Chat('codex', member), {'member': 'codex', 'ticket': 'a'})
        time.sleep(0.1)
        self.assertEqual(member.looks, 0, 'asked for the sign-in before it was installed')
        member.ready = window.ended = True  # the installer is done; the same window goes on to the login
        self.assertTrue(until(lambda: member.looks >= 1, 5))
        member.ok = True
        self.assertTrue(until(lambda: any(d.get('ok') for d in self.steps(web, 'a')), 8))
        self.assertTrue(any('装好了' in (d['text'] or '') for d in self.steps(web, 'a')))

    def test_failed_install_offers_a_new_one_at_once(self):
        member, web, window = Installing(), Web(), Window()
        member.window = window
        web_login.start(web, Chat('claude', member), {'member': 'claude', 'ticket': 'a'})
        self.assertTrue(until(lambda: member.logins == 1))
        started = time.time()
        window.code = 1  # a 503 or the window closed: it ends without the command
        self.assertTrue(until(lambda: any(d.get('done') for d in self.steps(web, 'a')), 5))
        self.assertLess(time.time() - started, 5, 'waited on a failed install')
        last = self.steps(web, 'a')[-1]
        self.assertTrue(last.get('failed'))
        self.assertEqual((member.looks, web_login._jobs), (0, {}))
        web_login.start(web, Chat('claude', member), {'member': 'claude', 'ticket': 'b', 'again': True})
        self.assertTrue(until(lambda: member.logins == 2), 'a failed install did not offer a new one')

    def test_box_reopened_during_the_install_follows_it(self):
        member, web, window = Installing(), Web(), Window()
        member.window = window
        chat = Chat('codex', member)
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'a'})
        self.assertTrue(until(lambda: member.logins == 1))
        web_login.start(web, chat, {'member': 'codex', 'ticket': 'b', 'again': True})  # closed, reopened, "sign in again"
        self.assertFalse(self.steps(web, 'b')[0].get('retry'))
        member.ready, member.ok = True, True
        window.ended = True
        self.assertTrue(until(lambda: any(d.get('ok') for d in self.steps(web, 'b')), 8))
        self.assertEqual(member.logins, 1, 'a second install was started')

    def test_install_still_running_is_never_started_twice(self):
        # Codex 12-09: the command on disk before the installer returned, or 15 minutes, let a second one start
        member, web, window = Installing(), Web(), Window()
        member.window = window
        chat = Chat('codex', member)
        warn, web_login.INSTALL_WARN = web_login.INSTALL_WARN, 0
        try:
            web_login.start(web, chat, {'member': 'codex', 'ticket': 'a'})
            self.assertTrue(until(lambda: any('15 分钟' in (d['text'] or '') for d in self.steps(web, 'a'))))
            warning = self.steps(web, 'a')[-1]['text']
            member.ready = True  # its command is on disk, the installer still running
            time.sleep(0.1)
            web_login.start(web, chat, {'member': 'codex', 'ticket': 'b', 'again': True})
            self.assertEqual(self.steps(web, 'b')[0]['text'], warning)
            self.assertFalse(self.steps(web, 'b')[0].get('retry'))
            self.assertEqual((member.logins, member.looks), (1, 0), 'a second install, or the login before the end')
            self.assertFalse(any(d.get('done') for d in self.steps(web, 'a') + self.steps(web, 'b')))
            window.code = 1  # the user closed the long one: now a new install may start
            self.assertTrue(until(lambda: any(d.get('failed') for d in self.steps(web, 'b')), 5))
            web_login.start(web, chat, {'member': 'codex', 'ticket': 'c', 'again': True})
            self.assertTrue(until(lambda: member.logins == 2))
        finally:
            web_login.INSTALL_WARN = warn

    def test_failed_start_offers_a_new_sign_in(self):
        member, web = Member(ok=RuntimeError('no command')), Web()
        web_login.start(web, Chat('codex', member), {'member': 'codex', 'ticket': 'f'})
        self.assertTrue(until(lambda: any(d.get('done') for d in self.steps(web, 'f'))))
        steps = self.steps(web, 'f')
        self.assertTrue(any('no command' in (d['text'] or '') for d in steps))
        self.assertTrue(steps[-1].get('failed'))
        self.assertEqual((member.looks, web.checked, web_login._jobs), (0, ['codex'], {}))


if __name__ == '__main__':
    unittest.main()
