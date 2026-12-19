"""Startup quota reads use fake CLI control processes, never a model or real login."""
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memorynet import connectors, quota
from memorynet.connectors import CLIConnector
from memorynet.connector_gpt import GPTConnector


CODEX = {'rateLimits': {'primary': {'usedPercent': 25, 'windowDurationMins': 300, 'resetsAt': 9999999999}}}
CLAUDE = {'rate_limits_available': True, 'rate_limits': {
    'five_hour': {'utilization': 23.4, 'resets_at': '2099-01-01T00:00:00Z'},
    'seven_day': {'utilization': 0, 'resets_at': '2099-01-07T00:00:00+00:00'}}}
SERVER = r'''
import json, pathlib, sys, time
provider, mode, log = sys.argv[1:]
for line in sys.stdin:
    packet = json.loads(line)
    with pathlib.Path(log).open('a', encoding='utf-8') as f:
        f.write(json.dumps(packet) + '\n')
    if packet.get('method') == 'initialized':
        continue
    codex = provider == 'codex'
    rid = packet.get('id') if codex else packet['request_id']
    body = packet if codex else packet['request']
    name = body.get('method') if codex else body['subtype']
    assert name in ('initialize', 'account/rateLimits/read', 'get_usage')
    if name == 'initialize':
        result = {}
    else:
        if mode == 'exit':
            sys.exit(3)
        if mode == 'hold':
            time.sleep(30)
        if mode == 'error':
            error = {'message': 'fake-secret private-account'} if codex else 'fake-secret private-account'
            print(json.dumps({'id': rid, 'error': error} if codex else {'type': 'control_response',
                'response': {'request_id': rid, 'subtype': 'error', 'error': error}}), flush=True)
            continue
        result = REPORT
    print('unrelated startup log', flush=True)
    print(json.dumps({'id': rid, 'result': result} if codex else {'type': 'control_response',
        'response': {'request_id': rid, 'subtype': 'success', 'response': result}}), flush=True)
'''


class StartupQuotaTests(unittest.TestCase):
    def wire(self, provider, mode='normal'):
        folder = tempfile.TemporaryDirectory(prefix='quota-startup-')
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        script, log = root / 'server.py', root / 'wire.jsonl'
        report = CODEX if provider == 'codex' else CLAUDE
        script.write_text('REPORT = ' + repr(report) + '\n' + SERVER, encoding='utf-8')
        member = CLIConnector(provider, exe=sys.executable)
        args = []
        def command(exe, flags, stdin=False):
            args.extend(flags)
            self.assertFalse(stdin)
            return [sys.executable, '-I', str(script), provider, mode, str(log)]
        with patch.object(member, 'env', return_value={}), patch.object(member, 'workdir', return_value=root), \
                patch.object(connectors, 'cli_args', side_effect=command):
            if mode == 'normal':
                self.assertEqual(member.read_quota(), report)
            else:
                with self.assertRaises(Exception) as raised:
                    member.read_quota(timeout=.6)
                self.assertNotIn('fake-secret', str(raised.exception))
        return [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()], args

    def test_both_protocols_query_without_chat_or_session_and_skip_transcript_scan(self):
        packets, args = self.wire('codex')
        self.assertEqual([p['method'] for p in packets], ['initialize', 'initialized', 'account/rateLimits/read'])
        self.assertEqual(args, ['app-server'])
        packets, args = self.wire('claude')
        self.assertEqual([p['request']['subtype'] for p in packets], ['initialize', 'get_usage'])
        self.assertTrue(packets[1]['request']['skip_behaviors'])
        self.assertTrue(all(p['type'] == 'control_request' for p in packets))
        self.assertIn('--no-session-persistence', args)
        self.assertIn('{"disableAllHooks":true}', args)

    def test_cli_error_exit_and_timeout_are_bounded_and_do_not_leak_service_errors(self):
        for provider in ('codex', 'claude'):
            for mode in ('error', 'exit', 'hold'):
                with self.subTest(provider=provider, mode=mode):
                    self.wire(provider, mode)

    def wait_query(self, state):
        self.assertTrue(state.lock.acquire(timeout=3), 'background quota query did not finish')
        state.lock.release()

    def test_first_overview_is_nonblocking_and_gpt_and_work_share_one_query(self):
        started, finish = threading.Event(), threading.Event()
        state = quota.Quota()
        def read():
            started.set()
            self.assertTrue(finish.wait(3))
            return CODEX
        member = SimpleNamespace(provider='codex', billing='subscription', quota=state, read_quota=Mock(side_effect=read))
        chat = SimpleNamespace(members={'gpt': GPTConnector(), 'codex': member},
                               work_members={'work': member}, label=lambda m: m)
        try:
            rows = quota.overview(chat)['members']
            self.assertTrue(started.wait(1))
            self.assertTrue(all(row['refreshing'] for row in rows))
            self.assertTrue(all('updated' not in row for row in rows))
            quota.overview(chat)
            member.read_quota.assert_called_once()
        finally:
            finish.set()
            self.wait_query(state)
        rows = quota.overview(chat)['members']
        self.assertTrue(all(row['windows'][0]['used_percent'] == 25 for row in rows))
        member.read_quota.assert_called_once()

    def test_failure_keeps_last_success_retries_after_a_minute_and_recovers(self):
        state = quota.Quota()
        state.codex(CODEX)
        previous = state.snapshot
        state.stale = True
        member = SimpleNamespace(provider='codex', read_quota=Mock(side_effect=RuntimeError('fake-secret')))
        state.subscription(member)
        self.wait_query(state)
        self.assertTrue(state.snapshot['failed'])
        self.assertEqual(state.snapshot['updated'], previous['updated'])
        self.assertEqual(state.snapshot['windows'], previous['windows'])
        self.assertNotIn('fake-secret', json.dumps(state.snapshot))
        state.subscription(member)
        member.read_quota.assert_called_once()
        state.checked -= 61
        member.read_quota.side_effect = None
        member.read_quota.return_value = CODEX
        state.subscription(member)
        self.wait_query(state)
        self.assertNotIn('failed', state.snapshot)
        self.assertEqual(member.read_quota.call_count, 2)

    def test_chat_event_wins_over_a_slow_startup_answer_or_failure(self):
        for fails in (False, True):
            finish = threading.Event()
            state = quota.Quota()
            def read():
                self.assertTrue(finish.wait(3))
                if fails:
                    raise RuntimeError('offline')
                return CODEX
            member = SimpleNamespace(provider='codex', read_quota=read)
            state.subscription(member)
            try:
                state.codex({'rateLimits': {'primary': {'usedPercent': 42}}})
                newer = state.snapshot
            finally:
                finish.set()
                self.wait_query(state)
            self.assertIs(state.snapshot, newer)

    def test_claude_control_report_uses_percentages_and_timezone_aware_dates(self):
        state = quota.Quota()
        state.claude_usage(CLAUDE)
        self.assertEqual([w['used_percent'] for w in state.snapshot['windows']], [23.4, 0])
        self.assertEqual([w['minutes'] for w in state.snapshot['windows']], [300, 10080])
        self.assertEqual(state.snapshot['windows'][0]['resets_at'], 4070908800)
        for value in (True, -1, None, '23', float('nan')):
            state.claude_usage({'rate_limits': {'five_hour': {'utilization': value, 'resets_at': '2026-11-19'}}})
            self.assertIsNone(state.snapshot['windows'][0]['used_percent'])
            self.assertIsNone(state.snapshot['windows'][0]['resets_at'])
        for report in ({}, {'rate_limits': None}, {'rate_limits': {}}):
            with self.assertRaises(ValueError):
                state.claude_usage(report)

    def test_unsupported_claude_reports_a_failure_and_chat_can_clear_it(self):
        state = quota.Quota()
        member = SimpleNamespace(provider='claude', read_quota=lambda: {'rate_limits': None})
        state.subscription(member)
        self.wait_query(state)
        self.assertTrue(state.snapshot['failed'])
        self.assertNotIn('updated', state.snapshot)
        state.claude({'status': 'allowed'})
        self.assertNotIn('failed', state.snapshot)

    def test_expired_window_triggers_a_read_even_when_no_chat_happened(self):
        state = quota.Quota()
        state.codex({'rateLimits': {'primary': {'usedPercent': 25, 'resetsAt': 1}}})
        member = SimpleNamespace(provider='codex', read_quota=Mock(return_value=CODEX))
        state.subscription(member)
        self.wait_query(state)
        self.assertEqual(state.snapshot['windows'][0]['resets_at'], 9999999999)
        member.read_quota.assert_called_once()
