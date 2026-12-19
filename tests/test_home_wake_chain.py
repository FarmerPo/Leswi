"""Backend contract tests using isolated ledgers and receipt observers, never live members."""
import concurrent.futures
import pathlib
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from memorynet import homenet


class WakeChainTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-wake-chain-')
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        self.wakes = []
        self.home = self.open_home()
        self.addCleanup(lambda: self.home.close())
        self.page = self.home.open_page()

    def open_home(self):
        return homenet.Home(self.folder, wake=lambda *args: self.wakes.append(args))

    def restart(self):
        self.home.close()
        self.home = self.open_home()

    def sequence(self):
        return self.home.submit_sequence('member-a', [{'go': '房间'}, {'act': '坐下'}, {'act': '拿书'}],
                                         '回房间、坐下、拿书', '看书')

    def finish(self, status=None):
        command, = self.home.poll_commands(self.page)
        return self.home.command_result(self.page, command['id'], status or ('arrived' if 'go' in command else 'done'))

    def test_sequence_advances_once_and_wakes_only_at_the_end(self):
        plan = self.sequence()
        first = plan['command']['id']
        self.assertEqual(self.finish()['status'], 'arrived')
        self.assertEqual(self.wakes, [])
        self.assertEqual(self.home.wake_events('member-a'), [])
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.home.command_result(self.page, first, 'arrived'), range(4)))
        self.assertFalse(any(r['accepted'] for r in results))
        self.assertEqual(len(self.home.poll_commands(self.page)), 1)
        self.finish()
        self.assertEqual(self.wakes, [])
        self.finish()
        self.assertEqual(len(self.wakes), 1)
        event, = self.home.wake_events('member-a')
        self.assertEqual(event['reason'], 'completed')
        self.assertEqual(event['source']['plan_id'], plan['plan_id'])
        self.assertIn('3/3', event['result'])
        self.assertEqual(event['status'], 'pending')  # An observer returning is not input delivery.
        self.assertEqual(self.home.poll_commands(self.page), [])

    def test_failure_stops_remaining_steps_and_reports_evidence(self):
        self.sequence()
        self.finish()
        self.finish('failed')
        event, = self.home.wake_events('member-a')
        self.assertEqual(event['reason'], 'failed')
        self.assertIn('1/3', event['result'])
        self.assertIn('第 2 步', event['result'])
        self.assertIn('拿书', event['result'])
        self.assertEqual(self.home.poll_commands(self.page), [])

    def test_progress_wrong_page_and_wrong_kind_do_not_advance(self):
        plan = self.sequence()
        command = plan['command']['id']
        self.assertFalse(self.home.command_result(self.page, command, 'step')['accepted'])
        for page, status in [('bad-page', 'arrived'), (self.page, 'done')]:
            with self.assertRaises(ValueError):
                self.home.command_result(page, command, status)
        self.assertEqual(self.home.suspension('member-a')['completed'], 0)

    def test_invalid_replacement_does_not_damage_old_sequence(self):
        plan = self.sequence()
        for steps in ([], [{}], [{'go': '门', 'act': '挥手'}], [{'move': '椅子'}]):
            with self.assertRaises(ValueError):
                self.home.submit_sequence('member-a', steps)
        self.assertEqual(self.home.suspension('member-a')['plan_id'], plan['plan_id'])
        self.assertEqual(self.home.poll_cancellations(self.page), [])
        self.finish()
        self.assertEqual(self.home.poll_commands(self.page)[0]['act'], '坐下')

    def test_replacement_requires_stop_ack_and_explicit_resubmission(self):
        old = self.sequence()
        blocked = self.home.submit_sequence('member-a', [{'act': '挥手'}])
        self.assertTrue(blocked['cancellation_pending'])
        self.assertIn('新挂起尚未建立', blocked['message'])
        self.assertEqual(self.home.poll_cancellations(self.page), [old['command']['id']])
        self.home.confirm_cancel(self.page, old['command']['id'])
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.assertEqual(self.home.suspension('member-a')['status'], 'cancelled')
        new = self.home.submit_sequence('member-a', [{'act': '挥手'}])
        self.assertNotEqual(new['plan_id'], old['plan_id'])
        self.assertFalse(self.home.command_result(self.page, old['command']['id'], 'arrived')['accepted'])
        self.assertEqual(self.home.poll_commands(self.page)[0]['act'], '挥手')

    def test_success_racing_with_cancel_does_not_continue_old_sequence(self):
        command = self.sequence()['command']['id']
        self.home.cancel('member-a')
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.home.command_result(self.page, command, 'arrived')
        self.assertEqual(self.home.poll_commands(self.page), [])
        event, = self.home.wake_events('member-a')
        self.assertEqual(event['reason'], 'interrupted')
        self.assertIn('1/3', event['result'])

    def test_addressed_during_execution_preserves_the_sequence(self):
        plan = self.sequence()
        self.home.wake_event('member-a', 'addressed', {'message': 12}, '有人找你', 'message', '12')
        self.home.waking('member-a', '', '', '有人找你')
        self.assertEqual(self.home.suspension('member-a')['plan_id'], plan['plan_id'])
        for _ in range(3):
            self.finish()
        self.assertEqual(len(self.wakes), 2)
        self.assertEqual([e['reason'] for e in self.home.wake_events('member-a')], ['addressed', 'completed'])

    def test_generations_and_rounds_have_no_quota_but_single_body_slot_remains(self):
        self.assertIsNone(self.home.automation()['max_gen'])
        state = {'gen': 100, 'epoch': 0, 'submitted': True}
        with self.home.command_round(state=state):
            for _ in range(3):
                self.home.submit('member-a', {'act': '挥手'})
                self.finish()
                self.home.waking('member-a', '', '', '回报')
        self.assertEqual([r[2] for r in self.wakes], [101, 101, 101])
        self.assertTrue(self.home.allow_wake('member-a', 10000))

    def test_unknown_execution_blocks_new_body_until_confirmed_stopped(self):
        command = self.sequence()['command']['id']
        self.home.command_result(self.page, command, 'result_unknown')
        self.assertTrue(self.home.submit_sequence('member-a', [{'act': '挥手'}])['cancellation_pending'])
        self.home.confirm_cancel(self.page, command)
        self.home.submit_sequence('member-a', [{'act': '挥手'}])
        self.assertEqual(self.home.ledger.execute('SELECT status FROM commands WHERE id=?', (command,)).fetchone()[0], 'result_unknown')

    def test_wait_validation_replacement_and_due_are_persisted_and_deduplicated(self):
        first = self.home.wait('member-a', '等一会儿', '看书', at=200, now=100)
        for value in (100, 0, -1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                self.home.wait('member-a', '等', '看书', at=value, now=100)
        self.assertEqual(self.home.suspension('member-a')['plan_id'], first['plan_id'])
        self.home.wait('member-a', '再等', '看书', at=300, now=100)
        self.restart()
        self.assertEqual(self.home.due(200), [])
        self.assertEqual(self.home.due(300), ['member-a'])
        self.assertEqual(self.home.due(301), [])
        self.assertEqual(self.home.wake_events('member-a')[0]['reason'], 'time_due')

    def test_due_and_replacement_use_committed_order_and_keep_triggered_results(self):
        self.home.wait('member-a', '等', '看书', at=200, now=100)
        self.home.due(200)
        self.home.wait('member-a', '再等', '吃饭', at=300, now=200)
        self.assertEqual(len(self.home.wake_events('member-a')), 1)
        self.home.cancel('member-a')
        self.assertEqual(self.home.due(400), [])
        self.assertEqual(len(self.home.wake_events('member-a')), 1)

    # (11-10: test_event_wait_and_unrelated_waking_are_independent went with "等某件事"; tests/retired/home_is_home…)

    def test_multiple_sources_share_one_callback_and_each_keeps_identity(self):
        first = self.home.wake_event('member-a', 'addressed', {'message': 1}, '找你一', 'message', '1')
        same = self.home.wake_event('member-a', 'addressed', {'message': 1}, '找你一', 'message', '1')
        self.home.wake_event('member-a', 'completed', {'command': 2}, '天黑了', 'command', '2')  # (11-10: no major_change)
        self.assertEqual(first, same)
        self.assertEqual(len(self.wakes), 1)
        text = self.home.waking('member-a', '', '', '有人找你')
        self.assertIn('找你一', text)
        self.assertIn('天黑了', text)
        self.assertEqual({e['status'] for e in self.home.wake_events('member-a')}, {'delivered'})
        self.assertFalse(self.home.dispatch_wakes('member-a'))
        self.assertNotIn('天黑了', self.home.waking('member-a', '', '', '新消息'))

    def test_delivery_ack_is_recovered_from_original_after_restart(self):
        self.home.wake_event('member-a', 'addressed', {'message': 1}, '真实消息', 'message', '1')
        text, batch = self.home.take_pending('member-a', with_batch=True)
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'pending')
        # Simulate a crash after the durable original but before the ledger acknowledgement.
        net = self.home.net('member-a')
        net.record('user', text, member=homenet.HOME_INPUT, session='home-wake:' + batch)
        net.db.rollback()  # The original store must also recover the batch metadata into its index.
        self.restart()
        self.assertFalse(self.home.recover_wakes('member-a'))
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'delivered')
        self.assertEqual(len(self.wakes), 1)

    def test_callback_failure_keeps_pending_and_requires_explicit_recovery(self):
        self.home.wake = lambda *args: (_ for _ in ()).throw(ConnectionError('queue unavailable'))
        with self.assertRaises(ConnectionError):
            self.home.wake_event('member-a', 'addressed', {'message': 1}, '消息', 'message', '1')
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'pending')
        self.assertFalse(self.home.dispatch_wakes('member-a'))
        self.home.wake = lambda *args: self.wakes.append(args)
        self.assertTrue(self.home.recover_wakes('member-a'))
        self.assertEqual(len(self.wakes), 1)

    def test_pause_persists_does_not_replay_and_stops_sequence_continuation(self):
        self.sequence()
        self.home.pause(True)
        self.finish()
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.assertEqual(self.wakes, [])
        self.restart()
        self.assertTrue(self.home.automation()['paused'])
        self.home.pause(False)
        self.assertFalse(self.home.dispatch_wakes('member-a'))
        text, batch = self.home.take_pending('member-a', with_batch=True)
        self.assertIn('1/3', text)
        self.home.record_input('member-a', text, batch)
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'delivered')

    def test_new_positive_timer_after_resume_is_not_limited_by_old_epochs(self):
        self.home.wait('member-a', '等', '看书', at=200, now=100)
        self.home.pause(True)
        self.home.pause(False)
        self.assertEqual(self.home.due(200), ['member-a'])
        self.assertTrue(self.home.dispatch_wakes('member-a'))

    def test_stale_round_cannot_replace_wait_or_cancel_after_resume(self):
        stale = {'gen': 0, 'epoch': self.home.automation()['epoch']}
        self.home.pause(True)
        self.home.pause(False)
        current = self.home.wait('member-a', '现在的打算', '读书', at=300, now=100)
        with self.home.command_round(state=stale):
            for change in (
                    lambda: self.home.wait('member-a', '旧轮次', '吃饭', at=400, now=100),
                    lambda: self.home.wait('member-a', '旧轮次', '吃饭', event='饭好了'),
                    lambda: self.home.cancel('member-a'),
                    lambda: self.home.plan('member-a', '旧打算', '吃饭', 1, now=100),
                    lambda: self.home.plan('member-a', '旧打算', '吃饭', now=100),
                    lambda: self.sequence()):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    change()
                self.assertEqual(self.home.suspension('member-a')['plan_id'], current['plan_id'])
                self.assertEqual(self.home.suspension('member-a')['status'], 'pending')
        self.assertEqual(self.home.due(300), ['member-a'])

    def test_stale_round_cannot_request_stop_of_new_body(self):
        stale = {'gen': 0, 'epoch': self.home.automation()['epoch']}
        self.home.pause(True)
        self.home.pause(False)
        self.sequence()
        with self.home.command_round(state=stale):
            for change in (lambda: self.home.cancel('member-a'),
                           lambda: self.home.wait('member-a', '旧打算', '读书', at=300, now=100)):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    change()
                self.assertEqual(self.home.poll_cancellations(self.page), [])

    def test_direct_user_cancel_still_works_while_automation_is_paused(self):
        self.sequence()
        self.home.pause(True)
        self.assertTrue(self.home.cancel('member-a')['cancellation_pending'])
        self.assertEqual(len(self.home.poll_cancellations(self.page)), 1)
        self.home.confirm_cancel(self.page, self.home.poll_cancellations(self.page)[0])
        self.assertEqual(self.home.suspension('member-a')['status'], 'cancelled')

    def test_identical_unidentified_input_cannot_acknowledge_either_batch(self):
        texts = []
        with patch('memorynet.homenet.time.time', return_value=100):
            for source in (1, 2):
                self.home.wake_event('member-a', 'addressed', {'message': source}, '同样的通知',
                                     'message', str(source), dispatch=False)
                texts.append(self.home.take_pending('member-a', now=100))
        self.assertEqual(texts[0], texts[1])
        self.home.net('member-a').record('user', texts[1], member=homenet.HOME_INPUT)
        self.restart()
        self.assertEqual([e['status'] for e in self.home.wake_events('member-a')], ['pending', 'pending'])

    def test_identical_text_batches_acknowledge_only_the_recorded_identity_and_recover_the_other(self):
        deliveries = []
        with patch('memorynet.homenet.time.time', return_value=100):
            for source in (1, 2):
                self.home.wake_event('member-a', 'addressed', {'message': source}, '同样的通知',
                                     'message', str(source), dispatch=False)
                deliveries.append(self.home.take_pending('member-a', now=100, with_batch=True))
        self.assertEqual(deliveries[0][0], deliveries[1][0])
        self.assertNotEqual(deliveries[0][1], deliveries[1][1])
        second = self.home.record_input('member-a', *deliveries[1])
        self.restart()
        self.assertEqual([e['status'] for e in self.home.wake_events('member-a')], ['pending', 'delivered'])
        self.assertEqual(self.home.ledger.execute('SELECT input_original FROM wake_deliveries WHERE batch_id=?',
                                                (deliveries[0][1],)).fetchone(), (None,))
        self.assertEqual(self.home.ledger.execute('SELECT input_original FROM wake_deliveries WHERE batch_id=?',
                                                (deliveries[1][1],)).fetchone(), (second,))
        self.assertTrue(self.home.recover_wakes('member-a'))
        text, recovered = self.home.take_pending('member-a', now=100, with_batch=True)
        self.assertEqual(text, deliveries[0][0])
        first = self.home.record_input('member-a', text, recovered)
        self.assertNotEqual(first, second)
        self.assertEqual([e['status'] for e in self.home.wake_events('member-a')], ['delivered', 'delivered'])
        self.assertFalse(self.home.recover_wakes('member-a'))

    def test_record_input_failure_before_original_keeps_batch_recoverable(self):
        self.home.wake_event('member-a', 'addressed', {'message': 1}, '消息', 'message', '1')
        text, batch = self.home.take_pending('member-a', with_batch=True)
        with patch.object(self.home.net('member-a'), 'record', side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                self.home.record_input('member-a', text, batch)
        self.restart()
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'pending')
        self.assertTrue(self.home.recover_wakes('member-a'))
        self.home.waking('member-a', '', '', '恢复')
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'delivered')

    def test_record_input_failure_after_original_recovers_without_replaying(self):
        self.home.wake_event('member-a', 'addressed', {'message': 1}, '消息', 'message', '1')
        text, batch = self.home.take_pending('member-a', with_batch=True)
        with patch.object(self.home, 'reconcile_delivery', side_effect=sqlite3.OperationalError('disk error')):
            with self.assertRaises(sqlite3.OperationalError):
                self.home.record_input('member-a', text, batch)
        self.home.net('member-a').db.rollback()
        self.restart()
        self.assertFalse(self.home.recover_wakes('member-a'))
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'delivered')
        self.assertEqual(len(self.wakes), 1)

    def test_record_input_rejects_wrong_member_missing_content_and_unknown_batch(self):
        self.home.wake_event('member-a', 'addressed', {'message': 1}, '消息', 'message', '1')
        text, batch = self.home.take_pending('member-a', with_batch=True)
        for member, content, identity in (('member-b', text, batch), ('member-a', '无关正文', batch),
                                          ('member-a', text, 'unknown')):
            with self.subTest(member=member, batch=identity), self.assertRaises(ValueError):
                self.home.record_input(member, content, identity)
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'pending')
        self.assertEqual(self.home.net('member-a').db.execute('SELECT count(*) FROM originals').fetchone()[0], 0)
        self.home.record_input('member-a', text, batch)
        with self.assertRaises(ValueError):
            self.home.record_input('member-a', text, batch)

    def test_current_model_round_can_change_choice_but_cannot_cancel_while_paused(self):
        with self.home.command_round():
            self.home.wait('member-a', '等书', '读书', event='书到了')
            self.assertTrue(self.home.cancel('member-a')['cancelled'])
            self.home.wait('member-a', '再等', '读书', at=300, now=100)
            self.home.pause(True)
            with self.assertRaises(ValueError):
                self.home.cancel('member-a')
            self.assertEqual(self.home.suspension('member-a')['status'], 'pending')
        self.assertTrue(self.home.cancel('member-a')['cancelled'])

    def test_legacy_command_and_records_migrate_without_data_loss(self):
        self.home.close()
        # Use a genuine old schema in a separate temporary folder, not a modified new schema.
        with tempfile.TemporaryDirectory(prefix='leswi-old-home-') as folder:
            with sqlite3.connect(pathlib.Path(folder) / 'ledger.db') as db:
                db.execute('CREATE TABLE commands(id TEXT PRIMARY KEY,member TEXT,payload TEXT,page TEXT,at REAL,deadline REAL,status TEXT,result TEXT)')
                db.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?)', ('old', 'member-a', '{"act":"挥手"}', 'old-page', 1, 2, 'done', '旧回报'))
            db.close()
            migrated = homenet.Home(folder)
            try:
                self.assertEqual(migrated.ledger.execute('SELECT result,gen,wake_epoch,plan_id FROM commands').fetchone(), ('旧回报', 0, 0, None))
            finally:
                migrated.close()
        self.home = self.open_home()

    def test_same_source_reaches_each_recipient_without_cross_member_deduplication(self):
        for member in ('member-a', 'member-b'):
            self.home.wake_event(member, 'addressed', {'message': 7}, '开始下雨', 'message', '7')  # (11-10: no major_change)
        self.assertEqual({wake[0] for wake in self.wakes}, {'member-a', 'member-b'})
        self.assertNotEqual(self.home.wake_events('member-a')[0]['wake_event_id'], self.home.wake_events('member-b')[0]['wake_event_id'])

    def test_timer_due_while_paused_is_retained_without_resume_replay(self):
        self.home.wait('member-a', '等', '看书', at=200, now=100)
        self.home.pause(True)
        self.home.due(200)
        self.home.pause(False)
        self.assertFalse(self.home.dispatch_wakes('member-a'))
        self.assertIn('看书', self.home.take_pending('member-a'))
        self.assertEqual(self.wakes, [])

    def test_stale_queued_event_does_not_block_a_new_timer(self):
        self.home.wake_event('member-a', 'addressed', {'message': 1}, '旧消息', 'message', '1')
        self.home.pause(True)
        self.home.pause(False)
        self.home.wait('member-a', '等', '看书', at=200, now=100)
        self.home.due(200)
        self.assertTrue(self.home.dispatch_wakes('member-a'))
        self.assertEqual(len(self.wakes), 2)

    def test_page_fault_does_not_block_independent_timer_or_addressed_event(self):
        old = self.sequence()['command']['id']
        self.home.close_page(self.page)
        self.home.wake_event('member-a', 'addressed', {'message': 1}, '新消息', 'message', '1')
        self.assertEqual(len(self.wakes), 1)
        self.assertEqual(self.home.wake_events('member-a')[0]['reason'], 'result_unknown')
        self.home.waking('member-a', '', '', '有人找你')
        self.home.release_page_wakes(self.page)
        self.assertEqual(len(self.wakes), 1)
        self.assertFalse(self.home.command_result(self.page, old, 'arrived')['accepted'])

    def test_cancelled_legacy_alarm_never_rings(self):
        self.home.plan('member-a', '坐着', '看书', 1, now=100)
        self.home.cancel('member-a')
        self.assertEqual(self.home.due(200), [])
        self.assertEqual(self.home.wake_events('member-a'), [])

    def test_submission_replay_preserves_original_identity_even_after_restart_and_completion(self):
        first = self.home.submit('member-a', {'act': '挥手'}, request_key='tool-call-1')
        self.finish()
        self.home.waking('member-a', '', '', '结果')
        self.restart()
        self.home.open_page()
        replay = self.home.submit('member-a', {'act': '挥手'}, request_key='tool-call-1')
        self.assertEqual(replay['id'], first['id'])
        self.assertEqual(self.home.poll_commands(self.home.page), [])
        self.assertEqual(self.home.ledger.execute('SELECT count(*) FROM commands').fetchone()[0], 1)
        with self.assertRaises(ValueError):
            self.home.submit('member-a', {'act': '坐下'}, request_key='tool-call-1')

    def test_late_evidence_is_preserved_without_reopening_unknown_result(self):
        command = self.sequence()['command']['id']
        self.home.command_result(self.page, command, 'result_unknown')
        for _ in range(3):
            self.home.command_result(self.page, command, 'arrived', '迟到的到达回报')
        rows = self.home.ledger.execute("SELECT target,what FROM events WHERE kind='late_receipt'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], command)
        self.assertIn('迟到的到达回报', rows[0][1])
        self.assertEqual(len(self.wakes), 1)
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.assertEqual(self.home.wake_events('member-a')[0]['reason'], 'result_unknown')

    def test_receipt_and_next_step_commit_together_or_roll_back_together(self):
        old = self.sequence()
        with patch.object(self.home, '_submit_step', side_effect=sqlite3.OperationalError('disk error')):
            with self.assertRaises(sqlite3.OperationalError):
                self.finish()
        self.assertEqual(self.home.ledger.execute('SELECT status FROM commands WHERE id=?', (old['command']['id'],)).fetchone()[0], 'submitted')
        self.assertEqual(self.home.suspension('member-a')['completed'], 0)
        self.assertEqual(self.home.wake_events('member-a'), [])
        self.finish()
        self.assertEqual(self.home.poll_commands(self.page)[0]['act'], '坐下')

    def test_new_plan_failure_rolls_back_replacement_of_old_wait(self):
        old = self.home.wait('member-a', '等', '看书', at=200, now=100)
        with patch.object(self.home, '_submit_step', side_effect=sqlite3.OperationalError('disk error')):
            with self.assertRaises(sqlite3.OperationalError):
                self.sequence()
        self.assertEqual(self.home.suspension('member-a')['plan_id'], old['plan_id'])
        self.assertEqual(self.home.suspension('member-a')['status'], 'pending')
        self.assertEqual(self.home.due(200), ['member-a'])

    def test_read_without_input_record_needs_explicit_recovery_and_loses_no_event(self):
        self.home.wake_event('member-a', 'addressed', {'message': 1}, '尚未写入的消息', 'message', '1')
        self.home.take_pending('member-a')
        self.restart()
        self.assertEqual(self.home.take_pending('member-a'), '')
        self.assertTrue(self.home.recover_wakes('member-a'))
        text = self.home.waking('member-a', '', '', '恢复')
        self.assertIn('尚未写入的消息', text)
        self.assertEqual(self.home.wake_events('member-a')[0]['status'], 'delivered')

    def test_wait_submission_replay_does_not_replace_or_rearm_a_fired_timer(self):
        first = self.home.wait('member-a', '等', '看书', at=200, now=100, request_key='wait-call-1')
        self.home.due(200)
        replay = self.home.wait('member-a', '等', '看书', at=200, now=300, request_key='wait-call-1')
        self.assertEqual(replay['plan_id'], first['plan_id'])
        self.assertEqual(replay['status'], 'triggered')
        self.assertEqual(self.home.due(300), [])
        self.assertEqual(len(self.home.wake_events('member-a')), 1)
        with self.assertRaises(ValueError):
            self.home.wait('member-a', '等', '看书', at=400, now=300, request_key='wait-call-1')

    def test_body_command_replaces_legacy_plan_in_waking_context(self):
        self.home.plan('member-a', '旧打算', '旧下一步', 1, now=100)
        self.sequence()
        text = self.home.waking('member-a', '', '', '有人找你')
        now = text.split('【当前要做的事】')[1].split('【眼前】')[0]  # (11-10: her old plan may be in 【刚才在家】, as past)
        self.assertIn('回房间、坐下、拿书', now)
        self.assertNotIn('旧下一步', now)

    def test_replacement_and_due_race_never_triggers_the_new_timer_early(self):
        for _ in range(5):
            old = self.home.wait('member-a', '等', '看书', at=200, now=100)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                due = pool.submit(self.home.due, 200)
                new = pool.submit(self.home.wait, 'member-a', '再等', '吃饭', at=300, now=100)
                due.result()
                self.assertEqual(new.result()['status'], 'pending')
            self.assertEqual(self.home.suspension('member-a')['status'], 'pending')
            self.assertLessEqual(sum(e['source'].get('plan_id') == old['plan_id'] for e in self.home.wake_events('member-a')), 1)
        self.assertEqual(self.home.due(300), ['member-a'])

    def test_each_queried_action_can_be_chosen_after_the_previous_one_finishes(self):
        from memorynet import homecall
        from memorynet import homegather
        names = homecall.actions(pathlib.Path(homecall.__file__).parent / 'webui/yard/motions_lib.js')
        call = homecall.HomeRound(self.home, 'member-a', names)
        # (11-14: the motions for two need the other one -- homegather.PAIRS; asked alone they are refused, test_home_together)
        self.home.keep_scene(self.page, {'people': [{'member': 'member-a'}, {'member': 'member-b'}]})
        with self.home.command_round(gen=10):
            for name in names:
                with self.subTest(action=name):
                    self.assertIn('- ' + name + '：', call.run('home_find', {'what': name}))
                    step = dict({'act': name}, **({'target': 'member-b'} if name in homegather.PAIRS else {}))
                    self.assertIn('已提交', call.run('home_do', {'steps': [step]}))
                    command = call.out[-1]['id']
                    self.assertTrue(self.home.command_result(self.page, command, 'done')['accepted'])
                    self.assertFalse(self.home.command_result(self.page, command, 'done')['accepted'])
                    self.home.waking('member-a', '', '', '完成')
        self.assertEqual(len([w for w in self.wakes if w[0] == 'member-a']), len(names))
        self.assertEqual(self.home.poll_commands(self.page), [])

    def test_furniture_moving_is_not_offered_until_the_yard_can_do_it(self):
        # (11-10: home_move went -- the page refused every one; the old test is in tests/retired/home_is_home…)
        from memorynet import homecall
        call = homecall.HomeRound(self.home, 'member-a', [])
        self.assertIn('没有这个工具', call.run('home_move', {'what': '椅子', 'to': '树下', 'turn': 90}))
        self.assertIn('不能搬家具', call.run('home_do', {'steps': [{'move': '椅子', 'to': '树下'}]}))
        self.assertEqual(self.home.poll_commands(self.page), [])

    def test_stale_legacy_alarm_mirror_cannot_override_the_persisted_new_choice(self):
        self.home.plan('member-a', '旧打算', '旧下一步', 1, now=100)
        self.sequence()
        self.home.net('member-a').db.execute('UPDATE home_plan SET alarm=160 WHERE id=1')
        self.assertEqual(self.home.due(200), [])
        self.assertEqual(self.home.wake_events('member-a'), [])

    def test_legacy_timer_without_a_new_suspension_gets_one_persistent_event(self):
        net = self.home.net('member-a')
        net.db.execute('INSERT INTO home_plan(id,step,next,alarm,at) VALUES(1,?,?,?,?)', ('等', '看书', 200, 100))
        self.assertEqual(self.home.due(200), ['member-a'])
        self.assertEqual(self.home.due(201), [])
        self.assertEqual(self.home.wake_events('member-a')[0]['reason'], 'time_due')


if __name__ == '__main__':
    unittest.main()
