"""Offline checks for the shared shell, in both supported wire formats."""
import copy
import io
import json
import pathlib
import tempfile
import threading
import unittest
from unittest.mock import patch

from memorynet import chatgpt_signin
from memorynet.gpt_tools import CHANGE_STEPS, ProjectTools, RequestFailure, http_failure, request_with_retry, tool_loop
from memorynet.members import APIMember
from memorynet.notes import take_question_card


def reply(responses, calls=(), text=''):
    if responses:
        return text, [{'type': 'function_call', 'call_id': str(i), 'name': name, 'arguments': args}
                      for i, (name, args) in enumerate(calls)]
    return {'content': text, 'tool_calls': [
        {'id': str(i), 'function': {'name': name, 'arguments': args}} for i, (name, args) in enumerate(calls)]}


class SharedLoopTests(unittest.TestCase):
    def test_a_handoff_receipt_does_not_erase_an_authored_question_card(self):
        payload = {'题': [{'问': '先做哪一项？', '选项': ['补实测', '先审代码']}]}
        first = '<答题卡>' + json.dumps(payload, ensure_ascii=False) + '</答题卡>'
        latest = first.replace('先做哪一项？', '最后怎么定？')
        receipt = '已经登记好，等你选择。'
        for responses in (False, True):
            for final, registered, expected in ((receipt, True, '先做哪一项？'),
                                                (receipt + latest, True, '最后怎么定？'),
                                                (receipt + '<答题卡>坏格式</答题卡>', True, None),
                                                (receipt, False, None)):
                with self.subTest(responses=responses, final=final, registered=registered):
                    turns = iter([reply(responses, [('handoff', '{}')], first), reply(responses, text=final)])
                    result = tool_loop([], lambda _: next(turns), threading.Event(),
                                       lambda *_: '已登记交接' if registered else '错误：不能交接。', responses=responses)
                    shown, card = take_question_card(result)
                    self.assertEqual(shown, receipt)
                    self.assertEqual(card[0]['question'] if card else None, expected)

    def test_a_handoff_receipt_does_not_erase_the_words_written_beside_it(self):
        card = '<答题卡>' + json.dumps({'题': [{'问': '上限怎么定？', '选项': ['6000', '不动']}]}, ensure_ascii=False) + '</答题卡>'
        analysis = '我把 fish-soul 的源码翻出来了，结论如下。'
        receipt = '已经登记好，等你选择。'
        for responses in (False, True):
            for final, registered, expected in ((receipt, True, analysis + '\n\n' + receipt),
                                                (analysis + '\n补一句。', True, analysis + '\n补一句。'),
                                                (receipt, False, receipt)):
                with self.subTest(responses=responses, final=final, registered=registered):
                    turns = iter([reply(responses, [('handoff', '{}')], analysis + '\n\n' + card),
                                  reply(responses, text=final)])
                    result = tool_loop([], lambda _: next(turns), threading.Event(),
                                       lambda *_: '已登记交接' if registered else '错误：不能交接。', responses=responses)
                    shown, kept = take_question_card(result)
                    self.assertEqual(shown, expected)
                    self.assertEqual(bool(kept), registered)
        # Codex 2026-12-02: only the visible words come back; an action block beside the handoff is not read twice.
        for responses in (False, True):
            with self.subTest(responses=responses, tags=True):
                turns = iter([reply(responses, [('handoff', '{}')], analysis + '\n<记忆>[{"内容":"虚构"}]</记忆>'),
                              reply(responses, text=receipt)])
                result = tool_loop([], lambda _: next(turns), threading.Event(), lambda *_: '已登记交接',
                                   responses=responses)
                self.assertEqual(result, analysis + '\n\n' + receipt)
        # Words beside an earlier tool step are not carried past later work.
        turns = iter([reply(False, [('handoff', '{}')], analysis), reply(False, [('read_file', '{}')], '再看一眼'),
                      reply(False, text='完成')])
        self.assertEqual(tool_loop([], lambda _: next(turns), threading.Event(), lambda *_: '已登记交接'), '完成')

    def test_identical_file_result_stays_in_context_once_but_changed_content_is_sent(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                history = []
                args = json.dumps({'path': 'panel/index.html', 'start_line': 1220})
                steps = iter([reply(responses, [('read_file', args)])] * 3 + [reply(responses, text='完成')])
                raw = iter(['原文' * 2500, '原文' * 2500, '修改' * 2500])
                answer = tool_loop(history, lambda _: next(steps), threading.Event(),
                                   lambda *a: next(raw), responses=responses)
                self.assertEqual(answer, '完成')
                key = 'output' if responses else 'content'
                outputs = [item[key] for item in history
                           if item.get('role') == 'tool' or item.get('type') == 'function_call_output']
                self.assertEqual(outputs[0], '原文' * 2500)
                self.assertIn('与前一次完全一致', outputs[1])
                self.assertLess(len(outputs[1]), 100)
                self.assertIn('修改' * 2500, outputs[2])

    def test_both_formats_execute_once_and_return_results_before_wrap_up(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                history, seen, ran = [{'role': 'user', 'content': '做事'}], [], []

                def request(no_tools):
                    seen.append((no_tools, copy.deepcopy(history)))
                    return reply(responses, [('write_file', '{"path":"a"}')], '完成' if no_tools else '')

                result = tool_loop(history, request, threading.Event(),
                                   lambda *call: ran.append(call) or '已写入 a', responses=responses, max_steps=1)
                self.assertIn('完成', result)
                self.assertEqual(ran, [('write_file', '{"path":"a"}')])
                self.assertTrue(seen[-1][0])
                self.assertIn('已写入 a', str(seen[-1][1]))

    def test_reasoning_and_images_survive_the_round_trip(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                history, seen = [], []
                first = reply(responses, [('read_file', '{}')])
                if responses:
                    first[1].insert(0, {'type': 'reasoning', 'encrypted_content': 'kept'})
                else:
                    first['reasoning_content'] = 'kept'

                def request(no_tools):
                    seen.append(copy.deepcopy(history))
                    return first if len(seen) == 1 else reply(responses, text='读完了')

                self.assertEqual(tool_loop(history, request, threading.Event(), lambda *a: '内容',
                                           responses=responses, capture=lambda: [{'role': 'user', 'content': '截图'}]), '读完了')
                self.assertIn('kept', str(seen[-1]))
                self.assertEqual(seen[-1][-1]['content'], '截图')


class RetryTests(unittest.TestCase):
    def test_api_retry_keeps_one_file_edit_and_one_receipt_per_attempt(self):
        import urllib.error
        sent, got = [], []
        messages = [reply(False, [('write_file', '{"path":"a.txt","content":"内容"}')]), None,
                    reply(False, text='完成')]
        class Answer(io.BytesIO):
            headers = {'Content-Type': 'application/json'}
        def open_request(req, **kwargs):
            sent.append(json.loads(req.data))
            if len(sent) == 2:
                raise urllib.error.HTTPError(req.full_url, 503, 'busy', {'Retry-After': '0'}, io.BytesIO(b'{}'))
            body = {'model': 'test', 'usage': {'total_tokens': len(sent)},
                    'choices': [{'message': messages[len(sent) - 1]}]}
            return Answer(json.dumps(body).encode('utf-8'))
        member = APIMember('test', '测试', 'https://example.invalid', 'test', type('Keys', (), {'load': lambda *a: 'fake'})())
        with tempfile.TemporaryDirectory(prefix='leswi-shell-') as folder, \
                patch('urllib.request.urlopen', open_request), \
                patch.object(ProjectTools, 'write_file', autospec=True, side_effect=ProjectTools.write_file) as write:
            self.assertEqual(member.send('做事', project=folder, usage=lambda *a: got.append(a)), '完成')
            self.assertEqual(write.call_count, 1)
            self.assertEqual((pathlib.Path(folder) / 'a.txt').read_text(encoding='utf-8'), '内容')
        self.assertEqual(sent[1], sent[2])
        self.assertEqual(got, [({'total_tokens': 1}, 'test'), (None, 'test'), ({'total_tokens': 3}, 'test')])

    def test_responses_retry_keeps_one_file_edit_and_one_receipt_per_attempt(self):
        import urllib.error
        sent, got, bodies = [], [], []
        def stream(*events):
            return io.BytesIO(''.join('data: ' + json.dumps(e) + '\n\n' for e in events).encode('utf-8'))
        def open_request(req, **kwargs):
            sent.append(json.loads(req.data))
            if len(sent) == 2:
                body = io.BytesIO(b'{}')
                bodies.append(body)
                raise urllib.error.HTTPError(req.full_url, 429, 'busy', {'Retry-After': '0'}, body)
            done = {'type': 'response.completed', 'response': {'status': 'completed', 'model': 'test',
                                                              'usage': {'total_tokens': len(sent)}}}
            if len(sent) == 1:
                return stream({'type': 'response.output_item.done', 'item': {
                    'type': 'function_call', 'name': 'write_file', 'call_id': 'one',
                    'arguments': '{"path":"a.txt","content":"内容"}'}}, done)
            return stream({'type': 'response.output_text.delta', 'delta': '完成'}, done)
        opener = unittest.mock.Mock()
        opener.open.side_effect = open_request
        with tempfile.TemporaryDirectory(prefix='leswi-shell-') as folder, \
                patch.object(chatgpt_signin, '_access', return_value='fake'), \
                patch.object(chatgpt_signin, 'build_opener', return_value=opener), \
                patch.object(ProjectTools, 'write_file', autospec=True, side_effect=ProjectTools.write_file) as write:
            tools = ProjectTools(folder, commands=True)
            self.assertEqual(chatgpt_signin.respond_with_tools('做事', 'test', threading.Event(), run_tool=tools.run,
                                                              usage=lambda *a: got.append(a)), '完成')
            self.assertEqual(write.call_count, 1)
            self.assertEqual((pathlib.Path(folder) / 'a.txt').read_text(encoding='utf-8'), '内容')
        self.assertEqual(sent[1], sent[2])
        self.assertTrue(bodies[0].closed)
        self.assertEqual(got, [({'total_tokens': 1}, 'test'), (None, 'test'), ({'total_tokens': 3}, 'test')])

    def test_incomplete_stream_never_executes_partial_tool_calls(self):
        calls = {'type': 'response.output_item.done', 'item': {'type': 'function_call', 'name': 'write_file',
                                                               'call_id': 'partial', 'arguments': '{}'}}
        stream = io.BytesIO(('data: ' + json.dumps(calls) + '\n\n').encode('utf-8'))
        with self.assertRaises(RequestFailure) as error:
            chatgpt_signin._consume_items(stream, threading.Event())
        self.assertTrue(error.exception.retryable)
        partial = io.BytesIO(b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"partial","function":{"name":"write_file","arguments":"{}"}}]}}]}\n')
        with self.assertRaises(RequestFailure) as error:
            APIMember.read_stream(partial, None, threading.Event())
        self.assertTrue(error.exception.retryable)

    def test_retried_stream_does_not_duplicate_partial_text(self):
        shown, attempts = [], []
        def request(no_tools, emit):
            attempts.append(1)
            if emit:
                emit('部分')
            if len(attempts) == 1:
                raise RequestFailure('中断', retryable=True, retry_after=0)
            return reply(False, text='完整答复')
        self.assertEqual(tool_loop([], request, threading.Event(), on_text=shown.append), '完整答复')
        self.assertEqual(shown, ['部分'])

    def test_only_failed_request_is_retried_in_both_formats(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                history, seen, ran = [], [], []

                def request(no_tools):
                    seen.append(copy.deepcopy(history))
                    if len(seen) == 1:
                        return reply(responses, [('write_file', '{}')])
                    if len(seen) == 2:
                        raise RequestFailure('服务忙', retryable=True, retry_after=0)
                    return reply(responses, text='完成')

                self.assertEqual(tool_loop(history, request, threading.Event(), lambda *a: ran.append(a) or '已写入',
                                           responses=responses), '完成')
                self.assertEqual(len(ran), 1)
                self.assertEqual(seen[1], seen[2])

    def test_bounded_retries_backoff_and_stop(self):
        cancelled = threading.Event()
        failure = RequestFailure('稍后再试', retryable=True)
        with patch.object(cancelled, 'wait', return_value=False) as wait:
            calls = []
            def request():
                calls.append(1)
                raise failure
            with self.assertRaises(RequestFailure):
                request_with_retry(request, cancelled)
            self.assertEqual(len(calls), 3)
            self.assertEqual([c.args[0] for c in wait.call_args_list], [1, 2])
        with patch.object(cancelled, 'wait', return_value=True), self.assertRaisesRegex(RuntimeError, '已停止'):
            request_with_retry(request, cancelled)
        self.assertEqual(len(calls), 4)

    def test_http_classification_and_retry_after(self):
        for code in (401, 402, 403, 404):
            self.assertFalse(http_failure('拒绝', code).retryable)
        for code in (429, 500, 502, 503):
            failure = http_failure('忙', code, {'Retry-After': '5'})
            self.assertTrue(failure.retryable)
            self.assertEqual(failure.retry_after, 5)
        self.assertFalse(http_failure('额度不足', 429, body='{"error":{"code":"insufficient_quota"}}').retryable)

    def test_transport_adapters_preserve_retry_metadata_and_receipts(self):
        import io
        import urllib.error
        member = APIMember('test', '测试', 'https://example.invalid', 'test', type('Keys', (), {'load': lambda *a: 'fake'})())
        def busy(req, **kwargs):
            raise urllib.error.HTTPError(req.full_url, 503, 'busy', {'Retry-After': '0'}, io.BytesIO(b'{}'))
        with patch('urllib.request.urlopen', busy), self.assertRaises(RequestFailure) as error:
            member._call({'model': 'test'}, threading.Event())
        self.assertTrue(error.exception.retryable)
        self.assertEqual(error.exception.retry_after, 0)
        got = []
        with patch.object(chatgpt_signin, '_access', return_value='fake'), \
                patch.object(chatgpt_signin, '_request', side_effect=chatgpt_signin._Reached('忙', retryable=True)), \
                self.assertRaises(RequestFailure):
            chatgpt_signin._sent('https://example.invalid', {}, lambda *a: got.append(a), 'test')
        self.assertEqual(got, [(None, 'test')])


class RepetitionTests(unittest.TestCase):
    def test_repeated_real_test_runs_reset_the_counter(self):
        import subprocess
        with tempfile.TemporaryDirectory(prefix='leswi-shell-') as folder:
            tools, seen = ProjectTools(folder, commands=True), []
            def popen(*args, **kwargs):
                kwargs['stdout'].write(b'Ran 2 tests in 0.01s\nOK\n')
                proc = unittest.mock.Mock()
                proc.wait.return_value = 0
                return proc
            def request(no_tools):
                seen.append(no_tools)
                if len(seen) == 7:
                    return reply(False, text='完成')
                return reply(False, [('run_command', '{"command":"python -B -m unittest tests.test_x"}')])
            with patch.object(subprocess, 'Popen', popen):
                self.assertEqual(tool_loop([], request, threading.Event(), tools.run), '完成')
            self.assertEqual(seen, [False] * 7)

    def test_warn_then_wrap_up_without_running_fourth_or_remaining_calls(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                history, seen, ran = [], [], []
                args = ['{"path":"a","start_line":1}', '{"start_line":1, "path":"a"}']
                def request(no_tools):
                    seen.append((no_tools, copy.deepcopy(history)))
                    if no_tools:
                        return reply(responses, [('write_file', '{}')], text='卡在重复读取，已停止。')
                    calls = [('read_file', args[len(seen) % 2])]
                    if len(seen) == 4:
                        calls.append(('write_file', '{}'))
                    return reply(responses, calls)
                result = tool_loop(history, request, threading.Event(), lambda *a: ran.append(a) or '内容',
                                   responses=responses, max_steps=20)
                self.assertEqual(len(ran), 3)
                self.assertIn('再次重复', str(seen[3][1]))
                self.assertIn('卡在重复读取', result)
                self.assertTrue(seen[-1][0])
                outputs = [i for i in seen[-1][1] if i.get('role') == 'tool' or i.get('type') == 'function_call_output']
                self.assertEqual(len(outputs), 5)

    def test_actual_changes_reset_but_noop_writes_and_failed_edits_do_not(self):
        with tempfile.TemporaryDirectory(prefix='leswi-shell-') as folder:
            tools = ProjectTools(folder, commands=True)
            self.assertIn('已写入', tools.run('write_file', '{"path":"a","content":"x"}'))
            self.assertTrue(tools.made_progress)
            tools.run('write_file', '{"path":"a","content":"x"}')
            self.assertFalse(tools.made_progress)
            tools.run('replace_in_file', '{"path":"a","old":"missing","new":"z"}')
            self.assertFalse(tools.made_progress)
            tools.run('replace_in_file', '{"path":"a","old":"x","new":"y"}')
            self.assertTrue(tools.made_progress)
            for responses in (False, True):
                history, steps = [], []
                def request(no_tools):
                    steps.append(1)
                    if len(steps) > 6:
                        return reply(responses, text='完成')
                    args = json.dumps({'path': 'progress', 'content': str(len(steps))})
                    return reply(responses, [('read_file', '{"path":"a"}')] * 3 + [('write_file', args)])
                self.assertEqual(tool_loop(history, request, threading.Event(), tools.run, responses=responses), '完成')

    def test_only_direct_test_commands_with_a_summary_count_as_progress(self):
        import subprocess
        with tempfile.TemporaryDirectory(prefix='leswi-shell-') as folder:
            tools = ProjectTools(folder, commands=True)
            def popen(*args, **kwargs):
                kwargs['stdout'].write(b'Ran 2 tests in 0.01s\nOK\n')
                proc = unittest.mock.Mock()
                proc.wait.return_value = 0
                return proc
            with patch.object(subprocess, 'Popen', popen):
                for command, expected in [
                    ('python -B -m unittest tests.test_x', True),
                    ('& "C:\\Python\\python.exe" -B -m unittest tests.test_x', True),
                    ('Write-Output pytest', False), ('echo -m unittest', False),
                    ('python -m unittest; echo ok', False), ('Get-Date', False)]:
                    tools.run('run_command', json.dumps({'command': command}))
                    self.assertEqual(tools.made_progress, expected, command)

    def test_stop_between_calls_prevents_the_next_tool(self):
        cancelled, ran = threading.Event(), []
        def run(*args):
            ran.append(args)
            cancelled.set()
            return '完成'
        with self.assertRaisesRegex(RuntimeError, '已停止'):
            tool_loop([], lambda no_tools: reply(False, [('read_file', '{}')] * 2), cancelled, run)
        self.assertEqual(len(ran), 1)


class CompactionTests(unittest.TestCase):
    def test_image_and_encrypted_reasoning_wire_lengths_are_not_text_tokens(self):
        for responses in (False, True):
            image = {'type': 'input_image', 'image_url': 'data:image/png;base64,' + 'A' * 400000}
            history = [{'role': 'user', 'content': [{'type': 'input_text', 'text': '看图'}, image]},
                       {'type': 'reasoning', 'encrypted_content': 'A' * 400000}]
            self.assertEqual(tool_loop(history, lambda _: reply(responses, text='完成'), threading.Event(),
                                       responses=responses, model='gpt-4o'), '完成')
            self.assertEqual(history[0]['content'][1], image)

    def test_an_exhausted_opening_does_not_grant_an_extra_window(self):
        for responses in (False, True):
            history = [{'role': 'user', 'content': '记' * 156907}]
            seen = []
            def request(no_tools):
                seen.append(copy.deepcopy(history))
                if len(seen) > 7:
                    return reply(responses, text='完成')
                return reply(responses, [('read_file', json.dumps({'path': str(len(seen))}))])
            # No model: exercise a deliberately exhausted budget, independent of the production fallback size.
            with patch('memorynet.gpt_tools.SWELL_AT', 120_000):
                tool_loop(history, request, threading.Event(), lambda *a: '正文' * 1500, responses=responses)
            key = 'output' if responses else 'content'
            outputs = [i[key] for i in seen[-1] if i.get('role') == 'tool' or i.get('type') == 'function_call_output']
            self.assertIn('之前读过', outputs[0])
            self.assertTrue(all('正文' in text for text in outputs[-4:]))

    def test_large_opening_does_not_trigger_compaction_before_tools_fill_the_room(self):
        for responses in (False, True):
            history = [{'role': 'user', 'content': '记忆和聊天。' * 26000}]
            seen = []
            def request(no_tools):
                seen.append(copy.deepcopy(history))
                if len(seen) > 9:
                    return reply(responses, text='完成')
                return reply(responses, [('read_file', json.dumps({'path': str(len(seen))}))])
            tool_loop(history, request, threading.Event(), lambda *a: '正文' * 1500,
                      responses=responses, model='deepseek-v4-pro')
            self.assertNotIn('之前读过', str(seen))

    def test_oversized_opening_never_reaches_the_provider(self):
        for responses in (False, True):
            history = [{'role': 'user', 'content': '记' * 1048577}]
            with self.assertRaisesRegex(RuntimeError, '上下文.*过大'), \
                    patch('memorynet.gpt_tools.request_with_retry') as request:
                tool_loop(history, request, threading.Event(), responses=responses, model='deepseek-flash')
            request.assert_not_called()
        # An unlisted model's folding fallback is not a claim about its actual context limit.
        self.assertEqual(tool_loop([{'role': 'user', 'content': '记' * 156907}],
                                   lambda _: reply(False, text='完成'), threading.Event(), model='unlisted'), '完成')

    def test_recent_results_that_cannot_be_folded_cannot_overflow_a_known_model(self):
        for responses in (False, True):
            from memorynet.gpt_tools import swell_at
            budget = swell_at('deepseek-flash')
            history, sent = [{'role': 'user', 'content': '记' * (budget - 15000)}], []
            def request(no_tools):
                sent.append(copy.deepcopy(history))
                return reply(responses, [('read_file', json.dumps({'path': str(len(sent))}))])
            with self.assertRaisesRegex(RuntimeError, '上下文.*过大'):
                tool_loop(history, request, threading.Event(), lambda *a: '文' * 8000,
                          responses=responses, model='deepseek-flash')
            self.assertTrue(sent)
            self.assertTrue(all(len(json.dumps(h, ensure_ascii=False)) <= budget for h in sent))

    def test_old_large_results_are_slimmed_once_the_history_is_nearly_full(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                history, seen, ran = [], [], []
                swell = patch('memorynet.gpt_tools.SWELL_AT', 20000)  # a small history standing in for a nearly full one
                swell.start()
                self.addCleanup(swell.stop)
                def request(no_tools):
                    seen.append(copy.deepcopy(history))
                    if len(seen) > 12:
                        return reply(responses, text='完成')
                    name = 'read_file' if len(seen) % 2 else 'run_command'
                    args = {'path': f'file{len(seen)}.py', 'start_line': 2, 'end_line': 99} if name == 'read_file' else {
                        'command': f'Get-Content file{len(seen)}.py'}
                    return reply(responses, [(name, json.dumps(args))])
                def run(name, args):
                    ran.append(name)
                    return ('退出码 0\n' if name == 'run_command' else '') + '大' * 8000
                self.assertEqual(tool_loop(history, request, threading.Event(), run, responses=responses), '完成')
                key = 'output' if responses else 'content'
                def outputs(items):
                    return [i for i in items if i.get('type') == 'function_call_output' or i.get('role') == 'tool']
                before, after = outputs(seen[7]), outputs(seen[9])
                self.assertTrue(all(len(i[key]) >= 8000 for i in before[3:]))  # the last four rounds stay exact
                self.assertTrue(all(len(i[key]) < 1000 for i in before[:3]))  # earlier ones are one line now
                self.assertTrue(all(len(i[key]) < 1000 for i in after[:5]))
                self.assertTrue(all(len(i[key]) >= 8000 for i in after[5:]))
                self.assertIn('file1.py', after[0][key])
                self.assertIn('第 2 行至 99', after[0][key])
                self.assertIn('8000 字、24000 字节', after[0][key])
                self.assertIn('Get-Content file2.py', after[1][key])
                self.assertIn('退出码 0', after[1][key])
                self.assertEqual(after[:4], outputs(seen[10])[:4])
                id_key = 'call_id' if responses else 'tool_call_id'
                self.assertEqual([i[id_key] for i in before], [i[id_key] for i in after[:7]])
                self.assertEqual(len(ran), 12)

    def test_errors_writes_and_small_results_keep_their_full_text(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                history, steps = [], []
                def request(no_tools):
                    steps.append(1)
                    if len(steps) > 12:
                        return reply(responses, text='完成')
                    return reply(responses, [('read_file', json.dumps({'path': str(len(steps))})),
                                             ('write_file', '{}'), ('run_command', '{}')])
                def run(name, args):
                    return '小结果' if name == 'read_file' else ('已写入' if name == 'write_file' else '退出码 1\n') + '错' * 8000
                tool_loop(history, request, threading.Event(), run, responses=responses)
                self.assertNotIn('之前', str(history))


class LimitTests(unittest.TestCase):
    def test_150_round_insurance_cap_still_requests_a_tool_free_report(self):
        for responses in (False, True):
            with self.subTest(responses=responses):
                seen, ran = [], []
                def request(no_tools):
                    seen.append(no_tools)
                    return reply(responses, [('read_file', json.dumps({'path': str(len(seen))}))], '完成' if no_tools else '')
                result = tool_loop([], request, threading.Event(), lambda *a: ran.append(a) or '内容',
                                   responses=responses, max_steps=CHANGE_STEPS)
                self.assertIn('用满 150 轮', result)
                self.assertEqual(len(ran), 150)
                self.assertEqual(seen, [False] * 150 + [True])

    def test_both_adapters_use_shared_change_cap_even_with_legacy_caller(self):
        with tempfile.TemporaryDirectory(prefix='leswi-shell-') as folder:
            runner = ProjectTools(folder, commands=True)
            with patch.object(chatgpt_signin, 'tool_loop', return_value='完成') as loop:
                chatgpt_signin.respond_with_tools('做事', 'test', threading.Event(), run_tool=runner.run, max_steps=60)
                self.assertEqual(loop.call_args.kwargs['max_steps'], 150)
                self.assertEqual(loop.call_args.kwargs['model'], 'test')
            with patch('memorynet.gpt_tools.tool_loop', return_value='完成') as loop:
                APIMember('test', '测试', 'https://example.invalid', 'test', None).send('做事', project=folder)
                self.assertEqual(loop.call_args.kwargs['max_steps'], 150)
    def test_early_results_are_slimmed_only_when_the_history_is_nearly_full(self):
        # 2026-11-06: slimming on a low threshold broke the cache every time it fired; it now waits for a nearly
        # full history and leaves the last four rounds alone.
        def finish_round(swell_at):
            history, snapshots = [{'role': 'user', 'content': '长活'}], []

            def request(no_tools):
                snapshots.append(copy.deepcopy(history))
                if no_tools:
                    return reply(False, text='收尾')
                return reply(False, [('read_file', json.dumps({'path': f'f{len(snapshots)}.py'}))])

            with patch('memorynet.gpt_tools.SWELL_AT', swell_at):
                tool_loop(history, request, threading.Event(), lambda *call: '行。' * 1200, max_steps=6)
            return snapshots[-1]

        self.assertNotIn('之前读过', str(finish_round(10 ** 9)))  # plenty of room: nothing is touched
        slimmed = finish_round(3000)
        self.assertEqual(str(slimmed).count('之前读过 f1.py'), 1)  # the first round only
        self.assertGreaterEqual(str(slimmed).count('行。'), 1200 * 4)  # the last four rounds stay exact


if __name__ == '__main__':
    unittest.main()
