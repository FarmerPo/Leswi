"""Roadmap 73: every call site hands the usage receipt it already got on, and the group chat writes it to the ledger
(usage_ledger.py) with the round kind the software knows. Offline: no service is called here."""
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chatgpt_signin, connectors, paths, progress, usage_ledger
from memorynet.connectors import CLIConnector, GPTConnector
from memorynet.members import APIMember, KeyStore
from test_build import Base

DEEPSEEK_USAGE = {'prompt_tokens': 35, 'completion_tokens': 39, 'total_tokens': 74, 'prompt_tokens_details': {'cached_tokens': 0},
                  'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 35}
HERE = pathlib.Path(__file__).resolve().parent


class Keys:
    def load(self, _member):
        return 'sk-test-key'


class Answer:
    """What urlopen gives back: a plain JSON body, or server-sent events."""
    def __init__(self, body=None, events=None):
        self.body, self.events = body, events
        self.headers = {'Content-Type': 'text/event-stream' if events is not None else 'application/json'}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps(self.body).encode('utf-8')

    def __iter__(self):
        return iter([f'data: {json.dumps(e)}\n'.encode('utf-8') for e in self.events] + [b'data: [DONE]\n'])


class DeepSeekTests(unittest.TestCase):
    def member(self, url='https://api.deepseek.com'):
        return APIMember('deepseek', 'DeepSeek', url, 'deepseek-flash', Keys())

    def test_a_stream_keeps_the_usage_of_its_last_chunk(self):
        events = [{'model': 'deepseek-flash', 'choices': [{'delta': {'content': '好'}}]},
                  {'model': 'deepseek-flash', 'choices': [], 'usage': DEEPSEEK_USAGE}]
        data = APIMember.read_stream(Answer(events=events), lambda _t: None, threading.Event())
        self.assertEqual(data['usage'], DEEPSEEK_USAGE)
        self.assertEqual(data['choices'][0]['message']['content'], '好')

    def test_a_stream_without_usage_stays_without_it(self):
        data = APIMember.read_stream(Answer(events=[{'choices': [{'delta': {'content': '好'}}]}]), lambda _t: None, threading.Event())
        self.assertNotIn('usage', data)

    def run_send(self, member, answer, **options):
        sent, got = [], []
        def urlopen(req, timeout=None):
            sent.append(json.loads(req.data.decode('utf-8')))
            return answer
        with patch('urllib.request.urlopen', urlopen):
            text = member.send('你好', threading.Event(), usage=lambda r, m: got.append((r, m)), **options)
        return text, sent, got

    def test_a_streamed_deepseek_call_asks_for_usage_and_hands_the_receipt_on(self):
        events = [{'model': 'deepseek-flash', 'choices': [{'delta': {'content': '好'}}]},
                  {'model': 'deepseek-flash', 'choices': [], 'usage': DEEPSEEK_USAGE}]
        text, sent, got = self.run_send(self.member(), Answer(events=events), on_text=lambda _t: None)
        self.assertEqual(text, '好')
        self.assertEqual(sent[0]['stream_options'], {'include_usage': True})
        self.assertEqual(got, [(DEEPSEEK_USAGE, 'deepseek-flash')])

    def test_another_service_is_not_sent_the_extra_field(self):
        events = [{'choices': [{'delta': {'content': '好'}}]}]
        _text, sent, got = self.run_send(self.member('https://api.example.com'), Answer(events=events), on_text=lambda _t: None)
        self.assertNotIn('stream_options', sent[0])
        self.assertEqual(got, [(None, 'deepseek-flash')])  # the call is still counted; its receipt is 未提供

    def test_a_plain_call_hands_its_usage_on_and_each_tool_step_is_one_receipt(self):
        steps = [Answer({'model': 'deepseek-flash', 'usage': {'prompt_tokens': 5}, 'choices': [{'message': {'content': '', 'tool_calls': [
                     {'id': '1', 'type': 'function', 'function': {'name': 'list_files', 'arguments': '{}'}}]}}]}),
                 Answer({'model': 'deepseek-flash', 'usage': DEEPSEEK_USAGE, 'choices': [{'message': {'content': '看过了'}}]})]
        member, sent, got = self.member(), [], []
        def urlopen(req, timeout=None):
            sent.append(json.loads(req.data.decode('utf-8')))
            return steps[len(sent) - 1]
        with patch('urllib.request.urlopen', urlopen):
            text = member.send('看看项目', threading.Event(), read=str(pathlib.Path(__file__).parent),
                               usage=lambda r, m: got.append((r, m)))
        self.assertEqual(text, '看过了')
        self.assertNotIn('stream_options', sent[0])
        self.assertEqual([r for r, _m in got], [{'prompt_tokens': 5}, DEEPSEEK_USAGE])

    def test_a_callback_that_asks_for_it_is_told_the_name_sent_and_when_the_call_went_out(self):
        answer = Answer({'model': 'DeepSeek-V4.1-Flash-1017', 'usage': DEEPSEEK_USAGE,
                         'choices': [{'message': {'content': '好'}}]})
        got = []
        with patch('urllib.request.urlopen', lambda req, timeout=None: answer):
            self.member().send('你好', threading.Event(),
                               usage=lambda r, m, sent=None, at=None: got.append((m, sent, at)))
        served, sent, at = got[0]
        self.assertEqual((served, sent), ('DeepSeek-V4.1-Flash-1017', 'deepseek-flash'))
        self.assertRegex(at, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$')  # when the request went out

    def test_without_a_callback_nothing_is_handed_on_and_a_later_send_does_not_inherit_one(self):
        member = self.member()
        answer = Answer({'usage': DEEPSEEK_USAGE, 'choices': [{'message': {'content': '好'}}]})
        _text, _sent, got = self.run_send(member, answer)
        self.assertEqual(len(got), 1)
        with patch('urllib.request.urlopen', lambda req, timeout=None: answer):
            member.send('你好', threading.Event())
        self.assertEqual(len(got), 1)


class DeepSeekFailureTests(unittest.TestCase):
    """Review of 73: a call that went out is one row even when it fails; one that never went out is none."""
    def member(self):
        return APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', Keys())

    def call(self, urlopen, cancelled=None, **options):
        got = []
        with patch('urllib.request.urlopen', urlopen), self.assertRaises(RuntimeError) as caught:
            self.member().send('你好', cancelled or threading.Event(), usage=lambda r, m: got.append((r, m)), **options)
        return got, str(caught.exception)

    # A busy service, a timeout or a broken stream is retried (shared shell, 2026-11-06): every attempt that went
    # out is still exactly one row, so these fakes count how many went out.
    def test_a_refused_call_is_one_row_without_a_receipt(self):
        sent = []
        def urlopen(req, timeout=None):
            sent.append(req)
            raise urllib.error.HTTPError(req.full_url, 429, 'busy', {}, io.BytesIO(b'{}'))
        got, _text = self.call(urlopen)
        self.assertEqual(got, [(None, 'deepseek-flash')] * len(sent))
        self.assertEqual(len(sent), 3)

    def test_a_read_timeout_is_one_row_but_no_connection_is_none(self):
        sent = []
        def timeout(req, timeout=None):
            sent.append(req)
            raise TimeoutError('timed out')
        self.assertEqual(self.call(timeout)[0], [(None, 'deepseek-flash')] * len(sent))
        self.assertTrue(sent)
        def refused(req, timeout=None):
            raise urllib.error.URLError(ConnectionRefusedError('refused'))
        self.assertEqual(self.call(refused)[0], [])

    def test_a_stream_cut_off_after_its_usage_keeps_that_receipt(self):
        sent = []
        class Broken(Answer):
            def __iter__(self):
                yield f'data: {json.dumps({"model": "deepseek-flash", "choices": [], "usage": DEEPSEEK_USAGE})}\n'.encode('utf-8')
                raise ConnectionResetError('reset')
        got, _text = self.call(lambda req, timeout=None: sent.append(req) or Broken(events=[]), on_text=lambda _t: None)
        self.assertEqual(got, [(DEEPSEEK_USAGE, 'deepseek-flash')] * len(sent))
        self.assertTrue(sent)

    def test_an_answer_it_cannot_read_still_hands_its_receipt_on(self):
        got, text = self.call(lambda req, timeout=None: Answer({'usage': DEEPSEEK_USAGE, 'choices': []}))
        self.assertIn('看不懂', text)
        self.assertEqual(got, [(DEEPSEEK_USAGE, 'deepseek-flash')])

    def test_a_url_error_after_response_keeps_the_received_usage(self):
        sent = []
        class Broken(Answer):
            def __iter__(self):
                yield f'data: {json.dumps({"usage": DEEPSEEK_USAGE, "choices": []})}\n'.encode('utf-8')
                raise urllib.error.URLError(ConnectionResetError('reset'))
        got, _text = self.call(lambda req, timeout=None: sent.append(req) or Broken(events=[]), on_text=lambda _t: None)
        self.assertEqual(got, [(DEEPSEEK_USAGE, 'deepseek-flash')] * len(sent))
        self.assertTrue(sent)

    def test_stopped_while_waiting_is_one_row_and_the_late_answer_is_not_a_second(self):
        cancelled, arrived = threading.Event(), threading.Event()
        def slow(req, timeout=None):
            cancelled.set()
            time.sleep(.5)  # the window stops her while the service is still answering
            arrived.set()
            return Answer({'usage': DEEPSEEK_USAGE, 'choices': [{'message': {'content': '好'}}]})
        got, text = self.call(slow, cancelled)
        self.assertEqual(text, '已停止。')
        arrived.wait(5)
        time.sleep(.1)
        self.assertEqual(got, [(None, 'deepseek-flash')])

    def test_stopped_before_it_went_out_is_no_row(self):
        cancelled = threading.Event()
        cancelled.set()
        sent = []
        got, _text = self.call(lambda req, timeout=None: sent.append(req), cancelled)
        time.sleep(.1)
        self.assertEqual((sent, got), ([], []))


class CLIFailureTests(unittest.TestCase):
    """Review of 73: a CLI that started is one row however it ended (failed, stopped), never two."""
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        patcher = patch.object(paths, 'APP_DATA', self.root / 'appdata')
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ['FAKE_CLI_LOG'] = str(self.root / 'seen.json')

    def fake(self, provider):
        shim = self.root / f'{provider}.cmd'
        shim.write_text(f'@"{sys.executable}" "{HERE / "fake_cli.py"}" {provider} %*\r\n', encoding='utf-8')
        return CLIConnector(provider, exe=str(shim), model='asked', timeout=20)

    def test_a_failed_cli_is_one_row_without_a_receipt(self):
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider):
                got = []
                with self.assertRaises(RuntimeError):
                    self.fake(provider).send('FAIL', usage=lambda r, m: got.append((r, m)))
                self.assertEqual(got, [(None, 'asked')])

    def test_a_stopped_cli_is_one_row(self):
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider):
                got, cancelled = [], threading.Event()
                threading.Timer(1.5, cancelled.set).start()
                with self.assertRaises(RuntimeError) as caught:
                    self.fake(provider).send('SLEEP', cancelled, usage=lambda r, m: got.append((r, m)))
                self.assertEqual(str(caught.exception), '已停止。')
                self.assertEqual(got, [(None, 'asked')])

    def test_a_finished_cli_is_exactly_one_row(self):
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider):
                got = []
                self.fake(provider).send('你好', usage=lambda r, m: got.append((r, m)))
                self.assertEqual(len(got), 1)

    def test_text_only_codex_uses_exec_without_user_config(self):
        connector = self.fake('codex')
        connector.text_only = True
        self.assertEqual(connector.send('你好'), '收到：你好')
        seen = json.loads((self.root / 'seen.json').read_text(encoding='utf-8'))
        self.assertIn('exec', seen['args'])
        self.assertIn('--ignore-user-config', seen['args'])
        self.assertNotIn('app-server', seen['args'])

    def test_receipt_of_reads_a_cut_off_output(self):
        claude, codex = CLIConnector('claude', model='asked'), CLIConnector('codex', model='asked')
        self.assertEqual(claude.receipt_of('{"type": "assistant"', ''), (None, 'asked'))
        usage = {'input_tokens': 3, 'output_tokens': 1}
        out = json.dumps({'type': 'turn.completed', 'usage': usage})
        self.assertEqual(codex.receipt_of(out, 'model: gpt-x\n'), (usage, 'gpt-x'))


class CLITests(unittest.TestCase):
    def test_codex_usage_is_the_last_turn_completed(self):
        out = '\n'.join([json.dumps({'type': 'thread.started', 'thread_id': 't'}),
                         'not json',
                         json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'cached_input_tokens': 4, 'output_tokens': 2}}),
                         json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 30, 'cached_input_tokens': 12, 'output_tokens': 7}})])
        receipt = CLIConnector.codex_usage(out)
        self.assertEqual(receipt, {'input_tokens': 30, 'cached_input_tokens': 12, 'output_tokens': 7})
        self.assertEqual(usage_ledger.parse(receipt), {'hit': 12, 'miss': 18, 'output': 7})
        self.assertIsNone(CLIConnector.codex_usage(json.dumps({'type': 'thread.started'})))

    def test_claude_keeps_usage_model_usage_and_its_cost_as_they_came(self):
        data = {'type': 'result', 'result': '好', 'total_cost_usd': 0.01,
                'usage': {'input_tokens': 3, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 20, 'output_tokens': 9},
                'modelUsage': {'claude-x': {'inputTokens': 3, 'outputTokens': 9, 'cacheReadInputTokens': 100,
                                            'cacheCreationInputTokens': 20, 'costUSD': 0.01}}}
        receipt, model = CLIConnector.claude_usage(data)
        self.assertEqual(model, 'claude-x')
        self.assertEqual(receipt, {k: data[k] for k in ('usage', 'modelUsage', 'total_cost_usd')})
        self.assertEqual(usage_ledger.parse(receipt), {'hit': 100, 'miss': 23, 'output': 9})
        self.assertEqual(CLIConnector.claude_usage({'result': '好'}), (None, None))


def sse(*events):
    return io.BytesIO(b''.join(f'data: {json.dumps(e)}\n\n'.encode('utf-8') for e in events))


class GPTTests(unittest.TestCase):
    USAGE = {'input_tokens': 50, 'input_tokens_details': {'cached_tokens': 20}, 'output_tokens': 6}

    def test_failed_and_incomplete_responses_keep_receipts_before_raising(self):
        for reader in (chatgpt_signin._consume, chatgpt_signin._consume_items):
            for kind in ('response.failed', 'response.incomplete', 'error'):
                with self.subTest(reader=reader.__name__, kind=kind):
                    got = []
                    event = {'type': kind, 'response': {'model': 'gpt-a', 'usage': self.USAGE}}
                    with self.assertRaises(RuntimeError):
                        reader(sse(event), threading.Event(), usage=lambda r, m: got.append((r, m)), model='asked')
                    self.assertEqual(got, [(self.USAGE, 'gpt-a')])

    def test_both_readers_hand_on_the_usage_of_the_completed_response(self):
        done = {'type': 'response.completed', 'response': {'status': 'completed', 'model': 'gpt-a', 'usage': self.USAGE}}
        delta = {'type': 'response.output_text.delta', 'delta': '好'}
        got = []
        self.assertEqual(chatgpt_signin._consume(sse(delta, done), threading.Event(), lambda r, m: got.append((r, m)), 'asked'), '好')
        text, _items = chatgpt_signin._consume_items(sse(delta, done), threading.Event(), None, lambda r, m: got.append((r, m)), 'asked')
        self.assertEqual(text, '好')
        self.assertEqual(got, [(self.USAGE, 'gpt-a'), (self.USAGE, 'gpt-a')])
        self.assertEqual(usage_ledger.parse(self.USAGE), {'hit': 20, 'miss': 30, 'output': 6})

    def test_a_response_without_usage_is_still_one_receipt_named_with_the_asked_model(self):
        got = []
        chatgpt_signin._consume_items(sse({'type': 'response.completed', 'response': {}}), threading.Event(), None,
                                      lambda r, m: got.append((r, m)), 'asked')
        self.assertEqual(got, [(None, 'asked')])

    def test_a_broken_or_stopped_stream_is_one_receipt_without_usage(self):
        delta = {'type': 'response.output_text.delta', 'delta': '好'}
        for reader in (chatgpt_signin._consume, chatgpt_signin._consume_items):
            with self.subTest(reader=reader.__name__, how='broken'):
                got = []
                with self.assertRaises(RuntimeError):
                    reader(sse(delta), threading.Event(), usage=lambda r, m: got.append((r, m)), model='asked')
                self.assertEqual(got, [(None, 'asked')])
            with self.subTest(reader=reader.__name__, how='stopped'):
                got, cancelled = [], threading.Event()
                cancelled.set()
                with self.assertRaises(RuntimeError):
                    reader(sse(delta), cancelled, usage=lambda r, m: got.append((r, m)), model='asked')
                self.assertEqual(got, [(None, 'asked')])

    def test_a_status_it_refuses_after_completed_is_still_one_receipt(self):
        got = []
        done = {'type': 'response.completed', 'response': {'status': 'failed', 'usage': self.USAGE}}
        with self.assertRaises(RuntimeError):
            chatgpt_signin._consume(sse(done), threading.Event(), lambda r, m: got.append((r, m)), 'asked')
        self.assertEqual(got, [(self.USAGE, 'asked')])

    def test_refused_by_the_service_is_one_row_but_no_connection_is_none(self):
        for error, rows in ((urllib.error.HTTPError('u', 429, 'busy', {}, io.BytesIO(b'')), 1),
                            (TimeoutError('timed out'), 1),
                            (urllib.error.URLError(ConnectionRefusedError('refused')), 0)):
            with self.subTest(error=type(error).__name__):
                got = []
                opener = type('O', (), {'open': lambda self, *a, **k: (_ for _ in ()).throw(error)})
                with patch.object(chatgpt_signin, 'build_opener', lambda *a: opener()), \
                        patch.object(chatgpt_signin, '_access', lambda: 'token'), self.assertRaises(RuntimeError):
                    chatgpt_signin.respond('你好', 'gpt-a', threading.Event(), usage=lambda r, m: got.append((r, m)))
                self.assertEqual(got, [(None, 'gpt-a')] * rows)

    def test_gpt_http_400_omits_unknown_fields_and_raw_error_bodies(self):
        opaque = 'synthetic_private_value'
        cases = [
            (json.dumps({'error': {'code': opaque, 'param': 'input[0].' + opaque, 'message': opaque}}), ''),
            (json.dumps({'error': {'code': [opaque], 'param': {'text': opaque}}}), ''),
            ('<html>Bad Request: ' + opaque + '</html>', ''),
            (json.dumps({'error': {'code': None, 'param': 'reasoning.effort'}}), '出错字段：reasoning.effort。'),
            (json.dumps({'error': {'code': 'context_length_exceeded', 'param': opaque}}), '错误码：context_length_exceeded。'),
        ]
        for body, detail in cases:
            opener = unittest.mock.Mock()
            opener.open.side_effect = urllib.error.HTTPError('https://example.invalid', 400, 'Bad Request',
                                                              {'Authorization': opaque}, io.BytesIO(body.encode()))
            with self.subTest(detail=detail), patch.object(chatgpt_signin, 'build_opener', return_value=opener), \
                    self.assertRaises(chatgpt_signin._Reached) as error:
                chatgpt_signin._request('https://example.invalid', data={'input': opaque}, token=opaque)
            shown = str(error.exception)
            self.assertIn(detail or '服务端未提供可显示的错误码或字段。', shown)
            self.assertNotIn(opaque, shown)
            self.assertFalse(error.exception.retryable)

    def test_the_connector_passes_the_callback_only_when_given(self):
        seen = []
        fake = type('M', (), {'respond_with_tools': staticmethod(lambda *a, **o: seen.append(o) or '好')})
        conn = GPTConnector('gpt-a')
        conn._module = fake
        conn.send('你好')
        sink = lambda r, m: None
        conn.send('你好', usage=sink)
        self.assertNotIn('usage', seen[0])
        self.assertIs(seen[1]['usage'], sink)

    def test_rejected_login_refresh_is_not_a_model_call(self):
        got = []
        with patch.object(chatgpt_signin, '_access', side_effect=chatgpt_signin._Reached('登录刷新被拒')), \
                patch.object(chatgpt_signin, '_request') as request, self.assertRaises(RuntimeError):
            chatgpt_signin.respond('你好', 'gpt-a', threading.Event(), usage=lambda r, m: got.append((r, m)))
        request.assert_not_called()
        self.assertEqual(got, [])


class Paying(APIMember):
    """An API member that answers without a service and hands on one receipt per call, like the real _call."""
    def __init__(self, keys, fail_first=False):
        super().__init__('deepseek', 'DeepSeek', 'https://api.example.com', 'deepseek-flash', keys)
        self.fail_first = fail_first

    def send(self, prompt, cancelled=None, usage=None, **options):
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError('连接失败（network）：timed out')
        if usage is not None:
            usage(DEEPSEEK_USAGE, 'deepseek-flash')
        return '好的'


class PayingWithTimes(Paying):
    """A call that says, like the real one, which name it went out with and when; the service answers with a version."""
    def send(self, prompt, cancelled=None, usage=None, **options):
        if usage is not None:
            usage(DEEPSEEK_USAGE, 'DeepSeek-V4.1-Flash-1017', sent='deepseek-flash', at='2026-11-09T10:00:00+08:00')
        return '好的'


class TieredRoundTests(Base):
    def test_a_round_keeps_the_name_sent_the_name_served_and_the_tier(self):
        chat = self.make({'deepseek': PayingWithTimes(KeyStore(self.root / 'accounts'))}, project=False)
        with patch.object(usage_ledger, 'tier_of', return_value=('peak', '测试用：不按真实时刻')):
            chat.send('你好')  # the wall clock would otherwise pick the tier of the receipt as well
        row, = usage_ledger.rows(chat.net.db)
        self.assertEqual((row['model'], row['served']), ('deepseek-flash', 'DeepSeek-V4.1-Flash-1017'))
        self.assertEqual(row['at'], '2026-11-09T10:00:00+08:00')  # 发出去的时刻，不是写账的时刻
        self.assertEqual(row['amount'], round((35 * 2.0 + 39 * 8.0) / 1_000_000, 6))  # 高峰价
        self.assertEqual((row['price']['tier'], row['missing']), ('peak', []))


class LedgerTests(Base):
    def test_gpt_http_400_records_safe_diagnostics_for_the_failure_card(self):
        chat = self.make({'gpt': GPTConnector('gpt-a')}, project=False)
        secret, private = 'synthetic-token-never-log', '这句假聊天只在服务端错误原文里'
        field = 'input[7].content[1].image_url'
        body = {'error': {'type': 'invalid_request_error', 'code': 'invalid_image_format',
                          'param': field, 'message': f'{private} {secret}'}, 'input': private}
        opener = unittest.mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError('https://example.invalid', 400, 'Bad Request',
                                                          {'Authorization': secret}, io.BytesIO(json.dumps(body).encode()))
        events = []
        chat.on_event = lambda kind, data: events.append((kind, data))
        with patch.object(chatgpt_signin, '_access', return_value=secret), \
                patch.object(chatgpt_signin, 'build_opener', return_value=opener):
            result = chat.send('测试错误回执', targets=['gpt'])['gpt']
        opener.open.assert_called_once()
        row, = chat.recent_errors()
        failure = json.loads(progress.get(chat.net, result['execution_id'])['metadata'])['error']
        notice, = [payload['text'] for kind, payload in events if kind == 'error']
        self.assertEqual(failure, row['text'])
        self.assertEqual(notice, failure)
        for bit in ('HTTP 400', '错误码：invalid_image_format', '出错字段：' + field):
            self.assertIn(bit, failure)
        for bit in (secret, private, '请检查登录授权', '额度'):
            self.assertNotIn(bit, failure)
        receipt, = usage_ledger.rows(chat.net.db)
        self.assertIsNone(receipt['receipt'])

    def test_a_round_writes_one_row_per_call_with_the_round_kind(self):
        chat = self.make({'deepseek': Paying(KeyStore(self.root / 'accounts'))}, project=False)
        turn = chat.net.turn
        chat.send('你好')
        rows = usage_ledger.rows(chat.net.db)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row['member'], row['billing'], row['kind'], row['retry'], row['model']),
                         ('deepseek', 'api', 'chat', False, 'deepseek-flash'))
        self.assertEqual((row['hit'], row['miss'], row['output']), (0, 35, 39))
        stats = chat.net.db.execute("SELECT turn FROM round_stats WHERE member='deepseek'").fetchall()
        self.assertEqual([row['turn']], [s[0] for s in stats])  # the same turn as the round's statistics
        self.assertGreaterEqual(row['turn'], turn)
        self.assertEqual(json.loads(row['receipt']), DEEPSEEK_USAGE)

    def test_the_call_after_a_disconnect_is_marked_a_retry(self):
        chat = self.make({'deepseek': Paying(KeyStore(self.root / 'accounts'), fail_first=True)}, project=False)
        chat.retry_waits = [0]
        chat.send('你好')
        self.assertEqual([r['retry'] for r in usage_ledger.rows(chat.net.db)], [True])

    def test_a_member_without_billing_gets_no_callback(self):
        seen = []
        class Plain:
            label = 'X'
            def send(self, prompt, cancelled=None, **options):
                seen.append(options)
                return '好的'
            def status(self):
                return True, ''
        chat = self.make({'x': Plain()}, project=False)
        chat.send('你好')
        self.assertTrue(seen)
        self.assertTrue(all('usage' not in o for o in seen))

    def test_a_ledger_that_cannot_write_never_stops_the_answer(self):
        chat = self.make({'deepseek': Paying(KeyStore(self.root / 'accounts'))}, project=False)
        with patch.object(usage_ledger, 'record', side_effect=RuntimeError('磁盘满了')):
            results = chat.send('你好')
        self.assertIn('deepseek', results)
        self.assertNotIn('error', results['deepseek'])

    def test_the_raw_rows_are_for_developer_mode_only_newest_first(self):
        chat = self.make({'deepseek': Paying(KeyStore(self.root / 'accounts'))}, project=False)
        chat.net.set_setting('dev_mode', 0)
        with self.assertRaises(ValueError):
            chat.recent_usage()
        chat.net.set_setting('dev_mode', 1)
        self.assertEqual(chat.recent_usage(), [])  # an empty ledger (never written yet) reads as no rows
        chat.send('你好')
        chat.send('再来一句')
        rows = chat.recent_usage(1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], max(r['id'] for r in usage_ledger.rows(chat.net.db)))
        self.assertEqual(json.loads(rows[0]['receipt']), DEEPSEEK_USAGE)


if __name__ == '__main__':
    unittest.main()
