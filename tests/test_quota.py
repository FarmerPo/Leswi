"""Account quota monitoring: fake services and CLI processes only, never real credentials or model calls."""
import copy
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memorynet import connectors, paths, quota
from memorynet.connector_deepseek import APIMember
from memorynet.connector_gpt import GPTConnector
from memorynet.connectors import CLIConnector
from memorynet.web import WebApp
from tests import test_codex_app_server


class QuotaTests(unittest.TestCase):
    def member(self, url='https://api.deepseek.com'):
        return APIMember('deepseek', 'DeepSeek', url, 'test-model', SimpleNamespace(load=lambda _: 'fake-key'))

    def chat(self, member):
        return SimpleNamespace(members={'member': member}, label=lambda _: '测试成员')

    def response(self, raw, status=200):
        conn = Mock()
        conn.getresponse.return_value = SimpleNamespace(status=status, read=lambda _: json.dumps(raw).encode())
        return conn

    def test_balance_is_exact_cached_and_separate_from_the_usage_ledger(self):
        member = self.member('https://api.deepseek.com/v1')
        conn = self.response({'is_available': False, 'balance_infos': [
            {'currency': 'CNY', 'total_balance': '0.00'}, {'currency': 'USD', 'total_balance': '-0.01'}]})
        with patch.object(quota.http.client, 'HTTPSConnection', return_value=conn) as factory:
            first = WebApp.act(SimpleNamespace(chat=self.chat(member)), 'quota', {})['members'][0]
            second = quota.overview(self.chat(member))['members'][0]
        self.assertEqual(first, second)
        self.assertEqual(first['balances'], [{'currency': 'CNY', 'total': '0.00'}, {'currency': 'USD', 'total': '-0.01'}])
        self.assertFalse(first['available'])
        self.assertNotIn('fake-key', json.dumps(first))
        factory.assert_called_once_with('api.deepseek.com', timeout=8)
        conn.request.assert_called_once_with('GET', '/user/balance', headers={'Authorization': 'Bearer fake-key'})
        conn.close.assert_called_once()

    def test_balance_is_asked_again_after_each_answer_and_not_while_idle(self):
        member = self.member()
        conn = self.response({'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '5.00'}]})
        with patch.object(quota.http.client, 'HTTPSConnection', return_value=conn) as factory, \
                patch.object(member, '_send', side_effect=RuntimeError('offline')):
            member.quota.balance(member)
            member.quota.checked = float('-inf')  # an hour idle: polls still reuse the snapshot
            member.quota.balance(member)
            self.assertEqual(factory.call_count, 1)
            with self.assertRaises(RuntimeError):
                member.send('你好')  # a failed call may still have been billed
            member.quota.checked = float('-inf')
            self.assertEqual(member.quota.balance(member)['balances'], [{'currency': 'CNY', 'total': '5.00'}])
            self.assertEqual(factory.call_count, 2)

    def test_other_hosts_do_not_receive_a_balance_request_or_load_a_key(self):
        for url in ('https://api.example.com', 'https://api.deepseek.com.evil.test',
                    'https://api.deepseek.com/custom', 'http://api.deepseek.com'):
            with self.subTest(url=url):
                member = self.member(url)
                member.keys.load = Mock(side_effect=AssertionError('must not load'))
                with patch.object(quota.http.client, 'HTTPSConnection') as factory:
                    row = quota.overview(self.chat(member))['members'][0]
                self.assertNotIn('balances', row)
                factory.assert_not_called()
                member.keys.load.assert_not_called()

    def test_the_bar_shows_a_currency_that_still_has_money(self):
        # the account can list a spent or overdrawn currency line beside one that still has money (user 2026-11-23:
        # the member bar showed 0 while the account still had money)
        for infos, currency, total in (
                ([{'currency': 'USD', 'total_balance': '0.00'}, {'currency': 'CNY', 'total_balance': '12.30'}], 'CNY', '12.30'),
                ([{'currency': 'CNY', 'total_balance': '0.00'}, {'currency': 'USD', 'total_balance': '3.00'}], 'USD', '3.00'),
                ([{'currency': 'USD', 'total_balance': '-0.01'}, {'currency': 'CNY', 'total_balance': '0.00'}], 'CNY', '0.00')):
            with self.subTest(infos=infos):
                member = self.member()
                conn = self.response({'is_available': True, 'balance_infos': infos})
                with patch.object(quota.http.client, 'HTTPSConnection', return_value=conn):
                    row = quota.overview(self.chat(member))['members'][0]
                self.assertEqual((row['balance']['currency'], row['balance']['total']), (currency, total))
                self.assertEqual(len(row['balances']), 2)  # the card still lists every currency the service gave

    def test_a_zero_reading_is_asked_again_before_it_replaces_money(self):
        member = self.member()
        answers = iter([{'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '12.30'}]},
                        {'is_available': False, 'balance_infos': [{'currency': 'CNY', 'total_balance': '0.00'}]},
                        {'is_available': False, 'balance_infos': [{'currency': 'CNY', 'total_balance': '0.00'}]}])
        with patch.object(quota.http.client, 'HTTPSConnection', side_effect=lambda *a, **k: self.response(next(answers))):
            self.assertEqual(member.quota.balance(member)['balances'][0]['total'], '12.30')
            member.quota.spent()
            member.quota.checked = float('-inf')
            doubting = member.quota.balance(member)
            self.assertTrue(doubting['verifying'])
            self.assertTrue(doubting['available'])  # the last real reading, not this one
            self.assertEqual(doubting['balances'][0]['total'], '12.30')
            self.assertTrue(member.quota.stale)  # asked again at once
            member.quota.checked = float('-inf')
            confirmed = member.quota.balance(member)
        self.assertEqual(confirmed['balances'][0]['total'], '0.00')
        self.assertFalse(confirmed.get('verifying'))
        self.assertFalse(confirmed['available'])

    def test_money_coming_back_after_a_doubted_zero_is_shown_at_once(self):
        member = self.member()
        answers = iter([{'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '5.00'}]},
                        {'is_available': False, 'balance_infos': [{'currency': 'CNY', 'total_balance': '0.00'}]},
                        {'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '4.20'}]}])
        with patch.object(quota.http.client, 'HTTPSConnection', side_effect=lambda *a, **k: self.response(next(answers))):
            member.quota.balance(member)
            member.quota.spent()
            member.quota.checked = float('-inf')
            self.assertTrue(member.quota.balance(member)['verifying'])
            member.quota.spent()
            member.quota.checked = float('-inf')
            row = member.quota.balance(member)
        self.assertEqual(row['balances'][0]['total'], '4.20')
        self.assertFalse(row.get('verifying'))
        self.assertIsNone(member.quota.pending)

    def test_a_second_used_up_answer_is_believed_even_when_it_is_written_differently(self):
        # a really spent account must still be able to say so: the second all-spent answer counts whatever numbers
        # it carries, instead of requiring the two answers to be identical line by line (GPT review 2026-11-23)
        for label, first, second in (
                ('零写成 0 而不是 0.00', [{'currency': 'CNY', 'total_balance': '0.00'}],
                 [{'currency': 'CNY', 'total_balance': '0'}]),
                ('两种币种换了顺序', [{'currency': 'CNY', 'total_balance': '0.00'}, {'currency': 'USD', 'total_balance': '0.00'}],
                 [{'currency': 'USD', 'total_balance': '0.00'}, {'currency': 'CNY', 'total_balance': '0.00'}]),
                ('欠费金额继续变', [{'currency': 'CNY', 'total_balance': '0.00'}, {'currency': 'USD', 'total_balance': '-0.01'}],
                 [{'currency': 'CNY', 'total_balance': '0.00'}, {'currency': 'USD', 'total_balance': '-0.02'}])):
            with self.subTest(label):
                answers = iter([{'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '12.30'}]},
                                {'is_available': False, 'balance_infos': first},
                                {'is_available': False, 'balance_infos': second}])
                member = self.member()
                with patch.object(quota.http.client, 'HTTPSConnection',
                                  side_effect=lambda *a, **k: self.response(next(answers))):
                    self.assertEqual(member.quota.balance(member)['balances'][0]['total'], '12.30')
                    member.quota.spent()
                    member.quota.checked = float('-inf')
                    doubting = member.quota.balance(member)
                    self.assertTrue(doubting['verifying'])  # the last real reading stays on screen
                    self.assertEqual(doubting['balances'][0]['total'], '12.30')
                    member.quota.spent()
                    member.quota.checked = float('-inf')
                    confirmed = member.quota.balance(member)
                self.assertFalse(confirmed.get('verifying'))
                self.assertFalse(confirmed['available'])
                self.assertFalse(any(quota.positive(b) for b in confirmed['balances']))
                self.assertIsNone(member.quota.pending)
                self.assertEqual(confirmed['balances'],
                                 [{'currency': b['currency'], 'total': b['total_balance']} for b in second])

    def test_failures_keep_the_last_success_time_and_never_expose_service_errors(self):
        member = self.member()
        member.quota.snapshot = {'updated': 123, 'balances': [{'currency': 'CNY', 'total': '2.00'}]}
        with patch.object(quota.http.client, 'HTTPSConnection', side_effect=RuntimeError('fake-key account-private')) as factory:
            row = member.quota.balance(member)
            member.quota.balance(member)
        self.assertEqual(row['updated'], 123)
        self.assertTrue(row['failed'])
        self.assertNotIn('fake-key', json.dumps(row))
        self.assertNotIn('account-private', json.dumps(row))
        factory.assert_called_once()

    def test_missing_key_busy_request_and_invalid_balance_are_not_zero(self):
        member = self.member()
        member.keys.load = lambda _: None
        with patch.object(quota.http.client, 'HTTPSConnection') as factory:
            self.assertNotIn('balances', member.quota.balance(member))
        factory.assert_not_called()
        member.quota.lock.acquire()
        try:
            self.assertTrue(member.quota.balance(member)['refreshing'])
        finally:
            member.quota.lock.release()
        for value in (None, True, 'NaN', 'Infinity', 'oops'):
            member = self.member()
            conn = self.response({'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': value}]})
            with patch.object(quota.http.client, 'HTTPSConnection', return_value=conn):
                row = member.quota.balance(member)
            self.assertTrue(row['failed'])
            self.assertNotIn('balances', row)

    def test_codex_windows_use_the_actual_duration_and_missing_fields_stay_unknown(self):
        state = quota.Quota()
        state.codex({'rateLimits': {'primary': {'usedPercent': 0, 'windowDurationMins': 300, 'resetsAt': 123},
                                   'secondary': {'usedPercent': None, 'windowDurationMins': 10080}}})
        windows = state.snapshot['windows']
        self.assertEqual([w['minutes'] for w in windows], [300, 10080])
        self.assertEqual([w['used_percent'] for w in windows], [0, None])
        state.codex({'rateLimitsByLimitId': {'other': {'primary': {'usedPercent': 12, 'windowDurationMins': 15}}}})
        self.assertEqual(state.snapshot['windows'][0]['minutes'], 15)
        self.assertEqual(state.snapshot['windows'][0]['bucket'], 'other')
        for invalid in (True, -1, 101, float('nan'), float('inf'), '25'):
            state.codex({'rateLimits': {'primary': {'usedPercent': invalid}}})
            self.assertIsNone(state.snapshot['windows'][0]['used_percent'])

    def test_claude_status_does_not_invent_a_five_hour_percentage(self):
        member = CLIConnector('claude')
        copied = copy.copy(member)
        copied.quota.claude({'status': 'allowed_warning', 'utilization': 0.85, 'resetsAt': 123})
        self.assertIs(copied.quota, member.quota)
        row = quota.overview(self.chat(member))['members'][0]
        self.assertEqual(row['message'], '接近额度上限')
        self.assertEqual(row['windows'], [])
        self.assertEqual(row['resets_at'], 123)
        self.assertIn('旧版命令行只给状态', row['note'])

    def test_claude_status_reset_is_validated_and_not_kept_for_a_new_status(self):
        state = quota.Quota()
        state.claude({'status': 'rejected', 'resetsAt': 1700000000})
        self.assertEqual(state.snapshot['resets_at'], 1700000000)
        for invalid in (None, True, -1, 0, float('nan'), float('inf'), '1700000000'):
            state.claude({'status': 'allowed', 'resetsAt': invalid})
            self.assertIsNone(state.snapshot['resets_at'])
        state.claude({'status': 'allowed_warning', 'resetsAt': 1700000000})
        state.claude({'status': 'allowed'})
        self.assertIsNone(state.snapshot['resets_at'])

    def test_claude_unified_windows_become_five_hour_and_seven_day(self):
        state = quota.Quota()
        state.claude({'status': 'allowed', 'utilization': 0.9, 'unifiedWindows': {
            'five_hour': {'utilization': 0.234, 'resetsAt': 1700000000, 'status': 'allowed'},
            'seven_day': {'utilization': 1.3, 'resetsAt': 1700500000},
            'seven_day_opus': {'utilization': 0.5, 'resetsAt': 1}}})
        self.assertEqual(state.snapshot['main'], 'claude')
        self.assertEqual([(w['minutes'], w['used_percent'], w['resets_at']) for w in state.snapshot['windows']],
                         [(300, 23.4, 1700000000), (10080, 100, 1700500000)])
        state.claude({'status': 'allowed_warning'})  # a status-only event keeps the last numbers
        self.assertEqual(len(state.snapshot['windows']), 2)
        self.assertEqual(state.snapshot['message'], '接近额度上限')
        for invalid in (True, -0.1, float('nan'), '0.2', None):
            state.claude({'status': 'allowed', 'unifiedWindows': {'five_hour': {'utilization': invalid, 'resetsAt': 'x'}}})
            self.assertEqual(state.snapshot['windows'], [{'bucket': 'claude', 'minutes': 300, 'used_percent': None, 'resets_at': None}])

    def test_subscription_snapshot_is_not_shown_for_api_key_mode_or_unsupported_connectors(self):
        member = CLIConnector('codex')
        member.quota.codex({'rateLimits': {'primary': {'usedPercent': 20, 'windowDurationMins': 300}}})
        with patch.object(CLIConnector, 'by_key', new_callable=lambda: property(lambda _: True)):
            self.assertNotIn('windows', quota.overview(self.chat(member))['members'][0])
        self.assertNotIn('balances', quota.overview(self.chat(object()))['members'][0])

    def test_gpt_shares_codex_monitor_only_for_subscription_connections(self):
        codex = CLIConnector('codex')
        codex.quota.codex({'rateLimits': {'primary': {'usedPercent': 35, 'windowDurationMins': 300}}})
        chat = SimpleNamespace(members={'gpt': GPTConnector(), 'codex': codex}, label=lambda m: m)
        with patch.object(CLIConnector, 'by_key', new_callable=lambda: property(lambda _: False)):
            rows = quota.overview(chat)['members']
        self.assertEqual(rows[0]['windows'], rows[1]['windows'])
        self.assertEqual(rows[0]['billing'], 'subscription')
        self.assertIn('GPT 各模型的限额查不到', rows[0]['note'])
        with patch.object(CLIConnector, 'by_key', new_callable=lambda: property(lambda _: True)):
            self.assertNotIn('windows', quota.overview(chat)['members'][0])
        chat.members['gpt'] = self.member('https://api.openai.com/v1')
        with patch.object(CLIConnector, 'by_key', new_callable=lambda: property(lambda _: False)):
            row = quota.overview(chat)['members'][0]
        self.assertNotIn('windows', row)
        self.assertEqual(row['billing'], 'api')
        chat.members = {'gpt': GPTConnector()}
        self.assertNotIn('windows', quota.overview(chat)['members'][0])

    def test_codex_wire_event_reaches_monitor_without_changing_reply_or_usage(self):
        harness = test_codex_app_server.AppServerTests()
        self.addCleanup(harness.doCleanups)
        original = quota.Quota.codex
        observed = []
        def capture(state, params):
            original(state, params)
            observed.append(state.snapshot)
        event = "event('account/rateLimits/updated', rateLimits={'primary': {'usedPercent': 25, 'windowDurationMins': 300}})\n        "
        server = test_codex_app_server.SERVER.replace("event('turn/started',", event + "event('turn/started',")
        with patch.object(test_codex_app_server, 'SERVER', server), patch.object(quota.Quota, 'codex', capture):
            harness.run_server()
        self.assertEqual(observed[0]['windows'][0]['used_percent'], 25)
        self.assertEqual(harness.text, 'done')
        self.assertEqual(len(harness.receipts), 1)

    def test_claude_stream_event_reaches_monitor_without_changing_reply(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            script = root / 'fake.py'
            script.write_text('import json, sys\nsys.stdin.read()\n' + '\n'.join(
                'print(' + repr(json.dumps(event)) + ', flush=True)' for event in (
                    {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected'}},
                    {'type': 'result', 'result': '完成', 'is_error': False})), encoding='utf-8')
            member = CLIConnector('claude', exe=sys.executable)
            with patch.object(paths, 'APP_DATA', root / 'data'), \
                    patch.object(CLIConnector, 'workdir', return_value=root), \
                    patch.object(connectors, 'cli_args', return_value=[sys.executable, '-I', str(script)]):
                text = member.send('测试', on_text=lambda _: None)
            self.assertEqual(text, '完成')
            self.assertEqual(member.quota.snapshot['message'], '已达到额度上限')


if __name__ == '__main__':
    unittest.main()
