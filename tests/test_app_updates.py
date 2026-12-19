"""Public release checks from the ordinary edition, using only a loopback release service."""
import http.server
import json
import threading
import unittest
from unittest.mock import Mock, patch

from memorynet import watch


def release(tag='v2.10.0', **extra):
    return {'tag_name': tag, 'draft': False, 'prerelease': False, **extra}


class AppUpdateTests(unittest.TestCase):
    def setUp(self):
        fixture = self
        self.requests = []
        self.status, self.payload = 200, release()
        self.received, self.respond = threading.Event(), threading.Event()
        self.respond.set()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                fixture.requests.append(self.path)
                fixture.received.set()
                fixture.respond.wait(10)
                raw = fixture.payload if isinstance(fixture.payload, bytes) else json.dumps(fixture.payload).encode()
                self.send_response(fixture.status)
                if fixture.status == 302:
                    self.send_header('Location', '/other-page')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.respond.set)
        self.enterContext(patch.object(watch, 'APP_UPDATE_API', f'http://127.0.0.1:{server.server_port}/repos'))
        self.enterContext(patch.object(watch, 'APP_UPDATE_REPO', 'Example/Leswi'))
        self.updates = watch.AppUpdates('2.9.99')

    def test_release_versions_are_compared_as_numbers_and_open_only_the_verified_page(self):
        self.payload = release(html_url='file:///elsewhere/setup.exe', assets=[{'browser_download_url': 'https://elsewhere.example'}])
        self.assertEqual(self.updates.check(), {'state': 'available', 'version': '2.10.0'})
        self.assertEqual(self.updates.available, '2.10.0')
        self.assertEqual(self.updates.download_page('2.10.0'), 'https://github.com/Example/Leswi/releases/tag/v2.10.0')
        with self.assertRaises(ValueError):
            self.updates.download_page('2.9.99')
        for tag in ('2.9.99', 'v2.9.9', 'v1.100.999'):
            with self.subTest(tag=tag):
                self.payload = release(tag)
                self.assertEqual(self.updates.check(), {'state': 'current'})
                self.assertEqual(self.updates.available, '')
        with self.assertRaises(ValueError):
            self.updates.download_page('2.10.0')
        self.assertEqual(self.requests, ['/repos/Example/Leswi/releases/latest'] * 4)

    def test_invalid_or_unconfigured_repositories_do_not_make_a_request(self):
        for repo, state in (('', 'unconfigured'), ('Example/..', 'failed'), ('https://github.com/Example/Leswi', 'failed')):
            with self.subTest(repo=repo), patch.object(watch, 'APP_UPDATE_REPO', repo):
                self.assertEqual(self.updates.check(), {'state': state})
        self.assertEqual(watch.AppUpdates('dev').check(), {'state': 'failed'})
        self.assertEqual(self.requests, [])

    def test_rejects_prereleases_missing_fields_bad_responses_and_redirects(self):
        self.assertEqual(self.updates.check()['state'], 'available')
        invalid = [release(prerelease=True), release(draft=True), release(prerelease=0),
                   release('v3.0.0-beta.1'), release('v3.0.0/another-page'), release(None),
                   {'tag_name': 'v3.0.0', 'draft': False}, {}, [], b'not JSON', b' ' * (1024 * 1024 + 1)]
        for payload in invalid:
            with self.subTest(payload_type=type(payload).__name__):
                self.payload = payload
                self.assertEqual(self.updates.check(), {'state': 'failed'})
        self.payload = release('v99.0.0')
        for status in (302, 403, 404, 500):
            with self.subTest(status=status):
                self.status = status
                self.assertEqual(self.updates.check(), {'state': 'failed'})
        self.assertEqual(set(self.requests), {'/repos/Example/Leswi/releases/latest'})
        self.assertEqual(self.updates.available, '2.10.0')

    def test_offline_and_timeout_report_failure_and_allow_retry(self):
        with patch.object(watch.urllib.request, 'build_opener') as opener:
            for error in (ConnectionRefusedError, TimeoutError):
                with self.subTest(error=error):
                    opener.return_value.open.side_effect = error
                    self.assertEqual(self.updates.check(), {'state': 'failed'})
            self.assertEqual(opener.return_value.open.call_args.kwargs['timeout'], 5)
        self.assertEqual(self.updates.check(), {'state': 'available', 'version': '2.10.0'})

    def test_timer_and_manual_requests_share_the_running_check_and_timer_repeats(self):
        root = Mock()
        ai_checked = threading.Event()
        watch.schedule_updates(root, ai_checked.set, self.updates)
        delay, tick = root.after.call_args.args
        self.assertEqual(delay, 30_000)
        self.assertEqual(self.requests, [])
        self.respond.clear()
        tick()
        self.assertEqual(root.after.call_args.args, (6 * 3600 * 1000, tick))
        self.assertTrue(self.received.wait(3))
        self.assertTrue(ai_checked.wait(3))
        self.assertEqual(self.updates.available, '')
        pending = self.updates.start()
        joined = threading.Event()
        results = []

        def manual():
            results.append(self.updates.check())

        def start():
            current = begin()
            joined.set()
            return current

        begin = self.updates.start
        with patch.object(self.updates, 'start', side_effect=start):
            user = threading.Thread(target=manual, daemon=True)
            user.start()
            self.assertTrue(joined.wait(3))
            self.assertEqual(len(self.requests), 1)
            self.respond.set()
            user.join(3)
        self.assertEqual(results, [pending.result(timeout=3)])
        self.assertEqual(results[0]['state'], 'available')
        self.received.clear()
        self.respond.clear()
        self.payload = release('2.9.99')
        tick()
        self.assertTrue(self.received.wait(3))
        self.assertEqual(len(self.requests), 2)
        pending = self.updates.start()
        self.respond.set()
        self.assertEqual(pending.result(timeout=3), {'state': 'current'})
