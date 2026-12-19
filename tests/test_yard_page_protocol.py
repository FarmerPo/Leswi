"""One callback channel and one deadline; isolated HTTP servers, browser profiles and process trees."""
import base64
import contextlib
import http.client
import importlib
import io
import os
import http.server
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from memorynet.paths import find_edge
from tests import yard_server
from tests.edge_flags import HEADLESS


class YardPageProtocolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='leswi-yard-protocol-')
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        self.state = yard_server.handler(self.root, self.root / 'cache')
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), self.state)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.state.finished.set()
        self.state.release()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    def post(self, value):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            conn.request('POST', '/test-done', json.dumps(value, ensure_ascii=False).encode('utf-8'))
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def test_callback_keeps_long_unicode_and_the_first_result(self):
        text = 'FAILED: 中文 < & > "\n' + 'stack frame\n' * 2000
        self.assertEqual(self.post({'result': text, 'stage': '测试阶段', 'ready': 12, 'end': 99}), 200)
        self.assertTrue(self.state.finished.wait(2))
        self.assertEqual(self.state.marks['page']['result'], text)
        self.assertEqual(self.post({'result': 'OK'}), 200)
        self.assertEqual(self.state.marks['page']['result'], text)
        self.assertIn(text, yard_server.page_diagnostic(self.state, time.time()))

    def test_invalid_callback_does_not_release_the_page(self):
        for value in ({}, [], {'result': 7}):
            with self.subTest(value=value):
                self.assertEqual(self.post(value), 400)
                self.assertFalse(self.state.finished.is_set())
                self.assertNotIn('done', self.state.marks)

    def test_stdout_cannot_substitute_for_a_callback_even_on_zero_exit(self):
        for code in (0, 7):
            with self.subTest(code=code):
                done = subprocess.CompletedProcess(['edge'], code, '<body>OK</body>', 'browser log')
                with mock.patch.object(yard_server, 'run_tree', return_value=done) as tree:
                    with self.assertRaises(AssertionError) as caught:
                        yard_server.run_page_edge(['edge'], 7, self.state)
                message = str(caught.exception)
                for part in ('浏览器提前退出', f'退出码 {code}', '页面第一次请求', '准备好', '缓存应答', '最近请求', 'browser log'):
                    self.assertIn(part, message)
                tree.assert_called_once()
                self.assertEqual(tree.call_args.args[1], 7)
                self.assertIs(tree.call_args.kwargs['finished'], self.state.finished)

    def test_nonzero_exit_preserves_the_full_callback_failure(self):
        failure = 'FAILED: 顶点 < 数量\n' + 'stack frame\n' * 300
        self.assertEqual(self.post({'result': failure}), 200)
        done = subprocess.CompletedProcess(['edge'], 9, 'stdout is not the result', 'edge error')
        with mock.patch.object(yard_server, 'run_tree', return_value=done):
            with self.assertRaises(AssertionError) as caught:
                yard_server.run_page_edge(['edge'], 7, self.state)
        self.assertIn(failure, str(caught.exception))
        self.assertIn('退出码 9', str(caught.exception))
        self.assertIn('edge error', str(caught.exception))

    def test_explicit_callback_is_the_only_result_even_with_conflicting_stdout(self):
        self.assertEqual(self.post({'result': 'FAILED: 来自页面'}), 200)
        done = subprocess.CompletedProcess(['edge'], 0, '<body>OK</body>', '')
        with mock.patch.object(yard_server, 'run_tree', return_value=done):
            self.assertEqual(yard_server.run_page_edge(['edge'], 7, self.state), 'FAILED: 来自页面')

    def test_result_consumers_parse_callback_text_without_a_dom_envelope(self):
        # Browser stand-ins exercise only the four callers' parsing/return contract, not their scene assertions.
        jpeg = base64.b64encode(b'\xff\xd8\xffisolated').decode('ascii')
        cases = [
            ('test_yard_cache', 'YardCacheTests', 'test_reopen_uses_disk_and_all_four_balconies_have_routes',
             'YARD_CACHE_OK ', {'hit': True, 'nodes': 1}, 4),
            ('test_yard_room_expansion', 'YardRoomExpansionTests', 'test_extended_rooms_routes_and_legacy_layout_survive_warm_reopen',
             'EXPANDED_LEGACY_OK ', {'items': [], 'fixtures': []}, 2),
            ('test_yard_daycycle', 'DayCyclePageTests', 'test_clock_fades_manual_menu_and_world_events',
             'DAYCYCLE_OK ', {'checks': 25}, 1),
            ('test_yard_look', 'MemberLookTests', 'test_real_member_view_images_change_detection_and_timings',
             'MEMBER_LOOK_OK ', {'checks': 45, 'images': [{'width': 1, 'data': 'data:image/jpeg;base64,' + jpeg}]}, 1),
        ]
        from tests.test_yard_first_person import YardFirstPersonTests
        for name, cls, method, prefix, report, calls in cases:
            with self.subTest(page=name):
                module = importlib.import_module('tests.' + name)
                with mock.patch.object(module, 'find_edge', return_value='stand-in'), \
                     mock.patch.object(YardFirstPersonTests, 'run_page', return_value=prefix + json.dumps(report)) as run, \
                     mock.patch.dict(os.environ, {'LESWI_LOOK_OUTPUT': ''}), contextlib.redirect_stdout(io.StringIO()):
                    case = getattr(module, cls)()
                    try:
                        getattr(case, method)()
                    finally:
                        case.doCleanups()
                self.assertEqual(run.call_count, calls)

    def edge_page(self, script, timeout=10):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法验证页面回传')
        page = '<!doctype html><meta charset="utf-8"><body><script>' + yard_server.WAIT_READY + '</script>'
        page += '<script type="module">' + script + '</script></body>'
        (self.root / 'check.html').write_text(page, encoding='utf-8')
        return yard_server.run_page_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
            '--disable-background-networking', '--user-data-dir=' + str(self.root / 'profile'),
            f'http://127.0.0.1:{self.server.server_port}/check.html'], timeout, self.state)

    def test_real_edge_callback_handles_delayed_readiness_without_load_hold(self):
        expected = 'OK 中文 <>&\n' + 'long result\n' * 1000
        script = 'setTimeout(() => { window.__ready = true; }, 250); await window.__waitForYardReady();\n'
        script += yard_server.report_script(json.dumps(expected, ensure_ascii=False))
        self.assertEqual(self.edge_page(script), expected)
        self.assertNotIn('/test-wait', self.state.requests)
        self.assertEqual(self.state.requests.count('/test-done'), 1)

    def test_real_edge_missing_callback_hits_only_the_runner_deadline(self):
        began = time.monotonic()
        with self.assertRaisesRegex(AssertionError, '院子页面 3 秒内没有完成'):
            self.edge_page('await window.__waitForYardReady();', timeout=3)
        self.assertLess(time.monotonic() - began, 10)
        self.assertNotIn('done', self.state.marks)

    def test_real_edge_load_error_reaches_the_callback(self):
        script = '''
        dispatchEvent(new ErrorEvent('error', {message:'加载失败（注入）'}));
        let result;
        try { await window.__waitForYardReady(); result = 'OK'; }
        catch(e) { result = 'FAILED: ' + e.message; }
        ''' + yard_server.report_script('result')
        self.assertIn('FAILED: 页面未就绪：加载失败（注入）', self.edge_page(script))

    def test_real_process_exits_early_with_its_diagnostic(self):
        real_run = yard_server.run_tree
        # The child stands in for Edge; strip only Edge's logging flag before starting real Python.
        with mock.patch.object(yard_server, 'run_tree', side_effect=lambda args, timeout, **kw: real_run([args[0], *args[2:]], timeout, **kw)):
            with self.assertRaises(AssertionError) as caught:
                yard_server.run_page_edge([sys.executable, '-B', '-c', 'import sys; print("early log", file=sys.stderr)'], 5, self.state)
        self.assertIn('浏览器提前退出', str(caught.exception))
        self.assertIn('early log', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
