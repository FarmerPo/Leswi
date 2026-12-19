"""走动、做动作、回报这一条链的后端验收（第四棒 2026-11-09，按用户点头的清单）。

A fake home (homenet.Home in a temp folder: nobody is really in the yard) and fake page receipts (command_result
called the way the page calls it after running something). No yard page, no browser, no Leswi data.

The checklist (user 2026-11-09: only this chain this round; waking by talking to her comes next round):
  1. the same receipt three times wakes once and is written once;
  2. sequential actions with different ids wake twice; replacement waits for a stop receipt;
  3. a late "arrived" after a failure never moves the state backwards;
  4. a receipt for A wakes only A;
  5. refresh interrupts; disconnect and timeout stay unknown; reports wait for a page answer;
  6. action names stay out of the instructions and the refusals.
"""
import json
import pathlib
import tempfile
import time
import unittest

from memorynet import homecall, homenet

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTIONS = ['挥手', '点头', '害羞', '坐下']


class YardChainAcceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-yard-acceptance-')
        self.addCleanup(temp.cleanup)
        self.home = homenet.Home(pathlib.Path(temp.name))
        self.addCleanup(self.home.close)
        self.woken = []
        self.home.wake = lambda member, reason: self.woken.append(member)
        self.page = self.home.open_page()

    def submit(self, member, payload):
        command = self.home.submit(member, payload)
        self.assertEqual(command['status'], 'submitted')
        return command['id']

    def endings(self, kind):
        return [row for row in self.home.recent() if row[2] == kind]

    def status_of(self, command):
        return self.home.ledger.execute('SELECT status, result FROM commands WHERE id=?', (command,)).fetchone()

    def page_answers(self, previous):
        # Exercise C's backend contract: a good poll precedes release of the old page's held results.
        commands = self.home.poll_commands(self.page)
        self.home.release_page_wakes(previous)
        return commands

    # 1. the same receipt three times
    def test_the_same_receipt_three_times_wakes_once_and_is_written_once(self):
        command = self.submit('claude', {'act': '挥手'})
        answers = [self.home.command_result(self.page, command, 'done', '她挥了挥手') for _ in range(3)]
        self.assertEqual([a['accepted'] for a in answers], [True, False, False])
        self.assertEqual(self.woken, ['claude'])
        self.assertEqual(len(self.endings('done')), 1)  # one line for her, not three
        self.assertEqual(self.home.poll_commands(self.page), [])  # and it never runs again

    # 2. the same action twice, different ids
    def test_the_same_action_twice_with_different_ids_wakes_twice(self):
        first = self.submit('gpt', {'act': '挥手'})
        self.assertTrue(self.home.command_result(self.page, first, 'done')['accepted'])
        text, batch = self.home.take_pending('gpt', with_batch=True)
        self.home.record_input('gpt', text, batch)  # The first result reached her before her next choice.
        second = self.submit('gpt', {'act': '挥手'})
        self.assertNotEqual(first, second)  # the backend numbers them; two numbers are two doings
        self.assertTrue(self.home.command_result(self.page, second, 'done')['accepted'])
        self.assertEqual(self.woken, ['gpt', 'gpt'])
        self.assertEqual(len(self.endings('done')), 2)

    def test_replacement_waits_for_stop_confirmation_and_explicit_resubmission(self):
        first = self.submit('gpt', {'act': '挥手'})
        old_plan = self.home.suspension('gpt')['plan_id']
        with self.assertRaisesRegex(ValueError, '新挂起尚未建立'):
            self.home.submit('gpt', {'act': '点头'})
        self.assertEqual(self.home.suspension('gpt')['plan_id'], old_plan)
        self.assertEqual(self.status_of(first)[0], 'submitted')
        self.assertEqual(self.home.ledger.execute('SELECT COUNT(*) FROM commands').fetchone()[0], 1)
        self.assertEqual(self.home.poll_cancellations(self.page), [first])
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.assertEqual(self.woken, [])
        with self.assertRaises(ValueError):
            self.home.confirm_cancel('another-page', first)
        self.assertEqual(self.status_of(first)[0], 'submitted')
        self.assertTrue(self.home.confirm_cancel(self.page, first)['cancelled'])
        self.assertEqual(self.status_of(first)[0], 'interrupted')
        self.assertEqual(self.home.suspension('gpt')['status'], 'cancelled')
        self.assertEqual(self.home.poll_commands(self.page), [])  # No automatic replacement.
        second = self.submit('gpt', {'act': '点头'})
        self.assertNotEqual(first, second)
        self.assertNotEqual(self.home.suspension('gpt')['plan_id'], old_plan)
        self.assertFalse(self.home.command_result(self.page, first, 'done')['accepted'])
        self.assertEqual([c['id'] for c in self.home.poll_commands(self.page)], [second])

    # 3. failure first, "arrived" arriving late
    def test_a_late_arrival_after_failure_does_not_move_backwards(self):
        command = self.submit('deepseek', {'go': '石阶'})
        self.assertTrue(self.home.command_result(self.page, command, 'failed', '找不到这个地方')['accepted'])
        late = self.home.command_result(self.page, command, 'arrived', '她终于到了')
        self.assertFalse(late['accepted'])
        self.assertEqual(late['status'], 'failed')
        self.assertIn('找不到这个地方', late['result'])
        self.assertEqual(self.woken, ['deepseek'])
        status, result = self.status_of(command)
        self.assertEqual(status, 'failed')
        self.assertIn('找不到这个地方', result)
        self.assertNotIn('她终于到了', result)
        self.assertEqual(len(self.endings('done')), 1)  # only the failure happened

    # 4. a receipt for A wakes only A
    def test_a_receipt_for_a_wakes_only_a(self):
        mine = self.submit('claude', {'go': '床'})
        hers = self.submit('gpt', {'act': '坐下'})
        self.assertEqual(len(self.home.poll_commands(self.page)), 2)  # both wait on the page
        self.assertTrue(self.home.command_result(self.page, mine, 'arrived',
                                                 perceivers={'gpt': '看见'})['accepted'])
        self.assertEqual(self.woken, ['claude'])  # GPT saw it happen, was not woken by it
        left = self.home.poll_commands(self.page)
        self.assertEqual([c['id'] for c in left], [hers])
        self.assertEqual(left[0]['status'], 'submitted')
        self.assertTrue(self.home.command_result(self.page, hers, 'done')['accepted'])
        self.assertEqual(self.woken, ['claude', 'gpt'])

    # 5. A transport fault settles the command without pretending execution stopped.
    def test_a_closed_page_never_leaves_a_command_waiting(self):
        old = self.page
        command = self.submit('claude', {'go': '门口'})
        self.home.close_page(self.page)
        status, result = self.status_of(command)
        self.assertEqual(status, 'result_unknown')
        self.assertIn('断开', result)
        self.assertEqual(self.home.wake_events('claude')[0]['reason'], 'result_unknown')
        self.assertEqual(self.woken, [])
        with self.assertRaises(ValueError):
            self.home.poll_commands(self.page)
        late = self.home.command_result(self.page, command, 'arrived')  # a late success cannot undo it
        self.assertFalse(late['accepted'])  # quietly ignored, not raised: the page may still be in flight
        self.assertEqual(late['status'], 'result_unknown')
        self.assertEqual(self.woken, [])
        self.page = self.home.open_page()  # the reopened page gets none of the old work
        self.assertEqual(self.woken, [])  # Connecting alone is not the stability check.
        self.assertEqual(self.page_answers(old), [])
        self.assertEqual(self.woken, ['claude'])
        self.assertEqual(self.page_answers(old), [])
        self.assertEqual(self.woken, ['claude'])
        self.assertEqual(len(self.endings('done')), 1)

    # 5b. A lost connection: the tab that ran the page stopped its work and says so at the next session (GPT's review,
    # 11-09: without it, a member stayed held up after reconnecting, and reloading did not help).
    def test_a_lost_page_that_stopped_its_work_lets_her_do_the_next_thing(self):
        old = self.page
        command = self.submit('claude', {'go': '门口'})
        self.home.close_page(old)  # the connection dropped: whether the walk stopped is not claimed
        for _ in range(2):  # reconnecting, then reconnecting again, naming nothing
            self.page = self.home.open_page()
            with self.assertRaisesRegex(ValueError, '新挂起尚未建立'):
                self.home.submit('claude', {'act': '挥手'})
            self.assertEqual(self.home.poll_cancellations(self.page), [])  # the new page cannot stop the old work
            with self.assertRaises(ValueError):
                self.home.confirm_cancel(self.page, command)  # nor answer for it
        self.page = self.home.open_page(stopped=[old])
        status, result = self.status_of(command)
        self.assertEqual(status, 'result_unknown')  # stopped, but where she got to is still unknown
        self.assertIn('断开', result)
        self.assertFalse(self.home.command_result(old, command, 'arrived')['accepted'])
        second = self.submit('claude', {'act': '挥手'})
        self.assertEqual([c['id'] for c in self.home.poll_commands(self.page)], [second])

    def test_a_brief_drop_the_backend_never_noticed_is_freed_the_same_way(self):
        old = self.page
        command = self.submit('gpt', {'go': '树下'})
        with self.assertRaisesRegex(ValueError, '新挂起尚未建立'):  # asked to stop while the page still counted as there
            self.home.submit('gpt', {'act': '点头'})
        self.page = self.home.open_page(stopped=[old])
        self.assertEqual(self.status_of(command)[0], 'result_unknown')
        second = self.submit('gpt', {'act': '点头'})
        self.assertEqual([c['id'] for c in self.home.poll_commands(self.page)], [second])

    def test_naming_some_other_page_as_stopped_frees_nothing(self):
        old = self.page
        self.submit('deepseek', {'go': '门口'})
        self.home.close_page(old)
        self.page = self.home.open_page(stopped=['not-the-page-that-ran-it', ''])
        with self.assertRaisesRegex(ValueError, '新挂起尚未建立'):
            self.home.submit('deepseek', {'act': '挥手'})
        self.page = self.home.open_page(stopped=[self.page])  # the page in between ran none of it either
        with self.assertRaisesRegex(ValueError, '新挂起尚未建立'):
            self.home.submit('deepseek', {'act': '挥手'})

    def test_a_command_past_its_deadline_stays_unknown_and_is_reported_once(self):
        # The page is alive; only this command runs out of time.
        self.page = self.home.open_page()
        command = self.submit('gpt', {'act': '挥手'})
        self.home.page_seen = time.time() + 1000  # the page is alive; only the command runs out of time
        deadline = self.home.ledger.execute('SELECT deadline FROM commands WHERE id=?', (command,)).fetchone()[0]
        self.home.expire_commands(now=deadline + 0.5)
        self.assertEqual(self.status_of(command)[0], 'result_unknown')
        self.assertIn('超时', self.status_of(command)[1])
        self.assertEqual(self.home.wake_events('gpt')[0]['reason'], 'result_unknown')
        self.assertEqual(self.woken, [])
        late = self.home.command_result(self.page, command, 'done')
        self.assertFalse(late['accepted'])
        self.assertEqual(late['status'], 'result_unknown')
        self.home.expire_commands(now=deadline + 1)
        self.assertEqual(self.woken, [])
        self.assertEqual(self.page_answers(self.page), [])
        self.assertEqual(self.woken, ['gpt'])
        self.assertEqual(self.page_answers(self.page), [])
        self.assertEqual(self.woken, ['gpt'])
        self.assertEqual(len(self.endings('done')), 1)

    def test_small_steps_and_other_peoples_movements_wake_nobody(self):
        for kind, text in [('step', '走了一小步'), ('act', '挥了挥手'), ('say', '在自言自语')]:
            self.assertEqual(self.home.happened(kind, 'codex', text, perceivers={'claude': '看见'}), [])
        self.assertEqual(self.woken, [])
        self.assertIn('挥了挥手', self.home.waking('claude', '', '', '闹钟'))  # seen, kept, nobody woken

    # 6. action names stay out of what she is told
    def test_action_names_stay_out_of_instructions_and_refusals(self):
        library = homecall.actions(ROOT / 'memorynet' / 'webui' / 'yard' / 'motions_lib.js')
        self.assertGreater(len(library), 10)  # the real motion library the yard serves
        names = list(dict.fromkeys(ACTIONS + library))
        instruction = homecall.instruction()
        act = {'description': json.dumps(homecall.tools(library), ensure_ascii=False)}  # (11-10: all the home tools)
        refusal = homecall.HomeRound(self.home, 'claude', library).run('home_do', {'steps': [{'act': '飞走'}]})
        self.assertIn('没有这个动作', refusal)
        for name in names:
            self.assertNotIn(name, instruction)
            self.assertNotIn(name, act['description'])
            self.assertNotIn(name, refusal)
        accepted = homecall.HomeRound(self.home, 'claude', library).run('home_do', {'steps': [{'act': library[0]}]})
        self.assertIn('已提交', accepted)
        self.assertNotIn(library[0], accepted)  # a submitted receipt does not echo the name either

    # protections around the same chain
    def test_ids_members_and_statuses_are_the_backends_alone(self):
        command = self.home.submit('claude', {'go': '树下', 'id': 'mine', 'member': 'gpt', 'status': 'done'})
        self.assertNotEqual(command['id'], 'mine')
        self.assertEqual(command['member'], 'claude')
        self.assertEqual(command['status'], 'submitted')
        self.assertEqual(self.status_of(command['id'])[0], 'submitted')
        for page, key, status in [('fake', command['id'], 'arrived'), (self.page, 'fake', 'arrived'),
                                  (self.page, command['id'], 'done'), (self.page, command['id'], 'unknown')]:
            with self.assertRaises(ValueError):
                self.home.command_result(page, key, status)
        self.assertEqual(self.woken, [])

    def test_progress_never_wakes_and_the_ending_still_wakes_once(self):
        command = self.submit('deepseek', {'go': '露台'})
        for _ in range(5):
            self.assertFalse(self.home.command_result(self.page, command, 'step')['accepted'])
        self.assertEqual(self.woken, [])
        self.assertEqual(len(self.home.poll_commands(self.page)), 1)  # still waiting, not settled
        self.assertTrue(self.home.command_result(self.page, command, 'arrived')['accepted'])
        self.assertEqual(self.woken, ['deepseek'])

    def test_the_waiting_limit_is_a_setting_new_commands_follow(self):
        self.assertEqual(self.home.command_timeout, homenet.COMMAND_TIMEOUT)
        for value in (0, -1, None, 'nan', 'inf', '坏'):
            with self.assertRaises(ValueError):
                self.home.command_timeout = value
        self.home.command_timeout = 45
        command = self.submit('gpt', {'go': '石阶'})
        at, deadline = self.home.ledger.execute('SELECT at, deadline FROM commands WHERE id=?',
                                                (command,)).fetchone()
        self.assertEqual(deadline - at, 45)
        self.home.close()
        self.home = homenet.Home(self.home.folder)
        self.addCleanup(self.home.close)
        self.assertEqual(self.home.command_timeout, 45)


if __name__ == '__main__':
    unittest.main()
