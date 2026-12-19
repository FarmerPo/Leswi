"""Independent acceptance of the first home-automation brake (2026-11-09).

Only real Home/GroupChat/WebApp implementations are exercised. Model responses are
scripted; the worker is stepped deterministically instead of calling real models.
All databases live in the system temporary directory. This is NOT visual or live
member end-to-end acceptance. Action lookup is also checked through the real tool
boundary, without replacing the catalogue's own consistency tests.
"""
import http.client
import json
import pathlib
import queue
import tempfile
import unittest
from collections import deque
from unittest.mock import patch

from memorynet import connectors, groupchat, homecall, homenet, paths, web
from tests.test_caretaker import FakeModels


def tool(name='home_do', **arguments):
    if 'to' in arguments and name == 'home_do':  # (11-10: home_go went into home_do -- a walk is one step)
        arguments = {'steps': [{'go': arguments.pop('to')}], **arguments}
    return '<家中工具>' + json.dumps(
        {'name': name, 'arguments': arguments or {'steps': [{'go': '树下'}]}}, ensure_ascii=False) + '</家中工具>'


class ScriptedMember:
    """Any unscripted model invocation is a test failure, never a live request."""
    def __init__(self, label):
        self.label = label
        self.prompts = []
        self.answers = deque()

    def send(self, prompt, cancelled=None):
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError('Unexpected model invocation: ' + self.label)
        answer = self.answers.popleft()
        return answer(prompt) if callable(answer) else answer

    def status(self):
        return True, '隔离测试成员'


class LedgerBrakeAcceptanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-brake-ledger-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        self.wakes, self.notices = [], []
        self.home = self.open_home()
        self.addCleanup(lambda: self.home.close())
        self.page = self.home.open_page()

    def open_home(self):
        home = homenet.Home(self.folder, wake=lambda *args: self.wakes.append(args))
        home.on_brake = self.notices.append
        return home

    def restart(self):
        self.home.close()
        self.home = self.open_home()

    def pending(self, member='claude'):
        net = self.home.net(member)
        with net.lock:
            legacy = [tuple(row) for row in net.db.execute('SELECT text,gen FROM home_pending ORDER BY id')]
        self.home.reconcile_delivery(member)
        return legacy + self.home.ledger.execute("SELECT result,gen FROM wake_events WHERE member_id=? AND status='pending' ORDER BY rowid", (member,)).fetchall()


    def test_pause_survives_restart_and_resume_never_replays_old_receipts(self):
        command = self.home.submit('claude', {'act': '挥手'})
        paused = self.home.pause(True)
        self.restart()
        self.assertEqual(self.home.automation(), paused)
        self.home.open_page()  # pending old command settles while paused
        self.assertEqual(self.wakes, [])
        self.assertEqual([gen for _, gen in self.pending()], [1])
        self.home.pause(False)
        self.home.open_page()
        self.assertEqual(self.wakes, [])
        late = self.home.command_result(self.page, command['id'], 'done')
        self.assertFalse(late['accepted'])
        self.assertEqual(self.wakes, [])
        self.assertEqual(len(self.pending()), 1)

    def test_receipt_after_resume_is_still_in_pre_pause_epoch(self):
        command = self.home.submit('claude', {'go': '门口'})
        self.home.pause(True)
        self.home.pause(False)
        self.restart()
        # Reopening settles outstanding work using its persisted old epoch.
        self.home.open_page()
        self.assertEqual(self.wakes, [])
        row = self.home.ledger.execute('SELECT wake_epoch,status FROM commands WHERE id=?',
                                       (command['id'],)).fetchone()
        self.assertEqual(row, (0, 'result_unknown'))
        self.assertEqual(self.home.automation()['epoch'], 1)
        self.assertEqual([gen for _, gen in self.pending()], [1])

    def test_pre_pause_round_cannot_submit_even_after_resume(self):
        with self.home.command_round(gen=1):
            self.home.pause(True)
            self.home.pause(False)
            with self.assertRaisesRegex(ValueError, '没提交'):
                self.home.submit('claude', {'go': '树下'})
        self.assertEqual(self.home.poll_commands(self.page), [])
        # A genuinely new user round may submit; it does not revive the old round.
        with self.home.command_round(gen=0):
            command = self.home.submit('claude', {'go': '门口'})
        self.assertEqual(self.home.poll_commands(self.page)[0]['id'], command['id'])


    def test_pause_is_idempotent_and_only_real_booleans_are_accepted(self):
        self.assertEqual(self.home.pause(True)['epoch'], 1)
        self.assertEqual(self.home.pause(True)['epoch'], 1)
        self.assertEqual(self.home.pause(False)['epoch'], 1)
        self.assertEqual(self.home.pause(False)['epoch'], 1)
        for invalid in [0, 1, 'false', None, {}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.home.pause(invalid)
        self.assertEqual(self.home.pause(True)['epoch'], 2)


class EngineBrakeAcceptanceTests(unittest.TestCase):
    """Real HTTP, tool parsing, receipt routing and home rounds; no real model."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-brake-engine-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        for target, attribute in [(paths, 'APP_DATA'), (groupchat, 'data_dir'), (web, 'data_dir')]:
            value = self.folder if attribute == 'APP_DATA' else None
            patcher = patch.object(target, attribute, value) if value else patch.object(
                target, attribute, return_value=self.folder)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.member, self.other = ScriptedMember('Claude'), ScriptedMember('GPT')
        self.chat = groupchat.GroupChat(folder=self.folder / 'work',
                                       members={'claude': self.member, 'gpt': self.other}, models=FakeModels())
        self.home = None
        self.addCleanup(self.close_engines)
        self.app = web.WebApp(self.chat)
        self.app.yard_root = pathlib.Path(__file__).resolve().parents[1] / 'memorynet' / 'webui'
        self.home = self.app.yard_engine()
        patcher = patch.object(self.chat, '_home_worker_start')
        self.worker_start = patcher.start()
        self.addCleanup(patcher.stop)
        # (11-14: opening the home wakes each one once, "我回到了家" -- tests/test_home_user_wake.py; left out here, where
        # what is checked is which receipt wakes whom)
        patcher = patch('memorynet.homeuser.welcome', return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app.serve()
        self.addCleanup(self.app.server.server_close)
        self.addCleanup(self.app.server.shutdown)
        self.events = []
        patcher = patch.object(self.app.hub, 'put', side_effect=lambda kind, data: self.events.append((kind, dict(data))))
        patcher.start()
        self.addCleanup(patcher.stop)
        status, session = self.request('session', {})
        self.assertEqual(status, 200)
        self.page = session['page']

    def close_engines(self):
        try:
            self.chat.close()
        finally:
            if self.home is not None:
                self.home.close()

    def request(self, action, body=None, allowed=True, method='POST'):
        connection = http.client.HTTPConnection('127.0.0.1', self.app.server.server_port, timeout=5)
        try:
            headers = {'X-Leswi-Token': self.app.token} if allowed else {}
            connection.request(method, '/api/yard/' + action,
                               json.dumps(body).encode('utf-8') if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def commands(self):
        status, response = self.request('poll', {'page': self.page})
        self.assertEqual(status, 200)
        return response['commands']

    def complete(self, command, terminal='arrived'):
        status, response = self.request('result', {'page': self.page, 'id': command['id'], 'status': terminal})
        self.assertEqual(status, 200)
        return response

    def queued(self):
        try:
            return self.chat.home_queues['claude'].get_nowait()
        except queue.Empty:
            self.fail('Expected one queued home waking')

    def run_item(self, item):
        self.chat._home_round(item['home'], item['reason'], item['gen'], item['epoch'])
        self.assertFalse([data for kind, data in self.events if kind == 'error'], self.events)

    def pending(self):
        net = self.home.net('claude')
        with net.lock:
            legacy = [tuple(row) for row in net.db.execute('SELECT text,gen FROM home_pending ORDER BY id')]
        self.home.reconcile_delivery('claude')
        return legacy + self.home.ledger.execute("SELECT result,gen FROM wake_events WHERE member_id='claude' AND status='pending' ORDER BY rowid").fetchall()


    # (11-10: three tests of home receipts riding a work round went to tests/retired/home_is_home_2026_11_10.py)

    def test_busy_member_keeps_generation_and_epoch_through_free_and_dispatch(self):
        entry = {'task': '仍在忙'}
        self.chat.busy['claude'] = entry
        self.chat.home_wake('claude', '迟到的动作回报', gen=1)
        pending = self.chat.home_queues['claude'].queue[0]
        self.assertEqual({k: v for k, v in pending.items() if k != 'queued'},
                         {'home': 'claude', 'reason': '迟到的动作回报', 'gen': 1, 'epoch': 0,
                          'stay': self.chat.home_backend.stay, 'space': self.chat.space_id})
        self.assertGreater(pending['queued'], 0)
        self.chat._free('claude', entry)
        item = self.queued()
        self.assertEqual((item['gen'], item['epoch']), (1, 0))
        self.member.answers.extend([tool(to='门口'), '等回报。'])
        self.run_item(item)
        self.complete(self.commands()[0])
        second = self.queued()
        self.assertEqual((second['home'], second['gen']), ('claude', 2))
        self.assertEqual([gen for _, gen in self.pending()], [2])
        self.member.answers.append('回报收到了。')
        self.run_item(second)
        self.assertEqual(self.pending(), [])
        self.assertTrue(self.chat.home_queues['claude'].empty())

    def test_busy_waking_before_pause_is_not_replayed_when_freed_after_resume(self):
        entry = {'task': '忙'}
        self.chat.busy['claude'] = entry
        self.chat.home_wake('claude', '忙时收到的回报', gen=1)
        self.request('pause', {})
        self.request('resume', {})
        self.chat._free('claude', entry)
        self.run_item(self.queued())
        self.assertTrue(self.chat.home_queues['claude'].empty())
        self.assertEqual(self.member.prompts, [])
        self.assertEqual(self.pending(), [('忙时收到的回报', 1)])

    def test_already_queued_waking_is_rechecked_before_model_even_after_resume(self):
        self.chat.home_wake('claude', '已经排队', gen=1)
        item = self.queued()
        self.request('pause', {})
        self.request('resume', {})
        self.run_item(item)
        self.assertEqual(self.member.prompts, [])
        self.assertEqual(self.pending(), [('已经排队', 1)])
        self.assertEqual(self.commands(), [])


    def test_pause_while_request_is_in_flight_blocks_returned_tools_and_continuation(self):
        def answer(_prompt):
            self.assertEqual(self.request('pause', {})[0], 200)
            return tool(to='门口')
        self.member.answers.append(answer)
        self.chat.home_wake('claude', '先前回报', gen=1)
        self.run_item(self.queued())
        self.assertEqual(len(self.member.prompts), 1)  # already-started request cannot be taken back
        self.assertEqual(self.commands(), [])
        self.request('resume', {})
        self.assertTrue(self.chat.home_queues['claude'].empty())
        self.assertEqual(len(self.member.prompts), 1)

    def test_pause_after_submission_stops_next_model_call_but_settles_receipt(self):
        original = self.chat._home_tools
        def pause_after_tools(member, reply):
            results = original(member, reply)
            self.assertEqual(self.request('pause', {})[0], 200)
            return results
        self.member.answers.append(tool(to='门口'))
        self.chat.home_wake('claude', '收到回报', gen=1)
        with patch.object(self.chat, '_home_tools', side_effect=pause_after_tools):
            self.run_item(self.queued())
        self.assertEqual(len(self.member.prompts), 1)
        commands = self.commands()
        self.assertEqual(len(commands), 1)
        self.assertTrue(self.complete(commands[0])['accepted'])
        self.request('resume', {})
        self.assertTrue(self.chat.home_queues['claude'].empty())
        self.assertEqual(len(self.member.prompts), 1)
        self.assertIn(2, [gen for _, gen in self.pending()])


    def test_http_auth_status_events_and_pause_refuses_new_commands(self):
        self.assertEqual(self.request('automation', method='GET', allowed=False)[0], 403)
        self.assertEqual(self.request('pause', {}, allowed=False)[0], 403)
        self.assertEqual(self.request('resume', {}, allowed=False)[0], 403)
        self.assertFalse(self.home.automation()['paused'])
        status, initial = self.request('automation', method='GET')
        self.assertEqual(status, 200)
        self.assertEqual((initial['max_gen'], initial['commands_per_wake']), (None, None))
        status, paused = self.request('pause', {})
        self.assertEqual(status, 200)
        self.assertTrue(paused['paused'])
        result = self.chat.home_tool('claude', 'home_do', {'steps': [{'go': '门口'}]})
        self.assertIn('没提交', result)
        self.assertEqual(self.commands(), [])
        self.assertEqual([data for kind, data in self.events if kind == 'home_automation'], [paused])
        self.assertEqual([data['member'] for kind, data in self.events if kind == 'home_brake'], ['claude'])
        status, resumed = self.request('resume', {})
        self.assertEqual(status, 200)
        self.assertFalse(resumed['paused'])
        self.assertTrue(self.chat.home_queues['claude'].empty())
        self.assertEqual([data for kind, data in self.events if kind == 'home_automation'], [paused, resumed])


if __name__ == '__main__':
    unittest.main()
